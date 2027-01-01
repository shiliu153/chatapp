import 'dart:async';

import 'package:audio_session/audio_session.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_webrtc/flutter_webrtc.dart';

import 'package:chatapp_app/call/call_media_engine.dart';
import 'package:chatapp_app/call/call_models.dart';
import 'package:chatapp_app/call/turn_credentials.dart';

const _credentials = TurnCredentials(
  urls: ['turn:turn.test:3478?transport=udp', 'turns:turn.test:5349'],
  username: '1720007200:u7',
  credential: 'abc123==',
  ttl: 7200,
);

void main() {
  test('buildRtcConfiguration 固定 relay 且只放凭证里的 TURN 服务器', () {
    final config = buildRtcConfiguration(_credentials);

    expect(config['iceTransportPolicy'], 'relay');
    expect(config['bundlePolicy'], 'max-bundle');
    expect(config['sdpSemantics'], 'unified-plan');
    final servers = config['iceServers'] as List<dynamic>;
    expect(servers, hasLength(1));
    expect(servers.single, {
      'urls': _credentials.urls,
      'username': _credentials.username,
      'credential': _credentials.credential,
    });
  });

  test('requestMicrophone 权限被拒抛 MicrophonePermissionDenied 且不采集', () async {
    final built = _buildMedia(permissionError: const MicrophonePermissionDenied());

    await expectLater(
      built.media.requestMicrophone(),
      throwsA(isA<MicrophonePermissionDenied>()),
    );
    expect(built.constraints, isEmpty);
    expect(built.configurations, isEmpty);
  });

  test('requestMicrophone 只请求音频、配置语音通话音频会话并默认听筒;重复调用幂等', () async {
    final built = _buildMedia();

    await built.media.requestMicrophone();

    expect(built.constraints.single, {'audio': true, 'video': false});
    expect(built.audioSession.log, ['configure', 'setActive:true']);
    expect(built.speakerCalls, [false]);
    expect(built.track.enabled, isTrue);

    await built.media.requestMicrophone();
    expect(built.constraints, hasLength(1));
  });

  test('采集失败/没有音频轨抛 CallMediaUnsupportedException', () async {
    final failed = _buildMedia(getUserMediaError: Exception('no device'));
    await expectLater(
      failed.media.requestMicrophone(),
      throwsA(isA<CallMediaUnsupportedException>()),
    );

    final noAudio = _buildMedia(audioTracksPresent: false);
    await expectLater(
      noAudio.media.requestMicrophone(),
      throwsA(isA<CallMediaUnsupportedException>()),
    );
  });

  test('createOffer 用 relay 配置建连、只加音频轨并回调本地候选与连接状态', () async {
    final built = _buildMedia();
    await built.media.requestMicrophone();

    final sdp = await built.media.createOffer();

    expect(sdp, 'offer-sdp');
    expect(built.configurations, hasLength(1));
    final config = built.configurations.single;
    expect(config['iceTransportPolicy'], 'relay');
    final servers = config['iceServers'] as List<dynamic>;
    expect((servers.single as Map<dynamic, dynamic>)['urls'], _credentials.urls);
    expect((servers.single as Map<dynamic, dynamic>)['username'], _credentials.username);
    expect(built.pc.addedTracks, [built.track]);
    expect(built.pc.localDescriptionSent?.type, 'offer');
    expect(built.pc.localDescriptionSent?.sdp, 'offer-sdp');

    built.pc.onIceCandidate?.call(
      RTCIceCandidate('candidate:1 1 udp 1 1.2.3.4 9 typ relay', '0', 0),
    );
    expect(built.recorder.localCandidates, hasLength(1));
    expect(
      built.recorder.localCandidates.single['candidate'],
      'candidate:1 1 udp 1 1.2.3.4 9 typ relay',
    );
    expect(built.recorder.localCandidates.single['sdpMid'], '0');
    expect(built.recorder.localCandidates.single['sdpMLineIndex'], 0);

    built.pc.onConnectionState
        ?.call(RTCPeerConnectionState.RTCPeerConnectionStateConnected);
    built.pc.onConnectionState?.call(RTCPeerConnectionState.RTCPeerConnectionStateFailed);
    built.pc.onConnectionState
        ?.call(RTCPeerConnectionState.RTCPeerConnectionStateDisconnected);
    built.pc.onConnectionState
        ?.call(RTCPeerConnectionState.RTCPeerConnectionStateConnecting);
    built.pc.onConnectionState?.call(RTCPeerConnectionState.RTCPeerConnectionStateClosed);
    built.pc.onConnectionState?.call(RTCPeerConnectionState.RTCPeerConnectionStateNew);
    expect(built.recorder.states, [
      CallConnectionState.connected,
      CallConnectionState.failed,
      CallConnectionState.disconnected,
      CallConnectionState.connecting,
      CallConnectionState.closed,
      CallConnectionState.newState,
    ]);
  });

  test('createAnswer 设置远端 offer、先缓存后补加早到候选并返回 answer', () async {
    final built = _buildMedia();
    await built.media.requestMicrophone();

    await built.media.addRemoteCandidate({
      'candidate': 'cand-early',
      'sdpMid': '0',
      'sdpMLineIndex': 0,
    });
    expect(built.pc.addedCandidates, isEmpty);

    final answer = await built.media.createAnswer('offer-sdp');

    expect(answer, 'answer-sdp');
    expect(built.pc.remoteDescriptionSent?.type, 'offer');
    expect(built.pc.remoteDescriptionSent?.sdp, 'offer-sdp');
    expect(built.pc.addedCandidates.map((candidate) => candidate.candidate), ['cand-early']);
    expect(built.pc.localDescriptionSent?.type, 'answer');
    expect(built.pc.localDescriptionSent?.sdp, 'answer-sdp');
  });

  test('setRemoteAnswer 设置 answer 并补加缓存候选;远端描述设置后候选立即加入', () async {
    final built = _buildMedia();
    await built.media.requestMicrophone();
    await built.media.createOffer();

    await built.media.addRemoteCandidate({
      'candidate': 'cand-1',
      'sdpMid': '0',
      'sdpMLineIndex': 0,
    });
    expect(built.pc.addedCandidates, isEmpty);

    await built.media.setRemoteAnswer('answer-sdp');
    expect(built.pc.remoteDescriptionSent?.type, 'answer');
    expect(built.pc.remoteDescriptionSent?.sdp, 'answer-sdp');
    expect(built.pc.addedCandidates.map((candidate) => candidate.candidate), ['cand-1']);

    await built.media.addRemoteCandidate({
      'candidate': 'cand-2',
      'sdpMid': '0',
      'sdpMLineIndex': 0,
    });
    expect(
      built.pc.addedCandidates.map((candidate) => candidate.candidate),
      ['cand-1', 'cand-2'],
    );

    // 空/缺 candidate 字段的候选不进入连接。
    await built.media.addRemoteCandidate(const {});
    expect(built.pc.addedCandidates, hasLength(2));
  });

  test('静音只改本地音轨 enabled;扬声器切换走路由接口', () async {
    final built = _buildMedia();
    await built.media.requestMicrophone();
    expect(built.track.enabled, isTrue);

    await built.media.setMuted(true);
    expect(built.track.enabled, isFalse);

    await built.media.setMuted(false);
    expect(built.track.enabled, isTrue);

    await built.media.setSpeakerphone(true);
    expect(built.speakerCalls, [false, true]);
  });

  test('音频中断开始回调 onAudioInterrupted,结束事件不触发', () async {
    final built = _buildMedia();
    await built.media.requestMicrophone();

    built.audioSession.emitInterruption(begin: true);
    await Future<void>.delayed(Duration.zero);
    expect(built.recorder.interruptions, 1);

    built.audioSession.emitInterruption(begin: false);
    await Future<void>.delayed(Duration.zero);
    expect(built.recorder.interruptions, 1);
  });

  test('dispose 停轨、关连接、释放音频会话并忽略后续回调;重复调用安全', () async {
    final built = _buildMedia();
    await built.media.requestMicrophone();
    await built.media.createOffer();
    final onState = built.pc.onConnectionState;
    final onCandidate = built.pc.onIceCandidate;

    await built.media.dispose();

    expect(built.track.stopped, isTrue);
    expect(built.pc.closed, isTrue);
    expect(built.pc.disposed, isTrue);
    expect(built.audioSession.log, contains('setActive:false'));
    expect(built.speakerCalls.last, isFalse);

    onState?.call(RTCPeerConnectionState.RTCPeerConnectionStateConnected);
    onCandidate?.call(RTCIceCandidate('candidate:late', '0', 0));
    expect(built.recorder.states, isEmpty);
    expect(built.recorder.localCandidates, isEmpty);

    await built.media.dispose();
    expect(built.track.stopped, isTrue);
  });
}

