import 'dart:ui' show Tristate;

import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter/semantics.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_riverpod/misc.dart' show Override;
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:phosphor_glyphs/phosphor_glyphs.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:chatapp_app/core/providers.dart';
import 'package:chatapp_app/core/theme/app_theme.dart';
import 'package:chatapp_app/core/ui/ember_ui.dart';
import 'package:chatapp_app/features/auth/session.dart';
import 'package:chatapp_app/features/bot/bot_card_controller.dart';
import 'package:chatapp_app/features/chat/chat_page.dart';
import 'package:chatapp_app/features/presence/presence_controller.dart';
import 'package:chatapp_app/im/im_client.dart';
import 'package:chatapp_app/im/im_manager.dart';

import '../../support/fake_im_client.dart';
import '../../support/harness.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

/// bot 回复的点赞点踩入口(issue #626;Web 半边 #619 的 App 版)。
///
/// 逐条对上 issue 的验收口径(与 `web/tests/component/bot-feedback.spec.ts` 一一对应):
/// - **bot 会话才有**:真人会话一个评价钮都不渲染,而且**连 `/bots/turns` 都不请求**;
/// - **拿不到 turn_id 就不显示**:映射(`bot_msg_id → 轮次`)里没有那条消息就没有入口,绝不猜;
/// - **已评价要有选中态**:首屏来自服务端 `rating`,读屏能念出「已选」(颜色不是唯一线索);
/// - **同一轮再点一次是更新**:后端覆盖语义,再发一次同样的 `turn_id`、只改 `rating`;
/// - **失败必须可见**:`422` / `404` / 5xx 各有话说;**拉轮次失败则静默降级**
///   (评价是锦上添花,不能因为拉不到映射就让聊天页报错)。
///
/// 这里走完整的 provider 链(真 `botBindingProvider` → 真 `botTurnsProvider` + 假网络),
/// 而不是像 `bot_chat_test` 那样 override 绑定态 —— 本单要验的正是「绑定态 → 映射 → 入口」
/// 这条链,包括换绑后映射作废。
///
/// IM 已登录态:裸 await 走 dio 登录会在假时钟下死锁,登录流程另有测试。
class _LoggedInImManager extends ImManager {
  @override
  ImStatus build() => const ImLoggedIn('u3');
}

/// 会话已登录(matches 缓存依赖它才会去拉数据)。
class _LoggedInSession extends SessionController {
  @override
  SessionState build() => const SessionLoggedIn();
}

/// bot 的账号 id(= 会话对端 `u37`)。
const _botUserId = 37;

/// bot 那条回复的 imserver 消息 id(数字形态;`ChatMessage.msgId` 是它的字符串形态)。
const _botMsgId = 900124;

/// 造一条 bot 回复。
ChatMessage botReply({
  String msgId = '$_botMsgId',
  bool isSelf = false,
  bool isPending = false,
  bool isFailed = false,
  bool isRevoked = false,
  ChatMessageKind kind = ChatMessageKind.text,
}) => ChatMessage(
  msgId: msgId,
  peerId: 'u$_botUserId',
  isSelf: isSelf,
  timestamp: 1_700_000_000_000,
  kind: kind,
  text: '我在呢,今天想聊点什么?',
  isPending: isPending,
  isFailed: isFailed,
  isRevoked: isRevoked,
);

/// 造一条轮次映射项(默认就是 [botReply] 那一条)。
Map<String, dynamic> turnJson({
  int turnId = 12,
  int botMsgId = _botMsgId,
  String? rating,
}) => {
  'turn_id': turnId,
  'bot_msg_id': botMsgId,
  'rating': rating,
  'status': 'sent',
};

