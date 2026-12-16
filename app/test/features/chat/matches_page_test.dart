import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/im/im_client.dart';

import '../../support/fake_im_client.dart';
import '../../support/harness.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

/// 「我的配对」页(issue #867):入口、全量读取、昵称搜索、刷新失败重试、
/// 解除配对、账号切换、点行进入聊天。
const _loggedIn = {'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 3};

ScriptedAdapter _adapter(Responder matches) => ScriptedAdapter({
      'POST /auth/token/refresh': (options) => ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson()),
      'POST /im/user_sig': (options) => ok({
            'backend': 'self',
            'token': 'tok',
            'ws_url': 'ws://test/im/ws',
            'http_url': 'http://test/im/api',
            'im_user_id': 'u3',
            'expire': 86400,
          }),
      'GET /matches': matches,
      'GET /presence': (options) => ok({'results': []}),
    });

ImConversation _conversation(String peerId, {String? showName}) => ImConversation(
      peerId: peerId,
      unreadCount: 0,
      showName: showName,
      lastMessage: ChatMessage(
        msgId: 'm-$peerId',
        peerId: peerId,
        isSelf: false,
        timestamp: DateTime.now().millisecondsSinceEpoch,
        kind: ChatMessageKind.text,
        text: '在吗',
      ),
    );

/// 起 App → 切到对话 tab。
Future<void> _openChats(WidgetTester tester, ScriptedAdapter adapter,
    {FakeImClient? imClient}) async {
  await pumpApp(tester, adapter, prefs: _loggedIn, imClient: imClient ?? FakeImClient());
  await tester.pumpAndSettle();
  await tester.tap(navTab('对话'));
  await tester.pumpAndSettle();
}

/// 起 App → 对话 tab → 点「我的配对」入口。
Future<void> _openMatches(WidgetTester tester, ScriptedAdapter adapter,
    {FakeImClient? imClient}) async {
  await _openChats(tester, adapter, imClient: imClient);
  await tester.tap(find.byKey(const Key('chats.matches')));
  await tester.pumpAndSettle();
}

/// 在「我的配对」列表上下拉刷新。
Future<void> _pullToRefresh(WidgetTester tester) async {
  await tester.fling(find.byKey(const Key('matches.list')), const Offset(0, 300), 1000);
  await tester.pumpAndSettle();
}

