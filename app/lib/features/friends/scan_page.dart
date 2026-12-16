import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:mobile_scanner/mobile_scanner.dart';
import 'package:phosphor_glyphs/phosphor_glyphs.dart';

import '../../core/theme/app_typography.dart';
import '../../core/theme/ember_theme_context.dart';
import '../../core/theme/tokens.g.dart' as tokens;
import '../../core/ui/ember_ui.dart';

/// 邀请二维码的 scheme 前缀(`docs/superpowers/specs/2026-12-14-…-design.md` §4.3)。
///
/// 只认这一种:扫到别的二维码(微信码、网址、Wi-Fi)时给一句「这不是柳岸的二维码」
/// 然后继续扫,而不是把任意字符串当 payload 送去后端换一个 40007。
const qrPayloadPrefix = 'chatapp://add/';

/// 扫码页(`/friends/scan`,计划 Task 14)。
///
/// 相机预览用 `mobile_scanner` 的 [MobileScanner];命中 [qrPayloadPrefix] 就跳到
/// 「发送好友申请」页(`/friends/request?payload=…`),其余内容只提示、不跳转。
///
/// **权限被拒不能白屏**(issue #819 第 4 条纪律):`errorBuilder` 把
/// `MobileScannerErrorCode.permissionDenied` 翻成一句明确引导 + 一个「重试」按钮
/// (重试 = 重新 `start()`,用户去系统设置里开完权限回来就能用)。
class ScanPage extends ConsumerStatefulWidget {
  /// 构造扫码页。
  const ScanPage({super.key});

  @override
  ConsumerState<ScanPage> createState() => _ScanPageState();
}

class _ScanPageState extends ConsumerState<ScanPage> {
  late final MobileScannerController _controller;

  /// 是否已经跳走:相机每帧都会回调,不加闸门会连开好几层申请页。
  bool _navigating = false;

  /// 「这不是柳岸的二维码」这类就地提示。
  String? _notice;

  @override
  void initState() {
    super.initState();
    _controller = MobileScannerController(
      // 同一个码连续命中时不要重复回调(用户扫一下就够)。
      detectionSpeed: DetectionSpeed.noDuplicates,
      formats: const [BarcodeFormat.qrCode],
    );
  }

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  /// 命中一帧:只认邀请码,其余给提示。
  Future<void> _onDetect(BarcodeCapture capture) async {
    if (_navigating) return;
    final raw = capture.barcodes
        .map((barcode) => barcode.rawValue)
        .whereType<String>()
        .firstOrNull;
    if (raw == null || raw.isEmpty) return;
    if (!raw.startsWith(qrPayloadPrefix)) {
      if (mounted) setState(() => _notice = '这不是柳岸的二维码');
      return;
    }

    _navigating = true;
    setState(() => _notice = null);
    await _controller.stop();
    if (!mounted) return;
    await context.push('/friends/request?payload=${Uri.encodeComponent(raw)}');
    // 从申请页回来:允许再扫一张。
    if (!mounted) return;
    _navigating = false;
    await _controller.start();
  }

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    return EmberPageScaffold(
      title: '扫一扫',
      backKey: const Key('scan.back'),
      // 相机预览要铺满内容区,不留页面内边距。
      contentPadding: EdgeInsets.zero,
      showScrollDivider: false,
      body: Stack(
        fit: StackFit.expand,
        children: [
          MobileScanner(
            controller: _controller,
            onDetect: _onDetect,
            errorBuilder: (context, error) => _ScannerError(error: error, onRetry: _retry),
          ),
          // 取景框:四角描边(纯装饰,不参与读屏)。
          const IgnorePointer(child: _ScanFrame()),
          Positioned(
            left: tokens.space20,
            right: tokens.space20,
            bottom: tokens.space32,
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                Text(
                  _notice ?? '把对方的二维码放进框里',
                  key: const Key('scan.notice'),
                  textAlign: TextAlign.center,
                  style: AppText.caption.copyWith(
                    color: _notice == null ? colors.textSecondary : colors.statusDanger,
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }

  /// 重试:权限刚开 / 相机刚可用时,重新拉起预览。
  Future<void> _retry() async {
    setState(() => _notice = null);
    await _controller.start();
  }
}

/// 相机不可用时的兜底:权限被拒给明确引导,其余给一句「相机打不开」+ 重试。
///
/// 为什么不用 `EmberEmpty`:这里是**全屏预览**的替代品,插画槽会把「去设置里允许
/// 相机权限」这句话挤到屏幕外;用一句话 + 一个按钮反而更直接。
class _ScannerError extends StatelessWidget {
  const _ScannerError({required this.error, required this.onRetry});

  final MobileScannerException error;
  final Future<void> Function() onRetry;

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    final denied = error.errorCode == MobileScannerErrorCode.permissionDenied;
    return ColoredBox(
      color: colors.surfacePage,
      child: Center(
        child: Padding(
          padding: EdgeInsets.all(tokens.space24),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(
                denied ? PhosphorIconsRegular.lockKey : PhosphorIconsRegular.cameraSlash,
                size: tokens.sizeIcon24,
                color: colors.brandDefault,
              ),
              SizedBox(height: tokens.space16),
              Text(
                denied ? '去设置里允许相机权限' : '相机没能打开',
                key: const Key('scan.error'),
                textAlign: TextAlign.center,
                style: AppText.subtitle.copyWith(color: colors.textPrimary),
              ),
              SizedBox(height: tokens.space8),
              Text(
                denied
                    ? '没有相机权限就没法扫二维码。到系统设置 → 应用 → 柳岸 → 权限里打开「相机」,再回来点重试。'
                    : '可能是别的应用正占着相机,或者这台设备不支持。稍后再试一次。',
                textAlign: TextAlign.center,
                style: AppText.caption.copyWith(color: colors.textSecondary),
              ),
              SizedBox(height: tokens.space20),
              EmberButton(
                key: const Key('scan.retry'),
                label: '重试',
                onPressed: onRetry,
              ),
            ],
          ),
        ),
      ),
    );
  }
}

/// 取景框:四个角 + 中间一层薄遮罩(纯装饰)。
class _ScanFrame extends StatelessWidget {
  const _ScanFrame();

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    return Center(
      child: SizedBox(
        width: EmberComponentSizes.qrCode,
        height: EmberComponentSizes.qrCode,
        child: DecoratedBox(
          decoration: BoxDecoration(
            border: Border.all(color: colors.brandDefault, width: 2),
            borderRadius: BorderRadius.circular(tokens.radiusMd),
          ),
        ),
      ),
    );
  }
}
