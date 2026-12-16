import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:shared_preferences/shared_preferences.dart';

/// 动态文字草稿的落盘介质(可注入,便于测试「存储失败」与延迟写入)。
///
/// 为什么抽一层:真实实现走 `shared_preferences`,但「保存失败要提示」这条
/// 行为在真机上很难稳定复现;把读写收成三个方法,测试就能注入返回 `false`
/// 或卡住的假实现,而页面与 [PostDraftStore] 的逻辑不用分叉。
abstract class PostDraftStorage {
  /// 读某个账号的草稿;没有返回 `null`。
  Future<String?> read(int accountId);

  /// 写某个账号的草稿;返回是否写成功。
  Future<bool> write(int accountId, String text);

  /// 删某个账号的草稿;返回是否删成功。
  Future<bool> remove(int accountId);
}

/// 默认实现:`shared_preferences`,键 `post_draft:{accountId}`。
///
/// 键前缀与 Web 端 `web/src/features/square/postDraft.ts` 同名(`accountId`
/// 是账号 id,不是手机号,也不是资料主键),排查时两端能对上。
class SharedPreferencesPostDraftStorage implements PostDraftStorage {
  /// 构造默认存储。
  const SharedPreferencesPostDraftStorage();

  /// 键前缀(与 Web 端一致)。
  static const keyPrefix = 'post_draft:';

  /// 某个账号的落盘键。
  static String keyOf(int accountId) => '$keyPrefix$accountId';

  @override
  Future<String?> read(int accountId) async {
    final prefs = await SharedPreferences.getInstance();
    return prefs.getString(keyOf(accountId));
  }

  @override
  Future<bool> write(int accountId, String text) async {
    final prefs = await SharedPreferences.getInstance();
    // 全空白等同没有草稿:不留一个空串占位。
    if (text.trim().isEmpty) return prefs.remove(keyOf(accountId));
    return prefs.setString(keyOf(accountId), text);
  }

  @override
  Future<bool> remove(int accountId) async {
    final prefs = await SharedPreferences.getInstance();
    return prefs.remove(keyOf(accountId));
  }
}

/// 发动态的本机文字草稿(只存文字,不存图片,只属于当前账号)。
///
/// 与聊天草稿 [`DraftStore`](chat/draft_store.dart) 同一套账号隔离口径:
/// - 未绑定账号(未登录 / 会话已结束)时**不读不写** —— 宁可丢一条草稿,
///   也不能把它写进别人的键或把别人的草稿捞出来;
/// - 登录时 [bindAccount] 换成本账号并重读磁盘;会话结束 [reset] 只清内存镜像,
///   磁盘上属于原账号的草稿留着(重登还能接着写);
/// - 注销成功由设置页显式 [clear] 当前账号的草稿(对齐 Web `deleteAccount`)。
///
/// 账号绑定由 `SessionController` 在登录 / 静默登录 / 登出三条路径统一调用,
/// 页面不自己猜账号。
///
/// 并发:所有写盘都串在一条队列里。发布成功调 [clear] 时,即使之前防抖触发的
/// [save] 还在路上,也会先完成旧写入再删掉 —— 最后落盘的一定是「已清空」,
/// 不会出现迟到的写入把旧草稿复活。
class PostDraftStore {
  /// 构造草稿仓库。
  PostDraftStore(this._storage);

  final PostDraftStorage _storage;

  /// 当前账号(`null` = 还没绑定,草稿无处归属)。
  ///
  /// [reset] 之后**不清空**它(与聊天草稿同一取舍):会话结束当帧发布页可能
  /// 正在卸载,`dispose` 里还有一条没落盘的文字要补存,那条补存必须写回
  /// **原账号**,不能写丢,也不能写到下一个登录的账号名下。
  int? _accountId;

  /// 当前账号的草稿内存镜像;`null` 表示没有(或还没绑定/还没读盘)。
  String? _draft;

  /// 当前账号的读盘 Future;`null` 表示「还没为本账号读过盘」。
  Future<void>? _loading;

