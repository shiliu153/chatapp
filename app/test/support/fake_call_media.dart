import 'dart:async';

import 'package:chatapp_app/call/call_media_engine.dart';
import 'package:chatapp_app/call/call_models.dart';
import 'package:chatapp_app/call/turn_credentials.dart';

/// 测试用假媒体引擎:不碰原生插件,行为可编排,调用有流水可断言(Task 10/11 共用)。
class FakeCallMedia implements CallMediaEngine {
  FakeCallMedia({required this.credentials, required this.callbacks});

  /// 控制器传入的 TURN 凭证(断言控制器把最新凭证交给引擎)。
  final TurnCredentials credentials;

  /// 控制器传入的回调(测试用 emit* 模拟插件事件)。
  final CallMediaCallbacks callbacks;

  /// 调用流水,如 'requestMicrophone' / 'createOffer' / 'setMuted:true'。
  final List<String> log = [];

  /// 已加入的远端候选(按调用顺序)。
  final List<Map<String, dynamic>> remoteCandidates = [];

  /// 扬声器切换流水。
  final List<bool> speakerCalls = [];

  /// 静音切换流水。
  final List<bool> mutedCalls = [];

  /// 置上就让 requestMicrophone 抛这个错(测权限拒绝/采集失败)。
  Object? requestMicrophoneError;
  Object? createOfferError;
  Object? createAnswerError;
  Object? setRemoteAnswerError;

  /// createOffer 的返回值。
  String offerSdp = 'offer-sdp';

  /// createAnswer 的返回值。
  String answerSdp = 'answer-sdp';

  /// createAnswer 收到的 offer(断言对端 SDP 原样传入)。
  final List<String> receivedOffers = [];

  /// setRemoteAnswer 收到的 answer。
  final List<String> receivedAnswers = [];

  bool disposed = false;
  int requestMicrophoneCount = 0;

  /// 置上则 requestMicrophone 挂起,直到测试 complete(测取消/生命周期竞态)。
  Completer<void>? requestMicrophoneGate;

  /// 置上则 createOffer 挂起,直到测试 complete(测建连中超时/结束)。
  Completer<void>? createOfferGate;

  @override
  Future<void> requestMicrophone() async {
    requestMicrophoneCount++;
    log.add('requestMicrophone');
    final gate = requestMicrophoneGate;
    if (gate != null) await gate.future;
    if (requestMicrophoneError != null) throw requestMicrophoneError!;
  }

  @override
  Future<void> setSpeakerphone(bool on) async {
    speakerCalls.add(on);
    log.add('setSpeakerphone:$on');
  }

  @override
  Future<void> setMuted(bool muted) async {
    mutedCalls.add(muted);
    log.add('setMuted:$muted');
  }

  @override
  Future<String> createOffer() async {
    log.add('createOffer');
    final gate = createOfferGate;
    if (gate != null) await gate.future;
    if (createOfferError != null) throw createOfferError!;
    return offerSdp;
  }

  @override
  Future<String> createAnswer(String offerSdp) async {
    receivedOffers.add(offerSdp);
    log.add('createAnswer');
    if (createAnswerError != null) throw createAnswerError!;
    return answerSdp;
  }

  @override
  Future<void> setRemoteAnswer(String answerSdp) async {
    receivedAnswers.add(answerSdp);
    log.add('setRemoteAnswer');
    if (setRemoteAnswerError != null) throw setRemoteAnswerError!;
  }

  @override
  Future<void> addRemoteCandidate(Map<String, dynamic> candidate) async {
    remoteCandidates.add(Map<String, dynamic>.from(candidate));
    log.add('addRemoteCandidate');
  }

  @override
  Future<void> dispose() async {
    disposed = true;
    log.add('dispose');
  }

  /// 模拟媒体连接状态变化。
  void emitConnectionState(CallConnectionState state) => callbacks.onConnectionState(state);

  /// 模拟本地候选就绪。
  void emitLocalCandidate(Map<String, dynamic> candidate) =>
      callbacks.onLocalCandidate(candidate);

  /// 模拟音频焦点丢失/来电打断。
  void emitAudioInterrupted() => callbacks.onAudioInterrupted();
}
