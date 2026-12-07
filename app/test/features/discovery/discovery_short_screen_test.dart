import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/core/theme/tokens.g.dart' as tokens;
import 'package:chatapp_app/features/discovery/discovery_page.dart';
import 'package:chatapp_app/features/discovery/widgets/swipe_deck.dart';
import 'package:chatapp_app/features/shell/ember_nav_bar.dart';

import '../../support/harness.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

/// 发现页的**版面预算**(#630):矮屏上三态(空 / 错 / 资料不全)的主按钮必须
/// 完整可见,还要和浮在页面上的底栏留出安全间距。
///
/// 为什么钉这四个用例:
/// 1. 360×640(issue 里的复现机)—「刷新」完整可见且与底栏有安全间距。改前实测
///    按钮落在 672–724,正文只到 566:整块滚出视口,视觉上就是被底栏压住。
/// 2. 360×600 — 只把按钮「往上挪几个 px」会把这单的坏点从 640 搬到 600;预算式改法
///    两档一起绿,所以两档都要钉。
/// 3. 411×914 — 正常屏视觉**不许变**:断布局参数(改前实测值),这是本单的自证。
/// 4. 360×640 **有卡**时卡组档预算没被抬走:本单该动的是三态,不该拿卡面分辨率去补空态。
const _loggedIn = {'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 7};

/// 空态场景的适配器:[deckCandidates] 为空 → 空态;[withDaily] 决定顶部是否有
/// 「今日精选」区块(那 200 高正是把空态挤下去的元凶)。
ScriptedAdapter _adapter({
  required List<Map<String, dynamic>> deckCandidates,
  required bool withDaily,
}) =>
    ScriptedAdapter({
      'POST /auth/token/refresh': (options) => ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson()),
      'GET /discovery/candidates': (options) => ok(deckCandidates),
      'GET /discovery/daily': (options) => ok(dailyJson(
            candidates: withDaily
                ? [candidateJson(userId: 20, nickname: '精选0', city: '杭州')]
                : const [],
          )),
    });

/// 把视口设为逻辑尺寸 [size](dpr = 1,断言的数字就是 dp)。
void _setViewport(WidgetTester tester, Size size) {
  tester.view.physicalSize = size;
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.reset);
}

/// 底栏(浮层胶囊)上沿:正文区域到此为止,内容压过它就是「被底栏压住」。
double _navTop(WidgetTester tester) =>
    tester.getRect(find.byType(EmberNavBar)).top;

/// 断言主按钮「完整可见 + 与底栏有安全间距」。
///
/// 安全间距取空态自身的下内边距口径(`tokens.space24`):底部胶囊浮在页面上,
/// 正文与它之间必须留出这段,否则视觉上仍然贴着。
void _expectPrimaryActionClear(WidgetTester tester, Key actionKey) {
  final button = tester.getRect(find.byKey(actionKey));
  final navTop = _navTop(tester);
  expect(button.bottom, lessThanOrEqualTo(navTop),
      reason: '主按钮底边 ${button.bottom} 已经越过底栏上沿 $navTop(被压住/滚出视口)');
  expect(navTop - button.bottom, greaterThanOrEqualTo(tokens.space24 - 0.5),
      reason: '主按钮与底栏的安全间距不足:实测 ${navTop - button.bottom}');
}

void main() {
  testWidgets('360×640 + 今日精选 + 无可滑候选 →「刷新」完整可见,不与底栏相撞',
      (tester) async {
    _setViewport(tester, const Size(360, 640));
    await pumpApp(tester, _adapter(deckCandidates: const [], withDaily: true),
        prefs: _loggedIn);
    await tester.pumpAndSettle();

    // 前提:确实是「今日精选 + 空态」这一格(精选在、空态文案在)
    expect(find.byKey(const Key('discovery.daily')), findsOneWidget);
    expect(find.text('附近暂时没有新的人了'), findsOneWidget);

    _expectPrimaryActionClear(tester, const Key('discovery.refresh'));
    expect(tester.takeException(), isNull);
  });

  testWidgets('360×600 + 今日精选 + 无可滑候选 →「刷新」同样完整可见(预算不是单点微调)',
      (tester) async {
    _setViewport(tester, const Size(360, 600));
    await pumpApp(tester, _adapter(deckCandidates: const [], withDaily: true),
        prefs: _loggedIn);
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('discovery.daily')), findsOneWidget);
    _expectPrimaryActionClear(tester, const Key('discovery.refresh'));
    expect(tester.takeException(), isNull);
  });

  testWidgets('411×914 空态布局参数与改前一致(正常屏视觉不许变)', (tester) async {
    _setViewport(tester, const Size(411, 914));
    await pumpApp(tester, _adapter(deckCandidates: const [], withDaily: true),
        prefs: _loggedIn);
    await tester.pumpAndSettle();

    // 下面四个数是**本单落地前**在同一份代码上实测的(未加预算时):顶部区块
    // 468 高、空态整列居中在 468–840、主按钮 723–775。预算只在「矮到放不下」时
    // 生效,所以正常屏必须一模一样。
    //
    // `IndexedStack` 会把四个 tab 都建出来,所以按 `DiscoveryPage` 收窄,别取到别人的滚动视图。
    final topBlock = tester.getRect(find
        .descendant(
          of: find.byType(DiscoveryPage),
          matching: find.byType(SingleChildScrollView),
        )
        .first);
    final button = tester.getRect(find.byKey(const Key('discovery.refresh')));
    expect(topBlock.top, moreOrLessEquals(0, epsilon: 0.5));
    expect(topBlock.bottom, moreOrLessEquals(468, epsilon: 0.5));
    expect(button.top, moreOrLessEquals(723, epsilon: 0.5));
    expect(button.bottom, moreOrLessEquals(775, epsilon: 0.5));
    // 正文高度 = 视口 - 底栏:840,空态区域从顶部区块下沿一直到底栏上沿
    expect(_navTop(tester), moreOrLessEquals(840, epsilon: 0.5));
  });

  testWidgets('360×640 有卡时卡组预算不变(顶部区块仍按卡组档限高)', (tester) async {
    _setViewport(tester, const Size(360, 640));
    await pumpApp(
        tester,
        _adapter(
          deckCandidates: [candidateJson(userId: 9, nickname: '小红')],
          withDaily: true,
        ),
        prefs: _loggedIn);
    await tester.pumpAndSettle();

    // 卡组档的预留 = 操作行 88 + space20,不因为本单而变高(否则卡面会被白白压扁)
    final deck = tester.getRect(find.byType(SwipeDeck));
    expect(deck.height, moreOrLessEquals(SwipeDeck.actionRowHeight + tokens.space20,
        epsilon: 0.5));
    expect(deck.bottom, moreOrLessEquals(_navTop(tester), epsilon: 0.5));
  });
}
