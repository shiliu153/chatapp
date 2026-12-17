import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../im/im_client.dart';
import '../../im/im_manager.dart';

/// 会话列表:IM 登录后拉取;有新消息/会话变化就悄悄刷新。
class ConversationsController extends AsyncNotifier<List<ImConversation>> {
  @override
  Future<List<ImConversation>> build() async {
    final status = ref.watch(imStatusProvider);
    if (status is! ImLoggedIn) return const [];
    final sub = ref.read(imClientProvider).events.listen((event) {
      if (event is ImNewMessage || event is ImConversationsChanged) {
        unawaited(reload());
      } else if (event is ImSelfRead) {
        // 我在另一台设备上读完了这个会话(多端在线 K-3):本机未读清零。
        // 只动 unreadCount —— `peerReadSeq` 是「**对方**读我」,与这一帧无关。
        clearUnread(event.peerId);
      } else if (event is ImConversationDeleted) {
        // 我在另一台设备上删了这个会话(K-3):列表里立刻移除,不等下次全量刷新。
        removeConversation(event.peerId);
      }
    });
    ref.onDispose(sub.cancel);
    return _maskActiveUnread(await ref.read(imClientProvider).fetchConversations());
  }

  /// 把某个会话的未读清零(跨端已读同步 / 本地读完会话用)。
  ///
  /// 只动 `unreadCount` —— `peerReadSeq` 是「**对方**读我」,与已读无关。
  ///
  /// Args:
  ///   peerId: 会话对端的 IM id。
  void clearUnread(String peerId) {
    final current = state.value;
    if (current == null) return;
    final index = current.indexWhere((item) => item.peerId == peerId && item.unreadCount != 0);
    if (index < 0) return;
    final next = [...current];
    next[index] = next[index].copyWith(unreadCount: 0);
    state = AsyncValue.data(next);
  }

  /// 从列表移除某个会话(跨端删除同步用)。
  ///
  /// Args:
  ///   peerId: 会话对端的 IM id。
  void removeConversation(String peerId) {
    final current = state.value;
    if (current == null) return;
    final next = current.where((item) => item.peerId != peerId).toList();
    if (next.length != current.length) state = AsyncValue.data(next);
  }

  /// 置顶 / 免打扰某个会话(批次 N)。
  ///
  /// 写成功才动本地:服务端回读值落进模型,再重拉一次列表拿**服务端排好的顺序**
  /// (客户端不自己排,见 imserver.md §19.6)。写失败直接抛出,列表保持原样 ——
  /// 不让用户看到「以为置顶了」的假象。
  ///
  /// Args:
  ///   peerId: 会话对端的 IM id。
  ///   pinned: 置顶开关;null = 不改这一项。
  ///   muted: 免打扰开关;null = 不改这一项。
  ///
  /// Throws:
  ///   [ImException]:会话不存在 40401 / 限流 42901 等;HTTP 侧为 ApiException。
  Future<void> setFlags(String peerId, {bool? pinned, bool? muted}) async {
    if (pinned == null && muted == null) return;
    final client = ref.read(imClientProvider);
    final flags = await client.setConversationFlags(peerId, pinned: pinned, muted: muted);
    _applyFlags(peerId, flags);
    try {
      state = AsyncValue.data(await client.fetchConversations());
    } catch (_) {
      // 重拉失败不影响刚写成功的标志位:本地已按回读值更新,顺序下次刷新自然会正。
    }
  }

  /// 把服务端回读的标志位落进列表里的那一行(排序不动,它归服务端管)。
  void _applyFlags(String peerId, ImConversationFlags flags) {
    final current = state.value;
    if (current == null) return;
    final index = current.indexWhere((item) => item.peerId == peerId);
    if (index < 0) return;
    final next = [...current];
    next[index] = next[index].copyWith(pinned: flags.pinned, muted: flags.muted);
    state = AsyncValue.data(next);
  }

