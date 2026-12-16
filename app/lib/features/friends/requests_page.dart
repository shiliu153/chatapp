import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../core/api_exception.dart';
import '../../core/format.dart';
import '../../core/theme/app_typography.dart';
import '../../core/theme/ember_theme_context.dart';
import '../../core/theme/tokens.g.dart' as tokens;
import '../../core/ui/ember_ui.dart';
import '../profile/widgets/profile_illustration.dart';
import 'friends_repository.dart';
import 'models.dart';

/// 收件箱的两段:别人申请我 / 我申请别人。
///
/// 路由 query `tab`(`received` / `sent`)与这里的名字一一对应;从通知等入口
/// 直达时用它指定初始页签(默认「收到的」)。
enum FriendRequestsTab { received, sent }

/// 好友申请收件箱(`/friends/requests`,计划 Task 15)。
///
/// 两段列表(收到的 / 我发出的),按 `GET /friends/requests?direction=…&status=pending`
/// 各拉一页:
/// - **收到的**可「同意 / 拒绝」—— 同意即建立配对,直接跳聊天页(与配对通知的跳转一致);
/// - **我发出的**可「撤回」—— 撤回不触发对方冷却(服务端口径),所以只刷新列表。
///
/// 空态文案按段给:收到的说「还没有人申请加你,把你的二维码发给朋友吧」(引导去发码),
/// 发出的说「你还没申请过别人」。
class FriendRequestsPage extends ConsumerStatefulWidget {
  /// 构造收件箱。
  ///
  /// 参数说明:
  /// - [onOpenChat]:同意成功后打开与对方的聊天,缺省跳 `/chat/u<peerId>`;
  ///   测试注入回调,免得为一次跳转搭整棵路由。
  /// - [initialTab]:初始选中的页签,缺省「收到的」。好友申请通知直达时由路由
  ///   `/friends/requests?tab=received` 显式指定,保证用户上次停在「我发出的」
  ///   也落到「收到的」。
  const FriendRequestsPage({
    super.key,
    this.onOpenChat,
    this.initialTab = FriendRequestsTab.received,
  });

  /// 打开聊天的回调;`null` 时用 go_router 跳转。
  final void Function(int peerId)? onOpenChat;

  /// 初次构建时选中的页签。
  final FriendRequestsTab initialTab;

  @override
  ConsumerState<FriendRequestsPage> createState() => _FriendRequestsPageState();
}

class _FriendRequestsPageState extends ConsumerState<FriendRequestsPage> {
  FriendRequestsTab _box = FriendRequestsTab.received;

  FriendRequestList? _page;
  Object? _error;
  bool _loading = true;

  /// 正在同意 / 拒绝 / 撤回的那条;非空时该行按钮置灰,防连点。
  int? _busyId;

  /// `_load()` 的代数:切段 / 重拉会自增,过期响应据此丢弃。
  ///
  /// 没有它的话「切到另一段之后,上一段的慢响应才回来」会把列表刷成**上一段**的数据,
  /// 而按钮按当前 `_box` 渲染 —— 界面上的按钮就会对不上列表里的那条申请。
  int _loadToken = 0;

  @override
  void initState() {
    super.initState();
    _box = widget.initialTab;
    _load();
  }

  @override
  void didUpdateWidget(covariant FriendRequestsPage oldWidget) {
    super.didUpdateWidget(oldWidget);
    // 同一路由实例被复用(例如从通知再次直达)时也强制回到参数指定的页签。
    if (oldWidget.initialTab != widget.initialTab && _box != widget.initialTab) {
      _box = widget.initialTab;
      _page = null;
      _load();
    }
  }