class _CallbacksRecorder {
  final List<Map<String, dynamic>> localCandidates = [];
  final List<CallConnectionState> states = [];
  int interruptions = 0;

  CallMediaCallbacks get callbacks => CallMediaCallbacks(
        onLocalCandidate: localCandidates.add,
        onConnectionState: states.add,
        onAudioInterrupted: () => interruptions++,
      );
}

class _BuiltMedia {
  _BuiltMedia({
    required this.media,
    required this.recorder,
    required this.track,
    required this.pc,
    required this.audioSession,
    required this.speakerCalls,
    required this.configurations,
    required this.constraints,
  });

  final FlutterWebRtcCallMedia media;
  final _CallbacksRecorder recorder;
  final _FakeTrack track;
  final _FakePeerConnection pc;
  final _FakeAudioSession audioSession;
  final List<bool> speakerCalls;
  final List<Map<String, dynamic>> configurations;
  final List<Map<String, dynamic>> constraints;
}

_BuiltMedia _buildMedia({
  bool audioTracksPresent = true,
  Object? permissionError,
  Object? getUserMediaError,
}) {
  final recorder = _CallbacksRecorder();
  final track = _FakeTrack();
  final pc = _FakePeerConnection();
  final configurations = <Map<String, dynamic>>[];
  final constraints = <Map<String, dynamic>>[];
  final speakerCalls = <bool>[];
  final session = _FakeAudioSession();
  final media = FlutterWebRtcCallMedia(
    credentials: _credentials,
    callbacks: recorder.callbacks,
    peerConnectionFactory: (config) async {
      configurations.add(config);
      return pc;
    },
    getUserMedia: (requested) async {
      constraints.add(requested);
      if (getUserMediaError != null) throw getUserMediaError;
      return _FakeStream(audioTracksPresent ? [track] : const []);
    },
    requestPermission: () async {
      if (permissionError != null) throw permissionError;
    },
    speakerphoneSetter: (on) async => speakerCalls.add(on),
    audioSessionFactory: () async => session,
  );
  return _BuiltMedia(
    media: media,
    recorder: recorder,
    track: track,
    pc: pc,
    audioSession: session,
    speakerCalls: speakerCalls,
    configurations: configurations,
    constraints: constraints,
  );
}

