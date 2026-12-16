import 'dart:async';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:image_picker/image_picker.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:chatapp_app/core/providers.dart';
import 'package:chatapp_app/features/square/post_compose_page.dart';
import 'package:chatapp_app/features/square/post_draft_store.dart';

import '../../support/harness.dart';
import '../../support/heart_theme.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

/// #869:回声发动态的本机文字草稿。
///
/// 草稿是**纯客户端**的半成品输入,只在本机、只属于当前账号:
/// 键 `post_draft:{accountId}`;只存文字,图片不进草稿。
class _FakePostDraftStorage implements PostDraftStorage {
  _FakePostDraftStorage([Map<int, String>? seed]) : data = {...?seed};

  final Map<int, String> data;
  final List<(int, String)> writes = [];

  int removeCount = 0;
  bool failWrites = false;
  bool failRemoves = false;

  /// 非空时 `write` 会卡在这里,用于测试「发布成功后延迟写入」的竞态。
  Completer<bool>? writeGate;

  @override
  Future<String?> read(int accountId) async => data[accountId];

  @override
  Future<bool> write(int accountId, String text) async {
    writes.add((accountId, text));
    final gate = writeGate;
    if (gate != null) {
      final ok = await gate.future;
      if (!ok) return false;
    }
    if (failWrites) return false;
    data[accountId] = text;
    return true;
  }

  @override
  Future<bool> remove(int accountId) async {
    removeCount++;
    if (failRemoves) return false;
    data.remove(accountId);
    return true;
  }
}

List<XFile> _smallFiles() => [
      XFile.fromData(Uint8List.fromList(List.filled(10, 1)), name: 'a.png'),
    ];

Future<void> _pushCompose(
  WidgetTester tester,
  GlobalKey<NavigatorState> navigatorKey, {
  Future<List<XFile>> Function()? pickImages,
}) async {
  navigatorKey.currentState!.push(MaterialPageRoute(
    builder: (_) => PostComposePage(
      pickImages: pickImages ?? () async => const <XFile>[],
    ),
  ));
  await tester.pumpAndSettle();
}

Future<GlobalKey<NavigatorState>> _pumpCompose(
  WidgetTester tester, {
  required ScriptedAdapter adapter,
  required PostDraftStorage storage,
  required PostDraftStore store,
  Future<List<XFile>> Function()? pickImages,
}) async {
  SharedPreferences.setMockInitialValues({});
  final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))
    ..httpClientAdapter = adapter;
  final refreshDio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))
    ..httpClientAdapter = adapter;
  final navigatorKey = GlobalKey<NavigatorState>();
  await tester.pumpWidget(ProviderScope(
    overrides: [
      baseDioProvider.overrideWithValue(dio),
      refreshDioProvider.overrideWithValue(refreshDio),
      postDraftStorageProvider.overrideWithValue(storage),
      postDraftStoreProvider.overrideWithValue(store),
    ],
    child: MaterialApp(
      theme: heartTheme,
      navigatorKey: navigatorKey,
      home: const Scaffold(),
    ),
  ));
  await _pushCompose(tester, navigatorKey, pickImages: pickImages);
  return navigatorKey;
}

String _textOf(WidgetTester tester) =>
    tester.widget<TextField>(find.byKey(const Key('compose.text'))).controller!.text;

