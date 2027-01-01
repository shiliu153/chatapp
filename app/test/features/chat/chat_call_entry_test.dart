import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:chatapp_app/call/call_controller.dart';
import 'package:chatapp_app/call/call_models.dart';
import 'package:chatapp_app/core/providers.dart';
import 'package:chatapp_app/features/auth/session.dart';
import 'package:chatapp_app/features/bot/bot_card_controller.dart';
import 'package:chatapp_app/features/bot/models.dart';
import 'package:chatapp_app/features/chat/chat_page.dart';
import 'package:chatapp_app/features/presence/presence_controller.dart';
import 'package:chatapp_app/im/im_client.dart';
import 'package:chatapp_app/im/im_manager.dart';

import '../../support/fake_call_controller.dart';
import '../../support/fake_im_client.dart';
import '../../support/harness.dart';
import '../../support/heart_theme.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

/// IM 已登录态(裸 await 走 dio 登录会在假时钟下死锁,登录流程另有测试)。
class _LoggedInImManager extends ImManager {
  @override
  ImStatus build() => const ImLoggedIn('u3');
}

/// 会话已登录(matches 缓存依赖它才会去拉数据)。
class _LoggedInSession extends SessionController {
  @override
  SessionState build() => const SessionLoggedIn();
}

const _boundBot = BotInstance(
  userId: 37,
  name: '林夏',
  city: '绍兴',
  occupation: '绘本作者',
  avatarUrl: '',
  sessionId: 9,
);

void main() {
  late ScriptedAdapter adapter;
  late FakeImClient fake;

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    adapter = ScriptedAdapter({
      'GET /matches': (options) => ok(pageJson([matchJson(userId: 9, nickname: '小红')])),
      'GET /users/me': (options) => ok(profileJson()),
      'GET /presence': (options) => ok({'results': []}),
    });
    fake = FakeImClient();
    addTearDown(fake.dispose);
  });

  Future<FakeCallController> pumpChat(
    WidgetTester tester, {
    String peerId = 'u9',
    Future<BotInstance?>? botBinding,
    bool callSupported = true,
  }) async {
    final fakeController = FakeCallController(const CallState());
    final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))..httpClientAdapter = adapter;
    final container = ProviderContainer(overrides: [
      baseDioProvider.overrideWithValue(dio),
      refreshDioProvider.overrideWithValue(dio),
      imClientProvider.overrideWithValue(fake),
      imStatusProvider.overrideWith(_LoggedInImManager.new),
      sessionProvider.overrideWith(_LoggedInSession.new),
      presenceRefreshIntervalProvider.overrideWithValue(null),
      callControllerProvider.overrideWith(() => fakeController),
      callPlatformSupportedProvider.overrideWithValue(callSupported),
      botBindingProvider
          .overrideWith((ref) => botBinding ?? Future<BotInstance?>.value(null)),
    ]);
    addTearDown(container.dispose);
    final router = GoRouter(
      initialLocation: '/chat/$peerId',
      routes: [
        GoRoute(
          path: '/chat/:peerId',
          builder: (context, state) => ChatPage(
            peerId: state.pathParameters['peerId']!,
            pickImage: () async => null,
          ),
        ),
        GoRoute(
          path: '/bot/memories',
          builder: (context, state) => const Scaffold(body: Text('记忆页')),
        ),
      ],
    );
    await tester.pumpWidget(UncontrolledProviderScope(
      container: container,
      child: MaterialApp.router(theme: heartTheme, routerConfig: router),
    ));
    await pumpFrames(tester);
    return fakeController;
  }

  testWidgets('已配对真人会话:顶栏显示电话入口(读屏「语音通话」),点击触发 startCall', (tester) async {
    final handle = tester.ensureSemantics();
    final controller = await pumpChat(tester, peerId: 'u9');

    expect(find.byKey(const Key('chat.call')), findsOneWidget);
    expect(find.byKey(const Key('chat.unmatchedBanner')), findsNothing);
    expect(find.bySemanticsLabel('语音通话'), findsOneWidget);

    await tester.tap(find.byKey(const Key('chat.call')));
    await tester.pump();
    expect(controller.calls, contains('startCall:u9'));

    handle.dispose();
  });

  testWidgets('未配对(不在 matches)不显示电话入口,横幅照旧', (tester) async {
    adapter.routes['GET /matches'] = (options) => ok(pageJson([]));
    await pumpChat(tester, peerId: 'u9');

    expect(find.byKey(const Key('chat.unmatchedBanner')), findsOneWidget);
    expect(find.byKey(const Key('chat.call')), findsNothing);
  });

  testWidgets('bot 会话不显示电话入口,更多菜单仍保留 Ta 的记忆', (tester) async {
    await pumpChat(
      tester,
      peerId: 'u37',
      botBinding: Future<BotInstance?>.value(_boundBot),
    );

    expect(find.byKey(const Key('chat.unmatchedBanner')), findsNothing);
    expect(find.byKey(const Key('chat.call')), findsNothing);

    await tester.tap(find.byKey(const Key('chat.more')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('chat.menu.memories')), findsOneWidget);
    expect(find.byKey(const Key('chat.menu.unmatch')), findsNothing);
  });

  testWidgets('系统通知会话不显示电话入口', (tester) async {
    await pumpChat(tester, peerId: systemNoticePeerId);

    expect(find.byKey(const Key('chat.call')), findsNothing);
  });

  testWidgets('平台不支持语音通话时不显示入口', (tester) async {
    await pumpChat(tester, peerId: 'u9', callSupported: false);

    expect(find.byKey(const Key('chat.call')), findsNothing);
  });
}
