import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/core/ui/ember_ui.dart';
import 'package:chatapp_app/features/friends/friend_request_page.dart';

import '../../support/harness.dart';
import '../../support/scripted_adapter.dart';

/// 「发送好友申请」页用例(计划 Task 14 Step 1)。
///
/// 覆盖契约里 `relation` 的五种取值(按钮文案与可点性各不同)+ 三种错误分流
/// (`40007` 失效 / `40903` 关系变了 / `42906` 冷却倒计时)。
const _loggedIn = {'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 7};
const _payload = 'chatapp://add/u/8?e=1765000000&k=9f2c';

/// 造一份 `POST /friends/qr/resolve` 的响应。
Map<String, dynamic> resolveJson({String relation = 'none'}) => {
      'user_id': 8,
      'nickname': 'Bob',
      'avatar_url': null,
      'relation': relation,
    };

/// 造一份 `POST /friends/requests` 的响应(201)。
Map<String, dynamic> createdJson() => {
      'id': 12,
      'status': 'pending',
      'message': '你好',
      'created_at': '2026-12-14T03:20:11.482193Z',
      'from_user': {'user_id': 7, 'nickname': '小明', 'avatar_url': null},
      'to_user': {'user_id': 8, 'nickname': 'Bob', 'avatar_url': null},
    };

void main() {
  /// 起申请页;返回请求日志用的 adapter。
  Future<ScriptedAdapter> pumpRequest(
    WidgetTester tester,
    Map<String, Responder> routes, {
    VoidCallback? onSent,
  }) async {
    final adapter = ScriptedAdapter(routes);
    await pumpPage(
      tester,
      adapter,
      FriendRequestPage(payload: _payload, onSent: onSent),
      prefs: _loggedIn,
    );
    await pumpFrames(tester);
    return adapter;
  }

  testWidgets('relation=none:展示对方卡片与附言框,发送后回列表', (tester) async {
    var sent = 0;
    final adapter = await pumpRequest(tester, {
      'POST /friends/qr/resolve': (options) => ok(resolveJson()),
      'POST /friends/requests': (options) => ok(createdJson(), status: 201),
    }, onSent: () => sent += 1);

    expect(find.text('Bob'), findsOneWidget);
    expect(find.byKey(const Key('request.message')), findsOneWidget);
    expect(
      tester.widget<EmberButton>(find.byKey(const Key('request.send'))).onPressed,
      isNotNull,
    );

    await tester.enterText(find.byKey(const Key('request.message')), '你好');
    await tester.tap(find.byKey(const Key('request.send')));
    await pumpFrames(tester);

    final post = adapter.log.lastWhere((r) => r.method == 'POST' && r.path == '/friends/requests');
    expect(post.data, {'payload': _payload, 'message': '你好'});
    expect(sent, 1);
    expect(find.text('申请已发送'), findsOneWidget);
    await drainToast(tester);
  });

  testWidgets('relation=pending_out:按钮变「已发送」且不可点', (tester) async {
    await pumpRequest(tester, {
      'POST /friends/qr/resolve': (options) => ok(resolveJson(relation: 'pending_out')),
    });

    expect(find.text('已发送,等待对方同意'), findsOneWidget);
    expect(
      tester.widget<EmberButton>(find.byKey(const Key('request.send'))).onPressed,
      isNull,
    );
    // 已经申请过,就不该再给附言框(再发一次必然 40903)。
    expect(find.byKey(const Key('request.message')), findsNothing);
  });

  testWidgets('relation=pending_in:给「去处理」按钮', (tester) async {
    await pumpRequest(tester, {
      'POST /friends/qr/resolve': (options) => ok(resolveJson(relation: 'pending_in')),
    });

    expect(find.text('对方已申请你,去处理'), findsOneWidget);
    expect(
      tester.widget<EmberButton>(find.byKey(const Key('request.openInbox'))).onPressed,
      isNotNull,
    );
  });

  testWidgets('relation=matched:给「去聊天」按钮', (tester) async {
    await pumpRequest(tester, {
      'POST /friends/qr/resolve': (options) => ok(resolveJson(relation: 'matched')),
    });

    expect(find.text('你们已经是好友,去聊天'), findsOneWidget);
    expect(
      tester.widget<EmberButton>(find.byKey(const Key('request.openChat'))).onPressed,
      isNotNull,
    );
  });

  testWidgets('relation=self:按钮说明这是自己的码且不可点', (tester) async {
    await pumpRequest(tester, {
      'POST /friends/qr/resolve': (options) => ok(resolveJson(relation: 'self')),
    });

    // 副标题与按钮都这么说:两处都是「这是你自己的二维码」。
    expect(find.text('这是你自己的二维码'), findsNWidgets(2));
    expect(
      tester.widget<EmberButton>(find.byKey(const Key('request.send'))).onPressed,
      isNull,
    );
  });

  testWidgets('未知 relation 不崩:按钮置灰并说明无法判断', (tester) async {
    await pumpRequest(tester, {
      'POST /friends/qr/resolve': (options) => ok(resolveJson(relation: 'brand_new_relation')),
    });

    expect(find.text('暂时无法判断你们的关系'), findsWidgets);
    expect(
      tester.widget<EmberButton>(find.byKey(const Key('request.send'))).onPressed,
      isNull,
    );
  });

  testWidgets('二维码失效(40007):提示让对方刷新', (tester) async {
    await pumpRequest(tester, {
      // 业务码 40007(HTTP 仍是 400):契约里「过期 / 签名不对 / 格式不认识」不区分
      'POST /friends/qr/resolve': (options) =>
          jsonErrorWithHeaders(400, code: 40007, message: '邀请码无效'),
    });

    expect(find.text('二维码已失效,让对方刷新二维码'), findsOneWidget);
  });

  testWidgets('发送撞 40903:刷新关系状态且不重试发送', (tester) async {
    var resolves = 0;
    final adapter = await pumpRequest(tester, {
      'POST /friends/qr/resolve': (options) {
        resolves += 1;
        // 第一次 none(能发),刷新后变 matched —— 与服务端「刚被别人同意」的现实一致
        return ok(resolveJson(relation: resolves == 1 ? 'none' : 'matched'));
      },
      'POST /friends/requests': (options) => jsonErrorWithHeaders(409, code: 40903, message: '这一对现在不能加'),
    });

    await tester.tap(find.byKey(const Key('request.send')));
    await pumpFrames(tester);

    expect(resolves, 2); // 自动刷新了一次关系状态
    expect(find.text('你们已经是好友,去聊天'), findsOneWidget);
    expect(adapter.log.where((r) => r.path == '/friends/requests'), hasLength(1));
    await drainToast(tester);
  });

  testWidgets('被拒冷却(42906 + Retry-After):按钮置灰并倒计时', (tester) async {
    await pumpRequest(tester, {
      'POST /friends/qr/resolve': (options) => ok(resolveJson()),
      'POST /friends/requests': (options) => jsonErrorWithHeaders(
            429,
            code: 42906,
            message: '对方 24 小时内拒绝过你',
            headers: {'Retry-After': '90'},
          ),
    });

    await tester.tap(find.byKey(const Key('request.send')));
    await pumpFrames(tester);

    expect(
      tester.widget<EmberButton>(find.byKey(const Key('request.send'))).onPressed,
      isNull,
    );
    expect(find.text('1 分 30 秒后再试'), findsOneWidget);

    // 走一秒,倒计时在减
    await tester.pump(const Duration(seconds: 1));
    expect(find.text('1 分 29 秒后再试'), findsOneWidget);
    await drainToast(tester);
  });

  testWidgets('未知业务码回落到通用文案,不崩不空白', (tester) async {
    await pumpRequest(tester, {
      'POST /friends/qr/resolve': (options) => ok(resolveJson()),
      'POST /friends/requests': (options) => jsonError(500, '服务器开小差了'),
    });

    await tester.tap(find.byKey(const Key('request.send')));
    await pumpFrames(tester);

    expect(find.byKey(const Key('request.error')), findsOneWidget);
    expect(find.text('服务器开小差了'), findsOneWidget);
  });
}
