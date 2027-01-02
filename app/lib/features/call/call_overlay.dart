/// 全局语音通话界面(2026-12-31 计划 Task 11)。
///
/// 挂在根组件 [CallOverlayHost](经 `MaterialApp.router` 的 `builder` 包住路由内容):
/// 路由切换不会卸载,所以离开聊天页/切换一级页面不会挂断或丢掉来电。
///
/// - 来电条(incoming):头像/昵称来自服务端回库的 `from_profile`,未知回落 peerId;
///   接听/拒绝两个按钮都有中文可访问名称;
/// - 全屏通话页(inviting/ringingOut/connecting/inCall/ended):状态文案
///   (正在呼叫… / 正在连接… / 通话中 mm:ss / 结束原因)、静音、扬声器、取消/挂断/知道了;
///   页面用 `PopScope(canPop: false)` 拦住返回键与系统手势,只能点挂断/取消;
/// - 失败/后台自动结束等回到 `idle` 时保留一条可关闭的顶部提示(errorText)。
///
/// 全屏通话页通过根 Navigator 推一个路由承载:这样 [PopScope] 才有外层 [ModalRoute] 可注册;
/// 若直接放在 `MaterialApp.builder` 的 Stack 里(builder 在 Navigator 之外),PopScope 是空操作。
/// 状态回到 `idle` 时移除路由,自然回到原页面。
///
/// 视觉只用「余烬 Ember」组件与 token(context.ember / AppText / tokens),不写死颜色与字号,
/// 浅色与深色由主题自动适配。
library;

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../call/call_controller.dart';
import '../../call/call_models.dart';
import '../../core/theme/app_typography.dart';
import '../../core/theme/ember_theme_context.dart';
import '../../core/theme/tokens.g.dart' as tokens;
import '../../core/ui/ember_ui.dart';

/// 根级通话界面宿主:包在路由内容外,负责来电条、结束提示与全屏通话路由。
class CallOverlayHost extends ConsumerStatefulWidget {
  const CallOverlayHost({
    super.key,
    required this.child,
    required this.navigatorKey,
  });

  /// 路由内容(`MaterialApp.router` 的 builder child)。
  final Widget child;

  /// 根 Navigator 的 key(来自 routerProvider 的 routerDelegate.navigatorKey)。
  final GlobalKey<NavigatorState> navigatorKey;

  @override
  ConsumerState<CallOverlayHost> createState() => _CallOverlayHostState();
}

class _CallOverlayHostState extends ConsumerState<CallOverlayHost> {
  Route<void>? _callRoute;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => _scheduleSync());
  }

  @override
  Widget build(BuildContext context) {
    final state = ref.watch(callControllerProvider);
    ref.listen<CallState>(callControllerProvider, (_, _) => _scheduleSync());
    final showIncoming = state.phase == CallPhase.incoming;
    final showNotice = state.phase == CallPhase.idle && state.errorText.isNotEmpty;
    return Stack(
      fit: StackFit.expand,
      children: [
        widget.child,
        if (showIncoming)
          Positioned(
            left: tokens.space16,
            right: tokens.space16,
            bottom: tokens.space24,
            child: SafeArea(child: _IncomingCallBar(state: state)),
          ),
        if (showNotice)
          Positioned(
            top: tokens.space24,
            left: tokens.space16,
            right: tokens.space16,
            child: SafeArea(child: _CallNotice(text: state.errorText)),
          ),
      ],
    );
  }

  void _scheduleSync() {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      _syncRoute(ref.read(callControllerProvider));
    });
  }

  void _syncRoute(CallState state) {
    final showCallScreen = state.phase == CallPhase.inviting ||
        state.phase == CallPhase.ringingOut ||
        state.phase == CallPhase.connecting ||
        state.phase == CallPhase.inCall ||
        state.phase == CallPhase.ended;
    if (showCallScreen) {
      _pushCallRoute();
    } else {
      _removeCallRoute();
    }
  }

  void _pushCallRoute() {
    if (_callRoute != null) return;
    final navigator = widget.navigatorKey.currentState;
    if (navigator == null) return;
    final route = MaterialPageRoute<void>(
      builder: (_) => const CallOverlay(key: Key('call.overlay')),
      fullscreenDialog: true,
    );
    _callRoute = route;
    navigator.push(route).whenComplete(() {
      if (identical(_callRoute, route)) _callRoute = null;
    });
  }

  void _removeCallRoute() {
    final route = _callRoute;
    if (route == null) return;
    _callRoute = null;
    final navigator = widget.navigatorKey.currentState;
    if (navigator == null) return;
    if (route.isCurrent) {
      navigator.pop();
    } else {
      navigator.removeRoute(route);
    }
  }
}

/// 来电条:头像/昵称 + 邀请文案 + 拒绝/接听。
class _IncomingCallBar extends ConsumerWidget {
  const _IncomingCallBar({required this.state});

