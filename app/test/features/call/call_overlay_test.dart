import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/call/call_controller.dart';
import 'package:chatapp_app/call/call_models.dart';
import 'package:chatapp_app/core/theme/app_theme.dart';
import 'package:chatapp_app/features/call/call_overlay.dart';

import '../../support/fake_call_controller.dart';

const _callId = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa';

const _incoming = CallState(
  phase: CallPhase.incoming,
  callId: _callId,
  peerId: 'u9',
  peerProfile: CallPeerProfile(nickname: '小红', avatar: ''),
  direction: CallDirection.incoming,
);

Future<FakeCallController> pumpOverlay(
  WidgetTester tester,
  CallState initial, {
  Brightness brightness = Brightness.light,
}) async {
  final controller = FakeCallController(initial);
  final container = ProviderContainer(
    overrides: [callControllerProvider.overrideWith(() => controller)],
  );
  addTearDown(container.dispose);
  final navigatorKey = GlobalKey<NavigatorState>();
  await tester.pumpWidget(
    UncontrolledProviderScope(
      container: container,
      child: MaterialApp(
        theme: buildAppTheme(brightness: brightness),
        navigatorKey: navigatorKey,
        builder: (context, child) => CallOverlayHost(
          navigatorKey: navigatorKey,
          child: child ?? const SizedBox.shrink(),
        ),
        home: const Scaffold(body: Center(child: Text('聊天页'))),
      ),
    ),
  );
  await tester.pump();
  return controller;
}

