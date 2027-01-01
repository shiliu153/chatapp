import 'dart:async';

import 'package:dio/dio.dart';
import 'package:fake_async/fake_async.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/call/call_controller.dart';
import 'package:chatapp_app/call/call_media_engine.dart';
import 'package:chatapp_app/call/call_models.dart';
import 'package:chatapp_app/call/turn_credentials.dart';
import 'package:chatapp_app/core/api_client.dart';
import 'package:chatapp_app/im/im_client.dart';
import 'package:chatapp_app/im/im_manager.dart';

import '../support/fake_call_media.dart';
import '../support/fake_im_client.dart';

const _callId = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa';

const _testCredentials = TurnCredentials(
  urls: ['turn:turn.test:3478?transport=udp', 'turns:turn.test:5349'],
  username: '1720007200:u7',
  credential: 'abc123==',
  ttl: 7200,
);

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('主叫全流程:invite → answered → offer/answer → connected → inCall → 计时/静音/扬声器 → 挂断清理', () {
    fakeAsync((async) {
      final h = _Harness();
      addTearDown(h.dispose);

      unawaited(h.controller.startCall('u9'));
      async.flushMicrotasks();

      expect(h.state.phase, CallPhase.ringingOut);
      expect(h.state.direction, CallDirection.outgoing);
      expect(h.state.peerId, 'u9');
      expect(h.state.callId, _callId);
      expect(h.credentials.fetchCount, 1);
      expect(h.mediaFactory.credentialsSeen.single, _testCredentials);
      expect(h.mediaFactory.latest.requestMicrophoneCount, 1);
      expect(h.imClient.log, contains('call_invite:u9:$_callId'));

      h.imClient.emit(const ImCallAnswered(callId: _callId, peer: 'u9'));
      async.flushMicrotasks();

      expect(h.state.phase, CallPhase.connecting);
      final media = h.mediaFactory.latest;
      expect(media.log, contains('createOffer'));
      expect(h.imClient.signals, hasLength(1));
      expect(h.imClient.signals.single['callId'], _callId);
      final offerSignal = h.imClient.signals.single['signal'] as Map<String, dynamic>;
      expect(offerSignal['kind'], 'offer');
      expect(offerSignal['sdp'], 'offer-sdp');

      h.imClient.emit(
        const ImCallSignal(callId: _callId, signal: {'kind': 'answer', 'sdp': 'remote-answer'}),
      );
      async.flushMicrotasks();
      expect(media.receivedAnswers, ['remote-answer']);

      media.emitConnectionState(CallConnectionState.connected);
      async.flushMicrotasks();
      expect(h.state.phase, CallPhase.inCall);
      expect(h.state.elapsedSeconds, 0);

      async.elapse(const Duration(seconds: 3));
      async.flushMicrotasks();
      expect(h.state.elapsedSeconds, 3);

      h.controller.toggleMute();
      async.flushMicrotasks();
      expect(h.state.muted, isTrue);
      expect(media.mutedCalls, [true]);
      h.controller.toggleMute();
      async.flushMicrotasks();
      expect(h.state.muted, isFalse);
      expect(media.mutedCalls, [true, false]);

      h.controller.toggleSpeaker();
      async.flushMicrotasks();
      expect(h.state.speakerOn, isTrue);
      expect(media.speakerCalls, [true]);
      h.controller.toggleSpeaker();
      async.flushMicrotasks();
      expect(h.state.speakerOn, isFalse);
      expect(media.speakerCalls, [true, false]);

      h.controller.hangUp();
      async.flushMicrotasks();

      expect(h.state.phase, CallPhase.ended);
      expect(h.state.endReason, CallEndReason.hangup);
      expect(h.state.errorText, CallTexts.hangup);
      expect(media.disposed, isTrue);
      expect(h.imClient.log, contains('call_end:$_callId'));

      async.elapse(const Duration(seconds: 8));
      async.flushMicrotasks();
      expect(h.state.elapsedSeconds, 0);

      h.controller.dismiss();
      async.flushMicrotasks();
      expect(h.state.phase, CallPhase.idle);
      expect(h.state.callId, isEmpty);
      expect(h.state.errorText, isEmpty);
      expect(h.state.endReason, isNull);
    });
  });

  test('被叫接听全流程:来电资料 → accept → offer/answer → connected → inCall', () {
    fakeAsync((async) {
      final h = _Harness();
      addTearDown(h.dispose);
      h.container.read(callControllerProvider);

      h.imClient.emit(
        const ImCallIncoming(
          callId: _callId,
          from: 'u9',
          fromProfile: CallPeerProfile(nickname: '小红', avatar: 'http://cdn/a.png'),
          ts: 1720000000000,
        ),
      );
      async.flushMicrotasks();

      expect(h.state.phase, CallPhase.incoming);
      expect(h.state.direction, CallDirection.incoming);
      expect(h.state.peerId, 'u9');
      expect(h.state.displayName, '小红');
      expect(h.state.avatarUrl, 'http://cdn/a.png');
      expect(h.mediaFactory.hasMedia, isFalse);

      unawaited(h.controller.accept());
      async.flushMicrotasks();
      expect(h.state.phase, CallPhase.connecting);
      expect(h.imClient.log, contains('call_accept:$_callId'));
      final media = h.mediaFactory.latest;
      expect(media.requestMicrophoneCount, 1);

      h.imClient.emit(
        const ImCallSignal(callId: _callId, signal: {'kind': 'offer', 'sdp': 'remote-offer'}),
      );
      async.flushMicrotasks();
      expect(media.receivedOffers, ['remote-offer']);
      final answerSignal = h.imClient.signals.last['signal'] as Map<String, dynamic>;
      expect(answerSignal['kind'], 'answer');
      expect(answerSignal['sdp'], 'answer-sdp');

      media.emitConnectionState(CallConnectionState.connected);
      async.flushMicrotasks();
      expect(h.state.phase, CallPhase.inCall);
    });
  });

  test('被叫拒绝:发 call_reject、显示已拒绝来电;重复 call_ended 与未知 callId 幂等', () {
    fakeAsync((async) {
      final h = _Harness();
      addTearDown(h.dispose);
      h.container.read(callControllerProvider);
      _emitIncoming(h);
      async.flushMicrotasks();

      h.controller.reject();
      async.flushMicrotasks();

      expect(h.state.phase, CallPhase.ended);
      expect(h.state.endReason, CallEndReason.rejected);
      expect(h.state.errorText, CallTexts.rejected);
      expect(h.imClient.log, contains('call_reject:$_callId'));

      h.imClient.emit(const ImCallEnded(callId: _callId, reason: 'rejected'));
      h.imClient.emit(const ImCallEnded(callId: 'ffffffffffffffffffffffffffffffff', reason: 'hangup'));
      async.flushMicrotasks();

      expect(h.state.phase, CallPhase.ended);
      expect(h.state.errorText, CallTexts.rejected);
    });
  });

  test('被叫权限被拒:改发 call_reject、回 idle、显示需要麦克风权限才能接听', () {
    fakeAsync((async) {
      final h = _Harness();
      addTearDown(h.dispose);
      h.container.read(callControllerProvider);
      h.mediaFactory.requestMicrophoneError = const MicrophonePermissionDenied();
      _emitIncoming(h);
      async.flushMicrotasks();

      unawaited(h.controller.accept());
      async.flushMicrotasks();

      expect(h.state.phase, CallPhase.idle);
      expect(h.state.errorText, CallTexts.micPermissionForAccept);
      expect(h.imClient.log, contains('call_reject:$_callId'));
      expect(h.mediaFactory.latest.disposed, isTrue);
    });
  });

  test('主叫权限被拒:不发起 invite、回 idle、显示需要麦克风权限', () {
    fakeAsync((async) {
      final h = _Harness();
      addTearDown(h.dispose);
      h.container.read(callControllerProvider);
      h.mediaFactory.requestMicrophoneError = const MicrophonePermissionDenied();

      unawaited(h.controller.startCall('u9'));
      async.flushMicrotasks();

      expect(h.state.phase, CallPhase.idle);
      expect(h.state.errorText, CallTexts.micPermission);
      expect(h.imClient.log.where((line) => line.startsWith('call_invite')), isEmpty);
      expect(h.mediaFactory.latest.disposed, isTrue);
    });
  });

  test('TURN 凭证失败:不建媒体、不发起 invite,回 idle 显示无法建立语音连接', () {
    fakeAsync((async) {
      final h = _Harness(credentialsError: Exception('503'));
      addTearDown(h.dispose);
      h.container.read(callControllerProvider);

      unawaited(h.controller.startCall('u9'));
      async.flushMicrotasks();

      expect(h.state.phase, CallPhase.idle);
      expect(h.state.errorText, CallTexts.connectFailed);
      expect(h.mediaFactory.hasMedia, isFalse);
      expect(h.imClient.log.where((line) => line.startsWith('call_invite')), isEmpty);
    });
  });

  test('邀请 ack 失败:回 idle、显示操作失败，请重试并释放媒体;邀请中重复点击忽略', () {
    fakeAsync((async) {
      final h = _Harness();
      addTearDown(h.dispose);
      h.container.read(callControllerProvider);
      h.imClient.inviteGate = Completer<void>();

      unawaited(h.controller.startCall('u9'));
      async.flushMicrotasks();
      expect(h.state.phase, CallPhase.inviting);
      expect(h.state.callId, _callId);

      // inviting 中再次呼叫应被忽略(不产生第二个 call_invite)。
      unawaited(h.controller.startCall('u8'));
      async.flushMicrotasks();
      expect(h.imClient.log.where((line) => line.startsWith('call_invite')), hasLength(1));

      h.imClient.inviteError = const ImException(50001, '操作失败,请重试');
      h.imClient.inviteGate!.complete();
      async.flushMicrotasks();

      expect(h.state.phase, CallPhase.idle);
      expect(h.state.errorText, CallTexts.actionFailed);
      expect(h.mediaFactory.latest.disposed, isTrue);
    });
  });

  test('邀请在途挂断:发 call_cancel、释放媒体;迟到的权限返回不再发起 invite', () {
    fakeAsync((async) {
      final h = _Harness();
      addTearDown(h.dispose);
      h.container.read(callControllerProvider);
      h.mediaFactory.requestMicrophoneGate = Completer<void>();

      unawaited(h.controller.startCall('u9'));
      async.flushMicrotasks();
      expect(h.state.phase, CallPhase.inviting);
      expect(h.state.callId, _callId);

      h.controller.hangUp();
      async.flushMicrotasks();

      expect(h.state.phase, CallPhase.ended);
      expect(h.state.endReason, CallEndReason.cancelled);
      expect(h.state.errorText, CallTexts.cancelled);
      expect(h.imClient.log, contains('call_cancel:$_callId'));
      expect(h.mediaFactory.latest.disposed, isTrue);

      h.mediaFactory.requestMicrophoneGate!.complete();
      async.flushMicrotasks();
      expect(h.state.phase, CallPhase.ended);
      expect(h.imClient.log.where((line) => line.startsWith('call_invite')), isEmpty);
    });
  });

  test('offer 早于 accept ack:信号先缓存,进入 connecting 后再处理并回 answer', () {
    fakeAsync((async) {
      final h = _Harness();
      addTearDown(h.dispose);
      h.container.read(callControllerProvider);
      _emitIncoming(h);
      async.flushMicrotasks();
      h.imClient.acceptGate = Completer<void>();

      unawaited(h.controller.accept());
      async.flushMicrotasks();
      expect(h.state.phase, CallPhase.incoming);

      h.imClient.emit(
        const ImCallSignal(callId: _callId, signal: {'kind': 'offer', 'sdp': 'early-offer'}),
      );
      async.flushMicrotasks();
      final media = h.mediaFactory.latest;
      expect(media.receivedOffers, isEmpty);

      h.imClient.acceptGate!.complete();
      async.flushMicrotasks();

      expect(h.state.phase, CallPhase.connecting);
      expect(media.receivedOffers, ['early-offer']);
      final answerSignal = h.imClient.signals.last['signal'] as Map<String, dynamic>;
      expect(answerSignal['kind'], 'answer');
      expect(answerSignal['sdp'], 'answer-sdp');
    });
  });

  test('candidate 早到先缓存,connecting 后加入;本地候选在 connecting 发出', () {
    fakeAsync((async) {
      final h = _Harness();
      addTearDown(h.dispose);
      h.container.read(callControllerProvider);
      _emitIncoming(h);
      async.flushMicrotasks();
      h.imClient.acceptGate = Completer<void>();

      unawaited(h.controller.accept());
      async.flushMicrotasks();

      h.imClient.emit(
        const ImCallSignal(
          callId: _callId,
          signal: {
            'kind': 'candidate',
            'candidate': {'candidate': 'cand-early', 'sdpMid': '0', 'sdpMLineIndex': 0},
          },
        ),
      );
      async.flushMicrotasks();
      final media = h.mediaFactory.latest;
      expect(media.remoteCandidates, isEmpty);

      h.imClient.acceptGate!.complete();
      async.flushMicrotasks();
      expect(media.remoteCandidates, hasLength(1));
      expect(media.remoteCandidates.single['candidate'], 'cand-early');

      media.emitLocalCandidate({
        'candidate': 'local-1',
        'sdpMid': '0',
        'sdpMLineIndex': 0,
      });
      async.flushMicrotasks();
      final candidateSignal = h.imClient.signals.last['signal'] as Map<String, dynamic>;
      expect(candidateSignal['kind'], 'candidate');
      expect(
        (candidateSignal['candidate'] as Map<dynamic, dynamic>)['candidate'],
        'local-1',
      );
    });
  });

  test('20 秒建连超时:connecting 到点发 call_end、ended 显示无法建立语音连接并释放媒体', () {
    fakeAsync((async) {
      final h = _Harness();
      addTearDown(h.dispose);
      h.container.read(callControllerProvider);
      unawaited(h.controller.startCall('u9'));
      async.flushMicrotasks();
      h.imClient.emit(const ImCallAnswered(callId: _callId, peer: 'u9'));
      async.flushMicrotasks();
      expect(h.state.phase, CallPhase.connecting);
      final media = h.mediaFactory.latest;

      async.elapse(const Duration(seconds: 19));
      async.flushMicrotasks();
      expect(h.state.phase, CallPhase.connecting);
      expect(media.disposed, isFalse);

      async.elapse(const Duration(seconds: 1));
      async.flushMicrotasks();

      expect(h.state.phase, CallPhase.ended);
      expect(h.state.endReason, CallEndReason.timeout);
      expect(h.state.errorText, CallTexts.connectFailed);
      expect(media.disposed, isTrue);
      expect(h.imClient.log, contains('call_end:$_callId'));
    });
  });

  test('35 秒响铃兜底:主叫显示对方未接听、被叫显示未接听并释放媒体', () {
    fakeAsync((async) {
      final h = _Harness();
      addTearDown(h.dispose);
      h.container.read(callControllerProvider);
      unawaited(h.controller.startCall('u9'));
      async.flushMicrotasks();

      async.elapse(const Duration(seconds: 34));
      async.flushMicrotasks();
      expect(h.state.phase, CallPhase.ringingOut);

      async.elapse(const Duration(seconds: 1));
      async.flushMicrotasks();
      expect(h.state.phase, CallPhase.ended);
      expect(h.state.endReason, CallEndReason.timeout);
      expect(h.state.errorText, CallTexts.notAnswered);
      expect(h.mediaFactory.latest.disposed, isTrue);
    });

    fakeAsync((async) {
      final h = _Harness();
      addTearDown(h.dispose);
      h.container.read(callControllerProvider);
      _emitIncoming(h);
      async.flushMicrotasks();

      async.elapse(const Duration(seconds: 35));
      async.flushMicrotasks();
      expect(h.state.phase, CallPhase.ended);
      expect(h.state.endReason, CallEndReason.timeout);
      expect(h.state.errorText, CallTexts.missed);
    });
  });

  test('远端 call_ended 文案映射;未知 reason 归一 hangup;重复/未知 callId 幂等', () {
    const cases = <String, String>{
      'rejected': CallTexts.rejectedByPeer,
      'cancelled': CallTexts.cancelledByPeer,
      'timeout': CallTexts.notAnswered,
      'peer_disconnected': CallTexts.peerDisconnected,
      'blocked': CallTexts.blocked,
      'answered_elsewhere': CallTexts.answeredElsewhere,
      'hangup': CallTexts.hangup,
      'some_future_reason': CallTexts.hangup,
    };
    for (final entry in cases.entries) {
      fakeAsync((async) {
        final h = _Harness();
        addTearDown(h.dispose);
        h.container.read(callControllerProvider);
        unawaited(h.controller.startCall('u9'));
        async.flushMicrotasks();

        h.imClient.emit(ImCallEnded(callId: _callId, reason: entry.key));
        async.flushMicrotasks();

        expect(h.state.phase, CallPhase.ended, reason: entry.key);
        expect(
          h.state.endReason,
          entry.key == 'some_future_reason'
              ? CallEndReason.hangup
              : CallEndReason.fromWire(entry.key),
          reason: entry.key,
        );
        expect(h.state.errorText, entry.value, reason: entry.key);
        expect(h.mediaFactory.latest.disposed, isTrue, reason: entry.key);

        h.imClient.emit(const ImCallEnded(callId: _callId, reason: 'blocked'));
        h.imClient.emit(
          const ImCallEnded(callId: 'ffffffffffffffffffffffffffffffff', reason: 'hangup'),
        );
        async.flushMicrotasks();
        expect(h.state.errorText, entry.value, reason: entry.key);
      });
    }
  });

  test('音频中断结束通话;connecting/inCall 的 failed 结束并释放媒体', () {
    fakeAsync((async) {
      final h = _Harness();
      addTearDown(h.dispose);
      _driveToInCall(async, h);
      final media = h.mediaFactory.latest;

      media.emitAudioInterrupted();
      async.flushMicrotasks();

      expect(h.state.phase, CallPhase.ended);
      expect(h.state.endReason, CallEndReason.peerDisconnected);
      expect(h.state.errorText, CallTexts.peerDisconnected);
      expect(media.disposed, isTrue);
      expect(h.imClient.log, contains('call_end:$_callId'));
    });

    fakeAsync((async) {
      final h = _Harness();
      addTearDown(h.dispose);
      h.container.read(callControllerProvider);
      unawaited(h.controller.startCall('u9'));
      async.flushMicrotasks();
      h.imClient.emit(const ImCallAnswered(callId: _callId, peer: 'u9'));
      async.flushMicrotasks();
      final media = h.mediaFactory.latest;

      media.emitConnectionState(CallConnectionState.failed);
      async.flushMicrotasks();

      expect(h.state.phase, CallPhase.ended);
      expect(h.state.endReason, CallEndReason.timeout);
      expect(h.state.errorText, CallTexts.connectFailed);
      expect(media.disposed, isTrue);
    });

    fakeAsync((async) {
      final h = _Harness();
      addTearDown(h.dispose);
      _driveToInCall(async, h);
      final media = h.mediaFactory.latest;

      media.emitConnectionState(CallConnectionState.failed);
      async.flushMicrotasks();

      expect(h.state.phase, CallPhase.ended);
      expect(h.state.endReason, CallEndReason.peerDisconnected);
      expect(h.state.errorText, CallTexts.peerDisconnected);
      expect(media.disposed, isTrue);
    });
  });

  test('应用生命周期:inactive 不处理;inCall paused 结束;incoming hidden 自动拒绝;ringingOut hidden 取消', () {
    fakeAsync((async) {
      final h = _Harness();
      addTearDown(h.dispose);
      _driveToInCall(async, h);
      final media = h.mediaFactory.latest;

      h.controller.handleLifecycleState(AppLifecycleState.inactive);
      async.flushMicrotasks();
      expect(h.state.phase, CallPhase.inCall);
      expect(media.disposed, isFalse);

      h.controller.handleLifecycleState(AppLifecycleState.paused);
      async.flushMicrotasks();
      expect(h.state.phase, CallPhase.idle);
      expect(h.state.endReason, CallEndReason.hangup);
      expect(h.state.errorText, CallTexts.ended);
      expect(media.disposed, isTrue);
      expect(h.imClient.log, contains('call_end:$_callId'));
    });

    fakeAsync((async) {
      final h = _Harness();
      addTearDown(h.dispose);
      h.container.read(callControllerProvider);
      _emitIncoming(h);
      async.flushMicrotasks();

      h.controller.handleLifecycleState(AppLifecycleState.hidden);
      async.flushMicrotasks();

      expect(h.state.phase, CallPhase.idle);
      expect(h.state.endReason, CallEndReason.rejected);
      expect(h.state.errorText, CallTexts.rejected);
      expect(h.imClient.log, contains('call_reject:$_callId'));
    });

    fakeAsync((async) {
      final h = _Harness();
      addTearDown(h.dispose);
      h.container.read(callControllerProvider);
      unawaited(h.controller.startCall('u9'));
      async.flushMicrotasks();

      h.controller.handleLifecycleState(AppLifecycleState.detached);
      async.flushMicrotasks();

      expect(h.state.phase, CallPhase.idle);
      expect(h.state.endReason, CallEndReason.cancelled);
      expect(h.state.errorText, CallTexts.cancelled);
      expect(h.mediaFactory.latest.disposed, isTrue);
      expect(h.imClient.log, contains('call_cancel:$_callId'));
    });
  });

  test('平台不支持与呼叫自己:不发起请求并给出中文提示', () {
    fakeAsync((async) {
      final h = _Harness(supported: false);
      addTearDown(h.dispose);
      h.container.read(callControllerProvider);

      unawaited(h.controller.startCall('u9'));
      async.flushMicrotasks();

      expect(h.state.phase, CallPhase.idle);
      expect(h.state.errorText, CallTexts.unsupported);
      expect(h.imClient.log.where((line) => line.startsWith('call_invite')), isEmpty);
    });

    fakeAsync((async) {
      final h = _Harness(selfImId: 'u3');
      addTearDown(h.dispose);
      h.container.read(callControllerProvider);

      unawaited(h.controller.startCall('u3'));
      async.flushMicrotasks();

      expect(h.state.phase, CallPhase.idle);
      expect(h.state.errorText, CallTexts.selfCall);
      expect(h.credentials.fetchCount, 0);
      expect(h.imClient.log.where((line) => line.startsWith('call_invite')), isEmpty);
    });
  });

  test('非 idle 时收到新来电忽略,不覆盖当前来电', () {
    fakeAsync((async) {
      final h = _Harness();
      addTearDown(h.dispose);
      h.container.read(callControllerProvider);
      _emitIncoming(h);
      async.flushMicrotasks();

      h.imClient.emit(
        const ImCallIncoming(
          callId: 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',
          from: 'u8',
          fromProfile: CallPeerProfile(),
          ts: 2,
        ),
      );
      async.flushMicrotasks();

      expect(h.state.callId, _callId);
      expect(h.state.peerId, 'u9');
      expect(h.state.phase, CallPhase.incoming);
    });
  });

  test('createOffer 失败或 setRemoteAnswer 失败:结束并提示无法建立语音连接', () {
    fakeAsync((async) {
      final h = _Harness();
      addTearDown(h.dispose);
      h.container.read(callControllerProvider);
      unawaited(h.controller.startCall('u9'));
      async.flushMicrotasks();
      final media = h.mediaFactory.latest;
      media.createOfferError = Exception('boom');

      h.imClient.emit(const ImCallAnswered(callId: _callId, peer: 'u9'));
      async.flushMicrotasks();

      expect(h.state.phase, CallPhase.ended);
      expect(h.state.endReason, CallEndReason.timeout);
      expect(h.state.errorText, CallTexts.connectFailed);
      expect(media.disposed, isTrue);
      expect(h.imClient.log, contains('call_end:$_callId'));
    });

    fakeAsync((async) {
      final h = _Harness();
      addTearDown(h.dispose);
      h.container.read(callControllerProvider);
      unawaited(h.controller.startCall('u9'));
      async.flushMicrotasks();
      h.imClient.emit(const ImCallAnswered(callId: _callId, peer: 'u9'));
      async.flushMicrotasks();
      final media = h.mediaFactory.latest;
      media.setRemoteAnswerError = Exception('bad answer');

      h.imClient.emit(
        const ImCallSignal(callId: _callId, signal: {'kind': 'answer', 'sdp': 'bad'}),
      );
      async.flushMicrotasks();

      expect(h.state.phase, CallPhase.ended);
      expect(h.state.endReason, CallEndReason.timeout);
      expect(h.state.errorText, CallTexts.connectFailed);
      expect(media.disposed, isTrue);
    });
  });
}

