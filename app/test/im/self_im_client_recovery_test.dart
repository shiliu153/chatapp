import 'dart:async';
import 'dart:convert';

import 'package:fake_async/fake_async.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/im/im_bootstrap.dart';
import 'package:chatapp_app/im/im_client.dart';
import 'package:chatapp_app/im/self_image_uploader.dart';
import 'package:chatapp_app/im/self_im_client.dart';
import 'package:chatapp_app/im/self_transport.dart';

const bootstrap = ImBootstrap(
  token: 'tok',
  wsUrl: 'ws://test/im/ws',
  httpUrl: 'http://test/im/api',
  imUserId: 'u9',
);

const _authOk = '{"v":1,"type":"auth_ok","data":{"uid":9}}';

class _FakeTransport implements SelfTransport {
  final _frames = StreamController<String>.broadcast();
  final sent = <String>[];
  bool connected = false;
  bool closed = false;

  @override
  Stream<String> get frames => _frames.stream;

  @override
  Future<void> connect(Uri uri) async {
    connected = true;
  }

  @override
  void send(String frame) => sent.add(frame);

  @override
  Future<void> close() async {
    closed = true;
    if (!_frames.isClosed) await _frames.close();
  }

  void emit(String frame) => _frames.add(frame);

  /// 模拟服务端断开 / 底层连接断掉(stream 结束)。
  Future<void> drop() => _frames.close();
}

class _FakeHttpClient implements SelfHttpClient {
  final posts = <({String path, Map<String, dynamic> body})>[];

  @override
  Future<Map<String, dynamic>> post(String path, Map<String, dynamic> body) async {
    posts.add((path: path, body: body));
    return const {};
  }

  @override
  Future<Map<String, dynamic>> get(String path, Map<String, String> query) async =>
      const {'items': []};
}

class _FakeImageUploader implements SelfImageUploader {
  final uploaded = <String>[];

  @override
  Future<ChatImageUpload> upload(String localPath) async {
    uploaded.add(localPath);
    return const ChatImageUpload(
      id: 1,
      url: 'http://cdn/media/chat/a.jpg',
      thumbUrl: 'http://cdn/media/chat/a_thumb.jpg',
      width: 1080,
      height: 1440,
      size: 345678,
    );
  }
}

