import 'package:flutter/material.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import 'core/app_info.dart';
import 'core/theme/app_theme.dart';
import 'core/theme/theme_controller.dart';
import 'features/call/call_overlay.dart';
import 'router.dart';

class ChatApp extends ConsumerWidget {
  const ChatApp({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final router = ref.watch(routerProvider);
    return MaterialApp.router(
      title: appDisplayName,
      theme: buildAppTheme(brightness: Brightness.light),
      darkTheme: buildAppTheme(brightness: Brightness.dark),
      // 跟随系统 / 浅色 / 深色,由设置页的「外观」切换并落 shared_preferences。
      // 启动时的初值由 main.dart 预读注入(见 initialThemeModeProvider)。
      themeMode: ref.watch(themeModeProvider),
      locale: const Locale('zh', 'CN'),
      supportedLocales: const [Locale('zh', 'CN')],
      localizationsDelegates: const [
        GlobalMaterialLocalizations.delegate,
        GlobalWidgetsLocalizations.delegate,
        GlobalCupertinoLocalizations.delegate,
      ],
      routerConfig: router,
      // 全局语音通话(2026-12-31 计划 Task 11):挂在路由内容之外,切换页面/离开聊天页
      // 不卸载;来电条/结束提示直接叠加,全屏通话页推在根 Navigator 上以启用 PopScope。
      builder: (context, child) => CallOverlayHost(
        navigatorKey: router.routerDelegate.navigatorKey,
        child: child ?? const SizedBox.shrink(),
      ),
    );
  }
}
