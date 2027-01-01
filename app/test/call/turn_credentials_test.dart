import 'package:dio/dio.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/call/turn_credentials.dart';
import 'package:chatapp_app/core/api_client.dart';
import 'package:chatapp_app/core/api_exception.dart';

import '../support/scripted_adapter.dart';

void main() {
  late ScriptedAdapter adapter;
  late TurnCredentialsRepository repository;

  setUp(() {
    adapter = ScriptedAdapter({});
    final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))..httpClientAdapter = adapter;
    repository = TurnCredentialsRepository(ApiClient(dio));
  });

  Map<String, dynamic> validBody() => {
        'urls': ['turn:turn.test:3478?transport=udp', 'turns:turn.test:5349'],
        'username': '1720007200:u7',
        'credential': 'abc123==',
        'ttl': 7200,
      };

  test('fetch 调 POST /im/call/turn_credentials 并解析四字段', () async {
    adapter.routes['POST /im/call/turn_credentials'] = (options) => ok(validBody());

    final creds = await repository.fetch();

    expect(creds.urls, ['turn:turn.test:3478?transport=udp', 'turns:turn.test:5349']);
    expect(creds.username, '1720007200:u7');
    expect(creds.credential, 'abc123==');
    expect(creds.ttl, 7200);
    expect(adapter.log, hasLength(1));
    expect(adapter.log.single.method, 'POST');
    expect(adapter.log.single.path, '/im/call/turn_credentials');
    expect(adapter.log.single.data, isNull);
  });

  test('缺字段 / 类型不对 / 空值一律抛 FormatException', () async {
    final mutations = <String, Map<String, dynamic> Function(Map<String, dynamic>)>{
      '缺 urls': (body) => {...body}..remove('urls'),
      'urls 空数组': (body) => {...body, 'urls': <String>[]},
      'urls 非数组': (body) => {...body, 'urls': 'turn:turn.test:3478'},
      'urls 含空串': (body) => {
            ...body,
            'urls': ['turn:turn.test:3478', ''],
          },
      'urls 含非字符串': (body) => {
            ...body,
            'urls': ['turn:turn.test:3478', 1],
          },
      '缺 username': (body) => {...body}..remove('username'),
      'username 空串': (body) => {...body, 'username': ''},
      'credential 为 null': (body) => {...body, 'credential': null},
      '缺 ttl': (body) => {...body}..remove('ttl'),
      'ttl 为 0': (body) => {...body, 'ttl': 0},
      'ttl 为负数': (body) => {...body, 'ttl': -1},
      'ttl 为字符串': (body) => {...body, 'ttl': '7200'},
    };
    for (final entry in mutations.entries) {
      adapter.routes['POST /im/call/turn_credentials'] = (options) => ok(entry.value(validBody()));
      await expectLater(
        repository.fetch(),
        throwsA(isA<FormatException>()),
        reason: entry.key,
      );
    }
  });

  test('响应不是 JSON 对象也抛 FormatException', () async {
    adapter.routes['POST /im/call/turn_credentials'] = (options) => ok(['oops']);
    await expectLater(repository.fetch(), throwsA(isA<FormatException>()));
  });

  test('后端 503 / 50303 翻成 ApiException(消息用后端中文)', () async {
    adapter.routes['POST /im/call/turn_credentials'] = (options) =>
        jsonError(503, '语音通话暂不可用');
    await expectLater(
      repository.fetch(),
      throwsA(
        isA<ApiException>().having((error) => error.message, 'message', '语音通话暂不可用'),
      ),
    );
  });
}
