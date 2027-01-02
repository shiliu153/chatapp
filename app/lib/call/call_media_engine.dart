/// App 语音通话的媒体引擎(2026-12-31 计划 Task 9)。
///
/// 真实实现 [FlutterWebRtcCallMedia] 组合 flutter_webrtc(采集 + RTCPeerConnection)、
/// permission_handler(显式申请麦克风)与 audio_session(语音通信音频模式 / 焦点与中断)。
///
/// 硬约束(设计 Global Constraints):
/// - `RTCPeerConnection` 固定 `iceTransportPolicy: 'relay'`(只走 TURN,不降级 P2P);
/// - 只添加音频轨(`audio: true, video: false`);
/// - 挂断即释放:停轨、关连接、还原音频路由与音频会话。
///
/// 测试不启动真实插件:[FlutterWebRtcCallMedia] 的权限/采集/建连/路由/音频会话
/// 全部可从构造函数注入假实现;控制器测试用 `FakeCallMedia`。
library;

import 'dart:async';

import 'package:audio_session/audio_session.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_webrtc/flutter_webrtc.dart';
import 'package:permission_handler/permission_handler.dart';

import 'call_models.dart';
import 'turn_credentials.dart';

/// 麦克风权限被拒:控制器据此给「需要麦克风权限」并改发 `call_reject`。
class MicrophonePermissionDenied implements Exception {
  const MicrophonePermissionDenied([this.message = CallTexts.micPermission]);

  /// 可直接展示的中文提示。
  final String message;

  @override
  String toString() => 'MicrophonePermissionDenied: $message';
}

/// 当前平台/设备不具备语音通话的媒体能力(采集失败、无麦克风、未就绪)。
class CallMediaUnsupportedException implements Exception {
  const CallMediaUnsupportedException([this.message = CallTexts.unsupported]);

  /// 可直接展示的中文提示。
  final String message;

  @override
  String toString() => 'CallMediaUnsupportedException: $message';
}

/// 媒体引擎回调(计划 Task 9 Interfaces)。
class CallMediaCallbacks {
  const CallMediaCallbacks({
    required this.onLocalCandidate,
    required this.onConnectionState,
    required this.onAudioInterrupted,
  });

  /// 本地 ICE 候选就绪(候选是纯 Map,由控制器包成 `kind: candidate` 信令发出)。
  final void Function(Map<String, dynamic> candidate) onLocalCandidate;

  /// 连接状态变化(归一成 [CallConnectionState])。
  final void Function(CallConnectionState state) onConnectionState;

  /// 音频焦点丢失 / 被来电等打断:控制器应结束通话并释放媒体。
  final void Function() onAudioInterrupted;
}

/// 媒体引擎抽象(一通话一个实例;创建时注入凭证与回调)。
abstract class CallMediaEngine {
  /// 申请麦克风权限并采集本地音频轨;权限被拒抛 [MicrophonePermissionDenied]。
  Future<void> requestMicrophone();

  /// 切换扬声器(true)/听筒(false)路由。
  Future<void> setSpeakerphone(bool on);

  /// 静音只改本地音频轨的 `enabled`,不中断连接。
  Future<void> setMuted(bool muted);

  /// 创建 offer 并设置本地描述,返回 SDP。
  Future<String> createOffer();

  /// 用对端 offer 设置远端描述、生成 answer 并设置本地描述,返回 SDP。
  Future<String> createAnswer(String offerSdp);

  /// 主叫收到 answer 后设置远端描述。
  Future<void> setRemoteAnswer(String answerSdp);

  /// 加入对端 ICE 候选(远端描述未设置前由引擎缓存,按序补加)。
  Future<void> addRemoteCandidate(Map<String, dynamic> candidate);

  /// 释放:停轨、关连接、还原音频路由与会话;重复调用安全。
  Future<void> dispose();
}

/// 创建媒体引擎的工厂:创建时注入凭证与回调(计划 Task 9 Interfaces)。
typedef CallMediaFactory = CallMediaEngine Function(
  TurnCredentials credentials,
  CallMediaCallbacks callbacks,
);

/// 生产默认工厂;测试通过 [callMediaFactoryProvider] override 成假引擎。
CallMediaEngine defaultCallMediaFactory(
  TurnCredentials credentials,
  CallMediaCallbacks callbacks,
) =>
    FlutterWebRtcCallMedia(credentials: credentials, callbacks: callbacks);

/// 全局媒体工厂 provider(控制器依赖它;测试 override)。
final callMediaFactoryProvider = Provider<CallMediaFactory>(
  (ref) => defaultCallMediaFactory,
);

