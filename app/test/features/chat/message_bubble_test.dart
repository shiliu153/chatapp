import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:chatapp_app/core/theme/tokens.g.dart' as tokens;
import 'package:chatapp_app/core/ui/ember_ui.dart';
import 'package:chatapp_app/features/chat/widgets/message_bubble.dart';
import 'package:chatapp_app/im/im_client.dart';
import 'package:chatapp_app/im/voice_transcode.dart';
import '../../support/heart_theme.dart';

ChatMessage _m({
  String msgId = 'm1',
  bool isSelf = false,
  ChatMessageKind kind = ChatMessageKind.text,
  String text = '你好',
  bool isFailed = false,
  bool isPending = false,
  bool isTranscoding = false,
  int voiceDurationMs = 0,
  String? localPath,
  String? stickerId,
  bool isRevoked = false,
}) =>
    ChatMessage(
      msgId: msgId,
      peerId: 'u9',
      isSelf: isSelf,
      timestamp: 1,
      kind: kind,
      text: text,
      isFailed: isFailed,
      isPending: isPending,
      isTranscoding: isTranscoding,
      voiceDurationMs: voiceDurationMs,
      localPath: localPath,
      stickerId: stickerId,
      isRevoked: isRevoked,
    );

Future<void> _pump(WidgetTester tester, Widget child) =>
    tester.pumpWidget(MaterialApp(theme: heartTheme, home: Scaffold(body: child)));

