import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:mobile_scanner/mobile_scanner.dart';

import 'package:chatapp_app/features/friends/scan_page.dart';

import '../../support/heart_theme.dart';

/// 扫码页(`/friends/scan`):整页在单测里从没跑过 —— 这条文件用假
/// `MobileScannerPlatform` 把相机的启动/停止/出帧都接管掉。
///
/// 覆盖口径(issue #819 第 4 条纪律):
/// 1. 只认 `chatapp://add/` 前缀,扫到别的码只提示、不跳转;
/// 2. 命中邀请码 → 跳 `/friends/request?payload=…`(原样编码),回来还能再扫;
/// 3. 权限被拒不能白屏 → 明确引导 + 「重试」按钮(重试 = 重新 start)。
class _FakeScannerPlatform extends MobileScannerPlatform {
  final StreamController<BarcodeCapture?> barcodes =
      StreamController<BarcodeCapture?>.broadcast();

  int starts = 0;
  int stops = 0;

  /// 下一次(以及之后每次)start 抛什么错;null 表示正常启动。
  MobileScannerException? startError;

  @override
  Stream<BarcodeCapture?> get barcodesStream => barcodes.stream;

  @override
  Stream<TorchState> get torchStateStream => const Stream<TorchState>.empty();

  @override
  Stream<double> get zoomScaleStateStream => const Stream<double>.empty();

  @override
  Future<MobileScannerViewAttributes> start(StartOptions startOptions) async {
    starts += 1;
    final error = startError;
    if (error != null) throw error;
    return const MobileScannerViewAttributes(
      cameraDirection: CameraFacing.back,
      currentTorchMode: TorchState.off,
      size: Size(640, 480),
    );
  }

  @override
  Future<void> stop() async {
    stops += 1;
  }

  @override
  Future<void> pause() async {}

  @override
  Future<void> dispose() async {}

  @override
  Future<void> updateScanWindow(Rect? window) async {}

  @override
  Widget buildCameraView() => const SizedBox.expand();
}

void main() {
  late MobileScannerPlatform original;
  late _FakeScannerPlatform scanner;

  setUp(() {
    original = MobileScannerPlatform.instance;
    scanner = _FakeScannerPlatform();
    MobileScannerPlatform.instance = scanner;
  });

  tearDown(() async {
    MobileScannerPlatform.instance = original;
    MobileScannerController.resetPlatformSessionOwner();
    await scanner.barcodes.close();
  });

  /// 起扫码页。`/friends/request` 用一句带 payload 的替身页,只验跳转参数。
  Future<void> pumpScan(WidgetTester tester) async {
    final router = GoRouter(
      initialLocation: '/friends/scan',
      routes: [
        GoRoute(path: '/friends/scan', builder: (_, _) => const ScanPage()),
        GoRoute(
          path: '/friends/request',
          builder: (context, state) => Scaffold(
            body: Text('REQ:${state.uri.queryParameters['payload'] ?? ''}'),
          ),
        ),
      ],
    );
    await tester.pumpWidget(ProviderScope(
      child: MaterialApp.router(theme: heartTheme, routerConfig: router),
    ));
    await tester.pumpAndSettle();
  }

  Future<void> emit(WidgetTester tester, String? raw) async {
    scanner.barcodes.add(BarcodeCapture(
      barcodes: [if (raw != null) Barcode(rawValue: raw)],
    ));
    await tester.pumpAndSettle();
  }

  testWidgets('进入页面就拉起相机,并显示取景提示', (tester) async {
    await pumpScan(tester);

    expect(scanner.starts, 1);
    expect(find.text('把对方的二维码放进框里'), findsOneWidget);
    expect(find.byKey(const Key('scan.notice')), findsOneWidget);
    expect(find.byKey(const Key('scan.back')), findsOneWidget);
  });

  testWidgets('扫到非本站二维码:只就地提示,不跳转也不停相机', (tester) async {
    await pumpScan(tester);

    await emit(tester, 'https://example.com/not-ours');

    expect(find.text('这不是柳岸的二维码'), findsOneWidget);
    expect(find.textContaining('REQ:'), findsNothing);
    expect(scanner.stops, 0);
    expect(find.text('把对方的二维码放进框里'), findsNothing);
  });

  testWidgets('扫到邀请码 → 停相机并跳 /friends/request?payload=(原样编码)', (tester) async {
    await pumpScan(tester);
    const payload = 'chatapp://add/u/8?e=1765000000&k=9f2c';

    await emit(tester, payload);

    expect(find.text('REQ:$payload'), findsOneWidget);
    expect(scanner.stops, 1);
  });

  testWidgets('从申请页返回:重新起相机,可以再扫一张', (tester) async {
    await pumpScan(tester);
    await emit(tester, 'chatapp://add/u/8?e=1&k=abc');
    expect(find.textContaining('REQ:'), findsOneWidget);

    tester.state<NavigatorState>(find.byType(Navigator)).pop();
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('scan.notice')), findsOneWidget);
    expect(scanner.starts, 2); // 首次进入 1 次 + 返回后重新 start 1 次
    expect(scanner.stops, 1);
  });

  testWidgets('空帧 / rawValue 为空:忽略,不提示也不跳转', (tester) async {
    await pumpScan(tester);

    await emit(tester, null);
    await emit(tester, '');

    expect(find.byKey(const Key('scan.notice')), findsOneWidget);
    expect(find.text('这不是柳岸的二维码'), findsNothing);
    expect(find.textContaining('REQ:'), findsNothing);
  });

  testWidgets('跳转途中又连发几帧:只开一层申请页', (tester) async {
    await pumpScan(tester);
    const payload = 'chatapp://add/u/8?e=1&k=abc';

    scanner.barcodes.add(BarcodeCapture(barcodes: [Barcode(rawValue: payload)]));
    scanner.barcodes.add(BarcodeCapture(barcodes: [Barcode(rawValue: payload)]));
    scanner.barcodes.add(BarcodeCapture(barcodes: [Barcode(rawValue: payload)]));
    await tester.pumpAndSettle();

    expect(find.text('REQ:$payload'), findsOneWidget);
    expect(scanner.stops, 1);
  });

  testWidgets('权限被拒:不白屏,给明确引导 + 重试按钮;点重试重新拉起相机', (tester) async {
    scanner.startError = const MobileScannerException(
      errorCode: MobileScannerErrorCode.permissionDenied,
    );
    await pumpScan(tester);

    expect(find.byKey(const Key('scan.error')), findsOneWidget);
    expect(find.text('去设置里允许相机权限'), findsOneWidget);
    expect(find.byKey(const Key('scan.retry')), findsOneWidget);

    // 用户去系统设置里开了权限回来点重试
    scanner.startError = null;
    await tester.tap(find.byKey(const Key('scan.retry')));
    await tester.pumpAndSettle();

    expect(scanner.starts, 2);
    expect(find.byKey(const Key('scan.error')), findsNothing);
    expect(find.byKey(const Key('scan.notice')), findsOneWidget);
  });

  testWidgets('其它相机错误:给「相机没能打开」而不是权限文案', (tester) async {
    scanner.startError = const MobileScannerException(
      errorCode: MobileScannerErrorCode.genericError,
    );
    await pumpScan(tester);

    expect(find.text('相机没能打开'), findsOneWidget);
    expect(find.text('去设置里允许相机权限'), findsNothing);
  });
}
