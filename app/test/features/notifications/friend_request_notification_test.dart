import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:chatapp_app/core/ui/ember_ui.dart';
import 'package:chatapp_app/features/chat/chat_page.dart';
import 'package:chatapp_app/features/friends/requests_page.dart';
import 'package:chatapp_app/features/notifications/notifications_page.dart';

import '../../support/fake_im_client.dart';
import '../../support/harness.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

/// 好友申请通知直达收件箱(#873)。
///
/// 口径与 Web #842 一致:好友申请通知的 `target.kind` 也是 `user`,只有事件类型
/// `kind=friend_request` 能把它和「配对成功」区分开。点开必须进
/// `/friends/requests` 的「收到的」页签,不能直接进聊天。
const _loggedIn = {'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 3};

Map<String, dynamic> _friendRequestJson({
  int id = 12,
  int fromUserId = 7,
  String message = '你好',
}) =>
    {
      'id': id,
      'status': 'pending',
      'message': message,
      'created_at': '2026-12-14T03:20:11.482193Z',
      'from_user': {'user_id': fromUserId, 'nickname': '小明', 'avatar_url': null},
      'to_user': {'user_id': 3, 'nickname': '我', 'avatar_url': null},
    };

ScriptedAdapter _adapter({required List<Map<String, dynamic>> notifications}) =>
    ScriptedAdapter({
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
      'GET /matches': (options) => ok(pageJson([])),
      'GET /presence': (options) => ok({'results': []}),
      'GET /notifications/unread_count': (options) => ok({'unread': notifications.length}),
      'GET /notifications': (options) => ok(cursorPageJson(notifications)),
      'POST /notifications/read': (options) => ok(const <String, dynamic>{}, status: 204),
      'GET /friends/requests': (options) {
        if (options.queryParameters['direction'] == 'out') {
          return ok(cursorPageJson([_friendRequestJson(id: 99, fromUserId: 3)]));
        }
        return ok(cursorPageJson([_friendRequestJson()]));
      },
      'GET /posts/9': (options) => ok(postJson(id: 9, nickname: 'Alice')),
      'GET /posts/9/comments': (options) => ok(pageJson([])),
    });

/// 从消息页铃铛进通知页。
Future<void> _openNotifications(WidgetTester tester) async {
  await tester.tap(navTab('对话'));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('chats.notifications')));
  await tester.pumpAndSettle();
}

