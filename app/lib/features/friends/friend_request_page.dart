import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:phosphor_glyphs/phosphor_glyphs.dart';

import '../../core/api_exception.dart';
import '../../core/theme/app_typography.dart';
import '../../core/theme/ember_theme_context.dart';
import '../../core/theme/tokens.g.dart' as tokens;
import '../../core/ui/ember_ui.dart';
import '../profile/widgets/profile_illustration.dart';
import 'friends_repository.dart';
import 'models.dart';

/// 业务码(口径见 `docs/api/errors.md`;这里只用到这四个)。
const int qrInviteInvalidCode = 40007;
const int friendRequestConflictCode = 40903;
const int friendRequestDailyLimitCode = 42905;
const int friendRequestCooldownCode = 42906;

/// 发送好友申请页(`/friends/request?payload=…`,计划 Task 14)。
///
/// 进页先 `POST /friends/qr/resolve` 拿到「对方是谁 + 我们现在什么关系」,再按
/// `relation` 决定按钮说什么:
///
/// | relation | 按钮 | 能不能点 |
/// |---|---|---|
/// | `none` | 「发送好友申请」 | 能 |
/// | `pending_out` | 「已发送,等待对方同意」 | 不能 |
/// | `pending_in` | 「对方已申请你,去处理」 | 能(去收件箱) |
/// | `matched` | 「你们已经是好友」+「去聊天」 | 能(进聊天页) |
/// | `self` | 「这是你自己的二维码」 | 不能 |
///
/// 错误按契约翻成人话:`40007` → 让对方刷新二维码;`40903` → 刷新关系状态;
/// `42905` / `42906` → 按 `Retry-After` 倒计时(倒计时期间按钮置灰)。
/// **未知业务码一律回落到通用文案**,不崩不空白(issue #819 第 3 条纪律)。
class FriendRequestPage extends ConsumerStatefulWidget {
  /// 构造申请页。
  ///
  /// 参数说明:
  /// - [payload]:扫到的二维码内容(原样回传,不解析)。
  /// - [onSent]:发送成功后的去向,缺省跳发件箱;测试注入空实现,免得为一次跳转
  ///   搭一整棵路由。
  const FriendRequestPage({super.key, required this.payload, this.onSent});

  /// 二维码内容。
  final String payload;

  /// 发送成功后的回调;`null` 时跳 `/friends/requests`。
  final VoidCallback? onSent;

  @override
  ConsumerState<FriendRequestPage> createState() => _FriendRequestPageState();
}

class _FriendRequestPageState extends ConsumerState<FriendRequestPage> {
  final _message = TextEditingController();

  QrTarget? _target;
  Object? _error;
  bool _loading = true;
  bool _sending = false;

  /// 附言里是否含违规词之类的服务端拒绝(`422` + `42201`),文案落到输入框下方。
  String? _sendError;

  /// 429 的冷却剩余秒数(来自 `Retry-After`);> 0 时发送按钮置灰。
  int _cooldown = 0;
  Timer? _cooldownTicker;

  @override
  void initState() {
    super.initState();
    _resolve();
  }

  @override
  void dispose() {
    _cooldownTicker?.cancel();
    _message.dispose();
    super.dispose();
  }

