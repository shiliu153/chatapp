import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../im/im_client.dart';
import '../../im/im_repository.dart';
import '../auth/session.dart';

/// `imUserId(u9) → 昵称/头像` 本地缓存:会话列表和聊天页标题都靠它显示人。
/// watch session:退出/换号时自动重建,别把上一个号的缓存留给下一个。
class MatchCacheController extends AsyncNotifier<Map<String, MatchEntry>> {
  @override
  Future<Map<String, MatchEntry>> build() async {
    final session = ref.watch(sessionProvider);
    if (session is! SessionLoggedIn) return const {};
    return _fetch();
  }

  /// 新配对成功后刷一次(配对动效那边调)。
  Future<void> refresh() async {
    state = await AsyncValue.guard(_fetch);
  }

  Future<Map<String, MatchEntry>> _fetch() async {
    final matches = await ref.read(imRepositoryProvider).fetchMatches();
    return {for (final entry in matches) entry.imUserId: entry};
  }
}

final matchCacheProvider = AsyncNotifierProvider<MatchCacheController, Map<String, MatchEntry>>(
  MatchCacheController.new,
  retry: (retryCount, error) => null,
);

/// 显示名:系统通知特判 > 本地缓存 > **bot 名字** > IM 会话名 > IM id。
///
/// 中间那一级是 issue #629 补的:感情 bot 走 `BotBinding`,**不在** `GET /matches` 里,
/// 而 IM 会话行要等第一条消息才建 —— 刚 bind、还没聊过的 bot 会话前两级全空,补上这一级
/// 才不至于露出 `u37` 这种原始 id。真人会话传 `null`,降级链与从前逐字一致。
///
/// 参数说明:
///   cache: `imUserId → MatchEntry` 本地缓存(`GET /matches` 的结果)。
///   peerId: 对端 IM id,如 `u9`。
///   botName: 对端就是当前绑定的那位 bot 时它的名字(`GET /bots/recommended` 的
///     `instance.name`);不是 bot 会话传 `null`。
///   imName: IM 会话名(昵称已由后端同步到 IM 资料)。
///   allowIdFallback: 前几级全空时是否退回 [peerId]。绑定态**还在加载**时传 `false`
///     —— 那一刻有可能正在等 bot 的名字,先闪一个 `u37` 再改口是错的
///     (`#595` 的 `botBindingPending` 是同一个思路:宁可晚一点,不要先显示错的)。
///
/// Returns:
///   要显示的名字;`allowIdFallback` 为 `false` 且前几级全空时是空串(标题先空着)。
String displayNameFor(
  Map<String, MatchEntry> cache,
  String peerId, {
  String? botName,
  String? imName,
  bool allowIdFallback = true,
}) {
  if (peerId == systemNoticePeerId) return '系统通知';
  final cached = cache[peerId]?.nickname;
  if (cached != null && cached.isNotEmpty) return cached;
  if (botName != null && botName.isNotEmpty) return botName;
  if (imName != null && imName.isNotEmpty) return imName;
  return allowIdFallback ? peerId : '';
}

/// 头像:本地缓存 > bot 头像 > IM 会话头像。
///
/// 与 [displayNameFor] 同一条链的分级(issue #629):bot 的 `instance.avatarUrl` 插在
/// IM 头像之前一级;真人会话传 `null`,行为不变。
///
/// 参数说明:
///   cache: `imUserId → MatchEntry` 本地缓存。
///   peerId: 对端 IM id,如 `u9`。
///   botFaceUrl: 对端是当前绑定的 bot 时它的头像地址;不是 bot 会话传 `null`。
///   imFaceUrl: IM 会话头像地址。
///
/// Returns:
///   可直接给 `Image.network` 的地址;各级都空时 `null`(调用方回落到首字占位)。
String? avatarUrlFor(
  Map<String, MatchEntry> cache,
  String peerId, {
  String? botFaceUrl,
  String? imFaceUrl,
}) {
  final cached = cache[peerId]?.avatarUrl;
  if (cached != null && cached.isNotEmpty) return cached;
  if (botFaceUrl != null && botFaceUrl.isNotEmpty) return botFaceUrl;
  if (imFaceUrl != null && imFaceUrl.isNotEmpty) return imFaceUrl;
  return null;
}
