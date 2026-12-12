import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_riverpod/misc.dart' show Override;
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:chatapp_app/core/providers.dart';
import 'package:chatapp_app/features/auth/session.dart';
import 'package:chatapp_app/features/chat/chat_page.dart';
import 'package:chatapp_app/features/chat/draft_store.dart';
import 'package:chatapp_app/features/presence/presence_controller.dart';
import 'package:chatapp_app/im/im_client.dart';
import 'package:chatapp_app/im/im_manager.dart';

import '../../support/fake_im_client.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';
import '../../support/heart_theme.dart';

/// 批次 T-2:聊天草稿;报告 §S11:草稿按账号隔离。
///
/// 草稿是**纯客户端**的半成品输入(不写服务端),所以这里全部断言在
/// `shared_preferences` 的 `chat_draft:{accountId}:{peerId}` 与输入框回填上:
/// 防抖落盘 / 进会话回填 / 发送成功删 / 清空删 / 换号看不到上一个号的 / 旧键清理。

/// 本组用例模拟的账号 id(`chat_draft:{accountId}:{peerId}` 的第一段)。
const _account = 7;

ChatMessage _text(String id, {required bool isSelf, required String text}) => ChatMessage(
      msgId: id,
      peerId: 'u9',
      isSelf: isSelf,
      timestamp: DateTime.now().millisecondsSinceEpoch,
      kind: ChatMessageKind.text,
      text: text,
    );

class _LoggedInImManager extends ImManager {
  @override
  ImStatus build() => const ImLoggedIn('u3');
}

class _LoggedInSession extends SessionController {
  @override
  SessionState build() => const SessionLoggedIn();
}

