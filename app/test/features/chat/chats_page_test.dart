import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/core/ui/ember_ui.dart';
import 'package:chatapp_app/features/chat/widgets/chats_skeleton.dart';
import 'package:chatapp_app/im/im_client.dart';
import 'package:chatapp_app/im/im_manager.dart';

import '../../support/fake_im_client.dart';
import '../../support/harness.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

const _loggedIn = {'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 3};

ScriptedAdapter _adapter() => ScriptedAdapter({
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
      'GET /matches': (options) => ok(pageJson([matchJson(userId: 9, nickname: '小红')])),
      'GET /presence': (options) => ok({'results': []}),
    });

ImConversation _conversation({int unread = 2, String text = '在吗', String peerId = 'u9'}) =>
    ImConversation(
      peerId: peerId,
      unreadCount: unread,
      lastMessage: ChatMessage(
        msgId: 'm1',
        peerId: peerId,
        isSelf: false,
        timestamp: DateTime.now().millisecondsSinceEpoch,
        kind: ChatMessageKind.text,
        text: text,
      ),
    );

/// 一条「刚配对、还没开口」的会话:最后一条只有配对灰条(#790 的「新配对」区判据)。
ImConversation _newMatch({String peerId = 'u9', String? showName}) => ImConversation(
      peerId: peerId,
      unreadCount: 0,
      showName: showName,
      lastMessage: ChatMessage(
        msgId: 'notice-$peerId',
        peerId: peerId,
        isSelf: false,
        timestamp: DateTime.now().millisecondsSinceEpoch,
        kind: ChatMessageKind.matchNotice,
        text: '',
      ),
    );

ImConversation _systemConversation({int unread = 1}) => ImConversation(
      peerId: 'system_notice',
      unreadCount: unread,
      lastMessage: ChatMessage(
        msgId: 's1',
        peerId: 'system_notice',
        isSelf: false,
        timestamp: DateTime.now().millisecondsSinceEpoch,
        kind: ChatMessageKind.banNotice,
        text: '您的账号因「发布违规内容」被限制。',
      ),
    );

/// IM 一直处于连接中,用来验证骨架态接线(不让登录完成)。
class _ConnectingImManager extends ImManager {
  @override
  ImStatus build() => const ImConnecting();

  // 启动流程会调 login():压住不让真实登录把状态推进到已登录
  @override
  Future<void> login() async {}

  @override
  Future<void> retry() async {}
}

void main() {
  testWidgets('消息页:昵称来自 matches 缓存,预览和未读都在', (tester) async {
    final fake = FakeImClient()..conversations = [_conversation()];
    await pumpApp(tester, _adapter(), prefs: _loggedIn, imClient: fake);
    await tester.pumpAndSettle();
    await tester.tap(navTab('对话'));
    await tester.pumpAndSettle();

    // 已开口的会话不进「新配对」区(见下面那两条判据用例),所以只有列表行一个昵称
    expect(find.text('小红'), findsOneWidget);
    expect(find.text('在吗'), findsOneWidget);
    // 列表行角标一个、底部 Tab 一个(未读总数),共两个 '2'
    expect(find.text('2'), findsNWidgets(2));
  });

  testWidgets('没有会话 → 空态,无「新配对」区', (tester) async {
    final fake = FakeImClient();
    await pumpApp(tester, _adapter(), prefs: _loggedIn, imClient: fake);
    await tester.pumpAndSettle();
    await tester.tap(navTab('对话'));
    await tester.pumpAndSettle();

    // E-5.3 page spec §5:空态文案从「还没有消息」改「还没有对话」+ 主按钮「去遇见」。
    expect(find.text('还没有对话'), findsOneWidget);
    expect(find.byKey(const Key('chats.goDiscovery')), findsOneWidget);
    expect(find.byKey(const Key('chats.newMatches')), findsNothing);
  });

  // #790:横条改成真·「新配对」区 —— 判据只用会话列表现有数据推导,不新开接口。
  testWidgets('新配对区:刚配对、还没开口的会话出现在横条上', (tester) async {
    final fake = FakeImClient()
      ..conversations = [
        // 最后一条只有配对灰条
        _newMatch(peerId: 'u9'),
        // 连灰条都还没落地(最后一条为空)
        ImConversation(peerId: 'u10', unreadCount: 0, showName: '小刚'),
      ];
    await pumpApp(tester, _adapter(), prefs: _loggedIn, imClient: fake);
    await tester.pumpAndSettle();
    await tester.tap(navTab('对话'));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('chats.newMatches')), findsOneWidget);
    expect(find.byKey(const Key('chats.newMatchesItem:u9')), findsOneWidget);
    expect(find.byKey(const Key('chats.newMatchesItem:u10')), findsOneWidget);
  });

  testWidgets('新配对区:已经开了口的会话不进横条', (tester) async {
    final fake = FakeImClient()..conversations = [_conversation()];
    await pumpApp(tester, _adapter(), prefs: _loggedIn, imClient: fake);
    await tester.pumpAndSettle();
    await tester.tap(navTab('对话'));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('chats.newMatches')), findsNothing);
    expect(find.byKey(const Key('chats.newMatchesItem:u9')), findsNothing);
    // 会话本身还在列表里(退出横条 ≠ 退出列表)
    expect(find.byKey(const Key('chats.tile:u9')), findsOneWidget);
  });

  testWidgets('IM 登录失败 → 显示原因 + 重试按钮', (tester) async {
    final fake = FakeImClient()..loginError = const ImException(6001, 'boom');
    await pumpApp(tester, _adapter(), prefs: _loggedIn, imClient: fake);
    await tester.pumpAndSettle();
    await tester.tap(navTab('对话'));
    await tester.pumpAndSettle();

    expect(find.textContaining('6001'), findsOneWidget);
    expect(find.byKey(const Key('chats.retry')), findsOneWidget);
  });

  testWidgets('系统通知:置顶在会话列表之上 + 官方标', (tester) async {
    final fake = FakeImClient()..conversations = [_conversation(), _systemConversation()];
    await pumpApp(tester, _adapter(), prefs: _loggedIn, imClient: fake);
    await tester.pumpAndSettle();
    await tester.tap(navTab('对话'));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('chats.systemNotice')), findsOneWidget);
    expect(find.text('系统通知'), findsOneWidget);
    expect(find.text('官方'), findsOneWidget);
    final systemY = tester.getTopLeft(find.byKey(const Key('chats.systemNotice'))).dy;
    final friendY = tester.getTopLeft(find.byKey(const Key('chats.tile:u9'))).dy;
    expect(systemY, lessThan(friendY));
  });

  testWidgets('点列表行 → 进聊天页', (tester) async {
    final fake = FakeImClient()
      ..conversations = [_conversation()]
      ..history = {
        'u9': [
          ChatMessage(
            msgId: 'm1',
            peerId: 'u9',
            isSelf: false,
            timestamp: DateTime.now().millisecondsSinceEpoch,
            kind: ChatMessageKind.text,
            text: '你好呀',
          ),
        ],
      };
    await pumpApp(tester, _adapter(), prefs: _loggedIn, imClient: fake);
    await tester.pumpAndSettle();
    await tester.tap(navTab('对话'));
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('chats.tile:u9')));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('chat.input')), findsOneWidget);
    expect(find.text('你好呀'), findsOneWidget); // 历史里的那条
  });

  testWidgets('读完有未读的会话返回列表 → 行角标与底栏未读都消失(#910)', (tester) async {
    final fake = FakeImClient()
      ..conversations = [_conversation()] // u9 unread=2
      ..history = {
        'u9': [
          ChatMessage(
            msgId: 'm1',
            peerId: 'u9',
            isSelf: false,
            timestamp: DateTime.now().millisecondsSinceEpoch,
            kind: ChatMessageKind.text,
            text: '在吗',
          ),
        ],
      };
    await pumpApp(tester, _adapter(), prefs: _loggedIn, imClient: fake);
    await tester.pumpAndSettle();
    await tester.tap(navTab('对话'));
    await tester.pumpAndSettle();

    // 行角标一个、底栏未读总数一个
    expect(find.text('2'), findsNWidgets(2));

    await tester.tap(find.byKey(const Key('chats.tile:u9')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('chat.input')), findsOneWidget);
    expect(fake.log, contains('read:u9'));

    await tester.tap(find.byKey(const Key('chat.back')));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('chats.tile:u9')), findsOneWidget);
    expect(find.text('2'), findsNothing, reason: '读完会话后列表未读数要清零');
  });

  testWidgets('点新配对头像 → 直达聊天页', (tester) async {
    final fake = FakeImClient()..conversations = [_newMatch()];
    await pumpApp(tester, _adapter(), prefs: _loggedIn, imClient: fake);
    await tester.pumpAndSettle();
    await tester.tap(navTab('对话'));
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('chats.newMatchesItem:u9')));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('chat.input')), findsOneWidget);
  });

  testWidgets('在线的人头像带绿点;离线与系统通知没有', (tester) async {
    final fake = FakeImClient()..conversations = [_newMatch(), _systemConversation()];
    final adapter = _adapter();
    adapter.routes['GET /presence'] = (options) => ok({
          'results': [
            {'user_id': 9, 'online': true, 'last_active_at': '2026-09-13T14:30:00+08:00'},
          ],
        });
    await pumpApp(tester, adapter, prefs: _loggedIn, imClient: fake);
    await pumpFrames(tester);
    await tester.tap(navTab('对话'));
    await pumpFrames(tester);

    // 新配对区 + 列表行各一个呼吸点;系统通知(非真人)没有。呼吸点是无限动画,禁 settle。
    expect(find.byType(EmberOnlineDot), findsNWidgets(2));
  });

  testWidgets('离线不显示绿点', (tester) async {
    final fake = FakeImClient()..conversations = [_conversation()];
    final adapter = _adapter();   // 默认 'GET /presence' 返回空
    await pumpApp(tester, adapter, prefs: _loggedIn, imClient: fake);
    await tester.pumpAndSettle();
    await tester.tap(navTab('对话'));
    await tester.pumpAndSettle();

    expect(find.byType(EmberOnlineDot), findsNothing);
  });

  testWidgets('配对缓存为空时在线状态照常显示(公开,不依赖配对)', (tester) async {
    final fake = FakeImClient()..conversations = [_newMatch()];
    final adapter = _adapter();
    adapter.routes['GET /matches'] = (options) => ok(pageJson([]));   // 配对被清空
    adapter.routes['GET /presence'] = (options) => ok({
          'results': [
            {'user_id': 9, 'online': true, 'last_active_at': '2026-09-13T14:30:00+08:00'},
          ],
        });
    await pumpApp(tester, adapter, prefs: _loggedIn, imClient: fake);
    await pumpFrames(tester);
    await tester.tap(navTab('对话'));
    await pumpFrames(tester);

    expect(find.byType(EmberOnlineDot), findsNWidgets(2));
    // 查的就是会话对端 u9 → 账号 9(u{id} 约定)
    final request = adapter.log.lastWhere((r) => r.path == '/presence');
    expect(request.queryParameters['user_ids'], contains('9'));
  });

  testWidgets('有草稿时摘要显示「[草稿] + 草稿原文」,不是最后一条消息', (tester) async {
    final fake = FakeImClient()..conversations = [_conversation(text: '对方最后一句')];
    // 键带账号(S11):`_loggedIn` 是账号 3,草稿也必须挂在这个账号名下才会被读出来
    await pumpApp(tester, _adapter(),
        prefs: {..._loggedIn, 'chat_draft:3:u9': '我还没发出去的话'}, imClient: fake);
    await tester.pumpAndSettle();
    await tester.tap(navTab('对话'));
    await tester.pumpAndSettle();

    expect(find.text('[草稿] 我还没发出去的话'), findsOneWidget);
    expect(find.text('对方最后一句'), findsNothing);
  });

  testWidgets('没草稿时不加「[草稿] 」前缀', (tester) async {
    final fake = FakeImClient()..conversations = [_conversation(text: '对方最后一句')];
    await pumpApp(tester, _adapter(), prefs: _loggedIn, imClient: fake);
    await tester.pumpAndSettle();
    await tester.tap(navTab('对话'));
    await tester.pumpAndSettle();

    expect(find.text('对方最后一句'), findsOneWidget);
    expect(find.textContaining('[草稿]'), findsNothing);
  });

  testWidgets('IM 连接中 → 行骨架(有限 pump,不 settle)', (tester) async {
    final fake = FakeImClient()..conversations = [_conversation()];
    await pumpApp(tester, _adapter(),
        prefs: _loggedIn,
        imClient: fake,
        overrides: [imStatusProvider.overrideWith(_ConnectingImManager.new)]);
    await pumpFrames(tester);
    await tester.tap(navTab('对话'));
    await pumpFrames(tester);

    expect(find.byType(ChatsSkeleton), findsOneWidget);
  });
}
