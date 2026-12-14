import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:chatapp_app/core/providers.dart';
import 'package:chatapp_app/core/token_storage.dart';
import 'package:chatapp_app/core/token_store.dart';
import 'package:chatapp_app/im/im_client.dart';
import 'package:chatapp_app/im/im_manager.dart';

import '../support/fake_im_client.dart';
import '../support/scripted_adapter.dart';

void main() {
  late ScriptedAdapter adapter;
  late FakeImClient fake;

  ProviderContainer makeContainer() {
    final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))..httpClientAdapter = adapter;
    final container = ProviderContainer(overrides: [
      baseDioProvider.overrideWithValue(dio),
      refreshDioProvider.overrideWithValue(dio),
      // 测试没有平台通道:令牌存 SharedPreferences
      tokenStoreProvider.overrideWithValue(TokenStore(storage: SharedPreferencesTokenStorage())),
      imClientProvider.overrideWithValue(fake),
    ]);
    addTearDown(container.dispose);
    return container;
  }

  void stubUserSig() {
    adapter.routes['POST /im/user_sig'] = (options) => ok({
          'token': 'tok-abc',
          'ws_url': 'ws://test/im/ws',
          'http_url': 'http://test/im/api',
          'im_user_id': 'u3',
          'expire': 86400,
        });
  }

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    adapter = ScriptedAdapter({});
    fake = FakeImClient();
    addTearDown(fake.dispose);
  });

  test('login 成功:init → login → 已登录', () async {
    stubUserSig();
    final container = makeContainer();

    await container.read(imStatusProvider.notifier).login();

    expect(container.read(imStatusProvider), isA<ImLoggedIn>());
    expect(fake.log, ['init:u3', 'login:u3']);
  });

  test('拿 IM 凭证失败(403 封禁)→ ImFailed 带后端中文提示', () async {
    adapter.routes['POST /im/user_sig'] = (options) => jsonError(403, '账号已被封禁');
    final container = makeContainer();

    await container.read(imStatusProvider.notifier).login();

    final status = container.read(imStatusProvider);
    expect(status, isA<ImFailed>());
    expect((status as ImFailed).message, '账号已被封禁');
    expect(fake.log, isEmpty); // 没签名就不该碰 SDK
  });

  test('SDK 登录报错 → ImFailed 带错误码', () async {
    stubUserSig();
    fake.loginError = const ImException(40101, '登录已过期');
    final container = makeContainer();

    await container.read(imStatusProvider.notifier).login();

    expect((container.read(imStatusProvider) as ImFailed).message, contains('40101'));
  });

  test('logout:调 SDK 登出 → 未登录', () async {
    stubUserSig();
    final container = makeContainer();
    await container.read(imStatusProvider.notifier).login();

    await container.read(imStatusProvider.notifier).logout();

    expect(container.read(imStatusProvider), isA<ImLoggedOut>());
    expect(fake.log, ['init:u3', 'login:u3', 'logout']);
  });

  test('IM 凭证过期事件 → 自动重新拉凭证登录', () async {
    stubUserSig();
    final container = makeContainer();
    await container.read(imStatusProvider.notifier).login();

    fake.emit(const ImSigExpired());
    await pumpEventQueue();

    expect(container.read(imStatusProvider), isA<ImLoggedIn>());
    expect(fake.log, ['init:u3', 'login:u3', 'login:u3']);
  });

  test('40101 瞬时冲突 → 自动重试一次后成功', () async {
    stubUserSig();
    fake.loginErrorOnce = const ImException(40101, '登录已过期');
    final original = ImManager.loginRetryDelay;
    ImManager.loginRetryDelay = Duration.zero;
    addTearDown(() => ImManager.loginRetryDelay = original);
    final container = makeContainer();

    await container.read(imStatusProvider.notifier).login();

    expect(container.read(imStatusProvider), isA<ImLoggedIn>());
    expect(fake.log.where((l) => l.startsWith('login:')), hasLength(2)); // 试了两次
  });

  test('40101 持续失败 → ImFailed(不再无限重试)', () async {
    stubUserSig();
    fake.loginError = const ImException(40101, '登录已过期');
    final original = ImManager.loginRetryDelay;
    ImManager.loginRetryDelay = Duration.zero;
    addTearDown(() => ImManager.loginRetryDelay = original);
    final container = makeContainer();

    await container.read(imStatusProvider.notifier).login();

    expect((container.read(imStatusProvider) as ImFailed).message, contains('40101'));
    expect(fake.log.where((l) => l.startsWith('login:')), hasLength(2));
  });

  test('被踢下线 → 清凭证强制退出,状态回未登录', () async {
    SharedPreferences.setMockInitialValues({'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 7});
    stubUserSig();
    final container = makeContainer();
    await container.read(imStatusProvider.notifier).login();

    fake.emit(const ImKickedOffline());
    await pumpEventQueue();

    expect(container.read(imStatusProvider), isA<ImLoggedOut>());
    final store = container.read(tokenStoreProvider);
    expect(await store.refreshToken, isNull); // 凭证已清(会话唯一强退通道)
    expect(store.takeForceLogoutReason(), contains('其他设备'));
  });

  test('被踢下线的文案按服务端 reason 出:revoked / banned / deleted 各归各位', () async {
    for (final (reason, expected) in [
      ('revoked', '退出所有设备'),
      ('banned', '封禁'),
      ('deleted', '注销'),
      // 前向兼容:未知 reason 回落「其他设备登录」,不许空白
      ('whatever', '其他设备'),
    ]) {
      SharedPreferences.setMockInitialValues(
          {'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 7});
      stubUserSig();
      final container = makeContainer();
      await container.read(imStatusProvider.notifier).login();

      fake.emit(ImKickedOffline(reason: reason));
      await pumpEventQueue();

      expect(container.read(imStatusProvider), isA<ImLoggedOut>());
      final store = container.read(tokenStoreProvider);
      expect(store.takeForceLogoutReason(), contains(expected), reason: reason);
    }
  });
}
