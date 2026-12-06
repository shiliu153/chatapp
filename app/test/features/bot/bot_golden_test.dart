import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:chatapp_app/core/providers.dart';
import 'package:chatapp_app/core/theme/app_theme.dart';
import 'package:chatapp_app/features/bot/memories_page.dart';
import 'package:chatapp_app/features/bot/widgets/bot_entry_card.dart';

import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

/// 感情 bot P2 的 golden(页面规范 §7:卡片三态 + 记忆页空态与有数据)。
///
/// | 场景 | 张数 | 覆盖 |
/// |---|---|---|
/// | 发现页 bot 卡片 | 6 | 明 / 暗 × 未绑定 / 已绑定 / 离线 |
/// | 记忆页 | 4 | 明 / 暗 × 空态 / 有数据 |
///
/// 为什么是**整块 golden**(而不是模拟器截图):这里比的是取值 —— 卡片
/// `surface.card` + `radius.lg` + 内边距 16 + 高 76、头像 56、在线点
/// `status.success` 11 与离线的 `text.tertiary` 小圆点、文字按钮 `brand.default`
/// 与禁用态 `text.tertiary`;记忆页的类型 chip、正文 15、时间 13 `text.tertiary`、
/// 危险文字按钮 `status.danger`。设备字体、真机手势与键盘属于**模拟器手测**
/// (PR 正文「等待模拟器验收」那一段)。
///
/// 重新生成:`cd app && flutter test --update-goldens test/features/bot/bot_golden_test.dart`
/// (只在**确认视觉改动就是想要的**之后跑,并人工看一眼 diff 图。)
void main() {
  /// 固定视口 + 关掉动效(在线点呼吸、骨架循环都会让截图撞上中间帧)+ 真 provider。
  Future<void> pumpBot(
    WidgetTester tester,
    Widget page,
    Map<String, dynamic> routes, {
    required Brightness brightness,
    required Size size,
  }) async {
    tester.view.physicalSize = size;
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    SharedPreferences.setMockInitialValues({});
    final adapter = ScriptedAdapter({
      for (final entry in routes.entries)
        entry.key: (options) => ok(entry.value as Object),
    });
    final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))
      ..httpClientAdapter = adapter;
    final container = ProviderContainer(overrides: [
      baseDioProvider.overrideWithValue(dio),
      refreshDioProvider.overrideWithValue(dio),
    ]);
    addTearDown(container.dispose);
    await tester.pumpWidget(UncontrolledProviderScope(
      container: container,
      child: MaterialApp(
        theme: buildAppTheme(brightness: brightness),
        themeAnimationDuration: Duration.zero,
        home: MediaQuery(
          data: MediaQueryData(size: size, disableAnimations: true),
          child: page,
        ),
      ),
    ));
    await tester.pumpAndSettle();
  }

  for (final brightness in Brightness.values) {
    final mode = brightness == Brightness.light ? 'light' : 'dark';

    testWidgets('bot 卡片 golden · $mode · 未绑定', (tester) async {
      await pumpBot(
        tester,
        const Scaffold(
          body: Padding(padding: EdgeInsets.all(20), child: BotEntryCard()),
        ),
        {'GET /bots/recommended': botRecommendedJson(preview: botPreviewJson())},
        brightness: brightness,
        size: const Size(390, 140),
      );
      await expectLater(
        find.byKey(const Key('bot.card')),
        matchesGoldenFile('goldens/bot_card_${mode}_unbound.png'),
      );
    });

    testWidgets('bot 卡片 golden · $mode · 已绑定', (tester) async {
      await pumpBot(
        tester,
        const Scaffold(
          body: Padding(padding: EdgeInsets.all(20), child: BotEntryCard()),
        ),
        {
          'GET /bots/recommended':
              botRecommendedJson(instance: botInstanceJson(userId: 37)),
          'GET /bots/status': {
            'bound': true,
            'online': true,
            'reply_pending': false,
            'session_id': 9,
          },
        },
        brightness: brightness,
        size: const Size(390, 140),
      );
      await expectLater(
        find.byKey(const Key('bot.card')),
        matchesGoldenFile('goldens/bot_card_${mode}_bound.png'),
      );
    });

    testWidgets('bot 卡片 golden · $mode · 离线', (tester) async {
      await pumpBot(
        tester,
        const Scaffold(
          body: Padding(padding: EdgeInsets.all(20), child: BotEntryCard()),
        ),
        {
          'GET /bots/recommended':
              botRecommendedJson(preview: botPreviewJson(online: false)),
        },
        brightness: brightness,
        size: const Size(390, 140),
      );
      await expectLater(
        find.byKey(const Key('bot.card')),
        matchesGoldenFile('goldens/bot_card_${mode}_offline.png'),
      );
    });

    testWidgets('记忆页 golden · $mode · 空态', (tester) async {
      await pumpBot(
        tester,
        const BotMemoriesPage(),
        {
          'GET /bots/memories': botMemoriesJson(),
          // 开关真值(#596):首屏要它,不铺会落到错误态
          'GET /bots/binding': {
            'memory_enabled': true,
            'proactive_enabled': true,
            'status': 'active',
          },
        },
        brightness: brightness,
        size: const Size(390, 844),
      );
      await expectLater(
        find.byType(BotMemoriesPage),
        matchesGoldenFile('goldens/memories_${mode}_empty.png'),
      );
    });

    testWidgets('记忆页 golden · $mode · 有数据', (tester) async {
      await pumpBot(
        tester,
        const BotMemoriesPage(),
        {
          'GET /bots/memories': botMemoriesJson(items: [
            botMemoryJson(
              id: 'a',
              kind: 'fact',
              content: '她叫林夏,在杭州做设计',
            ),
            botMemoryJson(
              id: 'b',
              kind: 'boundary',
              content: '别问家里的事',
            ),
          ]),
          'GET /bots/binding': {
            'memory_enabled': true,
            'proactive_enabled': true,
            'status': 'active',
          },
        },
        brightness: brightness,
        size: const Size(390, 844),
      );
      await expectLater(
        find.byType(BotMemoriesPage),
        matchesGoldenFile('goldens/memories_${mode}_data.png'),
      );
    });
  }
}