void main() {
  late ScriptedAdapter adapter;
  late FakeImClient fake;

  /// 捕获到的评价请求体(按发送顺序)。
  late List<Map<String, dynamic>> sent;

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    sent = [];
    adapter = ScriptedAdapter({
      // bot 不在配对列表里(它走 BotBinding;设计稿:配对语义不该被 bot 污染)
      'GET /matches': (options) => ok(pageJson([])),
      'GET /users/me': (options) => ok(profileJson()),
      'GET /presence': (options) => ok({'results': []}),
    });
    fake = FakeImClient();
    addTearDown(fake.dispose);
  });

  /// `/bots/turns` 被调了几次(真人会话必须一次都不调)。
  int turnCalls() =>
      adapter.log.where((item) => item.path == '/bots/turns').length;

  /// 挂聊天页(真 provider 链 + 假网络 + 假 IM)。
  ///
  /// [bound] 决定 `/bots/recommended` 回绑定态还是「没绑定」;[turnsStatus] 让轮次接口
  /// 直接失败(静默降级用例);[feedbackError] 让评价接口按业务码失败。
  Future<ProviderContainer> pumpChat(
    WidgetTester tester, {
    List<ChatMessage> messages = const [],
    List<Map<String, dynamic>>? turns,
    int? turnsStatus,
    ({int status, int code})? feedbackError,
    bool bound = true,
    bool respondWithEcho = true,
    String peerId = 'u$_botUserId',
  }) async {
    adapter.routes['GET /bots/recommended'] = (options) => ok(
      bound
          ? botRecommendedJson(instance: botInstanceJson(userId: _botUserId))
          : {'bound': false, 'preview': botPreviewJson()},
    );
    adapter.routes['GET /bots/turns'] = (options) {
      if (turnsStatus != null) {
        return jsonError(turnsStatus, '暂时读不到');
      }
      return ok({'items': turns ?? const [], 'next_cursor': null});
    };
    adapter.routes['POST /bots/feedback'] = (options) {
      final body = (options.data as Map<String, dynamic>?) ?? {};
      sent.add(body);
      if (feedbackError != null) {
        return jsonError(feedbackError.status, '不行');
      }
      if (!respondWithEcho) return jsonError(500, '服务器开小差了');
      // 后端按覆盖语义回「落库后」的 rating
      return ok({'ok': true, 'rating': body['rating']});
    };
    fake.history[peerId] = messages;

    final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))
      ..httpClientAdapter = adapter;
    final overrides = <Override>[
      baseDioProvider.overrideWithValue(dio),
      refreshDioProvider.overrideWithValue(dio),
      imClientProvider.overrideWithValue(fake),
      imStatusProvider.overrideWith(_LoggedInImManager.new),
      sessionProvider.overrideWith(_LoggedInSession.new),
      presenceRefreshIntervalProvider.overrideWithValue(null),
    ];
    final container = ProviderContainer(overrides: overrides);
    addTearDown(container.dispose);
    final router = GoRouter(
      initialLocation: '/chat/$peerId',
      routes: [
        GoRoute(
          path: '/chat/:peerId',
          builder: (context, state) => ChatPage(
            peerId: state.pathParameters['peerId']!,
            pickImage: () async => null,
          ),
        ),
      ],
    );
    await tester.pumpWidget(
      UncontrolledProviderScope(
        container: container,
        child: MaterialApp.router(
          theme: buildAppTheme(brightness: Brightness.light),
          routerConfig: router,
        ),
      ),
    );
    // 页面里有常驻动画(在线呼吸点),不 settle
    await pumpFrames(tester);
    return container;
  }

  /// 某一条消息的评价钮。
  Finder upButton([String msgId = '$_botMsgId']) =>
      find.byKey(Key('bot.feedback.up:$msgId'));

  Finder downButton([String msgId = '$_botMsgId']) =>
      find.byKey(Key('bot.feedback.down:$msgId'));

  /// 弹层里的原因输入框(与聊天页自己的输入框区分开)。
  Finder reasonField() => find.descendant(
    of: find.byKey(const Key('bot.feedback.dialog')),
    matching: find.byType(TextField),
  );

  testWidgets('bot 会话 + 映射里有这一轮 → 气泡左下角出现一对评价钮', (tester) async {
    final handle = tester.ensureSemantics();
    await pumpChat(tester, messages: [botReply()], turns: [turnJson()]);

    expect(upButton(), findsOneWidget);
    expect(downButton(), findsOneWidget);
    // 两个纯图标按钮:语义必须由标签承担(§8.4)
    expect(tester.getSemantics(upButton()).label, '这条回复有帮助');
    expect(tester.getSemantics(downButton()).label, '这条回复没帮助');
    // 只有标签不够:读屏要能「激活」这两颗钮(语义节点必须带 tap 动作)
    expect(
      tester.getSemantics(upButton()).getSemanticsData().hasAction(SemanticsAction.tap),
      isTrue,
    );
    expect(
      tester.getSemantics(downButton()).getSemanticsData().hasAction(SemanticsAction.tap),
      isTrue,
    );
    // 没评过 = 两个都不是「已选」
    expect(
      tester.getSemantics(upButton()).getSemanticsData().flagsCollection.isSelected,
      Tristate.isFalse,
    );
    expect(
      tester.getSemantics(downButton()).getSemanticsData().flagsCollection.isSelected,
      Tristate.isFalse,
    );

    // 位置:与气泡左边缘对齐、在气泡下方(气泡左下角,不新增整行行距)
    final bubbleRect = tester.getRect(find.byKey(const Key('chat.bubble:$_botMsgId')));
    final barRect = tester.getRect(find.byKey(const Key('bot.feedback:$_botMsgId')));
    expect(barRect.left, moreOrLessEquals(bubbleRect.left, epsilon: 0.5));
    expect(barRect.top, greaterThan(bubbleRect.top));
    handle.dispose();
  });

  testWidgets('真人会话:一个评价钮都没有,而且不去拉轮次', (tester) async {
    await pumpChat(
      tester,
      peerId: 'u9',
      messages: [botReply(msgId: '$_botMsgId')],
      turns: [turnJson()],
    );

    expect(upButton(), findsNothing);
    expect(downButton(), findsNothing);
    // 真人会话连这一发请求都不该有(不是「拉了但不显示」)
    expect(turnCalls(), 0);
  });

  testWidgets('映射里没有这条消息(拿不到 turn_id):不渲染入口,绝不猜', (tester) async {
    // 轮次是**另一条**消息的:这一条没有 id,就不能有按钮
    await pumpChat(
      tester,
      messages: [botReply()],
      turns: [turnJson(turnId: 13, botMsgId: 111222)],
    );

    expect(turnCalls(), 1);
    expect(upButton(), findsNothing);
    expect(downButton(), findsNothing);
  });

  testWidgets('已评价过(rating: down):首屏就是选中态,读屏念得出「已选」', (tester) async {
    final handle = tester.ensureSemantics();
    await pumpChat(tester, messages: [botReply()], turns: [turnJson(rating: 'down')]);

    expect(
      tester.getSemantics(downButton()).getSemanticsData().flagsCollection.isSelected,
      Tristate.isTrue,
    );
    expect(
      tester.getSemantics(upButton()).getSemanticsData().flagsCollection.isSelected,
      Tristate.isFalse,
    );
    // 选中态不只靠颜色:已评那档换成 Fill 图标(形状也不同)
    expect(
      find.descendant(of: downButton(), matching: find.byIcon(PhosphorIconsFill.thumbsDown)),
      findsOneWidget,
    );
    expect(
      find.descendant(of: upButton(), matching: find.byIcon(PhosphorIconsRegular.thumbsUp)),
      findsOneWidget,
    );
    handle.dispose();
  });

  testWidgets('点 👍:直接提交(不弹框),body 带 turn_id 与 rating', (tester) async {
    await pumpChat(tester, messages: [botReply()], turns: [turnJson()]);

    await tester.tap(upButton());
    await pumpFrames(tester);

    expect(find.byKey(const Key('bot.feedback.dialog')), findsNothing);
    expect(sent, [
      {'turn_id': 12, 'rating': 'up'},
    ]);
    // 映射跟着响应变:按钮的选中态立刻反映落库结果
    expect(
      tester.getSemantics(upButton()).getSemanticsData().flagsCollection.isSelected,
      Tristate.isTrue,
    );
  });

  testWidgets('点 👎:先弹原因框,提交时把原因一起发出去', (tester) async {
    await pumpChat(tester, messages: [botReply()], turns: [turnJson()]);

    await tester.tap(downButton());
    await pumpFrames(tester);
    expect(find.byKey(const Key('bot.feedback.dialog')), findsOneWidget);
    expect(find.text('哪里不太好?'), findsOneWidget);

    await tester.enterText(reasonField(), '答非所问');
    await pumpFrames(tester);
    await tester.tap(find.byKey(const Key('bot.feedback.submit')));
    await pumpFrames(tester);

    expect(sent, [
      {'turn_id': 12, 'rating': 'down', 'reason': '答非所问'},
    ]);
    // 成功即关框
    expect(find.byKey(const Key('bot.feedback.dialog')), findsNothing);
    await drainToast(tester);
  });

  testWidgets('点 👎 不写原因也能提交:reason 字段根本不发(不是空串)', (tester) async {
    await pumpChat(tester, messages: [botReply()], turns: [turnJson()]);

    await tester.tap(downButton());
    await pumpFrames(tester);
    await tester.tap(find.byKey(const Key('bot.feedback.submit')));
    await pumpFrames(tester);

    expect(sent, hasLength(1));
    expect(sent.single, {'turn_id': 12, 'rating': 'down'});
    expect(sent.single.containsKey('reason'), isFalse);
    await drainToast(tester);
  });

  testWidgets('同一轮再点一次是更新:同一个 turn_id、rating 变了,每点一次只发一次请求', (tester) async {
    await pumpChat(tester, messages: [botReply()], turns: [turnJson()]);

    await tester.tap(upButton());
    await pumpFrames(tester);
    await tester.tap(downButton());
    await pumpFrames(tester);
    await tester.tap(find.byKey(const Key('bot.feedback.submit')));
    await pumpFrames(tester);

    // 两次点击 = 两次请求(幂等键是 (turn, user),后端是覆盖,不堆行)
    expect(sent, [
      {'turn_id': 12, 'rating': 'up'},
      {'turn_id': 12, 'rating': 'down'},
    ]);
    expect(
      tester.getSemantics(downButton()).getSemanticsData().flagsCollection.isSelected,
      Tristate.isTrue,
    );
    expect(
      tester.getSemantics(upButton()).getSemanticsData().flagsCollection.isSelected,
      Tristate.isFalse,
    );
    await drainToast(tester);
  });

  testWidgets('422(这一轮还不能评价):说出来,弹层不关,用户能重试', (tester) async {
    await pumpChat(
      tester,
      messages: [botReply()],
      turns: [turnJson()],
      feedbackError: (status: 422, code: 42201),
    );

    await tester.tap(downButton());
    await pumpFrames(tester);
    await tester.enterText(reasonField(), '还没回完');
    await pumpFrames(tester);
    await tester.tap(find.byKey(const Key('bot.feedback.submit')));
    await pumpFrames(tester);

    // 一条失败路径都不许静默:Toast 一句 + 框里一句,框不关、字不丢
    expect(find.text('这条还不能评价'), findsNWidgets(2));
    expect(find.byKey(const Key('bot.feedback.dialog')), findsOneWidget);
    expect(
      tester.widget<TextField>(reasonField()).controller?.text,
      '还没回完',
    );
    await drainToast(tester);
  });

  testWidgets('404(找不到这一轮):说出「找不到这一轮」', (tester) async {
    await pumpChat(
      tester,
      messages: [botReply()],
      turns: [turnJson()],
      feedbackError: (status: 404, code: 40404),
    );

    await tester.tap(upButton());
    await pumpFrames(tester);

    expect(find.text('找不到这一轮'), findsOneWidget);
    await drainToast(tester);
  });

  testWidgets('403(会话已经结束):说出「这段会话已经结束了」', (tester) async {
    await pumpChat(
      tester,
      messages: [botReply()],
      turns: [turnJson()],
      feedbackError: (status: 403, code: 40304),
    );

    await tester.tap(upButton());
    await pumpFrames(tester);

    expect(find.text('这段会话已经结束了'), findsOneWidget);
    await drainToast(tester);
  });

  testWidgets('网络 / 5xx:Toast 有话说,不是静默失败', (tester) async {
    await pumpChat(
      tester,
      messages: [botReply()],
      turns: [turnJson()],
      respondWithEcho: false,
    );

    await tester.tap(upButton());
    await pumpFrames(tester);

    expect(find.text('服务器开小差了'), findsOneWidget);
    await drainToast(tester);
  });

  testWidgets('拉轮次失败:静默降级 —— 没有入口,也不弹任何错误(聊天页照常可用)', (tester) async {
    await pumpChat(
      tester,
      messages: [botReply()],
      turnsStatus: 500,
    );

    expect(upButton(), findsNothing);
    expect(downButton(), findsNothing);
    expect(find.byType(ToastPill), findsNothing);
    // 消息本体与输入框都在:评价拉不到不影响聊天
    expect(find.byKey(const Key('chat.bubble:$_botMsgId')), findsOneWidget);
    expect(find.byKey(const Key('chat.input')), findsOneWidget);
  });

  testWidgets('自己的消息 / 撤回 / 发送中 / 失败 / 系统灰条都不参与评价', (tester) async {
    await pumpChat(
      tester,
      messages: [
        botReply(isSelf: true),
        botReply(msgId: '900125', isPending: true),
        botReply(msgId: '900126', isFailed: true),
        botReply(msgId: '900127', isRevoked: true),
        botReply(msgId: '900128', kind: ChatMessageKind.matchNotice),
      ],
      turns: [
        turnJson(),
        turnJson(turnId: 13, botMsgId: 900125),
        turnJson(turnId: 14, botMsgId: 900126),
        turnJson(turnId: 15, botMsgId: 900127),
        turnJson(turnId: 16, botMsgId: 900128),
      ],
    );

    expect(upButton(), findsNothing);
    expect(upButton('900125'), findsNothing);
    expect(upButton('900126'), findsNothing);
    expect(upButton('900127'), findsNothing);
    expect(upButton('900128'), findsNothing);
  });

  testWidgets('换绑 / 结束会话 → 轮次映射作废,入口随之消失', (tester) async {
    final container = await pumpChat(
      tester,
      messages: [botReply()],
      turns: [turnJson()],
    );
    expect(upButton(), findsOneWidget);
    expect(turnCalls(), 1);

    // 结束会话:设置页走的正是这两步(`DELETE /bots/bind` → 作废绑定态)。
    // 绑定态一失效,轮次映射必须跟着重建 —— 否则新 bot 的消息 id 可能撞上旧映射。
    adapter.routes['GET /bots/recommended'] = (options) => ok({
      'bound': false,
      'preview': botPreviewJson(),
    });
    container.invalidate(botBindingProvider);
    await pumpFrames(tester);

    expect(upButton(), findsNothing);
    expect(downButton(), findsNothing);
    // 拿不到绑定态时不再打轮次接口(映射已经作废,不该残留一份旧的)
    expect(turnCalls(), 1);
  });
}