void main() {
  testWidgets('对方气泡:头像首字 + 白色气泡', (tester) async {
    await _pump(tester, MessageBubble(message: _m(), peerName: '小红'));
    expect(find.text('小'), findsOneWidget); // 头像占位
    expect(find.text('你好'), findsOneWidget);
  });

  testWidgets('失败态:出现重发叹号,点击回调', (tester) async {
    var retried = 0;
    await _pump(tester,
        MessageBubble(message: _m(isSelf: true, isFailed: true), onRetry: () => retried++));
    await tester.tap(find.byKey(const Key('chat.retry')));
    expect(retried, 1);
  });

  testWidgets('语音转码中(M-3):转圈 + 「处理中」,不渲染播放条也没有「发送中」', (tester) async {
    await _pump(
        tester,
        MessageBubble(
            message: _m(
                isSelf: true,
                kind: ChatMessageKind.voice,
                isPending: true,
                isTranscoding: true,
                localPath: '/tmp/voice.m4a',
                voiceDurationMs: 3200,
                text: ''),
            selfAvatarUrl: null));
    // 气泡里有常驻转圈:这里只能有限推进,不能 pumpAndSettle
    await tester.pump();

    expect(find.byKey(const Key('chat.voice.transcoding')), findsOneWidget);
    expect(find.text(voiceTranscodePendingText), findsWidgets);
    expect(find.byKey(const Key('chat.status.transcoding')), findsOneWidget);
    // 「处理中」取代「发送中」,且还没有可播的播放条
    expect(find.text('发送中'), findsNothing);
    expect(find.byKey(const Key('chat.voice.slider')), findsNothing);
  });

  testWidgets('图片消息:本地文件不存在也走 errorBuilder 不炸', (tester) async {
    await _pump(
        tester,
        MessageBubble(
            message: _m(kind: ChatMessageKind.image, text: '', localPath: 'not_exist.png')));
    await tester.pump(); // 让 errorBuilder 生效
    expect(find.byKey(const Key('chat.image')), findsOneWidget);
  });

  testWidgets('match_notice 仍是居中灰条', (tester) async {
    await _pump(
        tester,
        MessageBubble(
            message: _m(kind: ChatMessageKind.matchNotice, text: '你们已互相喜欢,开始聊天吧')));
    expect(find.byKey(const Key('chat.notice')), findsOneWidget);
  });

  testWidgets('头像用圆形 EmberAvatar + 首字', (tester) async {
    await _pump(tester, MessageBubble(message: _m(), peerName: '小红'));

    expect(find.byType(EmberAvatar), findsOneWidget);
    expect(find.text('小'), findsOneWidget);
  });

  testWidgets('撤回态:自己 → 居中「你撤回了一条消息」', (tester) async {
    await _pump(tester, MessageBubble(message: _m(isSelf: true, isRevoked: true)));
    expect(find.byKey(const Key('chat.revoked')), findsOneWidget);
    expect(find.text('你撤回了一条消息'), findsOneWidget);
    expect(find.text('你好'), findsNothing);
  });

  testWidgets('撤回态:对方 → 「对方撤回了一条消息」', (tester) async {
    await _pump(tester, MessageBubble(message: _m(isRevoked: true)));
    expect(find.text('对方撤回了一条消息'), findsOneWidget);
  });

  testWidgets('贴纸消息:按 id 渲染本地资源,不画气泡底色', (tester) async {
    await _pump(
        tester,
        MessageBubble(
            message: _m(
                isSelf: true, kind: ChatMessageKind.sticker, text: '', stickerId: 'sticker_01')));
    await tester.pump();
    expect(find.byKey(const Key('chat.sticker.sticker_01')), findsOneWidget);
    // 贴纸不走灰条分支
    expect(find.byKey(const Key('chat.notice')), findsNothing);
  });

  testWidgets('未知贴纸 id:降级「[贴纸]」,不白屏', (tester) async {
    await _pump(
        tester,
        MessageBubble(
            message: _m(kind: ChatMessageKind.sticker, text: '', stickerId: 'sticker_99')));
    await tester.pump();
    expect(find.byKey(const Key('chat.sticker.unknown')), findsOneWidget);
    expect(find.text('[贴纸]'), findsOneWidget);
  });

  // 气泡顶边与头像顶边持平、头像直径 == 单行气泡高(2026-12-18 主人走查)。
  // 用 top dy 比(容差 0.5)—— 若改回垂直居中,单行会差约 3–4、多行差得更多。
  void expectAvatarTopAligned(WidgetTester tester) {
    final avatarTop = tester.getTopLeft(find.byType(EmberAvatar)).dy;
    final bubbleTop =
        tester.getTopLeft(find.byKey(const Key('chat.bubble:m1'))).dy;
    expect(
      avatarTop,
      moreOrLessEquals(bubbleTop, epsilon: 0.5),
      reason: '头像顶边 $avatarTop 应与气泡顶边 $bubbleTop 持平',
    );
  }

  testWidgets('对齐:单行对方文本消息,头像顶边 == 气泡顶边且头像直径 == 气泡高', (tester) async {
    await _pump(tester, MessageBubble(message: _m(), peerName: '小红'));
    expectAvatarTopAligned(tester);
    final avatarSize = tester.getSize(find.byType(EmberAvatar));
    final bubbleSize = tester.getSize(find.byKey(const Key('chat.bubble:m1')));
    expect(avatarSize.height, EmberComponentSizes.avatarMd); // 40
    expect(bubbleSize.height, avatarSize.height);
  });

  testWidgets('消息间距:相邻两条气泡边缘相距 12(微信口径)', (tester) async {
    await _pump(
      tester,
      Column(
        children: [
          MessageBubble(message: _m(msgId: 'm1')),
          MessageBubble(message: _m(msgId: 'm2')),
        ],
      ),
    );
    final first = tester.getRect(find.byKey(const Key('chat.bubble:m1')));
    final second = tester.getRect(find.byKey(const Key('chat.bubble:m2')));
    expect(second.top - first.bottom, tokens.space12);
  });

  testWidgets('对齐:单行自己文本消息,头像顶边 == 气泡顶边且头像直径 == 气泡高', (tester) async {
    await _pump(tester, MessageBubble(message: _m(isSelf: true), peerName: '小红'));
    expectAvatarTopAligned(tester);
    final avatarSize = tester.getSize(find.byType(EmberAvatar));
    final bubbleSize = tester.getSize(find.byKey(const Key('chat.bubble:m1')));
    expect(avatarSize.height, EmberComponentSizes.avatarMd); // 40
    expect(bubbleSize.height, avatarSize.height);
  });

  testWidgets('对齐:多行对方文本消息,头像顶边 == 气泡顶边(头像贴顶不居中)', (tester) async {
    await _pump(
        tester,
        MessageBubble(
            message: _m(text: '第一行消息\n第二行消息\n第三行消息\n第四行消息'),
            peerName: '小红'));
    // 确认这确实是「足够高的气泡」,不是退化成单行。
    expect(
      tester.getSize(find.byKey(const Key('chat.bubble:m1'))).height,
      greaterThan(tester.getSize(find.byType(EmberAvatar)).height),
    );
    expectAvatarTopAligned(tester);
  });

  testWidgets('对齐:多行自己文本消息,头像顶边 == 气泡顶边(头像贴顶不居中)', (tester) async {
    await _pump(
        tester,
        MessageBubble(
            message: _m(
                isSelf: true,
                text: '第一行消息\n第二行消息\n第三行消息\n第四行消息'),
            peerName: '小红'));
    expect(
      tester.getSize(find.byKey(const Key('chat.bubble:m1'))).height,
      greaterThan(tester.getSize(find.byType(EmberAvatar)).height),
    );
    expectAvatarTopAligned(tester);
  });

  // 2026-12-23 主人走查:按微信聊天布局,气泡最宽 = 消息区 − 两侧头像列
  // (头像 40 + 间距 8)。长消息可以越过中线,但到对侧头像列前停住。
  const viewportWidth = 360.0;
  double side() => EmberComponentSizes.avatarMd + tokens.space8;
  double rowMaxWidth() => viewportWidth - tokens.space12 * 2 - side();

  testWidgets('限宽:对方长消息气泡停在「我」头像列前(微信口径)', (tester) async {
    tester.view.physicalSize = const Size(viewportWidth, 800);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    await _pump(tester, MessageBubble(message: _m(text: '很长' * 60), peerName: '小红'));

    final bubbleRect = tester.getRect(find.byKey(const Key('chat.bubble:m1')));
    expect(
      bubbleRect.right,
      moreOrLessEquals(tokens.space12 + rowMaxWidth(), epsilon: 0.5),
      reason: '长消息应恰好撑到「消息区 − 两侧头像列」的行上限',
    );
    // 「我」那侧头像列从屏幕右边往里 12 + 40 开始;对方气泡还需留 8 的气口。
    expect(
      bubbleRect.right,
      moreOrLessEquals(
        viewportWidth - tokens.space12 - EmberComponentSizes.avatarMd - tokens.space8,
        epsilon: 0.5,
      ),
    );
  });

  testWidgets('限宽:自己长消息气泡停在对方头像列前(微信口径)', (tester) async {
    tester.view.physicalSize = const Size(viewportWidth, 800);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    await _pump(
      tester,
      MessageBubble(message: _m(isSelf: true, text: '很长' * 60), peerName: '小红'),
    );

    final bubbleRect = tester.getRect(find.byKey(const Key('chat.bubble:m1')));
    expect(
      bubbleRect.left,
      moreOrLessEquals(viewportWidth - tokens.space12 - rowMaxWidth(), epsilon: 0.5),
      reason: '长消息应恰好撑到「消息区 − 两侧头像列」的行上限',
    );
    expect(
      bubbleRect.left,
      moreOrLessEquals(
        tokens.space12 + EmberComponentSizes.avatarMd + tokens.space8,
        epsilon: 0.5,
      ),
    );
  });

  testWidgets('限宽:短消息保持原有贴边与气泡宽度(不因行上限变宽)', (tester) async {
    tester.view.physicalSize = const Size(viewportWidth, 800);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    await _pump(tester, MessageBubble(message: _m(text: '你好'), peerName: '小红'));

    final bubbleRect = tester.getRect(find.byKey(const Key('chat.bubble:m1')));
    expect(
      bubbleRect.left,
      tokens.space12 + EmberComponentSizes.avatarMd + tokens.space8,
      reason: '短消息仍紧跟头像、保持内容宽度',
    );
    expect(bubbleRect.width, lessThan(rowMaxWidth()));
  });

  // 2026-12-22 主人走查:#931 把整行从 center 改成 start 后,状态文字跟着贴顶了 ——
  // 「已读」要在气泡高度的中间;头像/气泡顶边对齐那条不能回退。
  testWidgets('对齐:「已读」垂直居中于气泡,头像仍贴气泡顶边', (tester) async {
    await _pump(
        tester,
        MessageBubble(
          message: _m(isSelf: true),
          isRead: true,
          readReceiptEnabled: true,
        ));
    final readCenter =
        tester.getCenter(find.byKey(const Key('chat.status.read'))).dy;
    final bubbleCenter =
        tester.getCenter(find.byKey(const Key('chat.bubble:m1'))).dy;
    expect(readCenter, moreOrLessEquals(bubbleCenter, epsilon: 0.5),
        reason: '「已读」中心 $readCenter 应在气泡中心 $bubbleCenter');
    expectAvatarTopAligned(tester);
  });

  testWidgets('对齐:多行自己消息「已读」仍居中于气泡', (tester) async {
    await _pump(
        tester,
        MessageBubble(
          message: _m(
              isSelf: true, text: '第一行消息\n第二行消息\n第三行消息\n第四行消息'),
          isRead: true,
          readReceiptEnabled: true,
        ));
    final readCenter =
        tester.getCenter(find.byKey(const Key('chat.status.read'))).dy;
    final bubbleCenter =
        tester.getCenter(find.byKey(const Key('chat.bubble:m1'))).dy;
    expect(readCenter, moreOrLessEquals(bubbleCenter, epsilon: 0.5),
        reason: '多行气泡下「已读」中心 $readCenter 应在气泡中心 $bubbleCenter');
  });
}
