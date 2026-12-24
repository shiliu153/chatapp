import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_riverpod/misc.dart' show Override;
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:chatapp_app/app.dart';
import 'package:chatapp_app/features/profile/my_profile_page.dart';
import 'package:chatapp_app/core/app_config.dart';
import 'package:chatapp_app/core/providers.dart';
import 'package:chatapp_app/core/theme/app_theme.dart';
import 'package:chatapp_app/core/theme/theme_controller.dart';
import 'package:chatapp_app/core/theme/theme_mode_store.dart';
import 'package:chatapp_app/core/token_storage.dart';
import 'package:chatapp_app/core/token_store.dart';
import 'package:chatapp_app/features/auth/session.dart';
import 'package:chatapp_app/features/legal/legal_texts.dart';
import 'package:chatapp_app/features/notifications/notifications_controller.dart';
import 'package:chatapp_app/features/presence/presence_controller.dart';
import 'package:chatapp_app/features/shell/ember_nav_bar.dart';
import 'package:chatapp_app/im/im_manager.dart';

import 'fake_im_client.dart';
import 'scripted_adapter.dart';

/// 起整个 App(真实 provider + 假网络 + 假 IM)。prefs 里塞 {'auth.refresh': 'r', ...} 模拟已登录。
/// 返回注入的 FakeImClient,测试可用它铺数据/断言调用(想自定义就传 imClient)。
///
/// [notificationsBadgeRefreshInterval] 是通知角标的轮询间隔:默认 `null` 关掉
/// (否则每个用例结束都有 pending Timer);要测轮询的用例传一个短间隔。
Future<FakeImClient> pumpApp(WidgetTester tester, ScriptedAdapter adapter,
    {Map<String, Object> prefs = const {},
    FakeImClient? imClient,
    Duration? notificationsBadgeRefreshInterval,
    bool appConfigCheckEnabled = false,
    List<Override> overrides = const []}) async {
  final fake = imClient ?? FakeImClient();
  // 默认已同意协议,绝大多数用例直接进 App;协议用例自己传 legal.agreed_version: 0
  SharedPreferences.setMockInitialValues({'legal.agreed_version': legalVersion, ...prefs});
  final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))..httpClientAdapter = adapter;
  final refreshDio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))..httpClientAdapter = adapter;
  // 单元测试没有平台通道:令牌存储换成 SharedPreferences 实现,
  // 这样 `prefs:` 参数仍然等价于「已登录」,用例无需改动
  final tokenStore = TokenStore(storage: SharedPreferencesTokenStorage());
  // 与 main.dart 同一条路径:启动前先把外观模式从 prefs 读出来注入,
  // 这样 `prefs: {'theme_mode': 'dark'}` 就等于「用户上次选了深色」。
  final themeMode = await const ThemeModeStore().read();
  await tester.pumpWidget(ProviderScope(
    overrides: [
      baseDioProvider.overrideWithValue(dio),
      refreshDioProvider.overrideWithValue(refreshDio),
      tokenStoreProvider.overrideWithValue(tokenStore),
      imClientProvider.overrideWithValue(fake),
      // 启动版本检查默认关:绝大多数用例不想多一次 /app/config;测强更分支时打开
      appConfigCheckEnabledProvider.overrideWithValue(appConfigCheckEnabled),
      initialThemeModeProvider.overrideWithValue(themeMode),
      // 默认关掉登录态心跳:避免测试里周期性假请求干扰用例,心跳用例自己 override
      heartbeatIntervalProvider.overrideWithValue(null),
      // 同样默认关掉在线状态的周期刷新;需要测定时的用例自己 override
      presenceRefreshIntervalProvider.overrideWithValue(null),
      // 通知角标默认 60s 轮询:测试里关掉,否则每个用例结束都有 pending Timer
      notificationsBadgeRefreshIntervalProvider
          .overrideWithValue(notificationsBadgeRefreshInterval),
      ...overrides,
    ],
    child: const ChatApp(),
  ));
  return fake;
}

