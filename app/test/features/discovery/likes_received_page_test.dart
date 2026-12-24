import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:chatapp_app/core/providers.dart';
import 'package:chatapp_app/features/auth/session.dart';
import 'package:chatapp_app/features/discovery/likes_received_page.dart';
import 'package:chatapp_app/features/presence/presence_controller.dart';
import 'package:chatapp_app/features/profile/user_profile_page.dart';

import '../../support/harness.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';
import '../../support/heart_theme.dart';

void main() {
  late ScriptedAdapter adapter;

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    adapter = ScriptedAdapter({});
  });

  Future<void> pumpPage(WidgetTester tester, {GoRouter? router}) async {
    final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))..httpClientAdapter = adapter;
    final container = ProviderContainer(overrides: [
      baseDioProvider.overrideWithValue(dio),
      refreshDioProvider.overrideWithValue(dio),
      // 关掉周期定时器:跳到资料页后在线状态/心跳会起 Timer,测试结束会报 pending timer
      heartbeatIntervalProvider.overrideWithValue(null),
      presenceRefreshIntervalProvider.overrideWithValue(null),
    ]);
    addTearDown(container.dispose);
    await tester.pumpWidget(UncontrolledProviderScope(
      container: container,
      child: router == null
          ? MaterialApp(theme: heartTheme, home: const LikesReceivedPage())
          : MaterialApp.router(theme: heartTheme, routerConfig: router),
    ));
    await pumpFrames(tester); // 骨架/空态涟漪都是无限动画,不能 pumpAndSettle
  }

  /// 带路由的夹具:验证页面里 `context.push` / `context.go` 的跳转目标。
  GoRouter routed() => GoRouter(
        initialLocation: '/likes',
        routes: [
          GoRoute(path: '/likes', builder: (_, _) => const LikesReceivedPage()),
          GoRoute(
            path: '/users/:id',
            builder: (context, state) =>
                UserProfilePage(userId: int.parse(state.pathParameters['id']!)),
          ),
          GoRoute(
            path: '/onboarding',
            builder: (_, _) => const Scaffold(body: Text('ONBOARDING')),
          ),
          GoRoute(
            path: '/chat/:peerId',
            builder: (context, state) =>
                Scaffold(body: Text('CHAT:${state.pathParameters['peerId']}')),
          ),
        ],
      );

  testWidgets('空态', (tester) async {
    adapter.routes['GET /discovery/likes'] = (options) => ok(pageJson([]));
    await pumpPage(tester);
    expect(find.byKey(const Key('likes.empty')), findsOneWidget);
    expect(find.text('还没有人喜欢你'), findsOneWidget);
  });

  testWidgets('列表渲染昵称/年龄/城市/标签/时间', (tester) async {
    adapter.routes['GET /discovery/likes'] = (options) => ok(pageJson([
          likeReceivedJson(userId: 9, nickname: '小红', tags: [tagJson(1, '旅行')]),
        ]));
    await pumpPage(tester);
    expect(find.text('小红'), findsOneWidget);
    expect(find.textContaining('25 岁'), findsOneWidget);
    expect(find.textContaining('旅行'), findsOneWidget);
    expect(find.byKey(const Key('likes.accept.9')), findsOneWidget);
  });

  testWidgets('回喜欢 → 行移除并弹配对动效', (tester) async {
    adapter.routes['GET /discovery/likes'] = (options) => ok(pageJson([
          likeReceivedJson(userId: 9, nickname: '小红'),
          likeReceivedJson(userId: 10, nickname: '小刚'),
        ]));
    adapter.routes['GET /users/me'] = (options) => ok(profileJson());
    adapter.routes['POST /discovery/swipe'] = (options) => ok({'matched': true});
    await pumpPage(tester);

    await tester.tap(find.byKey(const Key('likes.accept.9')));
    await tester.pumpAndSettle();

    expect(find.text('你们已互相喜欢'), findsOneWidget);
    expect(find.byKey(const Key('likes.row.9')), findsNothing);
    final request = adapter.log.lastWhere((item) => item.method == 'POST');
    expect(request.data, {'target_user_id': 9, 'action': 'like'});
  });

  testWidgets('加载失败 → 错误态,重试成功', (tester) async {
    adapter.routes['GET /discovery/likes'] = offline;
    await pumpPage(tester);
    expect(find.byKey(const Key('likes.retry')), findsOneWidget);

    adapter.routes['GET /discovery/likes'] =
        (options) => ok(pageJson([likeReceivedJson(userId: 9, nickname: '小红')]));
    await tester.tap(find.byKey(const Key('likes.retry')));
    await pumpFrames(tester);
    expect(find.text('小红'), findsOneWidget);
  });

  testWidgets('回喜欢但没配对 → AppToast「已喜欢」', (tester) async {
    adapter.routes['GET /discovery/likes'] = (options) => ok(pageJson([
          likeReceivedJson(userId: 9, nickname: '小红'),
          likeReceivedJson(userId: 10, nickname: '小刚'),
        ]));
    adapter.routes['POST /discovery/swipe'] = (options) => ok({'matched': false});
    await pumpPage(tester);

    await tester.tap(find.byKey(const Key('likes.accept.9')));
    await tester.pumpAndSettle();

    expect(find.text('已喜欢'), findsOneWidget);
    expect(find.byKey(const Key('likes.row.9')), findsNothing);
    await drainToast(tester);
  });

  testWidgets('回喜欢失败 → AppToast 后端文案,行还在、按钮恢复可点', (tester) async {
    adapter.routes['GET /discovery/likes'] = (options) => ok(pageJson([
          likeReceivedJson(userId: 9, nickname: '小红'),
        ]));
    adapter.routes['POST /discovery/swipe'] = (options) => jsonError(429, '操作太快了');
    await pumpPage(tester);

    await tester.tap(find.byKey(const Key('likes.accept.9')));
    await tester.pumpAndSettle();

    expect(find.text('操作太快了'), findsOneWidget);
    expect(find.byKey(const Key('likes.row.9')), findsOneWidget);
    await drainToast(tester);
  });

  testWidgets('已配对:配对动效给「去聊天」/「继续滑卡」;点继续滑卡关闭弹层', (tester) async {
    adapter.routes['GET /discovery/likes'] = (options) => ok(pageJson([
          likeReceivedJson(userId: 9, nickname: '小红'),
        ]));
    adapter.routes['GET /users/me'] = (options) => ok(profileJson());
    adapter.routes['POST /discovery/swipe'] = (options) => ok({'matched': true});
    await pumpPage(tester, router: routed());

    await tester.tap(find.byKey(const Key('likes.accept.9')));
    // 配对动效里有常驻粒子动画:带 router 的这一版用有限帧推进,不 pumpAndSettle
    await pumpFrames(tester, frames: 30);
    expect(find.text('你们已互相喜欢'), findsOneWidget);
    expect(find.byKey(const Key('match.goChat')), findsOneWidget);

    await tester.tap(find.byKey(const Key('match.continue')));
    await pumpFrames(tester, frames: 20);

    expect(find.text('你们已互相喜欢'), findsNothing);
    expect(find.byType(LikesReceivedPage), findsOneWidget);
  });

  testWidgets('最后一行回喜欢 → 点「去聊天」进聊天页(列表换空态也不抛 deactivated)', (tester) async {
    adapter.routes['GET /discovery/likes'] = (options) => ok(pageJson([
          likeReceivedJson(userId: 9, nickname: '小红'),
        ]));
    adapter.routes['GET /users/me'] = (options) => ok(profileJson());
    adapter.routes['POST /discovery/swipe'] = (options) => ok({'matched': true});
    await pumpPage(tester, router: routed());

    await tester.tap(find.byKey(const Key('likes.accept.9')));
    await pumpFrames(tester, frames: 40);
    // 接受的是唯一一行 → 列表整体换成空态(`itemBuilder` 那个 context 到此已 deactivate)
    expect(find.byKey(const Key('likes.empty')), findsOneWidget);
    expect(find.byKey(const Key('match.goChat')), findsOneWidget);

    await tester.tap(find.byKey(const Key('match.goChat')));
    await pumpFrames(tester, frames: 40);

    // 2026-12-24:这里曾抛 Looking up a deactivated widget's ancestor is unsafe
    // (「去聊天」回调里用了 itemBuilder 的 context,点下去时它已经随列表一起没了)
    expect(find.text('CHAT:u9'), findsOneWidget);
  });

  testWidgets('点某一行 → 打开该用户的公开资料页', (tester) async {
    adapter.routes['GET /discovery/likes'] = (options) => ok(pageJson([
          likeReceivedJson(userId: 9, nickname: '小红'),
        ]));
    adapter.routes['GET /users/9'] =
        (options) => ok(publicProfileJson(userId: 9, nickname: '小红'));
    adapter.routes['GET /presence'] = (options) => ok({'results': []});
    await pumpPage(tester, router: routed());

    await tester.tap(find.byKey(const Key('likes.row.9')));
    await tester.pumpAndSettle();

    expect(find.byType(UserProfilePage), findsOneWidget);
  });

  testWidgets('空态点「去完善资料」→ /onboarding', (tester) async {
    adapter.routes['GET /discovery/likes'] = (options) => ok(pageJson([]));
    await pumpPage(tester, router: routed());

    await tester.tap(find.byKey(const Key('likes.goOnboarding')));
    await tester.pumpAndSettle();

    expect(find.text('ONBOARDING'), findsOneWidget);
  });

  testWidgets('列表滚到近底部 → 自动 loadMore(带 next_cursor)', (tester) async {
    var calls = 0;
    adapter.routes['GET /discovery/likes'] = (options) {
      calls += 1;
      return calls == 1
          ? ok(cursorPageJson([
              for (var i = 1; i <= 6; i++)
                likeReceivedJson(userId: i, nickname: '用户$i'),
            ], hasMore: true, count: 7, cursor: 'page-2'))
          : ok(cursorPageJson([likeReceivedJson(userId: 7, nickname: '用户7')], count: 7));
    };
    await pumpPage(tester);

    await tester.drag(find.byType(ListView), const Offset(0, -2000));
    await pumpFrames(tester);

    expect(calls, 2);
    expect(adapter.log.last.queryParameters, {'limit': 20, 'before': 'page-2'});
  });
}
