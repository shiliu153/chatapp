import 'package:dio/dio.dart';
import 'package:fake_async/fake_async.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_riverpod/misc.dart' show Override;
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:chatapp_app/core/providers.dart';
import 'package:chatapp_app/core/token_storage.dart';
import 'package:chatapp_app/core/token_store.dart';
import 'package:chatapp_app/features/auth/session.dart';
import 'package:chatapp_app/features/chat/draft_store.dart';
import 'package:chatapp_app/im/im_manager.dart';

import '../../support/fake_im_client.dart';
import '../../support/scripted_adapter.dart';

void main() {
  late ScriptedAdapter adapter;
  late FakeImClient fakeIm;

  ProviderContainer makeContainer({List<Override> overrides = const []}) {
    final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))..httpClientAdapter = adapter;
    final refreshDio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))..httpClientAdapter = adapter;
    return ProviderContainer(overrides: [
      baseDioProvider.overrideWithValue(dio),
      refreshDioProvider.overrideWithValue(refreshDio),
      // 测试没有平台通道:令牌存 SharedPreferences,用例里的 prefs 播种才有效
      tokenStoreProvider.overrideWithValue(TokenStore(storage: SharedPreferencesTokenStorage())),
      imClientProvider.overrideWithValue(fakeIm),
      ...overrides,
    ]);
  }

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    adapter = ScriptedAdapter({});
    fakeIm = FakeImClient();
    addTearDown(fakeIm.dispose);
  });

  test('心跳:登录态下定期自检,被顶号(40101)自动退出', () {
    fakeAsync((async) {
      SharedPreferences.setMockInitialValues(
          {'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 7});
      adapter.routes['POST /auth/token/refresh'] = (options) => ok({'access': 'a2', 'refresh': 'r2'});
      // 心跳请求(带新令牌)返回单设备冲突
      adapter.routes['GET /users/me'] =
          (options) => ok({'code': 40101, 'message': '账号已在其他设备登录,请重新登录'}, status: 401);
      final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))..httpClientAdapter = adapter;
      final refreshDio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))..httpClientAdapter = adapter;
      final container = ProviderContainer(overrides: [
        baseDioProvider.overrideWithValue(dio),
        refreshDioProvider.overrideWithValue(refreshDio),
        tokenStoreProvider
            .overrideWithValue(TokenStore(storage: SharedPreferencesTokenStorage())),
        imClientProvider.overrideWithValue(fakeIm),
        heartbeatIntervalProvider.overrideWithValue(const Duration(seconds: 30)),
      ]);
      var done = false;
      container.read(sessionProvider.notifier).bootstrap().then((_) => done = true);
      async.elapse(const Duration(seconds: 1));   // bootstrap 完成(签名/网络都是即时的)
      expect(done, isTrue);
      expect(container.read(sessionProvider), isA<SessionLoggedIn>());

      async.elapse(const Duration(seconds: 31));  // 心跳触发

      expect(container.read(sessionProvider), isA<SessionLoggedOut>());
      expect(container.read(tokenStoreProvider).takeForceLogoutReason(), contains('其他设备'));
      container.dispose();
    });
  });

  test('没有 refresh token → 未登录', () async {
    final container = makeContainer();
    addTearDown(container.dispose);
    await container.read(sessionProvider.notifier).bootstrap();
    expect(container.read(sessionProvider), isA<SessionLoggedOut>());
  });

  test('有 refresh token → 静默刷新成功 → 已登录', () async {
    SharedPreferences.setMockInitialValues(
        {'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 7});
    adapter.routes['POST /auth/token/refresh'] = (options) => ok({'access': 'a2', 'refresh': 'r2'});
    final container = makeContainer();
    addTearDown(container.dispose);
    await container.read(sessionProvider.notifier).bootstrap();
    expect(container.read(sessionProvider), isA<SessionLoggedIn>());
  });

  test('refresh 被拒(401)→ 清空凭证并回登录页', () async {
    SharedPreferences.setMockInitialValues(
        {'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 7});
    adapter.routes['POST /auth/token/refresh'] = (options) => jsonError(401, 'Token 无效或已过期');
    final container = makeContainer();
    addTearDown(container.dispose);
    await container.read(sessionProvider.notifier).bootstrap();
    expect(container.read(sessionProvider), isA<SessionLoggedOut>());
    expect((await SharedPreferences.getInstance()).getString('auth.refresh'), isNull);
  });

  test('网络失败 → 启动失败,凭证保留可重试', () async {
    SharedPreferences.setMockInitialValues(
        {'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 7});
    adapter.routes['POST /auth/token/refresh'] = offline;
    final container = makeContainer();
    addTearDown(container.dispose);
    // 测试里省掉重试间隔(生产 1 秒);重试次数不变
    final originalDelay = SessionController.bootRetryDelay;
    SessionController.bootRetryDelay = Duration.zero;
    addTearDown(() => SessionController.bootRetryDelay = originalDelay);
    await container.read(sessionProvider.notifier).bootstrap();
    expect(container.read(sessionProvider), isA<SessionBootFailed>());
    expect((await SharedPreferences.getInstance()).getString('auth.refresh'), 'r');
  });

  test('网络抖动一次就恢复 → 不弹错误页', () async {
    SharedPreferences.setMockInitialValues(
        {'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 7});
    var calls = 0;
    adapter.routes['POST /auth/token/refresh'] = (options) {
      calls++;
      if (calls == 1) {
        throw DioException.connectionError(requestOptions: options, reason: '瞬断');
      }
      return ok({'access': 'a2', 'refresh': 'r2'});
    };
    final container = makeContainer();
    addTearDown(container.dispose);
    final originalDelay = SessionController.bootRetryDelay;
    SessionController.bootRetryDelay = Duration.zero;
    addTearDown(() => SessionController.bootRetryDelay = originalDelay);
    await container.read(sessionProvider.notifier).bootstrap();
    expect(container.read(sessionProvider), isA<SessionLoggedIn>());
    expect(calls, 2);
  });

  test('登录成功 → 凭证落盘 + 已登录', () async {
    adapter.routes['POST /auth/sms/verify'] =
        (options) => ok({'access': 'a3', 'refresh': 'r3', 'is_new_user': true, 'user_id': 9});
    final container = makeContainer();
    addTearDown(container.dispose);
    final result = await container.read(sessionProvider.notifier).login('13800138000', '123456');
    expect(result.isNewUser, isTrue);
    expect(container.read(sessionProvider), isA<SessionLoggedIn>());
    expect(await container.read(tokenStoreProvider).userId, 9);
  });

  test('登出 → 凭证清空 + 未登录', () async {
    adapter.routes['POST /auth/sms/verify'] =
        (options) => ok({'access': 'a3', 'refresh': 'r3', 'is_new_user': false, 'user_id': 9});
    final container = makeContainer();
    addTearDown(container.dispose);
    await container.read(sessionProvider.notifier).login('13800138000', '123456');
    await container.read(sessionProvider.notifier).logout();
    expect(container.read(sessionProvider), isA<SessionLoggedOut>());
    expect(await container.read(tokenStoreProvider).refreshToken, isNull);
  });

  test('登录成功 → 触发 IM 登录', () async {
    adapter.routes['POST /auth/sms/verify'] =
        (options) => ok({'access': 'a3', 'refresh': 'r3', 'is_new_user': false, 'user_id': 9});
    adapter.routes['POST /im/user_sig'] = (options) => ok({
          'backend': 'self',
          'token': 'tok',
          'ws_url': 'ws://test/im/ws',
          'http_url': 'http://test/im/api',
          'im_user_id': 'u9',
          'expire': 86400,
        });
    final container = makeContainer();
    addTearDown(container.dispose);

    await container.read(sessionProvider.notifier).login('13800138000', '123456');
    await pumpEventQueue();

    expect(fakeIm.log, contains('login:u9'));
  });

  test('登出 → 触发 IM 登出(防串号)', () async {
    adapter.routes['POST /auth/sms/verify'] =
        (options) => ok({'access': 'a3', 'refresh': 'r3', 'is_new_user': false, 'user_id': 9});
    adapter.routes['POST /im/user_sig'] = (options) => ok({
          'backend': 'self',
          'token': 'tok',
          'ws_url': 'ws://test/im/ws',
          'http_url': 'http://test/im/api',
          'im_user_id': 'u9',
          'expire': 86400,
        });
    final container = makeContainer();
    addTearDown(container.dispose);
    await container.read(sessionProvider.notifier).login('13800138000', '123456');
    await pumpEventQueue();

    await container.read(sessionProvider.notifier).logout();
    await pumpEventQueue();

    expect(fakeIm.log, contains('logout'));
  });

  test('登录 → 草稿镜像装的是这个账号的;换号登录换掉(S11)', () async {
    SharedPreferences.setMockInitialValues({'chat_draft:7:u9': 'A 号的草稿'});
    var userId = 7;
    adapter.routes['POST /auth/sms/verify'] = (options) =>
        ok({'access': 'a', 'refresh': 'r', 'is_new_user': false, 'user_id': userId});
    final container = makeContainer();
    addTearDown(container.dispose);

    await container.read(sessionProvider.notifier).login('13800138000', '123456');
    await pumpEventQueue();
    expect(container.read(draftStoreProvider)['u9'], 'A 号的草稿');

    // 退出登录:镜像立刻空,磁盘不动
    await container.read(sessionProvider.notifier).logout();
    await pumpEventQueue();
    expect(container.read(draftStoreProvider), isEmpty);

    // 换了账号 B,还是同一个对端:上一个号的草稿不能出现
    userId = 8;
    await container.read(sessionProvider.notifier).login('13900139000', '123456');
    await pumpEventQueue();
    expect(container.read(draftStoreProvider), isEmpty);
    expect((await SharedPreferences.getInstance()).getString('chat_draft:7:u9'), 'A 号的草稿');
  });

  test('冷启动静默登录也绑定草稿账号(S11)', () async {
    SharedPreferences.setMockInitialValues({
      'auth.access': 'a',
      'auth.refresh': 'r',
      'auth.user_id': 7,
      'chat_draft:7:u9': '冷启动也要在',
    });
    adapter.routes['POST /auth/token/refresh'] = (options) => ok({'access': 'a2', 'refresh': 'r2'});
    final container = makeContainer();
    addTearDown(container.dispose);

    await container.read(sessionProvider.notifier).bootstrap();
    await pumpEventQueue();

    expect(container.read(sessionProvider), isA<SessionLoggedIn>());
    expect(container.read(draftStoreProvider)['u9'], '冷启动也要在');
  });

  test('被顶下线(401 + 40101)→ 草稿镜像清空,磁盘保留(S11)', () async {
    SharedPreferences.setMockInitialValues({
      'auth.access': 'a',
      'auth.refresh': 'r',
      'auth.user_id': 7,
      'chat_draft:7:u9': 'A 号的草稿',
    });
    adapter.routes['POST /auth/token/refresh'] = (options) => ok({'access': 'a2', 'refresh': 'r2'});
    adapter.routes['GET /users/me'] =
        (options) => ok({'code': 40101, 'message': '账号已在其他设备登录,请重新登录'}, status: 401);
    final container = makeContainer(overrides: [
      heartbeatIntervalProvider.overrideWithValue(const Duration(milliseconds: 20)),
    ]);
    addTearDown(container.dispose);

    await container.read(sessionProvider.notifier).bootstrap();
    await pumpEventQueue();
    expect(container.read(draftStoreProvider)['u9'], 'A 号的草稿');

    // 心跳自检撞上 40101 → AuthInterceptor 强退 → _forceLogout 清镜像
    await Future<void>.delayed(const Duration(milliseconds: 80));

    expect(container.read(sessionProvider), isA<SessionLoggedOut>());
    expect(container.read(draftStoreProvider), isEmpty);
    expect((await SharedPreferences.getInstance()).getString('chat_draft:7:u9'), 'A 号的草稿');
  });
}
