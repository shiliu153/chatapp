import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../core/api_exception.dart';
import '../../core/app_info.dart';
import '../../core/providers.dart';
import '../../core/theme/app_typography.dart';
import '../../core/theme/ember_theme_context.dart';
import '../../core/theme/tokens.g.dart' as tokens;
import '../../core/ui/ember_ui.dart';
import 'ember_brand_mark.dart';
import 'session.dart';

/// 登录页(附录 E):品牌区 + 手机号 / PIN 两步单页 + 主按钮(E-5.6a 迁移到 Ember)。
///
/// **准入凭证是 PIN,不是短信验证码**(报告 S1,方案 A,2026-12-12 拍板):每个受邀号码
/// 有一份由运营生成、当面向本人交付的 6 位 PIN。接口名 `/auth/sms/*` 与请求体字段 `code`
/// 都是历史包袱 —— 路径与形状**刻意没变**(见 `docs/api/auth.md` 顶部),所以本页的控件 key
/// 与内部变量仍叫 `code`,只有界面文案叫 PIN。
///
/// **本页没有「获取验证码 / 重新发送」按钮**:PIN 模式下 `POST /auth/sms/send` 既不发任何
/// 东西、也不占重发间隔,恒回 `{"status": "ok"}`(报告 S1 契约 §0.2,
/// `docs/superpowers/archive/specs/2026-12-11-s1-admission-credential-options.md`)。留着它只有两种
/// 下场 —— 文案写着「获取验证码」但这条短信永远不会来(骗人),或者改成「重试登录」而它其实
/// 什么都不做(白占一步)。而它原本能提前暴露的两个错误(40301 不在受邀名单 / 40006 没开通
/// PIN)在提交 PIN 时同样会回来,信息一点没少,只是晚一拍。所以直接撤掉按钮,表单退化成
/// 「手机号 + PIN + 登录」三件套。
///
/// **单页两步的版式保留**(E-5.6 spec §7 拍板第 3 条):品牌区在上,手机号与凭证同屏,
/// 只有主按钮提交;品牌 mark 去渐变、字段换 [`EmberField`]、按钮换 [`EmberButton`]、
/// 客户端校验的提示从全局 Toast 收进字段下方(§5「表单校验失败不弹全局 Toast」)。
///
/// 品牌区**静态无动画** —— 本页有大量 pumpAndSettle 用例(附录 E.3)。
class LoginPage extends ConsumerStatefulWidget {
  /// 构造登录页。
  const LoginPage({super.key});

  @override
  ConsumerState<LoginPage> createState() => _LoginPageState();
}

class _LoginPageState extends ConsumerState<LoginPage> {
  static final _phonePattern = RegExp(r'^1[3-9]\d{9}$');

  /// PIN 形态:**正好 6 位数字**。
  ///
  /// 6 位是后端契约(`accounts.pins.PIN_LENGTH`、`SmsVerifySerializer.code` 的
  /// `min_length=6/max_length=6`);「必须是数字」这一条比后端更严 —— 后端只校验长度,
  /// 非数字要白跑一次请求才回 400,本地先挡掉能省一次往返,也让提示落在正确的字段下方。
  static final _pinPattern = RegExp(r'^\d{6}$');

  /// PIN 位数;`EmberField.maxLength` 与校验正则共用这一个常量。
  static const _pinLength = 6;

  final _phoneController = TextEditingController();
  final _codeController = TextEditingController();

  bool _submitting = false;

  /// 手机号字段的错误说明(§8.3 error:描边转 `status.danger` **且必须带文字**)。
  String? _phoneError;

  /// PIN 字段的错误说明(控件 key 与变量名沿用请求体字段 `code`,见类注释)。
  String? _codeError;

