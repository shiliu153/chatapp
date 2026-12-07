import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/features/bot/memories_page.dart';

import '../../support/harness.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

/// 记忆管理页(页面规范 §4):列表 / 删一条 / 清空 / 开关 / 分页 / 空 / 错。
///
/// 走单页模式(`pumpPage`):真实 provider + 假网络,但不经 go_router ——
/// 这一页没有二级跳转,唯一的出页动作是顶栏返回。

const _id1 = '6f3d1c2e-8a4b-4c1d-9f70-2b1e5a7c9d10';
const _id2 = '0b1d2c3e-4f50-4a6b-8c7d-9e0f1a2b3c4d';

void main() {
  /// 铺一页记忆;`memories` 为 null 时返回 503。
  ///
  /// `GET /bots/binding` 是开关真值的来源(#596)—— 首屏必须铺,否则页面会落到
  /// 错误态;`memoryEnabled` 直接决定开关的初值。
  ScriptedAdapter adapterWith({
    Map<String, dynamic>? memories,
    Map<String, dynamic>? page2,
    bool memoryEnabled = true,
  }) =>
      ScriptedAdapter({
        'GET /bots/memories': (options) {
          final cursor = options.queryParameters['cursor'] as String?;
          if (cursor != null && page2 != null) return ok(page2);
          if (memories == null) return jsonError(503, '记忆存储暂时不可用');
          return ok(memories);
        },
        'GET /bots/binding': (options) => ok({
              'memory_enabled': memoryEnabled,
              'proactive_enabled': true,
              'status': 'active',
            }),
        'PATCH /bots/binding': (options) => ok(
            {'memory_enabled': (options.data as Map)['memory_enabled'], 'proactive_enabled': true}),
        for (final id in [_id1, _id2])
          'DELETE /bots/memories/$id': (options) => ok(<String, dynamic>{}, status: 204),
        'DELETE /bots/memories': (options) => ok(<String, dynamic>{}, status: 204),
      });

  Future<void> pumpMemories(WidgetTester tester, ScriptedAdapter adapter) async {
    await pumpPage(tester, adapter, const BotMemoriesPage());
    // 首屏骨架是循环动画,不能 pumpAndSettle
    await pumpFrames(tester);
  }

  testWidgets('列表:类型中文名 + 正文 + 相对时间 + 删除按钮', (tester) async {
    final adapter = adapterWith(memories: botMemoriesJson(items: [
      botMemoryJson(id: _id1, kind: 'fact', content: '她叫林夏,在杭州做设计'),
      botMemoryJson(id: _id2, kind: 'boundary', content: '别问家里的事'),
    ]));
    await pumpMemories(tester, adapter);

    expect(find.text('让 Ta 记住我'), findsOneWidget);
    expect(find.text('事实'), findsOneWidget);
    expect(find.text('边界'), findsOneWidget);
    expect(find.text('她叫林夏,在杭州做设计'), findsOneWidget);
    expect(find.text('别问家里的事'), findsOneWidget);
    // 相对时间(4 天前):不写死日期,跨年也不会变
    expect(find.text('4 天前'), findsNWidgets(2));
    expect(find.byKey(const Key('botMemories.row.delete.$_id1')), findsOneWidget);
  });

  testWidgets('删一条 → DELETE 单条路径,该行淡出消失', (tester) async {
    final adapter = adapterWith(memories: botMemoriesJson(items: [
      botMemoryJson(id: _id1, content: '她叫林夏,在杭州做设计'),
      botMemoryJson(id: _id2, content: '别问家里的事'),
    ]));
    await pumpMemories(tester, adapter);

    await tester.tap(find.byKey(const Key('botMemories.row.delete.$_id1')));
    await tester.pumpAndSettle();

    expect(adapter.log.where((item) => item.method == 'DELETE').single.path,
        '/bots/memories/$_id1');
    expect(find.text('她叫林夏,在杭州做设计'), findsNothing);
    expect(find.text('别问家里的事'), findsOneWidget);
  });

  testWidgets('清空:Dialog 确认后整列表切空态并 Toast「已清空」', (tester) async {
    final adapter = adapterWith(memories: botMemoriesJson(items: [
      botMemoryJson(id: _id1, content: '她叫林夏,在杭州做设计'),
      botMemoryJson(id: _id2, content: '别问家里的事'),
    ]));
    await pumpMemories(tester, adapter);

    await tester.tap(find.byKey(const Key('botMemories.clear')));
    await tester.pumpAndSettle();

    // 破坏性确认:文案带明确动词(§9.3)
    expect(find.text('清空全部记忆?'), findsOneWidget);

    await tester.tap(find.byKey(const Key('botMemories.clearConfirm')));
    await tester.pumpAndSettle();

    final clear = adapter.log.lastWhere((item) => item.method == 'DELETE');
    expect(clear.path, '/bots/memories');
    expect(find.text('还没有记住什么'), findsOneWidget);
    expect(find.text('已清空'), findsOneWidget);

    await drainToast(tester);
  });

  testWidgets('取消清空 → 不发请求,列表原样', (tester) async {
    final adapter = adapterWith(memories: botMemoriesJson(items: [
      botMemoryJson(id: _id1, content: '她叫林夏,在杭州做设计'),
    ]));
    await pumpMemories(tester, adapter);

    await tester.tap(find.byKey(const Key('botMemories.clear')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('取消'));
    await tester.pumpAndSettle();

    expect(adapter.log.where((item) => item.method == 'DELETE'), isEmpty);
    expect(find.text('她叫林夏,在杭州做设计'), findsOneWidget);
  });

  testWidgets('开关首屏取后端真值:memory_enabled=false → 开关就是关的', (tester) async {
    final adapter = adapterWith(
      memories: botMemoriesJson(items: [
        botMemoryJson(id: _id1, content: '她叫林夏,在杭州做设计'),
      ]),
      memoryEnabled: false,
    );
    await pumpMemories(tester, adapter);

    final toggle = tester.widget<Switch>(find.descendant(
      of: find.byKey(const Key('botMemories.memorySwitch')),
      matching: find.byType(Switch),
    ));
    expect(toggle.value, isFalse);

    // 从「关」切到「开」:请求体也证明初值不是本地假定的
    await tester.tap(find.byKey(const Key('botMemories.memorySwitch')));
    await tester.pumpAndSettle();

    expect(adapter.log.singleWhere((item) => item.method == 'PATCH').data,
        {'memory_enabled': true});
  });

  testWidgets('开关切换 → PATCH /bots/binding {memory_enabled},列表仍可见', (tester) async {
    final adapter = adapterWith(memories: botMemoriesJson(items: [
      botMemoryJson(id: _id1, content: '她叫林夏,在杭州做设计'),
    ]));
    await pumpMemories(tester, adapter);

    await tester.tap(find.byKey(const Key('botMemories.memorySwitch')));
    await tester.pumpAndSettle();

    final patch = adapter.log.singleWhere((item) => item.method == 'PATCH');
    expect(patch.path, '/bots/binding');
    expect(patch.data, {'memory_enabled': false});
    // 关掉记忆后已有记忆仍然可看(设计稿 §6.6)
    expect(find.text('她叫林夏,在杭州做设计'), findsOneWidget);
  });

  testWidgets('加载更多 → 带 cursor 拉第二页并追加', (tester) async {
    final adapter = adapterWith(
      memories: botMemoriesJson(
        items: [botMemoryJson(id: _id1, content: '她叫林夏,在杭州做设计')],
        nextCursor: 'c1',
      ),
      page2: botMemoriesJson(
        items: [botMemoryJson(id: _id2, content: '别问家里的事')],
      ),
    );
    await pumpMemories(tester, adapter);

    expect(find.byKey(const Key('botMemories.loadMore')), findsOneWidget);

    await tester.tap(find.byKey(const Key('botMemories.loadMore')));
    await tester.pumpAndSettle();

    expect(adapter.log.last.queryParameters['cursor'], 'c1');
    expect(find.text('别问家里的事'), findsOneWidget);
    // 没有下一页了:按钮收起
    expect(find.byKey(const Key('botMemories.loadMore')), findsNothing);
  });

  testWidgets('空态:插画 + 「还没有记住什么」,没有清空按钮', (tester) async {
    final adapter = adapterWith(memories: botMemoriesJson());
    await pumpMemories(tester, adapter);

    expect(find.byKey(const Key('botMemories.empty')), findsOneWidget);
    expect(find.text('还没有记住什么'), findsOneWidget);
    expect(find.byKey(const Key('botMemories.clear')), findsNothing);
    // 记忆关着也能看空态 → 开关行仍在
    expect(find.text('让 Ta 记住我'), findsOneWidget);
  });

  testWidgets('503 → 卡片内「记忆暂时读不到」+ 重试', (tester) async {
    var calls = 0;
    final adapter = adapterWith(memories: null);
    adapter.routes['GET /bots/memories'] = (options) {
      calls += 1;
      return calls == 1
          ? jsonError(503, '记忆存储暂时不可用')
          : ok(botMemoriesJson(items: [botMemoryJson(id: _id1, content: '她叫林夏')]));
    };
    await pumpMemories(tester, adapter);

    expect(find.byKey(const Key('botMemories.error')), findsOneWidget);
    expect(find.text('记忆暂时读不到'), findsOneWidget);

    await tester.tap(find.byKey(const Key('botMemories.retry')));
    await pumpFrames(tester);

    expect(find.text('她叫林夏'), findsOneWidget);
  });
}
