import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/features/bot/widgets/bot_entry_card.dart';

import '../../support/harness.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

/// 发现页 top bot 卡片的三态与交互(页面规范 §3)。
///
/// 这里走整 App(真 provider + 假网络 + 假 IM),因为卡片的每一格交互都要跨页:
/// 绑定 → 进会话、「换一个」→ 重新拉推荐、503 → 留在原页。

const _loggedIn = {'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 7};

void main() {
  testWidgets('未绑定 → 卡片显示名字与一句话;点「开始聊天」绑进会话', (tester) async {
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) =>
          ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson()),
      'GET /discovery/candidates': (options) => ok([candidateJson(userId: 9)]),
      'GET /bots/recommended': (options) => ok(
        botRecommendedJson(
          preview: botPreviewJson(name: '林夏', tagline: '一个愿意听你说话的树洞'),
        ),
      ),
      'POST /bots/bind': (options) => ok({
        'bound': true,
        'user_id': 37,
        'name': '林夏',
        'city': '绍兴',
        'occupation': '绘本作者',
        'avatar_url': '',
        'session_id': 9,
      }),
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    // 卡片里有在线点呼吸(循环动画),不能 pumpAndSettle
    await pumpFrames(tester);

    expect(find.byKey(const Key('bot.card')), findsOneWidget);
    expect(find.text('林夏'), findsOneWidget);
    expect(find.text('一个愿意听你说话的树洞'), findsOneWidget);
    expect(find.text('开始聊天'), findsOneWidget);

    await tester.tap(find.byKey(const Key('bot.card.action')));
    await pumpFrames(tester);

    final bind = adapter.log.lastWhere((item) => item.method == 'POST');
    expect(bind.path, '/bots/bind');
    expect(bind.data, {'persona_slug': 'xiaoman'});
    // 绑定成功即进会话:聊天页顶栏的返回键在
    expect(find.byKey(const Key('chat.back')), findsOneWidget);
  });

  testWidgets('已绑定 → 「继续聊」直接进会话,不发绑定请求', (tester) async {
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) =>
          ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson()),
      'GET /discovery/candidates': (options) => ok([candidateJson(userId: 9)]),
      'GET /bots/recommended': (options) => ok(
        botRecommendedJson(instance: botInstanceJson(userId: 37, name: '林夏')),
      ),
      'GET /bots/status': (options) => ok({
        'bound': true,
        'online': true,
        'reply_pending': false,
        'session_id': 9,
      }),
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await pumpFrames(tester);

    // 已绑定态的第二行换成「继续你们的话题」
    expect(find.text('继续你们的话题'), findsOneWidget);
    expect(find.text('继续聊'), findsOneWidget);

    await tester.tap(find.byKey(const Key('bot.card.action')));
    await pumpFrames(tester);

    expect(find.byKey(const Key('chat.back')), findsOneWidget);
    expect(adapter.log.where((item) => item.path == '/bots/bind'), isEmpty);
  });

  testWidgets('离线 → 按钮写「Ta 现在不在」且点了什么也不发', (tester) async {
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) =>
          ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson()),
      'GET /discovery/candidates': (options) => ok([candidateJson(userId: 9)]),
      'GET /bots/recommended': (options) =>
          ok(botRecommendedJson(preview: botPreviewJson(online: false))),
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await pumpFrames(tester);

    // 颜色不是唯一线索:按钮文案本身就要写成「Ta 现在不在」(§3.4)
    expect(find.text('Ta 现在不在'), findsOneWidget);
    expect(find.text('开始聊天'), findsNothing);

    await tester.tap(find.text('Ta 现在不在'), warnIfMissed: false);
    await pumpFrames(tester);

    expect(adapter.log.where((item) => item.path == '/bots/bind'), isEmpty);
  });

  testWidgets('「换一个」把看过的原型累积进 skip,且不建绑定', (tester) async {
    final skips = <String>[];
    var shuffles = 0;
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) =>
          ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson()),
      'GET /discovery/candidates': (options) => ok([candidateJson(userId: 9)]),
      'GET /bots/recommended': (options) {
        final skip = options.queryParameters['skip'] as String?;
        skips.add(skip ?? '');
        shuffles += 1;
        // 每次换一个给一个新原型,名字跟着变,便于断言「原位替换」
        return ok(
          botRecommendedJson(
            preview: botPreviewJson(
              personaSlug: 'slug$shuffles',
              name: shuffles == 1 ? '林夏' : '周野',
            ),
          ),
        );
      },
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await pumpFrames(tester);

    expect(find.text('林夏'), findsOneWidget);

    await tester.tap(find.byKey(const Key('bot.card.shuffle')));
    await pumpFrames(tester);
    expect(find.text('周野'), findsOneWidget);

    await tester.tap(find.byKey(const Key('bot.card.shuffle')));
    await pumpFrames(tester);

    // 第一次不带 skip,之后把上一个原型带上(skip 只增不减)
    expect(skips.first, isEmpty);
    expect(skips[1], 'slug1');
    expect(skips[2], 'slug1,slug2');
    // 换一个只换推荐,不建绑定
    expect(adapter.log.where((item) => item.path == '/bots/bind'), isEmpty);
  });

  testWidgets('绑定 503 → 只弹 Toast,卡片保持原样', (tester) async {
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) =>
          ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson()),
      'GET /discovery/candidates': (options) => ok([candidateJson(userId: 9)]),
      'GET /bots/recommended': (options) =>
          ok(botRecommendedJson(preview: botPreviewJson())),
      'POST /bots/bind': (options) => jsonError(503, 'IM 服务不可用'),
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await pumpFrames(tester);

    await tester.tap(find.byKey(const Key('bot.card.action')));
    await pumpFrames(tester);

    expect(find.text('Ta 现在有点忙，稍后再试'), findsOneWidget);
    // 卡片还在,发现页主体照常
    expect(find.byKey(const Key('bot.card')), findsOneWidget);
    expect(find.byKey(const Key('chat.back')), findsNothing);

    await drainToast(tester);
  });

  testWidgets('40303(原型没种)→ 整行不渲染,也不显示错误条', (tester) async {
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) =>
          ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson()),
      'GET /discovery/candidates': (options) => ok([candidateJson(userId: 9)]),
      'GET /bots/recommended': (options) =>
          jsonErrorWithHeaders(403, code: 40303, message: '还没有可推荐的人'),
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await pumpFrames(tester);

    expect(find.byKey(const Key('bot.card')), findsNothing);
    expect(find.byKey(const Key('bot.card.error')), findsNothing);
    expect(find.byKey(const Key('bot.card.skeleton')), findsNothing);
    // 发现页主体照常(候选卡还在)
    expect(find.text('小红,25'), findsOneWidget);
  });

  testWidgets('其他错误 → 只在卡片位置显示错误与「重试」', (tester) async {
    var calls = 0;
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) =>
          ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson()),
      'GET /discovery/candidates': (options) => ok([candidateJson(userId: 9)]),
      'GET /bots/recommended': (options) {
        calls += 1;
        return calls == 1
            ? jsonError(500, '服务器开小差了')
            : ok(botRecommendedJson(preview: botPreviewJson()));
      },
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await pumpFrames(tester);

    expect(find.byKey(const Key('bot.card.error')), findsOneWidget);
    expect(find.textContaining('服务器开小差了'), findsOneWidget);

    await tester.tap(find.text('重试'));
    await pumpFrames(tester);

    expect(find.byKey(const Key('bot.card.error')), findsNothing);
    expect(find.byKey(const Key('bot.card')), findsOneWidget);
  });

  testWidgets('卡片高度是规范给的 76(整宽一行)', (tester) async {
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) =>
          ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson()),
      'GET /discovery/candidates': (options) => ok([candidateJson(userId: 9)]),
      'GET /bots/recommended': (options) =>
          ok(botRecommendedJson(preview: botPreviewJson())),
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await pumpFrames(tester);

    expect(
      tester.getSize(find.byKey(const Key('bot.card'))).height,
      BotEntryCard.cardHeight,
    );
  });
}
