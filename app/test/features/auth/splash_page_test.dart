import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/core/app_info.dart';

import '../../support/harness.dart';
import '../../support/scripted_adapter.dart';

const _loggedIn = {'auth.access': 'a', 'auth.refresh': 'r', 'auth.user_id': 7};

/// 比当前版本高一档的 min_app_version —— 不写死数字,升版本号不用回来改。
String _minAboveCurrent() {
  final parts = appVersion.split('.').map(int.parse).toList();
  return '${parts[0]}.${parts[1]}.${parts[2] + 1}';
}

/// 启动页的强更 / 启动失败 / 协议拒绝三个分支。
///
/// 为什么单独起一个文件:harness 的 `pumpApp` 默认把 `appConfigCheckEnabledProvider`
/// 关掉(绝大多数用例不想多一次 `/app/config`),强更分支只能在这里显式打开。
void main() {
  testWidgets('最低版本高于当前 → 停在强制更新页,不发后续启动请求', (tester) async {
    final min = _minAboveCurrent();
    final adapter = ScriptedAdapter({
      'GET /app/config': (options) => ok({
            'min_app_version': min,
            'latest_version': min,
            'download_url': 'https://chat.example/app.apk',
          }),
    });

    await pumpApp(tester, adapter,
        prefs: _loggedIn,
        appConfigCheckEnabled: true);
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('splash.forceUpdate')), findsOneWidget);
    expect(find.text('需要更新后才能继续使用'), findsOneWidget);
    expect(find.text('当前版本 $appVersion,最低要求 $min'), findsOneWidget);
    expect(find.byKey(const Key('splash.download')), findsOneWidget);
    // 没有继续走协议 / 静默登录
    expect(find.byKey(const Key('login.phone')), findsNothing);
    expect(adapter.log.where((r) => r.path == '/auth/token/refresh'), isEmpty);
  });

  testWidgets('强制更新页「复制下载地址」把链接塞进剪贴板', (tester) async {
    const url = 'https://chat.example/app.apk';
    final clipboard = <String>[];
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(SystemChannels.platform, (call) async {
      if (call.method == 'Clipboard.setData') {
        clipboard.add((call.arguments as Map)['text'] as String);
      }
      return null;
    });
    addTearDown(() => TestDefaultBinaryMessengerBinding.instance
        .defaultBinaryMessenger
        .setMockMethodCallHandler(SystemChannels.platform, null));

    final min = _minAboveCurrent();
    final adapter = ScriptedAdapter({
      'GET /app/config': (options) => ok({
            'min_app_version': min,
            'latest_version': min,
            'download_url': url,
          }),
    });
    await pumpApp(tester, adapter,
        appConfigCheckEnabled: true);
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('splash.download')));
    await tester.pumpAndSettle();

    expect(clipboard, [url]);
  });

  testWidgets('强制更新但没给下载地址 → 不渲染「复制下载地址」按钮', (tester) async {
    final min = _minAboveCurrent();
    final adapter = ScriptedAdapter({
      'GET /app/config': (options) => ok({
            'min_app_version': min,
            'latest_version': min,
            'download_url': '',
          }),
    });
    await pumpApp(tester, adapter,
        appConfigCheckEnabled: true);
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('splash.forceUpdate')), findsOneWidget);
    expect(find.byKey(const Key('splash.download')), findsNothing);
  });

  testWidgets('版本够新 → 不拦截,照常进登录页', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /app/config': (options) => ok({
            'min_app_version': appVersion,
            'latest_version': appVersion,
            'download_url': 'https://chat.example/app.apk',
          }),
    });
    await pumpApp(tester, adapter,
        appConfigCheckEnabled: true);
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('splash.forceUpdate')), findsNothing);
    expect(find.byKey(const Key('login.phone')), findsOneWidget);
  });

  testWidgets('版本接口打不开 → 不阻断启动(网络失败按旧版放行)', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /app/config': offline,
    });
    await pumpApp(tester, adapter,
        appConfigCheckEnabled: true);
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('splash.forceUpdate')), findsNothing);
    expect(find.byKey(const Key('login.phone')), findsOneWidget);
  });

  testWidgets('启动失败 → 「没能加载出来」+ 重试重新发起 bootstrap', (tester) async {
    final adapter = ScriptedAdapter({
      'POST /auth/token/refresh': (options) => jsonError(500, '服务器开小差了'),
    });
    await pumpApp(tester, adapter, prefs: _loggedIn);
    await tester.pumpAndSettle();

    expect(find.text('没能加载出来'), findsOneWidget);
    expect(find.text('服务器开小差了'), findsOneWidget);
    expect(find.byKey(const Key('splash.retry')), findsOneWidget);
    expect(adapter.log.where((r) => r.path == '/auth/token/refresh'), hasLength(1));

    await tester.tap(find.byKey(const Key('splash.retry')));
    await tester.pumpAndSettle();

    expect(adapter.log.where((r) => r.path == '/auth/token/refresh'), hasLength(2));
    expect(find.text('没能加载出来'), findsOneWidget); // 仍失败:留在错误态等下一次重试
  });

  testWidgets('拒绝协议 → 移动端调 SystemNavigator.pop 退出,并留在提示页', (tester) async {
    final platformCalls = <String>[];
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(SystemChannels.platform, (call) async {
      platformCalls.add(call.method);
      return null;
    });
    addTearDown(() => TestDefaultBinaryMessengerBinding.instance
        .defaultBinaryMessenger
        .setMockMethodCallHandler(SystemChannels.platform, null));

    await pumpApp(tester, ScriptedAdapter({}), prefs: {'legal.agreed_version': 0});
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 300));

    await tester.tap(find.byKey(const Key('agreement.decline')));
    await tester.pumpAndSettle();

    expect(find.text('需要同意《用户协议》与《隐私政策》才能使用本应用'), findsOneWidget);
    if (defaultTargetPlatform == TargetPlatform.android) {
      expect(platformCalls, contains('SystemNavigator.pop'));
    }
  });
}
