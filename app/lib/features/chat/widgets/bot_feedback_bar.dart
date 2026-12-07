import 'package:flutter/material.dart';
import 'package:phosphor_glyphs/phosphor_glyphs.dart';

import '../../../core/theme/ember_colors.dart';
import '../../../core/theme/ember_theme_context.dart';
import '../../../core/theme/tokens.g.dart' as tokens;
import '../../../core/ui/ember_ui.dart';
import '../../../core/widgets/app_spinner.dart';
import '../../bot/models.dart';

/// 一条 bot 回复气泡左下角的一对评价钮(点赞 / 点踩,issue #626;Web 半边 #619)。
///
/// 只出现在 **bot 会话里、且这一条能拿到 `turn_id`** 的时候 —— 「这一条能不能评价」
/// 的判定在聊天页(`ChatPage._feedbackTurn`),本组件不自己找轮次:拿不到 id 就整块
/// 不渲染,绝不猜。
///
/// 视觉按「余烬 Ember」:
/// - 图标 Phosphor 16(§6 的 16 / 20 / 24 三档里最小的一档:它挂在气泡下面,
///   不该抢正文视线),**未评 Regular / 已评 Fill**(§6 的图标状态行);
/// - 选中取 `brand.default`,未评取 `text.tertiary`;
/// - 热区 `sizeTouchApp`(48,§8.4「图标本体可以小,热区不能缩」;§9 表格同理),
///   与输入栏图标入口同口径。
///
/// 无障碍(§8.4「颜色不是唯一线索」):
/// - 两颗钮都有读屏标签(「这条回复有帮助」/「这条回复没帮助」);
/// - 选中态给 `Semantics.selected`(读屏念得出)、Fill 图标(形状不同)与
///   `brand.default`(颜色)三条线索,缺一条都还有人分辨不出来;
/// - 提交中**不用 disabled**(那会吞掉点击、用户点了没反应):按钮照样可点、事件里早退,
///   目标那颗图标换成 16 转圈(见踩坑手册「置灰别用 disabled」)。
class BotFeedbackBar extends StatelessWidget {
  /// 构造评价钮。[msgId] 同时是稳定 Key 的一部分(一条会话里有多条 bot 回复)。
  const BotFeedbackBar({
    super.key,
    required this.msgId,
    this.rating,
    this.busy = false,
    this.busyRating,
    required this.onRate,
  });

  /// 这条 bot 消息的 IM 消息 id(测试按它定点取按钮)。
  final String msgId;

  /// 我给的评价;`null` = 还没评过(首屏只认服务端 `rating`)。
  final BotTurnRating? rating;

  /// 提交中:两颗钮早退,目标那颗换转圈。
  final bool busy;

  /// 正在提交的那一档(决定哪颗图标换转圈);`null` 时两颗都不转。
  final BotTurnRating? busyRating;

  /// 点了某一档(点赞直接提交,点踩由页面先开原因框)。
  final ValueChanged<BotTurnRating> onRate;

  /// 点赞钮的 Key(测试与 integration_test 定点点击用)。
  Key get upKey => Key('bot.feedback.up:$msgId');

  /// 点踩钮的 Key。
  Key get downKey => Key('bot.feedback.down:$msgId');

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    return Transform.translate(
      // 上提一格:48 的热区不该把会话行距撑开一整行,图标贴住气泡下沿即可
      offset: Offset(0, -tokens.space8),
      child: Row(
        key: Key('bot.feedback:$msgId'),
        mainAxisSize: MainAxisSize.min,
        children: [
          _button(
            colors,
            key: upKey,
            rating: BotTurnRating.up,
            icon: rating == BotTurnRating.up
                ? PhosphorIconsFill.thumbsUp
                : PhosphorIconsRegular.thumbsUp,
            label: '这条回复有帮助',
          ),
          _button(
            colors,
            key: downKey,
            rating: BotTurnRating.down,
            icon: rating == BotTurnRating.down
                ? PhosphorIconsFill.thumbsDown
                : PhosphorIconsRegular.thumbsDown,
            label: '这条回复没帮助',
          ),
        ],
      ),
    );
  }

  /// 一颗图标钮:48 热区 + 16 图标,选中 = Fill + `brand.default`。
  ///
  /// Args:
  ///   colors: 「余烬 Ember」色板(浅 / 深两套)。
  ///   key: 这颗钮的稳定 Key。
  ///   rating: 这一颗代表哪一档。
  ///   icon: 未选中 / 选中各自的图标(调用方已按 [rating] 选好)。
  ///   label: 读屏标签(图标按钮必须有,§8.4)。
  Widget _button(
    EmberColors colors, {
    required Key key,
    required BotTurnRating rating,
    required IconData icon,
    required String label,
  }) {
    final isOn = this.rating == rating;
    final foreground = isOn ? colors.brandDefault : colors.textTertiary;
    final loading = busy && busyRating == rating;
    return Semantics(
      container: true,
      button: true,
      // 选中态给的是**语义**而不是只改颜色:读屏能念出「已选」,色弱用户也分得清(§8.4)
      selected: isOn,
      label: label,
      child: EmberPressable(
        key: key,
        // 提交中不置 disabled(§8.4 / 踩坑手册):照样收点击,事件里早退
        onTap: () {
          if (busy) return;
          onRate(rating);
        },
        pressedScale: 0.97,
        borderRadius: BorderRadius.circular(tokens.radiusPill),
        builder: (context, state) => SizedBox(
          // 热区 48(§8.4 App 口径),图标本体 16 —— 小图标、大热区
          width: tokens.sizeTouchApp,
          height: tokens.sizeTouchApp,
          child: Center(
            child: loading
                ? AppSpinner(size: tokens.sizeIcon16, color: foreground)
                : Icon(icon, size: tokens.sizeIcon16, color: foreground),
          ),
        ),
      ),
    );
  }
}
