import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:qr_flutter/qr_flutter.dart';

import '../../core/api_exception.dart';
import '../../core/theme/app_typography.dart';
import '../../core/theme/ember_theme_context.dart';
import '../../core/theme/tokens.g.dart' as tokens;
import '../../core/ui/ember_ui.dart';
import '../profile/profile_controller.dart';
import '../profile/widgets/profile_illustration.dart';
import 'friends_repository.dart';
import 'models.dart';

/// 「我的二维码」页(`/friends/qr`,计划 Task 13)。
///
/// 服务端只给字符串(`GET /users/me/qr` → `{payload, expires_at, ttl}`),图片由本地
/// [QrImageView] 渲染。三条交互口径:
/// 1. **进页即拉一张**,右上角「刷新」再拉一张(服务端每次签发都换一张,刷新零成本);
/// 2. 底部倒计时每秒走一格,到 0 **自动重拉** —— 短 TTL(默认 600s)让「截图外泄」
///    的窗口可控,而刷新对用户是无感的;
/// 3. 二维码**保持默认黑白**:朱砂色在低亮度屏上对比度不足会扫不出来,这是
///    「可用性 > 视觉」的既有口径(计划 Task 13 的注意)。
///
/// 失败态分两种:拉不到码(网络 / 限流)→ 整页 `EmberEmpty` + 重试,不给一张空白二维码。
class MyQrPage extends ConsumerStatefulWidget {
  /// 构造二维码页。
  ///
  /// 参数说明:
  /// - [clock]:「现在」的取值来源,缺省系统时钟。**只给测试用**:widget 测试的
  ///   `pump(Duration)` 推的是假时钟,而 `DateTime.now()` 走真时间,不注入的话
  ///   倒计时在用例里永远不动(反之,注入之后到期重拉也能在假时钟下验)。
  const MyQrPage({super.key, this.clock});

  /// 「现在」的取值来源;`null` 时用 `DateTime.now`。
  final DateTime Function()? clock;

  @override
  ConsumerState<MyQrPage> createState() => _MyQrPageState();
}

class _MyQrPageState extends ConsumerState<MyQrPage> {
  QrInvite? _invite;
  Object? _error;
  bool _loading = true;

  /// 每秒走一格的倒计时;离开页面必须停掉(否则测试与真机都会留一个常驻定时器)。
  Timer? _ticker;

  /// 剩余秒数(展示用,到 0 自动重拉)。
  int _remaining = 0;

  /// 「现在」:缺省系统时钟,测试注入假时钟(见 [MyQrPage.clock])。
  DateTime get _now => widget.clock?.call() ?? DateTime.now();

  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void dispose() {
    _ticker?.cancel();
    super.dispose();
  }