void main() {
  testWidgets('idle 不渲染来电条、通话页与提示', (tester) async {
    await pumpOverlay(tester, const CallState());

    expect(find.byKey(const Key('call.incoming')), findsNothing);
    expect(find.byKey(const Key('call.overlay')), findsNothing);
    expect(find.byKey(const Key('call.notice')), findsNothing);
    expect(find.text('聊天页'), findsOneWidget);
  });

  testWidgets('incoming 渲染全局来电条:昵称/邀请文案,拒绝与接听触发控制器', (tester) async {
    final controller = await pumpOverlay(tester, _incoming);

    expect(find.byKey(const Key('call.incoming')), findsOneWidget);
    expect(find.text('小红'), findsOneWidget);
    expect(find.text(CallTexts.invitation), findsOneWidget);
    expect(find.byKey(const Key('call.accept')), findsOneWidget);
    expect(find.byKey(const Key('call.reject')), findsOneWidget);

    await tester.tap(find.byKey(const Key('call.reject')));
    await tester.pump();
    expect(controller.calls, contains('reject'));

    await tester.tap(find.byKey(const Key('call.accept')));
    await tester.pump();
    expect(controller.calls, contains('accept'));
  });

  testWidgets('来电没有资料时昵称回落 peerId', (tester) async {
    await pumpOverlay(
      tester,
      const CallState(
        phase: CallPhase.incoming,
        callId: _callId,
        peerId: 'u9',
        direction: CallDirection.incoming,
      ),
    );

    expect(find.byKey(const Key('call.incoming')), findsOneWidget);
    expect(find.text('u9'), findsOneWidget);
  });

  testWidgets('活动阶段推全屏通话页:状态文案、计时、静音/扬声器状态与挂断/结束按钮', (tester) async {
    final controller = await pumpOverlay(
      tester,
      const CallState(
        phase: CallPhase.inviting,
        callId: _callId,
        peerId: 'u9',
        direction: CallDirection.outgoing,
      ),
    );
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('call.overlay')), findsOneWidget);
    expect(find.text('u9'), findsOneWidget);
    expect(_statusText(tester), CallTexts.calling);
    expect(find.byKey(const Key('call.mute')), findsNothing);
    expect(find.byKey(const Key('call.speaker')), findsNothing);
    expect(find.text('取消'), findsOneWidget);

    await tester.tap(find.byKey(const Key('call.hangup')));
    await tester.pump();
    expect(controller.calls, contains('hangUp'));

    controller.setState(
      const CallState(
        phase: CallPhase.ringingOut,
        callId: _callId,
        peerId: 'u9',
        direction: CallDirection.outgoing,
      ),
    );
    await tester.pump();
    expect(_statusText(tester), CallTexts.calling);

    controller.setState(
      const CallState(
        phase: CallPhase.connecting,
        callId: _callId,
        peerId: 'u9',
        direction: CallDirection.outgoing,
      ),
    );
    await tester.pump();
    expect(_statusText(tester), CallTexts.connecting);
    expect(find.byKey(const Key('call.mute')), findsOneWidget);
    expect(find.byKey(const Key('call.speaker')), findsOneWidget);
    expect(find.text('挂断'), findsOneWidget);

    controller.setState(
      const CallState(
        phase: CallPhase.inCall,
        callId: _callId,
        peerId: 'u9',
        peerProfile: CallPeerProfile(nickname: '小红', avatar: ''),
        direction: CallDirection.outgoing,
        elapsedSeconds: 125,
        muted: true,
        speakerOn: true,
      ),
    );
    await tester.pump();

    expect(_statusText(tester), '通话中 02:05');
    expect(tester.widget<Text>(find.byKey(const Key('call.peerName'))).data, '小红');
    expect(find.text('取消静音'), findsOneWidget);
    expect(find.text('听筒'), findsOneWidget);

    await tester.tap(find.byKey(const Key('call.mute')));
    await tester.pump();
    expect(controller.calls, contains('toggleMute'));

    await tester.tap(find.byKey(const Key('call.speaker')));
    await tester.pump();
    expect(controller.calls, contains('toggleSpeaker'));

    controller.setState(
      const CallState(
        phase: CallPhase.ended,
        callId: _callId,
        peerId: 'u9',
        direction: CallDirection.outgoing,
        endReason: CallEndReason.rejected,
        errorText: CallTexts.rejectedByPeer,
      ),
    );
    await tester.pump();

    expect(_statusText(tester), CallTexts.rejectedByPeer);
    expect(find.byKey(const Key('call.hangup')), findsNothing);
    expect(find.byKey(const Key('call.dismiss')), findsOneWidget);

    await tester.tap(find.byKey(const Key('call.dismiss')));
    await tester.pump();
    expect(controller.calls, contains('dismiss'));

    controller.setState(const CallState());
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('call.overlay')), findsNothing);
    expect(find.text('聊天页'), findsOneWidget);
  });

  testWidgets('通话页 PopScope 拦截系统返回键,只能点挂断并由 dismiss 回到原页面', (tester) async {
    final controller = await pumpOverlay(
      tester,
      const CallState(
        phase: CallPhase.inCall,
        callId: _callId,
        peerId: 'u9',
        direction: CallDirection.outgoing,
        elapsedSeconds: 12,
      ),
    );
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('call.overlay')), findsOneWidget);
    expect(_statusText(tester), '通话中 00:12');

    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('call.overlay')), findsOneWidget);
    expect(find.text('聊天页'), findsNothing);

    await tester.tap(find.byKey(const Key('call.hangup')));
    await tester.pump();
    expect(controller.calls, contains('hangUp'));

    controller.setState(
      const CallState(
        phase: CallPhase.ended,
        callId: _callId,
        peerId: 'u9',
        direction: CallDirection.outgoing,
        endReason: CallEndReason.hangup,
        errorText: CallTexts.hangup,
      ),
    );
    await tester.pump();
    expect(find.byKey(const Key('call.overlay')), findsOneWidget);

    await tester.tap(find.byKey(const Key('call.dismiss')));
    await tester.pump();
    expect(controller.calls, contains('dismiss'));

    controller.setState(const CallState());
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('call.overlay')), findsNothing);
    expect(find.text('聊天页'), findsOneWidget);
  });

  testWidgets('idle + errorText 显示顶部提示条,知道了触发 dismiss', (tester) async {
    final controller = await pumpOverlay(
      tester,
      const CallState(errorText: CallTexts.micPermission),
    );

    expect(find.byKey(const Key('call.notice')), findsOneWidget);
    expect(find.text(CallTexts.micPermission), findsOneWidget);

    await tester.tap(find.byKey(const Key('call.notice.close')));
    await tester.pump();
    expect(controller.calls, contains('dismiss'));
  });

  testWidgets('深色模式下来电条与通话页正常渲染', (tester) async {
    final controller = await pumpOverlay(
      tester,
      _incoming,
      brightness: Brightness.dark,
    );
    expect(find.byKey(const Key('call.incoming')), findsOneWidget);
    expect(find.text('小红'), findsOneWidget);

    controller.setState(
      const CallState(
        phase: CallPhase.inCall,
        callId: _callId,
        peerId: 'u9',
        direction: CallDirection.outgoing,
      ),
    );
    await tester.pump();
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('call.overlay')), findsOneWidget);
    expect(_statusText(tester), '通话中 00:00');
  });
}

String? _statusText(WidgetTester tester) =>
    tester.widget<Text>(find.byKey(const Key('call.status'))).data;