  @override
  void initState() {
    super.initState();
    // 被踢/强退带过来的原因(一次性信号):首帧后提示,让用户知道为什么被退出
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      final reason = ref.read(tokenStoreProvider).takeForceLogoutReason();
      if (reason != null) EmberToast.show(context, reason);
    });
  }

  @override
  void dispose() {
    _phoneController.dispose();
    _codeController.dispose();
    super.dispose();
  }

  /// 校验手机号;不合法时把说明落到字段下方,返回 `false`。
  bool _validatePhone() {
    final phone = _phoneController.text.trim();
    final ok = _phonePattern.hasMatch(phone);
    setState(() => _phoneError = ok ? null : '请输入正确的手机号');
    return ok;
  }

  Future<void> _submit() async {
    final phoneOk = _validatePhone();
    final code = _codeController.text.trim();
    final codeOk = _pinPattern.hasMatch(code);
    setState(() => _codeError = codeOk ? null : '请输入 6 位数字 PIN');
    if (!phoneOk || !codeOk) return;

    final phone = _phoneController.text.trim();
    setState(() => _submitting = true);
    try {
      final result = await ref.read(sessionProvider.notifier).login(phone, code);
      if (!mounted) return;
      context.go(result.isNewUser ? '/onboarding' : '/home');
    } on ApiException catch (error) {
      if (mounted) {
        // 服务端错误(PIN 不对 / 没有开通 PIN / 错误次数锁定 / 网络超时)仍走 Toast:
        // 它不是「字段格式不对」,落到某个字段下方会指错地方(§5「表单校验失败」与
        // 「提交失败」是两回事)。文案一律用后端 `message` 原样展示 —— 业务码与文案的
        // 对应关系由 `docs/api/auth.md` 1.2 定义(40002 / 40006 / 42902),客户端不另造一套。
        EmberToast.show(
          context,
          error.statusCode == null ? '网络超时,可直接再次点击「登录」重试' : error.message,
        );
      }
    } finally {
      if (mounted) setState(() => _submitting = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    return Scaffold(
      backgroundColor: colors.surfacePage,
      body: SafeArea(
        child: ListView(
          padding: EdgeInsets.symmetric(horizontal: tokens.space20),
          children: [
            SizedBox(height: tokens.space40),
            const Center(child: EmberBrandMark(key: Key('login.brand'))),
            SizedBox(height: tokens.space20),
            Text(
              appDisplayName,
              textAlign: TextAlign.center,
              style: AppText.display.copyWith(color: colors.textPrimary),
            ),
            SizedBox(height: tokens.space4),
            Text(
              '手机号登录 / 注册',
              textAlign: TextAlign.center,
              style: AppText.caption.copyWith(color: colors.textSecondary),
            ),
            SizedBox(height: tokens.space32),
            EmberField(
              key: const Key('login.phone'),
              controller: _phoneController,
              label: '手机号',
              placeholder: '手机号',
              keyboardType: TextInputType.phone,
              errorText: _phoneError,
            ),
            SizedBox(height: tokens.space12),
            EmberField(
              // key 沿用 `login.code`:对应的就是请求体的 `code` 字段(测试契约,见类注释)。
              key: const Key('login.code'),
              controller: _codeController,
              // 与全站其他 EmberField 一致:`label` 只喂读屏,页面上看得见的是占位文字,
              // 所以两处写同一句 —— 空字段时用户看到的就是「PIN（6 位数字）」。
              label: 'PIN（6 位数字）',
              placeholder: 'PIN（6 位数字）',
              // 数字键盘 + 硬上限 6 位:长度与形态在提交时再校验一次(见 `_pinPattern`)。
              keyboardType: TextInputType.number,
              maxLength: _pinLength,
              errorText: _codeError,
            ),
            SizedBox(height: tokens.space8),
            // PIN 的来源必须写清(报告 S1 契约 §0.5.3「交付渠道由主人自己掌握」):
            // 它不是短信下发,所以不能写「已发送到手机」,只能告诉用户去哪儿要。
            Text(
              '找邀请你的人索取 6 位 PIN（PIN 不会通过短信下发）',
              style: AppText.caption.copyWith(color: colors.textTertiary),
            ),
            SizedBox(height: tokens.space32),
            EmberButton(
              key: const Key('login.submit'),
              label: '登录 / 注册',
              expand: true,
              loading: _submitting,
              onPressed: _submit,
            ),
            SizedBox(height: tokens.space16),
            if (kDebugMode)
              Text(
                '开发模式:还没开通 PIN 的号码可用固定码 123456',
                textAlign: TextAlign.center,
                style: AppText.micro.copyWith(color: colors.textTertiary),
              ),
          ],
        ),
      ),
    );
  }
}
