/// App 全局语音通话控制器(2026-12-31 计划 Task 10)。
///
/// 与 Web `callStore` 同构的状态机:`idle → inviting → ringingOut → connecting → inCall → ended`,
/// 被叫 `idle → incoming → connecting → inCall → ended`。IM 事件订阅、权限/凭证、媒体生命周期、
/// 超时定时器、应用生命周期都在这里收口;聊天页只触发 `startCall`,界面只读 [CallState]。
library;

import 'dart:async';
import 'dart:math';

import 'package:flutter/widgets.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../im/im_client.dart';
import '../im/im_manager.dart';
import 'call_media_engine.dart';
import 'call_models.dart';
import 'turn_credentials.dart';

/// 响铃本地保险:服务端 30 秒超时,客户端多等 5 秒兜底。
const Duration callRingTimeout = Duration(seconds: 35);

/// 接听后建连超时:20 秒未 connected 就发 `call_end` 并结束。
const Duration callConnectTimeout = Duration(seconds: 20);

/// 生成 32 位小写十六进制通话 id(Random.secure 16 字节转 hex)。
String generateCallId() {
  final random = Random.secure();
  final buffer = StringBuffer();
  for (var i = 0; i < 16; i++) {
    buffer.write(random.nextInt(256).toRadixString(16).padLeft(2, '0'));
  }
  return buffer.toString();
}

/// 平台是否支持语音通话(移动端默认真;测试可 override 成 false 验证不支持路径)。
final callPlatformSupportedProvider = Provider<bool>((ref) => true);

/// 通话 id 生成器(测试 override 成固定值便于断言)。默认 [generateCallId]。
final callIdGeneratorProvider = Provider<String Function()>((ref) => generateCallId);

/// 全局通话控制器;挂在根级组件上,不随页面销毁。
final callControllerProvider = NotifierProvider<CallController, CallState>(
  CallController.new,
);

enum _CallAction { end, cancel, reject }

enum _StartStage { cred, mic, invite }

enum _AcceptStage { cred, mic, accept }

class CallController extends Notifier<CallState> {
  ImClient? _client;
  CallMediaEngine? _media;
  StreamSubscription<ImEvent>? _subscription;
  AppLifecycleListener? _lifecycle;
  Timer? _ringTimer;
  Timer? _connectTimer;
  Timer? _elapsedTimer;
  final Map<String, List<Map<String, dynamic>>> _pendingSignals = {};
  bool _signalDraining = false;
  bool _starting = false;
  bool _accepting = false;
  bool _disposed = false;

  /// 递增代际:每次开始/结束/清理都推进,异步回调回来时代际不同就丢弃。
  int _epoch = 0;

  @override
  CallState build() {
    final client = ref.watch(imClientProvider);
    final supported = ref.watch(callPlatformSupportedProvider);
    _disposed = false;
    _client = client;
    final subscription = client.events.listen(_onEvent);
    final lifecycle = AppLifecycleListener(onStateChange: handleLifecycleState);
    _subscription = subscription;
    _lifecycle = lifecycle;
    ref.onDispose(() {
      _disposed = true;
      _epoch++;
      unawaited(subscription.cancel());
      lifecycle.dispose();
      if (identical(_subscription, subscription)) _subscription = null;
      if (identical(_lifecycle, lifecycle)) _lifecycle = null;
      _starting = false;
      _accepting = false;
      _releaseCallResources();
    });
    return CallState(supported: supported);
  }

