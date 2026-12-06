import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:phosphor_glyphs/phosphor_glyphs.dart';

import '../../../core/api_exception.dart';
import '../../../core/theme/app_typography.dart';
import '../../../core/theme/ember_theme_context.dart';
import '../../../core/theme/tokens.g.dart' as tokens;
import '../../../core/ui/ember_ui.dart';
import '../bot_card_controller.dart';
import '../bot_repository.dart';

/// 发现页顶部的 bot 卡片(页面规范 §3)。
///
/// 三态逐格对齐 §3.1:
///
/// | 状态 | 触发 | 右侧按钮 |
/// |---|---|---|
/// | 未绑定(推荐) | `bound: false` | 文字按钮「开始聊天」→ `POST /bots/bind` 后进会话 |
/// | 已绑定 | `bound: true` | 文字按钮「继续聊」→ 直接进会话,不发请求 |
/// | 离线 | `online: false` | 「Ta 现在不在」**禁用**(底 `surface.sunken`、字 `text.tertiary`、无按压) |
///
/// 为什么它**不在滑卡 deck 里**(§2):deck 的两个动作是喜欢 / 跳过,对 bot 有语义冲突,
/// 而绑定是 **tap** 不是 swipe;deck 的数据来自 `/discovery/*`,塞进去会污染「候选」语义
/// 并连累配额与撤销逻辑。所以它是「页面顶部独立的一行卡」。
///
/// 空态(§3.3):后端回 `403` + `40303`(原型没种)时**整行不渲染** —— 不摆空卡片。
/// 其他错误只在卡片位置显示一行 `status.danger` 文案 + 「重试」,发现页主体照常可用。
class BotEntryCard extends ConsumerWidget {
  /// 构造卡片。
  const BotEntryCard({super.key});

  /// 卡片高度(页面规范 §3.2「整宽一行、高 76」)。
  ///
  /// 76 是本页专有的行高,`design/tokens/scale.json` 没有这一档(它不是通用尺度),
  /// 所以落在组件层,与 `EmberComponentSizes` 里那些「规范给了但 token 没有」的值
  /// 同一处理;横向内边距仍走 token(`space.16`,§3.2「内边距 16」)。
  static const double cardHeight = 76;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final async = ref.watch(botCardProvider);
    final card = async.value;

    // 有数据就画卡片(换一个 / 重试期间保留旧卡,不闪成骨架)。
    if (card != null) {
      return _BotCardBody(
        key: const Key('bot.card'),
        card: card,
        onOpen: () => _open(context, ref, card),
        onShuffle: () => ref.read(botCardProvider.notifier).shuffle(),
      );
    }

    if (async.hasError) {
      final error = async.error;
      // `40303` = 一个可用原型都没有:整行不渲染(§3.3 空态)
      if (error is ApiException && error.code == botDisabledCode) {
        return const SizedBox.shrink();
      }
      return _CardError(
        message: apiMessageOf(error!),
        onRetry: () => ref.read(botCardProvider.notifier).reload(),
      );
    }

    // 加载:骨架(surface.sunken 块,透明度 .5↔1,1.2s 循环)
    return EmberSkeleton(
      key: const Key('bot.card.skeleton'),
      width: double.infinity,
      height: cardHeight,
      radius: tokens.radiusLg,
    );
  }

  /// 点卡片 / 点右侧按钮:已绑定直接进会话,未绑定先 `POST /bots/bind`。
  ///
  /// 绑定失败(典型是 IM 不可用的 `503`)时**卡片保持原样**,只弹一条 Toast —— 用户
  /// 可以再点一次,不需要重进页面(§3.3)。
  Future<void> _open(BuildContext context, WidgetRef ref, BotCard card) async {
    final instance = card.instance;
    if (card.bound && instance != null) {
      context.push('/chat/${instance.peerId}');
      return;
    }
    try {
      final userId = await ref.read(botCardProvider.notifier).bind();
      if (!context.mounted) return;
      context.push('/chat/u$userId');
    } on ApiException catch (error) {
      if (!context.mounted) return;
      EmberToast.show(
        context,
        error.statusCode == 503 ? 'Ta 现在有点忙，稍后再试' : error.message,
      );
    }
  }
}

