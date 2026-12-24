import 'package:dio/dio.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:chatapp_app/core/api_client.dart';
import 'package:chatapp_app/core/api_exception.dart';
import 'package:chatapp_app/im/im_bootstrap.dart';
import 'package:chatapp_app/im/im_repository.dart';

import '../support/sample_data.dart';
import '../support/scripted_adapter.dart';

void main() {
  late ScriptedAdapter adapter;
  late ImRepository repository;

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    adapter = ScriptedAdapter({});
    final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))..httpClientAdapter = adapter;
    repository = ImRepository(ApiClient(dio));
  });

  test('fetchUserSig 解析自建 IM 凭证', () async {
    adapter.routes['POST /im/user_sig'] = (options) => ok({
          'backend': 'self',
          'token': 'tok-abc',
          'ws_url': 'ws://test/im/ws',
          'http_url': 'http://test/im/api',
          'im_user_id': 'u3',
          'expire': 86400,
        });

    final sig = await repository.fetchUserSig();

    expect(sig.token, 'tok-abc');
    expect(sig.wsUrl, 'ws://test/im/ws');
    expect(sig.imUserId, 'u3');
    expect(sig.bootstrap.token, 'tok-abc');
    expect(adapter.log.single.path, '/im/user_sig');
  });

  test('fetchMatches 解析配对列表', () async {
    adapter.routes['GET /matches'] = (options) => ok(
        pageJson([matchJson(userId: 9, nickname: '小红'), matchJson(userId: 10, nickname: '小刚')]));

    final matches = await repository.fetchMatches();

    expect(matches.map((entry) => entry.imUserId), ['u9', 'u10']);
    expect(matches.first.nickname, '小红');
    expect(matches.first.userId, 9);
  });

  test('fetchMatches 跟 next 拉完所有页(分页约定)', () async {
    adapter.routes['GET /matches'] = (options) {
      final offset = options.uri.queryParameters['offset'] ?? '0';
      if (offset == '0') {
        return ok(pageJson([matchJson(userId: 9, nickname: '小红')], hasNext: true));
      }
      return ok(pageJson([matchJson(userId: 10, nickname: '小刚')]));
    };

    final matches = await repository.fetchMatches();

    expect(matches.map((entry) => entry.userId), [9, 10]);
    expect(adapter.log.length, 2);                                  // 拉了 2 页
    expect(adapter.log.last.uri.queryParameters['offset'], '1');    // 第二页 offset=第一页实际条数
  });

  test('接口报错时抛 ApiException(message 是后端中文提示)', () async {
    adapter.routes['POST /im/user_sig'] = (options) => jsonError(403, '账号已被封禁');

    expect(
      () => repository.fetchUserSig(),
      throwsA(isA<ApiException>().having((e) => e.message, 'message', '账号已被封禁')),
    );
  });

  test('unmatch 打 DELETE /matches/{id}', () async {
    adapter.routes['DELETE /matches/9'] = (options) => ok({}, status: 204);

    await repository.unmatch(9);

    final request = adapter.log.lastWhere((item) => item.method == 'DELETE');
    expect(request.path, '/matches/9');
  });

  test('ImBootstrap.fromJson:四个字段齐全;缺字段兜空串不崩', () {
    final full = ImBootstrap.fromJson({
      'token': 't',
      'ws_url': 'ws://test/im/ws',
      'http_url': 'http://test/im/api',
      'im_user_id': 'u9',
    });
    expect(full.token, 't');
    expect(full.wsUrl, 'ws://test/im/ws');
    expect(full.httpUrl, 'http://test/im/api');
    expect(full.imUserId, 'u9');

    final empty = ImBootstrap.fromJson({});
    expect(empty.token, '');
    expect(empty.wsUrl, '');
    expect(empty.httpUrl, '');
    expect(empty.imUserId, '');
  });
}