void main() {
  test('登录后每 25 秒发一次 ping 心跳;logout 后停掉', () {
    fakeAsync((async) {
      final transport = _FakeTransport();
      final client = SelfImClient(transportFactory: () => transport);
      unawaited(client.init(bootstrap));
      async.flushMicrotasks();
      unawaited(client.login(userId: 'u9', token: 'tok'));
      async.flushMicrotasks();
      transport.emit(_authOk);
      async.flushMicrotasks();

      int pings() => transport.sent.where((f) => f.contains('"type":"ping"')).length;
      expect(pings(), 0);
      async.elapse(const Duration(seconds: 25));
      expect(pings(), 1);
      async.elapse(const Duration(seconds: 25));
      expect(pings(), 2);

      unawaited(client.logout());
      async.flushMicrotasks();
      async.elapse(const Duration(seconds: 60));
      expect(pings(), 2);
    });
  });

  test('连接断开 → 约 1 秒后重连并重新发 auth 帧,握手成功后恢复正常', () async {
    final t1 = _FakeTransport();
    final t2 = _FakeTransport();
    final transports = [t1, t2];
    var created = 0;
    final client = SelfImClient(transportFactory: () => transports[created++]);

    await client.init(bootstrap);
    final login = client.login(userId: 'u9', token: 'tok');
    await pumpEventQueue();
    t1.emit(_authOk);
    await login;
    expect(created, 1);

    await t1.drop();
    await pumpEventQueue();
    // 不到 1 秒不会重连(退避)
    await Future<void>.delayed(const Duration(milliseconds: 300));
    expect(created, 1);

    await Future<void>.delayed(const Duration(seconds: 1));
    await pumpEventQueue();
    expect(created, 2);
    expect(t2.connected, isTrue);
    expect(t2.sent.single, contains('"type":"auth"'));

    t2.emit(_authOk);
    await pumpEventQueue();

    await client.logout();
  });

  test('握手 5 秒没回 auth_ok → 超时关连接,并排一次重连', () {
    fakeAsync((async) {
      final t1 = _FakeTransport();
      final client = SelfImClient(transportFactory: () => t1);

      Object? error;
      unawaited(client.init(bootstrap));
      async.flushMicrotasks();
      unawaited(client.login(userId: 'u9', token: 'tok').then(
            (_) {},
            onError: (Object e) => error = e,
          ));
      async.flushMicrotasks();
      expect(t1.connected, isTrue);

      async.elapse(const Duration(seconds: 5));
      async.flushMicrotasks();
      expect(error, isA<TimeoutException>());
      expect(t1.closed, isTrue);
      // 关掉连接之后排了重连(Timer 已挂上,不再是无主状态)
      expect(async.pendingTimers, isNotEmpty);
    });
  });

  test('错误帧 40101 → login 失败、发 ImSigExpired、关连接且不再重连', () {
    fakeAsync((async) {
      final transport = _FakeTransport();
      var created = 0;
      final client = SelfImClient(transportFactory: () {
        created += 1;
        return transport;
      });
      final events = <ImEvent>[];
      client.events.listen(events.add);

      Object? error;
      unawaited(client.init(bootstrap));
      async.flushMicrotasks();
      unawaited(client.login(userId: 'u9', token: 'tok').then(
            (_) {},
            onError: (Object e) => error = e,
          ));
      async.flushMicrotasks();

      transport.emit('{"v":1,"type":"error","data":{"code":40101,"message":"过期"}}');
      async.flushMicrotasks();

      expect(error, isA<ImException>());
      expect((error as ImException).code, 40101);
      expect(events.whereType<ImSigExpired>(), hasLength(1));
      expect(transport.closed, isTrue);

      async.elapse(const Duration(seconds: 30));
      async.flushMicrotasks();
      expect(created, 1); // 主动失效,不自动重连
    });
  });

  test('非 40101 错误帧:在途等待 ack 的请求立刻以 ImException 失败', () async {
    final transport = _FakeTransport();
    final client = SelfImClient(transportFactory: () => transport);
    await client.init(bootstrap);
    final login = client.login(userId: 'u9', token: 'tok');
    await pumpEventQueue();
    transport.emit(_authOk);
    await login;

    final revoke = client.revokeMessage('m1');
    await pumpEventQueue();
    expect(transport.sent.last, contains('"type":"revoke"'));

    transport.emit('{"v":1,"type":"error","data":{"code":42201,"message":"无权撤回"}}');

    await expectLater(
      revoke,
      throwsA(predicate((e) => e is ImException && e.code == 42201)),
    );
  });

  test('sendText 等 ack 超时:同一 id 重发两次,第 3 次超时后抛 50001', () {
    fakeAsync((async) {
      final transport = _FakeTransport();
      final client = SelfImClient(transportFactory: () => transport);
      unawaited(client.init(bootstrap));
      async.flushMicrotasks();
      unawaited(client.login(userId: 'u9', token: 'tok'));
      async.flushMicrotasks();
      transport.emit(_authOk);
      async.flushMicrotasks();

      int sends() => transport.sent.where((f) => f.contains('"type":"send"')).length;
      Object? error;
      unawaited(client.sendText(peerId: 'u2', text: 'hi').then(
            (_) {},
            onError: (Object e) => error = e,
          ));
      async.flushMicrotasks();
      expect(sends(), 1);
      final firstId = jsonDecode(transport.sent.last)['id'];

      async.elapse(const Duration(seconds: 10));
      async.flushMicrotasks();
      expect(sends(), 2);
      expect(jsonDecode(transport.sent.last)['id'], firstId); // 同一个 client_msg_id 重发

      async.elapse(const Duration(seconds: 10));
      async.flushMicrotasks();
      expect(sends(), 3);

      async.elapse(const Duration(seconds: 10));
      async.flushMicrotasks();
      expect(error, isA<ImException>());
      expect((error as ImException).code, 50001);
    });
  });

  test('revokeMessage 等 ack 超时 5 秒 → 41001', () {
    fakeAsync((async) {
      final transport = _FakeTransport();
      final client = SelfImClient(transportFactory: () => transport);
      unawaited(client.init(bootstrap));
      async.flushMicrotasks();
      unawaited(client.login(userId: 'u9', token: 'tok'));
      async.flushMicrotasks();
      transport.emit(_authOk);
      async.flushMicrotasks();

      Object? error;
      unawaited(client.revokeMessage('m1').then(
            (_) {},
            onError: (Object e) => error = e,
          ));
      async.flushMicrotasks();
      async.elapse(const Duration(seconds: 5));
      async.flushMicrotasks();
      expect(error, isA<ImException>());
      expect((error as ImException).code, 41001);
    });
  });

  test('deleteMessages:空列表不发请求;非空走 POST /messages/delete', () async {
    final http = _FakeHttpClient();
    final client = SelfImClient(
        transportFactory: () => _FakeTransport(), httpClient: http);
    await client.init(bootstrap);

    await client.deleteMessages([]);
    expect(http.posts, isEmpty);

    await client.deleteMessages(['m1', 'm2']);
    expect(http.posts.single.path, '/messages/delete');
    expect(http.posts.single.body, {'ids': ['m1', 'm2']});
  });

  test('收到的 custom 消息按 type 分派:非 match_notice / sticker 的是 banNotice', () async {
    final transport = _FakeTransport();
    final client = SelfImClient(transportFactory: () => transport);
    await client.init(bootstrap);
    final login = client.login(userId: 'u9', token: 'tok');
    await pumpEventQueue();
    transport.emit(_authOk);
    await login;

    final messages = <ChatMessage>[];
    client.events.listen((event) {
      if (event is ImNewMessage) messages.add(event.message);
    });
    transport.emit(jsonEncode({
      'v': 1,
      'type': 'message',
      'data': {
        'msg_id': 'm1',
        'seq': 5,
        'from': 'u2',
        'to': 'u9',
        'kind': 'custom',
        'custom': {'type': 'ban_notice', 'desc': '你已被限制发言'},
        'ts': 100,
      },
    }));
    await pumpEventQueue();

    expect(messages, hasLength(1));
    expect(messages.single.kind, ChatMessageKind.banNotice);
    expect(messages.single.text, '你已被限制发言');
  });

  test('resend:文本走 sendText(带原 msgId);图片重新上传后发 image 帧', () async {
    final transport = _FakeTransport();
    final uploader = _FakeImageUploader();
    final client = SelfImClient(
        transportFactory: () => transport, imageUploader: uploader);
    await client.init(bootstrap);
    final login = client.login(userId: 'u9', token: 'tok');
    await pumpEventQueue();
    transport.emit(_authOk);
    await login;

    final textFuture = client.resend(const ChatMessage(
      msgId: 'local-1',
      peerId: 'u2',
      isSelf: true,
      timestamp: 1,
      kind: ChatMessageKind.text,
      text: '重发',
    ));
    await pumpEventQueue();
    final textFrame = jsonDecode(transport.sent.last) as Map<String, dynamic>;
    expect(textFrame['data']['client_msg_id'], 'local-1');
    expect(textFrame['data']['text'], '重发');
    transport.emit(jsonEncode({
      'v': 1,
      'type': 'ack',
      'id': textFrame['id'],
      'data': {'msg_id': 'srv-1', 'seq': 9, 'ts': 100},
    }));
    await textFuture;

    final imageFuture = client.resend(const ChatMessage(
      msgId: 'local-2',
      peerId: 'u2',
      isSelf: true,
      timestamp: 1,
      kind: ChatMessageKind.image,
      localPath: '/tmp/pic.jpg',
    ));
    await pumpEventQueue();
    expect(uploader.uploaded, ['/tmp/pic.jpg']);
    final imageFrame = jsonDecode(transport.sent.last) as Map<String, dynamic>;
    expect(imageFrame['data']['kind'], 'image');
    transport.emit(jsonEncode({
      'v': 1,
      'type': 'ack',
      'id': imageFrame['id'],
      'data': {'msg_id': 'srv-2', 'seq': 10, 'ts': 101},
    }));
    final sent = await imageFuture;
    expect(sent.kind, ChatMessageKind.image);
    expect(sent.imageUrl, 'http://cdn/media/chat/a_thumb.jpg');
  });
}