void _emitIncoming(_Harness h) {
  h.imClient.emit(
    const ImCallIncoming(
      callId: _callId,
      from: 'u9',
      fromProfile: CallPeerProfile(nickname: '小红', avatar: ''),
      ts: 1720000000000,
    ),
  );
}

void _driveToInCall(FakeAsync async, _Harness h) {
  h.container.read(callControllerProvider);
  unawaited(h.controller.startCall('u9'));
  async.flushMicrotasks();
  expect(h.state.phase, CallPhase.ringingOut);
  h.imClient.emit(const ImCallAnswered(callId: _callId, peer: 'u9'));
  async.flushMicrotasks();
  expect(h.state.phase, CallPhase.connecting);
  h.mediaFactory.latest.emitConnectionState(CallConnectionState.connected);
  async.flushMicrotasks();
  expect(h.state.phase, CallPhase.inCall);
}

class _RecordingImClient extends FakeImClient {
  final List<Map<String, dynamic>> signals = [];
  Object? inviteError;
  Object? acceptError;
  Object? rejectError;
  Object? cancelError;
  Object? endError;
  Completer<void>? inviteGate;
  Completer<void>? acceptGate;

  @override
  Future<void> inviteCall({required String to, required String callId}) async {
    await super.inviteCall(to: to, callId: callId);
    final gate = inviteGate;
    if (gate != null) await gate.future;
    if (inviteError != null) throw inviteError!;
  }

