import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:phosphor_glyphs/phosphor_glyphs.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:chatapp_app/core/providers.dart';
import 'package:chatapp_app/core/theme/ember_colors.dart';
import 'package:chatapp_app/core/widgets/avatar_hero.dart';
import 'package:chatapp_app/features/auth/session.dart';
import 'package:chatapp_app/features/presence/presence_controller.dart';
import 'package:chatapp_app/features/profile/user_profile_page.dart';
import 'package:chatapp_app/features/settings/blocked_users_page.dart';
import 'package:chatapp_app/im/im_client.dart';
import 'package:chatapp_app/im/im_manager.dart';

import '../../support/fake_im_client.dart';
import '../../support/harness.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';
import '../../support/heart_theme.dart';

class _LoggedInImManager extends ImManager {
  @override
  ImStatus build() => const ImLoggedIn('u3');
}

/// 配对缓存依赖登录态才会去拉 /matches(与真实 App 一致)。
class _LoggedInSession extends SessionController {
  @override
  SessionState build() => const SessionLoggedIn();
}


/// 资料页正文是 ListView(头图 + 身份行占掉约一屏):信息卡 / 语音卡 / 相册都在
/// 折叠线以下,**先滚再断言**才是对的判据(内容没进视口 ≠ 没渲染)。
Future<void> scrollTo(WidgetTester tester, Finder target) async {
  await tester.scrollUntilVisible(
    target,
    160,
    scrollable: find.descendant(
      of: find.byType(UserProfilePage),
      matching: find.byType(Scrollable),
    ).first, // 第一个才是正文 ListView(相册里的 GridView 也是 Scrollable)
  );
  await tester.pumpAndSettle();
}

