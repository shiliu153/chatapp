import 'package:flutter/material.dart';

import '../theme/app_gradients.dart';
import '../theme/app_motion.dart';
import '../theme/app_radius.dart';
import '../theme/app_spacing.dart';
import '../theme/app_typography.dart';
import '../theme/heart_theme_context.dart';

/// 选项(单选/多选共用;使用方是 [AppOptionGroup])。
///
/// 注:同期的 `AppChipGroup` 已于 2026-11-28 退役(#531),本类型现在只有 [AppOptionGroup] 一个使用者。
class AppOption<T> {
  const AppOption({required this.value, required this.label});

  final T value;
  final String label;
}

/// 「心跳」§7 单选分段:白底 R16 描边容器内嵌等宽段;
/// 选中 = `gradientHeart` 填充 + 白字 15/w600,未选中 = 透明底 + `text2`。
///
/// 整体高 [height](4 内边距 + 36 段)= 44;段圆角取 `AppRadius.input`(16)。
/// 2026-12-18 主人走查:原 52 高 + 全圆角胶囊过于圆润、和字不搭,与 `EmberButton`
/// 同口径收紧(可视 44)。
/// 语义同旧 `SegmentedButton`:点已选中项不取消(现状如此,行为零变化)。
class AppOptionGroup<T> extends StatelessWidget {
  const AppOptionGroup({
    super.key,
    required this.options,
    required this.value,
    required this.onChanged,
  });

  final List<AppOption<T>> options;
  final T? value;
  final ValueChanged<T> onChanged;

  static const height = 44.0;
  static const _segmentHeight = 36.0;

  @override
  Widget build(BuildContext context) {
    final colors = context.heart;
    return Container(
        height: height,
        padding: const EdgeInsets.all(AppSpacing.xs),
        decoration: BoxDecoration(
          color: colors.bgCard,
          borderRadius: BorderRadius.circular(AppRadius.input),
          border: Border.all(color: colors.divider),
        ),
        child: Row(
          children: [
            for (final option in options)
              Expanded(
                child: GestureDetector(
                  onTap: () => onChanged(option.value),
                  behavior: HitTestBehavior.opaque,
                  child: AnimatedContainer(
                    duration: AppMotion.fast,
                    height: _segmentHeight,
                    alignment: Alignment.center,
                    decoration: BoxDecoration(
                      gradient:
                          option.value == value ? AppGradients.heartOf(colors) : null,
                      borderRadius: BorderRadius.circular(AppRadius.input),
                    ),
                    child: Text(
                      option.label,
                      style: AppText.body.copyWith(
                        color: option.value == value
                            ? Colors.white
                            : colors.text2,
                        fontWeight: option.value == value
                            ? FontWeight.w600
                            : FontWeight.w500,
                      ),
                    ),
                  ),
                ),
              ),
          ],
        ),
      );
  }
}
