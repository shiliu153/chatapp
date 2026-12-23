import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mingcute_icons/mingcute_icons.dart';

import 'package:chatapp_app/features/shell/ember_nav_bar.dart';

import '../../support/harness.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

void main() {
  testWidgets('登录页是 PIN 口径:有「PIN」,没有「验证码」', (tester) async {
    await pumpApp(tester, ScriptedAdapter({}));
    await tester.pumpAndSettle();

    // 第二个字段的名字与来源说明(报告 S1:准入凭证是运营交付的 6 位 PIN)
    expect(find.text('PIN（6 位数字）'), findsOneWidget);
    expect(find.textContaining('索取 6 位 PIN'), findsOneWidget);
    // 旧「短信验证码」口径整页下线:字段名、提示语、倒计时按钮都不该再出现
    expect(find.textContaining('验证码'), findsNothing);
    expect(find.byKey(const Key('login.sendCode')), findsNothing);
    await drainToast(tester);
  });

  testWidgets('登录页品牌区是好巧图形,不是爱心(#996)', (tester) async {
    await pumpApp(tester, ScriptedAdapter({}));
    await tester.pumpAndSettle();

    final brand = find.byKey(const Key('login.brand'));
    expect(brand, findsOneWidget);
    // 品牌区共用 EmberBrandMark:静态渲染好巧图形资源
    final image = tester.widget<Image>(
      find.descendant(of: brand, matching: find.byType(Image)),
    );
    expect((image.image as AssetImage).assetName, 'assets/brand/brand_mark.png');
    // 旧「朱砂底 + 白爱心」不再出现
    expect(
      find.descendant(of: brand, matching: find.byIcon(MingCuteIcons.heartFill)),
      findsNothing,
    );
  });

  testWidgets('手机号格式不对 → 不发请求', (tester) async {
    final adapter = ScriptedAdapter({});
    await pumpApp(tester, adapter);
    await tester.pumpAndSettle();

    await tester.enterText(find.byKey(const Key('login.phone')), '123');
    await tester.enterText(find.byKey(const Key('login.code')), '123456');
    await tester.tap(find.byKey(const Key('login.submit')));
    await tester.pump();

    expect(find.text('请输入正确的手机号'), findsOneWidget);
    expect(adapter.log, isEmpty);
    await drainToast(tester);
  });

  testWidgets('PIN 只有 5 位 → 不发请求,字段下方给说明', (tester) async {
    final adapter = ScriptedAdapter({});
    await pumpApp(tester, adapter);
    await tester.pumpAndSettle();

    await tester.enterText(find.byKey(const Key('login.phone')), '13800138000');
    await tester.enterText(find.byKey(const Key('login.code')), '12345');
    await tester.tap(find.byKey(const Key('login.submit')));
    await tester.pump();

    expect(find.text('请输入 6 位数字 PIN'), findsOneWidget);
    expect(adapter.log, isEmpty); // 本地就挡下,不打服务端
    await drainToast(tester);
  });

  testWidgets('PIN 是 6 位但含非数字 → 不发请求,字段下方给说明', (tester) async {
    final adapter = ScriptedAdapter({});
    await pumpApp(tester, adapter);
    await tester.pumpAndSettle();

    await tester.enterText(find.byKey(const Key('login.phone')), '13800138000');
    await tester.enterText(find.byKey(const Key('login.code')), '12a456');
    await tester.tap(find.byKey(const Key('login.submit')));
    await tester.pump();

    expect(find.text('请输入 6 位数字 PIN'), findsOneWidget);
    expect(adapter.log, isEmpty);
    await drainToast(tester);
  });

  testWidgets('老用户登录成功 → 进入主框架', (tester) async {
    final adapter = ScriptedAdapter({
      'POST /auth/sms/verify': (options) =>
          ok({'access': 'a', 'refresh': 'r', 'is_new_user': false, 'user_id': 7}),
      'GET /users/me': (options) => ok(profileJson()),
      'POST /auth/token/refresh': (options) => ok({'access': 'a', 'refresh': 'r'}),
    });
    await pumpApp(tester, adapter);
    await tester.pumpAndSettle();

    await tester.enterText(find.byKey(const Key('login.phone')), '13800138000');
    await tester.enterText(find.byKey(const Key('login.code')), '654321');
    await tester.tap(find.byKey(const Key('login.submit')));
    await tester.pumpAndSettle();

    final verify = adapter.log.where((r) => r.path == '/auth/sms/verify').toList();
    expect(verify, hasLength(1));
    // 请求体字段仍叫 code(PIN 装在里面):接口形状刻意没变,见 docs/api/auth.md 顶部
    expect((verify.single.data as Map)['code'], '654321');
    expect(find.byType(EmberNavBar), findsOneWidget); // 进主框架了
  });

  testWidgets('verify 网络级失败 → 自动重试一次后成功进入主框架', (tester) async {
    var calls = 0;
    final adapter = ScriptedAdapter({
      'POST /auth/sms/verify': (options) {
        calls++;
        if (calls == 1) return offline(options); // 第一次断网
        return ok({'access': 'a', 'refresh': 'r', 'is_new_user': false, 'user_id': 7});
      },
      'GET /users/me': (options) => ok(profileJson()),
    });
    await pumpApp(tester, adapter);
    await tester.pumpAndSettle();

    await tester.enterText(find.byKey(const Key('login.phone')), '13800138000');
    await tester.enterText(find.byKey(const Key('login.code')), '654321');
    await tester.tap(find.byKey(const Key('login.submit')));
    await tester.pumpAndSettle();

    expect(calls, 2);                                   // 重试了一次
    expect(find.byType(EmberNavBar), findsOneWidget);  // 进主框架
  });

  testWidgets('verify 网络两次都失败 → 提示可直接再点登录', (tester) async {
    final adapter = ScriptedAdapter({'POST /auth/sms/verify': (options) => offline(options)});
    await pumpApp(tester, adapter);
    await tester.pumpAndSettle();

    await tester.enterText(find.byKey(const Key('login.phone')), '13800138000');
    await tester.enterText(find.byKey(const Key('login.code')), '654321');
    await tester.tap(find.byKey(const Key('login.submit')));
    await tester.pumpAndSettle();

    expect(find.text('网络超时,可直接再次点击「登录」重试'), findsOneWidget);
    await drainToast(tester); // AppToast 2s Timer 收尾
  });

  // 下面三条都是「原样展示后端文案」:业务码 ↔ 文案的对应关系由 docs/api/auth.md 1.2
  // 定义,客户端不另写一套(否则后端改文案、客户端还在念旧的)。
  testWidgets('PIN 不对(40002)→ 不重试,原样展示后端文案', (tester) async {
    var calls = 0;
    final adapter = ScriptedAdapter({
      'POST /auth/sms/verify': (options) {
        calls++;
        // PIN 校验失败复用的就是这条 SmsCodeWrong 文案(见 accounts/pins.py::verify_pin)
        return jsonErrorWithHeaders(400, code: 40002, message: '验证码错误');
      },
    });
    await pumpApp(tester, adapter);
    await tester.pumpAndSettle();

    await tester.enterText(find.byKey(const Key('login.phone')), '13800138000');
    await tester.enterText(find.byKey(const Key('login.code')), '000000');
    await tester.tap(find.byKey(const Key('login.submit')));
    await tester.pumpAndSettle();

    expect(calls, 1);
    expect(find.text('验证码错误'), findsOneWidget);
    await drainToast(tester); // AppToast 2s Timer 收尾
  });

  testWidgets('该号码没开通 PIN(40006)→ 原样展示后端文案', (tester) async {
    final adapter = ScriptedAdapter({
      'POST /auth/sms/verify': (options) => jsonErrorWithHeaders(
            400,
            code: 40006,
            message: '该账号尚未开通 PIN,请联系管理员',
          ),
    });
    await pumpApp(tester, adapter);
    await tester.pumpAndSettle();

    await tester.enterText(find.byKey(const Key('login.phone')), '13800138000');
    await tester.enterText(find.byKey(const Key('login.code')), '654321');
    await tester.tap(find.byKey(const Key('login.submit')));
    await tester.pumpAndSettle();

    expect(find.text('该账号尚未开通 PIN,请联系管理员'), findsOneWidget);
    await drainToast(tester);
  });

  testWidgets('连错锁定(42902)→ 原样展示后端文案', (tester) async {
    final adapter = ScriptedAdapter({
      'POST /auth/sms/verify': (options) => jsonErrorWithHeaders(
            429,
            code: 42902,
            message: '错误次数过多,请稍后再试',
            headers: {'Retry-After': '900'},
          ),
    });
    await pumpApp(tester, adapter);
    await tester.pumpAndSettle();

    await tester.enterText(find.byKey(const Key('login.phone')), '13800138000');
    await tester.enterText(find.byKey(const Key('login.code')), '000000');
    await tester.tap(find.byKey(const Key('login.submit')));
    await tester.pumpAndSettle();

    expect(find.text('错误次数过多,请稍后再试'), findsOneWidget);
    await drainToast(tester);
  });
}