  /// 解析二维码(不写库,可反复调用)。
  Future<void> _resolve() async {
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final target = await ref.read(friendsRepositoryProvider).resolveQr(widget.payload);
      if (!mounted) return;
      setState(() {
        _target = target;
        _loading = false;
      });
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _error = error;
        _loading = false;
      });
    }
  }

  /// 发申请。
  Future<void> _send() async {
    if (_sending || _cooldown > 0) return;
    setState(() {
      _sending = true;
      _sendError = null;
    });
    try {
      await ref
          .read(friendsRepositoryProvider)
          .createRequest(widget.payload, message: _message.text);
      if (!mounted) return;
      EmberToast.show(context, '申请已发送');
      final onSent = widget.onSent;
      if (onSent != null) {
        onSent();
      } else {
        // 发完直接去发件箱:留在扫码页会重新拉起相机,体验上等于「又扫一次」。
        context.go('/friends/requests');
      }
    } on ApiException catch (error) {
      if (!mounted) return;
      _handleSendError(error);
    } finally {
      if (mounted) setState(() => _sending = false);
    }
  }

  /// 把发送失败按业务码分流(契约 `docs/api/discovery.md` §3.13 的错误表)。
  void _handleSendError(ApiException error) {
    switch (error.code) {
      case friendRequestDailyLimitCode:
        EmberToast.show(context, '今天的申请次数用完了,明天再来');
        _startCooldown(error.retryAfter);
      case friendRequestCooldownCode:
        EmberToast.show(context, '对方刚拒绝过你,过一会儿再试');
        _startCooldown(error.retryAfter);
      case friendRequestConflictCode:
        // 关系变了(已配对 / 已有待处理 / 被拉黑):刷新一次关系状态,不重试发送。
        EmberToast.show(context, '你们现在不能加好友,已刷新关系状态');
        unawaited(_resolve());
      case qrInviteInvalidCode:
        setState(() => _sendError = '二维码已失效,让对方刷新二维码');
      default:
        // 未知业务码 + 网络错误一律通用文案。
        setState(() => _sendError = error.message);
    }
  }

  /// 起 `Retry-After` 倒计时;没给秒数就不硬等(按钮保持可点)。
  void _startCooldown(Duration? retryAfter) {
    final seconds = retryAfter?.inSeconds ?? 0;
    if (seconds <= 0) return;
    _cooldownTicker?.cancel();
    setState(() => _cooldown = seconds);
    _cooldownTicker = Timer.periodic(const Duration(seconds: 1), (_) {
      if (!mounted) return;
      setState(() => _cooldown = _cooldown > 0 ? _cooldown - 1 : 0);
      if (_cooldown == 0) _cooldownTicker?.cancel();
    });
  }

  @override
  Widget build(BuildContext context) {
    return EmberPageScaffold(
      title: '发送好友申请',
      backKey: const Key('request.back'),
      body: _buildBody(),
    );
  }

  Widget _buildBody() {
    if (_loading) return const Center(child: CircularProgressIndicator());
    final error = _error;
    if (error != null) {
      final notFound = error is ApiException && error.statusCode == 404;
      return Center(
        child: Padding(
          padding: EdgeInsets.all(tokens.space20),
          child: EmberEmpty(
            illustration: ProfileIllustration(
              notFound ? ProfileIllustrationKind.notFound : ProfileIllustrationKind.loadFailed,
            ),
            title: notFound ? '这个账号已经不在了' : '二维码打不开',
            // 40007 不区分「过期 / 签名不对 / 格式不认识」(契约如此),统一让对方刷新。
            description: error is ApiException && error.code == qrInviteInvalidCode
                ? '二维码已失效,让对方刷新二维码'
                : apiMessageOf(error),
            actionLabel: notFound ? null : '重试',
            actionKey: const Key('request.retry'),
            onAction: notFound ? null : _resolve,
          ),
        ),
      );
    }

    final target = _target;
    if (target == null) return const SizedBox.shrink();
    final colors = context.ember;
    return ListView(
      padding: EdgeInsets.only(top: tokens.space16, bottom: tokens.space32),
      children: [
        EmberCard(
          child: Column(
            children: [
              EmberAvatar(
                image: (target.avatarUrl == null || target.avatarUrl!.isEmpty)
                    ? null
                    : NetworkImage(target.avatarUrl!),
                name: target.nickname,
                size: EmberComponentSizes.avatarHero,
              ),
              SizedBox(height: tokens.space16),
              Text(
                target.nickname,
                key: const Key('request.nickname'),
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: AppText.title.copyWith(color: colors.textPrimary),
              ),
              SizedBox(height: tokens.space4),
              Text(
                _relationHint(target.relation),
                key: const Key('request.relation'),
                textAlign: TextAlign.center,
                style: AppText.caption.copyWith(color: colors.textSecondary),
              ),
            ],
          ),
        ),
        if (target.relation.canRequest) ...[
          SizedBox(height: tokens.space16),
          EmberCard(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  '附言(可不填)',
                  style: AppText.caption.copyWith(color: colors.textSecondary),
                ),
                SizedBox(height: tokens.space8),
                EmberField(
                  fieldKey: const Key('request.message'),
                  controller: _message,
                  placeholder: '说点什么,让对方知道你是谁',
                  maxLength: 100,
                  maxLines: 3,
                ),
                if (_sendError != null) ...[
                  SizedBox(height: tokens.space8),
                  Text(
                    _sendError!,
                    key: const Key('request.error'),
                    style: TextStyle(
                      fontSize: tokens.fontSizeCaption,
                      height: tokens.fontLineHeightCaption,
                      color: colors.statusDanger,
                    ),
                  ),
                ],
              ],
            ),
          ),
        ],
        SizedBox(height: tokens.space24),
        _buildAction(target),
      ],
    );
  }

  /// 底部主操作:按钮文案与可点性都由 `relation` 决定。
  Widget _buildAction(QrTarget target) {
    final colors = context.ember;
    switch (target.relation) {
      case FriendRelation.none:
        return Column(
          children: [
            EmberButton(
              key: const Key('request.send'),
              label: '发送好友申请',
              expand: true,
              loading: _sending,
              onPressed: _cooldown > 0 ? null : _send,
            ),
            if (_cooldown > 0) ...[
              SizedBox(height: tokens.space8),
              Text(
                '${_cooldownText(_cooldown)}后再试',
                key: const Key('request.cooldown'),
                textAlign: TextAlign.center,
                style: AppText.caption.copyWith(color: colors.textSecondary),
              ),
            ],
          ],
        );
      case FriendRelation.pendingOut:
        return EmberButton(
          key: const Key('request.send'),
          label: '已发送,等待对方同意',
          expand: true,
          onPressed: null,
        );
      case FriendRelation.pendingIn:
        return EmberButton(
          key: const Key('request.openInbox'),
          label: '对方已申请你,去处理',
          expand: true,
          onPressed: () => context.push('/friends/requests'),
        );
      case FriendRelation.matched:
        return EmberButton(
          key: const Key('request.openChat'),
          label: '你们已经是好友,去聊天',
          expand: true,
          onPressed: () => context.push('/chat/u${target.userId}'),
        );
      case FriendRelation.self:
        return EmberButton(
          key: const Key('request.send'),
          label: '这是你自己的二维码',
          expand: true,
          onPressed: null,
        );
      case FriendRelation.unknown:
        return EmberButton(
          key: const Key('request.send'),
          label: '暂时无法判断你们的关系',
          expand: true,
          onPressed: null,
        );
    }
  }
}