void main() {
  late ScriptedAdapter adapter;
  late FakeImClient fake;

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    adapter = ScriptedAdapter({});
    fake = FakeImClient();
    addTearDown(fake.dispose);
  });

  /// 从 '/' push 进资料卡,pop 才有得可退。
  Future<void> pumpProfile(WidgetTester tester, {int userId = 9, String? heroTag}) async {
    final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))..httpClientAdapter = adapter;
    final container = ProviderContainer(overrides: [
      baseDioProvider.overrideWithValue(dio),
      refreshDioProvider.overrideWithValue(dio),
      imClientProvider.overrideWithValue(fake),
      imStatusProvider.overrideWith(_LoggedInImManager.new),
      sessionProvider.overrideWith(_LoggedInSession.new),
      // 页面会 track 在线状态;关掉周期刷新,否则测试结束时有 pending Timer
      presenceRefreshIntervalProvider.overrideWithValue(null),
    ]);
    addTearDown(container.dispose);
    final router = GoRouter(
      initialLocation: '/',
      routes: [
        GoRoute(path: '/', builder: (context, state) => const Scaffold(body: Text('首页'))),
        GoRoute(
          path: '/users/:id',
          builder: (context, state) => UserProfilePage(
            userId: int.parse(state.pathParameters['id']!),
            heroTag: state.extra as String?,
          ),
        ),
      ],
    );
    await tester.pumpWidget(UncontrolledProviderScope(
      container: container,
      child: MaterialApp.router(theme: heartTheme, routerConfig: router),
    ));
    await tester.pumpAndSettle();
    router.push('/users/$userId', extra: heroTag);
    await tester.pumpAndSettle();
  }

  testWidgets('渲染公开资料:昵称·年龄/ID/地区/签名/标签 + ···菜单', (tester) async {
    adapter.routes['GET /users/9'] = (options) => ok(publicProfileJson(
        nickname: '小红', age: 25, city: '上海', bio: '喜欢爬山', tags: [tagJson(1, '运动')]));
    await pumpProfile(tester);

    expect(find.text('小红,25'), findsOneWidget); // 与发现卡同款格式(无「· 岁」)
    expect(find.text('ID:u9'), findsOneWidget);
    expect(find.text('上海'), findsOneWidget);
    await scrollTo(tester, find.text('喜欢爬山'));
    expect(find.text('喜欢爬山'), findsOneWidget);
    expect(find.text('运动'), findsOneWidget);

    await tester.tap(find.byKey(const Key('user.more')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('user.report')), findsOneWidget);
    expect(find.byKey(const Key('user.block')), findsOneWidget);
  });

  testWidgets('未配对时菜单没有「解除配对」', (tester) async {
    adapter.routes['GET /users/9'] = (options) => ok(publicProfileJson(nickname: '小红'));
    adapter.routes['GET /matches'] = (options) => ok(pageJson([]));
    await pumpProfile(tester);

    await tester.tap(find.byKey(const Key('user.more')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('user.unmatch')), findsNothing);
  });

  testWidgets('已配对时菜单有「解除配对」', (tester) async {
    adapter.routes['GET /users/9'] = (options) => ok(publicProfileJson(nickname: '小红'));
    adapter.routes['GET /matches'] =
        (options) => ok(pageJson([matchJson(userId: 9, nickname: '小红')]));
    await pumpProfile(tester);

    await tester.tap(find.byKey(const Key('user.more')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('user.unmatch')), findsOneWidget);
  });

  testWidgets('相册照片点开全屏查看', (tester) async {
    adapter.routes['GET /users/9'] = (options) =>
        ok(publicProfileJson(photos: [photoJson(900), photoJson(901)]));
    await pumpProfile(tester);

    // 头图占了约一屏高,相册在折叠线以下,先滚到可见
    await scrollTo(tester, find.byKey(const Key('user.album.photo:0')));
    await tester.tap(find.byKey(const Key('user.album.photo:0')));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('viewer.page')), findsOneWidget);
  });

  testWidgets('有语音自我介绍 → 渲染播放条(公开信息,任何能看资料的人都能听)', (tester) async {
    adapter.routes['GET /users/9'] =
        (options) => ok(publicProfileJson(voice: voiceJson()));
    await pumpProfile(tester);

    await scrollTo(tester, find.byKey(const Key('user.voice.bar')));
    expect(find.byKey(const Key('user.voice.bar')), findsOneWidget);
    expect(find.text('语音介绍'), findsOneWidget);
    expect(find.text('0:00 / 0:18'), findsOneWidget);
  });

  testWidgets('没录过语音(voice == null)→ 播放条整块不渲染,不留占位', (tester) async {
    adapter.routes['GET /users/9'] = (options) => ok(publicProfileJson());
    await pumpProfile(tester);

    expect(find.byKey(const Key('user.voice.bar')), findsNothing);
    expect(find.text('语音介绍'), findsNothing);
  });

  testWidgets('404 → 「用户不存在」+ 重试按钮', (tester) async {
    adapter.routes['GET /users/9'] = (options) => jsonError(404, '用户不存在');
    await pumpProfile(tester);

    expect(find.text('用户不存在'), findsOneWidget);
    expect(find.byKey(const Key('user.retry')), findsOneWidget);
  });

  testWidgets('举报:选类型 → 提交 → POST /reports + 提示语', (tester) async {
    adapter.routes['GET /users/9'] = (options) => ok(publicProfileJson());
    adapter.routes['POST /reports'] =
        (options) => ok({'id': 1, 'type': 'harassment', 'status': 'pending'}, status: 201);
    await pumpProfile(tester);

    await tester.tap(find.byKey(const Key('user.more')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('user.report')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('report.type.harassment')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('report.submit')));
    await tester.pumpAndSettle();

    expect(adapter.log.lastWhere((r) => r.method == 'POST').path, '/reports');
    expect(find.text('已收到举报,我们会尽快处理'), findsOneWidget);
    await drainToast(tester); // EmberToast 自带 2s 自动消失定时器
  });

  testWidgets('拉黑:确认 → POST /blocks + 删本机会话 + 返回上一页', (tester) async {
    adapter.routes['GET /users/9'] = (options) => ok(publicProfileJson());
    adapter.routes['POST /blocks'] = (options) => ok({'user_id': 9}, status: 201);
    fake.conversations = [const ImConversation(peerId: 'u9', unreadCount: 2)];
    await pumpProfile(tester);

    await tester.tap(find.byKey(const Key('user.more')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('user.block')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('user.block.confirm')));
    await tester.pumpAndSettle();

    expect(adapter.log.lastWhere((r) => r.method == 'POST').path, '/blocks');
    expect(fake.log, contains('deleteConversation:u9'));
    expect(find.text('首页'), findsOneWidget);   // 已返回上一页
    expect(find.text('已拉黑'), findsOneWidget);
    await drainToast(tester); // EmberToast 自带 2s 自动消失定时器
  });

  testWidgets('拉黑后回黑名单页:缓存失效并重新拉取(复现 2026-09-11 手测)', (tester) async {
    adapter.routes['GET /users/9'] = (options) => ok(publicProfileJson(nickname: '小红'));
    var blocks = <Map<String, dynamic>>[];
    adapter.routes['GET /blocks'] = (options) => ok(pageJson(blocks));
    adapter.routes['POST /blocks'] = (options) {
      blocks = [blockedUserJson(userId: 9, nickname: '小红')];
      return ok({'user_id': 9}, status: 201);
    };

    final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))..httpClientAdapter = adapter;
    final container = ProviderContainer(overrides: [
      baseDioProvider.overrideWithValue(dio),
      refreshDioProvider.overrideWithValue(dio),
      imClientProvider.overrideWithValue(fake),
      imStatusProvider.overrideWith(_LoggedInImManager.new),
      sessionProvider.overrideWith(_LoggedInSession.new),
    ]);
    addTearDown(container.dispose);
    // 首页 = 黑名单页(先看过一次,空列表进缓存),可 push 资料卡
    final router = GoRouter(
      initialLocation: '/',
      routes: [
        GoRoute(path: '/', builder: (context, state) => const BlockedUsersPage()),
        GoRoute(
          path: '/users/:id',
          builder: (context, state) =>
              UserProfilePage(userId: int.parse(state.pathParameters['id']!)),
        ),
      ],
    );
    await tester.pumpWidget(UncontrolledProviderScope(
      container: container,
      child: MaterialApp.router(theme: heartTheme, routerConfig: router),
    ));
    await tester.pumpAndSettle();
    expect(find.text('还没有拉黑任何人'), findsOneWidget);   // 预热:空态已缓存

    router.push('/users/9');
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('user.more')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('user.block')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('user.block.confirm')));
    await tester.pumpAndSettle();

    // 拉黑成功会 pop 回黑名单页;缓存若没失效,这里仍是空态(手测踩到的 bug)
    expect(find.text('小红'), findsOneWidget);
    await drainToast(tester); // EmberToast 自带 2s 自动消失定时器
  });

  testWidgets('照片头图:渲染昵称·年龄/城市,不显示「详细资料」标题', (tester) async {
    adapter.routes['GET /users/9'] =
        (options) => ok(publicProfileJson(nickname: '小红', age: 25, city: '上海'));
    await pumpProfile(tester);

    expect(find.text('小红,25'), findsOneWidget);
    expect(find.text('上海'), findsOneWidget);
    expect(find.text('详细资料'), findsNothing); // 标题已删(身份由头图承载)
    expect(find.byKey(const Key('user.back')), findsOneWidget);
  });

  testWidgets('无照片:头图走 person 占位且不渲染相册', (tester) async {
    adapter.routes['GET /users/9'] = (options) => ok(publicProfileJson(photos: const []));
    await pumpProfile(tester);

    expect(find.byIcon(PhosphorIconsRegular.user), findsOneWidget);
    expect(find.text('相册'), findsNothing);
    expect(find.byKey(const Key('user.album.photo:0')), findsNothing);
  });

  testWidgets('在线 → 头图显示呼吸点与「在线」', (tester) async {
    adapter.routes['GET /users/9'] = (options) => ok(publicProfileJson());
    adapter.routes['GET /presence'] = (options) => ok({
          'results': [
            {'user_id': 9, 'online': true, 'last_active_at': null}
          ]
        });
    // 在线时头图有呼吸点(无限动画),不能 pumpAndSettle —— 这里自己铺一遍流程
    final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))..httpClientAdapter = adapter;
    final container = ProviderContainer(overrides: [
      baseDioProvider.overrideWithValue(dio),
      refreshDioProvider.overrideWithValue(dio),
      imClientProvider.overrideWithValue(fake),
      imStatusProvider.overrideWith(_LoggedInImManager.new),
      sessionProvider.overrideWith(_LoggedInSession.new),
      presenceRefreshIntervalProvider.overrideWithValue(null),
    ]);
    addTearDown(container.dispose);
    final router = GoRouter(
      initialLocation: '/',
      routes: [
        GoRoute(path: '/', builder: (context, state) => const Scaffold(body: Text('首页'))),
        GoRoute(
          path: '/users/:id',
          builder: (context, state) => UserProfilePage(
            userId: int.parse(state.pathParameters['id']!),
            heroTag: state.extra as String?,
          ),
        ),
      ],
    );
    await tester.pumpWidget(UncontrolledProviderScope(
      container: container,
      child: MaterialApp.router(theme: heartTheme, routerConfig: router),
    ));
    await tester.pumpAndSettle();
    router.push('/users/9');
    await pumpFrames(tester);

    expect(find.text('在线'), findsOneWidget);
    expect(find.byKey(const Key('user.onlineDot')), findsOneWidget);
  });

  testWidgets('离线 → 不显示在线行', (tester) async {
    adapter.routes['GET /users/9'] = (options) => ok(publicProfileJson());
    adapter.routes['GET /presence'] = (options) => ok({
          'results': [
            {'user_id': 9, 'online': false, 'last_active_at': null}
          ]
        });
    await pumpProfile(tester);

    expect(find.text('在线'), findsNothing);
  });

  testWidgets('heroTag 由路由 extra 传入 → 头图包 Hero', (tester) async {
    adapter.routes['GET /users/9'] = (options) => ok(publicProfileJson());
    await pumpProfile(tester, heroTag: 'avatar-post-1');

    final hero = tester.widget<AvatarHero>(find.byType(AvatarHero));
    expect(hero.tag, 'avatar-post-1');
  });

  testWidgets('无 heroTag(深链)→ 头图不包 Hero', (tester) async {
    adapter.routes['GET /users/9'] = (options) => ok(publicProfileJson());
    await pumpProfile(tester);

    // 相册缩略图另有自己的 Hero(点开全屏用),这里只钉「头图那层不带 tag」
    final hero = tester.widget<AvatarHero>(find.byType(AvatarHero));
    expect(hero.tag, isNull);
  });

  testWidgets('点返回键 → 回到上一页', (tester) async {
    adapter.routes['GET /users/9'] = (options) => ok(publicProfileJson());
    await pumpProfile(tester);

    await tester.tap(find.byKey(const Key('user.back')));
    await tester.pumpAndSettle();
    expect(find.text('首页'), findsOneWidget);
  });

  testWidgets('关注:点按钮 → POST /users/9/follow,按钮变「已关注」且粉丝数 +1', (tester) async {
    adapter.routes['GET /users/9'] = (options) => ok(publicProfileJson(followerCount: 3));
    adapter.routes['POST /users/9/follow'] =
        (options) => ok(const <String, dynamic>{}, status: 204);
    await pumpProfile(tester);

    expect(
        find.descendant(
            of: find.byKey(const Key('user.follow')), matching: find.text('关注')),
        findsOneWidget);
    expect(
        find.descendant(
            of: find.byKey(const Key('user.followerCount')), matching: find.text('3')),
        findsOneWidget);

    await tester.tap(find.byKey(const Key('user.follow')));
    await tester.pumpAndSettle();

    expect(adapter.log.lastWhere((r) => r.method == 'POST').path, '/users/9/follow');
    expect(
        find.descendant(
            of: find.byKey(const Key('user.follow')), matching: find.text('已关注')),
        findsOneWidget);
    expect(
        find.descendant(
            of: find.byKey(const Key('user.followerCount')), matching: find.text('4')),
        findsOneWidget);
  });

  testWidgets('已关注:再点 → DELETE /users/9/follow,回到「关注」', (tester) async {
    adapter.routes['GET /users/9'] =
        (options) => ok(publicProfileJson(isFollowed: true, followerCount: 4));
    adapter.routes['DELETE /users/9/follow'] =
        (options) => ok(const <String, dynamic>{}, status: 204);
    await pumpProfile(tester);

    expect(
        find.descendant(
            of: find.byKey(const Key('user.follow')), matching: find.text('已关注')),
        findsOneWidget);

    await tester.tap(find.byKey(const Key('user.follow')));
    await tester.pumpAndSettle();

    expect(adapter.log.lastWhere((r) => r.method == 'DELETE').path, '/users/9/follow');
    expect(
        find.descendant(
            of: find.byKey(const Key('user.follow')), matching: find.text('关注')),
        findsOneWidget);
    expect(
        find.descendant(
            of: find.byKey(const Key('user.followerCount')), matching: find.text('3')),
        findsOneWidget);
  });

  testWidgets('关注失败:乐观态回滚并提示', (tester) async {
    adapter.routes['GET /users/9'] = (options) => ok(publicProfileJson(followerCount: 3));
    adapter.routes['POST /users/9/follow'] = offline;
    await pumpProfile(tester);

    await tester.tap(find.byKey(const Key('user.follow')));
    await tester.pumpAndSettle();

    expect(
        find.descendant(
            of: find.byKey(const Key('user.follow')), matching: find.text('关注')),
        findsOneWidget);
    expect(
        find.descendant(
            of: find.byKey(const Key('user.followerCount')), matching: find.text('3')),
        findsOneWidget);
    expect(find.text('网络不给力,请检查网络后重试'), findsOneWidget);
    // SnackBar 自带 4s 自动消失 Timer,收尾推过去,否则报 pending timer
    await tester.pump(const Duration(seconds: 5));
  });

  testWidgets('顶栏始终透明:滚动后不铺实底/底边,前景色切到 text.primary', (tester) async {
    adapter.routes['GET /users/9'] = (options) => ok(publicProfileJson());
    await pumpProfile(tester);

    // 顶栏子树里不得出现任何带底色/底边的装饰容器(否则滚动后就是一截白条)。
    bool hasPaintedBackground() => tester
        .widgetList<DecoratedBox>(
          find.descendant(
            of: find.byKey(const Key('user.topBar')),
            matching: find.byType(DecoratedBox),
          ),
        )
        .any((box) => (box.decoration as BoxDecoration?)?.color != null);

    // 初始:压在照片上的透明顶栏。
    expect(hasPaintedBackground(), isFalse);

    await tester.drag(
      find
          .descendant(
            of: find.byType(UserProfilePage),
            matching: find.byType(Scrollable),
          )
          .first,
      const Offset(0, -260),
    );
    await tester.pumpAndSettle();

    // 滚过 topBarFadeDistance(120) 后仍不铺底色/底边(2026-12-18 走查:不要白条)。
    expect(hasPaintedBackground(), isFalse);
    // 前景色已切到 text.primary —— 否则白图标压在白底页面上看不见。
    final backIcon = tester.widget<Icon>(
      find.descendant(
        of: find.byKey(const Key('user.back')),
        matching: find.byType(Icon),
      ),
    );
    expect(backIcon.color, EmberColors.light.textPrimary);
  });
}
