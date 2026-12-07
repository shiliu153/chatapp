import 'package:dio/dio.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:chatapp_app/core/api_client.dart';
import 'package:chatapp_app/features/bot/bot_repository.dart';
import 'package:chatapp_app/features/bot/models.dart';

import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

/// 感情 bot 六类接口的请求形状(路径 / 参数 / body)。
///
/// 为什么单独测这一层:这些路径都**不带 bot id**(一个用户同时只有一个进行中的 bot),
/// 写错一个字母后端就是 404,而页面只会显示一个说不清原因的「加载失败」。
void main() {
  late ScriptedAdapter adapter;
  late BotRepository repository;

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    adapter = ScriptedAdapter({});
    final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))
      ..httpClientAdapter = adapter;
    repository = BotRepository(ApiClient(dio));
  });

  test('fetchRecommended 不带 skip 时不发这个参数', () async {
    adapter.routes['GET /bots/recommended'] = (options) =>
        ok(botRecommendedJson(preview: botPreviewJson()));

    final result = await repository.fetchRecommended();

    expect(result.bound, isFalse);
    expect(result.preview?.personaSlug, 'xiaoman');
    expect(result.preview?.tagline, '一个愿意听你说话的树洞');
    // 空 skip 发空串会被后端当成一个空 slug,所以这里必须是完全不发
    expect(adapter.log.single.queryParameters, isEmpty);
  });

  test('fetchRecommended 把 skip 用逗号拼起来', () async {
    adapter.routes['GET /bots/recommended'] = (options) =>
        ok(botRecommendedJson(preview: botPreviewJson()));

    await repository.fetchRecommended(skip: ['xiaoman', 'linya']);

    expect(adapter.log.single.queryParameters, {'skip': 'xiaoman,linya'});
  });

  test('已绑定时 recommended 解析 instance', () async {
    adapter.routes['GET /bots/recommended'] = (options) => ok(
      botRecommendedJson(instance: botInstanceJson(userId: 37, name: '林夏')),
    );

    final result = await repository.fetchRecommended();

    expect(result.bound, isTrue);
    expect(result.preview, isNull);
    expect(result.instance?.userId, 37);
    // IM 对端 id 口径:u{user_id}
    expect(result.instance?.peerId, 'u37');
  });

  test('fetchStatus 解析在线与正在生成', () async {
    adapter.routes['GET /bots/status'] = (options) => ok({
      'bound': true,
      'online': false,
      'reply_pending': true,
      'session_id': 9,
    });

    final status = await repository.fetchStatus();

    expect(status.online, isFalse);
    expect(status.replyPending, isTrue);
  });

  test('bind 发 persona_slug 并返回 bot 的账号 id', () async {
    adapter.routes['POST /bots/bind'] = (options) => ok({
      'bound': true,
      'user_id': 37,
      'name': '林夏',
      'city': '绍兴',
      'occupation': '绘本作者',
      'avatar_url': '',
      'session_id': 9,
    });

    final userId = await repository.bind('xiaoman');

    expect(userId, 37);
    expect(adapter.log.single.data, {'persona_slug': 'xiaoman'});
  });

  test('unbind 默认不带 purge,purge 时带上 ?purge=1', () async {
    adapter.routes['DELETE /bots/bind'] = (options) => ok(<String, dynamic>{}, status: 204);

    await repository.unbind();
    await repository.unbind(purge: true);

    expect(adapter.log.first.uri.query, isEmpty);
    expect(adapter.log.last.uri.queryParameters, {'purge': '1'});
  });

  test('fetchBinding 只读开关真值(不带 body,不是空 PATCH)', () async {
    adapter.routes['GET /bots/binding'] = (options) => ok({
          'memory_enabled': false,
          'proactive_enabled': true,
          'status': 'active',
        });

    final binding = await repository.fetchBinding();

    expect(binding.memoryEnabled, isFalse);
    expect(binding.proactiveEnabled, isTrue);
    expect(adapter.log.single.method, 'GET');
    expect(adapter.log.single.path, '/bots/binding');
    expect(adapter.log.single.data, isNull);
  });

  test('setMemoryEnabled 只提交 memory_enabled 并以响应为准', () async {
    adapter.routes['PATCH /bots/binding'] = (options) =>
        ok({'memory_enabled': false, 'proactive_enabled': true});

    final result = await repository.setMemoryEnabled(false);

    expect(result.memoryEnabled, isFalse);
    expect(adapter.log.single.data, {'memory_enabled': false});
  });

  test('fetchMemories 首页不带 cursor,翻页时不带就用上一页的', () async {
    adapter.routes['GET /bots/memories'] = (options) =>
        ok(botMemoriesJson(items: [botMemoryJson()], nextCursor: 'c1'));

    final page = await repository.fetchMemories();

    expect(page.items.single.kind, BotMemoryKind.fact);
    expect(page.items.single.kind.label, '事实');
    expect(page.nextCursor, 'c1');
    expect(adapter.log.single.queryParameters, {'limit': 20});

    await repository.fetchMemories(cursor: 'c1');

    expect(adapter.log.last.queryParameters, {'limit': 20, 'cursor': 'c1'});
  });

  test('不认识的记忆类型不丢行,落到「记忆」', () async {
    adapter.routes['GET /bots/memories'] = (options) =>
        ok(botMemoriesJson(items: [botMemoryJson(kind: 'hobby')]));

    final page = await repository.fetchMemories();

    expect(page.items.single.kind, BotMemoryKind.unknown);
    expect(page.items.single.kind.label, '记忆');
  });

  test('deleteMemory 把 id 原样拼进路径(它是 UUID,不是数字)', () async {
    const id = '6f3d1c2e-8a4b-4c1d-9f70-2b1e5a7c9d10';
    adapter.routes['DELETE /bots/memories/$id'] =
        (options) => ok(<String, dynamic>{}, status: 204);

    await repository.deleteMemory(id);

    expect(adapter.log.single.path, '/bots/memories/$id');
  });

  test('clearMemories 打的是集合路径', () async {
    adapter.routes['DELETE /bots/memories'] =
        (options) => ok(<String, dynamic>{}, status: 204);

    await repository.clearMemories();

    expect(adapter.log.single.method, 'DELETE');
    expect(adapter.log.single.path, '/bots/memories');
  });
}
