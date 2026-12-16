import 'dart:async';

import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/core/ui/ember_ui.dart';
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

/// 按屏幕坐标点一个动作按钮:先断言命中链里真有它自己,再在**该坐标**上点。
///
/// 为什么不用 `tester.tap(find.byKey(...))` —— 那只是「按 widget 中心调一次 tapAt」的
/// 简化写法,断言粒度到不了「这个坐标上到底盖着谁」。2026-12-14 那轮「视觉可见但点不动」
/// 就靠这里的两步才抓得住:命中链里没有它 ⇒ 视觉可见但不接收指针。
Future<void> tapActionAt(WidgetTester tester, Finder finder) async {
  final rect = tester.getRect(finder);
  final hit = tester.hitTestOnBinding(rect.center);
  expect(
    hit.path.any((entry) => entry.target == tester.renderObject(finder)),
    isTrue,
    reason: '$finder 的中心 ${rect.center} 命中链里没有它自己(视觉可见但点不到)',
  );
  await tester.tapAt(rect.center);
  await pumpFrames(tester);
}

void main() {
  /// 起收件箱页;返回 adapter 便于断言请求。
  Future<ScriptedAdapter> pumpRequests(
    WidgetTester tester,
    Map<String, Responder> routes, {
    void Function(int peerId)? onOpenChat,
    FriendRequestsTab initialTab = FriendRequestsTab.received,
  }) async {
    final adapter = ScriptedAdapter(routes);
    await pumpPage(
      tester,
      adapter,
      FriendRequestsPage(onOpenChat: onOpenChat, initialTab: initialTab),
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

    await tapActionAt(tester, find.byKey(const Key('requests.accept.12')));

    expect(adapter.log.where((r) => r.path == '/friends/requests/12/accept'), hasLength(1));
    // 同意 → 打开与申请人的聊天(peer 是 from_user)
    expect(opened, 8);
    // 列表刷新了一次
    expect(listCalls, 2);
    await drainToast(tester);
  });

  testWidgets('收到的:同意/拒绝两个按钮真的有尺寸且落在行内(2026-12-14 回归)', (tester) async {
    // 为什么单独钉这一条:这两个按钮包在一个 Column 里,而 Column 在 ListView 的
    // item(竖直无界)里默认 mainAxisSize.max,会把自身 paint 高度吃掉 —— 按钮
    // 画得出来、hit-test 落不到(模拟器实测点不动,而同一行布局里的裸按钮能点)。
    // tester.tap(find.byKey(...)) 按 widget 中心命中、绕过祖先 bounds,所以那种写法
    // 在这条 bug 上永远绿;这里改钉「按钮有真实高度」+「按钮中心落在行矩形内」。
    await pumpRequests(tester, {
      'GET /friends/requests': (options) => ok(cursorPageJson([friendRequestJson()])),
    });

    for (final key in const ['requests.accept.12', 'requests.reject.12']) {
      final finder = find.byKey(Key(key));
      expect(finder, findsOneWidget);
      final size = tester.getSize(finder);
      expect(size.height, greaterThan(24), reason: '$key 的高度塌了(Column 无界高度的老坑)');
      expect(size.width, greaterThan(24), reason: '$key 的宽度塌了');

      final center = tester.getCenter(finder);
      final buttonRect = tester.getRect(finder);
      final rowRect = tester.getRect(find.byKey(const Key('requests.row.12')));
      expect(buttonRect.contains(center), isTrue, reason: '$key 的中心不在自己矩形内');
      expect(rowRect.contains(center), isTrue, reason: '$key 的中心落在行外(看得见点不到)');
    }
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

    await tapActionAt(tester, find.byKey(const Key('requests.reject.12')));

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
    await tapActionAt(tester, find.byKey(const Key('requests.cancel.12')));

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

  testWidgets('initialTab=sent:初始就落在「我发出的」并拉 out 列表(#873 参数化)', (tester) async {
    final adapter = await pumpRequests(
      tester,
      {
        'GET /friends/requests': (options) => ok(cursorPageJson(const [])),
      },
      initialTab: FriendRequestsTab.sent,
    );

    expect(
      tester.widget<EmberChip>(find.byKey(const Key('requests.tab.sent'))).selected,
      isTrue,
    );
    expect(
      tester.widget<EmberChip>(find.byKey(const Key('requests.tab.received'))).selected,
      isFalse,
    );
    expect(adapter.log.single.queryParameters['direction'], 'out');
    expect(find.text('你还没申请过别人'), findsOneWidget);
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

  testWidgets('切段后上一段的慢响应不会盖掉新段的列表(竞态)', (tester) async {
    // 复现路径:页面先拉「收到的」(慢),用户立刻切到「我发出的」(快)。
    // 没有代数保护时,「收到的」的响应后到会把列表刷回上一段,而按钮按 `_box`
    // 渲染 —— 界面上的按钮就会对不上列表里的那条申请。
    final slowReceived = Completer<ResponseBody>();
    await pumpRequests(tester, {
      'GET /friends/requests': (options) {
        if (options.queryParameters['direction'] == 'out') {
          return ok(cursorPageJson([friendRequestJson(id: 2, fromUserId: 7, toUserId: 9)]));
        }
        return slowReceived.future;
      },
    });

    await tester.tap(find.byKey(const Key('requests.tab.sent')));
    await pumpFrames(tester);
    expect(find.byKey(const Key('requests.cancel.2')), findsOneWidget);

    // 「收到的」的响应这时候才回来 —— 必须被丢弃
    slowReceived.complete(await ok(cursorPageJson([friendRequestJson(id: 1)])));
    await pumpFrames(tester);

    expect(find.byKey(const Key('requests.cancel.2')), findsOneWidget,
        reason: '过期响应把列表刷回「收到的」了');
    expect(find.byKey(const Key('requests.accept.1')), findsNothing);
  });

  testWidgets('切到「我发出的」再切回「收到的」,同意仍然点得到(lead 手测未覆盖路径)', (tester) async {
    // 2026-12-15 复测:收到的 tab 点「同意」正常;lead 指出「切 tab 后的状态」还没测,
    // 并怀疑「点不动」只在某条路径下出现。这里把这条路径钉在 CI 上。
    final adapter = await pumpRequests(tester, {
      'GET /friends/requests': (options) {
        if (options.queryParameters['direction'] == 'out') {
          return ok(cursorPageJson([friendRequestJson(id: 9, fromUserId: 7, toUserId: 8)]));
        }
        return ok(cursorPageJson([friendRequestJson(id: 1)]));
      },
      'POST /friends/requests/1/accept': (options) => ok(friendRequestJson(id: 1, status: 'accepted')),
    }, onOpenChat: (_) {});

    await tester.tap(find.byKey(const Key('requests.tab.sent')));
    await pumpFrames(tester);
    expect(find.byKey(const Key('requests.cancel.9')), findsOneWidget);

    await tester.tap(find.byKey(const Key('requests.tab.received')));
    await pumpFrames(tester);
    expect(find.byKey(const Key('requests.accept.1')), findsOneWidget);

    await tapActionAt(tester, find.byKey(const Key('requests.accept.1')));
    expect(adapter.log.where((r) => r.path == '/friends/requests/1/accept'), hasLength(1));
    await drainToast(tester);
  });

  testWidgets('多条待处理申请:第二条的同意也点得到', (tester) async {
    final adapter = await pumpRequests(tester, {
      'GET /friends/requests': (options) => ok(cursorPageJson([
            friendRequestJson(id: 1),
            friendRequestJson(id: 2, fromUserId: 9, message: '我也来'),
          ])),
      'POST /friends/requests/2/accept': (options) => ok(friendRequestJson(id: 2, status: 'accepted')),
    }, onOpenChat: (_) {});

    expect(find.byKey(const Key('requests.row.1')), findsOneWidget);
    expect(find.byKey(const Key('requests.row.2')), findsOneWidget);

    await tapActionAt(tester, find.byKey(const Key('requests.accept.2')));
    expect(adapter.log.where((r) => r.path == '/friends/requests/2/accept'), hasLength(1));
    await drainToast(tester);
  });
}
