import 'dart:io';

import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:chatapp_app/core/app_info.dart';
import 'package:chatapp_app/core/providers.dart';
import 'package:chatapp_app/features/auth/ember_brand_mark.dart';
import 'package:chatapp_app/features/settings/about_page.dart';

import '../../support/harness.dart';
import '../../support/heart_theme.dart';
import '../../support/scripted_adapter.dart';

void main() {
  late ScriptedAdapter adapter;

  setUp(() {
    // apiClientProvider 会挂 AuthInterceptor,它读凭证要走 SharedPreferences
    SharedPreferences.setMockInitialValues({});
    adapter = ScriptedAdapter({});
  });

  /// 关于页现在要读 `GET /app/config`(Riverpod 取数),所以必须带 ProviderScope +
  /// 假网络 —— 与生产同一条路径(真 ApiClient 走 `baseDioProvider`)。
  Future<void> pumpAbout(WidgetTester tester) async {
    final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))
      ..httpClientAdapter = adapter;
    final container = ProviderContainer(overrides: [
      baseDioProvider.overrideWithValue(dio),
      refreshDioProvider.overrideWithValue(dio),
    ]);
    addTearDown(container.dispose);
    await tester.pumpWidget(UncontrolledProviderScope(
      container: container,
      child: MaterialApp(theme: heartTheme, home: const AboutPage()),
    ));
    await tester.pumpAndSettle();
  }

  /// 点一次「检查更新」并等请求与文案落地。
  Future<void> checkUpdate(WidgetTester tester) async {
    await tester.tap(find.byKey(const Key('about.checkUpdate')));
    await tester.pumpAndSettle();
  }

  /// 「比当前版本新一档」的版本名(patch +1)。
  ///
  /// 用例里写死具体数字会在版本号涨到那个数字时变成「相等」而失败(1.0.16 就是这么红的),
  /// 所以从 `appVersion` 推出来,升版本号不必回来改本文件。
  String newerThanAppVersion() {
    final parts = appVersion.split('.').map(int.parse).toList();
    return '${parts[0]}.${parts[1]}.${parts[2] + 1}';
  }

  /// `GET /app/config` 的响应;`latest` 决定「有没有新版本」。
  Responder configRoute({
    required String latest,
    String min = '1.0.0',
    String download = 'https://chat.shiliu153.cn/chatapp-latest.apk',
  }) =>
      (options) => ok({
            'min_app_version': min,
            'latest_version': latest,
            'download_url': download,
          });

  testWidgets('展示应用名、版本、检查更新与协议入口', (tester) async {
    await pumpAbout(tester);

    // 版本号以 pubspec.yaml 为唯一事实来源(与 test/core/app_info_test.dart 同口径),
    // 期望值从文件读而不是写死 —— 升版本号时不需要手改本文件。
    final pubspec = File('pubspec.yaml').readAsStringSync();
    final match = RegExp(r'^version:\s*([^\s]+)', multiLine: true).firstMatch(pubspec);
    expect(match, isNotNull, reason: 'pubspec.yaml 必须有 version 行');
    final version = match!.group(1)!.split('+').first;

    expect(find.text('好巧'), findsOneWidget);
    // 品牌区与启动 / 登录页共用同一个好巧图形(EmberBrandMark,#996)
    final brandImage = tester.widget<Image>(
      find.descendant(
        of: find.byType(EmberBrandMark),
        matching: find.byType(Image),
      ),
    );
    expect(
      (brandImage.image as AssetImage).assetName,
      'assets/brand/brand_mark.png',
    );
    expect(find.byKey(const Key('about.version')), findsOneWidget);
    expect(find.text('版本 $version'), findsOneWidget);
    expect(find.byKey(const Key('about.checkUpdate')), findsOneWidget);
    expect(find.byKey(const Key('about.agreement')), findsOneWidget);
    expect(find.byKey(const Key('about.privacy')), findsOneWidget);
    // 还没点过按钮:结果区不占位
    expect(find.byKey(const Key('about.updateText')), findsNothing);
  });

  testWidgets('相等 → 「已是最新版本」,不给下载入口', (tester) async {
    adapter.routes['GET /app/config'] = configRoute(latest: appVersion);
    await pumpAbout(tester);
    await checkUpdate(tester);

    expect(find.text('已是最新版本($appVersion)'), findsOneWidget);
    expect(find.byKey(const Key('about.copyDownload')), findsNothing);
    // 公开接口:路径与契约一致
    expect(adapter.log.last.path, '/app/config');
  });

  testWidgets('更旧 → 仍算「已是最新」:服务端 1.0.9 不许说比 1.0.15 新', (tester) async {
    // 这条就是「不许按字符串比」的守卫:字符串里 '1.0.9' > '1.0.15'
    adapter.routes['GET /app/config'] = configRoute(latest: '1.0.9');
    await pumpAbout(tester);
    await checkUpdate(tester);

    expect(find.text('已是最新版本($appVersion)'), findsOneWidget);
    expect(find.byKey(const Key('about.copyDownload')), findsNothing);
  });

  testWidgets('更新 → 提示目标版本号,并可按既有做法复制下载地址', (tester) async {
    final newer = newerThanAppVersion();
    final download = 'https://chat.shiliu153.cn/chatapp-$newer.apk';
    adapter.routes['GET /app/config'] =
        configRoute(latest: newer, download: download);
    // 剪贴板走平台通道:单测里不铺假实现会抛 MissingPluginException
    final clipboard = <String>[];
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(SystemChannels.platform, (call) async {
      if (call.method == 'Clipboard.setData') {
        clipboard.add((call.arguments as Map<Object?, Object?>)['text']! as String);
      }
      return null;
    });
    addTearDown(() => TestDefaultBinaryMessengerBinding
        .instance.defaultBinaryMessenger
        .setMockMethodCallHandler(SystemChannels.platform, null));

    await pumpAbout(tester);
    await checkUpdate(tester);

    expect(find.text('发现新版本 $newer(当前 $appVersion)'), findsOneWidget);
    expect(find.byKey(const Key('about.copyDownload')), findsOneWidget);

    // 「打开 download_url」的 App 侧口径:复制到剪贴板(与启动页 splash.download 一致)
    await tester.tap(find.byKey(const Key('about.copyDownload')));
    await tester.pumpAndSettle();
    expect(clipboard, [download]);
    expect(find.text('下载地址已复制'), findsOneWidget);
    await drainToast(tester);
  });

  testWidgets('失败 → 后端 message 原样展示,不静默', (tester) async {
    adapter.routes['GET /app/config'] =
        (options) => jsonError(400, '版本服务暂时不可用');
    await pumpAbout(tester);
    await checkUpdate(tester);

    expect(find.text('版本服务暂时不可用'), findsOneWidget);
    // 失败不露出下载入口
    expect(find.byKey(const Key('about.copyDownload')), findsNothing);
  });
}
