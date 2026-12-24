import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:chatapp_app/core/providers.dart';
import 'package:chatapp_app/features/profile/user_profile_page.dart';
import 'package:chatapp_app/features/square/models.dart';
import 'package:chatapp_app/features/square/post_detail_args.dart';
import 'package:chatapp_app/features/square/post_detail_page.dart';

import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';
import '../../support/heart_theme.dart';
import '../../support/harness.dart';

Future<void> pumpDetail(WidgetTester tester, ScriptedAdapter adapter,
    {required int postId,
    String? initialLocation,
    PostDetailArgs? args}) async {
  SharedPreferences.setMockInitialValues({});
  final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))..httpClientAdapter = adapter;
  final router = GoRouter(
    initialLocation: initialLocation ?? '/posts/$postId',
    routes: [
      GoRoute(
        path: '/home',
        builder: (context, state) => Scaffold(
          body: Center(
            child: TextButton(
              key: const Key('go.detail'),
              onPressed: () => context.push('/posts/$postId'),
              child: const Text('去详情'),
            ),
          ),
        ),
      ),
      GoRoute(
        path: '/posts/:id',
        builder: (context, state) => PostDetailPage(
            postId: int.parse(state.pathParameters['id']!), args: args),
      ),
      GoRoute(
        path: '/posts/:id/likes',
        builder: (context, state) =>
            Scaffold(body: Text('LIKES:${state.pathParameters['id']}')),
      ),
      GoRoute(
        path: '/users/:id',
        builder: (context, state) =>
            UserProfilePage(userId: int.parse(state.pathParameters['id']!)),
      ),
    ],
  );
  await tester.pumpWidget(ProviderScope(
    overrides: [
      baseDioProvider.overrideWithValue(dio),
      refreshDioProvider.overrideWithValue(dio),
    ],
    child: MaterialApp.router(theme: heartTheme, routerConfig: router),
  ));
  await tester.pumpAndSettle();
}