  /// 删除会话(批次 N):走既有的 `deleteConversation`(WS 帧,没有回执),
  /// 成功后立刻把这一行从列表移除;对方设备上的会话不受影响。
  ///
  /// Args:
  ///   peerId: 会话对端的 IM id。
  Future<void> deleteConversation(String peerId) async {
    await ref.read(imClientProvider).deleteConversation(peerId);
    removeConversation(peerId);
  }

  /// 静默刷新:不动 loading,列表和角标不闪。
  Future<void> reload() async {
    if (ref.read(imStatusProvider) is! ImLoggedIn) return;
    final result =
        await AsyncValue.guard(() => ref.read(imClientProvider).fetchConversations());
    final fresh = result.value;
    if (fresh == null) {
      state = result;
      return;
    }
    state = AsyncValue.data(_maskActiveUnread(fresh));
  }

  /// 把「正在看的会话」的未读按 0 处理(与 Web #905 同口径)。
  ///
  /// 为什么需要:聊天页内新消息触发的 [reload] 与上行 `read` 帧是并发的,服务端
  /// 可能仍回 `unreadCount > 0`;而 `markConversationRead` 不给自己产生事件
  /// (`self_read` 只发给本人的**其他**端),没有后续刷新来修正。服务端还挂着
  /// 未读时顺手再发一次 `markConversationRead` 让它尽快收敛(失败吞掉,下一次
  /// 刷新 / 打开会话还会补)。
  ///
  /// Args:
  ///   fresh: 刚从服务端拉回来的会话列表。
  ///
  /// Returns:
  ///   正在看的会话 `unreadCount` 被置 0 的列表;会话顺序与其它字段不动。
  List<ImConversation> _maskActiveUnread(List<ImConversation> fresh) {
    final active = ref.read(activeChatPeerProvider).peerId;
    if (active == null) return fresh;
    var stale = false;
    final next = <ImConversation>[];
    for (final item in fresh) {
      if (item.peerId == active && item.unreadCount > 0) {
        stale = true;
        next.add(item.copyWith(unreadCount: 0));
      } else {
        next.add(item);
      }
    }
    if (stale) {
      unawaited(ref
          .read(imClientProvider)
          .markConversationRead(active)
          .catchError((Object _) {}));
    }
    return next;
  }
}

/// 当前打开在聊天页上的会话(「正在看谁」),没有时为 null。
///
/// 由 `ChatController.build` 登记、离开时清掉(`leave` 只在 peerId 匹配时清,
/// 避免旧页面回收晚于新会话登记时误清新会话)。为什么要有它:读完会话不会给自己
/// 产生事件,而聊天页内新消息触发的 `reload()` 又与上行 `read` 帧并发 ——
/// 正在看的会话必须按「已读」把未读保住 0(#910)。
///
/// 刻意用普通对象而不是 provider state:Riverpod 3 禁止在 `ref.onDispose`
/// 这类生命周期里改 provider 状态,而「离开聊天页」正是要在这里清掉。
class ActiveChatPeer {
  String? _peerId;

  /// 正在看的会话对端 IM id;没打开聊天页时为 null。
  String? get peerId => _peerId;

  /// 进入聊天页:登记正在看的会话。
  ///
  /// Args:
  ///   peerId: 会话对端的 IM id。
  void enter(String peerId) => _peerId = peerId;

  /// 离开聊天页:还停在这个会话时才清空(切到别的会话不能误清)。
  ///
  /// Args:
  ///   peerId: 刚离开的会话对端 IM id。
  void leave(String peerId) {
    if (_peerId == peerId) _peerId = null;
  }
}

final activeChatPeerProvider = Provider<ActiveChatPeer>((ref) => ActiveChatPeer());

final conversationsProvider =
    AsyncNotifierProvider<ConversationsController, List<ImConversation>>(
  ConversationsController.new,
  retry: (retryCount, error) => null,
);

/// 会话 Tab 未读角标用的总数。
final unreadTotalProvider = Provider<int>((ref) {
  final conversations = ref.watch(conversationsProvider).value ?? const <ImConversation>[];
  return conversations.fold(0, (sum, item) => sum + item.unreadCount);
});