  /// 发起呼叫(聊天页电话入口)。
  ///
  /// 流程:校验 → 取 TURN 凭证 → 生成 callId → 创建媒体引擎 → 申请麦克风并采集 →
  /// `call_invite`(等 5 秒 ack 由 IM 客户端兜底)→ `ringingOut`。任一失败回 `idle`
  /// 并给中文 [CallState.errorText](权限拒绝显示「需要麦克风权限」)。
  Future<void> startCall(String peerId) async {
    if (!state.supported) {
      state = state.copyWith(phase: CallPhase.idle, errorText: CallTexts.unsupported);
      return;
    }
    if (state.phase != CallPhase.idle || _starting) return;
    final client = _client;
    if (peerId.isEmpty || client == null) {
      state = state.copyWith(errorText: CallTexts.actionFailed);
      return;
    }
    if (_isSelfPeer(peerId)) {
      state = state.copyWith(errorText: CallTexts.selfCall);
      return;
    }
    _starting = true;
    final myEpoch = ++_epoch;
    _releaseCallResources();
    state = state.copyWith(
      phase: CallPhase.inviting,
      callId: '',
      peerId: peerId,
      peerProfile: null,
      direction: CallDirection.outgoing,
      endReason: null,
      errorText: '',
      muted: false,
      speakerOn: false,
      elapsedSeconds: 0,
    );
    var stage = _StartStage.cred;
    try {
      final creds = await ref.read(turnCredentialsProvider).fetch();
      if (myEpoch != _epoch || state.phase != CallPhase.inviting) return;
      final id = ref.read(callIdGeneratorProvider)();
      state = state.copyWith(callId: id);
      stage = _StartStage.mic;
      final media = ref.read(callMediaFactoryProvider)(creds, _callbacksFor(id, myEpoch));
      _media = media;
      await media.requestMicrophone();
      if (myEpoch != _epoch || state.phase != CallPhase.inviting) return;
      stage = _StartStage.invite;
      await client.inviteCall(to: peerId, callId: id);
      if (myEpoch != _epoch || state.phase != CallPhase.inviting) return;
      state = state.copyWith(phase: CallPhase.ringingOut);
      _startRingTimer();
    } catch (error) {
      if (myEpoch != _epoch) return;
      final text = error is CallMediaUnsupportedException
          ? CallTexts.unsupported
          : stage == _StartStage.mic
              ? CallTexts.micPermission
              : stage == _StartStage.cred
                  ? CallTexts.connectFailed
                  : CallTexts.actionFailed;
      _epoch++;
      _releaseCallResources();
      _setIdleState(text);
    } finally {
      _starting = false;
    }
  }

  /// 接听当前来电:先取凭证与申请麦克风,再 `call_accept`;失败改发 `call_reject`。
  Future<void> accept() async {
    final client = _client;
    if (state.phase != CallPhase.incoming || _accepting || client == null) return;
    final id = state.callId;
    if (id.isEmpty) return;
    final myEpoch = _epoch;
    _accepting = true;
    var stage = _AcceptStage.cred;
    try {
      final creds = await ref.read(turnCredentialsProvider).fetch();
      if (!_isCurrent(id, myEpoch) || state.phase != CallPhase.incoming) return;
      stage = _AcceptStage.mic;
      final media = ref.read(callMediaFactoryProvider)(creds, _callbacksFor(id, myEpoch));
      _media = media;
      await media.requestMicrophone();
      if (!_isCurrent(id, myEpoch) || state.phase != CallPhase.incoming) return;
      stage = _AcceptStage.accept;
      await client.acceptCall(callId: id);
      if (!_isCurrent(id, myEpoch) || state.phase != CallPhase.incoming) return;
      _clearRingTimer();
      state = state.copyWith(phase: CallPhase.connecting);
      _startConnectTimer();
      unawaited(_drainSignals(id));
    } catch (error) {
      if (!_isCurrent(id, myEpoch)) return;
      final text = error is CallMediaUnsupportedException
          ? CallTexts.unsupported
          : stage == _AcceptStage.mic
              ? CallTexts.micPermissionForAccept
              : stage == _AcceptStage.cred
                  ? CallTexts.connectFailed
                  : CallTexts.actionFailed;
      _epoch++;
      _releaseCallResources();
      _setIdleState(text);
      _fireAndForget(() => client.rejectCall(callId: id));
    } finally {
      _accepting = false;
    }
  }

  /// 拒绝当前来电(被叫,ringing 阶段)。
  void reject() {
    if (state.phase != CallPhase.incoming) return;
    _finishCallLocally(
      state.callId,
      _CallAction.reject,
      CallEndReason.rejected,
      CallTexts.rejected,
      backToIdle: false,
    );
  }

