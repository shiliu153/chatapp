import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:shared_preferences/shared_preferences.dart';

/// 聊天草稿(批次 T-2;账号隔离见报告 §S11):**纯客户端**的半成品输入,
/// 只在本机、只给自己看。
///
/// 存 `shared_preferences`,key 为 `chat_draft:{accountId}:{peerId}`
/// (`peerId` 是 IM id,如 `u9`;`accountId` 是**账号 id**,不是手机号,
/// 也不是资料主键),与网页端同名前缀,排查时两边能对上。**不写服务端** ——
/// 草稿是「还没决定要不要说」的内容,上行既要多一套权限/清理逻辑,也会让它离开
/// 本机,收益不抵成本(设计取舍见
/// `docs/superpowers/archive/plans/2026-11-10-batch-t-chat-polish.md` Task 2)。
///
/// 为什么键里要带账号:键里不含账号时,同一台设备换号后与同一个对端的旧草稿会被
/// 读出来、甚至被误发出去(报告 §S11)。所以镜像与落盘都按当前账号切分:
/// 登录时 [bindAccount],会话结束(退出登录 / 被顶下线)时 [reset] 只清**内存镜像**,
/// 磁盘上属于该账号的草稿保留(重登还能接着写),别的账号的一概不动。
///
/// 为什么是 `Notifier` 而不是普通工具类:会话列表要按草稿渲染「[草稿] 」前缀,
/// 必须能在草稿变化时重建。state 是「peerId → 草稿文本」的**当前账号**内存快照,
/// prefs 只是落盘;登录后预加载一次([bindAccount]),之后读写都先走内存。
class DraftStore extends Notifier<Map<String, String>> {
  /// prefs 里的 key 前缀(网页端 `localStorage` 用同一个)。
  static const keyPrefix = 'chat_draft:';

  /// 旧键清理标记位前缀:`chat_draft.migrated:{accountId}`,存在即「这个账号
  /// 已经清理过旧格式键」。
  ///
  /// 特意用 `.` 而不是 `:` 收尾,这样它不会命中 [keyPrefix] 的扫描、也不会被读成
  /// 一条草稿。值写清理时刻的 ISO-8601 时间戳,排查时能看出清理是什么时候跑的。
  static const migratedKeyPrefix = 'chat_draft.migrated:';

  /// 当前账号(`null` = 还没绑定:未登录,草稿无处归属)。
  ///
  /// [reset] 之后**不清空**它:会话结束当帧聊天页被卸载,`dispose` 里还有一条
  /// 没落盘的草稿要补存(见 `chat_page.dart`),那条补存必须写回**原账号**的键上,
  /// 既不能写丢,也不能写到下一个登录的账号名下(那就是串号)。
  int? _accountId;

  /// 当前账号的预加载;`null` 表示「还没为本账号读过盘」。
  Future<void>? _loading;

  /// 代次:绑定别的账号 / 重置时 +1。
  ///
  /// 读盘是异步的,期间可能已经换了账号 —— 回调回来代次对不上就把结果丢掉,
  /// 否则上一个账号的慢读盘会盖掉新账号的空镜像(正是 §S11 要堵的串号)。
  int _generation = 0;

  /// provider 已销毁:异步回调里不能再写 state(Riverpod 3 会抛)。
  bool _disposed = false;

  @override
  Map<String, String> build() {
    ref.onDispose(() => _disposed = true);
    // 这里**不**预加载:草稿按账号隔离,没绑定账号就不知道该读谁的盘。
    // 绑定由 SessionController 在登录成功 / 静默登录成功时调 [bindAccount]。
    return const {};
  }

  /// 绑定当前账号:切到 [accountId],清空内存镜像后按该账号重读磁盘。
  ///
  /// 同一账号重复调用是幂等的(复用同一个加载 Future),登录 → 静默登录不会重复读盘。
  ///
  /// Args:
  ///   accountId: 账号 id(`/auth/sms/verify` 的 `user_id`),不是手机号。
  ///
  /// Returns:
  ///   该账号草稿读进内存时完成的 Future。
  Future<void> bindAccount(int accountId) {
    if (_accountId == accountId && _loading != null) return _loading!;
    _accountId = accountId;
    _generation++;
    if (!_disposed) state = const {};
    return _loading = _load(accountId, _generation);
  }

  /// 会话结束(退出登录 / 被顶下线 / 换号):清空**内存镜像**,不动磁盘。
  ///
  /// 磁盘上属于该账号的草稿保留 —— 下次登回这个号还能接着写;
  /// 属于别的账号的草稿本来就不在镜像里,也不去碰。
  void reset() {
    _generation++;
    _loading = null;
    if (!_disposed) state = const {};
  }