  @override
  Future<void> acceptCall({required String callId}) async {
    await super.acceptCall(callId: callId);
    final gate = acceptGate;
    if (gate != null) await gate.future;
    if (acceptError != null) throw acceptError!;
  }

  @override
  Future<void> rejectCall({required String callId}) async {
    await super.rejectCall(callId: callId);
    if (rejectError != null) throw rejectError!;
  }

  @override
  Future<void> cancelCall({required String callId}) async {
    await super.cancelCall(callId: callId);
    if (cancelError != null) throw cancelError!;
  }

  @override
  Future<void> endCall({required String callId}) async {
    await super.endCall(callId: callId);
    if (endError != null) throw endError!;
  }

  @override
  Future<void> sendCallSignal({
    required String callId,
    required Map<String, dynamic> signal,
  }) async {
    signals.add({'callId': callId, 'signal': Map<String, dynamic>.from(signal)});
    await super.sendCallSignal(callId: callId, signal: signal);
  }
}

class _FakeTurnCredentialsRepository extends TurnCredentialsRepository {
  _FakeTurnCredentialsRepository({this.error}) : super(ApiClient(Dio()));

  final Object? error;
  int fetchCount = 0;

  @override
  Future<TurnCredentials> fetch() async {
    fetchCount++;
    if (error != null) throw error!;
    return _testCredentials;
  }
}

