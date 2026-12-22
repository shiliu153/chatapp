import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:chatapp_app/core/providers.dart';
import 'package:chatapp_app/core/token_storage.dart';
import 'package:chatapp_app/core/token_store.dart';
import 'package:chatapp_app/features/auth/session.dart';
import 'package:chatapp_app/features/bot/bot_card_controller.dart';
import 'package:chatapp_app/features/bot/memories_controller.dart';
import 'package:chatapp_app/features/discovery/discovery_controller.dart';
import 'package:chatapp_app/features/discovery/likes_received_controller.dart';
import 'package:chatapp_app/features/discovery/models.dart';
import 'package:chatapp_app/features/discovery/visits_controller.dart';
import 'package:chatapp_app/features/notifications/notifications_controller.dart';
import 'package:chatapp_app/im/im_client.dart';
import 'package:chatapp_app/im/im_manager.dart';

import '../../support/fake_im_client.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';

/// 换号后「按账号隔离」的缓存 provider 必须全部按新账号重拉(#964)。
///
/// 这些 provider 都是非 autoDispose、也不 watch `sessionProvider` 的常驻缓存:
/// 只靠 `SessionController._resetUserScopedCaches()` 的 invalidate 才会重建。
/// 漏掉任何一个,新账号就会看到上一个账号的数据(被顶号换号后角标还挂着旧数字)。

const _phoneA = '13800138000';
const _phoneB = '13900139000';
const _accessA = 'access-a';
const _accessB = 'access-b';

/// 用请求头里的 access token 分辨「这次请求是哪个账号发的」。
///
/// 不靠测试里另设的变量:响应跟着真实令牌走,才能同时证明重拉的请求带的是新账号的令牌。
String _who(RequestOptions options) {
  final auth = options.headers['Authorization'] as String? ?? '';
  return auth == 'Bearer $_accessB' ? 'B' : 'A';
}

/// 按账号返回不同数据的假后端;A / B 的文案与数字都不同,旧值一眼可辨。
Map<String, Responder> _routes() => {
      'POST /auth/sms/verify': (options) {
        final phone = (options.data as Map<String, dynamic>)['phone'];
        final isB = phone == _phoneB;
        return ok({
          'access': isB ? _accessB : _accessA,
          'refresh': isB ? 'refresh-b' : 'refresh-a',
          'is_new_user': false,
          'user_id': isB ? 8 : 7,
        });
      },
      'POST /im/user_sig': (options) => ok({
            'backend': 'self',
            'token': 'tok',
            'ws_url': 'ws://test/im/ws',
            'http_url': 'http://test/im/api',
            'im_user_id': 'u7',
            'expire': 86400,
          }),
      'GET /discovery/likes': (options) {
        final who = _who(options);
        return ok(cursorPageJson([
          likeReceivedJson(userId: who == 'A' ? 11 : 12, nickname: '喜欢我的人-$who'),
        ], count: who == 'A' ? 1 : 2));
      },
      'GET /discovery/likes/count': (options) =>
          ok({'count': _who(options) == 'A' ? 1 : 2}),
      'GET /discovery/visits': (options) {
        final who = _who(options);
        return ok(cursorPageJson([
          visitJson(userId: who == 'A' ? 21 : 22, nickname: '访客-$who'),
        ], count: who == 'A' ? 1 : 2));
      },
      'GET /discovery/visits/count': (options) =>
          ok({'count': _who(options) == 'A' ? 1 : 2}),
      'GET /discovery/daily': (options) {
        final who = _who(options);
        return ok(dailyJson(candidates: [
          candidateJson(userId: who == 'A' ? 31 : 32, nickname: '今日精选-$who'),
        ]));
      },
      'GET /discovery/candidates': (options) {
        final who = _who(options);
        return ok([candidateJson(userId: who == 'A' ? 41 : 42, nickname: '候选-$who')]);
      },
      'GET /bots/recommended': (options) {
        final who = _who(options);
        return ok(botRecommendedJson(
          instance: botInstanceJson(
            userId: who == 'A' ? 37 : 38,
            name: '搭子-$who',
          ),
        ));
      },
      'GET /bots/status': (options) =>
          ok({'bound': true, 'online': true, 'reply_pending': false, 'session_id': 9}),
      'GET /bots/memories': (options) {
        final who = _who(options);
        return ok(botMemoriesJson(items: [
          botMemoryJson(id: 'mem-$who', content: '记忆-$who'),
        ]));
      },
      'GET /bots/binding': (options) => ok({
            'memory_enabled': _who(options) == 'A',
            'proactive_enabled': true,
          }),
      'GET /notifications': (options) {
        final who = _who(options);
        return ok(cursorPageJson([
          notificationJson(id: 1, text: '通知-$who'),
        ], count: who == 'A' ? 1 : 2));
      },
      'GET /notifications/unread_count': (options) =>
          ok({'unread': _who(options) == 'A' ? 1 : 2}),
    };

/// 换号时必须重建的缓存,以及它们各自打的那个接口(用于断言「确实重新请求了」)。
const _cachePaths = [
  'GET /discovery/likes',
  'GET /discovery/likes/count',
  'GET /discovery/visits',
  'GET /discovery/visits/count',
  'GET /discovery/daily',
  'GET /discovery/candidates',
  'GET /bots/recommended',
  'GET /bots/status',
  'GET /bots/memories',
  'GET /bots/binding',
  'GET /notifications',
  'GET /notifications/unread_count',
];

int _calls(ScriptedAdapter adapter, String path) => adapter.log
    .where((options) => '${options.method} ${options.path}' == path)
    .length;