  /// 取消呼叫(主叫,ringingOut 阶段)。
  void cancel() {
    if (state.phase != CallPhase.ringingOut) return;
    _finishCallLocally(
      state.callId,
      _CallAction.cancel,
      CallEndReason.cancelled,
      CallTexts.cancelled,
      backToIdle: false,
    );
  }

  /// 挂断/取消的统一入口(界面挂断按钮;也会被音频中断与后台生命周期调用)。
  void hangUp() {
    final phase = state.phase;
    if (phase == CallPhase.inviting) {
      final id = state.callId;
      if (id.isNotEmpty) {
        _finishCallLocally(
          id,
          _CallAction.cancel,
          CallEndReason.cancelled,
          CallTexts.cancelled,
          backToIdle: false,
        );
      } else {
        _epoch++;
        _releaseCallResources();
        _setIdleState(CallTexts.cancelled, CallEndReason.cancelled);
      }
      return;
    }
    if (phase == CallPhase.ringingOut) {
      cancel();
      return;
    }
    if (phase == CallPhase.incoming) {
      reject();
      return;
    }
    if (phase != CallPhase.connecting && phase != CallPhase.inCall) return;
    _finishCallLocally(
      state.callId,
      _CallAction.end,
      CallEndReason.hangup,
      CallTexts.ended,
      backToIdle: false,
    );
  }

  /// 静音开关:只改本地音轨(由媒体引擎执行),不中断连接。
  void toggleMute() {
    if (state.phase == CallPhase.idle || state.phase == CallPhase.ended) return;
    final next = !state.muted;
    state = state.copyWith(muted: next);
    final media = _media;
    if (media != null) {
      _fireAndForget(() => media.setMuted(next));
    }
  }

  /// 扬声器/听筒切换:状态先落 UI,路由切换交给媒体引擎(失败不阻塞)。
  void toggleSpeaker() {
    if (state.phase == CallPhase.idle || state.phase == CallPhase.ended) return;
    final next = !state.speakerOn;
    state = state.copyWith(speakerOn: next);
    final media = _media;
    if (media != null) {
      _fireAndForget(() => media.setSpeakerphone(next));
    }
  }

  /// 关闭结束页/结束提示,回到干净的 `idle`。
  void dismiss() {
    _epoch++;
    _starting = false;
    _accepting = false;
    _releaseCallResources();
    _setIdleState('');
  }

  /// 应用生命周期映射(设计 §9.3):`paused`/`hidden`/`detached` 结束在途通话并释放媒体;
  /// 仅 `incoming` 自动 `call_reject` 并清理;`inactive`(权限弹窗)不处理。
  void handleLifecycleState(AppLifecycleState lifecycleState) {
    if (lifecycleState != AppLifecycleState.paused &&
        lifecycleState != AppLifecycleState.hidden &&
        lifecycleState != AppLifecycleState.detached) {
      return;
    }
    final phase = state.phase;
    if (phase == CallPhase.idle || phase == CallPhase.ended) return;
    final id = state.callId;
    if (id.isEmpty) {
      _epoch++;
      _releaseCallResources();
      _setIdleState(CallTexts.hangup, CallEndReason.hangup);
      return;
    }
    if (phase == CallPhase.inCall || phase == CallPhase.connecting) {
      _finishCallLocally(
        id,
        _CallAction.end,
        CallEndReason.hangup,
        CallTexts.ended,
        backToIdle: true,
      );
    } else if (phase == CallPhase.ringingOut || phase == CallPhase.inviting) {
      _finishCallLocally(
        id,
        _CallAction.cancel,
        CallEndReason.cancelled,
        CallTexts.cancelled,
        backToIdle: true,
      );
    } else if (phase == CallPhase.incoming) {
      _finishCallLocally(
        id,
        _CallAction.reject,
        CallEndReason.rejected,
        CallTexts.rejected,
        backToIdle: true,
      );
    }
  }

  void _onEvent(ImEvent event) {
    switch (event) {
      case ImCallIncoming():
        _handleIncoming(event);
      case ImCallAnswered():
        _handleAnswered(event);
      case ImCallSignal():
        _handleSignal(event);
      case ImCallEnded():
        _handleEnded(event);
      case ImNewMessage() ||
            ImConversationsChanged() ||
            ImMessageRevoked() ||
            ImPeerRead() ||
            ImSelfRead() ||
            ImConversationDeleted() ||
            ImTyping() ||
            ImSigExpired() ||
            ImKickedOffline():
        break;
    }
  }