class _MediaFactory {
  final List<FakeCallMedia> created = [];
  final List<TurnCredentials> credentialsSeen = [];
  Object? requestMicrophoneError;
  Object? createOfferError;
  Completer<void>? requestMicrophoneGate;
  Completer<void>? createOfferGate;

  FakeCallMedia get latest => created.last;

  bool get hasMedia => created.isNotEmpty;

  CallMediaEngine create(TurnCredentials credentials, CallMediaCallbacks callbacks) {
    credentialsSeen.add(credentials);
    final media = FakeCallMedia(credentials: credentials, callbacks: callbacks);
    media.requestMicrophoneError = requestMicrophoneError;
    media.createOfferError = createOfferError;
    media.requestMicrophoneGate = requestMicrophoneGate;
    media.createOfferGate = createOfferGate;
    created.add(media);
    return media;
  }
}

class _SelfImManager extends ImManager {
  _SelfImManager(this.selfId);

  final String selfId;

  @override
  ImStatus build() => ImLoggedIn(selfId);
}

class _Harness {
  _Harness({
    Object? credentialsError,
    bool supported = true,
    String? selfImId,
  }) : credentials = _FakeTurnCredentialsRepository(error: credentialsError) {
    container = ProviderContainer(
      overrides: [
        imClientProvider.overrideWithValue(imClient),
        turnCredentialsProvider.overrideWithValue(credentials),
        callMediaFactoryProvider.overrideWithValue(mediaFactory.create),
        callPlatformSupportedProvider.overrideWithValue(supported),
        callIdGeneratorProvider.overrideWithValue(() => _callId),
        if (selfImId != null)
          imStatusProvider.overrideWith(() => _SelfImManager(selfImId)),
      ],
    );
  }

  final _RecordingImClient imClient = _RecordingImClient();
  final _MediaFactory mediaFactory = _MediaFactory();
  final _FakeTurnCredentialsRepository credentials;
  late final ProviderContainer container;

  CallController get controller => container.read(callControllerProvider.notifier);

  CallState get state => container.read(callControllerProvider);

  void dispose() {
    container.dispose();
    imClient.dispose();
  }
}
