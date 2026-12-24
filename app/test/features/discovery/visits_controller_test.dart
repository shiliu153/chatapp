import 'dart:async';

import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:chatapp_app/core/api_exception.dart';
import 'package:chatapp_app/core/providers.dart';
import 'package:chatapp_app/features/discovery/visits_controller.dart';

import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

void main() {
  late ScriptedAdapter adapter;
  late ProviderContainer container;

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    adapter = ScriptedAdapter({});
    final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))..httpClientAdapter = adapter;
    container = ProviderContainer(overrides: [
      baseDioProvider.overrideWithValue(dio),
      refreshDioProvider.overrideWithValue(dio),
    ]);
    addTearDown(container.dispose);
  });

  test('拉取访客列表与总数', () async {
    adapter.routes['GET /discovery/visits'] = (options) => ok(pageJson([
          visitJson(userId: 9, nickname: '小红'),
        ]));
    final state = await container.read(visitsProvider.future);
    expect(state.items.single.candidate.nickname, '小红');
    expect(state.count, 1);
    expect(state.hasMore, isFalse);
  });

  test('回喜欢 → 行移除、计数 -1、返回候选人', () async {
    adapter.routes['GET /discovery/visits'] = (options) => ok(pageJson([
          visitJson(userId: 9, nickname: '小红'),
          visitJson(userId: 10, nickname: '小刚'),
        ]));
    adapter.routes['POST /discovery/swipe'] = (options) => ok({'matched': true});
    await container.read(visitsProvider.future);

    final matched = await container.read(visitsProvider.notifier).accept(
          container.read(visitsProvider).value!.items.first,
        );

    expect(matched?.candidate.userId, 9);
    final state = container.read(visitsProvider).value!;
    expect(state.items.single.candidate.userId, 10);
    expect(state.count, 1);
    final request = adapter.log.lastWhere((item) => item.method == 'POST');
    expect(request.data, {'target_user_id': 9, 'action': 'like'});
  });

  test('角标只查数量', () async {
    adapter.routes['GET /discovery/visits/count'] = (options) => ok({'count': 7});
    expect(await container.read(visitsCountProvider.future), 7);
  });

  test('loadMore 带下一页游标追加,没有下一页就不再请求', () async {
    var calls = 0;
    adapter.routes['GET /discovery/visits'] = (options) {
      calls += 1;
      return calls == 1
          ? ok(cursorPageJson([visitJson(userId: 9)], hasMore: true, count: 2,
              cursor: 'page-2'))
          : ok(cursorPageJson([visitJson(userId: 10)], count: 2));
    };
    await container.read(visitsProvider.future);

    await container.read(visitsProvider.notifier).loadMore();

    final state = container.read(visitsProvider).value!;
    expect(state.items.map((item) => item.candidate.userId), [9, 10]);
    expect(state.hasMore, isFalse);
    expect(adapter.log.last.queryParameters, {'limit': 20, 'before': 'page-2'});

    final requestsBefore = adapter.log.length;
    await container.read(visitsProvider.notifier).loadMore();
    expect(adapter.log.length, requestsBefore);
  });

  test('回喜欢已配对时带回共同标签;未配对返回 null', () async {
    adapter.routes['GET /discovery/visits'] = (options) => ok(pageJson([
          visitJson(userId: 9, nickname: '小红'),
          visitJson(userId: 10, nickname: '小刚'),
        ]));
    adapter.routes['POST /discovery/swipe'] = (options) => ok({
          'matched': true,
          'shared_tags': [tagJson(3, '徒步')],
        });
    final state = await container.read(visitsProvider.future);

    final matched = await container
        .read(visitsProvider.notifier)
        .accept(state.items.first);
    expect(matched?.candidate.userId, 9);
    expect(matched?.sharedTags.single.name, '徒步');

    adapter.routes['POST /discovery/swipe'] = (options) => ok({'matched': false});
    await container.read(visitsProvider.notifier).reload();
    final restored = await container.read(visitsProvider.future);
    expect(restored.items.map((item) => item.candidate.userId), [9, 10]);
    final unmatched = await container
        .read(visitsProvider.notifier)
        .accept(container.read(visitsProvider).value!.items.first);
    expect(unmatched, isNull);
  });

  test('回喜欢失败 → 清 busy、重新拉取、抛 ApiException', () async {
    var calls = 0;
    adapter.routes['GET /discovery/visits'] = (options) {
      calls += 1;
      return ok(pageJson([visitJson(userId: 9, nickname: '小红')]));
    };
    adapter.routes['POST /discovery/swipe'] =
        (options) => jsonError(429, '操作太快了,休息一下吧');
    final state = await container.read(visitsProvider.future);

    await expectLater(
      container.read(visitsProvider.notifier).accept(state.items.first),
      throwsA(isA<ApiException>()),
    );

    final after = container.read(visitsProvider).value!;
    expect(after.items.map((item) => item.candidate.userId), [9]);
    expect(after.busyUserId, isNull);
    expect(calls, 2); // 失败后重新拉了一次列表
  });

  test('回喜欢进行中再点别的人:直接返回 null,不并发发第二条 like', () async {
    final gate = Completer<void>();
    adapter.routes['GET /discovery/visits'] = (options) => ok(pageJson([
          visitJson(userId: 9, nickname: '小红'),
          visitJson(userId: 10, nickname: '小刚'),
        ]));
    adapter.routes['POST /discovery/swipe'] = (options) async {
      await gate.future;
      return ok({'matched': false});
    };
    final state = await container.read(visitsProvider.future);

    final first = container.read(visitsProvider.notifier).accept(state.items[0]);
    // 第一枪还没回来:busyUserId 已占位,第二次调用被挡下
    final second = await container
        .read(visitsProvider.notifier)
        .accept(state.items[1]);
    expect(second, isNull);
    expect(container.read(visitsProvider).value!.busyUserId, 9);

    gate.complete();
    await first;

    expect(
        adapter.log.where((r) => r.method == 'POST' && r.path == '/discovery/swipe'),
        hasLength(1));
    expect(container.read(visitsProvider).value!.busyUserId, isNull);
  });
}