void main() {
  testWidgets('输入后立刻返回:dispose 补存,重新进入可继续上次编辑', (tester) async {
    final storage = _FakePostDraftStorage();
    final store = PostDraftStore(storage);
    await store.bindAccount(7);
    final key = await _pumpCompose(
      tester,
      adapter: ScriptedAdapter({}),
      storage: storage,
      store: store,
    );

    await tester.enterText(find.byKey(const Key('compose.text')), '走得急');
    await tester.pump(const Duration(milliseconds: 100));
    expect(storage.data[7], isNull);

    await tester.tap(find.byKey(const Key('compose.back')));
    await tester.pumpAndSettle();
    expect(storage.data[7], '走得急');

    await _pushCompose(tester, key);
    expect(find.byKey(const Key('compose.draft.prompt')), findsOneWidget);
    await tester.tap(find.byKey(const Key('compose.draft.resume')));
    await tester.pumpAndSettle();
    expect(_textOf(tester), '走得急');
  });

  testWidgets('防抖落盘后重新挂载:恢复上次编辑', (tester) async {
    final storage = _FakePostDraftStorage();
    final store = PostDraftStore(storage);
    await store.bindAccount(7);
    final key = await _pumpCompose(
      tester,
      adapter: ScriptedAdapter({}),
      storage: storage,
      store: store,
    );

    await tester.enterText(find.byKey(const Key('compose.text')), '防抖后会落盘');
    await tester.pump(const Duration(milliseconds: 350));
    expect(storage.data[7], '防抖后会落盘');

    await tester.tap(find.byKey(const Key('compose.back')));
    await tester.pumpAndSettle();
    await _pushCompose(tester, key);

    expect(find.byKey(const Key('compose.draft.prompt')), findsOneWidget);
    await tester.tap(find.byKey(const Key('compose.draft.resume')));
    await tester.pumpAndSettle();
    expect(_textOf(tester), '防抖后会落盘');
    expect(find.byKey(const Key('compose.restored')), findsOneWidget);
  });

  testWidgets('切换账号不串草稿;新账号的草稿也不会写到旧账号名下', (tester) async {
    final storage = _FakePostDraftStorage({7: '7 号的草稿'});
    final store = PostDraftStore(storage);
    await store.bindAccount(7);
    store.reset();
    await store.bindAccount(8);

    await _pumpCompose(
      tester,
      adapter: ScriptedAdapter({}),
      storage: storage,
      store: store,
    );
    expect(find.byKey(const Key('compose.draft.prompt')), findsNothing);

    await tester.enterText(find.byKey(const Key('compose.text')), '8 号写的');
    await tester.pump(const Duration(milliseconds: 350));
    expect(storage.data[8], '8 号写的');
    expect(storage.data[7], '7 号的草稿');
  });

  testWidgets('存储失败时明确提示,修好后提示消失', (tester) async {
    final storage = _FakePostDraftStorage()..failWrites = true;
    final store = PostDraftStore(storage);
    await store.bindAccount(7);
    await _pumpCompose(
      tester,
      adapter: ScriptedAdapter({}),
      storage: storage,
      store: store,
    );

    await tester.enterText(find.byKey(const Key('compose.text')), '存不下去的文字');
    await tester.pump(const Duration(milliseconds: 350));
    await tester.pump();
    expect(find.byKey(const Key('compose.saveFailed')), findsOneWidget);
    expect(find.textContaining('无法保存草稿'), findsOneWidget);
    expect(storage.data[7], isNull);

    storage.failWrites = false;
    await tester.enterText(find.byKey(const Key('compose.text')), '现在能存了');
    await tester.pump(const Duration(milliseconds: 350));
    await tester.pump();
    expect(find.byKey(const Key('compose.saveFailed')), findsNothing);
    expect(storage.data[7], '现在能存了');
  });

  testWidgets('提交失败:保留正文与已选图片,并显示失败提示', (tester) async {
    final storage = _FakePostDraftStorage();
    final store = PostDraftStore(storage);
    await store.bindAccount(7);
    final adapter = ScriptedAdapter({
      'POST /posts': (options) => jsonError(500, '服务器开小差了'),
    });
    await _pumpCompose(
      tester,
      adapter: adapter,
      storage: storage,
      store: store,
      pickImages: () async => _smallFiles(),
    );

    await tester.enterText(find.byKey(const Key('compose.text')), '提交失败也要留着');
    await tester.tap(find.byKey(const Key('compose.add')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('compose.picked.0')), findsOneWidget);

    await tester.tap(find.byKey(const Key('compose.submit')));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('compose.picked.0')), findsOneWidget);
    expect(_textOf(tester), '提交失败也要留着');
    expect(find.text('服务器开小差了'), findsOneWidget);
    // 失败不重发:只有用户点的那一次 POST
    expect(
      adapter.log.where((r) => r.method == 'POST' && r.path == '/posts'),
      hasLength(1),
    );
    await tester.pump(const Duration(milliseconds: 350));
    expect(storage.data[7], '提交失败也要留着');
  });

  testWidgets('发布成功后:迟到的防抖写入不复活旧草稿', (tester) async {
    final storage = _FakePostDraftStorage();
    final store = PostDraftStore(storage);
    await store.bindAccount(7);
    final gate = Completer<bool>();
    storage.writeGate = gate;
    final adapter = ScriptedAdapter({
      'POST /posts': (options) => ok(postJson(id: 1, text: '抢先发出去'), status: 201),
    });
    final key = await _pumpCompose(
      tester,
      adapter: adapter,
      storage: storage,
      store: store,
    );

    await tester.enterText(find.byKey(const Key('compose.text')), '抢先发出去');
    await tester.pump(const Duration(milliseconds: 300));
    expect(storage.writes, isNotEmpty); // 防抖写入已发起,但卡在 gate 上

    await tester.tap(find.byKey(const Key('compose.submit')));
    await tester.pump();
    gate.complete(true);
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('compose.text')), findsNothing);
    expect(storage.data[7], isNull);
    await tester.pump(const Duration(milliseconds: 350));
    expect(storage.data[7], isNull);

    // 再次进入不能看到旧草稿
    await _pushCompose(tester, key);
    expect(find.byKey(const Key('compose.draft.prompt')), findsNothing);
  });

  testWidgets('明确丢弃后清空草稿', (tester) async {
    final storage = _FakePostDraftStorage({7: '不想发的旧草稿'});
    final store = PostDraftStore(storage);
    await store.bindAccount(7);
    final key = await _pumpCompose(
      tester,
      adapter: ScriptedAdapter({}),
      storage: storage,
      store: store,
    );
    expect(find.byKey(const Key('compose.draft.prompt')), findsOneWidget);

    await tester.tap(find.byKey(const Key('compose.draft.discard')));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('compose.draft.prompt')), findsNothing);
    expect(storage.data[7], isNull);
    expect(_textOf(tester), isEmpty);

    await tester.tap(find.byKey(const Key('compose.back')));
    await tester.pumpAndSettle();
    await _pushCompose(tester, key);
    expect(find.byKey(const Key('compose.draft.prompt')), findsNothing);
  });

  testWidgets('带图离开:提示仅保存文字,回来后需要重新选图', (tester) async {
    final storage = _FakePostDraftStorage();
    final store = PostDraftStore(storage);
    await store.bindAccount(7);
    await _pumpCompose(
      tester,
      adapter: ScriptedAdapter({}),
      storage: storage,
      store: store,
      pickImages: () async => _smallFiles(),
    );

    await tester.enterText(find.byKey(const Key('compose.text')), '带图文字');
    await tester.tap(find.byKey(const Key('compose.add')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('compose.picked.0')), findsOneWidget);

    await tester.tap(find.byKey(const Key('compose.back')));
    await tester.pumpAndSettle();
    expect(find.text('仅保存文字，回来后需要重新选图。'), findsOneWidget);

    await tester.tap(find.byKey(const Key('compose.leave.cancel')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('compose.text')), findsOneWidget);

    await tester.tap(find.byKey(const Key('compose.back')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('compose.leave.confirm')));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('compose.text')), findsNothing);
    await tester.pump(const Duration(milliseconds: 350));
    expect(storage.data[7], '带图文字');
  });

  testWidgets('纯图片离开需要单独确认', (tester) async {
    final storage = _FakePostDraftStorage();
    final store = PostDraftStore(storage);
    await store.bindAccount(7);
    await _pumpCompose(
      tester,
      adapter: ScriptedAdapter({}),
      storage: storage,
      store: store,
      pickImages: () async => _smallFiles(),
    );

    await tester.tap(find.byKey(const Key('compose.add')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('compose.picked.0')), findsOneWidget);

    await tester.tap(find.byKey(const Key('compose.back')));
    await tester.pumpAndSettle();
    expect(find.text('丢弃已选图片?'), findsOneWidget);
    expect(find.byKey(const Key('compose.leave.confirm')), findsOneWidget);

    await tester.tap(find.byKey(const Key('compose.leave.cancel')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('compose.picked.0')), findsOneWidget);

    await tester.tap(find.byKey(const Key('compose.back')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('compose.leave.confirm')));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('compose.text')), findsNothing);
    expect(storage.data[7], isNull);
    expect(storage.writes, isEmpty); // 纯图片不写草稿
  });

  testWidgets('网络超时结果不明:提供查看我的动态,不自动重发', (tester) async {
    final storage = _FakePostDraftStorage();
    final store = PostDraftStore(storage);
    await store.bindAccount(7);
    final adapter = ScriptedAdapter({
      'POST /posts': (options) => throw DioException(
            requestOptions: options,
            type: DioExceptionType.receiveTimeout,
          ),
    });
    SharedPreferences.setMockInitialValues({});
    final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))
      ..httpClientAdapter = adapter;
    final refreshDio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))
      ..httpClientAdapter = adapter;
    final router = GoRouter(
      initialLocation: '/posts/compose',
      routes: [
        GoRoute(
          path: '/posts/compose',
          builder: (_, _) => PostComposePage(pickImages: () async => const <XFile>[]),
        ),
        GoRoute(
          path: '/my-posts',
          builder: (_, _) => const Scaffold(body: Text('my-posts-page')),
        ),
      ],
    );
    await tester.pumpWidget(ProviderScope(
      overrides: [
        baseDioProvider.overrideWithValue(dio),
        refreshDioProvider.overrideWithValue(refreshDio),
        postDraftStorageProvider.overrideWithValue(storage),
        postDraftStoreProvider.overrideWithValue(store),
      ],
      child: MaterialApp.router(theme: heartTheme, routerConfig: router),
    ));
    await tester.pumpAndSettle();

    await tester.enterText(find.byKey(const Key('compose.text')), '超时了');
    await tester.pump(const Duration(milliseconds: 350));
    await tester.tap(find.byKey(const Key('compose.submit')));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('compose.viewMyPosts')), findsOneWidget);
    expect(
      adapter.log.where((r) => r.method == 'POST' && r.path == '/posts'),
      hasLength(1),
    );

    await tester.tap(find.byKey(const Key('compose.viewMyPosts')));
    await tester.pumpAndSettle();
    expect(find.text('my-posts-page'), findsOneWidget);
    expect(
      adapter.log.where((r) => r.method == 'POST' && r.path == '/posts'),
      hasLength(1),
    );
  });

  testWidgets('未确定账号时不读不写', (tester) async {
    final storage = _FakePostDraftStorage({7: '别的账号的旧草稿'});
    final store = PostDraftStore(storage); // 没 bindAccount
    await _pumpCompose(
      tester,
      adapter: ScriptedAdapter({}),
      storage: storage,
      store: store,
    );

    expect(find.byKey(const Key('compose.draft.prompt')), findsNothing);
    await tester.enterText(find.byKey(const Key('compose.text')), '无处安放');
    await tester.pump(const Duration(milliseconds: 350));
    expect(storage.writes, isEmpty);
    expect(storage.data[7], '别的账号的旧草稿');
  });

  testWidgets('会话登录即绑定当前账号:进入发布页提示继续上次编辑', (tester) async {
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) => ok({'access': 'a2', 'refresh': 'r2'}),
      'GET /users/me': (options) => ok(profileJson()),
      'GET /posts': (options) => ok(pageJson([postJson(id: 1, text: '广场动态')])),
      'GET /presence': (options) => ok({'results': []}),
    });
    await pumpApp(tester, adapter, prefs: {
      'auth.access': 'a',
      'auth.refresh': 'r',
      'auth.user_id': 7,
      'post_draft:7': '上次没发出去的话',
    });
    await tester.pumpAndSettle();
    await tester.tap(navTab('回声'));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('square.compose.plus')));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('compose.draft.prompt')), findsOneWidget);
    expect(find.text('继续上次编辑'), findsOneWidget);
    expect(find.text('丢弃'), findsOneWidget);

    // 默认落盘实现也走同一个键:`post_draft:{accountId}`(与 Web 同名)。
    await tester.tap(find.byKey(const Key('compose.draft.resume')));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const Key('compose.text')), '改成新的草稿');
    await tester.pump(const Duration(milliseconds: 350));
    final prefs = await SharedPreferences.getInstance();
    expect(prefs.getString('post_draft:7'), '改成新的草稿');
  });

  group('PostDraftStore 账号隔离与清理', () {
    test('退出登录清内存,磁盘保留;换号看不到,回到原账号还在', () async {
      final storage = _FakePostDraftStorage({7: '还没发出去'});
      final store = PostDraftStore(storage);
      await store.bindAccount(7);
      expect(store.draft, '还没发出去');

      store.reset();
      expect(store.draft, isNull);
      expect(storage.data[7], '还没发出去');

      await store.bindAccount(8);
      expect(store.draft, isNull);
      await store.save('8 号的草稿');
      expect(storage.data[8], '8 号的草稿');
      expect(storage.data[7], '还没发出去');

      store.reset();
      await store.bindAccount(7);
      expect(store.draft, '还没发出去');
    });

    test('注销成功清理当前账号草稿,不碰别的账号', () async {
      final storage = _FakePostDraftStorage({7: '7 号的草稿', 8: '8 号的草稿'});
      final store = PostDraftStore(storage);
      await store.bindAccount(8);
      expect(await store.clear(), isTrue);

      expect(storage.data[8], isNull);
      expect(storage.data[7], '7 号的草稿');
      expect(store.draft, isNull);
    });

    test('未绑定账号:读取为空,写入直接拒绝', () async {
      final storage = _FakePostDraftStorage({7: '旧草稿'});
      final store = PostDraftStore(storage);
      await store.preload();
      expect(store.draft, isNull);
      expect(await store.save('无处安放'), isFalse);
      expect(storage.writes, isEmpty);
      expect(storage.data[7], '旧草稿');
    });
  });
}