  /// 从 prefs 把当前账号的草稿读进内存(幂等)。
  ///
  /// 还没绑定账号(未登录)时什么都不做:镜像保持空,不会把上一个号的草稿捞回来。
  ///
  /// Returns:
  ///   该账号草稿读进内存时完成的 Future。
  Future<void> preload() {
    final accountId = _accountId;
    if (accountId == null) return Future<void>.value();
    return _loading ??= _load(accountId, _generation);
  }

  Future<void> _load(int accountId, int generation) async {
    final prefs = await SharedPreferences.getInstance();
    await _cleanupLegacyKeys(prefs, accountId);
    final prefix = '$keyPrefix$accountId:';
    final loaded = <String, String>{};
    for (final key in prefs.getKeys()) {
      if (!key.startsWith(prefix)) continue;
      final text = prefs.getString(key) ?? '';
      // 空白草稿等于没有草稿:历史版本 / 手滑存下的空串不占位,也不会让列表挂前缀。
      if (text.trim().isEmpty) continue;
      loaded[key.substring(prefix.length)] = text;
    }
    if (_disposed || generation != _generation) return;
    state = loaded;
  }

  /// 登录时一次性清理旧格式键(S11 契约 §B.2)。
  ///
  /// 旧键形如 `chat_draft:{peerId}`,**不含第二段冒号**,没有账号归属,
  /// 按「不可归属即丢弃」删掉;新格式 `chat_draft:{accountId}:{peerId}` 第二段带
  /// 冒号,原样保留。
  ///
  /// 每个账号只扫一次,由 [migratedKeyPrefix] 标记位兜住 —— 否则每次启动都要
  /// 全表扫一遍 prefs。标记位放在清理**之后**写:清理中途被系统杀掉,下次会重跑,
  /// 而重跑是幂等的。
  ///
  /// Args:
  ///   prefs: 已经拿到的 prefs 实例(避免同一次加载里重复 getInstance)。
  ///   accountId: 当前账号 id,只用于标记位,不影响删哪些键。
  Future<void> _cleanupLegacyKeys(SharedPreferences prefs, int accountId) async {
    final marker = '$migratedKeyPrefix$accountId';
    if (prefs.getString(marker) != null) return;
    // 先复制一份键表:边遍历边 remove 会动到 prefs 内部的集合。
    for (final key in prefs.getKeys().toList()) {
      if (!key.startsWith(keyPrefix)) continue;
      if (key.substring(keyPrefix.length).contains(':')) continue;
      await prefs.remove(key);
    }
    await prefs.setString(marker, DateTime.now().toUtc().toIso8601String());
  }

  /// 某个会话的草稿;没有(或只剩空白)返回 null。
  ///
  /// Args:
  ///   peerId: 会话对端的 IM id,如 `u9`。
  ///
  /// Returns:
  ///   草稿原文;没有草稿时为 null。
  String? draftOf(String peerId) {
    final text = state[peerId];
    return (text == null || text.trim().isEmpty) ? null : text;
  }

  /// 存一条草稿(输入框防抖 300ms 后调用)。全空白等同 [clear]。
  ///
  /// 还没绑定账号时直接丢弃:「不可归属即丢弃」,宁可丢一条草稿也不写进别人的键。
  ///
  /// Args:
  ///   peerId: 会话对端的 IM id。
  ///   text: 输入框原文(不裁剪:前导空格也是用户打的)。
  Future<void> save(String peerId, String text) async {
    if (text.trim().isEmpty) return clear(peerId);
    final accountId = _accountId;
    if (accountId == null) return;
    if (state[peerId] != text && !_disposed) {
      state = {...state, peerId: text};
    }
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString(_keyOf(accountId, peerId), text);
  }

  /// 删掉一条草稿(发送成功 / 输入框清空后调用)。
  ///
  /// Args:
  ///   peerId: 会话对端的 IM id。
  Future<void> clear(String peerId) async {
    if (state.containsKey(peerId) && !_disposed) {
      state = {...state}..remove(peerId);
    }
    final accountId = _accountId;
    if (accountId == null) return;
    final prefs = await SharedPreferences.getInstance();
    await prefs.remove(_keyOf(accountId, peerId));
  }

  /// 落盘键名:`chat_draft:{accountId}:{peerId}`(与网页端同名同义)。
  ///
  /// Args:
  ///   accountId: 账号 id。
  ///   peerId: 会话对端的 IM id。
  ///
  /// Returns:
  ///   写进 `shared_preferences` 的键。
  static String _keyOf(int accountId, String peerId) => '$keyPrefix$accountId:$peerId';
}

/// 全 App 一份草稿表:会话列表与聊天页共享同一条内存快照(只含当前账号)。
final draftStoreProvider =
    NotifierProvider<DraftStore, Map<String, String>>(DraftStore.new);
