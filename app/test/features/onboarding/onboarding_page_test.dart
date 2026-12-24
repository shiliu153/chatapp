import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:chatapp_app/core/providers.dart';
import 'package:chatapp_app/core/ui/ember_ui.dart';
import 'package:chatapp_app/features/onboarding/onboarding_page.dart';

import '../../support/harness.dart';
import '../../support/heart_theme.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

const _loggedIn = {'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 7};

void main() {
  /// 单独起引导页(带一条 `/home` 替身路由):验证三步走完 / 失败回退 / 返回上一步。
  Future<void> pumpOnboarding(WidgetTester tester, ScriptedAdapter adapter) async {
    SharedPreferences.setMockInitialValues(_loggedIn);
    final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))
      ..httpClientAdapter = adapter;
    final router = GoRouter(
      initialLocation: '/onboarding',
      routes: [
        GoRoute(path: '/onboarding', builder: (_, _) => const OnboardingPage()),
        GoRoute(
          path: '/home',
          builder: (_, _) => const Scaffold(body: Text('HOME')),
        ),
      ],
    );
    await tester.pumpWidget(ProviderScope(
      overrides: [
        baseDioProvider.overrideWithValue(dio),
        refreshDioProvider.overrideWithValue(dio),
      ],
      child: MaterialApp.router(theme: heartTheme, routerConfig: router),
    ));
    // 首帧是骨架(无限呼吸动画),不能 pumpAndSettle
    await pumpFrames(tester, frames: 12);
  }

  testWidgets('三步走完(第 3 步有已过审照片)→ 「完成」跳 /home', (tester) async {
    var meCalls = 0;
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) {
        meCalls += 1;
        return ok(meCalls == 1
            ? profileJson(missing: ['city', 'bio', 'photos'], city: '', bio: '')
            : profileJson(photos: [photoJson(1, approved: true)]));
      },
      'GET /users/tags': (options) => ok([tagJson(1, '运动')]),
      'PATCH /users/me': (options) => ok(profileJson(missing: ['photos'])),
    });
    await pumpOnboarding(tester, adapter);

    await tester.tap(find.byKey(const Key('onboarding.next'))); // 第 1 步预填有效
    await tester.pumpAndSettle();
    expect(find.text('第 2 步 / 共 3 步'), findsOneWidget);

    await tester.enterText(find.byKey(const Key('edit.city')), '上海');
    await tester.enterText(find.byKey(const Key('edit.bio')), '你好');
    await tester.pump();
    await tester.tap(find.byKey(const Key('onboarding.next')));
    await tester.pumpAndSettle();
    expect(find.text('第 3 步 / 共 3 步'), findsOneWidget);

    final patch = adapter.log.lastWhere((r) => r.method == 'PATCH').data
        as Map<String, dynamic>;
    expect(patch['city'], '上海');
    expect(patch['bio'], '你好');
    expect(patch['tag_ids'], isA<List<dynamic>>());

    await tester.tap(find.byKey(const Key('onboarding.next')));
    await tester.pumpAndSettle();

    expect(find.text('HOME'), findsOneWidget);
    expect(meCalls, 2); // 完成前重新拉了一次资料
  });

  testWidgets('第 3 步没有已过审照片 → 「至少上传一张照片」,不离开引导页', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) =>
          ok(profileJson(missing: ['city', 'bio', 'photos'], city: '', bio: '')),
      'GET /users/tags': (options) => ok([tagJson(1, '运动')]),
      'PATCH /users/me': (options) => ok(profileJson(missing: ['photos'])),
    });
    await pumpOnboarding(tester, adapter);

    await tester.tap(find.byKey(const Key('onboarding.next')));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const Key('edit.city')), '上海');
    await tester.enterText(find.byKey(const Key('edit.bio')), '你好');
    await tester.pump();
    await tester.tap(find.byKey(const Key('onboarding.next')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('onboarding.next')));
    await tester.pumpAndSettle();

    expect(find.text('至少上传一张照片'), findsOneWidget);
    expect(find.text('HOME'), findsNothing);
    expect(find.text('第 3 步 / 共 3 步'), findsOneWidget);
    await drainToast(tester);
  });

  testWidgets('第 1 步保存失败 → 提示后端文案,停在原步', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) =>
          ok(profileJson(missing: ['city', 'bio', 'photos'], city: '', bio: '')),
      'GET /users/tags': (options) => ok([]),
      'PATCH /users/me': (options) => jsonError(400, '昵称包含违规内容'),
    });
    await pumpOnboarding(tester, adapter);

    await tester.tap(find.byKey(const Key('onboarding.next')));
    await tester.pumpAndSettle();

    expect(find.text('昵称包含违规内容'), findsOneWidget);
    expect(find.text('第 1 步 / 共 3 步'), findsOneWidget);
    await drainToast(tester);
  });

  testWidgets('第 2 步点「上一步」→ 回到第 1 步', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) =>
          ok(profileJson(missing: ['city', 'bio', 'photos'], city: '', bio: '')),
      'GET /users/tags': (options) => ok([]),
      'PATCH /users/me': (options) => ok(profileJson(missing: ['photos'])),
    });
    await pumpOnboarding(tester, adapter);

    await tester.tap(find.byKey(const Key('onboarding.next')));
    await tester.pumpAndSettle();
    expect(find.text('第 2 步 / 共 3 步'), findsOneWidget);

    await tester.tap(find.text('上一步'));
    await tester.pumpAndSettle();

    expect(find.text('第 1 步 / 共 3 步'), findsOneWidget);
  });

  testWidgets('昵称被占用 → 第 1 步「下一步」置灰;改成可用后恢复', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) =>
          ok(profileJson(missing: ['city', 'bio', 'photos'], city: '', bio: '')),
      'GET /users/tags': (options) => ok([]),
      'GET /users/nickname/available': (options) =>
          ok({'available': false, 'reason': 'taken'}),
    });
    await pumpOnboarding(tester, adapter);

    await tester.enterText(find.byKey(const Key('edit.nickname')), '被占用昵称');
    await tester.pump(const Duration(milliseconds: 500)); // 过 400ms 防抖
    await tester.pumpAndSettle();

    expect(
      tester.widget<EmberButton>(find.byKey(const Key('onboarding.next'))).onPressed,
      isNull,
    );

    adapter.routes['GET /users/nickname/available'] =
        (options) => ok({'available': true});
    await tester.enterText(find.byKey(const Key('edit.nickname')), '小明啊');
    await tester.pump(const Duration(milliseconds: 500));
    await tester.pumpAndSettle();

    expect(
      tester.widget<EmberButton>(find.byKey(const Key('onboarding.next'))).onPressed,
      isNotNull,
    );
  });

  test('向导校验函数', () {
    expect(validateBasicStep(nickname: '', gender: 'male', birthday: DateTime(2000)),
        '请填写昵称');
    expect(validateBasicStep(nickname: '小明', gender: null, birthday: DateTime(2000)),
        '请选择性别');
    expect(validateBasicStep(nickname: '小明', gender: 'male', birthday: DateTime(2010)),
        '未满 18 周岁,无法使用本应用');
    expect(validateBasicStep(nickname: '小明', gender: 'male', birthday: DateTime(2000)), isNull);
    expect(validateAboutStep(city: '', bio: '你好'), '请填写城市');
    expect(validateAboutStep(city: '上海', bio: ''), '请填写简介');
    expect(validateAboutStep(city: '上海', bio: '你好'), isNull);
  });

  testWidgets('从发现页引导卡进入向导;第 1 步已有数据 → 下一步 PATCH 基本资料', (tester) async {
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) => ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson(
            missing: ['city', 'bio', 'photos'],
            city: '',
            bio: '',
          )),
      'GET /users/tags': (options) => ok([tagJson(1, '运动')]),
      'PATCH /users/me': (options) => ok(profileJson(missing: ['photos'])),
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await pumpFrames(tester); // 发现页引导态涟漪是无限动画,不能 pumpAndSettle

    await tester.tap(find.byKey(const Key('discovery.goOnboarding')));
    await tester.pumpAndSettle();
    expect(find.text('第 1 步 / 共 3 步'), findsOneWidget);

    await tester.tap(find.byKey(const Key('onboarding.next')));
    await tester.pumpAndSettle();

    final patch = adapter.log.lastWhere((r) => r.method == 'PATCH').data as Map<String, dynamic>;
    expect(patch, {'nickname': '小明', 'gender': 'male', 'birthday': '2000-01-01'});
    expect(find.text('第 2 步 / 共 3 步'), findsOneWidget);
  });

  testWidgets('第 2 步校验:缺城市 → 提示且不发请求', (tester) async {
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) => ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson(
            missing: ['city', 'bio', 'photos'],
            city: '',
            bio: '',
          )),
      'GET /users/tags': (options) => ok([]),
      'PATCH /users/me': (options) => ok(profileJson(missing: ['photos'])),
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await pumpFrames(tester); // 发现页引导态涟漪是无限动画,不能 pumpAndSettle

    await tester.tap(find.byKey(const Key('discovery.goOnboarding')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('onboarding.next')));
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('onboarding.next')));
    await tester.pumpAndSettle();

    expect(find.text('请填写城市'), findsOneWidget);
    expect(adapter.log.where((r) => r.method == 'PATCH'), hasLength(1)); // 只有第 1 步那次
    expect(find.text('第 2 步 / 共 3 步'), findsOneWidget); // 没翻页
    await drainToast(tester); // 『请填写城市』走 AppToast,2s Timer 收尾
  });
}
