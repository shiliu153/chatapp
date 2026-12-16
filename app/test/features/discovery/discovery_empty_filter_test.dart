import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/core/ui/ember_ui.dart';
import 'package:chatapp_app/features/discovery/models.dart';
import 'package:chatapp_app/features/profile/models.dart';
import 'package:chatapp_app/features/shell/ember_nav_bar.dart';
import 'package:chatapp_app/features/shell/shell_tab.dart';

import '../../support/harness.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

/// 遇见页空态(2026-12-16,#868):有临时筛选时展示临时条件并给调整 / 恢复入口;
/// 没有临时筛选时保留「刷新」+「去回声看看」;划完最后一张仍可撤销。
///
/// 口径对照 Web #844:
/// - 有筛选:标题「这个范围里暂时没人」,说明「本次筛选 · 年龄 · 城市 · 标签」;
/// - 无筛选:标题「附近的卡都滑完了」,按钮「刷新」+「去回声看看」;
/// - 「恢复我的偏好」把临时筛选清回 [DiscoveryFilter.none],后续请求省略 `city`
///   (省略 = 沿用长期偏好),不写回长期偏好。
const _loggedIn = {'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 7};

/// 长期偏好:22–30 岁、杭州。筛选用例从这里出发,验证「缺的一端用偏好补齐」。
const _preference = {
  'target_gender': 'female',
  'age_min': 22,
  'age_max': 30,
  'city': '杭州',
};

ScriptedAdapter _adapter({
  Map<String, dynamic>? preference,
  required Responder candidates,
}) =>
    ScriptedAdapter({
      'POST /auth/token/refresh': (options) => ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson(preference: preference)),
      'GET /users/tags': (options) => ok([tagJson(1, '运动'), tagJson(2, '音乐')]),
      'GET /discovery/candidates': candidates,
      'GET /discovery/daily': (options) => ok(dailyJson()),
      'POST /discovery/swipe': (options) => ok({'matched': false}),
    });

List<RequestOptions> _candidateRequests(ScriptedAdapter adapter) => adapter.log
    .where((options) => options.path == '/discovery/candidates')
    .toList();

Future<void> _openSheet(WidgetTester tester) async {
  await tester.tap(find.byKey(const Key('discovery.filter')));
  await tester.pumpAndSettle();
}