void main() {
  setUp(() {
    SharedPreferences.setMockInitialValues({});
  });

  testWidgets('好友申请通知:行有「好友申请」标签,点开进收件箱「收到的」,不自动同意/拒绝',
      (tester) async {
    final adapter = _adapter(notifications: [
      notificationJson(
        id: 42,
        kind: 'friend_request',
        text: '小明 申请加你为好友',
        targetKind: 'user',
        targetId: 7,
        actorId: 7,
        actorNickname: '小明',
      ),
      notificationJson(
        id: 41,
        kind: 'post_like',
        text: '小红 赞了你的动态',
        targetKind: 'post',
        targetId: 9,
        actorId: 8,
        actorNickname: '小红',
      ),
    ]);
    await pumpApp(tester, adapter, prefs: _loggedIn, imClient: FakeImClient());
    await tester.pumpAndSettle();
    await _openNotifications(tester);

    // 好友申请行有「好友申请」标签;其它类型不加。
    final friendRow = find.byKey(const Key('notifications.row.42'));
    expect(
      find.descendant(of: friendRow, matching: find.text('好友申请')),
      findsOneWidget,
    );
    expect(
      find.descendant(
        of: find.byKey(const Key('notifications.row.41')),
        matching: find.text('好友申请'),
      ),
      findsNothing,
    );

    await tester.tap(friendRow);
    await tester.pumpAndSettle();

    // 进收件箱,不是聊天页。
    expect(find.byType(FriendRequestsPage), findsOneWidget);
    expect(find.byType(ChatPage), findsNothing);

    // 默认选中「收到的」页签,并拉「收到的 / 待处理」列表。
    expect(
      tester.widget<EmberChip>(find.byKey(const Key('requests.tab.received'))).selected,
      isTrue,
    );
    expect(
      tester.widget<EmberChip>(find.byKey(const Key('requests.tab.sent'))).selected,
      isFalse,
    );
    final listCall = adapter.log.lastWhere(
      (request) => request.method == 'GET' && request.path == '/friends/requests',
    );
    expect(listCall.queryParameters['direction'], 'in');
    expect(listCall.queryParameters['status'], 'pending');

    // 读取通知本身仍然标已读。
    final readCall = adapter.log.singleWhere(
      (request) => request.method == 'POST' && request.path == '/notifications/read',
    );
    expect(readCall.data, {
      'ids': [42],
    });

    // 只跳列表:不自动同意 / 拒绝 / 撤回任何申请。
    for (final suffix in const ['/accept', '/reject', '/cancel']) {
      expect(
        adapter.log.where((request) => request.path.endsWith(suffix)),
        isEmpty,
        reason: '打开收件箱不应触发 $suffix',
      );
    }
  });

  testWidgets('上次停在「我发出的」,点好友申请通知仍落到「收到的」', (tester) async {
    final adapter = _adapter(notifications: [
      notificationJson(
        id: 42,
        kind: 'friend_request',
        text: '小明 申请加你为好友',
        targetKind: 'user',
        targetId: 7,
        actorId: 7,
        actorNickname: '小明',
      ),
    ]);
    await pumpApp(tester, adapter, prefs: _loggedIn, imClient: FakeImClient());
    await tester.pumpAndSettle();

    // 先去收件箱,把页签停在「我发出的」,再返回。
    await tester.tap(navTab('我'));
    await tester.pumpAndSettle();
    await tapMyProfileEntry(tester, const Key('my.row.requests'));
    await tester.tap(find.byKey(const Key('requests.tab.sent')));
    await pumpFrames(tester);
    expect(
      tester.widget<EmberChip>(find.byKey(const Key('requests.tab.sent'))).selected,
      isTrue,
    );
    await tester.tap(find.byKey(const Key('requests.back')));
    await tester.pumpAndSettle();

    await _openNotifications(tester);
    await tester.tap(find.byKey(const Key('notifications.row.42')));
    await tester.pumpAndSettle();

    expect(find.byType(FriendRequestsPage), findsOneWidget);
    expect(
      tester.widget<EmberChip>(find.byKey(const Key('requests.tab.received'))).selected,
      isTrue,
    );
    final listCall = adapter.log.lastWhere(
      (request) => request.method == 'GET' && request.path == '/friends/requests',
    );
    expect(listCall.queryParameters['direction'], 'in');
  });

  testWidgets('回归:配对成功通知仍进聊天,不被好友申请分流误伤', (tester) async {
    final adapter = _adapter(notifications: [
      notificationJson(
        id: 51,
        kind: 'match',
        text: '你和 小红 配对成功',
        targetKind: 'user',
        targetId: 8,
        actorId: 8,
        actorNickname: '小红',
      ),
    ]);
    await pumpApp(tester, adapter, prefs: _loggedIn, imClient: FakeImClient());
    await tester.pumpAndSettle();
    await _openNotifications(tester);

    await tester.tap(find.byKey(const Key('notifications.row.51')));
    await tester.pumpAndSettle();

    expect(find.byType(ChatPage), findsOneWidget);
    expect(find.byType(FriendRequestsPage), findsNothing);
    final readCall = adapter.log.singleWhere(
      (request) => request.method == 'POST' && request.path == '/notifications/read',
    );
    expect(readCall.data, {
      'ids': [51],
    });
  });

  testWidgets('回归:target.kind=none 的通知只标已读,不跳转', (tester) async {
    final adapter = _adapter(notifications: [
      notificationJson(
        id: 52,
        kind: 'system',
        text: '系统通知',
        targetKind: 'none',
        targetId: null,
        actorId: null,
      ),
    ]);
    await pumpApp(tester, adapter, prefs: _loggedIn, imClient: FakeImClient());
    await tester.pumpAndSettle();
    await _openNotifications(tester);

    await tester.tap(find.byKey(const Key('notifications.row.52')));
    await tester.pumpAndSettle();

    expect(find.byType(NotificationsPage), findsOneWidget);
    expect(find.byType(FriendRequestsPage), findsNothing);
    expect(find.byType(ChatPage), findsNothing);
    final readCall = adapter.log.singleWhere(
      (request) => request.method == 'POST' && request.path == '/notifications/read',
    );
    expect(readCall.data, {
      'ids': [52],
    });
  });
}