/// 显式申请麦克风权限(permission_handler);被拒抛 [MicrophonePermissionDenied]。
///
/// 单独导出是为了让真实引擎与测试替身共享同一套权限语义。
Future<void> requestMicrophonePermission() async {
  final status = await Permission.microphone.request();
  if (!status.isGranted) {
    throw const MicrophonePermissionDenied();
  }
}

/// 构造强制 relay 的 `RTCPeerConnection` 配置。
///
/// flutter_webrtc 的 Android `MethodCallHandlerImpl.parseRTCConfiguration` 与 iOS
/// `FlutterWebRTCPlugin.m` 都读取 `iceTransportPolicy` 字符串,值为 `relay` 时分别映射到
/// `IceTransportsType.RELAY` / `RTCIceTransportPolicyRelay`;与 Web `media.ts` 的
/// `iceTransportPolicy: "relay"` 是同一约束。
Map<String, dynamic> buildRtcConfiguration(TurnCredentials credentials) => {
      'iceServers': [
        {
          'urls': credentials.urls,
          'username': credentials.username,
          'credential': credentials.credential,
        },
      ],
      'iceTransportPolicy': 'relay',
      'bundlePolicy': 'max-bundle',
      'sdpSemantics': 'unified-plan',
    };

/// 创建 `RTCPeerConnection` 的注入点(测试可捕获传入的配置而不起原生插件)。
typedef RtcPeerConnectionFactory = Future<RTCPeerConnection> Function(
  Map<String, dynamic> configuration,
);

/// 采集本地音频的注入点。
typedef RtcGetUserMedia = Future<MediaStream> Function(Map<String, dynamic> constraints);

/// 申请权限的注入点。
typedef RtcRequestPermission = Future<void> Function();

/// 切换扬声器路由的注入点。
typedef RtcSpeakerphoneSetter = Future<void> Function(bool on);

/// 取音频会话单例的注入点。
typedef RtcAudioSessionFactory = Future<AudioSession> Function();

Future<RTCPeerConnection> _defaultPeerConnectionFactory(
  Map<String, dynamic> configuration,
) =>
    createPeerConnection(configuration);

Future<MediaStream> _defaultGetUserMedia(Map<String, dynamic> constraints) =>
    navigator.mediaDevices.getUserMedia(constraints);

Future<void> _defaultSpeakerphoneSetter(bool on) => Helper.setSpeakerphoneOn(on);

Future<AudioSession> _defaultAudioSessionFactory() => AudioSession.instance;

/// 语音通话的真实媒体引擎(flutter_webrtc + permission_handler + audio_session)。
///
/// 生命周期:一通话一个实例;控制器在权限与凭证就绪后用 [callMediaFactoryProvider]
/// 创建,挂断/结束时 [dispose]。远端音频由原生 WebRTC 音频设备模块自动播放(语音通话
/// 不需要 `RTCVideoRenderer`),因此回调里没有 `onRemoteStream`。
class FlutterWebRtcCallMedia implements CallMediaEngine {
  FlutterWebRtcCallMedia({
    required this.credentials,
    required this.callbacks,
    RtcPeerConnectionFactory? peerConnectionFactory,
    RtcGetUserMedia? getUserMedia,
    RtcRequestPermission? requestPermission,
    RtcSpeakerphoneSetter? speakerphoneSetter,
    RtcAudioSessionFactory? audioSessionFactory,
  })  : _peerConnectionFactory = peerConnectionFactory ?? _defaultPeerConnectionFactory,
        _getUserMedia = getUserMedia ?? _defaultGetUserMedia,
        _requestPermission = requestPermission ?? requestMicrophonePermission,
        _speakerphoneSetter = speakerphoneSetter ?? _defaultSpeakerphoneSetter,
        _audioSessionFactory = audioSessionFactory ?? _defaultAudioSessionFactory;

  /// TURN 临时凭证(转为 `iceServers` 注入,不进日志)。
  final TurnCredentials credentials;

  /// 媒体事件回调。
  final CallMediaCallbacks callbacks;

  final RtcPeerConnectionFactory _peerConnectionFactory;
  final RtcGetUserMedia _getUserMedia;
  final RtcRequestPermission _requestPermission;
  final RtcSpeakerphoneSetter _speakerphoneSetter;
  final RtcAudioSessionFactory _audioSessionFactory;

  MediaStream? _localStream;
  RTCPeerConnection? _pc;
  bool _remoteDescriptionSet = false;
  bool _disposed = false;
  bool _muted = false;
  bool _speakerOn = false;
  AudioSession? _audioSession;
  StreamSubscription<AudioInterruptionEvent>? _interruptionSub;
  final List<RTCIceCandidate> _pendingRemoteCandidates = [];

