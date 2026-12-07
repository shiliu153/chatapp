import 'dart:async';

import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_riverpod/misc.dart' show Override;
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:chatapp_app/core/providers.dart';
import 'package:chatapp_app/features/auth/session.dart';
import 'package:chatapp_app/features/bot/bot_card_controller.dart';
import 'package:chatapp_app/features/bot/models.dart';
import 'package:chatapp_app/features/chat/chat_page.dart';
import 'package:chatapp_app/features/presence/presence_controller.dart';
import 'package:chatapp_app/im/im_manager.dart';

import '../../support/fake_im_client.dart';
import '../../support/harness.dart';
import '../../support/heart_theme.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

/// bot 会话的聊天页(PR #595 评审 2026-12-06 的回归点)。
///
/// bug:`botBindingProvider` 是 `FutureProvider`,**加载中 `.value` 全是 null**;
/// 而 `chat_page` 原来只用 `.value` 判「对端是不是那个已绑定的 bot」。于是冷启动从
/// 消息列表直接进 bot 会话时,第一帧 `botPeer == false` + 配对缓存已就绪 → 判成
/// 「已解除配对」→ 横幅挂上、输入框禁用,等推荐接口回来才恢复 —— 闪一下。
///
/// 这里直接 override `botBindingProvider`,把「加载中 / 已解析」两种时序摆明了测:
/// 走 Dio 挂起再完成会被假时钟拖住(dio 内部定时器不推进,见 chat_page_test 注释),
/// 而这条用例要验的本来就是**绑定态的三种时序**,不该被网络时序干扰。
///
/// 真人会话那条路由既有用例守着(`test/features/chat/chat_page_test.dart`,一个没改);
/// 本文件第三条只是把「已解析但不是对端」这一格补上。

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
      // bot 不在配对列表里(它走 BotBinding;设计稿:配对语义不该被 bot 污染)
      'GET /matches': (options) => ok(pageJson([])),
      'GET /users/me': (options) => ok(profileJson()),
      'GET /presence': (options) => ok({'results': []}),
    });
    fake = FakeImClient();
    addTearDown(fake.dispose);
  });

  /// pump 聊天页;[binding] 决定 `botBindingProvider` 的时序:
  /// 传 `Future<BotInstance?>` 就是「还没回来」,传 [BotInstance]/`null` 就是已解析。
  Future<void> pumpChat(
    WidgetTester tester, {
    required Future<BotInstance?> binding,
    String peerId = 'u37',
  }) async {
    final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))
      ..httpClientAdapter = adapter;
    final overrides = <Override>[
      baseDioProvider.overrideWithValue(dio),
      refreshDioProvider.overrideWithValue(dio),
      imClientProvider.overrideWithValue(fake),
      imStatusProvider.overrideWith(_LoggedInImManager.new),
      sessionProvider.overrideWith(_LoggedInSession.new),
      presenceRefreshIntervalProvider.overrideWithValue(null),
      botBindingProvider.overrideWith((ref) => binding),
    ];
    final container = ProviderContainer(overrides: overrides);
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
    // 页面里有常驻动画(在线呼吸点),不 settle
    await pumpFrames(tester);
  }

  TextField input(WidgetTester tester) => tester.widget<TextField>(
        find.descendant(
          of: find.byKey(const Key('chat.input')),
          matching: find.byType(TextField),
        ),
      );

  /// 顶栏标题那一行(`_ChatHeader` 的昵称 Text)。
  Finder titleText(String text) => find.descendant(
        of: find.byKey(const Key('chat.title')),
        matching: find.text(text),
      );

  testWidgets('绑定态还在加载 → 不挂「已解除配对」横幅,输入框可输入', (tester) async {
    // 永不完成的 future = 冷启动时「推荐接口还没回来」那一帧
    await pumpChat(tester, binding: Completer<BotInstance?>().future);

    // 配对缓存已就绪(里面没有 u37),但绑定态未知 → 不许判「已解除配对」
    expect(find.byKey(const Key('chat.unmatchedBanner')), findsNothing);
    expect(input(tester).enabled, isTrue);
  });

  testWidgets('绑定态到位(就是它)→ 不挂横幅,「更多」里是「Ta 的记忆」', (tester) async {
    await pumpChat(tester, binding: Future.value(_boundBot));

    expect(find.byKey(const Key('chat.unmatchedBanner')), findsNothing);
    expect(input(tester).enabled, isTrue);

    await tester.tap(find.byKey(const Key('chat.more')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('chat.menu.memories')), findsOneWidget);
    // bot 会话没有配对行可解,这一项不该出现
    expect(find.byKey(const Key('chat.menu.unmatch')), findsNothing);

    await tester.tap(find.byKey(const Key('chat.menu.memories')));
    await tester.pumpAndSettle();
    expect(find.text('记忆页'), findsOneWidget);
  });

  testWidgets('真人会话:绑定态已解析但不是对端 → 横幅与禁用照旧', (tester) async {
    await pumpChat(tester, binding: Future.value(_boundBot), peerId: 'u9');

    expect(find.byKey(const Key('chat.unmatchedBanner')), findsOneWidget);
    expect(input(tester).enabled, isFalse);
  });

  testWidgets('没绑定(解析为 null)→ 真人会话照旧挂横幅', (tester) async {
    await pumpChat(tester, binding: Future.value(null), peerId: 'u9');

    expect(find.byKey(const Key('chat.unmatchedBanner')), findsOneWidget);
    expect(input(tester).enabled, isFalse);
  });

  // ---- issue #629:标题 / 头像降级链里插了一级「bot 的名字」 ----
  //
  // 0 条消息的 bot 会话:不在 `/matches` 缓存里、IM 会话行也还没建,插这一级之前
  // 顶栏显示的是 `u37`(头像首字是 `u`)。下面三条把「绑定态到位 / 加载中 / 真人」
  // 三种时序摆明;降级级次本身还有 `match_cache_test.dart` 那条单测钉着。

  testWidgets('bot 会话 0 条消息 + 绑定态到位 → 标题是昵称,不是 u<id>', (tester) async {
    await pumpChat(tester, binding: Future.value(_boundBot));

    expect(titleText('林夏'), findsOneWidget);
    expect(find.text('u37'), findsNothing);
    // 头像也从「u」的首字占位换成昵称首字(_boundBot 没有头像地址)
    expect(find.text('林'), findsOneWidget);
    expect(find.text('u'), findsNothing);
  });

  testWidgets('bot 会话 0 条消息 + 绑定态加载中 → 先空着,不闪 u<id>', (tester) async {
    await pumpChat(tester, binding: Completer<BotInstance?>().future);

    // 宁可晚一点、宁可不显示:这一刻有可能正在等 bot 的名字
    expect(find.text('u37'), findsNothing);
    // 也不能瞎猜成别的名字
    expect(find.text('林夏'), findsNothing);
  });

  testWidgets('真人会话:标题照旧退回原链(自定义昵称 > IM 名 > 原始 id)', (tester) async {
    // u9 不在配对缓存、也没聊过 → 老行为就是露出 id,加了 bot 一级也不许变
    await pumpChat(tester, binding: Future.value(_boundBot), peerId: 'u9');

    expect(titleText('u9'), findsOneWidget);
    expect(find.text('林夏'), findsNothing);
  });
}