class _FakeTrack implements MediaStreamTrack {
  bool _enabled = true;
  bool stopped = false;

  @override
  String? get kind => 'audio';

  @override
  String? get id => 'track-1';

  @override
  String? get label => 'mic';

  @override
  bool get enabled => _enabled;

  @override
  set enabled(bool value) => _enabled = value;

  @override
  Future<void> stop() async {
    stopped = true;
  }

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

class _FakeStream implements MediaStream {
  _FakeStream(this._tracks);

  final List<MediaStreamTrack> _tracks;

  @override
  List<MediaStreamTrack> getTracks() => List<MediaStreamTrack>.of(_tracks);

  @override
  List<MediaStreamTrack> getAudioTracks() =>
      _tracks.where((track) => track.kind == 'audio').toList();

  @override
  List<MediaStreamTrack> getVideoTracks() =>
      _tracks.where((track) => track.kind == 'video').toList();

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

class _FakeSender implements RTCRtpSender {
  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

class _FakePeerConnection implements RTCPeerConnection {
  final List<MediaStreamTrack> addedTracks = [];
  final List<RTCIceCandidate> addedCandidates = [];
  RTCSessionDescription? localDescriptionSent;
  RTCSessionDescription? remoteDescriptionSent;
  bool closed = false;
  bool disposed = false;

  @override
  Function(RTCPeerConnectionState state)? onConnectionState;

  @override
  Function(RTCIceCandidate candidate)? onIceCandidate;

  @override
  Function(RTCTrackEvent event)? onTrack;

  @override
  Future<RTCRtpSender> addTrack(MediaStreamTrack track, [MediaStream? stream]) async {
    addedTracks.add(track);
    return _FakeSender();
  }

  @override
  Future<RTCSessionDescription> createOffer([Map<String, dynamic> constraints = const {}]) async =>
      RTCSessionDescription('offer-sdp', 'offer');

  @override
  Future<RTCSessionDescription> createAnswer([Map<String, dynamic> constraints = const {}]) async =>
      RTCSessionDescription('answer-sdp', 'answer');

  @override
  Future<void> setLocalDescription(RTCSessionDescription description) async {
    localDescriptionSent = description;
  }

  @override
  Future<void> setRemoteDescription(RTCSessionDescription description) async {
    remoteDescriptionSent = description;
  }

  @override
  Future<void> addCandidate(RTCIceCandidate candidate) async {
    addedCandidates.add(candidate);
  }

  @override
  Future<void> close() async {
    closed = true;
  }

  @override
  Future<void> dispose() async {
    disposed = true;
  }

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

class _FakeAudioSession implements AudioSession {
  final List<String> log = [];
  final StreamController<AudioInterruptionEvent> _interruptions =
      StreamController<AudioInterruptionEvent>.broadcast();

  void emitInterruption({required bool begin}) {
    _interruptions.add(AudioInterruptionEvent(begin, AudioInterruptionType.pause));
  }

  @override
  Stream<AudioInterruptionEvent> get interruptionEventStream => _interruptions.stream;

  @override
  Future<void> configure(AudioSessionConfiguration configuration) async {
    log.add('configure');
  }

  @override
  Future<bool> setActive(
    bool active, {
    AVAudioSessionSetActiveOptions? avAudioSessionSetActiveOptions,
    AndroidAudioFocusGainType? androidAudioFocusGainType,
    AndroidAudioAttributes? androidAudioAttributes,
    bool? androidWillPauseWhenDucked,
    AudioSessionConfiguration fallbackConfiguration =
        const AudioSessionConfiguration.music(),
  }) async {
    log.add('setActive:$active');
    return true;
  }

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}