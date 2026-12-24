import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:chatapp_app/core/api_exception.dart';
import 'package:chatapp_app/core/providers.dart';
import 'package:chatapp_app/features/square/post_likes_controller.dart';

import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

/// 「谁点了赞」列表控制器:游标分页、按 userId 去重、reload 往返错误态。
void main() {
  late ScriptedAdapter adapter;

  ProviderContainer makeContainer() {
    final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))
      ..httpClientAdapter = adapter;
    final refreshDio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))
      ..httpClientAdapter = adapter;
    return ProviderContainer(overrides: [
      baseDioProvider.overrideWithValue(dio),
      refreshDioProvider.overrideWithValue(refreshDio),
    ]);
  }

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    adapter = ScriptedAdapter({});
  });

  ProviderContainer openLikes() {
    final container = makeContainer();
    addTearDown(container.dispose);
    final subscription =
        container.listen(postLikesProvider(1), (_, _) {}, fireImmediately: true);
    addTearDown(subscription.close);
    return container;
  }

  test('build 拉第一页并带 limit=30', () async {
    adapter.routes['GET /posts/1/likes'] = (options) =>
        ok(cursorPageJson([postLikerJson(userId: 9, nickname: '小红')], count: 1));

    final container = openLikes();
    final items = await container.read(postLikesProvider(1).future);

    expect(items.map((item) => item.userId), [9]);
    expect(adapter.log.last.queryParameters, {'limit': 30});
  });

  test('loadMore 带下一页游标追加,并按 userId 去重', () async {
    var calls = 0;
    adapter.routes['GET /posts/1/likes'] = (options) {
      calls += 1;
      return calls == 1
          ? ok(cursorPageJson([postLikerJson(userId: 9)], hasMore: true, count: 3,
              cursor: 'page-2'))
          : ok(cursorPageJson([
              postLikerJson(userId: 9), // 取消了赞又点回来 → 同一个人出现在两页
              postLikerJson(userId: 10),
            ], count: 3));
    };
    final container = openLikes();
    await container.read(postLikesProvider(1).future);

    await container.read(postLikesProvider(1).notifier).loadMore();

    final items = container.read(postLikesProvider(1)).value!;
    expect(items.map((item) => item.userId), [9, 10]);
    expect(adapter.log.last.queryParameters, {'limit': 30, 'before': 'page-2'});

    // 没有下一页了:再调 loadMore 不再发请求
    final requestsBefore = adapter.log.length;
    await container.read(postLikesProvider(1).notifier).loadMore();
    expect(adapter.log.length, requestsBefore);
  });

  test('reload 失败 → 错误态;再 reload 成功 → 回到数据态', () async {
    var fail = false;
    adapter.routes['GET /posts/1/likes'] = (options) => fail
        ? jsonError(500, '服务器开小差了')
        : ok(cursorPageJson([postLikerJson(userId: 9)]));
    final container = openLikes();
    await container.read(postLikesProvider(1).future);

    fail = true;
    await container.read(postLikesProvider(1).notifier).reload();
    expect(container.read(postLikesProvider(1)).hasError, isTrue);
    expect(container.read(postLikesProvider(1)).error, isA<ApiException>());

    fail = false;
    await container.read(postLikesProvider(1).notifier).reload();
    final items = container.read(postLikesProvider(1)).value!;
    expect(items.map((item) => item.userId), [9]);
  });

  test('首屏就失败时 loadMore 不补发请求', () async {
    adapter.routes['GET /posts/1/likes'] = (options) => jsonError(500, '出错了');
    final container = openLikes();
    await expectLater(
        container.read(postLikesProvider(1).future), throwsA(isA<ApiException>()));

    await container.read(postLikesProvider(1).notifier).loadMore();

    expect(adapter.log, hasLength(1));
  });
}
