import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/features/friends/requests_page.dart';

import '../../support/harness.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

/// 好友申请收件箱用例(计划 Task 15)。
///
/// 覆盖:两段切换、同意后跳聊天 + 列表刷新、拒绝、撤回、空态文案、错误重试。
const _loggedIn = {'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 7};

/// 造一条申请;`status` 默认待处理。
Map<String, dynamic> friendRequestJson({
  int id = 12,
  String status = 'pending',
  String message = '你好',
  int fromUserId = 8,
  int toUserId = 7,
}) =>
    {
      'id': id,
      'status': status,
      'message': message,
      'created_at': '2026-12-14T03:20:11.482193Z',
      'from_user': {'user_id': fromUserId, 'nickname': 'Bob', 'avatar_url': null},
      'to_user': {'user_id': toUserId, 'nickname': '小明', 'avatar_url': null},
    };

void main() {
  /// 起收件箱页;返回 adapter 便于断言请求。
  Future<ScriptedAdapter> pumpRequests(
    WidgetTester tester,
    Map<String, Responder> routes, {
    void Function(int peerId)? onOpenChat,
  }) async {
    final adapter = ScriptedAdapter(routes);
    await pumpPage(
      tester,
      adapter,
      FriendRequestsPage(onOpenChat: onOpenChat),
      prefs: _loggedIn,
    );
    await pumpFrames(tester);
    return adapter;
  }

  testWidgets('收到的:同意后跳聊天并刷新列表', (tester) async {
    var listCalls = 0;
    int? opened;
    final adapter = await pumpRequests(tester, {
      'GET /friends/requests': (options) {
        listCalls += 1;
        // 第一次有一条待处理;同意后重拉时已经空了
        return ok(cursorPageJson(listCalls == 1 ? [friendRequestJson()] : const []));
      },
      'POST /friends/requests/12/accept': (options) =>
          ok(friendRequestJson(status: 'accepted')),
    }, onOpenChat: (peerId) => opened = peerId);

    expect(find.text('Bob'), findsOneWidget);
    expect(find.text('「你好」'), findsOneWidget);

    await tester.tap(find.byKey(const Key('requests.accept.12')));
    await pumpFrames(tester);

    expect(adapter.log.where((r) => r.path == '/friends/requests/12/accept'), hasLength(1));
    // 同意 → 打开与申请人的聊天(peer 是 from_user)
    expect(opened, 8);
    // 列表刷新了一次
    expect(listCalls, 2);
    await drainToast(tester);
  });

  testWidgets('收到的:拒绝只改状态,不跳转', (tester) async {
    var listCalls = 0;
    var opened = 0;
    final adapter = await pumpRequests(tester, {
      'GET /friends/requests': (options) {
        listCalls += 1;
        return ok(cursorPageJson(listCalls == 1 ? [friendRequestJson()] : const []));
      },
      'POST /friends/requests/12/reject': (options) => ok(const {}, status: 204),
    }, onOpenChat: (_) => opened += 1);

    await tester.tap(find.byKey(const Key('requests.reject.12')));
    await pumpFrames(tester);

    expect(adapter.log.where((r) => r.path == '/friends/requests/12/reject'), hasLength(1));
    expect(opened, 0);
    expect(listCalls, 2);
    await drainToast(tester);
  });

  testWidgets('我发出的:切段后能撤回', (tester) async {
    var sentCalls = 0;
    final adapter = await pumpRequests(tester, {
      'GET /friends/requests': (options) {
        // 收到的为空,发出的有一条
        if (options.queryParameters['direction'] == 'out') {
          sentCalls += 1;
          return ok(cursorPageJson(sentCalls == 1
              ? [friendRequestJson(fromUserId: 7, toUserId: 9)]
              : const []));
        }
        return ok(cursorPageJson(const []));
      },
      'POST /friends/requests/12/cancel': (options) => ok(const {}, status: 204),
    });

    await tester.tap(find.byKey(const Key('requests.tab.sent')));
    await pumpFrames(tester);

    expect(find.byKey(const Key('requests.cancel.12')), findsOneWidget);
    await tester.tap(find.byKey(const Key('requests.cancel.12')));
    await pumpFrames(tester);

    expect(adapter.log.where((r) => r.path == '/friends/requests/12/cancel'), hasLength(1));
    await drainToast(tester);
  });

  testWidgets('空态:引导去发自己的二维码', (tester) async {
    await pumpRequests(tester, {
      'GET /friends/requests': (options) => ok(cursorPageJson(const [])),
    });

    expect(find.text('还没有人申请加你'), findsOneWidget);
    expect(find.text('把你的二维码发给朋友吧'), findsOneWidget);
  });

  testWidgets('加载失败给错误态 + 重试', (tester) async {
    var calls = 0;
    await pumpRequests(tester, {
      'GET /friends/requests': (options) {
        calls += 1;
        return calls == 1
            ? jsonError(500, '服务器开小差了')
            : ok(cursorPageJson([friendRequestJson()]));
      },
    });

    expect(find.text('申请列表没能加载出来'), findsOneWidget);
    await tester.tap(find.byKey(const Key('requests.retry')));
    await pumpFrames(tester);

    expect(find.text('Bob'), findsOneWidget);
  });
}
