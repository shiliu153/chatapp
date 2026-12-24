import 'dart:async';

import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:chatapp_app/core/api_exception.dart';
import 'package:chatapp_app/core/providers.dart';
import 'package:chatapp_app/features/square/post_detail_controller.dart';

import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

/// 动态详情 / 评论 / 回复三个控制器的写路径:
/// 乐观更新(先改本地再发请求)、失败回滚并抛出、无数据时不发请求。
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

  /// 起详情页状态并等第一页落地;autoDispose 的 provider 必须先挂监听。
  Future<ProviderContainer> openDetail(Map<String, dynamic> post) async {
    adapter.routes['GET /posts/1'] = (options) => ok(post);
    final container = makeContainer();
    addTearDown(container.dispose);
    final subscription =
        container.listen(postDetailProvider(1), (_, _) {}, fireImmediately: true);
    addTearDown(subscription.close);
    await container.read(postDetailProvider(1).future);
    return container;
  }

  test('build 拉取单条动态', () async {
    final container = await openDetail(postJson(id: 1, nickname: 'Alice', text: '正文'));

    final post = container.read(postDetailProvider(1)).value!;
    expect(post.text, '正文');
    expect(post.author.nickname, 'Alice');
  });

  test('toggleLike 乐观翻转:请求未回来时状态已变,成功后保持', () async {
    final container = await openDetail(postJson(id: 1, likeCount: 0));
    final gate = Completer<void>();
    adapter.routes['POST /posts/1/like'] = (options) async {
      await gate.future;
      return ok({}, status: 204);
    };

    final pending = container.read(postDetailProvider(1).notifier).toggleLike();

    // 请求还没返回,界面已经先翻成已赞 + 计数 +1
    final optimistic = container.read(postDetailProvider(1)).value!;
    expect(optimistic.likedByMe, isTrue);
    expect(optimistic.likeCount, 1);

    gate.complete();
    await pending;

    final after = container.read(postDetailProvider(1)).value!;
    expect(after.likedByMe, isTrue);
    expect(after.likeCount, 1);
    expect(adapter.log.where((r) => r.method == 'POST' && r.path == '/posts/1/like'),
        hasLength(1));
  });

  test('已赞的动态再点:走 DELETE,计数 -1', () async {
    final container = await openDetail(
        postJson(id: 1, likeCount: 3, likedByMe: true));
    adapter.routes['DELETE /posts/1/like'] = (options) => ok({}, status: 204);

    await container.read(postDetailProvider(1).notifier).toggleLike();

    final after = container.read(postDetailProvider(1)).value!;
    expect(after.likedByMe, isFalse);
    expect(after.likeCount, 2);
    expect(adapter.log.where((r) => r.method == 'DELETE' && r.path == '/posts/1/like'),
        hasLength(1));
  });

  test('toggleLike 失败 → 回滚到原值并抛 ApiException', () async {
    final container = await openDetail(postJson(id: 1, likeCount: 2));
    adapter.routes['POST /posts/1/like'] =
        (options) => jsonError(500, '服务器开小差了');

    await expectLater(
      container.read(postDetailProvider(1).notifier).toggleLike(),
      throwsA(isA<ApiException>()),
    );

    final after = container.read(postDetailProvider(1)).value!;
    expect(after.likedByMe, isFalse);
    expect(after.likeCount, 2);
  });

  test('toggleFavorite 乐观翻转:收藏 → POST,再点 → DELETE', () async {
    final container = await openDetail(postJson(id: 1, isFavorited: false));
    adapter.routes['POST /posts/1/favorite'] = (options) => ok({}, status: 204);
    adapter.routes['DELETE /posts/1/favorite'] = (options) => ok({}, status: 204);

    await container.read(postDetailProvider(1).notifier).toggleFavorite();
    expect(container.read(postDetailProvider(1)).value!.isFavorited, isTrue);
    expect(
        adapter.log.where((r) => r.method == 'POST' && r.path == '/posts/1/favorite'),
        hasLength(1));

    await container.read(postDetailProvider(1).notifier).toggleFavorite();
    expect(container.read(postDetailProvider(1)).value!.isFavorited, isFalse);
    expect(
        adapter.log.where(
            (r) => r.method == 'DELETE' && r.path == '/posts/1/favorite'),
        hasLength(1));
  });

  test('toggleFavorite 失败 → 回滚并抛 ApiException', () async {
    final container = await openDetail(postJson(id: 1, isFavorited: false));
    adapter.routes['POST /posts/1/favorite'] =
        (options) => jsonError(500, '服务器开小差了');

    await expectLater(
      container.read(postDetailProvider(1).notifier).toggleFavorite(),
      throwsA(isA<ApiException>()),
    );

    expect(container.read(postDetailProvider(1)).value!.isFavorited, isFalse);
  });

  test('详情没加载出来(错误态)时 toggle 直接返回,不发写请求', () async {
    adapter.routes['GET /posts/1'] = (options) => jsonError(404, '动态不存在');
    final container = makeContainer();
    addTearDown(container.dispose);
    final subscription =
        container.listen(postDetailProvider(1), (_, _) {}, fireImmediately: true);
    addTearDown(subscription.close);
    await expectLater(
        container.read(postDetailProvider(1).future), throwsA(isA<ApiException>()));

    await container.read(postDetailProvider(1).notifier).toggleLike();
    await container.read(postDetailProvider(1).notifier).toggleFavorite();

    expect(adapter.log.where((r) => r.method == 'POST' || r.method == 'DELETE'),
        isEmpty);
  });

  test('CommentsController.send 回复带 parent_id;顶级评论不带该键', () async {
    adapter.routes['GET /posts/1/comments'] = (options) => ok(pageJson([]));
    adapter.routes['POST /posts/1/comments'] =
        (options) => ok(commentJson(id: 6, text: '回你'), status: 201);
    final container = makeContainer();
    addTearDown(container.dispose);
    final subscription = container.listen(commentsProvider(1), (_, _) {},
        fireImmediately: true);
    addTearDown(subscription.close);
    await container.read(commentsProvider(1).future);

    await container.read(commentsProvider(1).notifier).send('回你', parentId: 5);
    await container.read(commentsProvider(1).notifier).send('顶楼');

    final posts = adapter.log
        .where((r) => r.method == 'POST' && r.path == '/posts/1/comments')
        .toList();
    expect(posts, hasLength(2));
    expect(posts[0].data, {'text': '回你', 'parent_id': 5});
    expect(posts[1].data, {'text': '顶楼'});
  });

  test('CommentsController.delete 打到评论子路径', () async {
    adapter.routes['GET /posts/1/comments'] = (options) => ok(pageJson([]));
    adapter.routes['DELETE /posts/1/comments/5'] = (options) => ok({}, status: 204);
    final container = makeContainer();
    addTearDown(container.dispose);
    final subscription = container.listen(commentsProvider(1), (_, _) {},
        fireImmediately: true);
    addTearDown(subscription.close);
    await container.read(commentsProvider(1).future);

    await container.read(commentsProvider(1).notifier).delete(5);

    expect(
        adapter.log.where(
            (r) => r.method == 'DELETE' && r.path == '/posts/1/comments/5'),
        hasLength(1));
  });

  test('RepliesController 拉某条评论下的回复列表', () async {
    adapter.routes['GET /posts/1/comments/5/replies'] = (options) => ok(pageJson([
          commentJson(id: 6, nickname: 'Carol', text: '回复一', parentId: 5),
          commentJson(id: 7, nickname: 'Dave', text: '回复二', parentId: 5),
        ]));
    final container = makeContainer();
    addTearDown(container.dispose);
    final key = (postId: 1, commentId: 5);
    final subscription = container.listen(repliesProvider(key), (_, _) {},
        fireImmediately: true);
    addTearDown(subscription.close);

    final items = await container.read(repliesProvider(key).future);

    expect(items.map((item) => item.text), ['回复一', '回复二']);
    expect(adapter.log.last.path, '/posts/1/comments/5/replies');
  });
}