  void _handleIncoming(ImCallIncoming event) {
    final id = event.callId;
    if (id.isEmpty) return;
    final client = _client;
    if (_isAppBackgrounded()) {
      // 后台收到来电:不展示来电 UI,尽力自动拒绝(设计 §9.2/§9.5)。
      if (client != null) {
        _fireAndForget(() => client.rejectCall(callId: id));
      }
      return;
    }
    if (state.phase != CallPhase.idle) return;
    _epoch++;
    _releaseCallResources();
    state = state.copyWith(
      phase: CallPhase.incoming,
      callId: id,
      peerId: event.from,
      peerProfile: event.fromProfile,
      direction: CallDirection.incoming,
      endReason: null,
      errorText: '',
      muted: false,
      speakerOn: false,
      elapsedSeconds: 0,
    );
    _startRingTimer();
  }

  Future<void> _handleAnswered(ImCallAnswered event) async {
    final id = event.callId;
    if (id.isEmpty || id != state.callId || state.phase != CallPhase.ringingOut) return;
    final client = _client;
    final media = _media;
    if (client == null || media == null) return;
    final myEpoch = _epoch;
    _clearRingTimer();
    state = state.copyWith(phase: CallPhase.connecting);
    _startConnectTimer();
    try {
      final offerSdp = await media.createOffer();
      if (!_isCurrent(id, myEpoch) || state.phase != CallPhase.connecting) return;
      _fireAndForget(
        () => client.sendCallSignal(callId: id, signal: {'kind': 'offer', 'sdp': offerSdp}),
      );
      unawaited(_drainSignals(id));
    } catch (_) {
      if (_isCurrent(id, myEpoch)) {
        _finishCallLocally(
          id,
          _CallAction.end,
          CallEndReason.timeout,
          CallTexts.connectFailed,
          backToIdle: false,
        );
      }
    }
  }

  void _handleSignal(ImCallSignal event) {
    final id = event.callId;
    if (id.isEmpty || id != state.callId) return;
    if (state.phase == CallPhase.idle || state.phase == CallPhase.ended) return;
    final queue = _pendingSignals.putIfAbsent(id, () => <Map<String, dynamic>>[]);
    queue.add(Map<String, dynamic>.from(event.signal));
    if (state.phase == CallPhase.connecting || state.phase == CallPhase.inCall) {
      unawaited(_drainSignals(id));
    }
  }

  void _handleEnded(ImCallEnded event) {
    final id = event.callId;
    if (id.isEmpty || id != state.callId) return;
    if (state.phase == CallPhase.idle || state.phase == CallPhase.ended) return;
    final direction = state.direction;
    final reason = CallEndReason.fromWire(event.reason);
    _epoch++;
    _releaseCallResources();
    state = state.copyWith(
      phase: CallPhase.ended,
      endReason: reason,
      errorText: callEndedText(reason, direction),
      muted: false,
      speakerOn: false,
      elapsedSeconds: 0,
    );
  }

  Future<void> _drainSignals(String id) async {
    if (_signalDraining) return;
    _signalDraining = true;
    final activeEpoch = _epoch;
    try {
      while (true) {
        if (!_isCurrent(id, activeEpoch)) break;
        if (state.phase != CallPhase.connecting && state.phase != CallPhase.inCall) break;
        final queue = _pendingSignals[id];
        if (queue == null || queue.isEmpty) break;
        final next = queue.removeAt(0);
        await _processSignal(id, next);
      }
    } finally {
      _signalDraining = false;
      final queue = _pendingSignals[id];
      if (_isCurrent(id, activeEpoch) &&
          (state.phase == CallPhase.connecting || state.phase == CallPhase.inCall) &&
          queue != null &&
          queue.isNotEmpty) {
        unawaited(_drainSignals(id));
      }
    }
  }

