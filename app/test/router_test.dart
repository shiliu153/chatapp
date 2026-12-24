import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';

import 'package:chatapp_app/core/theme/ember_motion.dart';
import 'package:chatapp_app/features/bot/memories_page.dart';
import 'package:chatapp_app/features/friends/friend_request_page.dart';
import 'package:chatapp_app/features/friends/qr_page.dart';
import 'package:chatapp_app/features/friends/requests_page.dart';
import 'package:chatapp_app/features/settings/feedback_page.dart';
import 'package:chatapp_app/features/settings/notification_settings_page.dart';
import 'package:chatapp_app/features/shell/home_shell.dart';
import 'package:chatapp_app/router.dart';

import 'support/harness.dart';
import 'support/sample_data.dart';
import 'support/scripted_adapter.dart';

const _loggedIn = {'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 7};

/// 路由表(`lib/router.dart`)此前一条用例都没走过:点进去的二级页各有自己的测试,
/// 但「这个路径真的配到那个页面、查询参数真的取出来」只有这里能验。
void main() {
  ScriptedAdapter base() => ScriptedAdapter({
        'POST /auth/token/refresh': (options) => ok({'access': 'a2', 'refresh': 'r2'}),
        'GET /users/me': (options) => ok(profileJson(nickname: '小明', userId: 7)),
        // 广场给一条数据:空态有常驻涟漪动画,pumpAndSettle 会超时
        'GET /posts': (options) => ok(pageJson([postJson(id: 1, text: '广场的')])),
        'GET /presence': (options) => ok({'results': []}),
      });

  Future<GoRouter> pumpHome(WidgetTester tester, ScriptedAdapter adapter) async {
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await tester.pumpAndSettle();
    return GoRouter.of(tester.element(find.byType(HomeShell)));
  }

  testWidgets('/settings/notifications → 通知设置页', (tester) async {
    final router = await pumpHome(tester, base());

    router.push('/settings/notifications');
    await tester.pumpAndSettle();

    expect(find.byType(NotificationSettingsPage), findsOneWidget);
  });

  testWidgets('/bot/memories → 记忆页(走二级页转场)', (tester) async {
    final adapter = base();
    adapter.routes['GET /bots/memories'] = (options) => ok(botMemoriesJson());
    final router = await pumpHome(tester, adapter);

    router.push('/bot/memories');
    await tester.pumpAndSettle();

    expect(find.byType(BotMemoriesPage), findsOneWidget);
  });

  testWidgets('/settings/feedback → 反馈页', (tester) async {
    final router = await pumpHome(tester, base());

    router.push('/settings/feedback');
    await tester.pumpAndSettle();

    expect(find.byType(FeedbackPage), findsOneWidget);
  });

  testWidgets('/friends/requests?tab=sent → 申请收件箱落在「我发出的」', (tester) async {
    final adapter = base();
    adapter.routes['GET /friends/requests'] = (options) => ok({
          'sent': {'results': []},
          'received': {'results': []},
        });
    final router = await pumpHome(tester, adapter);

    router.push('/friends/requests?tab=sent');
    await tester.pumpAndSettle();

    final page = tester.widget<FriendRequestsPage>(find.byType(FriendRequestsPage));
    expect(page.initialTab, FriendRequestsTab.sent);
  });

  testWidgets('/friends/request?payload= → 申请页拿到原始 payload', (tester) async {
    final adapter = base();
    adapter.routes['POST /friends/qr/resolve'] = (options) => ok({
          'user_id': 8,
          'nickname': '小雨',
          'gender': 'female',
          'age': 24,
          'city': '上海',
          'tags': [],
          'photos': [],
          'relation': 'none',
          'expires_at': '2026-12-31T00:00:00+08:00',
        });
    final router = await pumpHome(tester, adapter);

    const payload = 'chatapp://add/u/8?e=1765000000&k=9f2c';
    router.push('/friends/request?payload=${Uri.encodeComponent(payload)}');
    await tester.pumpAndSettle();

    final page = tester.widget<FriendRequestPage>(find.byType(FriendRequestPage));
    expect(page.payload, payload);
  });

  testWidgets('/friends/qr → 我的二维码页', (tester) async {
    final adapter = base();
    final now = DateTime.now();
    adapter.routes['GET /users/me/qr'] = (options) => ok({
          'payload': 'chatapp://add/u/7?e=1&k=abc',
          'expires_at': now.millisecondsSinceEpoch ~/ 1000 + 600,
          'ttl': 600,
        });
    final router = await pumpHome(tester, adapter);

    router.push('/friends/qr');
    // 页面里有 1 秒倒计时:不能 pumpAndSettle
    await pumpFrames(tester);

    expect(find.byType(MyQrPage), findsOneWidget);

    // 卸载页面,别把倒计时 Timer 留到用例结束
    await tester.pumpWidget(const SizedBox());
  });

  testWidgets('subPageRoute:正常模式是右滑入(320ms + SlideTransition)', (tester) async {
    await _runTransition(tester, reduced: false);
    expect(find.ancestor(of: find.text('B'), matching: find.byType(SlideTransition)),
        findsWidgets);
    final context = tester.element(find.text('B'));
    expect(ModalRoute.of(context)!.transitionDuration,
        const Duration(milliseconds: 320));
  });

  testWidgets('subPageRoute:减弱动态效果 → 120ms 淡入,不位移', (tester) async {
    await _runTransition(tester, reduced: true);
    final context = tester.element(find.text('B'));
    expect(ModalRoute.of(context)!.transitionDuration, EmberMotion.reduced);
    expect(find.ancestor(of: find.text('B'), matching: find.byType(SlideTransition)),
        findsNothing);
  });
}

/// 起一个只有两条路由的最小 GoRouter:`/` → 「A」,`/b` 走 `subPageRoute`。
Future<void> _runTransition(WidgetTester tester, {required bool reduced}) async {
  final router = GoRouter(
    initialLocation: '/',
    routes: [
      GoRoute(path: '/', builder: (_, _) => const Scaffold(body: Text('A'))),
      GoRoute(
        path: '/b',
        pageBuilder: (context, state) => subPageRoute(context, state, const Scaffold(body: Text('B'))),
      ),
    ],
  );
  await tester.pumpWidget(MaterialApp.router(
    routerConfig: router,
    builder: (context, child) => MediaQuery(
      data: MediaQuery.of(context).copyWith(disableAnimations: reduced),
      child: child!,
    ),
  ));
  await tester.pumpAndSettle();
  router.push('/b');
  await tester.pump();
  await tester.pump(const Duration(milliseconds: 100));
}