/// 卡片本体(三态的差别只在文案、按钮可用性、在线点)。
class _BotCardBody extends StatelessWidget {
  const _BotCardBody({
    super.key,
    required this.card,
    required this.onOpen,
    required this.onShuffle,
  });

  final BotCard card;
  final VoidCallback onOpen;
  final VoidCallback onShuffle;

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    final preview = card.preview;
    final instance = card.instance;
    final name = instance?.name ?? preview?.name ?? '';
    final tagline = card.bound ? '继续你们的话题' : (preview?.tagline ?? '');
    final avatarUrl = instance?.avatarUrl ?? preview?.avatarUrl ?? '';
    final online = card.online;
    final actionLabel = !online ? 'Ta 现在不在' : (card.bound ? '继续聊' : '开始聊天');
    final label = '$name，$tagline，${online ? '在线' : '离线'}';

    final row = SizedBox(
      height: BotEntryCard.cardHeight,
      child: Row(
        children: [
          Expanded(
            // 头像 + 两行字合成一件事:整卡的语义标签由外层给(§3.4),
            // 这里不重复发声(否则同一句会被念两遍)。
            child: ExcludeSemantics(
              child: Row(
                children: [
                  _Avatar(avatarUrl: avatarUrl, name: name, online: online),
                  SizedBox(width: tokens.space12),
                  Expanded(
                    child: Column(
                      mainAxisAlignment: MainAxisAlignment.center,
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          name,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          // 规范 §3.1 写的是「名字 title 15/w600」,而 Ember 字阶的
                          // title 档是 24 —— 15/w600 落在 `body` 档上加粗。
                          style: AppText.body.copyWith(
                            fontWeight: FontWeight.w600,
                            color: colors.textPrimary,
                          ),
                        ),
                        SizedBox(height: tokens.space4),
                        Text(
                          tagline,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: AppText.caption.copyWith(
                            color: colors.textSecondary,
                          ),
                        ),
                      ],
                    ),
                  ),
                ],
              ),
            ),
          ),
          // 「换一个」只在未绑定时出现:已绑定时后端无论如何都返回当前实例,
          // 摆一个点了没反应的按钮不如不给。
          if (!card.bound)
            _ShuffleButton(enabled: card.canShuffle, onTap: onShuffle),
          SizedBox(width: tokens.space8),
          _TextAction(label: actionLabel, enabled: online, onTap: onOpen),
        ],
      ),
    );

    if (!online) {
      // 离线时整张卡不可点:点下去既绑不了、也进不去,给按压反馈反而是骗人。
      // 外层补一个语义节点,让读屏仍能念出「Ta 现在不在」那件事(§3.4)。
      return Semantics(
        container: true,
        label: label,
        child: EmberCard(
          padding: EdgeInsets.symmetric(horizontal: tokens.space16),
          child: row,
        ),
      );
    }
    return EmberCard(
      padding: EdgeInsets.symmetric(horizontal: tokens.space16),
      onTap: onOpen,
      semanticsLabel: label,
      child: row,
    );
  }
}

/// 头像 56 + 在线点(§3.2「头像圆形 56;在线点 11,2px 卡片底色描边 + 呼吸」)。
class _Avatar extends StatelessWidget {
  const _Avatar({
    required this.avatarUrl,
    required this.name,
    required this.online,
  });

  final String avatarUrl;
  final String name;
  final bool online;

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    return SizedBox(
      width: EmberComponentSizes.avatarXl,
      height: EmberComponentSizes.avatarXl,
      child: Stack(
        clipBehavior: Clip.none,
        children: [
          EmberAvatar(
            image: avatarUrl.isEmpty ? null : NetworkImage(avatarUrl),
            name: name,
            size: EmberComponentSizes.avatarXl,
          ),
          Positioned(
            right: 0,
            bottom: 0,
            // 在线:`status.success` + 呼吸(EmberOnlineDot);离线换成
            // `text.tertiary` 的小圆点 —— 但**颜色不是唯一线索**(§3.4),
            // 真正的线索是按钮文案「Ta 现在不在」。
            child: online
                ? EmberOnlineDot(background: colors.surfaceCard)
                : Container(
                    width: EmberComponentSizes.onlineDot,
                    height: EmberComponentSizes.onlineDot,
                    decoration: BoxDecoration(
                      color: colors.textTertiary,
                      shape: BoxShape.circle,
                      border: Border.all(
                        color: colors.surfaceCard,
                        width: EmberComponentSizes.onlineDotStroke,
                      ),
                    ),
                  ),
          ),
        ],
      ),
    );
  }
}