  Future<void> _processSignal(String id, Map<String, dynamic> signal) async {
    final client = _client;
    final media = _media;
    if (client == null || media == null) return;
    final activeEpoch = _epoch;
    final kind = signal['kind'];
    if (kind == 'offer') {
      if (state.direction != CallDirection.incoming) return;
      final sdp = signal['sdp'];
      if (sdp is! String || sdp.isEmpty) return;
      try {
        final answer = await media.createAnswer(sdp);
        if (!_isCurrent(id, activeEpoch)) return;
        if (state.phase != CallPhase.connecting && state.phase != CallPhase.inCall) return;
        _fireAndForget(
          () => client.sendCallSignal(callId: id, signal: {'kind': 'answer', 'sdp': answer}),
        );
      } catch (_) {
        if (_isCurrent(id, activeEpoch)) {
          _finishCallLocally(
            id,
            _CallAction.end,
            CallEndReason.timeout,
            CallTexts.connectFailed,
            backToIdle: false,
          );
        }
      }
      return;
    }
    if (kind == 'answer') {
      if (state.direction != CallDirection.outgoing) return;
      final sdp = signal['sdp'];
      if (sdp is! String || sdp.isEmpty || state.phase != CallPhase.connecting) return;
      try {
        await media.setRemoteAnswer(sdp);
      } catch (_) {
        if (_isCurrent(id, activeEpoch)) {
          _finishCallLocally(
            id,
            _CallAction.end,
            CallEndReason.timeout,
            CallTexts.connectFailed,
            backToIdle: false,
          );
        }
      }
      return;
    }
    if (kind == 'candidate') {
      final raw = signal['candidate'];
      if (raw is! Map) return;
      try {
        await media.addRemoteCandidate(Map<String, dynamic>.from(raw));
      } catch (_) {
        // 候选是可丢信号:失败不结束通话
      }
    }
  }

  CallMediaCallbacks _callbacksFor(String callId, int epoch) {
    return CallMediaCallbacks(
      onLocalCandidate: (candidate) {
        if (!_isCurrent(callId, epoch)) return;
        if (state.phase != CallPhase.connecting && state.phase != CallPhase.inCall) return;
        if (candidate.isEmpty) return;
        final client = _client;
        if (client == null) return;
        _fireAndForget(
          () => client.sendCallSignal(
            callId: callId,
            signal: {'kind': 'candidate', 'candidate': candidate},
          ),
        );
      },
      onConnectionState: (connectionState) =>
          _handleConnectionState(callId, epoch, connectionState),
      onAudioInterrupted: () => _handleAudioInterrupted(callId, epoch),
    );
  }

  void _handleConnectionState(String callId, int epoch, CallConnectionState connectionState) {
    if (!_isCurrent(callId, epoch)) return;
    if (connectionState == CallConnectionState.connected) {
      if (state.phase != CallPhase.connecting) return;
      _clearConnectTimer();
      state = state.copyWith(phase: CallPhase.inCall, elapsedSeconds: 0);
      _startElapsedTimer();
      return;
    }
    if (connectionState == CallConnectionState.failed) {
      if (state.phase == CallPhase.connecting) {
        _finishCallLocally(
          callId,
          _CallAction.end,
          CallEndReason.timeout,
          CallTexts.connectFailed,
          backToIdle: false,
        );
      } else if (state.phase == CallPhase.inCall) {
        _finishCallLocally(
          callId,
          _CallAction.end,
          CallEndReason.peerDisconnected,
          CallTexts.peerDisconnected,
          backToIdle: false,
        );
      }
    }
  }

  void _handleAudioInterrupted(String callId, int epoch) {
    if (!_isCurrent(callId, epoch)) return;
    if (state.phase == CallPhase.connecting) {
      _finishCallLocally(
        callId,
        _CallAction.end,
        CallEndReason.timeout,
        CallTexts.connectFailed,
        backToIdle: false,
      );
    } else if (state.phase == CallPhase.inCall) {
      _finishCallLocally(
        callId,
        _CallAction.end,
        CallEndReason.peerDisconnected,
        CallTexts.peerDisconnected,
        backToIdle: false,
      );
    }
  }