  /// 代次:绑定别的账号 / 重置时 +1,用于丢弃慢读盘的旧结果。
  int _generation = 0;

  /// 写盘队列尾巴(所有读写操作串行执行)。
  Future<void> _tail = Future<void>.value();

  /// 当前账号的草稿;没有或只剩空白返回 `null`。
  String? get draft => _draft;

  /// 当前绑定的账号 id(未绑定为 `null`)。
  int? get accountId => _accountId;

  /// 绑定当前账号:清空内存镜像后按该账号重读磁盘。
  ///
  /// 同一账号重复调用幂等(复用同一个加载 Future),登录 → 静默登录不会重复读盘。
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
    _draft = null;
    return _loading = _load(accountId, _generation);
  }

  /// 会话结束(退出登录 / 被顶下线 / 换号):清空**内存镜像**,不动磁盘。
  void reset() {
    _generation++;
    _loading = null;
    _draft = null;
  }

  /// 确保当前账号的草稿已从磁盘读进内存(幂等)。
  ///
  /// 还没绑定账号时什么都不做。
  ///
  /// Returns:
  ///   读盘完成时完成的 Future。
  Future<void> preload() {
    final accountId = _accountId;
    if (accountId == null) return Future<void>.value();
    return _loading ??= _load(accountId, _generation);
  }

  Future<void> _load(int accountId, int generation) async {
    String? value;
    try {
      value = await _storage.read(accountId);
    } catch (_) {
      // 读盘失败按「没有草稿」处理:不该因为本机存储异常把发布页打崩。
      value = null;
    }
    if (generation != _generation) return;
    _draft = (value == null || value.trim().isEmpty) ? null : value;
  }

  /// 保存当前账号的文字草稿;全空白等同 [clear]。
  ///
  /// 未绑定账号时直接拒绝(`false`):「不可归属即丢弃」。
  ///
  /// Args:
  ///   text: 输入框原文(不裁剪:前导空格也是用户打的)。
  ///
  /// Returns:
  ///   是否成功写盘(写失败时页面要给出「无法保存草稿」提示)。
  Future<bool> save(String text) {
    final accountId = _accountId;
    if (accountId == null) return Future<bool>.value(false);
    if (text.trim().isEmpty) return clear();
    final generation = _generation;
    return _enqueue(() async {
      if (generation != _generation) return true;
      bool ok;
      try {
        ok = await _storage.write(accountId, text);
      } catch (_) {
        ok = false;
      }
      if (ok && generation == _generation) _draft = text;
      return ok;
    });
  }

  /// 删除当前账号的草稿(明确丢弃 / 清空输入 / 发布成功 / 注销账号)。
  ///
  /// 未绑定账号时无草稿可删,直接返回 `true`。
  ///
  /// Returns:
  ///   是否成功删除。
  Future<bool> clear() {
    final accountId = _accountId;
    if (accountId == null) return Future<bool>.value(true);
    final generation = _generation;
    _draft = null;
    return _enqueue(() async {
      if (generation != _generation) return true;
      bool ok;
      try {
        ok = await _storage.remove(accountId);
      } catch (_) {
        ok = false;
      }
      if (ok && generation == _generation) _draft = null;
      return ok;
    });
  }

  Future<T> _enqueue<T>(Future<T> Function() action) {
    final completer = Completer<T>();
    _tail = _tail.then((_) async {
      try {
        completer.complete(await action());
      } catch (error, stackTrace) {
        completer.completeError(error, stackTrace);
      }
    });
    return completer.future;
  }
}

/// 落盘介质;测试用 `overrideWithValue` 注入假存储。
final postDraftStorageProvider = Provider<PostDraftStorage>(
  (ref) => const SharedPreferencesPostDraftStorage(),
);

/// 全 App 一份发动态草稿仓库(按账号隔离,当前账号见 `SessionController`)。
final postDraftStoreProvider = Provider<PostDraftStore>(
  (ref) => PostDraftStore(ref.watch(postDraftStorageProvider)),
);
