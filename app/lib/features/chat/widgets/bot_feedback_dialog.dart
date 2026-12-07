import 'package:flutter/material.dart';

import '../../../core/api_exception.dart';
import '../../../core/theme/app_typography.dart';
import '../../../core/theme/ember_theme_context.dart';
import '../../../core/theme/tokens.g.dart' as tokens;
import '../../../core/ui/ember_ui.dart';
import '../../bot/bot_repository.dart';

/// 失败文案:业务码优先(`42201` / `40404` / `40304`),没有业务码时按 HTTP 状态兜底,
/// 再不行用后端给的 `message`。
///
/// 口径来自 `docs/api/bot.md` §5.1 的错误码表 + issue #626「失败与降级」那一节:
/// 三种已知失败各给一句能独立看懂的话,其余(网络错误 / 5xx)原样透出
/// [ApiException.message](「网络不给力,请检查网络后重试」)。
///
/// 参数说明:
/// - [error] 提交评价时抛出的异常。
///
/// 返回参数:
/// - 一句可以直接弹给用户的中文。
String botFeedbackErrorText(Object error) {
  if (error is ApiException) {
    if (error.code == botInvalidRatingCode || error.statusCode == 422) {
      return '这条还不能评价';
    }
    if (error.code == botTurnNotFoundCode || error.statusCode == 404) {
      return '找不到这一轮';
    }
    if (error.code == botNotBoundCode || error.statusCode == 403) {
      return '这段会话已经结束了';
    }
  }
  return apiMessageOf(error);
}

/// 点踩时写一句原因(可选,不强制)—— issue #626 / Web 半边 `BotFeedbackReasonDialog`。
///
/// 三条口径:
/// 1. **原因可以不写**:空文本时「提交」照发(只带 `rating: 'down'`),可选字段不做成门槛;
/// 2. **≤200 字**由后端契约定([botReasonMaxLength]),`maxLength` 只是提前拦住;
/// 3. **失败留在框里**:页面把异常抛回来,弹层不关 —— 用户重试或取消,都不丢已经打好的字。
///
/// 形态按 §9.3 取「单一字段编辑」:居中弹层 + `radius.xl` + 内边距 24 + `overlay.scrim`
/// 遮罩,与 Web 半边同一个形状(那边没有底部 sheet,这边也不另造一套)。
class BotFeedbackReasonDialog extends StatefulWidget {
  /// 构造弹层;一般通过 [showBotFeedbackReasonDialog] 用。
  const BotFeedbackReasonDialog({
    super.key,
    required this.onSubmit,
    this.botName = 'Ta',
  });

  /// 提交动作:抛 [ApiException] 表示失败(弹层留在原地),正常返回表示成功(关框)。
  final Future<void> Function(String reason) onSubmit;

  /// bot 的名字(说明文案里那句「Ta 不会看到这条评价」)。
  final String botName;

  @override
  State<BotFeedbackReasonDialog> createState() =>
      _BotFeedbackReasonDialogState();
}

class _BotFeedbackReasonDialogState extends State<BotFeedbackReasonDialog> {
  final _reason = TextEditingController();
  String _error = '';
  bool _busy = false;

  @override
  void dispose() {
    _reason.dispose();
    super.dispose();
  }

  /// 点「提交」:失败把话留在框里(**不关框**),成功才关。
  Future<void> _submit() async {
    if (_busy) return;
    setState(() {
      _busy = true;
      _error = '';
    });
    try {
      await widget.onSubmit(_reason.text);
      if (mounted) Navigator.of(context).pop();
    } catch (error) {
      final text = botFeedbackErrorText(error);
      if (!mounted) return;
      setState(() {
        _busy = false;
        _error = text;
      });
      // 一条失败路径都不许静默:框里留一句、Toast 再说一句(与 Web 半边同口径)
      EmberToast.show(context, text);
    }
  }

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    return Dialog(
      key: const Key('bot.feedback.dialog'),
      backgroundColor: colors.surfaceCard,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(tokens.radiusXl),
      ),
      insetPadding: EdgeInsets.symmetric(horizontal: tokens.space24),
      child: Padding(
        padding: EdgeInsets.all(tokens.space24),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(
              '哪里不太好?',
              textAlign: TextAlign.center,
              style: AppText.subtitle.copyWith(color: colors.textPrimary),
            ),
            SizedBox(height: tokens.space8),
            Text(
              '说一句就行,也可以不写。${widget.botName}不会看到这条评价。',
              textAlign: TextAlign.center,
              style: AppText.caption.copyWith(color: colors.textSecondary),
            ),
            SizedBox(height: tokens.space16),
            EmberField(
              key: const Key('bot.feedback.reason'),
              controller: _reason,
              // 走 EmberField 自己的 error 态:2px `status.danger` 描边 + 下方红字
              // (§8.3「不能只变红」—— 文字与描边一起给)
              errorText: _error.isEmpty ? null : _error,
              label: '原因(可选)',
              placeholder: '例如:答非所问、太长了、没接住我的话',
              maxLines: 3,
              maxLength: botReasonMaxLength,
              onChanged: (value) {
                if (_error.isEmpty) return;
                // 用户改了字就把上一句错误收掉:留着会让人以为新写的内容也有问题
                setState(() => _error = '');
              },
            ),
            SizedBox(height: tokens.space8),
            // 字数只在接近上限时才需要被看见:平时 `text.tertiary` 弱化
            ValueListenableBuilder<TextEditingValue>(
              valueListenable: _reason,
              builder: (context, value, _) => Text(
                '${value.text.length} / $botReasonMaxLength',
                key: const Key('bot.feedback.count'),
                textAlign: TextAlign.end,
                style: AppText.micro.copyWith(color: colors.textTertiary),
              ),
            ),
            SizedBox(height: tokens.space24),
            Row(
              children: [
                Expanded(
                  child: EmberButton(
                    key: const Key('bot.feedback.cancel'),
                    label: '取消',
                    variant: EmberButtonVariant.secondary,
                    onPressed: () => Navigator.of(context).pop(),
                  ),
                ),
                SizedBox(width: tokens.space12),
                Expanded(
                  child: EmberButton(
                    key: const Key('bot.feedback.submit'),
                    label: '提交',
                    loading: _busy,
                    onPressed: _submit,
                  ),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }
}

/// 弹一个 [BotFeedbackReasonDialog];关掉 / 提交成功返回,失败时留在框里由用户重试。
///
/// 参数说明:
/// - [context] 用于弹层与主题。
/// - [onSubmit] 提交动作(打 `POST /bots/feedback`),抛异常 = 失败。
/// - [botName] bot 的名字,用在说明文案里。
///
/// 返回参数:
/// - 无(弹层关闭即返回)。
Future<void> showBotFeedbackReasonDialog(
  BuildContext context, {
  required Future<void> Function(String reason) onSubmit,
  String botName = 'Ta',
}) => showDialog<void>(
  context: context,
  // 遮罩用 overlay.scrim,不用 Material 默认黑(与 Sheet / Toast 同一档)
  barrierColor: context.ember.overlayScrim,
  builder: (context) =>
      BotFeedbackReasonDialog(onSubmit: onSubmit, botName: botName),
);
