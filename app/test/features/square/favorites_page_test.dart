import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/features/square/favorites_page.dart';

import '../../support/harness.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

const _loggedIn = {'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 7};

ScriptedAdapter _adapter(Map<String, dynamic> favoritesPage) => ScriptedAdapter({
      'POST /auth/token/refresh': (options) => ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson(nickname: '小明')),
      'GET /posts': (options) => ok(pageJson([postJson(id: 1, text: '广场的')])),
      'GET /presence': (options) => ok({'results': []}),
      'GET /feed/favorites': (options) => ok(favoritesPage),
    });

/// 走到「我的 → 我的收藏」。
///
/// 「我的收藏」紧挨「我的动态」,在 800×600 的测试窗口里会压在悬浮底栏下面:
/// `ensureVisible` 只保证「在视口内」,底栏是浮在 body 之上的,所以要再往上滚一点
/// 才能拿到真实指针(真机上点被底栏盖住的行同样是点不动的)。
Future<void> _openFavorites(WidgetTester tester) async {
  await tester.tap(navTab('我'));
  await tester.pumpAndSettle();
  await tapMyProfileEntry(tester, const Key('my.row.favorites'));
}

/// 我的收藏:入口在「我的」页里「我的动态」旁边;取消收藏后该行必须消失
/// (服务端已把它移出收藏,本地留着就是假状态)。
void main() {
  testWidgets('我的收藏:取消收藏后行消失并提示', (tester) async {
    final adapter = _adapter(cursorPageJson([
      postJson(id: 9, authorId: 12, nickname: '小雨12', text: '收藏的', isFavorited: true),
    ]));
    adapter.routes['DELETE /posts/9/favorite'] = (options) => ok({}, status: 204);

    await pumpApp(tester, adapter, prefs: _loggedIn);
    await tester.pumpAndSettle();
    await _openFavorites(tester);

    expect(find.text('我的收藏'), findsWidgets); // 顶栏标题
    expect(find.byKey(const Key('favorites.list')), findsOneWidget);
    expect(find.text('收藏的'), findsOneWidget);

    await tester.tap(find.byKey(const Key('post.more.9')));
    await tester.pumpAndSettle();
    // 已收藏 → 菜单项是「取消收藏」
    expect(find.text('取消收藏'), findsOneWidget);
    await tester.tap(find.text('取消收藏'));
    await tester.pumpAndSettle();

    expect(
        adapter.log.where((r) => r.method == 'DELETE' && r.path == '/posts/9/favorite'),
        hasLength(1));
    expect(find.text('收藏的'), findsNothing);
    expect(find.text('还没有收藏'), findsOneWidget); // 只剩这一条,取消后就空了
    expect(find.text('已取消收藏'), findsOneWidget);

    await drainToast(tester);
  });

  testWidgets('收藏列表为空:空态文案,不崩', (tester) async {
    final adapter = _adapter(cursorPageJson([]));

    await pumpApp(tester, adapter, prefs: _loggedIn);
    await tester.pumpAndSettle();
    await _openFavorites(tester);

    expect(find.byKey(const Key('favorites.empty')), findsOneWidget);
    expect(find.text('还没有收藏'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('加载失败:给「加载失败」+ 重试;重试成功后出列表', (tester) async {
    var fail = true;
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) => ok(profileJson(nickname: '小明', userId: 7)),
      'GET /feed/favorites': (options) => fail
          ? jsonError(500, '收藏拉不下来')
          : ok(cursorPageJson([postJson(id: 9, text: '收藏的', isFavorited: true)])),
    });
    await pumpPage(tester, adapter, const FavoritesPage(), prefs: _loggedIn);
    await tester.pumpAndSettle();

    expect(find.text('加载失败'), findsOneWidget);
    expect(find.byKey(const Key('favorites.retry')), findsOneWidget);

    fail = false;
    await tester.tap(find.byKey(const Key('favorites.retry')));
    await tester.pumpAndSettle();

    expect(find.text('收藏的'), findsOneWidget);
  });

  testWidgets('取消收藏失败:Toast 提示后端文案,条目还在', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) => ok(profileJson(nickname: '小明', userId: 7)),
      'GET /feed/favorites': (options) => ok(cursorPageJson([
            postJson(id: 9, authorId: 12, nickname: '小雨12', text: '收藏的',
                isFavorited: true),
          ])),
      'DELETE /posts/9/favorite': (options) => jsonError(500, '取消失败'),
    });
    await pumpPage(tester, adapter, const FavoritesPage(), prefs: _loggedIn);
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('post.more.9')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('取消收藏'));
    await tester.pumpAndSettle();

    expect(find.text('取消失败'), findsOneWidget);
    expect(find.text('收藏的'), findsOneWidget); // 回滚后仍留在收藏列表里
    await drainToast(tester);
  });

  testWidgets('收藏页里删自己的动态:确认 → DELETE → 列表刷新 + 「已删除」', (tester) async {
    var calls = 0;
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) => ok(profileJson(nickname: '小明', userId: 7)),
      'GET /feed/favorites': (options) {
        calls += 1;
        return calls == 1
            ? ok(cursorPageJson([
                postJson(id: 9, authorId: 7, nickname: '小明', text: '我的收藏',
                    isFavorited: true),
              ]))
            : ok(cursorPageJson([]));
      },
      'DELETE /posts/9': (options) => ok({}, status: 204),
    });
    await pumpPage(tester, adapter, const FavoritesPage(), prefs: _loggedIn);
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('post.more.9')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('post.menu.delete')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('post.delete.confirm')));
    await tester.pumpAndSettle();

    expect(adapter.log.where((r) => r.method == 'DELETE' && r.path == '/posts/9'),
        hasLength(1));
    expect(find.text('已删除'), findsOneWidget);
    expect(find.text('我的收藏'), findsWidgets); // 只剩顶栏标题
    expect(calls, 2); // 删除后 reload 了一次
    await drainToast(tester);
  });

  testWidgets('删除失败:Toast 提示后端文案', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) => ok(profileJson(nickname: '小明', userId: 7)),
      'GET /feed/favorites': (options) => ok(cursorPageJson([
            postJson(id: 9, authorId: 7, nickname: '小明', text: '我的收藏',
                isFavorited: true),
          ])),
      'DELETE /posts/9': (options) => jsonError(500, '删不掉'),
    });
    await pumpPage(tester, adapter, const FavoritesPage(), prefs: _loggedIn);
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('post.more.9')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('post.menu.delete')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('post.delete.confirm')));
    await tester.pumpAndSettle();

    expect(find.text('删不掉'), findsOneWidget);
    expect(find.text('我的收藏'), findsWidgets);
    await drainToast(tester);
  });

  testWidgets('列表滚到近底部 → 带游标拉下一页并去重追加', (tester) async {
    var calls = 0;
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) => ok(profileJson(nickname: '小明', userId: 7)),
      'GET /feed/favorites': (options) {
        calls += 1;
        return calls == 1
            ? ok(cursorPageJson([
                for (var i = 1; i <= 6; i++)
                  postJson(id: i, text: '收藏 $i', isFavorited: true),
              ], hasMore: true, count: 7, cursor: 'page-2'))
            : ok(cursorPageJson([
                postJson(id: 6, text: '收藏 6', isFavorited: true), // 重复 id 要去掉
                postJson(id: 7, text: '收藏 7', isFavorited: true),
              ], count: 7));
      },
    });
    await pumpPage(tester, adapter, const FavoritesPage(), prefs: _loggedIn);
    await tester.pumpAndSettle();

    await tester.drag(find.byKey(const Key('favorites.list')), const Offset(0, -2000));
    await tester.pumpAndSettle();

    expect(calls, 2);
    expect(adapter.log.last.queryParameters, {'limit': 20, 'before': 'page-2'});
  });
}