void main() {
  testWidgets('对话首页有「我的配对」入口；从未聊过的人也在名单里', (tester) async {
    var matchCalls = 0;
    final adapter = _adapter((options) {
      matchCalls++;
      return ok(pageJson([matchJson(userId: 9, nickname: '小红')]));
    });
    // 从没聊过:IM 一条会话都没有,配对名单仍要能看到。
    await _openChats(tester, adapter, imClient: FakeImClient());
    final beforeEntry = matchCalls;

    expect(find.byKey(const Key('chats.matches')), findsOneWidget);
    expect(find.text('我的配对'), findsOneWidget);

    await tester.tap(find.byKey(const Key('chats.matches')));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('matches.search')), findsOneWidget);
    expect(find.byKey(const Key('matches.row.u9')), findsOneWidget);
    expect(find.text('小红'), findsOneWidget);
    expect(find.text('配对于 2026-09-10'), findsOneWidget);
    // 进入页面重新拉了一次 GET /matches。
    expect(matchCalls, greaterThan(beforeEntry));
  });

  testWidgets('已删会话仍能在「我的配对」里找到；删除确认框补了找回提示', (tester) async {
    final fake = FakeImClient()..conversations = [_conversation('u9', showName: '小红')];
    final adapter = _adapter(
      (options) => ok(pageJson([matchJson(userId: 9, nickname: '小红')])),
    );
    await _openChats(tester, adapter, imClient: fake);

    await tester.longPress(find.byKey(const Key('chats.tile:u9')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('actionSheet.delete')));
    await tester.pumpAndSettle();

    expect(find.text('删除该会话?'), findsOneWidget);
    expect(find.textContaining('仍可在我的配对中找到对方'), findsOneWidget);

    await tester.tap(find.byKey(const Key('chats.delete.confirm')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('chats.tile:u9')), findsNothing);
    await drainToast(tester);

    await tester.tap(find.byKey(const Key('chats.matches')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('matches.row.u9')), findsOneWidget);
    expect(find.text('小红'), findsOneWidget);
  });

  testWidgets('昵称变更:进入我的配对重新拉 GET /matches,显示新昵称', (tester) async {
    var nickname = '小红';
    final adapter = _adapter(
      (options) => ok(pageJson([matchJson(userId: 9, nickname: nickname)])),
    );
    final fake = FakeImClient()..conversations = [_conversation('u9', showName: '小红')];
    await _openChats(tester, adapter, imClient: fake);
    // 会话列表读的是 matchCache(旧名) —— 它先显示旧名,证明下面换的是新拉的数据。
    expect(find.text('小红'), findsOneWidget);

    // 对方改了昵称:会话缓存里还是旧名,我的配对进页面重新拉应拿到新名。
    nickname = '小红改名';
    await tester.tap(find.byKey(const Key('chats.matches')));
    await tester.pumpAndSettle();

    expect(find.text('小红改名'), findsOneWidget);
    expect(find.text('小红'), findsNothing);
  });

  testWidgets('服务端第二页才出现的人也要读出来(全量读取)', (tester) async {
    final adapter = _adapter((options) {
      final before = options.uri.queryParameters['before'];
      if (before == null) {
        return ok(cursorPageJson(
          [matchJson(userId: 8, nickname: '第一页')],
          hasMore: true,
          cursor: 'c2',
        ));
      }
      return ok(cursorPageJson([matchJson(userId: 9, nickname: '第二页')]));
    });
    await _openMatches(tester, adapter);

    expect(find.text('第一页'), findsOneWidget);
    expect(find.text('第二页'), findsOneWidget);
    expect(
      adapter.log.any((request) => request.uri.queryParameters['before'] == 'c2'),
      isTrue,
    );
  });

  testWidgets('另一端解除配对后,下拉刷新不再出现', (tester) async {
    var matches = [matchJson(userId: 9, nickname: '小红')];
    final adapter = _adapter((options) => ok(pageJson(matches)));
    await _openMatches(tester, adapter);
    expect(find.byKey(const Key('matches.row.u9')), findsOneWidget);

    matches = [];
    await _pullToRefresh(tester);

    expect(find.byKey(const Key('matches.row.u9')), findsNothing);
    expect(find.text('小红'), findsNothing);
    expect(find.byKey(const Key('matches.empty')), findsOneWidget);
    expect(find.text('还没有配对'), findsOneWidget);
  });

  testWidgets('切换账号后,我的配对不露出上一个账号的名单', (tester) async {
    var matches = [matchJson(userId: 9, nickname: '小红')];
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) => ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson()),
      'POST /im/user_sig': (options) => ok({
            'backend': 'self',
            'token': 'tok',
            'ws_url': 'ws://test/im/ws',
            'http_url': 'http://test/im/api',
            'im_user_id': 'u3',
            'expire': 86400,
          }),
      'GET /matches': (options) => ok(pageJson(matches)),
      'GET /presence': (options) => ok({'results': []}),
      'POST /auth/sms/verify': (options) {
        matches = [matchJson(userId: 12, nickname: '小蓝')];
        return ok({'access': 'a3', 'refresh': 'r3', 'is_new_user': false, 'user_id': 8});
      },
    });
    final fake = FakeImClient();
    await _openMatches(tester, adapter, imClient: fake);
    expect(find.text('小红'), findsOneWidget);

    fake.emit(const ImKickedOffline());
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('login.phone')), findsOneWidget);
    await drainToast(tester);

    await tester.enterText(find.byKey(const Key('login.phone')), '13300133002');
    await tester.enterText(find.byKey(const Key('login.code')), '123456');
    await tester.tap(find.byKey(const Key('login.submit')));
    await tester.pumpAndSettle();

    await tester.tap(navTab('对话'));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('chats.matches')));
    await tester.pumpAndSettle();

    expect(find.text('小蓝'), findsOneWidget);
    expect(find.text('小红'), findsNothing);
    expect(find.byKey(const Key('matches.row.u12')), findsOneWidget);
  });

  testWidgets('昵称搜索:忽略大小写与首尾空格;无命中给提示态', (tester) async {
    final adapter = _adapter((options) => ok(pageJson([
          matchJson(userId: 9, nickname: 'Alice'),
          matchJson(userId: 10, nickname: 'bob'),
          matchJson(userId: 11, nickname: '小明'),
        ])));
    await _openMatches(tester, adapter);
    expect(find.byKey(const Key('matches.row.u9')), findsOneWidget);
    expect(find.byKey(const Key('matches.row.u10')), findsOneWidget);
    expect(find.byKey(const Key('matches.row.u11')), findsOneWidget);

    await tester.enterText(find.byKey(const Key('matches.search')), '  ALI  ');
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('matches.row.u9')), findsOneWidget);
    expect(find.byKey(const Key('matches.row.u10')), findsNothing);
    expect(find.byKey(const Key('matches.row.u11')), findsNothing);

    await tester.enterText(find.byKey(const Key('matches.search')), 'BoB');
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('matches.row.u10')), findsOneWidget);
    expect(find.byKey(const Key('matches.row.u9')), findsNothing);

    await tester.enterText(find.byKey(const Key('matches.search')), '不存在');
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('matches.noResults')), findsOneWidget);
    expect(find.text('没找到符合条件的配对'), findsOneWidget);

    await tester.enterText(find.byKey(const Key('matches.search')), '   ');
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('matches.row.u9')), findsOneWidget);
    expect(find.byKey(const Key('matches.row.u10')), findsOneWidget);
    expect(find.byKey(const Key('matches.row.u11')), findsOneWidget);
  });

  testWidgets('加载失败给可重试错误态,不是「还没有配对」;重试后恢复', (tester) async {
    var fail = true;
    final adapter = _adapter((options) {
      if (fail) return jsonError(500, '服务端开小差了');
      return ok(pageJson([matchJson(userId: 9, nickname: '小红')]));
    });
    await _openMatches(tester, adapter);

    expect(find.byKey(const Key('matches.retry')), findsOneWidget);
    expect(find.text('服务端开小差了'), findsOneWidget);
    expect(find.byKey(const Key('matches.empty')), findsNothing);
    expect(find.text('还没有配对'), findsNothing);

    fail = false;
    await tester.tap(find.byKey(const Key('matches.retry')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('matches.row.u9')), findsOneWidget);
    expect(find.text('小红'), findsOneWidget);
  });

  testWidgets('下拉刷新失败 → 错误态;点重试恢复列表', (tester) async {
    var fail = false;
    final adapter = _adapter((options) {
      if (fail) return jsonError(500, '刷新失败了');
      return ok(pageJson([matchJson(userId: 9, nickname: '小红')]));
    });
    await _openMatches(tester, adapter);
    expect(find.byKey(const Key('matches.row.u9')), findsOneWidget);

    fail = true;
    await _pullToRefresh(tester);
    expect(find.byKey(const Key('matches.retry')), findsOneWidget);
    expect(find.text('刷新失败了'), findsOneWidget);
    expect(find.text('还没有配对'), findsNothing);

    fail = false;
    await tester.tap(find.byKey(const Key('matches.retry')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('matches.row.u9')), findsOneWidget);
  });

  testWidgets('点一行进入与 TA 的聊天页', (tester) async {
    final adapter = _adapter(
      (options) => ok(pageJson([matchJson(userId: 9, nickname: '小红')])),
    );
    await _openMatches(tester, adapter);

    await tester.tap(find.byKey(const Key('matches.row.u9')));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('chat.input')), findsOneWidget);
    expect(find.byKey(const Key('chat.title')), findsOneWidget);
    expect(find.text('小红'), findsOneWidget);
  });
}
