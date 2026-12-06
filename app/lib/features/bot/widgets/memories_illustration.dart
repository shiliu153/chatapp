import 'package:flutter/material.dart';

import '../../../core/theme/ember_colors.dart';
import '../../../core/theme/ember_theme_context.dart';
import '../../../core/theme/tokens.g.dart' as tokens;
import '../../../core/ui/ember_ui.dart';

/// 记忆页空态插画(Ember §6「空态禁止灰色图标占位」:用 unDraw 插画,或**暖色几何体**)。
///
/// 这里选暖色几何体而不是新增 PNG 资产:一张记忆卡的形状(圆角方块 + 三条记忆行)
/// 就够表达「Ta 还没记住什么」,而多打包一份明暗两张插画要同时过资产门禁 +
/// golden,收益不成比例。所有取值都来自 token(底色 `surface.sunken`、行 `borderDivider`、
/// 一条高亮行 `brand.default` @12%),换主题自动翻转。
///
/// 读屏:[EmberEmpty] 已经把标题与说明播报出来,插画是装饰,所以对外完全排除语义。
class BotMemoriesIllustration extends StatelessWidget {
  /// 构造插画。
  const BotMemoriesIllustration({
    super.key,
    this.size = EmberComponentSizes.illustrationMax,
  });

  /// 边长(§8.3「插画 72–96」)。
  final double size;

  /// 三条记忆行里,高亮那一条的宽度比例(视觉上「记住了一条,还空着两条」)。
  static const _highlightFraction = 0.62;

  /// 空行宽度比例。
  static const _lineFraction = 0.78;

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    return ExcludeSemantics(
      child: SizedBox(
        width: size,
        height: size,
        child: DecoratedBox(
          decoration: BoxDecoration(
            color: colors.surfaceSunken,
            borderRadius: BorderRadius.circular(tokens.radiusMd),
          ),
          child: Padding(
            padding: EdgeInsets.all(tokens.space16),
            child: Column(
              mainAxisAlignment: MainAxisAlignment.center,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                _line(
                  colors,
                  _highlightFraction,
                  colors.brandDefault.withValues(alpha: 0.12),
                ),
                SizedBox(height: tokens.space8),
                _line(colors, _lineFraction, colors.borderDivider),
                SizedBox(height: tokens.space8),
                _line(
                  colors,
                  _lineFraction * _highlightFraction,
                  colors.borderDivider,
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  /// 一条「记忆行」:[fraction] 只是宽度比例(不是设计值,所以按比例算)。
  Widget _line(EmberColors colors, double fraction, Color color) =>
      FractionallySizedBox(
        alignment: Alignment.centerLeft,
        widthFactor: fraction,
        child: Container(
          height: tokens.space8,
          decoration: BoxDecoration(
            color: color,
            borderRadius: BorderRadius.circular(tokens.radiusPill),
          ),
        ),
      );
}