  /// 拉一张新的邀请码(首屏 / 刷新 / 到期自动重拉共用)。
  Future<void> _load() async {
    _ticker?.cancel();
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final invite = await ref.read(friendsRepositoryProvider).myQr();
      if (!mounted) return;
      // 服务端签出来的码已经过期(只可能是本机时钟与服务端差太多):直接给错误态。
      // 不这么判会掉进「拉到即过期 → 立刻重拉」的死循环,一秒打 60 次 `/users/me/qr`。
      if (invite.expiresAt.difference(_now).inSeconds <= 0) {
        setState(() {
          _invite = null;
          _error = const _QrExpired();
          _loading = false;
        });
        return;
      }
      setState(() {
        _invite = invite;
        _loading = false;
      });
      _startCountdown(invite);
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _error = error;
        _loading = false;
      });
    }
  }

  /// 起倒计时:每秒按「服务端给的过期时间 - 现在」重算,不做累减。
  ///
  /// 为什么不用 `_remaining--`:App 切到后台再回来时定时器会被系统挂起,累减会让
  /// 倒计时偏慢,而过期是**绝对时间**说了算的。
  void _startCountdown(QrInvite invite) {
    _ticker?.cancel();
    // 先渲染一次(刚拉到的码,剩余时间已知),**不**在这里判到期 —— 判到期的重拉
    // 只由下面的周期定时器触发,免得「拉到即过期」时在 setState 里递归重拉。
    _renderRemaining(invite);
    _ticker = Timer.periodic(const Duration(seconds: 1), (_) {
      if (_renderRemaining(invite) > 0) return;
      _ticker?.cancel();
      // 到期自动换一张:用户什么都不用做。
      unawaited(_load());
    });
  }

  /// 按「过期时间 - 现在」重算剩余秒数并渲染,返回剩余秒数(可能为负)。
  int _renderRemaining(QrInvite invite) {
    final remaining = invite.expiresAt.difference(_now).inSeconds;
    if (mounted) setState(() => _remaining = remaining < 0 ? 0 : remaining);
    return remaining;
  }

  @override
  Widget build(BuildContext context) {
    final nickname = ref.watch(profileProvider).value?.nickname ?? '';
    return EmberPageScaffold(
      title: '我的二维码',
      backKey: const Key('qr.back'),
      trailing: EmberButton(
        key: const Key('qr.refresh'),
        label: '刷新',
        variant: EmberButtonVariant.text,
        onPressed: _loading ? null : _load,
      ),
      body: _buildBody(nickname),
    );
  }

  Widget _buildBody(String nickname) {
    if (_loading && _invite == null) {
      return const Center(child: CircularProgressIndicator());
    }
    final error = _error;
    if (error != null) {
      return Center(
        child: Padding(
          padding: EdgeInsets.all(tokens.space20),
          child: EmberEmpty(
            illustration: const ProfileIllustration(ProfileIllustrationKind.loadFailed),
            title: '二维码没能生成',
            description: error is _QrExpired ? '二维码已过期,请稍后重试' : apiMessageOf(error),
            actionLabel: '重试',
            actionKey: const Key('qr.retry'),
            onAction: _load,
          ),
        ),
      );
    }
    final invite = _invite;
    if (invite == null) return const SizedBox.shrink();

    final colors = context.ember;
    return ListView(
      padding: EdgeInsets.only(top: tokens.space16, bottom: tokens.space32),
      children: [
        EmberCard(
          child: Column(
            children: [
              Text(
                nickname.isEmpty ? '我的二维码' : nickname,
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: AppText.title.copyWith(color: colors.textPrimary),
              ),
              SizedBox(height: tokens.space4),
              Text(
                '扫一扫,加我为好友',
                style: AppText.caption.copyWith(color: colors.textSecondary),
              ),
              SizedBox(height: tokens.space20),
              // 二维码本体:**白底黑码**,不跟随主题换色(见类注释第 3 条)。
              // `Colors.white` 不是设计取值,是扫码可用性的硬要求,所以不走 token。
              DecoratedBox(
                decoration: BoxDecoration(
                  color: Colors.white,
                  borderRadius: BorderRadius.circular(tokens.radiusMd),
                ),
                child: QrImageView(
                  key: const Key('qr.code'),
                  data: invite.payload,
                  version: QrVersions.auto,
                  size: EmberComponentSizes.qrCode,
                  padding: EdgeInsets.all(tokens.space8),
                  backgroundColor: Colors.white,
                  // M 级纠错:截图 / 屏幕反光下比 L 级更稳,而码面只大一点。
                  errorCorrectionLevel: QrErrorCorrectLevel.M,
                ),
              ),
              SizedBox(height: tokens.space16),
              Text(
                '有效期剩余 ${_countdownText(_remaining)}',
                key: const Key('qr.countdown'),
                style: TextStyle(
                  fontSize: tokens.fontSizeCaption,
                  height: tokens.fontLineHeightCaption,
                  color: colors.textSecondary,
                ),
              ),
              SizedBox(height: tokens.space4),
              Text(
                '到期会自动换一张新的',
                style: TextStyle(
                  fontSize: tokens.fontSizeMicro,
                  height: tokens.fontLineHeightMicro,
                  color: colors.textTertiary,
                ),
              ),
            ],
          ),
        ),
      ],
    );
  }
}

/// 剩余秒数 → `mm:ss`(600 秒即 `10:00`)。
///
/// 参数说明:
/// - [seconds]:剩余秒数(负数按 0 处理)。
///
/// 返回参数:两位分 + 两位秒。
String _countdownText(int seconds) {
  final safe = seconds < 0 ? 0 : seconds;
  final minutes = (safe ~/ 60).toString().padLeft(2, '0');
  final rest = (safe % 60).toString().padLeft(2, '0');
  return '$minutes:$rest';
}

/// 服务端签出来的邀请码已经过期(本机时钟与服务端差太多时的兜底)。
///
/// 独立成一个类型只为在错误态里给一句更准确的话:这时不是网络问题,重试也未必马上好。
class _QrExpired implements Exception {
  const _QrExpired();

  @override
  String toString() => 'QR 邀请码已过期';
}
