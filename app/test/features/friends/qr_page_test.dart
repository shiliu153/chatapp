import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/features/friends/qr_page.dart';

import '../../support/harness.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

/// 「我的二维码」页用例(计划 Task 13 Step 1):进入即拉码、倒计时在走、到期自动换一张。
///
/// 两条测试纪律:
/// 1. 页面里有 1 秒周期的倒计时,所以**不用 `pumpAndSettle`**(它会把假时钟一直推下去),
///    统一用显式 `pump` / `pumpFrames`;
/// 2. 倒计时按「过期时间 - 现在」算,而 `DateTime.now()` 走真时间、`pump` 推的是假时钟,
///    所以页面留了 `clock` 注入口 —— 用例自己推一格假时钟再 pump 一次。
const _loggedIn = {'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 7};

/// 假时钟:用例手动 `advance`。**同一个实例**既喂给页面,也用来算响应里的
/// `expires_at`(否则两边各走各的,倒计时永远不动)。
class _FakeClock {
  _FakeClock(this.now);

  DateTime now;

  DateTime call() => now;

  void advance(Duration duration) => now = now.add(duration);
}

/// 造一张 `GET /users/me/qr` 的响应;[ttl] 秒后过期。
Map<String, dynamic> qrJson({
  required DateTime from,
  int ttl = 600,
  String payload = 'chatapp://add/u/8?e=1&k=abc',
}) =>
    {
      'payload': payload,
      'expires_at': from.millisecondsSinceEpoch ~/ 1000 + ttl,
      'ttl': ttl,
    };

void main() {
  /// 起页面并把首帧 + 首次响应放行。
  Future<ScriptedAdapter> pumpQr(
    WidgetTester tester,
    _FakeClock clock,
    Map<String, Responder> routes,
  ) async {
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) => ok(profileJson(nickname: '小明')),
      ...routes,
    });
    await pumpPage(tester, adapter, MyQrPage(clock: clock.call), prefs: _loggedIn);
    // 首屏 loading → 请求回来 → 渲染二维码。
    // 用 `pumpFrames` 而不是 `pumpAndSettle`:页面里有 1 秒周期的倒计时,
    // pumpAndSettle 会一直把假时钟往前推;bare `pump()` 又推不动 Dio 的请求链。
    await pumpFrames(tester);
    return adapter;
  }

  /// 假时钟前进 [seconds] 秒,并让倒计时定时器各跑一格。
  Future<void> tick(WidgetTester tester, _FakeClock clock, int seconds) async {
    for (var i = 0; i < seconds; i++) {
      clock.advance(const Duration(seconds: 1));
      await tester.pump(const Duration(seconds: 1));
    }
  }

  testWidgets('进入页面显示昵称与二维码,倒计时在减少', (tester) async {
    final clock = _FakeClock(DateTime(2026, 12, 14, 12));
    await pumpQr(tester, clock, {
      'GET /users/me/qr': (options) => ok(qrJson(from: clock.now, ttl: 600)),
    });

    expect(find.byKey(const Key('qr.code')), findsOneWidget);
    expect(find.text('小明'), findsOneWidget);
    expect(find.text('扫一扫,加我为好友'), findsOneWidget);

    String countdown() =>
        tester.widget<Text>(find.byKey(const Key('qr.countdown'))).data ?? '';
    expect(countdown(), '有效期剩余 10:00');

    await tick(tester, clock, 2);
    expect(countdown(), '有效期剩余 09:58');
  });

  testWidgets('到期后自动重新拉一张,用户什么都不用做', (tester) async {
    final clock = _FakeClock(DateTime(2026, 12, 14, 12));
    final adapter = await pumpQr(tester, clock, {
      // 3 秒就过期:不用等 10 分钟也能验「到 0 自动换码」
      'GET /users/me/qr': (options) => ok(qrJson(from: clock.now, ttl: 3)),
    });
    int qrCalls() => adapter.log.where((r) => r.path == '/users/me/qr').length;
    expect(qrCalls(), 1);

    await tick(tester, clock, 3);
    await pumpFrames(tester);

    expect(qrCalls(), 2);
    expect(find.byKey(const Key('qr.code')), findsOneWidget);
  });

  testWidgets('右上角刷新按钮再拉一张', (tester) async {
    final clock = _FakeClock(DateTime(2026, 12, 14, 12));
    final adapter = await pumpQr(tester, clock, {
      'GET /users/me/qr': (options) => ok(qrJson(from: clock.now)),
    });
    int qrCalls() => adapter.log.where((r) => r.path == '/users/me/qr').length;
    expect(qrCalls(), 1);

    await tester.tap(find.byKey(const Key('qr.refresh')));
    await pumpFrames(tester);

    expect(qrCalls(), 2);
  });

  testWidgets('拉码失败给错误态 + 重试,不显示空白二维码', (tester) async {
    final clock = _FakeClock(DateTime(2026, 12, 14, 12));
    var calls = 0;
    await pumpQr(tester, clock, {
      'GET /users/me/qr': (options) {
        calls += 1;
        // 第一次 429(限流 60 次/小时),第二次成功 —— 验「重试」真的重拉
        return calls == 1
            ? jsonError(429, '请求太频繁了,稍后再试')
            : ok(qrJson(from: clock.now));
      },
    });

    expect(find.byKey(const Key('qr.code')), findsNothing);
    expect(find.text('二维码没能生成'), findsOneWidget);
    expect(find.text('请求太频繁了,稍后再试'), findsOneWidget);

    await tester.tap(find.byKey(const Key('qr.retry')));
    await pumpFrames(tester);

    expect(find.byKey(const Key('qr.code')), findsOneWidget);
  });

  testWidgets('服务端给的码已经过期:给错误态,不会一秒一次地狂拉', (tester) async {
    final clock = _FakeClock(DateTime(2026, 12, 14, 12));
    final adapter = await pumpQr(tester, clock, {
      // 过期时间在过去(本机时钟与服务端差太多的形态)
      'GET /users/me/qr': (options) => ok(qrJson(from: clock.now, ttl: -30)),
    });
    int qrCalls() => adapter.log.where((r) => r.path == '/users/me/qr').length;
    expect(qrCalls(), 1);

    expect(find.text('二维码已过期,请稍后重试'), findsOneWidget);

    // 推 5 秒:不许出现「拉到即过期 → 立刻重拉」的死循环
    await tick(tester, clock, 5);
    await pumpFrames(tester);
    expect(qrCalls(), 1);
  });
}