  /// 拉当前这一段(`status=pending`:收件箱只看待处理)。
  Future<void> _load() async {
    final token = ++_loadToken;
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final page = await ref.read(friendsRepositoryProvider).requests(
            direction: _box == FriendRequestsTab.received ? 'in' : 'out',
          );
      // 过期响应直接丢:这期间可能已经切了段或又重拉过一次。
      if (!mounted || token != _loadToken) return;
      setState(() {
        _page = page;
        _loading = false;
      });
    } catch (error) {
      if (!mounted || token != _loadToken) return;
      setState(() {
        _error = error;
        _loading = false;
      });
    }
  }

  /// 切段:清掉上一段的列表,避免闪一眼别人的数据。
  void _switchBox(FriendRequestsTab box) {
    if (box == _box) return;
    setState(() {
      _box = box;
      _page = null;
    });
    _load();
  }

  /// 同意:建配对 → 跳聊天。失败按契约给中文文案(40903 关系变了 / 404 已处理)。
  Future<void> _accept(FriendRequest request) async {
    _probe('accept id=${request.id}');
    if (_busyId != null) return;
    setState(() => _busyId = request.id);
    try {
      await ref.read(friendsRepositoryProvider).accept(request.id);
      if (!mounted) return;
      EmberToast.show(context, '你们已经是好友');
      final onOpenChat = widget.onOpenChat;
      if (onOpenChat != null) {
        onOpenChat(request.fromUser.userId);
      } else {
        context.push('/chat/u${request.fromUser.userId}');
      }
      await _load();
    } on ApiException catch (error) {
      if (!mounted) return;
      EmberToast.show(context, error.message);
      // 404(已处理)/ 40903(关系变了)都意味着列表过期了:重拉一次。
      await _load();
    } finally {
      if (mounted) setState(() => _busyId = null);
    }
  }

  /// 拒绝 / 撤回:都只改状态(204),成功后重拉列表。
  Future<void> _rejectOrCancel(FriendRequest request, {required bool cancel}) async {
    _probe('${cancel ? 'cancel' : 'reject'} id=${request.id}');
    if (_busyId != null) return;
    setState(() => _busyId = request.id);
    try {
      final repository = ref.read(friendsRepositoryProvider);
      if (cancel) {
        await repository.cancel(request.id);
      } else {
        await repository.reject(request.id);
      }
      if (!mounted) return;
      EmberToast.show(context, cancel ? '已撤回' : '已拒绝');
      await _load();
    } on ApiException catch (error) {
      if (!mounted) return;
      EmberToast.show(context, error.message);
      await _load();
    } finally {
      if (mounted) setState(() => _busyId = null);
    }
  }

  @override
  Widget build(BuildContext context) {
    return EmberPageScaffold(
      title: '好友申请',
      backKey: const Key('requests.back'),
      // 列表行整行铺满,横向 20 由行自己给。
      contentPadding: EdgeInsets.zero,
      body: Column(
        children: [
          Padding(
            padding: EdgeInsets.symmetric(
              horizontal: tokens.space20,
              vertical: tokens.space12,
            ),
            child: Row(
              children: [
                EmberChip(
                  key: const Key('requests.tab.received'),
                  label: '收到的',
                  selected: _box == FriendRequestsTab.received,
                  onTap: () => _switchBox(FriendRequestsTab.received),
                ),
                SizedBox(width: tokens.space8),
                EmberChip(
                  key: const Key('requests.tab.sent'),
                  label: '我发出的',
                  selected: _box == FriendRequestsTab.sent,
                  onTap: () => _switchBox(FriendRequestsTab.sent),
                ),
              ],
            ),
          ),
          Expanded(child: _buildList()),
        ],
      ),
    );
  }

  Widget _buildList() {
    if (_loading && _page == null) {
      return const Center(child: CircularProgressIndicator());
    }
    final error = _error;
    if (error != null) {
      return Center(
        child: Padding(
          padding: EdgeInsets.all(tokens.space20),
          child: EmberEmpty(
            illustration: const ProfileIllustration(ProfileIllustrationKind.loadFailed),
            title: '申请列表没能加载出来',
            description: apiMessageOf(error),
            actionLabel: '重试',
            actionKey: const Key('requests.retry'),
            onAction: _load,
          ),
        ),
      );
    }
    final items = _page?.items ?? const <FriendRequest>[];
    if (items.isEmpty) return _buildEmpty();

    return RefreshIndicator(
      onRefresh: _load,
      child: ListView.separated(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: EdgeInsets.only(bottom: tokens.space32),
        itemCount: items.length,
        separatorBuilder: (context, index) => Divider(
          height: 1,
          thickness: 1,
          indent: tokens.space20,
          endIndent: tokens.space20,
          color: context.ember.borderDivider,
        ),
        itemBuilder: (context, index) {
          final item = items[index];
          return _RequestRow(
            key: Key('requests.row.${item.id}'),
            request: item,
            busy: _busyId == item.id,
            sentBox: _box == FriendRequestsTab.sent,
            onAccept: () => _accept(item),
            onReject: () => _rejectOrCancel(item, cancel: false),
            onCancel: () => _rejectOrCancel(item, cancel: true),
          );
        },
      ),
    );
  }

  Widget _buildEmpty() {
    final received = _box == FriendRequestsTab.received;
    return Center(
      child: Padding(
        padding: EdgeInsets.all(tokens.space20),
        child: EmberEmpty(
          illustration: const ProfileIllustration(ProfileIllustrationKind.notFound),
          title: received ? '还没有人申请加你' : '你还没申请过别人',
          description: received ? '把你的二维码发给朋友吧' : '扫对方的二维码就能发申请',
          actionLabel: received ? '我的二维码' : null,
          actionKey: const Key('requests.empty.qr'),
          onAction: received ? () => context.push('/friends/qr') : null,
        ),
      ),
    );
  }
}

