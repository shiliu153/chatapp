import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/features/friends/requests_page.dart';

import '../../support/harness.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

/// 好友申请收件箱用例(计划 Task 15)。
///
/// 覆盖:两段切换、同意后跳聊天 + 列表刷新、拒绝、撤回、空态文案、错误重试。
///
/// **另外守一条真机踩过的坑**(2026-12-14 lead 模拟器验收):收件箱里的「同意 / 拒绝」
/// 曾经**视觉可见但点不动** —— `tester.tap(find.byKey(...))` 按 widget 中心命中,
/// 绕过了祖先 bounds 与命中链,所以单测全绿而真机一个请求都不发。为此本文件的点击
/// 一律走 [`tapActionAt`](按屏幕坐标 + 断言命中链里真有这个按钮),并且单独有一条
/// 「动作按钮必须落在行内」的版式守卫用例。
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

/// 断言「这个按钮真的点得到」:它的中心点做命中测试,命中链里必须出现它自己。
///
/// 这是 `tester.tap(finder)` 漏掉的那一步 —— 后者只看 widget 的中心坐标,不验证
/// 那个坐标上**有没有被别的东西盖住 / 裁掉**。
void expectHittable(WidgetTester tester, Finder finder) {
  final rect = tester.getRect(finder);
  final hit = tester.hitTestOnBinding(rect.center);
  final target = tester.renderObject(finder);
  expect(
    hit.path.any((entry) => entry.target == target),
    isTrue,
    reason: '$finder 的中心 ${rect.center} 命中链里没有它自己(视觉可见但点不到)',
  );
}

/// 按**屏幕坐标**点一个动作按钮(先断言点得到,再点,再断言真的发了请求)。
Future<void> tapActionAt(WidgetTester tester, Finder finder) async {
  expectHittable(tester, finder);
  await tester.tapAt(tester.getRect(finder).center);
  await pumpFrames(tester);
}

void main() {
  /// 起收件箱页;返回 adapter 便于断言请求。
  Future<ScriptedAdapter> pumpRequests(
    WidgetTester tester,
    Map<String, Responder> routes, {
    void Function(int peerId)? onOpenChat,
    Size size = const Size(412, 915),
  }) async {
    // 用真机尺寸(412×915 = Pixel 7 的逻辑尺寸)跑:800×600 的默认视口太宽,
    // 会把「行内横向空间不够」这类版式问题掩盖掉。
    tester.view.physicalSize = size * 3;
    tester.view.devicePixelRatio = 3;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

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

    await tapActionAt(tester, find.byKey(const Key('requests.accept.12')));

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

    await tapActionAt(tester, find.byKey(const Key('requests.reject.12')));

    expect(adapter.log.where((r) => r.path == '/friends/requests/12/reject'), hasLength(1));
    expect(opened, 0);
    expect(listCalls, 2);
    await drainToast(tester);
  });

  testWidgets('收到的:同意/拒绝两个按钮真的有尺寸且落在行内(2026-12-14 回归)', (tester) async {
    // 这条是 lead 在模拟器上抓到「看得见点不到」后补的第一版回归(原提交 7580e51):
    // 钉「按钮有真实尺寸」+「按钮中心落在行矩形内」。版式改成动作独立一行后,
    // 断言原样保留 —— 它守的正是「视觉可见 ≠ 可点」这一类退化。
    await pumpRequests(tester, {
      'GET /friends/requests': (options) => ok(cursorPageJson([friendRequestJson()])),
    });

    for (final key in const ['requests.accept.12', 'requests.reject.12']) {
      final finder = find.byKey(Key(key));
      expect(finder, findsOneWidget);
      final size = tester.getSize(finder);
      expect(size.height, greaterThan(24), reason: '$key 的高度塌了');
      expect(size.width, greaterThan(24), reason: '$key 的宽度塌了');

      final center = tester.getCenter(finder);
      final buttonRect = tester.getRect(finder);
      final rowRect = tester.getRect(find.byKey(const Key('requests.row.12')));
      expect(buttonRect.contains(center), isTrue, reason: '$key 的中心不在自己矩形内');
      expect(rowRect.contains(center), isTrue, reason: '$key 的中心落在行外(看得见点不到)');
    }
  });

  testWidgets('动作按钮落在行内:同意 / 拒绝 都在行的可见 bounds 里', (tester) async {
    await pumpRequests(tester, {
      'GET /friends/requests': (options) => ok(cursorPageJson([friendRequestJson()])),
    });

    final rowRect = tester.getRect(find.byKey(const Key('requests.row.12')));
    final screen = Rect.fromLTWH(
      0,
      0,
      tester.view.physicalSize.width / tester.view.devicePixelRatio,
      tester.view.physicalSize.height / tester.view.devicePixelRatio,
    );
    for (final key in ['requests.accept.12', 'requests.reject.12']) {
      final rect = tester.getRect(find.byKey(Key(key)));
      // 整块按钮(含四角)必须落在行内,而不是「溢出绘制、命中被裁」
      expect(rowRect.contains(rect.topLeft), isTrue, reason: '$key 左上角出了行: $rect');
      expect(
        rowRect.contains(rect.bottomRight - const Offset(0.01, 0.01)),
        isTrue,
        reason: '$key 右下角出了行: $rect',
      );
      expect(screen.contains(rect.center), isTrue, reason: '$key 中心不在屏幕内: $rect');
      // 热区高度必须够按(§8.4 48 的下限;按钮本身 52)
      expect(rect.height, greaterThanOrEqualTo(48), reason: '$key 高度只有 ${rect.height}');
      expectHittable(tester, find.byKey(Key(key)));
    }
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

  testWidgets('窄屏(360dp)下动作按钮仍然完整可点', (tester) async {
    await pumpRequests(tester, {
      'GET /friends/requests': (options) => ok(cursorPageJson([friendRequestJson()])),
    }, size: const Size(360, 780));

    await tapActionAt(tester, find.byKey(const Key('requests.accept.12')));
    await drainToast(tester);
  });
}