  @override
  Future<void> requestMicrophone() async {
    if (_disposed) return;
    await _requestPermission();
    if (_disposed) return;
    final existing = _localStream;
    if (existing != null && existing.getAudioTracks().isNotEmpty) {
      await _applySpeakerphone();
      return;
    }
    final MediaStream stream;
    try {
      stream = await _getUserMedia({'audio': true, 'video': false});
    } catch (_) {
      throw const CallMediaUnsupportedException();
    }
    if (_disposed) {
      await _stopStream(stream);
      return;
    }
    final audioTracks = stream.getAudioTracks();
    if (audioTracks.isEmpty) {
      await _stopStream(stream);
      throw const CallMediaUnsupportedException('未检测到可用的麦克风');
    }
    _localStream = stream;
    for (final track in audioTracks) {
      track.enabled = !_muted;
    }
    await _configureAudioSession();
    await _applySpeakerphone();
  }

  @override
  Future<void> setSpeakerphone(bool on) async {
    _speakerOn = on;
    if (_disposed) return;
    await _applySpeakerphone();
  }

  @override
  Future<void> setMuted(bool muted) async {
    _muted = muted;
    final stream = _localStream;
    if (stream == null) return;
    for (final track in stream.getAudioTracks()) {
      track.enabled = !muted;
    }
  }

  @override
  Future<String> createOffer() async {
    final pc = await _ensurePeerConnection();
    final offer = await pc.createOffer();
    await pc.setLocalDescription(offer);
    return offer.sdp ?? '';
  }

  @override
  Future<String> createAnswer(String offerSdp) async {
    final pc = await _ensurePeerConnection();
    await pc.setRemoteDescription(RTCSessionDescription(offerSdp, 'offer'));
    _remoteDescriptionSet = true;
    await _flushPendingRemoteCandidates(pc);
    final answer = await pc.createAnswer();
    await pc.setLocalDescription(answer);
    return answer.sdp ?? '';
  }

  @override
  Future<void> setRemoteAnswer(String answerSdp) async {
    final pc = await _ensurePeerConnection();
    await pc.setRemoteDescription(RTCSessionDescription(answerSdp, 'answer'));
    _remoteDescriptionSet = true;
    await _flushPendingRemoteCandidates(pc);
  }

  @override
  Future<void> addRemoteCandidate(Map<String, dynamic> candidate) async {
    if (_disposed) return;
    final rawCandidate = candidate['candidate'];
    if (rawCandidate is! String || rawCandidate.isEmpty) return;
    final rawMid = candidate['sdpMid'];
    final sdpMid = rawMid is String ? rawMid : null;
    final rawLineIndex = candidate['sdpMLineIndex'];
    final sdpMLineIndex = rawLineIndex is num ? rawLineIndex.toInt() : null;
    final rawFragment = candidate['usernameFragment'];
    final usernameFragment = rawFragment is String ? rawFragment : null;
    final ice = RTCIceCandidate(
      rawCandidate,
      sdpMid,
      sdpMLineIndex,
      usernameFragment: usernameFragment,
    );
    final pc = _pc;
    if (pc == null || !_remoteDescriptionSet) {
      // 候选先于 offer/answer 到达(或连接还没建):缓存到远端描述设置后再按序加入。
      _pendingRemoteCandidates.add(ice);
      return;
    }
    await _addCandidateSafely(pc, ice);
  }

  @override
  Future<void> dispose() async {
    if (_disposed) return;
    _disposed = true;
    final sub = _interruptionSub;
    _interruptionSub = null;
    if (sub != null) {
      try {
        await sub.cancel();
      } catch (_) {
        // 清理路径尽力而为
      }
    }
    final pc = _pc;
    _pc = null;
    _pendingRemoteCandidates.clear();
    _remoteDescriptionSet = false;
    if (pc != null) {
      pc.onIceCandidate = null;
      pc.onConnectionState = null;
      pc.onTrack = null;
      try {
        await pc.close();
      } catch (_) {
        // 已关闭的连接再 close 也不影响本地清理
      }
      try {
        await pc.dispose();
      } catch (_) {
        // 同上
      }
    }
    await _stopStream(_localStream);
    _localStream = null;
    final session = _audioSession;
    _audioSession = null;
    if (session != null) {
      try {
        await session.setActive(false);
      } catch (_) {
        // 音频会话已释放/平台不支持
      }
    }
    _speakerOn = false;
    try {
      await _speakerphoneSetter(false);
    } catch (_) {
      // 音频路由平台不支持时忽略
    }
  }

