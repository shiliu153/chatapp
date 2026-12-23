import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/core/theme/tokens.g.dart' as tokens;
import 'package:chatapp_app/core/ui/ember_badge.dart';
import 'package:chatapp_app/features/discovery/widgets/discovery_illustration.dart';

import '../../support/harness.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

const _loggedIn = {'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 7};

void main() {
  testWidgets('资料完善 → 显示第一张卡;点喜欢发 like 请求并换下一张', (tester) async {
    var calls = 0;
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) => ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson()),
      'GET /discovery/candidates': (options) {
        calls += 1;
        return calls == 1
            ? ok([candidateJson(userId: 9, nickname: '小红'),
                  candidateJson(userId: 10, nickname: '小刚')])
            : ok([]);
      },
      'POST /discovery/swipe': (options) => ok({'matched': false}),
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await tester.pumpAndSettle();

    expect(find.text('小红,25'), findsOneWidget);

    await tester.tap(find.byKey(const Key('discovery.like')));
    await tester.pumpAndSettle();

    final request = adapter.log.lastWhere((item) => item.method == 'POST');
    expect(request.data, {'target_user_id': 9, 'action': 'like'});
    expect(find.text('小红,25'), findsNothing);
    expect(find.text('小刚,25'), findsOneWidget);
  });

  testWidgets('互相喜欢 → 弹配对动效;点继续滑卡回到卡组', (tester) async {
    var calls = 0;
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) => ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson()),
      'GET /discovery/candidates': (options) {
        calls += 1;
        return calls == 1
            ? ok([candidateJson(userId: 9, nickname: '小红'),
                  candidateJson(userId: 10, nickname: '小刚')])
            : ok([]);
      },
      'POST /discovery/swipe': (options) => ok({'matched': true}),
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('discovery.like')));
    await tester.pumpAndSettle();

    expect(find.text('你们已互相喜欢'), findsOneWidget);
    expect(find.text('和 小红 打个招呼吧'), findsOneWidget);

    await tester.tap(find.byKey(const Key('match.continue')));
    await tester.pumpAndSettle();

    expect(find.text('你们已互相喜欢'), findsNothing);
    expect(find.text('小刚,25'), findsOneWidget);
    // 已配对的滑卡后端不允许撤销,按钮不该出现(§3.9)
    expect(find.byKey(const Key('discovery.undo')), findsNothing);
  });

  testWidgets('没有候选 → 空态;点刷新重新拉', (tester) async {
    var calls = 0;
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) => ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson()),
      'GET /discovery/candidates': (options) {
        calls += 1;
        return calls == 1 ? ok([]) : ok([candidateJson(userId: 9, nickname: '小红')]);
      },
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await pumpFrames(tester); // 空态涟漪是无限动画,不能 pumpAndSettle

    expect(find.text('附近的卡都滑完了'), findsOneWidget);

    await tester.tap(find.byKey(const Key('discovery.refresh')));
    await pumpFrames(tester);

    expect(find.text('小红,25'), findsOneWidget);
  });

  testWidgets('拉候选失败 → 显示错误并能重试', (tester) async {
    var calls = 0;
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) => ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson()),
      'GET /discovery/candidates': (options) {
        calls += 1;
        return calls == 1
            ? jsonError(500, '服务器开小差了')
            : ok([candidateJson(userId: 9, nickname: '小红')]);
      },
      // 顶部 bot 卡片自己也有一个「重试」(页面规范 §3.3 的卡片内错误态)。这里让
      // 推荐接口回 `40303`(原型没种 → 整行不渲染):既不和本用例的「重试」撞名,
      // 也不用给卡片铺在线点(那是循环动画,`pumpAndSettle` 会一直等)。
      'GET /bots/recommended': (options) =>
          jsonErrorWithHeaders(403, code: 40303, message: '还没有可推荐的人'),
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await tester.pumpAndSettle();

    expect(find.textContaining('服务器开小差了'), findsOneWidget);

    await tester.tap(find.text('重试'));
    await tester.pumpAndSettle();

    expect(find.text('小红,25'), findsOneWidget);
  });

  testWidgets('滑卡失败 → 提示错误且卡片回到队首', (tester) async {
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) => ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson()),
      'GET /discovery/candidates': (options) => ok([candidateJson(userId: 9, nickname: '小红')]),
      'POST /discovery/swipe': (options) => jsonError(429, '操作太快了,休息一下吧'),
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('discovery.like')));
    await tester.pumpAndSettle(); // 飞出动画 + 乐观移除(列表变空)
    // 单卡场景:列表变空后 SwipeDeck 卸载、不再调度帧,pumpAndSettle 会提前静止;
    // 而请求链里读凭证的平台通道往返在假时钟下需一次显式推进才放行(真实设备无此问题)
    await tester.pump(const Duration(milliseconds: 100));
    await tester.pumpAndSettle(); // 失败提示入场 + 卡片复位

    expect(find.text('操作太快了,休息一下吧'), findsOneWidget);
    expect(find.text('小红,25'), findsOneWidget);

    await drainToast(tester); // 失败提示走 AppToast,2s 后自己消失(否则报 pending timer)
  });

  testWidgets('空态用 unDraw 插画与主按钮「刷新」', (tester) async {
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) => ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson()),
      'GET /discovery/candidates': (options) => ok([]),
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await pumpFrames(tester); // 涟漪是无限动画,不能 pumpAndSettle

    // E-5.2 拍板 5:空态用 unDraw 图(不再用灰色图标 / 涟漪占位,§6)
    expect(find.byType(DiscoveryIllustration), findsOneWidget);
    expect(find.text('附近的卡都滑完了'), findsOneWidget);
    expect(find.byKey(const Key('discovery.refresh')), findsOneWidget);
  });

  testWidgets('资料未完善 → 引导态展示欠缺项与「去完善」', (tester) async {
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) => ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson(missing: ['nickname', 'birthday'])),
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await pumpFrames(tester); // 涟漪是无限动画,不能 pumpAndSettle

    expect(find.text('完善资料后就能开始滑卡'), findsOneWidget);
    expect(find.textContaining('还差:'), findsOneWidget);
    expect(find.byKey(const Key('discovery.goOnboarding')), findsOneWidget);
  });

  testWidgets('页面标题是「遇见」,旧名「发现」已消失', (tester) async {
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) => ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson()),
      'GET /discovery/candidates': (options) => ok([candidateJson(userId: 9)]),
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await tester.pumpAndSettle();

    expect(find.text('遇见'), findsWidgets); // 底栏 tab + 页面标题同名(§9.1)
    expect(find.text('发现'), findsNothing);
  });

  testWidgets('发现页显示喜欢我的人数,点入口进列表', (tester) async {
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) => ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson()),
      'GET /discovery/candidates': (options) => ok([candidateJson(userId: 9)]),
      'GET /discovery/likes/count': (options) => ok({'count': 3}),
      'GET /discovery/visits/count': (options) => ok({'count': 0}),
      'GET /discovery/likes': (options) => ok(pageJson([
            likeReceivedJson(userId: 10, nickname: '小刚'),
          ])),
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await tester.pumpAndSettle();

    expect(find.text('3'), findsOneWidget);
    // 2026-12-23:计数气泡在 48 高的入口行里不许被撑成竖长条。
    final badge = find.descendant(
      of: find.byKey(const Key('discovery.likes')),
      matching: find.byType(EmberBadge),
    );
    expect(tester.getSize(badge).height, 18);
    expect(tester.getSize(badge).width, lessThan(tokens.sizeTouchApp));

    // Semantics:入口读作「喜欢我的人，3 人」(计数不只在角标里,§8.4)
    final handle = tester.ensureSemantics();
    expect(
      tester
          .widget<Semantics>(
            find.descendant(
              of: find.byKey(const Key('discovery.likes')),
              matching: find.byType(Semantics),
            ).first,
          )
          .properties
          .label,
      '喜欢我的人，3 人',
    );
    handle.dispose();

    await tester.tap(find.byKey(const Key('discovery.likes')));
    await tester.pumpAndSettle();

    expect(find.text('喜欢我的人'), findsWidgets);
    expect(find.text('小刚'), findsOneWidget);
  });
  testWidgets('发现页显示访客数,点入口进访客列表', (tester) async {
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) => ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson()),
      'GET /discovery/candidates': (options) => ok([candidateJson(userId: 9)]),
      'GET /discovery/likes/count': (options) => ok({'count': 0}),
      'GET /discovery/visits/count': (options) => ok({'count': 4}),
      'GET /discovery/visits': (options) => ok(pageJson([
            visitJson(userId: 10, nickname: '小刚'),
          ])),
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('discovery.visits')), findsOneWidget);
    expect(find.text('4'), findsOneWidget);

    await tester.tap(find.byKey(const Key('discovery.visits')));
    await tester.pumpAndSettle();

    expect(find.text('谁看过我'), findsWidgets);
    expect(find.text('小刚'), findsOneWidget);
  });

  testWidgets('筛选与「喜欢我的人 / 谁看过我」同一行齐平,水平位置不变', (tester) async {
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) => ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson()),
      'GET /discovery/candidates': (options) => ok([candidateJson(userId: 9)]),
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await tester.pumpAndSettle();

    final filter = tester.getRect(find.byKey(const Key('discovery.filter')));
    final likes = tester.getRect(find.byKey(const Key('discovery.likes')));
    final visits = tester.getRect(find.byKey(const Key('discovery.visits')));

    // 三个入口同一行:垂直中心一致(都是 48 热区,交叉轴居中)
    expect(filter.center.dy, moreOrLessEquals(likes.center.dy, epsilon: 0.5));
    expect(filter.center.dy, moreOrLessEquals(visits.center.dy, epsilon: 0.5));
    // 水平位置不变:筛选仍贴页内边距,两个入口仍靠右
    expect(filter.left, moreOrLessEquals(tokens.space20, epsilon: 0.5));
    expect(visits.right, moreOrLessEquals(800 - tokens.space20, epsilon: 0.5));
  });
}
