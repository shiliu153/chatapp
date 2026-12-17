import 'dart:async';

import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:chatapp_app/core/providers.dart';
import 'package:chatapp_app/features/chat/chat_controller.dart';
import 'package:chatapp_app/features/chat/conversations_controller.dart';
import 'package:chatapp_app/im/im_client.dart';
import 'package:chatapp_app/im/im_manager.dart';
import 'package:chatapp_app/im/voice_transcode.dart';

import '../../support/fake_im_client.dart';
import '../../support/scripted_adapter.dart';

ChatMessage msg(String id, {required bool isSelf, String text = 'hi'}) => ChatMessage(
      msgId: id,
      peerId: 'u9',
      isSelf: isSelf,
      timestamp: DateTime.now().millisecondsSinceEpoch,
      kind: ChatMessageKind.text,
      text: text,
    );

void main() {
  late ScriptedAdapter adapter;
  late FakeImClient fake;

  ProviderContainer makeContainer() {
    final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))..httpClientAdapter = adapter;
    final container = ProviderContainer(overrides: [
      baseDioProvider.overrideWithValue(dio),
      refreshDioProvider.overrideWithValue(dio),
      imClientProvider.overrideWithValue(fake),
    ]);
    addTearDown(container.dispose);
    return container;
  }

  /// 模拟「聊天页已打开」:占住订阅,否则 autoDispose 会把会话控制器收走。
  void openChat(ProviderContainer container) {
    addTearDown(container.listen(chatProvider('u9'), (_, _) {}).close);
  }

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    adapter = ScriptedAdapter({
      'POST /im/user_sig': (options) => ok({
            'backend': 'self',
            'token': 'tok',
            'ws_url': 'ws://test/im/ws',
            'http_url': 'http://test/im/api',
            'im_user_id': 'u3',
            'expire': 86400,
          }),
    });
    fake = FakeImClient();
    addTearDown(fake.dispose);
  });

  test('打开会话:拉历史 + 标记已读', () async {
    fake.history = {
      'u9': [msg('m1', isSelf: false, text: '你好')],
    };
    final container = makeContainer();
    await container.read(imStatusProvider.notifier).login();

    final list = await container.read(chatProvider('u9').future);

    expect(list.single.text, '你好');
    expect(fake.log, contains('read:u9'));
  });

  test('离开会话后新消息不再自动已读(否则列表红点永远不出现)', () async {
    final container = makeContainer();
    await container.read(imStatusProvider.notifier).login();

    // 模拟进入聊天页:建立监听等首帧;此时标记已读是对的
    final sub = container.listen(chatProvider('u9'), (_, _) {});
    await container.read(chatProvider('u9').future);
    expect(fake.log, contains('read:u9'));

    // 离开聊天页
    sub.close();
    await pumpEventQueue();
    fake.log.clear();

    // 人在列表页,来了新消息 —— 不该再被自动已读
    fake.emitIncoming('u9', '在吗');
    await pumpEventQueue();

    expect(fake.log.where((l) => l.startsWith('read:')).toList(), isEmpty);
  });

  // #910:markConversationRead 不给自己产生事件(self_read 只发本人的其他端),
  // 所以读完会话后列表未读要本地清 0,否则一直挂红点。
  test('打开有未读的会话 → 列表该会话未读清零,其它会话不受影响,退出后保持 0(#910)',
      () async {
    fake.conversations = [
      const ImConversation(peerId: 'u9', unreadCount: 2),
      const ImConversation(peerId: 'u8', unreadCount: 1),
    ];
    final container = makeContainer();
    await container.read(imStatusProvider.notifier).login();
    await container.read(conversationsProvider.future);
    expect(container.read(unreadTotalProvider), 3);

    final sub = container.listen(chatProvider('u9'), (_, _) {});
    await container.read(chatProvider('u9').future);
    expect(fake.log, contains('read:u9'));

    final list = container.read(conversationsProvider).value!;
    expect(list.firstWhere((item) => item.peerId == 'u9').unreadCount, 0);
    expect(list.firstWhere((item) => item.peerId == 'u8').unreadCount, 1);
    expect(container.read(unreadTotalProvider), 1);

    // 退出聊天页(autoDispose 回收)后,该会话仍是 0
    sub.close();
    await pumpEventQueue();
    expect(container.read(activeChatPeerProvider).peerId, isNull);
    expect(
      container
          .read(conversationsProvider)
          .value!
          .firstWhere((item) => item.peerId == 'u9')
          .unreadCount,
      0,
    );
  });

  test('聊天页内收到当前会话新消息:重拉回 unreadCount:1 也保持 0(#910)', () async {
    fake.conversations = [const ImConversation(peerId: 'u9', unreadCount: 0)];
    final container = makeContainer();
    await container.read(imStatusProvider.notifier).login();
    await container.read(conversationsProvider.future);

    openChat(container);
    await container.read(chatProvider('u9').future);

    // ImNewMessage 的 reload() 与上行 read 帧并发:服务端这次仍回 unreadCount: 1
    fake.conversations = [const ImConversation(peerId: 'u9', unreadCount: 1)];
    fake.log.clear();
    fake.emitIncoming('u9', '在吗');
    await pumpEventQueue();

    final list = container.read(conversationsProvider).value!;
    expect(list.single.unreadCount, 0);
    expect(container.read(unreadTotalProvider), 0);
    expect(fake.log.where((l) => l == 'read:u9'), isNotEmpty,
        reason: '正在看 = 已读,收到消息要再补一次 read 让服务端收敛');
  });

  test('离开聊天页后新消息重新累加未读(不自动已读,#910 反向保护)', () async {
    fake.conversations = [const ImConversation(peerId: 'u9', unreadCount: 0)];
    final container = makeContainer();
    await container.read(imStatusProvider.notifier).login();
    await container.read(conversationsProvider.future);

    final sub = container.listen(chatProvider('u9'), (_, _) {});
    await container.read(chatProvider('u9').future);
    expect(container.read(unreadTotalProvider), 0);

    sub.close();
    await pumpEventQueue();
    expect(container.read(activeChatPeerProvider).peerId, isNull);
    fake.log.clear();

    // 人已在列表页:服务端未读累加,事件触发 reload → 列表要出红点
    fake.conversations = [const ImConversation(peerId: 'u9', unreadCount: 1)];
    fake.emitIncoming('u9', '在吗');
    await pumpEventQueue();

    expect(container.read(unreadTotalProvider), 1);
    expect(fake.log.where((l) => l.startsWith('read:')), isEmpty);
  });

  test('实时消息追加并去重(多端回显同一条不重复上屏)', () async {
    final container = makeContainer();
    await container.read(imStatusProvider.notifier).login();
    openChat(container);
    await container.read(chatProvider('u9').future);

    fake.emitIncoming('u9', '在吗');
    await pumpEventQueue();
    expect(container.read(chatProvider('u9')).value!.single.text, '在吗');

    fake.emit(ImNewMessage(container.read(chatProvider('u9')).value!.single));
    await pumpEventQueue();
    expect(container.read(chatProvider('u9')).value, hasLength(1));
  });

  test('别的会话的消息不会串进来', () async {
    final container = makeContainer();
    await container.read(imStatusProvider.notifier).login();
    openChat(container);
    await container.read(chatProvider('u9').future);

    fake.emitIncoming('u8', '嗨');
    await pumpEventQueue();

    expect(container.read(chatProvider('u9')).value, isEmpty);
  });

  test('发送:乐观上屏后用服务器消息替换', () async {
    final container = makeContainer();
    await container.read(imStatusProvider.notifier).login();
    openChat(container);
    await container.read(chatProvider('u9').future);

    await container.read(chatProvider('u9').notifier).send('你好呀');

    final list = container.read(chatProvider('u9')).value!;
    expect(list.single.text, '你好呀');
    expect(list.single.isSelf, isTrue);
    expect(list.single.isPending, isFalse);
    expect(fake.log, contains('send:u9:你好呀'));
  });

  test('发送失败:气泡保留并标记 isFailed,重发后恢复', () async {
    final container = makeContainer();
    await container.read(imStatusProvider.notifier).login();
    openChat(container);
    await container.read(chatProvider('u9').future);
    fake.sendError = const ImException(6013, 'network');

    await container.read(chatProvider('u9').notifier).send('你好');

    var list = container.read(chatProvider('u9')).value!;
    expect(list.single.isFailed, isTrue);
    expect(list.single.isPending, isFalse);

    fake.sendError = null;
    await container.read(chatProvider('u9').notifier).retry(list.single);

    list = container.read(chatProvider('u9')).value!;
    expect(list.single.isFailed, isFalse);
    expect(list.single.isPending, isFalse);
    expect(fake.log.where((l) => l == 'send:u9:你好').length, 2);
  });

  test('撤回成功:本地立即置 isRevoked', () async {
    fake.history = {
      'u9': [msg('sent-1', isSelf: true, text: '打错了')],
    };
    final container = makeContainer();
    openChat(container);
    await container.read(imStatusProvider.notifier).login();
    await container.read(chatProvider('u9').future);

    await container.read(chatProvider('u9').notifier).revoke(
        container.read(chatProvider('u9')).value!.single);

    expect(fake.log, contains('revoke:sent-1'));
    expect(container.read(chatProvider('u9')).value!.single.isRevoked, isTrue);
  });

  test('收到 ImMessageRevoked:对应消息置灰', () async {
    fake.history = {
      'u9': [msg('in-1', isSelf: false, text: '在吗')],
    };
    final container = makeContainer();
    openChat(container);
    await container.read(imStatusProvider.notifier).login();
    await container.read(chatProvider('u9').future);

    fake.emitRevoked('in-1');
    await Future<void>.delayed(Duration.zero);

    expect(container.read(chatProvider('u9')).value!.single.isRevoked, isTrue);
  });

  test('多选删除:一次请求带上全部远端 id,本地一起移除', () async {
    fake.history = {
      'u9': [
        msg('101', isSelf: false, text: 'a'),
        msg('local-1', isSelf: true, text: '还没发出去'),
        msg('102', isSelf: false, text: 'b'),
        msg('103', isSelf: false, text: '留着'),
      ],
    };
    final container = makeContainer();
    openChat(container);
    await container.read(imStatusProvider.notifier).login();
    await container.read(chatProvider('u9').future);

    await container
        .read(chatProvider('u9').notifier)
        .deleteMessages(['101', 'local-1', '102']);

    // 只上行服务端认得的 id:local- 开头的混进去会让 imserver 整批 42201
    expect(fake.log, contains('delete:101,102'));
    expect(fake.log.where((l) => l.startsWith('delete:')).length, 1);
    final left = container.read(chatProvider('u9')).value!.map((m) => m.msgId).toList();
    expect(left, ['103']);
  });

  test('语音 202:消息先挂「转码中」,轮询 ready 后上屏成正常语音(M-3)', () async {
    final container = makeContainer();
    await container.read(imStatusProvider.notifier).login();
    openChat(container);
    await container.read(chatProvider('u9').future);

    fake.voiceQueued = true;
    final gate = Completer<void>();
    fake.voiceGate = gate;
    final sending = container
        .read(chatProvider('u9').notifier)
        .sendVoice('/tmp/voice.m4a', 3200);
    await pumpEventQueue();

    final inFlight = container.read(chatProvider('u9')).value!.single;
    expect(inFlight.kind, ChatMessageKind.voice);
    expect(inFlight.isTranscoding, isTrue, reason: '气泡要打成「处理中」而不是「发送中」');
    expect(inFlight.isPending, isTrue);

    gate.complete();
    await sending;

    final done = container.read(chatProvider('u9')).value!.single;
    expect(done.isTranscoding, isFalse);
    expect(done.isPending, isFalse);
    expect(done.voiceUrl, 'http://cdn/v.m4a');
  });

  test('语音转码失败:消息落成失败态,重试会重新上传同一段录音', () async {
    final container = makeContainer();
    await container.read(imStatusProvider.notifier).login();
    openChat(container);
    await container.read(chatProvider('u9').future);

    fake.voiceError = const VoiceTranscodeException('存储空间已满,请先删除部分照片');
    await container
        .read(chatProvider('u9').notifier)
        .sendVoice('/tmp/voice.m4a', 3200);

    final failed = container.read(chatProvider('u9')).value!.single;
    expect(failed.isFailed, isTrue);
    expect(failed.isTranscoding, isFalse);
    expect(failed.localPath, '/tmp/voice.m4a', reason: '本地文件在,才能原地重试');

    fake.voiceError = null;
    await container.read(chatProvider('u9').notifier).retry(failed);

    expect(fake.log.where((l) => l.startsWith('sendVoice:')).length, 2);
    final resent = container.read(chatProvider('u9')).value!.single;
    expect(resent.isFailed, isFalse);
    expect(resent.voiceUrl, 'http://cdn/v.m4a');
  });

  test('多选删除失败:异常冒出来,本地一条都不动', () async {
    fake.history = {
      'u9': [msg('101', isSelf: false, text: 'a'), msg('102', isSelf: false, text: 'b')],
    };
    final container = makeContainer();
    openChat(container);
    await container.read(imStatusProvider.notifier).login();
    await container.read(chatProvider('u9').future);
    fake.deleteError = const ImException(42901, '操作过于频繁,请稍后再试');

    await expectLater(
      container.read(chatProvider('u9').notifier).deleteMessages(['101']),
      throwsA(isA<ImException>()),
    );
    expect(container.read(chatProvider('u9')).value!.length, 2);
  });
}