/// 把「我」页滚到某个入口可见。
///
/// Ember 的「我」页比心跳期高(tab 大标题 + 头像 96 + 行高 68–76):在 800×600 的
/// 测试视口里,入口分组(我的动态 / 收藏 / 设置…)落在**折叠线以下**。
/// `ensureVisible` 对「还没构建」的列表项无效(它先要求 finder 命中元素),所以这里
/// 先 `scrollUntilVisible` 把行滚进来。
Future<void> scrollMyProfileTo(
  WidgetTester tester,
  Finder target, {
  bool frames = false,
}) async {
  if (target.evaluate().isEmpty) {
    await tester.scrollUntilVisible(
      target,
      120,
      // 只认「我」页自己的 ListView:底栏用 IndexedStack 保活,其它 Tab 也有 Scrollable
      scrollable: find
          .descendant(
            of: find.byType(MyProfilePage),
            matching: find.byType(Scrollable),
          )
          .first,
    );
  }
  await tester.ensureVisible(target);
  if (frames) {
    await pumpFrames(tester);
  } else {
    await tester.pumpAndSettle();
  }
}

/// 从「我」页点某个入口(资料行 / 入口行)并等目标页起好。
///
/// [frames] 为真时,**点之前**用有限 pump(页面里有常驻动画的用例:发现页涟漪 /
/// 在线点呼吸),点之后仍然是 `pumpAndSettle` —— 与各用例原有的写法一致。
Future<void> tapMyProfileEntry(
  WidgetTester tester,
  Key key, {
  bool frames = false,
}) async {
  final target = find.byKey(key);
  if (target.evaluate().isEmpty) {
    await tester.scrollUntilVisible(
      target,
      120,
      scrollable: find
          .descendant(
            of: find.byType(MyProfilePage),
            matching: find.byType(Scrollable),
          )
          .first,
    );
  }
  await tester.ensureVisible(target);
  if (frames) {
    await pumpFrames(tester);
  } else {
    await tester.pumpAndSettle();
  }
  await tester.tap(target);
  await tester.pumpAndSettle();
}

/// 底部导航栏里的 Tab 标签(避开与各页 AppBar 标题重名)。
Finder navTab(String label) =>
    find.descendant(of: find.byType(EmberNavBar), matching: find.text(label));

/// 直接 pump 单个页面(真实 provider + 假网络 + 真实主题),不走路由。
///
/// 给「逐页暗色巡检」这类用例用:一次只关心一个页面,不需要 go_router 的跳转链。
/// [brightness] 决定挂哪套主题 —— 组件取色走 `context.heart`,所以必须是真实主题。
Future<void> pumpPage(
  WidgetTester tester,
  ScriptedAdapter adapter,
  Widget page, {
  Map<String, Object> prefs = const {},
  Brightness brightness = Brightness.light,
  FakeImClient? imClient,
  List<Override> overrides = const [],
}) async {
  SharedPreferences.setMockInitialValues({'legal.agreed_version': legalVersion, ...prefs});
  final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))..httpClientAdapter = adapter;
  final refreshDio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))..httpClientAdapter = adapter;
  await tester.pumpWidget(ProviderScope(
    overrides: [
      baseDioProvider.overrideWithValue(dio),
      refreshDioProvider.overrideWithValue(refreshDio),
      tokenStoreProvider
          .overrideWithValue(TokenStore(storage: SharedPreferencesTokenStorage())),
      imClientProvider.overrideWithValue(imClient ?? FakeImClient()),
      appConfigCheckEnabledProvider.overrideWithValue(false),
      heartbeatIntervalProvider.overrideWithValue(null),
      presenceRefreshIntervalProvider.overrideWithValue(null),
      notificationsBadgeRefreshIntervalProvider.overrideWithValue(null),
      ...overrides,
    ],
    child: MaterialApp(
      theme: buildAppTheme(brightness: brightness),
      home: page,
    ),
  ));
}

/// 页面含无限动画(涟漪/骨架/在线点)时,替代 pumpAndSettle 的「够用即停」推进:
/// 假时钟步进若干帧,放行网络链与入场动画后即可断言。
Future<void> pumpFrames(WidgetTester tester,
    {int frames = 8, Duration step = const Duration(milliseconds: 100)}) async {
  for (var i = 0; i < frames; i++) {
    await tester.pump(step);
  }
}

/// AppToast 的 2s 自动消失 Timer 会让 testWidgets 以 pending timer 失败:
/// 触发过 Toast 的用例收尾调用,把假时钟推过超时点。
Future<void> drainToast(WidgetTester tester) =>
    tester.pump(const Duration(seconds: 3));