void main() {
  late ScriptedAdapter adapter;
  late FakeImClient fakeIm;

  ProviderContainer makeContainer() {
    final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))
      ..httpClientAdapter = adapter;
    final refreshDio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))
      ..httpClientAdapter = adapter;
    return ProviderContainer(overrides: [
      baseDioProvider.overrideWithValue(dio),
      refreshDioProvider.overrideWithValue(refreshDio),
      // 测试没有平台通道:令牌存 SharedPreferences,用例里的 prefs 播种才有效
      tokenStoreProvider
          .overrideWithValue(TokenStore(storage: SharedPreferencesTokenStorage())),
      imClientProvider.overrideWithValue(fakeIm),
      // 关掉登录态心跳:否则用例结束还挂着周期 Timer
      heartbeatIntervalProvider.overrideWithValue(null),
    ]);
  }

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    adapter = ScriptedAdapter(_routes());
    fakeIm = FakeImClient();
    addTearDown(fakeIm.dispose);
  });

  Future<void> loginAs(ProviderContainer container, String phone) async {
    await container.read(sessionProvider.notifier).login(phone, '123456');
    await pumpEventQueue();
  }

  /// A 登录后读一遍所有受影响的 provider:此时每条链路都已缓存了 A 的数据。
  Future<void> readAll(ProviderContainer container) async {
    await container.read(likesReceivedProvider.future);
    await container.read(likesReceivedCountProvider.future);
    await container.read(visitsProvider.future);
    await container.read(visitsCountProvider.future);
    await container.read(dailyProvider.future);
    await container.read(botCardProvider.future);
    await container.read(botBindingProvider.future);
    await container.read(botMemoriesProvider.future);
    await container.read(notificationsProvider.future);
    await container.read(notificationsUnreadCountProvider.future);
    await container.read(discoveryProvider.future);
  }

  void expectValuesOf(ProviderContainer container, String who) {
    final likes = container.read(likesReceivedProvider).value!;
    expect(likes.items.single.candidate.nickname, '喜欢我的人-$who');
    expect(likes.count, who == 'A' ? 1 : 2);
    expect(container.read(likesReceivedCountProvider).value, who == 'A' ? 1 : 2);

    final visits = container.read(visitsProvider).value!;
    expect(visits.items.single.candidate.nickname, '访客-$who');
    expect(visits.count, who == 'A' ? 1 : 2);
    expect(container.read(visitsCountProvider).value, who == 'A' ? 1 : 2);

    expect(container.read(dailyProvider).value!.candidates.single.nickname, '今日精选-$who');
    expect(container.read(discoveryProvider).value!.single.nickname, '候选-$who');

    final card = container.read(botCardProvider).value!;
    expect(card.instance?.name, '搭子-$who');
    expect(container.read(botBindingProvider).value?.name, '搭子-$who');
    final memories = container.read(botMemoriesProvider).value!;
    expect(memories.items.single.content, '记忆-$who');
    expect(memories.memoryEnabled, who == 'A');

    final notifications = container.read(notificationsProvider).value!;
    expect(notifications.items.single.text, '通知-$who');
    expect(container.read(notificationsUnreadCountProvider).value, who == 'A' ? 1 : 2);
  }

  test('退出登录后换号:所有按账号隔离的缓存都按新账号重新请求', () async {
    final container = makeContainer();
    addTearDown(container.dispose);

    await loginAs(container, _phoneA);
    // 发现页临时筛选也是按号隔离的:A 筛过的条件不能带到 B 身上
    container
        .read(discoveryFilterProvider.notifier)
        .apply(const DiscoveryFilter(city: '上海'));
    await readAll(container);
    expectValuesOf(container, 'A');
    expect(container.read(discoveryFilterProvider).city, '上海');
    expect(
      adapter.log
          .lastWhere((options) => options.path == '/discovery/candidates')
          .queryParameters['city'],
      '上海',
    );

    final before = {for (final path in _cachePaths) path: _calls(adapter, path)};

    await container.read(sessionProvider.notifier).logout();
    await pumpEventQueue();
    await loginAs(container, _phoneB);

    // 换号后筛选态回到默认
    expect(container.read(discoveryFilterProvider), DiscoveryFilter.none);

    await readAll(container);

    // 每个缓存都按 B 重新请求了
    for (final path in _cachePaths) {
      expect(_calls(adapter, path), greaterThan(before[path]!),
          reason: '$path 没有按新账号重新请求');
    }
    // 旧值不可见
    expectValuesOf(container, 'B');
    expect(container.read(discoveryProvider).value!.single.userId, 42);
    // B 的候选请求不带 A 的临时筛选
    expect(
      adapter.log
          .lastWhere((options) => options.path == '/discovery/candidates')
          .queryParameters
          .containsKey('city'),
      isFalse,
    );
  });

  test('被顶号(40101)后换号:所有按账号隔离的缓存都按新账号重新请求', () async {
    final container = makeContainer();
    addTearDown(container.dispose);

    await loginAs(container, _phoneA);
    await readAll(container);
    expectValuesOf(container, 'A');

    final before = {for (final path in _cachePaths) path: _calls(adapter, path)};

    // IM 的 kicked 帧 → 清凭证 → SessionController 强退
    fakeIm.emit(const ImKickedOffline());
    await pumpEventQueue();
    expect(container.read(sessionProvider), isA<SessionLoggedOut>());

    await loginAs(container, _phoneB);
    await readAll(container);

    for (final path in _cachePaths) {
      expect(_calls(adapter, path), greaterThan(before[path]!),
          reason: '$path 没有按新账号重新请求');
    }
    expectValuesOf(container, 'B');
  });
}