/// `relation` 的一句解释(卡片副标题)。
///
/// 参数说明:
/// - [relation]:解析出的关系。
///
/// 返回参数:可直接展示的中文。
String _relationHint(FriendRelation relation) => switch (relation) {
      FriendRelation.none => '你们还不是好友,发一条申请试试',
      FriendRelation.pendingOut => '你已经申请过了,等对方同意',
      FriendRelation.pendingIn => '对方申请加你为好友,去收件箱处理',
      FriendRelation.matched => '你们已经是好友了',
      FriendRelation.self => '这是你自己的二维码',
      FriendRelation.unknown => '暂时无法判断你们的关系',
    };

/// 冷却剩余秒数 → 人话(「24 小时」/「5 分 30 秒」/「9 秒」)。
///
/// 参数说明:
/// - [seconds]:剩余秒数。
///
/// 返回参数:可直接拼进「X 后再试」的片段。
String _cooldownText(int seconds) {
  if (seconds >= 3600) {
    final hours = seconds ~/ 3600;
    final minutes = (seconds % 3600) ~/ 60;
    return minutes == 0 ? '$hours 小时' : '$hours 小时 $minutes 分';
  }
  if (seconds >= 60) {
    final minutes = seconds ~/ 60;
    final rest = seconds % 60;
    return rest == 0 ? '$minutes 分' : '$minutes 分 $rest 秒';
  }
  return '$seconds 秒';
}