void main() {
  testWidgets('渲染动态与评论,发送后清空并刷新', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /posts/1': (options) =>
          ok(postJson(id: 1, nickname: 'Alice', text: '正文', commentCount: 1)),
      'GET /posts/1/comments': (options) =>
          ok(pageJson([commentJson(id: 5, nickname: 'Bob', text: '好漂亮')])),
      'POST /posts/1/comments': (options) =>
          ok(commentJson(id: 6, nickname: '我', text: '谢谢'), status: 201),
      'GET /presence': (options) => ok({'results': []}),
    });
    await pumpDetail(tester, adapter, postId: 1);
    await tester.pumpAndSettle();

    expect(find.text('正文'), findsOneWidget);
    expect(find.text('好漂亮'), findsOneWidget);

    await tester.enterText(find.byKey(const Key('post.comment.input')), '谢谢');
    await tester.tap(find.byKey(const Key('post.comment.send')));
    await tester.pumpAndSettle();
    expect(adapter.log.where((r) => r.method == 'POST' && r.path == '/posts/1/comments'),
        hasLength(1));
    expect(
        tester
            .widget<TextField>(find.byKey(const Key('post.comment.input')))
            .controller!
            .text,
        '');
  });

  testWidgets('顶栏:标题居中 + 返回键存在', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /posts/1': (options) =>
          ok(postJson(id: 1, nickname: 'Alice', text: '正文')),
      'GET /posts/1/comments': (options) => ok(pageJson([])),
    });
    await pumpDetail(tester, adapter, postId: 1);
    await tester.pumpAndSettle();

    expect(find.text('动态详情'), findsOneWidget);
    expect(find.byKey(const Key('post.back')), findsOneWidget);
  });

  testWidgets('空评论:一句居中提示(spec §5)', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /posts/1': (options) =>
          ok(postJson(id: 1, nickname: 'Alice', text: '正文')),
      'GET /posts/1/comments': (options) => ok(pageJson([])),
    });
    await pumpDetail(tester, adapter, postId: 1);
    await tester.pumpAndSettle();

    expect(find.text('还没有评论，来说点什么'), findsOneWidget);
  });

  testWidgets('动态不存在 → 「这条动态已被删除」+ 返回(spec §5)', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /posts/404': (options) => jsonError(404, '动态不存在'),
    });
    await pumpDetail(tester, adapter, postId: 404);
    await tester.pumpAndSettle();
    expect(find.text('这条动态已被删除'), findsOneWidget);
    expect(find.byKey(const Key('post.deleted.back')), findsOneWidget);
  });

  testWidgets('点评论者头像打开公开资料页', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /posts/1': (options) =>
          ok(postJson(id: 1, authorId: 9, nickname: 'Alice', text: '正文')),
      'GET /posts/1/comments': (options) =>
          ok(pageJson([commentJson(id: 5, authorId: 11, nickname: 'Bob', text: '好漂亮')])),
      'GET /users/11': (options) => ok(publicProfileJson(userId: 11, nickname: 'Bob')),
      'GET /presence': (options) => ok({'results': []}),
    });
    await pumpDetail(tester, adapter, postId: 1);
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('post.comment.avatar.5')));
    await tester.pumpAndSettle();

    expect(find.byType(UserProfilePage), findsOneWidget);
    expect(find.text('ID:u11'), findsOneWidget);
  });

  testWidgets('点评论者昵称打开公开资料页', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /posts/1': (options) =>
          ok(postJson(id: 1, authorId: 9, nickname: 'Alice', text: '正文')),
      'GET /posts/1/comments': (options) =>
          ok(pageJson([commentJson(id: 5, authorId: 11, nickname: 'Bob', text: '好漂亮')])),
      'GET /users/11': (options) => ok(publicProfileJson(userId: 11, nickname: 'Bob')),
      'GET /presence': (options) => ok({'results': []}),
    });
    await pumpDetail(tester, adapter, postId: 1);
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('post.comment.nickname.5')));
    await tester.pumpAndSettle();

    expect(find.byType(UserProfilePage), findsOneWidget);
  });

  testWidgets('点自己的评论不打开资料页', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) => ok(profileJson(nickname: '小明', userId: 7)),
      'GET /posts/1': (options) =>
          ok(postJson(id: 1, authorId: 9, nickname: 'Alice', text: '正文')),
      'GET /posts/1/comments': (options) =>
          ok(pageJson([commentJson(id: 5, authorId: 7, nickname: '小明', text: '我评的')])),
      'GET /presence': (options) => ok({'results': []}),
    });
    await pumpDetail(tester, adapter, postId: 1);
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('post.comment.avatar.5')));
    await tester.pumpAndSettle();

    expect(find.byType(UserProfilePage), findsNothing);
  });

  testWidgets('楼层:内嵌前两条回复 + 查看全部按钮', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /posts/1': (options) => ok(postJson(id: 1, text: '正文', commentCount: 3)),
      'GET /posts/1/comments': (options) => ok(pageJson([
            commentJson(
              id: 5,
              nickname: 'Bob',
              text: '一楼',
              replyCount: 3,
              replies: [
                commentJson(
                    id: 6,
                    nickname: 'Carol',
                    text: '回复一',
                    parentId: 5,
                    replyTo: replyToJson(userId: 9, nickname: 'Bob')),
                commentJson(
                    id: 7,
                    nickname: 'Dave',
                    text: '回复二',
                    parentId: 5,
                    replyTo: replyToJson(userId: 9, nickname: 'Bob')),
              ],
            ),
          ])),
      'GET /presence': (options) => ok({'results': []}),
    });
    await pumpDetail(tester, adapter, postId: 1);
    await tester.pumpAndSettle();

    expect(find.textContaining('回复一'), findsOneWidget);
    expect(find.textContaining('回复二'), findsOneWidget);
    expect(find.textContaining('回复 @Bob'), findsWidgets);
    expect(find.byKey(const Key('post.comment.replies.more.5')), findsOneWidget);
  });

  testWidgets('点「回复」进入回复态,发送带 parent_id', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /posts/1': (options) => ok(postJson(id: 1, text: '正文', commentCount: 1)),
      'GET /posts/1/comments': (options) => ok(pageJson([
            commentJson(id: 5, nickname: 'Bob', text: '一楼'),
          ])),
      'POST /posts/1/comments': (options) =>
          ok(commentJson(id: 8, nickname: '我', text: '回你', parentId: 5), status: 201),
      'GET /presence': (options) => ok({'results': []}),
    });
    await pumpDetail(tester, adapter, postId: 1);
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('post.comment.reply.5')));
    await tester.pumpAndSettle();
    expect(find.textContaining('回复 @Bob'), findsWidgets);

    await tester.enterText(find.byKey(const Key('post.comment.input')), '回你');
    await tester.tap(find.byKey(const Key('post.comment.send')));
    await tester.pumpAndSettle();

    final sent = adapter.log
        .firstWhere((r) => r.method == 'POST' && r.path == '/posts/1/comments');
    expect(sent.data, {'text': '回你', 'parent_id': 5});
  });

  testWidgets('删除自己的评论需二次确认', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) => ok(profileJson(nickname: '小明', userId: 7)),
      'GET /posts/1': (options) => ok(postJson(id: 1, text: '正文', commentCount: 1)),
      'GET /posts/1/comments': (options) => ok(pageJson([
            commentJson(id: 5, authorId: 7, nickname: '小明', text: '我评的'),
          ])),
      'DELETE /posts/1/comments/5': (options) async => ResponseBody.fromString('', 204),
      'GET /presence': (options) => ok({'results': []}),
    });
    await pumpDetail(tester, adapter, postId: 1);
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('post.comment.delete.5')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('post.comment.delete.confirm')));
    await tester.pumpAndSettle();

    expect(adapter.log.where((r) => r.method == 'DELETE' && r.path == '/posts/1/comments/5'),
        hasLength(1));
  });

  testWidgets('发评论失败:输入条下方给后端文案,草稿不丢', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /posts/1': (options) => ok(postJson(id: 1, text: '正文')),
      'GET /posts/1/comments': (options) => ok(pageJson([])),
      'POST /posts/1/comments': (options) => jsonError(500, '评论发不出去'),
      'GET /presence': (options) => ok({'results': []}),
    });
    await pumpDetail(tester, adapter, postId: 1);

    await tester.enterText(find.byKey(const Key('post.comment.input')), '看看');
    await tester.tap(find.byKey(const Key('post.comment.send')));
    await tester.pumpAndSettle();

    expect(find.text('评论发不出去'), findsOneWidget);
    // 失败不静默丢草稿:输入框里还是刚才那句话
    expect(
        tester
            .widget<TextField>(find.byKey(const Key('post.comment.input')))
            .controller!
            .text,
        '看看');
  });

  testWidgets('点赞失败:Toast 提示后端文案,计数与状态回到原样', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /posts/1': (options) =>
          ok(postJson(id: 1, text: '正文', likeCount: 2, likedByMe: false)),
      'GET /posts/1/comments': (options) => ok(pageJson([])),
      'POST /posts/1/like': (options) => jsonError(500, '点不了赞'),
      'GET /presence': (options) => ok({'results': []}),
    });
    await pumpDetail(tester, adapter, postId: 1);

    await tester.tap(find.byKey(const Key('post.like.1')));
    await tester.pumpAndSettle();

    expect(find.text('点不了赞'), findsOneWidget);
    expect(find.text('2'), findsOneWidget); // 计数回滚,没有被乐观更新留在 3
    await drainToast(tester);
  });

  testWidgets('菜单收藏 / 取消收藏:乐观翻转 + Toast + 对应 HTTP 方法', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /posts/1': (options) => ok(postJson(id: 1, text: '正文', isFavorited: false)),
      'GET /posts/1/comments': (options) => ok(pageJson([])),
      'POST /posts/1/favorite': (options) => ok({}, status: 204),
      'DELETE /posts/1/favorite': (options) => ok({}, status: 204),
      'GET /presence': (options) => ok({'results': []}),
    });
    await pumpDetail(tester, adapter, postId: 1);

    await tester.tap(find.byKey(const Key('post.more.1')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('post.menu.favorite')));
    await tester.pumpAndSettle();

    expect(
        adapter.log.where((r) => r.method == 'POST' && r.path == '/posts/1/favorite'),
        hasLength(1));
    expect(find.text('已收藏'), findsOneWidget);
    await drainToast(tester);

    await tester.tap(find.byKey(const Key('post.more.1')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('post.menu.favorite')));
    await tester.pumpAndSettle();

    expect(
        adapter.log.where(
            (r) => r.method == 'DELETE' && r.path == '/posts/1/favorite'),
        hasLength(1));
    expect(find.text('已取消收藏'), findsOneWidget);
    await drainToast(tester);
  });

  testWidgets('收藏失败:回滚到未收藏并提示后端文案', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /posts/1': (options) => ok(postJson(id: 1, text: '正文', isFavorited: false)),
      'GET /posts/1/comments': (options) => ok(pageJson([])),
      'POST /posts/1/favorite': (options) => jsonError(500, '收藏失败'),
      'GET /presence': (options) => ok({'results': []}),
    });
    await pumpDetail(tester, adapter, postId: 1);

    await tester.tap(find.byKey(const Key('post.more.1')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('post.menu.favorite')));
    await tester.pumpAndSettle();

    expect(find.text('收藏失败'), findsOneWidget);
    // 菜单标签仍是「收藏」(= 未收藏),不是乐观翻转后的「取消收藏」
    await tester.tap(find.byKey(const Key('post.more.1')));
    await tester.pumpAndSettle();
    expect(find.text('取消收藏'), findsNothing);
    await drainToast(tester);
  });

  testWidgets('删除自己的动态:确认后 DELETE 并退回上一页', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) => ok(profileJson(nickname: '小明', userId: 7)),
      'GET /posts/1': (options) => ok(postJson(id: 1, authorId: 7, text: '我的')),
      'GET /posts/1/comments': (options) => ok(pageJson([])),
      'DELETE /posts/1': (options) => ok({}, status: 204),
      'GET /presence': (options) => ok({'results': []}),
    });
    await pumpDetail(tester, adapter, postId: 1, initialLocation: '/home');
    await tester.tap(find.byKey(const Key('go.detail')));
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('post.more.1')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('post.menu.delete')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('post.delete.confirm')));
    await tester.pumpAndSettle();

    expect(adapter.log.where((r) => r.method == 'DELETE' && r.path == '/posts/1'),
        hasLength(1));
    expect(find.text('去详情'), findsOneWidget); // 已经 pop 回上一页
  });

  testWidgets('删除评论失败:Toast 提示后端文案', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) => ok(profileJson(nickname: '小明', userId: 7)),
      'GET /posts/1': (options) => ok(postJson(id: 1, text: '正文', commentCount: 1)),
      'GET /posts/1/comments': (options) => ok(pageJson([
            commentJson(id: 5, authorId: 7, nickname: '小明', text: '我评的'),
          ])),
      'DELETE /posts/1/comments/5': (options) => jsonError(500, '删不掉'),
      'GET /presence': (options) => ok({'results': []}),
    });
    await pumpDetail(tester, adapter, postId: 1);

    await tester.tap(find.byKey(const Key('post.comment.delete.5')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('post.comment.delete.confirm')));
    await tester.pumpAndSettle();

    expect(find.text('删不掉'), findsOneWidget);
    await drainToast(tester);
  });

  testWidgets('详情加载失败(非 404):「加载失败」+ 重试;重试成功后出正文', (tester) async {
    var fail = true;
    final adapter = ScriptedAdapter({
      'GET /posts/1': (options) =>
          fail ? jsonError(500, '服务器开小差了') : ok(postJson(id: 1, text: '正文')),
      'GET /posts/1/comments': (options) => ok(pageJson([])),
      'GET /presence': (options) => ok({'results': []}),
    });
    await pumpDetail(tester, adapter, postId: 1);

    expect(find.text('加载失败'), findsOneWidget);
    expect(find.byKey(const Key('post.retry')), findsOneWidget);

    fail = false;
    await tester.tap(find.byKey(const Key('post.retry')));
    await tester.pumpAndSettle();

    expect(find.text('正文'), findsOneWidget);
  });

  testWidgets('404 的「返回」按钮退回上一页', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /posts/1': (options) => jsonError(404, '动态不存在'),
      'GET /presence': (options) => ok({'results': []}),
    });
    await pumpDetail(tester, adapter, postId: 1, initialLocation: '/home');
    await tester.tap(find.byKey(const Key('go.detail')));
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('post.deleted.back')));
    await tester.pumpAndSettle();

    expect(find.text('去详情'), findsOneWidget);
  });

  testWidgets('回复态点 × 取消回复', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /posts/1': (options) => ok(postJson(id: 1, text: '正文', commentCount: 1)),
      'GET /posts/1/comments': (options) =>
          ok(pageJson([commentJson(id: 5, nickname: 'Bob', text: '一楼')])),
      'GET /presence': (options) => ok({'results': []}),
    });
    await pumpDetail(tester, adapter, postId: 1);

    await tester.tap(find.byKey(const Key('post.comment.reply.5')));
    await tester.pumpAndSettle();
    expect(find.textContaining('回复 @Bob'), findsWidgets);

    await tester.tap(find.byKey(const Key('post.comment.reply.cancel')));
    await tester.pumpAndSettle();

    expect(find.textContaining('回复 @Bob'), findsNothing);
  });

  testWidgets('输入框回车即发送', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /posts/1': (options) => ok(postJson(id: 1, text: '正文')),
      'GET /posts/1/comments': (options) => ok(pageJson([])),
      'POST /posts/1/comments': (options) =>
          ok(commentJson(id: 6, nickname: '我', text: '回车发'), status: 201),
      'GET /presence': (options) => ok({'results': []}),
    });
    await pumpDetail(tester, adapter, postId: 1);

    await tester.enterText(find.byKey(const Key('post.comment.input')), '回车发');
    await tester.testTextInput.receiveAction(TextInputAction.done);
    await tester.pumpAndSettle();

    expect(
        adapter.log.where((r) => r.method == 'POST' && r.path == '/posts/1/comments'),
        hasLength(1));
  });

  testWidgets('点赞数字区 → 点赞列表;作者头像 → 公开资料页', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /posts/1': (options) =>
          ok(postJson(id: 1, authorId: 9, nickname: 'Alice', text: '正文', likeCount: 3)),
      'GET /posts/1/comments': (options) => ok(pageJson([])),
      'GET /users/9': (options) => ok(publicProfileJson(userId: 9, nickname: 'Alice')),
      'GET /presence': (options) => ok({'results': []}),
    });
    await pumpDetail(tester, adapter, postId: 1);

    await tester.tap(find.byKey(const Key('post.likeCount.1')));
    await tester.pumpAndSettle();
    expect(find.text('LIKES:1'), findsOneWidget);

    tester.state<NavigatorState>(find.byType(Navigator)).pop();
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('post.avatar.1')));
    await tester.pumpAndSettle();
    expect(find.byType(UserProfilePage), findsOneWidget);
  });

  testWidgets('带着「点评论钮进入」的载荷:焦点直接落进输入框', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /posts/1': (options) => ok(postJson(id: 1, text: '正文')),
      'GET /posts/1/comments': (options) => ok(pageJson([])),
      'GET /presence': (options) => ok({'results': []}),
    });
    await pumpDetail(tester, adapter,
        postId: 1,
        args: PostDetailArgs(
          seed: Post.fromJson(postJson(id: 1, text: '正文')),
          focusComment: true,
        ));

    expect(
      tester
          .widget<TextField>(find.byKey(const Key('post.comment.input')))
          .focusNode!
          .hasFocus,
      isTrue,
    );
  });

  testWidgets('评论加载失败:给后端文案 + 「重试」;重试成功后出评论', (tester) async {
    var fail = true;
    final adapter = ScriptedAdapter({
      'GET /posts/1': (options) => ok(postJson(id: 1, text: '正文', commentCount: 1)),
      'GET /posts/1/comments': (options) => fail
          ? jsonError(500, '评论拉不下来')
          : ok(pageJson([commentJson(id: 5, nickname: 'Bob', text: '一楼')])),
      'GET /presence': (options) => ok({'results': []}),
    });
    await pumpDetail(tester, adapter, postId: 1);

    expect(find.text('评论拉不下来'), findsOneWidget);
    expect(find.byKey(const Key('post.comments.retry')), findsOneWidget);

    fail = false;
    await tester.tap(find.byKey(const Key('post.comments.retry')));
    await tester.pumpAndSettle();

    expect(find.text('一楼'), findsOneWidget);
  });

  testWidgets('点「查看全部 N 条回复」→ 拉回复接口并原地展开', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /posts/1': (options) => ok(postJson(id: 1, text: '正文', commentCount: 4)),
      'GET /posts/1/comments': (options) => ok(pageJson([
            commentJson(
              id: 5,
              nickname: 'Bob',
              text: '一楼',
              replyCount: 3,
              replies: [
                commentJson(id: 6, nickname: 'Carol', text: '回复一', parentId: 5),
              ],
            ),
          ])),
      'GET /posts/1/comments/5/replies': (options) => ok(pageJson([
            commentJson(id: 6, nickname: 'Carol', text: '回复一', parentId: 5),
            commentJson(id: 7, nickname: 'Dave', text: '回复二', parentId: 5),
            commentJson(id: 8, authorId: 7, nickname: '小明', text: '回复三', parentId: 5),
          ])),
      'GET /users/me': (options) => ok(profileJson(nickname: '小明', userId: 7)),
      'GET /presence': (options) => ok({'results': []}),
    });
    await pumpDetail(tester, adapter, postId: 1);

    expect(find.text('回复二'), findsNothing); // 内嵌只给前两条里的这一条,回复二还没展开
    await tester.tap(find.byKey(const Key('post.comment.replies.more.5')));
    await tester.pumpAndSettle();

    expect(
        adapter.log.where((r) => r.path == '/posts/1/comments/5/replies'), hasLength(1));
    expect(find.textContaining('回复二'), findsOneWidget);
    expect(find.textContaining('回复三'), findsOneWidget);
    // 自己发的回复也能删(楼层展开后 isMine 仍按 userId 判)
    expect(find.byKey(const Key('post.comment.delete.8')), findsOneWidget);
    expect(find.byKey(const Key('post.comment.delete.6')), findsNothing);
  });

  testWidgets('展开回复失败:就地给后端文案,不崩', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /posts/1': (options) => ok(postJson(id: 1, text: '正文', commentCount: 4)),
      'GET /posts/1/comments': (options) => ok(pageJson([
            commentJson(
              id: 5,
              nickname: 'Bob',
              text: '一楼',
              replyCount: 3,
              replies: [commentJson(id: 6, nickname: 'Carol', text: '回复一', parentId: 5)],
            ),
          ])),
      'GET /posts/1/comments/5/replies': (options) => jsonError(500, '回复拉不下来'),
      'GET /presence': (options) => ok({'results': []}),
    });
    await pumpDetail(tester, adapter, postId: 1);

    await tester.tap(find.byKey(const Key('post.comment.replies.more.5')));
    await tester.pumpAndSettle();

    expect(find.text('回复拉不下来'), findsOneWidget);
  });
}
