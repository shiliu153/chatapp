import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/core/theme/tokens.g.dart' as tokens;
import 'package:chatapp_app/features/bot/bot_repository.dart';
import 'package:chatapp_app/features/discovery/discovery_page.dart';
import 'package:chatapp_app/features/discovery/widgets/swipe_deck.dart';
import 'package:chatapp_app/features/shell/ember_nav_bar.dart';

import '../../support/harness.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

/// 发现页的**版面预算**(#630 + #632 评审):矮屏上 ①空 / 错 / 资料不全三态的主按钮必须
/// 完整可见、还要和浮在页面上的底栏留出安全间距;②顶部区块的限高**只落在块边界上**,
/// 不许把首屏块(标题 / bot 卡 / 两个入口 / 筛选)或今日精选裁成半截。
///
/// 为什么钉这六个用例:
/// 1. 360×640 + **24dp 状态栏**(= 模拟器上 1080×1920@480dpi 的真实正文高度)——
///    这就是 #632 被驳回的那一档:筛选被裁成 21px。断言筛选整块露出、今日精选不被裁、
///    「刷新」完整可见。
/// 2. 同一档去掉状态栏(正文 566)—— 主按钮完整可见,与底栏间距 ≥ `space24`。
/// 3. 360×600 —— 只把元素挪几个 px 会把这单的坏点从 640 搬到 600,所以矮一档也要钉。
/// 4. 411×914 —— 正常屏视觉**不许变**:断布局参数(改前实测值),这是本单的自证。
/// 5. 360×640 **有卡**时卡组档预算没被抬走:本单该动的是三态,不该拿卡面分辨率去补。
/// 6. bot 入口卡整行不渲染(40303)时首屏块矮一截,限高要跟着矮,否则今日精选会被裁半张。
const _loggedIn = {'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 7};

/// 空态场景的适配器:[deckCandidates] 为空 → 空态;[withDaily] 决定顶部是否有
/// 「今日精选」区块(那 ~200 高正是把空态挤下去的元凶)。
ScriptedAdapter _adapter({
  required List<Map<String, dynamic>> deckCandidates,
  required bool withDaily,
  bool botDisabled = false,
}) =>
    ScriptedAdapter({
      // 没铺 `/bots/recommended` 时卡片走错误态(高 76,与常态同高);
      // `botDisabled` 打开则回 403 + 40303 = **整行不渲染**,首屏块矮一截。
      if (botDisabled)
        'GET /bots/recommended': (options) => jsonErrorWithHeaders(403,
            code: botDisabledCode, message: '还没有可用的原型'),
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
///
/// [statusBar] 模拟系统状态栏:模拟器上正文是从状态栏下面开始的,少了这一截,
/// 矮屏用例会**假绿**(#632 就是这么漏过去的)。
void _setViewport(WidgetTester tester, Size size, {double statusBar = 0}) {
  tester.view.physicalSize = size;
  tester.view.devicePixelRatio = 1;
  tester.view.padding = FakeViewPadding(top: statusBar);
  tester.view.viewPadding = FakeViewPadding(top: statusBar);
  addTearDown(tester.view.reset);
}

/// 底栏(浮层胶囊)上沿:正文区域到此为止,内容压过它就是「被底栏压住」。
double _navTop(WidgetTester tester) =>
    tester.getRect(find.byType(EmberNavBar)).top;

/// 顶部区块(滚动的那个)的视口:它的下沿就是「限高」的裁切线。
Rect _topBlockViewport(WidgetTester tester) => tester.getRect(find
    .descendant(
      of: find.byType(DiscoveryPage),
      matching: find.byType(SingleChildScrollView),
    )
    .first);

/// 断言主按钮「完整可见 + 与底栏有安全间距」。
///
/// 安全间距的口径是空态自己的下内边距(`space24`);预算被顶到下限时(`space20` 以上)
/// 仍算安全 —— 20dp 是「不贴着」的实际下限。
void _expectPrimaryActionClear(WidgetTester tester, Key actionKey,
    {double minGap = tokens.space24}) {
  final button = tester.getRect(find.byKey(actionKey));
  final navTop = _navTop(tester);
  expect(button.bottom, lessThanOrEqualTo(navTop),
      reason: '主按钮底边 ${button.bottom} 已经越过底栏上沿 $navTop(被压住/滚出视口)');
  expect(navTop - button.bottom, greaterThanOrEqualTo(minGap - 0.5),
      reason: '主按钮与底栏的安全间距不足:实测 ${navTop - button.bottom}');
}

/// 断言顶部区块的限高**没有裁**在任何元素中间。
///
/// `getRect` 给的是布局矩形、不含裁剪,所以不能只断「高度 ≥ 某个值」——
/// 必须拿元素的边和**裁切线**(顶部区块视口的下沿)比。
void _expectNoClippedElement(WidgetTester tester) {
  final clip = _topBlockViewport(tester).bottom;

  // 筛选行:整块都在裁切线之上,而且高度是它的自然高度(§8.2 那个 48 的热区)
  final filter = tester.getRect(find.byKey(const Key('discovery.filter')));
  expect(filter.height, moreOrLessEquals(tokens.sizeTouchApp, epsilon: 0.5),
      reason: '筛选行的布局高度变了(期望 ${tokens.sizeTouchApp},实测 ${filter.height})');
  expect(filter.bottom, lessThanOrEqualTo(clip + 0.5),
      reason: '筛选行被顶部区块裁掉了:底边 ${filter.bottom} 越过裁切线 $clip');

  // 今日精选:要么整块在裁切线之上,要么整块在它下面 —— 不许只露一条小标题行
  final daily = find.byKey(const Key('discovery.daily'));
  if (daily.evaluate().isNotEmpty) {
    final rect = tester.getRect(daily);
    final whole = rect.bottom <= clip + 0.5;
    final below = rect.top >= clip - 0.5;
    expect(whole || below, isTrue,
        reason: '今日精选被裁成半截:${rect.top}–${rect.bottom},裁切线 $clip');
  }
}

void main() {
  testWidgets('360×640 + 24dp 状态栏(模拟器实测档)→ 筛选整块露出 +「刷新」完整可见',
      (tester) async {
    _setViewport(tester, const Size(360, 640), statusBar: 24);
    await pumpApp(tester, _adapter(deckCandidates: const [], withDaily: true),
        prefs: _loggedIn);
    await tester.pumpAndSettle();

    // 前提:确实是「今日精选 + 空态」这一格
    expect(find.byKey(const Key('discovery.daily')), findsOneWidget);
    expect(find.text('附近的卡都滑完了'), findsOneWidget);

    _expectNoClippedElement(tester);
    _expectPrimaryActionClear(tester, const Key('discovery.refresh'),
        minGap: tokens.space20);
    // 无筛选空态的第二主操作(去回声看看)与「刷新」同一行,同样必须整块可见
    _expectPrimaryActionClear(tester, const Key('discovery.goSquare'),
        minGap: tokens.space20);
    expect(tester.takeException(), isNull);
  });

  testWidgets('360×640(无状态栏)→ 筛选整块露出 +「刷新」完整可见,间距 24dp',
      (tester) async {
    _setViewport(tester, const Size(360, 640));
    await pumpApp(tester, _adapter(deckCandidates: const [], withDaily: true),
        prefs: _loggedIn);
    await tester.pumpAndSettle();

    _expectNoClippedElement(tester);
    _expectPrimaryActionClear(tester, const Key('discovery.refresh'));
    _expectPrimaryActionClear(tester, const Key('discovery.goSquare'));
    expect(tester.takeException(), isNull);
  });

  testWidgets('360×600 + 24dp 状态栏(正文只有 502dp)→ 一个元素都不许裁,主按钮仍完整',
      (tester) async {
    // 这一档是「物理上放不下」的极端:首屏块 269 + 紧凑三态 250 = 519 > 502,那条
    // 17dp 的缺口只能由三态自己滚掉自己的内边距来填 —— 但**筛选不许裁、主按钮不许裁**,
    // 安全间距也就只剩 ~7dp。这是本单明确选定的那一害(见 `_CenteredScrollable` 注释)。
    _setViewport(tester, const Size(360, 600), statusBar: 24);
    await pumpApp(tester, _adapter(deckCandidates: const [], withDaily: true),
        prefs: _loggedIn);
    await tester.pumpAndSettle();

    _expectNoClippedElement(tester);
    _expectPrimaryActionClear(tester, const Key('discovery.refresh'),
        minGap: tokens.space4);
    _expectPrimaryActionClear(tester, const Key('discovery.goSquare'),
        minGap: tokens.space4);
    expect(tester.takeException(), isNull);
  });

  testWidgets('360×640 + 24dp 状态栏 + bot 入口卡整行不渲染(40303)→ 今日精选仍不许被裁',
      (tester) async {
    // 首屏块会因为少了 bot 卡那一行而矮 88dp,限高必须跟着矮 —— 否则今日精选会被裁半张卡。
    _setViewport(tester, const Size(360, 640), statusBar: 24);
    await pumpApp(
        tester,
        _adapter(
          deckCandidates: const [],
          withDaily: true,
          botDisabled: true,
        ),
        prefs: _loggedIn);
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('bot.card')), findsNothing);
    expect(find.byKey(const Key('bot.card.error')), findsNothing);
    _expectNoClippedElement(tester);
    _expectPrimaryActionClear(tester, const Key('discovery.refresh'),
        minGap: tokens.space20);
    _expectPrimaryActionClear(tester, const Key('discovery.goSquare'),
        minGap: tokens.space20);
  });

  testWidgets('411×914 空态布局参数与改前一致(正常屏视觉不许变)', (tester) async {
    _setViewport(tester, const Size(411, 914));
    await pumpApp(tester, _adapter(deckCandidates: const [], withDaily: true),
        prefs: _loggedIn);
    await tester.pumpAndSettle();

    // 下面四个数是在同一份代码上实测的:顶部区块 468 高、空态整列居中在 468–840、
    // 主按钮 725–773(2026-12-18 按钮收紧:可视 44 / 热区 48,原 52 → 723–775)。
    // 预算只在「矮到放不下」时生效,所以正常屏必须与当前几何一致。
    //
    // `IndexedStack` 会把四个 tab 都建出来,所以按 `DiscoveryPage` 收窄,别取到别人的滚动视图。
    final topBlock = _topBlockViewport(tester);
    final button = tester.getRect(find.byKey(const Key('discovery.refresh')));
    final secondary = tester.getRect(find.byKey(const Key('discovery.goSquare')));
    expect(topBlock.top, moreOrLessEquals(0, epsilon: 0.5));
    expect(topBlock.bottom, moreOrLessEquals(468, epsilon: 0.5));
    expect(button.top, moreOrLessEquals(725, epsilon: 0.5));
    expect(button.bottom, moreOrLessEquals(773, epsilon: 0.5));
    // 两个操作同一行:第二按钮的上下沿与主按钮一致,不额外占高
    expect(secondary.top, moreOrLessEquals(725, epsilon: 0.5));
    expect(secondary.bottom, moreOrLessEquals(773, epsilon: 0.5));
    // 正文高度 = 视口 - 底栏:840,空态区域从顶部区块下沿一直到底栏上沿
    expect(_navTop(tester), moreOrLessEquals(840, epsilon: 0.5));
  });

  testWidgets('360×640 有卡:顶部区块只留首屏块,卡面不再被压到 0', (tester) async {
    _setViewport(tester, const Size(360, 640));
    await pumpApp(
        tester,
        _adapter(
          deckCandidates: [candidateJson(userId: 9, nickname: '小红')],
          withDaily: true,
        ),
        prefs: _loggedIn);
    await tester.pumpAndSettle();

    // 2026-12-22 主人走查:卡组档也按卡面下限(SwipeDeck.minCardHeight)反推
    // 顶部区块的上限 —— 这里放不下「首屏块 + 今日精选」,顶部区块只留首屏块(269),
    // 卡组拿回视口剩下的部分(566 − 269 = 297),卡面 = 297 − 88 − 20 − 8 ≈ 181
    // (改前是 0)。
    final topBlock = _topBlockViewport(tester);
    expect(topBlock.bottom, moreOrLessEquals(269, epsilon: 1));
    final deck = tester.getRect(find.byType(SwipeDeck));
    expect(deck.bottom, moreOrLessEquals(_navTop(tester), epsilon: 0.5));
    expect(deck.height, moreOrLessEquals(_navTop(tester) - topBlock.bottom, epsilon: 0.5));
    final card = tester.getRect(find.byKey(const Key('deck.topCard')));
    expect(card.height, greaterThan(150),
        reason: '卡面被压扁:实测 ${card.height}');
    expect(tester.takeException(), isNull);
  });

  testWidgets('411×914 + 24dp 状态栏 有卡:卡面 ≥ minCardHeight,今日精选整块在折叠线以下',
      (tester) async {
    _setViewport(tester, const Size(411, 914), statusBar: 24);
    await pumpApp(
        tester,
        _adapter(
          deckCandidates: [candidateJson(userId: 9, nickname: '小红')],
          withDaily: true,
        ),
        prefs: _loggedIn);
    await tester.pumpAndSettle();

    // 主人走查的那一档:改前卡面 ~196dp(照片被裁成一条)。现在顶部区块只留首屏块,
    // 卡组拿走剩下的 ~547,卡面 ≈ 431。
    final card = tester.getRect(find.byKey(const Key('deck.topCard')));
    expect(card.height, greaterThanOrEqualTo(SwipeDeck.minCardHeight - 0.5),
        reason: '卡面低于下限:实测 ${card.height}');
    // 今日精选整块在裁切线以下(往下滚顶部区块才能看到),不许只露半截
    final clip = _topBlockViewport(tester).bottom;
    final daily = tester.getRect(find.byKey(const Key('discovery.daily')));
    expect(daily.top, greaterThanOrEqualTo(clip - 0.5),
        reason: '今日精选被裁成半截:${daily.top}–${daily.bottom},裁切线 $clip');
    expect(tester.takeException(), isNull);
  });
}