/// 一行申请:头像 + 昵称 + 附言 + 时间;动作按钮单独占一行。
///
/// 为什么动作不挤在右侧一列:2026-12-14 在模拟器上实测到「同意 / 拒绝」放在右侧
/// `Column` 里**看得见、点不到**(按下连 `onTapDown` 都不触发,而同一行布局里的裸按钮
/// 「撤回」正常)。把两个按钮挪到内容下方独立的一行之后,它们的位置只由这一行 Row 的
/// 主轴决定,不再依赖右侧那一列的宽度推导;顺带解决长昵称把按钮挤窄的问题。
class _RequestRow extends StatelessWidget {
  const _RequestRow({
    super.key,
    required this.request,
    required this.busy,
    required this.sentBox,
    required this.onAccept,
    required this.onReject,
    required this.onCancel,
  });

  final FriendRequest request;
  final bool busy;
  final bool sentBox;
  final VoidCallback onAccept;
  final VoidCallback onReject;
  final VoidCallback onCancel;

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    // 收到的看申请人,我发出的看被申请人。
    final peer = sentBox ? request.toUser : request.fromUser;
    final createdAt = request.createdAt;
    return Listener(
      // 临时诊断(见 `_probe`):只观察指针到没到这一行,不参与手势竞技场。
      behavior: HitTestBehavior.opaque,
      onPointerDown: (event) =>
          _probe('pointer down at ${event.position} row=${request.id} sentBox=$sentBox'),
      child: Padding(
        padding: EdgeInsets.symmetric(
          horizontal: tokens.space20,
          vertical: tokens.space12,
        ),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                EmberAvatar(
                  image: (peer.avatarUrl == null || peer.avatarUrl!.isEmpty)
                      ? null
                      : NetworkImage(peer.avatarUrl!),
                  name: peer.nickname,
                  size: EmberComponentSizes.avatarMd,
                ),
                SizedBox(width: tokens.space12),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        peer.nickname,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: AppText.subtitle.copyWith(color: colors.textPrimary),
                      ),
                      if (request.message.isNotEmpty) ...[
                        SizedBox(height: tokens.space4),
                        Text(
                          '「${request.message}」',
                          maxLines: 2,
                          overflow: TextOverflow.ellipsis,
                          style: AppText.caption.copyWith(color: colors.textSecondary),
                        ),
                      ],
                      if (createdAt != null) ...[
                        SizedBox(height: tokens.space4),
                        Text(
                          formatPostTime(createdAt),
                          style: AppText.micro.copyWith(color: colors.textTertiary),
                        ),
                      ],
                    ],
                  ),
                ),
                if (sentBox) ...[
                  SizedBox(width: tokens.space8),
                  EmberButton(
                    key: Key('requests.cancel.${request.id}'),
                    label: '撤回',
                    variant: EmberButtonVariant.text,
                    onPressed: busy ? null : onCancel,
                  ),
                ],
              ],
            ),
            if (!sentBox) ...[
              SizedBox(height: tokens.space8),
              Row(
                mainAxisAlignment: MainAxisAlignment.end,
                children: [
                  EmberButton(
                    key: Key('requests.accept.${request.id}'),
                    label: '同意',
                    variant: EmberButtonVariant.text,
                    onPressed: busy ? null : onAccept,
                  ),
                  SizedBox(width: tokens.space8),
                  EmberButton(
                    key: Key('requests.reject.${request.id}'),
                    label: '拒绝',
                    variant: EmberButtonVariant.text,
                    onPressed: busy ? null : onReject,
                  ),
                ],
              ),
            ],
          ],
        ),
      ),
    );
  }
}

/// 临时诊断开关(2026-12-14,排查「收件箱 同意/拒绝 在模拟器上点不动」用;根因找到后
/// 连 `_probe` 的调用点一起删)。
///
/// 只影响 debug 构建:`kDebugMode` 在 release 下是编译期常量 `false`,整块被裁掉。
/// 用法:模拟器上点一下「同意」,看 `flutter logs` 里有没有这两行 ——
///   `[inbox] pointer down …` = 指针到了这一行(说明列表区域没被别的东西吃掉);
///   `[inbox] accept id=…`    = 按钮的 `onTap` 真的进了处理函数(说明命中与竞技场都没问题)。
/// 只有前者没有后者 ⇒ 按钮那一层的命中 / 手势竞技场有问题。
void _probe(String message) {
  if (kDebugMode) debugPrint('[inbox] $message');
}