void main() {
  group('discoveryFilterSummary(对照 Web #844 口径)', () {
    const preference = Preference(ageMin: 22, ageMax: 35, city: '杭州');
    const tags = [Tag(id: 1, name: '运动'), Tag(id: 2, name: '音乐')];

    test('年龄缺的一端用长期偏好补齐,城市去空白,标签用「 或 」连接', () {
      expect(
        discoveryFilterSummary(
          const DiscoveryFilter(ageMin: 28, city: ' 杭州 ', tagIds: [1]),
          preference: preference,
          tags: tags,
        ),
        '28–35 岁 · 杭州 · 运动',
      );
      expect(
        discoveryFilterSummary(const DiscoveryFilter(ageMax: 40),
            preference: preference, tags: tags),
        '22–40 岁',
      );
      expect(
        discoveryFilterSummary(const DiscoveryFilter(tagIds: [1, 2]),
            preference: preference, tags: tags),
        '运动 或 音乐',
      );
    });

    test('取不到全部标签名字时退成「N 个兴趣标签」;空筛选摘要为空', () {
      expect(
        discoveryFilterSummary(const DiscoveryFilter(tagIds: [1, 2]),
            preference: preference, tags: const [Tag(id: 1, name: '运动')]),
        '2 个兴趣标签',
      );
      expect(
        discoveryFilterSummary(DiscoveryFilter.none,
            preference: preference, tags: tags),
        isEmpty,
      );
    });
  });

  testWidgets('筛选空态展示本次临时条件,「调整筛选」打开既有面板', (tester) async {
    final adapter = _adapter(
      preference: _preference,
      candidates: (options) => ok(options.queryParameters.containsKey('city')
          ? <Map<String, dynamic>>[]
          : [candidateJson(userId: 9, nickname: '小红')]),
    );
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await tester.pumpAndSettle();
    expect(find.text('小红,25'), findsOneWidget);

    await _openSheet(tester);
    await tester.enterText(find.byKey(const Key('filter.city')), '上海');
    await tester.ensureVisible(find.text('运动'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('运动'));
    await tester.pumpAndSettle();
    // 只拖年龄上限:下限沿用偏好 22,摘要里应显示「22–<新上限> 岁」
    await tester.ensureVisible(find.byType(RangeSlider));
    await tester.pumpAndSettle();
    final slider = tester.getRect(find.byType(RangeSlider));
    await tester.dragFrom(
        Offset(slider.right - 24, slider.center.dy), const Offset(-60, 0));
    await tester.pumpAndSettle();
    final ageTitle = tester.widget<Text>(find.textContaining('年龄 ')).data!;
    final maxAge = int.parse(RegExp(r'– (\d+) 岁').firstMatch(ageTitle)!.group(1)!);
    expect(maxAge, isNot(30), reason: '拖过滑块后上限必须变过,否则年龄不会进临时筛选');

    await tester.tap(find.byKey(const Key('filter.apply')));
    await pumpFrames(tester);

    expect(find.text('这个范围里暂时没人'), findsOneWidget);
    expect(find.text('本次筛选 · 22–$maxAge 岁 · 上海 · 运动'), findsOneWidget);
    expect(find.byKey(const Key('discovery.adjustFilter')), findsOneWidget);
    expect(find.byKey(const Key('discovery.resetFilter')), findsOneWidget);
    // 有筛选时不显示无筛选那套入口
    expect(find.byKey(const Key('discovery.refresh')), findsNothing);
    expect(find.byKey(const Key('discovery.goSquare')), findsNothing);

    // 「调整筛选」= 既有面板,初始值就是当前临时筛选
    await tester.tap(find.byKey(const Key('discovery.adjustFilter')));
    await tester.pumpAndSettle();
    final city = tester.widget<TextField>(find.descendant(
        of: find.byKey(const Key('filter.city')),
        matching: find.byType(TextField)));
    expect(city.controller!.text, '上海');
    await tester.tapAt(const Offset(10, 100)); // 点遮罩关掉
    await tester.pumpAndSettle();
    expect(find.text('这个范围里暂时没人'), findsOneWidget);
  });

  testWidgets('长期偏好杭州 + 临时上海:点「恢复我的偏好」后请求不带 city,也不写回偏好',
      (tester) async {
    final adapter = _adapter(
      preference: _preference,
      candidates: (options) => ok(options.queryParameters['city'] == '上海'
          ? <Map<String, dynamic>>[]
          : [candidateJson(userId: 9, nickname: '小红')]),
    );
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await tester.pumpAndSettle();

    await _openSheet(tester);
    await tester.enterText(find.byKey(const Key('filter.city')), '上海');
    await tester.tap(find.byKey(const Key('filter.apply')));
    await pumpFrames(tester);
    expect(find.text('这个范围里暂时没人'), findsOneWidget);
    expect(find.text('本次筛选 · 上海'), findsOneWidget);

    final before = _candidateRequests(adapter).length;
    await tester.tap(find.byKey(const Key('discovery.resetFilter')));
    await pumpFrames(tester);

    final requests = _candidateRequests(adapter);
    expect(requests.length, greaterThan(before), reason: '恢复偏好后应重拉候选池');
    // 省略 city = 沿用长期偏好(不发空串,也不带临时城市)
    expect(requests.last.queryParameters, {'limit': 10});
    expect(requests.last.queryParameters.containsKey('city'), isFalse);
    expect(find.text('小红,25'), findsOneWidget);
    expect(tester.widget<EmberChip>(find.byKey(const Key('discovery.filter'))).selected,
        isFalse);
    // 全过程不写入长期偏好
    expect(adapter.log.where((options) => options.method == 'PATCH'), isEmpty);
  });

  testWidgets('无筛选空态有「刷新」+「去回声看看」,点去回声切到回声 tab', (tester) async {
    final adapter = _adapter(
      candidates: (options) => ok(<Map<String, dynamic>>[]),
    );
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await pumpFrames(tester);

    expect(find.text('附近的卡都滑完了'), findsOneWidget);
    expect(find.text('附近暂时没有新的人了'), findsNothing);
    expect(find.byKey(const Key('discovery.refresh')), findsOneWidget);
    expect(find.byKey(const Key('discovery.goSquare')), findsOneWidget);
    expect(find.byKey(const Key('discovery.adjustFilter')), findsNothing);
    expect(find.byKey(const Key('discovery.resetFilter')), findsNothing);

    final before = _candidateRequests(adapter).length;
    await tester.tap(find.byKey(const Key('discovery.refresh')));
    await pumpFrames(tester);
    expect(_candidateRequests(adapter).length, greaterThan(before));

    await tester.tap(find.byKey(const Key('discovery.goSquare')));
    await pumpFrames(tester);
    expect(tester.widget<EmberNavBar>(find.byType(EmberNavBar)).currentIndex,
        ShellTab.square);
  });

  testWidgets('刚划完最后一张 → 空态仍保留撤销入口,可点撤销把卡要回来', (tester) async {
    tester.view.physicalSize = const Size(411, 914);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);

    var calls = 0;
    final adapter = _adapter(candidates: (options) {
      calls += 1;
      return ok(calls == 1
          ? [candidateJson(userId: 9, nickname: '小红')]
          : <Map<String, dynamic>>[]);
    });
    adapter.routes['POST /discovery/swipe'] = (options) => ok({'matched': false});
    adapter.routes['POST /discovery/swipe/undo'] = (options) =>
        ok({'undone': true, 'target_user_id': 9});
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('discovery.like')));
    // 飞出弹簧 + 续拉往返;不推完 30 秒撤销窗口
    for (var i = 0; i < 24; i++) {
      await tester.pump(const Duration(milliseconds: 100));
    }

    expect(find.text('附近的卡都滑完了'), findsOneWidget);
    expect(find.byKey(const Key('discovery.undo')), findsOneWidget);
    // 空态不能把撤销钮盖住:它仍在底栏上方的可见区内
    final navTop = tester.getRect(find.byType(EmberNavBar)).top;
    final undoRect = tester.getRect(find.byKey(const Key('discovery.undo')));
    expect(undoRect.bottom, lessThanOrEqualTo(navTop));

    await tester.tap(find.byKey(const Key('discovery.undo')));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 100));
    expect(adapter.log.where((item) => item.path == '/discovery/swipe/undo'),
        hasLength(1));
    expect(
      find.descendant(
          of: find.byKey(const Key('deck.topCard')),
          matching: find.text('小红,25')),
      findsOneWidget,
    );
    await drainToast(tester);
  });

  testWidgets('矮屏(360×640 + 状态栏)上筛选空态的两个按钮都可点', (tester) async {
    final adapter = _adapter(
      preference: _preference,
      candidates: (options) => ok(options.queryParameters.containsKey('city')
          ? <Map<String, dynamic>>[]
          : [candidateJson(userId: 9, nickname: '小红')]),
    );
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await tester.pumpAndSettle();

    await _openSheet(tester);
    await tester.enterText(find.byKey(const Key('filter.city')), '上海');
    await tester.tap(find.byKey(const Key('filter.apply')));
    await pumpFrames(tester);
    expect(find.text('这个范围里暂时没人'), findsOneWidget);

    // 切到模拟器实测档:360×640 + 24dp 状态栏
    tester.view.physicalSize = const Size(360, 640);
    tester.view.devicePixelRatio = 1;
    tester.view.padding = const FakeViewPadding(top: 24);
    tester.view.viewPadding = const FakeViewPadding(top: 24);
    addTearDown(tester.view.reset);
    await pumpFrames(tester);

    final navTop = tester.getRect(find.byType(EmberNavBar)).top;
    for (final key in const [
      Key('discovery.adjustFilter'),
      Key('discovery.resetFilter'),
    ]) {
      final rect = tester.getRect(find.byKey(key));
      expect(rect.top, greaterThanOrEqualTo(0), reason: '$key 滚出视口顶部');
      expect(rect.bottom, lessThanOrEqualTo(navTop + 0.5),
          reason: '$key 被底栏压住:${rect.bottom} > $navTop');
    }

    // 「调整筛选」可点 → 打开既有面板
    await tester.tap(find.byKey(const Key('discovery.adjustFilter')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('filter.apply')), findsOneWidget);
    await tester.tapAt(const Offset(10, 100));
    await tester.pumpAndSettle();

    // 「恢复我的偏好」可点 → 重拉且不再带临时 city
    await tester.tap(find.byKey(const Key('discovery.resetFilter')));
    await pumpFrames(tester);
    expect(_candidateRequests(adapter).last.queryParameters, {'limit': 10});
    expect(tester.takeException(), isNull);
  });
}