  Future<RTCPeerConnection> _ensurePeerConnection() async {
    if (_disposed) throw const CallMediaUnsupportedException();
    final existing = _pc;
    if (existing != null) return existing;
    final stream = _localStream;
    if (stream == null) throw const CallMediaUnsupportedException('麦克风未就绪');
    final RTCPeerConnection pc;
    try {
      pc = await _peerConnectionFactory(buildRtcConfiguration(credentials));
    } catch (_) {
      throw const CallMediaUnsupportedException();
    }
    if (_disposed) {
      try {
        await pc.close();
      } catch (_) {
        // 清理路径尽力而为
      }
      try {
        await pc.dispose();
      } catch (_) {
        // 清理路径尽力而为
      }
      throw const CallMediaUnsupportedException();
    }
    _pc = pc;
    pc.onIceCandidate = (candidate) {
      if (_disposed) return;
      final map = candidate.toMap();
      if (map is Map) {
        callbacks.onLocalCandidate(Map<String, dynamic>.from(map));
      }
    };
    pc.onConnectionState = (state) {
      if (_disposed) return;
      callbacks.onConnectionState(_mapConnectionState(state));
    };
    for (final track in stream.getAudioTracks()) {
      await pc.addTrack(track, stream);
      track.enabled = !_muted;
    }
    return pc;
  }

  Future<void> _flushPendingRemoteCandidates(RTCPeerConnection pc) async {
    while (!_disposed && _pendingRemoteCandidates.isNotEmpty) {
      final next = _pendingRemoteCandidates.removeAt(0);
      await _addCandidateSafely(pc, next);
    }
  }

  Future<void> _addCandidateSafely(RTCPeerConnection pc, RTCIceCandidate candidate) async {
    try {
      await pc.addCandidate(candidate);
    } catch (_) {
      // 候选是可丢信号:单条失败不结束通话。
    }
  }

  Future<void> _configureAudioSession() async {
    if (_disposed || _audioSession != null) return;
    try {
      final session = await _audioSessionFactory();
      if (_disposed) return;
      _audioSession = session;
      final configuration = AudioSessionConfiguration(
        avAudioSessionCategory: AVAudioSessionCategory.playAndRecord,
        avAudioSessionCategoryOptions: AVAudioSessionCategoryOptions.allowBluetooth |
            AVAudioSessionCategoryOptions.defaultToSpeaker,
        avAudioSessionMode: AVAudioSessionMode.voiceChat,
        androidAudioAttributes: const AndroidAudioAttributes(
          contentType: AndroidAudioContentType.speech,
          usage: AndroidAudioUsage.voiceCommunication,
        ),
        androidAudioFocusGainType: AndroidAudioFocusGainType.gainTransient,
        androidWillPauseWhenDucked: true,
      );
      await session.configure(configuration);
      await session.setActive(true);
      _interruptionSub = session.interruptionEventStream.listen((event) {
        if (_disposed) return;
        if (event.begin) callbacks.onAudioInterrupted();
      });
    } catch (_) {
      // 音频会话插件在某些平台不可用:不阻断采集/播放(核心音频仍由 WebRTC 提供)。
    }
  }

  Future<void> _applySpeakerphone() async {
    try {
      await _speakerphoneSetter(_speakerOn);
    } catch (_) {
      // 无音频路由的平台(如桌面/测试)忽略;切换失败不影响通话。
    }
  }

  Future<void> _stopStream(MediaStream? stream) async {
    if (stream == null) return;
    for (final track in stream.getTracks()) {
      try {
        await track.stop();
      } catch (_) {
        // 已结束的轨道再 stop 个别平台会抛:清理路径一律吞掉
      }
    }
  }

  CallConnectionState _mapConnectionState(RTCPeerConnectionState state) {
    switch (state) {
      case RTCPeerConnectionState.RTCPeerConnectionStateConnected:
        return CallConnectionState.connected;
      case RTCPeerConnectionState.RTCPeerConnectionStateConnecting:
        return CallConnectionState.connecting;
      case RTCPeerConnectionState.RTCPeerConnectionStateDisconnected:
        return CallConnectionState.disconnected;
      case RTCPeerConnectionState.RTCPeerConnectionStateFailed:
        return CallConnectionState.failed;
      case RTCPeerConnectionState.RTCPeerConnectionStateClosed:
        return CallConnectionState.closed;
      case RTCPeerConnectionState.RTCPeerConnectionStateNew:
        return CallConnectionState.newState;
    }
  }
}