  void _finishCallLocally(
    String id,
    _CallAction action,
    CallEndReason reason,
    String text, {
    required bool backToIdle,
  }) {
    if (id.isEmpty || state.callId != id) return;
    final client = _client;
    _epoch++;
    _releaseCallResources();
    if (backToIdle) {
      state = state.copyWith(
        phase: CallPhase.idle,
        callId: '',
        peerId: '',
        peerProfile: null,
        direction: null,
        endReason: reason,
        errorText: text,
        muted: false,
        speakerOn: false,
        elapsedSeconds: 0,
      );
    } else {
      state = state.copyWith(
        phase: CallPhase.ended,
        endReason: reason,
        errorText: text,
        muted: false,
        speakerOn: false,
        elapsedSeconds: 0,
      );
    }
    if (client != null) {
      _fireAndForget(() {
        switch (action) {
          case _CallAction.end:
            return client.endCall(callId: id);
          case _CallAction.cancel:
            return client.cancelCall(callId: id);
          case _CallAction.reject:
            return client.rejectCall(callId: id);
        }
      });
    }
  }

  void _startRingTimer() {
    _clearRingTimer();
    _ringTimer = Timer(callRingTimeout, () {
      _ringTimer = null;
      if (state.phase != CallPhase.ringingOut && state.phase != CallPhase.incoming) return;
      final direction = state.direction;
      _epoch++;
      _releaseCallResources();
      state = state.copyWith(
        phase: CallPhase.ended,
        endReason: CallEndReason.timeout,
        errorText: direction == CallDirection.incoming
            ? CallTexts.missed
            : CallTexts.notAnswered,
        muted: false,
        speakerOn: false,
        elapsedSeconds: 0,
      );
    });
  }

  void _startConnectTimer() {
    _clearConnectTimer();
    _connectTimer = Timer(callConnectTimeout, () {
      _connectTimer = null;
      if (state.phase != CallPhase.connecting || state.callId.isEmpty) return;
      _finishCallLocally(
        state.callId,
        _CallAction.end,
        CallEndReason.timeout,
        CallTexts.connectFailed,
        backToIdle: false,
      );
    });
  }

  void _startElapsedTimer() {
    _clearElapsedTimer();
    _elapsedTimer = Timer.periodic(const Duration(seconds: 1), (_) {
      if (state.phase != CallPhase.inCall) return;
      state = state.copyWith(elapsedSeconds: state.elapsedSeconds + 1);
    });
  }

  void _clearRingTimer() {
    _ringTimer?.cancel();
    _ringTimer = null;
  }

  void _clearConnectTimer() {
    _connectTimer?.cancel();
    _connectTimer = null;
  }

  void _clearElapsedTimer() {
    _elapsedTimer?.cancel();
    _elapsedTimer = null;
  }

  void _releaseCallResources() {
    _clearRingTimer();
    _clearConnectTimer();
    _clearElapsedTimer();
    final media = _media;
    _media = null;
    if (media != null) {
      unawaited(_disposeMedia(media));
    }
    _pendingSignals.clear();
    _signalDraining = false;
  }

  Future<void> _disposeMedia(CallMediaEngine media) async {
    try {
      await media.dispose();
    } catch (_) {
      // 释放失败不阻塞本地结束
    }
  }

  void _setIdleState(String notice, [CallEndReason? reason]) {
    state = CallState(
      phase: CallPhase.idle,
      endReason: reason,
      errorText: notice,
      supported: state.supported,
    );
  }

  bool _isCurrent(String callId, int epoch) {
    if (_disposed || epoch != _epoch) return false;
    return state.callId == callId;
  }

  bool _isSelfPeer(String peerId) {
    try {
      final status = ref.read(imStatusProvider);
      return status is ImLoggedIn && status.imUserId == peerId;
    } catch (_) {
      return false;
    }
  }

  bool _isAppBackgrounded() {
    final lifecycle = WidgetsBinding.instance.lifecycleState;
    return lifecycle == AppLifecycleState.paused ||
        lifecycle == AppLifecycleState.hidden ||
        lifecycle == AppLifecycleState.detached;
  }

  void _fireAndForget(Future<void> Function() action) {
    try {
      final future = action();
      unawaited(future.then<void>((_) {}, onError: (Object _) {}));
    } catch (_) {
      // 同步抛错也不阻塞本地清理
    }
  }
}