/// 卡片右侧的文字按钮(「开始聊天」/「继续聊」/「Ta 现在不在」)。
///
/// 文字按钮口径(Ember §8.2):`brand.default` 15/w600 无底;禁用取 `text.tertiary`
/// 且**无按压反馈**(§8.3 文字按钮 disabled 行)。热区 ≥48(§8.4)。
class _TextAction extends StatelessWidget {
  const _TextAction({
    required this.label,
    required this.enabled,
    required this.onTap,
  });

  final String label;
  final bool enabled;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    final text = Text(
      label,
      maxLines: 1,
      overflow: TextOverflow.ellipsis,
      style: AppText.body.copyWith(
        fontWeight: FontWeight.w600,
        color: enabled ? colors.brandDefault : colors.textTertiary,
      ),
    );
    if (!enabled) {
      // 禁用的文字按钮不给按压反馈:连 EmberPressable 都不包,免得点了有涟漪
      // 却没有动作。
      return SizedBox(
        height: tokens.sizeTouchApp,
        child: Center(child: text),
      );
    }
    return EmberPressable(
      key: const Key('bot.card.action'),
      onTap: onTap,
      pressedScale: 0.97,
      borderRadius: BorderRadius.circular(tokens.radiusPill),
      semanticLabel: label,
      excludeChildSemantics: true,
      builder: (context, state) => SizedBox(
        height: tokens.sizeTouchApp,
        child: Center(child: text),
      ),
    );
  }
}

/// 「换一个」:纯图标按钮(`arrows-clockwise` 20 / `text.tertiary`),热区 48。
///
/// skip 攒满 [botSkipMax] 个后置灰:再点也不会有新结果(§3.3)。图标按钮**必须**有
/// 读屏标签(§3.4),标签写「换一个推荐」。
class _ShuffleButton extends StatelessWidget {
  const _ShuffleButton({required this.enabled, required this.onTap});

  final bool enabled;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    return EmberPressable(
      key: const Key('bot.card.shuffle'),
      onTap: enabled ? onTap : null,
      pressedScale: 0.97,
      borderRadius: BorderRadius.circular(tokens.radiusPill),
      semanticLabel: '换一个推荐',
      excludeChildSemantics: true,
      builder: (context, state) => SizedBox(
        // 图标本体 20,热区 48(§8.4「图标本体可以小,热区不能缩」)
        width: tokens.sizeTouchApp,
        height: tokens.sizeTouchApp,
        child: Center(
          child: Icon(
            PhosphorIconsRegular.arrowsClockwise,
            size: tokens.sizeIcon20,
            color: enabled ? colors.textTertiary : colors.borderDivider,
          ),
        ),
      ),
    );
  }
}

/// 卡片位置的错误条(§3.3):一行 `status.danger` 文案 + 「重试」文字按钮。
///
/// 发现页主体(标题 / 入口 / 卡组)照常可用,所以它只占卡片那一行。
class _CardError extends StatelessWidget {
  const _CardError({required this.message, required this.onRetry});

  final String message;
  final VoidCallback onRetry;

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    return EmberCard(
      key: const Key('bot.card.error'),
      padding: EdgeInsets.symmetric(horizontal: tokens.space16),
      child: SizedBox(
        height: BotEntryCard.cardHeight,
        child: Row(
          children: [
            Expanded(
              child: Text(
                message,
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
                style: AppText.caption.copyWith(color: colors.statusDanger),
              ),
            ),
            _TextAction(label: '重试', enabled: true, onTap: onRetry),
          ],
        ),
      ),
    );
  }
}