  final CallState state;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final colors = context.ember;
    final controller = ref.read(callControllerProvider.notifier);
    final peerName = state.displayName;
    final avatarUrl = state.avatarUrl;
    return EmberCard(
      key: const Key('call.incoming'),
      padding: EdgeInsets.all(tokens.space16),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              EmberAvatar(
                image: avatarUrl.isEmpty ? null : NetworkImage(avatarUrl),
                size: EmberComponentSizes.avatarLg,
                name: peerName,
              ),
              SizedBox(width: tokens.space12),
              Expanded(
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      peerName,
                      key: const Key('call.incoming.name'),
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: AppText.subtitle.copyWith(color: colors.textPrimary),
                    ),
                    SizedBox(height: tokens.space4),
                    Text(
                      CallTexts.invitation,
                      style: AppText.caption.copyWith(color: colors.textSecondary),
                    ),
                  ],
                ),
              ),
            ],
          ),
          SizedBox(height: tokens.space12),
          Row(
            children: [
              Expanded(
                child: EmberButton(
                  key: const Key('call.reject'),
                  label: '拒绝',
                  variant: EmberButtonVariant.secondary,
                  semanticsLabel: '拒绝来电',
                  expand: true,
                  onPressed: controller.reject,
                ),
              ),
              SizedBox(width: tokens.space12),
              Expanded(
                child: EmberButton(
                  key: const Key('call.accept'),
                  label: '接听',
                  semanticsLabel: '接听来电',
                  expand: true,
                  onPressed: controller.accept,
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }
}

/// 回到 idle 后保留的顶部提示(权限失败 / 后台自动结束等):可关闭。
class _CallNotice extends ConsumerWidget {
  const _CallNotice({required this.text});

  final String text;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final colors = context.ember;
    final controller = ref.read(callControllerProvider.notifier);
    return EmberCard(
      key: const Key('call.notice'),
      padding: EdgeInsets.symmetric(
        horizontal: tokens.space16,
        vertical: tokens.space8,
      ),
      child: Row(
        children: [
          Expanded(
            child: Text(
              text,
              style: AppText.caption.copyWith(color: colors.textPrimary),
            ),
          ),
          SizedBox(width: tokens.space8),
          EmberButton(
            key: const Key('call.notice.close'),
            label: '知道了',
            variant: EmberButtonVariant.text,
            onPressed: controller.dismiss,
          ),
        ],
      ),
    );
  }
}

/// 全屏通话页:来电接通前/通话中/结束态共用;`PopScope(canPop: false)` 阻止返回退出。
class CallOverlay extends ConsumerStatefulWidget {
  const CallOverlay({super.key});

  @override
  ConsumerState<CallOverlay> createState() => _CallOverlayState();
}

class _CallOverlayState extends ConsumerState<CallOverlay> {
  @override
  void initState() {
    super.initState();
    // 确保全局控制器订阅已建立(provider 非 autoDispose;根级宿主也在 watch,这里兜底)。
    ref.read(callControllerProvider);
  }

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    final state = ref.watch(callControllerProvider);
    final controller = ref.read(callControllerProvider.notifier);
    final isEnded = state.phase == CallPhase.ended;
    final showCallControls =
        state.phase == CallPhase.connecting || state.phase == CallPhase.inCall;
    final ringingOut =
        state.phase == CallPhase.inviting || state.phase == CallPhase.ringingOut;
    final peerName = state.displayName;
    final avatarUrl = state.avatarUrl;
    return PopScope(
      canPop: false,
      child: Scaffold(
        backgroundColor: colors.surfacePage,
        body: SafeArea(
          child: Padding(
            padding: EdgeInsets.symmetric(
              horizontal: tokens.space24,
              vertical: tokens.space24,
            ),
            child: Column(
              children: [
                const Spacer(),
                EmberAvatar(
                  image: avatarUrl.isEmpty ? null : NetworkImage(avatarUrl),
                  size: EmberComponentSizes.avatarHero,
                  name: peerName,
                ),
                SizedBox(height: tokens.space20),
                Text(
                  peerName,
                  key: const Key('call.peerName'),
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: AppText.title.copyWith(color: colors.textPrimary),
                ),
                SizedBox(height: tokens.space8),
                Text(
                  _statusTextOf(state),
                  key: const Key('call.status'),
                  textAlign: TextAlign.center,
                  style: AppText.body.copyWith(color: colors.textSecondary),
                ),
                if (showCallControls) ...[
                  SizedBox(height: tokens.space32),
                  Row(
                    children: [
                      Expanded(
                        child: EmberButton(
                          key: const Key('call.mute'),
                          label: state.muted ? '取消静音' : '静音',
                          variant: state.muted
                              ? EmberButtonVariant.primary
                              : EmberButtonVariant.secondary,
                          expand: true,
                          onPressed: controller.toggleMute,
                        ),
                      ),
                      SizedBox(width: tokens.space12),
                      Expanded(
                        child: EmberButton(
                          key: const Key('call.speaker'),
                          label: state.speakerOn ? '听筒' : '扬声器',
                          variant: state.speakerOn
                              ? EmberButtonVariant.primary
                              : EmberButtonVariant.secondary,
                          expand: true,
                          onPressed: controller.toggleSpeaker,
                        ),
                      ),
                    ],
                  ),
                ],
                const Spacer(),
                if (isEnded)
                  EmberButton(
                    key: const Key('call.dismiss'),
                    label: '知道了',
                    expand: true,
                    onPressed: controller.dismiss,
                  )
                else
                  EmberButton(
                    key: const Key('call.hangup'),
                    label: ringingOut ? '取消' : '挂断',
                    variant: EmberButtonVariant.danger,
                    expand: true,
                    onPressed: controller.hangUp,
                  ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

String _statusTextOf(CallState state) {
  switch (state.phase) {
    case CallPhase.inviting:
    case CallPhase.ringingOut:
      return CallTexts.calling;
    case CallPhase.connecting:
      return CallTexts.connecting;
    case CallPhase.inCall:
      return '通话中 ${_formatElapsed(state.elapsedSeconds)}';
    case CallPhase.ended:
      return state.errorText.isNotEmpty ? state.errorText : CallTexts.ended;
    case CallPhase.idle:
    case CallPhase.incoming:
      return '';
  }
}

String _formatElapsed(int seconds) {
  final total = seconds < 0 ? 0 : seconds;
  final minutes = total ~/ 60;
  final secs = total % 60;
  return '${minutes.toString().padLeft(2, '0')}:${secs.toString().padLeft(2, '0')}';
}
