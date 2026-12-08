import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:phosphor_glyphs/phosphor_glyphs.dart';

import '../../core/api_exception.dart';
import '../../core/app_config.dart';
import '../../core/app_info.dart';
import '../../core/theme/app_typography.dart';
import '../../core/theme/ember_theme_context.dart';
import '../../core/theme/tokens.g.dart' as tokens;
import '../../core/ui/ember_ui.dart';
import '../auth/ember_brand_mark.dart';
import 'settings_repository.dart';
import 'widgets/settings_rows.dart';

/// 关于页(E-5.6b 迁移到 Ember):应用名、版本、检查更新、协议入口与版权。
///
/// 展示内容仍以 `core/app_info.dart` 为唯一事实来源(`appDisplayName` /
/// `appVersion` / `appIcpNumber`)。品牌 mark 换成准入线用的
/// [`EmberBrandMark`](朱砂圆角方 + 心形,没有渐变 —— 心跳期的渐变 mark 已退役);
/// 协议入口走 [`EmberSettingsTile`],版权两行走 `micro` + `text.tertiary`。
///
/// 「检查更新」(与 Web 端 `web/src/features/settings/AboutPage.vue` 同一口径,
/// 2026-12-08 拍板本期做):读公开接口 `GET /app/config`,拿 `latest_version` 与
/// [appVersion] 做**分段数字比较**([isNewerVersion],不是字符串比较 ——
/// 字符串里 `'1.0.9' > '1.0.15'`)。三态都要说清楚:检查中(按钮转圈)、已是最新、
/// 有新版本(给下载地址);失败把后端文案**原样**摆出来,不静默。
///
/// 下载地址按启动页「强制更新」分支的既有做法处理:复制到剪贴板。App 没有
/// `url_launcher` 依赖,引入它会改依赖锁、还要给 Android 补 `<queries>` 才能解析
/// http(s) 链接;所以按钮就叫「复制下载地址」,不假装能直接打开。
class AboutPage extends ConsumerStatefulWidget {
  /// 构造关于页。
  const AboutPage({super.key});

  @override
  ConsumerState<AboutPage> createState() => _AboutPageState();
}

class _AboutPageState extends ConsumerState<AboutPage> {
  /// 检查中:按钮转圈并禁点(连点两次会让结果文案跳两下)。
  bool _checking = false;

  /// 检查结果文案;`null` 表示还没检查过(首屏不占位)。
  String? _result;

  /// 上次检查是否失败:失败用 `status.danger` 着色,**且**文案就是后端 message。
  bool _failed = false;

  /// 有新版本时服务端给的下载地址;其余情况为空串。
  String _downloadUrl = '';

  /// 检查更新:问一次服务端最新版本,与 [appVersion] 分段比较后给三态之一。
  Future<void> _checkUpdate() async {
    if (_checking) return;
    setState(() {
      _checking = true;
      _result = null;
      _failed = false;
      _downloadUrl = '';
    });

    try {
      final config =
          await ref.read(settingsRepositoryProvider).fetchLatestConfig();
      if (!mounted) return;
      setState(() {
        if (isNewerVersion(config.latestVersion, appVersion)) {
          _result = '发现新版本 ${config.latestVersion}(当前 $appVersion)';
          _downloadUrl = config.downloadUrl;
        } else {
          _result = '已是最新版本($appVersion)';
        }
      });
    } on ApiException catch (error) {
      if (!mounted) return;
      setState(() {
        _failed = true;
        _result = error.message;
      });
    } finally {
      if (mounted) setState(() => _checking = false);
    }
  }

  /// 复制下载地址(与启动页 `splash.download` 同一做法)。
  Future<void> _copyDownloadUrl() async {
    await Clipboard.setData(ClipboardData(text: _downloadUrl));
    if (!mounted) return;
    EmberToast.show(context, '下载地址已复制');
  }

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    return EmberPageScaffold(
      title: '关于',
      backKey: const Key('about.back'),
      body: ListView(
        padding: EdgeInsets.only(
          top: tokens.space32,
          bottom: tokens.space40 + MediaQuery.viewPaddingOf(context).bottom,
        ),
        children: [
          const Center(child: EmberBrandMark(size: 72)),
          SizedBox(height: tokens.space16),
          Center(
            child: Text(
              appDisplayName,
              style: AppText.title.copyWith(color: colors.textPrimary),
            ),
          ),
          SizedBox(height: tokens.space4),
          Center(
            child: Text(
              '版本 $appVersion',
              key: const Key('about.version'),
              style: AppText.caption.copyWith(color: colors.textTertiary),
            ),
          ),
          SizedBox(height: tokens.space20),
          Center(
            child: EmberButton(
              key: const Key('about.checkUpdate'),
              label: '检查更新',
              variant: EmberButtonVariant.secondary,
              loading: _checking,
              // loading 自己会拦住点击(§8.3「保持底与字,禁点击」),不要再传 null ——
              // 传 null 会同时把按钮画成 disabled 的样子。
              onPressed: _checkUpdate,
            ),
          ),
          if (_result != null) ...[
            SizedBox(height: tokens.space12),
            Padding(
              padding: EdgeInsets.symmetric(horizontal: tokens.space20),
              child: Text(
                _result!,
                key: const Key('about.updateText'),
                textAlign: TextAlign.center,
                style: AppText.caption.copyWith(
                  // 失败除了颜色,**文案本身就是后端 message**(§8.4「颜色不是唯一线索」)
                  color: _failed ? colors.statusDanger : colors.textSecondary,
                ),
              ),
            ),
          ],
          if (_downloadUrl.isNotEmpty) ...[
            SizedBox(height: tokens.space8),
            Center(
              child: EmberButton(
                key: const Key('about.copyDownload'),
                label: '复制下载地址',
                variant: EmberButtonVariant.text,
                onPressed: _copyDownloadUrl,
              ),
            ),
          ],
          SizedBox(height: tokens.space32),
          SettingsGroup(
            children: [
              EmberSettingsTile(
                key: const Key('about.agreement'),
                icon: PhosphorIconsRegular.fileText,
                title: '用户协议',
                showChevron: true,
                showDivider: true,
                padding: settingsRowPadding,
                onTap: () => context.push('/legal/agreement'),
              ),
              EmberSettingsTile(
                key: const Key('about.privacy'),
                icon: PhosphorIconsRegular.shieldCheck,
                title: '隐私政策',
                showChevron: true,
                padding: settingsRowPadding,
                onTap: () => context.push('/legal/privacy'),
              ),
            ],
          ),
          SizedBox(height: tokens.space32),
          if (appIcpNumber.isNotEmpty)
            Center(
              child: Text(
                appIcpNumber,
                style: AppText.micro.copyWith(color: colors.textTertiary),
              ),
            ),
          Center(
            child: Text(
              '© 2026 $appDisplayName',
              style: AppText.micro.copyWith(color: colors.textTertiary),
            ),
          ),
        ],
      ),
    );
  }
}
