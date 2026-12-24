import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/features/square/my_posts_page.dart';

import '../../support/harness.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

const _loggedIn = {'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 7};

void main() {
  testWidgets('从「我的」进我的动态,删除后行消失', (tester) async {
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) => ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson(nickname: '小明')),
      'GET /posts': (options) => ok(pageJson([])),
      'GET /posts/mine': (options) => ok(pageJson([
            postJson(id: 7, authorId: 7, nickname: '小明', text: '我发的'),
          ])),
      'DELETE /posts/7': (options) => ok({}, status: 204),
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await pumpFrames(tester); // 广场空态涟漪在 IndexedStack 隐藏页一直跑,禁 settle
    await tester.tap(navTab('我'));
    await pumpFrames(tester);

    await tapMyProfileEntry(tester, const Key('my.row.posts'), frames: true);
    expect(find.text('我发的'), findsOneWidget);

    await tester.tap(find.byKey(const Key('post.more.7')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('post.menu.delete')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('post.delete.confirm')));
    await tester.pumpAndSettle();
    await tester.pump(const Duration(seconds: 3)); // AppToast「已删除」Timer 收尾

    expect(adapter.log.where((r) => r.method == 'DELETE' && r.path == '/posts/7'),
        hasLength(1));
    expect(find.text('我发的'), findsNothing);
    await drainToast(tester); // 删除成功弹 AppToast「已删除」
  });

  testWidgets('顶栏:标题与返回键存在', (tester) async {
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) => ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson(nickname: '小明')),
      'GET /posts': (options) => ok(pageJson([])),
      'GET /posts/mine': (options) => ok(pageJson([
            postJson(id: 7, authorId: 7, nickname: '小明', text: '我发的'),
          ])),
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await pumpFrames(tester); // 广场空态涟漪在隐藏页一直跑
    await tester.tap(navTab('我'));
    await pumpFrames(tester);
    await tapMyProfileEntry(tester, const Key('my.row.posts'), frames: true);

    expect(find.text('我的动态'), findsOneWidget);
    expect(find.byKey(const Key('myPosts.back')), findsOneWidget);
  });

  testWidgets('空列表:提示 + 去发布按钮进发布页', (tester) async {
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) => ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson(nickname: '小明')),
      'GET /posts': (options) => ok(pageJson([])),
      'GET /posts/mine': (options) => ok(pageJson([])),
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await pumpFrames(tester); // 广场空态涟漪在 IndexedStack 隐藏页一直跑,禁 settle
    await tester.tap(navTab('我'));
    await pumpFrames(tester);

    await tapMyProfileEntry(tester, const Key('my.row.posts'), frames: true);
    expect(find.text('还没发过动态'), findsOneWidget);

    await tester.tap(find.byKey(const Key('myPosts.compose')));
    await tester.pumpAndSettle();
    expect(find.text('发布动态'), findsOneWidget);
  });

  testWidgets('加载失败:「加载失败」+ 重试;重试成功后出列表', (tester) async {
    var fail = true;
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) => ok(profileJson(nickname: '小明', userId: 7)),
      'GET /posts/mine': (options) => fail
          ? jsonError(500, '动态拉不下来')
          : ok(cursorPageJson([postJson(id: 7, authorId: 7, nickname: '小明', text: '我发的')])),
    });
    await pumpPage(tester, adapter, const MyPostsPage(), prefs: _loggedIn);
    await tester.pumpAndSettle();

    expect(find.text('加载失败'), findsOneWidget);
    expect(find.byKey(const Key('myPosts.retry')), findsOneWidget);

    fail = false;
    await tester.tap(find.byKey(const Key('myPosts.retry')));
    await tester.pumpAndSettle();

    expect(find.text('我发的'), findsOneWidget);
  });

  testWidgets('删除失败:Toast 提示后端文案,行还在', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) => ok(profileJson(nickname: '小明', userId: 7)),
      'GET /posts/mine': (options) => ok(cursorPageJson(
          [postJson(id: 7, authorId: 7, nickname: '小明', text: '我发的')])),
      'DELETE /posts/7': (options) => jsonError(500, '删不掉'),
    });
    await pumpPage(tester, adapter, const MyPostsPage(), prefs: _loggedIn);
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('post.more.7')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('post.menu.delete')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('post.delete.confirm')));
    await tester.pumpAndSettle();

    expect(find.text('删不掉'), findsOneWidget);
    expect(find.text('我发的'), findsOneWidget);
    await drainToast(tester);
  });

  testWidgets('自己的动态也能收藏:乐观翻转 + Toast;失败回滚', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) => ok(profileJson(nickname: '小明', userId: 7)),
      'GET /posts/mine': (options) => ok(cursorPageJson(
          [postJson(id: 7, authorId: 7, nickname: '小明', text: '我发的')])),
      'POST /posts/7/favorite': (options) => ok({}, status: 204),
      'DELETE /posts/7/favorite': (options) => ok({}, status: 204),
    });
    await pumpPage(tester, adapter, const MyPostsPage(), prefs: _loggedIn);
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('post.more.7')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('收藏'));
    await tester.pumpAndSettle();
    expect(find.text('已收藏'), findsOneWidget);
    expect(adapter.log.where((r) => r.method == 'POST' && r.path == '/posts/7/favorite'),
        hasLength(1));
    await drainToast(tester);

    await tester.tap(find.byKey(const Key('post.more.7')));
    await tester.pumpAndSettle();
    expect(find.text('取消收藏'), findsOneWidget);
    await tester.tap(find.text('取消收藏'));
    await tester.pumpAndSettle();
    expect(find.text('已取消收藏'), findsOneWidget);
    await drainToast(tester);

    // 再点一次收藏,这次让它失败 → 回滚成「收藏」(菜单标签不留在已收藏态)
    adapter.routes['POST /posts/7/favorite'] = (options) => jsonError(500, '收藏失败');
    await tester.tap(find.byKey(const Key('post.more.7')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('收藏'));
    await tester.pumpAndSettle();
    expect(find.text('收藏失败'), findsOneWidget);
    await drainToast(tester);

    await tester.tap(find.byKey(const Key('post.more.7')));
    await tester.pumpAndSettle();
    expect(find.text('取消收藏'), findsNothing);
  });

  testWidgets('列表滚到近底部 → 带游标拉下一页', (tester) async {
    var calls = 0;
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) => ok(profileJson(nickname: '小明', userId: 7)),
      'GET /posts/mine': (options) {
        calls += 1;
        return calls == 1
            ? ok(cursorPageJson([
                for (var i = 1; i <= 6; i++)
                  postJson(id: i, authorId: 7, nickname: '小明', text: '我的 $i'),
              ], hasMore: true, count: 7, cursor: 'page-2'))
            : ok(cursorPageJson(
                [postJson(id: 7, authorId: 7, nickname: '小明', text: '我的 7')],
                count: 7));
      },
    });
    await pumpPage(tester, adapter, const MyPostsPage(), prefs: _loggedIn);
    await tester.pumpAndSettle();

    await tester.drag(find.byKey(const Key('myPosts.list')), const Offset(0, -2000));
    await tester.pumpAndSettle();

    expect(calls, 2);
    expect(adapter.log.last.queryParameters, {'limit': 20, 'before': 'page-2'});
  });
}
