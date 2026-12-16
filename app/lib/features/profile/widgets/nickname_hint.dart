import 'package:flutter/material.dart';
import 'package:phosphor_glyphs/phosphor_glyphs.dart';

import '../../../core/theme/ember_colors.dart';
import '../../../core/theme/ember_theme_context.dart';
import '../../../core/theme/tokens.g.dart' as tokens;
import '../nickname_availability.dart';

/// 昵称输入框下方的**实时提示行**(计划 Task 12 的文案表,引导页与编辑资料页共用)。
///
/// 为什么做成组件而不是各页各写一段:同一句话在两个页面出现两种说法(「已被使用」/
/// 「被占用了」)是这类提示最常见的走味方式,而文案表本来就该只有一份。
///
/// 四态口径(与 `docs/api/users.md` §2.14 的三条使用口径一一对应):
///
/// | 状态 | 文案 | 颜色 |
/// |---|---|---|
/// | `available`(非降级) | 「这个昵称还能用」 | `status.success` |
/// | `available` 且 `degraded` | **不显示** | — |
/// | `unavailable` | 按 `reason` 取 [nicknameReasonText] | `status.danger` |
/// | `offline` | 「网络不给力,稍后会自动重试」 | `text.tertiary` |
/// | `checking` | 16px 转圈 + 「正在检查昵称…」 | `text.secondary` |
/// | `idle` | 不占高度 | — |
///
/// 降级不显示绿勾是**契约要求**(§2.14 第 2 条):布隆过滤器不可用时结果来自数据库
/// 直查,结果正确但慢,此时给「能用」的乐观暗示等于把降级期的风险转嫁给用户。
///
/// 读屏(§8.4):提示行是 `liveRegion` —— 用户看不到自己在打字时下方的变化。
class NicknameHint extends StatelessWidget {
  /// 构造提示行。
  const NicknameHint({super.key, required this.state, this.onRetry});

  /// 当前预检状态。
  final NicknameCheckState state;

  /// 「重试」回调;`null` 时离线态只给文字(不给一个按了没反应的按钮)。
  final VoidCallback? onRetry;

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    final (text, color, icon) = _describe(colors);
    // 不占高度:没输入 / 降级可用时提示行整块消失,输入框的纵向位置不该跟着跳。
    if (text == null) return const SizedBox.shrink();

    return Semantics(
      liveRegion: true,
      label: text,
      child: Padding(
        padding: EdgeInsets.only(top: tokens.space4),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.center,
          children: [
            if (state.kind == NicknameCheckKind.checking)
              SizedBox(
                width: tokens.sizeIcon16,
                height: tokens.sizeIcon16,
                child: CircularProgressIndicator(
                  // 转圈描边宽 2:组件级尺寸,规范没给档位(与 `EmberComponentSizes`
                  // 里其它「按图标档取一半」的值同一处理),已记入 PR「遗留」。
                  strokeWidth: 2,
                  color: color,
                ),
              )
            else if (icon != null)
              Icon(icon, size: tokens.sizeIcon16, color: color),
            if (icon != null || state.kind == NicknameCheckKind.checking)
              SizedBox(width: tokens.space4),
            Flexible(
              child: Text(
                text,
                style: TextStyle(
                  fontSize: tokens.fontSizeCaption,
                  height: tokens.fontLineHeightCaption,
                  color: color,
                ),
              ),
            ),
            if (state.kind == NicknameCheckKind.offline && onRetry != null) ...[
              SizedBox(width: tokens.space8),
              // 热区不小于 48 由 `InkWell` 之外的整行高度保证不了,所以这里用
              // `TextButton` 自带的 48 最小高度,视觉上只是一行小字。
              TextButton(
                key: const Key('nickname.hint.retry'),
                onPressed: onRetry,
                style: TextButton.styleFrom(
                  minimumSize: Size(tokens.sizeTouchApp, tokens.sizeTouchApp),
                  padding: EdgeInsets.symmetric(horizontal: tokens.space8),
                  foregroundColor: colors.brandDefault,
                ),
                child: const Text('重试'),
              ),
            ],
          ],
        ),
      ),
    );
  }

  /// 把状态翻成「文案 / 颜色 / 图标」三元组;`text` 为 `null` 表示整块不渲染。
  ///
  /// 参数说明:
  /// - [colors]:当前主题的语义色板。
  ///
  /// 返回参数:文案、颜色、可选图标。
  (String?, Color, IconData?) _describe(EmberColors colors) {
    switch (state.kind) {
      case NicknameCheckKind.idle:
        return (null, colors.textTertiary, null);
      case NicknameCheckKind.checking:
        return ('正在检查昵称…', colors.textSecondary, null);
      case NicknameCheckKind.available:
        // 降级期不做乐观暗示(契约 §2.14 第 2 条)。
        if (!state.showsAvailableHint) return (null, colors.textTertiary, null);
        return ('这个昵称还能用', colors.statusSuccess, PhosphorIconsRegular.checkCircle);
      case NicknameCheckKind.unavailable:
        return (
          nicknameReasonText(state.reason),
          colors.statusDanger,
          PhosphorIconsRegular.warningCircle,
        );
      case NicknameCheckKind.offline:
        return ('网络不给力,稍后会自动重试', colors.textTertiary, null);
    }
  }
}