void main() {
  late ScriptedAdapter adapter;
  late FakeImClient fake;
  late ProviderContainer container;

  ScriptedAdapter makeAdapter() => ScriptedAdapter({
        'GET /matches': (options) => ok(pageJson([matchJson(userId: 9, nickname: '小红')])),
        'GET /users/me': (options) => ok(profileJson()),
        'GET /presence': (options) => ok({'results': []}),
      });

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    adapter = makeAdapter();
    fake = FakeImClient();
    addTearDown(fake.dispose);
  });

  /// 起聊天页。会话在本组用例里被 override 成「已登录」,所以账号绑定要显式做:
  /// 生产上由 `SessionController` 在登录成功时调 `bindAccount`。
  Future<void> pumpChat(WidgetTester tester,
      {List<Override> overrides = const [], int accountId = _account}) async {
    final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))..httpClientAdapter = adapter;
    container = ProviderContainer(overrides: [
      baseDioProvider.overrideWithValue(dio),
      refreshDioProvider.overrideWithValue(dio),
      imClientProvider.overrideWithValue(fake),
      imStatusProvider.overrideWith(_LoggedInImManager.new),
      sessionProvider.overrideWith(_LoggedInSession.new),
      presenceRefreshIntervalProvider.overrideWithValue(null),
      ...overrides,
    ]);
    addTearDown(container.dispose);
    await container.read(draftStoreProvider.notifier).bindAccount(accountId);
    final router = GoRouter(
      initialLocation: '/chat/u9',
      routes: [
        GoRoute(
          path: '/chat/:peerId',
          builder: (context, state) => ChatPage(peerId: state.pathParameters['peerId']!),
        ),
      ],
    );
    await tester.pumpWidget(UncontrolledProviderScope(
      container: container,
      child: MaterialApp.router(theme: heartTheme, routerConfig: router),
    ));
    await tester.pumpAndSettle();
  }

  testWidgets('输入停 300ms 才落盘(防抖),草稿进内存也进 prefs', (tester) async {
    await pumpChat(tester);

    await tester.enterText(find.byKey(const Key('chat.input')), '还没');
    await tester.pump(const Duration(milliseconds: 100));
    await tester.enterText(find.byKey(const Key('chat.input')), '还没想好');
    // 还没到 300ms:一个字都不该写盘
    final prefs = await SharedPreferences.getInstance();
    expect(prefs.getString('chat_draft:7:u9'), isNull);

    await tester.pump(const Duration(milliseconds: 350));
    expect(prefs.getString('chat_draft:7:u9'), '还没想好');
    expect(container.read(draftStoreProvider)['u9'], '还没想好');
  });

  testWidgets('进会话把草稿回填进输入框', (tester) async {
    // 模拟「上次退出时留着草稿」
    SharedPreferences.setMockInitialValues({'chat_draft:7:u9': '上次没说完的话'});

    await pumpChat(tester);
    await tester.pumpAndSettle();

    final input = tester.widget<TextField>(find.descendant(
      of: find.byKey(const Key('chat.input')),
      matching: find.byType(TextField),
    ));
    expect(input.controller!.text, '上次没说完的话');
  });

  testWidgets('发送成功后草稿被删(否则列表永远挂「[草稿] 」)', (tester) async {
    SharedPreferences.setMockInitialValues({'chat_draft:7:u9': '要发的话'});
    await pumpChat(tester);
    final prefs = await SharedPreferences.getInstance();
    expect(prefs.getString('chat_draft:7:u9'), '要发的话');

    await tester.tap(find.byKey(const Key('chat.send')));
    await tester.pumpAndSettle();

    expect(fake.log, contains('send:u9:要发的话'));
    expect(prefs.getString('chat_draft:7:u9'), isNull);
    expect(container.read(draftStoreProvider).containsKey('u9'), isFalse);
  });

  testWidgets('输入框清空后草稿被删(清空 = 这条不写了)', (tester) async {
    await pumpChat(tester);
    await tester.enterText(find.byKey(const Key('chat.input')), '算了');
    await tester.pump(const Duration(milliseconds: 350));
    final prefs = await SharedPreferences.getInstance();
    expect(prefs.getString('chat_draft:7:u9'), '算了');

    await tester.enterText(find.byKey(const Key('chat.input')), '');
    await tester.pumpAndSettle();

    expect(prefs.getString('chat_draft:7:u9'), isNull);
    expect(container.read(draftStoreProvider).containsKey('u9'), isFalse);
  });

  testWidgets('打完字 300ms 内就退出:dispose 里补存,草稿不丢', (tester) async {
    await pumpChat(tester);

    await tester.enterText(find.byKey(const Key('chat.input')), '走得急');
    await tester.pump(const Duration(milliseconds: 100)); // 还没到 300ms 防抖点
    final prefs = await SharedPreferences.getInstance();
    expect(prefs.getString('chat_draft:7:u9'), isNull);

    // 卸载页面 = 用户按返回:没落盘的那份必须在 dispose 里补存
    await tester.pumpWidget(const SizedBox());
    await tester.pumpAndSettle();

    expect(prefs.getString('chat_draft:7:u9'), '走得急');
  });

  testWidgets('只有空白的草稿既不入库,也不覆盖已有草稿', (tester) async {
    fake.history = {
      'u9': [_text('1', isSelf: false, text: '你好')],
    };
    await pumpChat(tester);
    await tester.enterText(find.byKey(const Key('chat.input')), '   ');
    await tester.pump(const Duration(milliseconds: 350));

    final prefs = await SharedPreferences.getInstance();
    expect(prefs.getString('chat_draft:7:u9'), isNull);
    expect(container.read(draftStoreProvider), isEmpty);
  });

  testWidgets('别的账号与同一对端的草稿不会回填进本账号的会话(S11)', (tester) async {
    // 账号 7 与 u9 有草稿;这台设备现在登录的是账号 8
    SharedPreferences.setMockInitialValues({'chat_draft:7:u9': '上一个号没发出去的话'});

    await pumpChat(tester, accountId: 8);
    await tester.pumpAndSettle();

    final input = tester.widget<TextField>(find.descendant(
      of: find.byKey(const Key('chat.input')),
      matching: find.byType(TextField),
    ));
    expect(input.controller!.text, isEmpty);
  });

  group('草稿按账号隔离(S11)', () {
    late ProviderContainer store;

    setUp(() {
      store = ProviderContainer();
      addTearDown(store.dispose);
    });

    DraftStore notifier() => store.read(draftStoreProvider.notifier);

    test('账号 A 的草稿不会出现在账号 B 下,但磁盘上仍属于 A', () async {
      await notifier().bindAccount(7);
      await notifier().save('u9', 'A 号的草稿');
      final prefs = await SharedPreferences.getInstance();
      expect(prefs.getString('chat_draft:7:u9'), 'A 号的草稿');

      // 退出登录 → 登录账号 B
      notifier().reset();
      expect(store.read(draftStoreProvider), isEmpty);
      await notifier().bindAccount(8);

      expect(notifier().draftOf('u9'), isNull);
      expect(store.read(draftStoreProvider), isEmpty);
      // 磁盘上 A 的草稿原样保留,且没有写到 B 名下
      expect(prefs.getString('chat_draft:7:u9'), 'A 号的草稿');
      expect(prefs.getString('chat_draft:8:u9'), isNull);
    });

    test('回到原账号:草稿还在', () async {
      await notifier().bindAccount(7);
      await notifier().save('u9', 'A 号的草稿');
      notifier().reset();
      await notifier().bindAccount(8);
      expect(notifier().draftOf('u9'), isNull);

      // B 退出、A 重登
      notifier().reset();
      await notifier().bindAccount(7);
      expect(notifier().draftOf('u9'), 'A 号的草稿');
    });

    test('登录时删掉旧格式键并留下标记位,新格式键不受影响', () async {
      SharedPreferences.setMockInitialValues({
        'chat_draft:u9': '旧格式草稿(没有账号归属)',
        'chat_draft:7:u9': '新格式草稿',
      });

      await notifier().bindAccount(7);
      final prefs = await SharedPreferences.getInstance();

      expect(prefs.getString('chat_draft:u9'), isNull);
      expect(prefs.getString('chat_draft:7:u9'), '新格式草稿');
      expect(prefs.getString('chat_draft.migrated:7'), isNotNull);
      // 标记位不是草稿:不能被读进镜像
      expect(store.read(draftStoreProvider).keys, ['u9']);
      expect(notifier().draftOf('u9'), '新格式草稿');
    });

    test('标记位已存在 = 这个账号清理过了,不再扫一遍', () async {
      SharedPreferences.setMockInitialValues({
        'chat_draft.migrated:7': '2026-12-12T00:00:00.000Z',
        'chat_draft:u9': '旧格式草稿',
      });

      await notifier().bindAccount(7);
      final prefs = await SharedPreferences.getInstance();

      // 标记位短路了扫描:旧键原样留着(每账号只清一次)
      expect(prefs.getString('chat_draft:u9'), '旧格式草稿');
      // 但旧键也不会被当成这个账号的草稿读出来
      expect(notifier().draftOf('u9'), isNull);
    });

    test('每个账号各有一枚标记位', () async {
      await notifier().bindAccount(7);
      await notifier().bindAccount(8);
      final prefs = await SharedPreferences.getInstance();

      expect(prefs.getString('chat_draft.migrated:7'), isNotNull);
      expect(prefs.getString('chat_draft.migrated:8'), isNotNull);
    });

    test('没绑定账号时写入直接丢弃(不可归属即丢弃)', () async {
      await notifier().save('u9', '无处安放');
      final prefs = await SharedPreferences.getInstance();

      expect(prefs.getKeys().where((key) => key.startsWith(DraftStore.keyPrefix)), isEmpty);
      expect(store.read(draftStoreProvider), isEmpty);
    });

    test('reset 只清镜像,不删磁盘(聊天页 dispose 补存仍写回原账号)', () async {
      await notifier().bindAccount(7);
      await notifier().save('u9', '还没落盘的');
      notifier().reset();
      // 会话结束当帧聊天页被卸载,dispose 里的补存走同一条 save
      await notifier().save('u9', '走得急');

      final prefs = await SharedPreferences.getInstance();
      expect(prefs.getString('chat_draft:7:u9'), '走得急');
    });
  });
}
