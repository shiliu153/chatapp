import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/core/ui/ember_ui.dart';
import 'package:chatapp_app/features/onboarding/onboarding_page.dart';

import '../../support/harness.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

/// 昵称实时预检的**界面**用例(计划 Task 12 Step 1)。
///
/// 覆盖契约里那四种形态(可用 / 被占 / 降级 / 格式不合法)在输入框下方的表现,
/// 以及「不可用时禁用下一步」这一条硬约束。
///
/// 用 `pumpPage` 直接挂引导页而不是走整条路由:本单只关心昵称字段与底部按钮,
/// 不需要发现页的引导入口(那条链路在 `onboarding_page_test.dart` 里已有用例)。
const _loggedIn = {'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 7};

void main() {
  /// 挂引导页第 1 步,昵称预检接口按 [body] 回。
  Future<void> pumpOnboarding(
    WidgetTester tester, {
    required Map<String, Object?> body,
    int status = 200,
  }) async {
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) => ok(profileJson(
            // 昵称留空 = 新用户还没填;预填值与输入值相同的话 `enterText` 不会触发
            // `onChanged`(TextField 的值没变),用例就白跑了。
            nickname: '',
            missing: ['city', 'bio', 'photos'],
            city: '',
            bio: '',
          )),
      'GET /users/tags': (options) => ok([tagJson(1, '运动')]),
      'GET /users/nickname/available': (options) => ok(body, status: status),
    });
    await pumpPage(tester, adapter, const OnboardingPage(), prefs: _loggedIn);
    await tester.pumpAndSettle();
  }

  /// 输入昵称并推过 400ms 防抖 + 一次响应帧。
  Future<void> typeNickname(WidgetTester tester, String value) async {
    await tester.enterText(find.byKey(const Key('edit.nickname')), value);
    await tester.pump(const Duration(milliseconds: 500));
    await tester.pump();
  }

  testWidgets('昵称被占用时提示并禁用下一步', (tester) async {
    await pumpOnboarding(tester, body: {
      'nickname': '小明',
      'available': false,
      'reason': 'taken',
      'degraded': false,
    });

    await typeNickname(tester, '小明');

    expect(find.text('这个昵称已被使用'), findsOneWidget);
    expect(
      tester.widget<EmberButton>(find.byKey(const Key('onboarding.next'))).onPressed,
      isNull,
    );
  });

  testWidgets('昵称可用时给绿勾提示且下一步可点', (tester) async {
    await pumpOnboarding(tester, body: {
      'nickname': '小明',
      'available': true,
      'reason': null,
      'degraded': false,
    });

    await typeNickname(tester, '小明');

    expect(find.text('这个昵称还能用'), findsOneWidget);
    expect(
      tester.widget<EmberButton>(find.byKey(const Key('onboarding.next'))).onPressed,
      isNotNull,
    );
  });

  testWidgets('降级(布隆过滤器不可用)时不显示「可用」绿勾', (tester) async {
    await pumpOnboarding(tester, body: {
      'nickname': '小明',
      'available': true,
      'reason': null,
      'degraded': true,
    });

    await typeNickname(tester, '小明');

    // 契约口径:降级期结果正确但慢,不给乐观暗示。
    expect(find.text('这个昵称还能用'), findsNothing);
    // 但也不阻塞提交(降级不阻塞,硬拦截在 PATCH 的唯一索引上)。
    expect(
      tester.widget<EmberButton>(find.byKey(const Key('onboarding.next'))).onPressed,
      isNotNull,
    );
  });

  testWidgets('格式不合法(超长)按 reason 逐字提示', (tester) async {
    await pumpOnboarding(tester, body: {
      'nickname': '一二三四五六七八九十一二三四五六七八九十一',
      'available': false,
      'reason': 'too_long',
      'degraded': false,
    });

    await typeNickname(tester, '一二三四五六七八九十一二三四五六七八九十一');

    expect(find.text('昵称最多 20 个字'), findsOneWidget);
    expect(
      tester.widget<EmberButton>(find.byKey(const Key('onboarding.next'))).onPressed,
      isNull,
    );
  });

  testWidgets('未知 reason 回落到通用文案,不空白也不崩', (tester) async {
    await pumpOnboarding(tester, body: {
      'nickname': '小明',
      'available': false,
      'reason': 'brand_new_reason',
      'degraded': false,
    });

    await typeNickname(tester, '小明');

    expect(find.text('这个昵称暂时不能用'), findsOneWidget);
  });

  testWidgets('预检请求失败时提示网络问题,但不锁死下一步', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) => ok(profileJson(
            // 昵称留空 = 新用户还没填;预填值与输入值相同的话 `enterText` 不会触发
            // `onChanged`(TextField 的值没变),用例就白跑了。
            nickname: '',
            missing: ['city', 'bio', 'photos'],
            city: '',
            bio: '',
          )),
      'GET /users/tags': (options) => ok([tagJson(1, '运动')]),
      'GET /users/nickname/available': offline,
    });
    await pumpPage(tester, adapter, const OnboardingPage(), prefs: _loggedIn);
    await tester.pumpAndSettle();

    await typeNickname(tester, '小明');

    expect(find.text('网络不给力,稍后会自动重试'), findsOneWidget);
    expect(find.byKey(const Key('nickname.hint.retry')), findsOneWidget);
    expect(
      tester.widget<EmberButton>(find.byKey(const Key('onboarding.next'))).onPressed,
      isNotNull,
    );
  });
}
