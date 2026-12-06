import 'package:flutter/material.dart';
import 'package:flutter/physics.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:phosphor_glyphs/phosphor_glyphs.dart';

import '../../core/api_exception.dart';
import '../../core/format.dart';
import '../../core/theme/app_typography.dart';
import '../../core/theme/ember_motion.dart';
import '../../core/theme/ember_theme_context.dart';
import '../../core/theme/tokens.g.dart' as tokens;
import '../../core/ui/ember_ui.dart';
import 'memories_controller.dart';
import 'models.dart';
import 'widgets/memories_illustration.dart';

/// 记忆管理页(页面规范 §4;层级按 Ember §9.3「需要专注完成的流程 → 独立二级页」)。
///
/// 结构自上而下:
/// 1. 开关行「让 Ta 记住我」→ `PATCH /bots/binding {memory_enabled}`;
///    **关掉后列表仍然可见、仍可删**(设计稿 §6.6:已有记忆保留,只是不再产生新的);
/// 2. 记忆列表:类型 chip + 正文(最多 3 行)+ 写入时间 + 右侧「删除」;
/// 3. 底部「清空全部记忆」危险文字按钮 → Dialog 二次确认(带图标 + 明确动词「清空」);
/// 4. 「加载更多」按 `next_cursor` 翻页,**不做无限滚动**。
///
/// 四种反馈各归各位(§4.2):加载 = 3 行骨架;空 = 空态插画 + 「还没有记住什么」;
/// 错误 / 503 = 卡片内错误 + 「重试」,文案「记忆暂时读不到」;删除成功 = 该行 spring
/// 淡出,**不弹 Toast**(列表本身就是反馈)。
class BotMemoriesPage extends ConsumerWidget {
  /// 构造记忆页。
  const BotMemoriesPage({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final async = ref.watch(botMemoriesProvider);
    return EmberPageScaffold(
      title: 'Ta 的记忆',
      backKey: const Key('botMemories.back'),
      body: async.when(
        loading: () => const _MemoriesSkeleton(),
        // 错误只在**内容区**占位:顶栏与返回键照常可用(用户要能退出去)
        error: (error, _) => _CenteredCard(
          child: EmberEmpty(
            key: const Key('botMemories.error'),
            illustration: const BotMemoriesIllustration(),
            title: '记忆暂时读不到',
            description: apiMessageOf(error),
            actionLabel: '重试',
            actionKey: const Key('botMemories.retry'),
            onAction: () => ref.read(botMemoriesProvider.notifier).reload(),
          ),
        ),
        data: (state) => _MemoriesBody(state: state),
      ),
    );
  }
}

/// 有数据时的整页内容(开关行 + 列表 + 清空 + 加载更多)。
class _MemoriesBody extends ConsumerWidget {
  const _MemoriesBody({required this.state});

  final BotMemoriesState state;

  /// 清空全部记忆:破坏性确认必须带图标 + 明确动词(§9.3)。
  Future<void> _clear(BuildContext context, WidgetRef ref) async {
    final confirmed = await showEmberDialog(
      context,
      icon: PhosphorIconsRegular.trash,
      title: '清空全部记忆?',
      message: '清空后 Ta 就不再记得这些事,也无法恢复。',
      confirmLabel: '清空',
      danger: true,
      confirmKey: const Key('botMemories.clearConfirm'),
    );
    if (!confirmed || !context.mounted) return;
    try {
      await ref.read(botMemoriesProvider.notifier).clearAll();
      if (context.mounted) EmberToast.show(context, '已清空');
    } on ApiException catch (error) {
      if (context.mounted) EmberToast.show(context, error.message);
    }
  }

  /// 删一条:失败弹 Toast 并保留该行;成功不弹(§4.2)。
  Future<void> _delete(
    BuildContext context,
    WidgetRef ref,
    BotMemory memory,
  ) async {
    try {
      await ref.read(botMemoriesProvider.notifier).deleteOne(memory.id);
    } on ApiException catch (error) {
      if (context.mounted) EmberToast.show(context, error.message);
    }
  }

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final controller = ref.read(botMemoriesProvider.notifier);
    return ListView(
      key: const Key('botMemories.list'),
      padding: EdgeInsets.only(
        top: tokens.space16,
        bottom: tokens.space40 + MediaQuery.viewPaddingOf(context).bottom,
      ),
      children: [
        // 1. 开关行
        EmberCard(
          padding: EdgeInsets.symmetric(horizontal: tokens.space20),
          child: EmberSettingsTile(
            key: const Key('botMemories.memorySwitch'),
            icon: PhosphorIconsRegular.brain,
            title: '让 Ta 记住我',
            subtitle: '关掉后 Ta 不再记新的事,已有记忆仍可查看与删除',
            switchValue: state.memoryEnabled,
            onChanged: state.savingSwitch
                ? null
                : (value) => controller.setMemoryEnabled(value),
            padding: EdgeInsets.symmetric(vertical: tokens.space12),
          ),
        ),
        SizedBox(height: tokens.space12),
        // 2. 记忆列表 / 空态(空态本身放在一张卡里:它只是列表位置的内容,
        // 不像整页错误态那样需要撑满高度 —— ListView 里给 LayoutBuilder 拿不到
        // 有界高度,所以这里不用 [_CenteredCard])
        if (state.isEmpty)
          EmberCard(
            padding: EdgeInsets.symmetric(vertical: tokens.space24),
            child: EmberEmpty(
              key: const Key('botMemories.empty'),
              illustration: const BotMemoriesIllustration(),
              title: '还没有记住什么',
              description: '聊得多了,Ta 会慢慢记住你在意的事',
            ),
          )
        else
          EmberCard(
            padding: EdgeInsets.zero,
            child: Column(
              children: [
                for (var index = 0; index < state.items.length; index++) ...[
                  if (index > 0) _divider(context),
                  _MemoryRow(
                    key: ValueKey(state.items[index].id),
                    memory: state.items[index],
                    deleting: state.deleting.contains(state.items[index].id),
                    fading: state.fading.contains(state.items[index].id),
                    onDelete: () => _delete(context, ref, state.items[index]),
                    onFaded: () => controller.markFaded(state.items[index].id),
                  ),
                ],
              ],
            ),
          ),
        // 3. 底部「清空全部记忆」
        if (!state.isEmpty) ...[
          SizedBox(height: tokens.space24),
          Center(
            child: _DangerTextButton(
              key: const Key('botMemories.clear'),
              label: '清空全部记忆',
              onTap: () => _clear(context, ref),
            ),
          ),
        ],
        // 4. 分页:底部「加载更多」,不做无限滚动
        if (state.hasMore) ...[
          SizedBox(height: tokens.space16),
          Center(
            child: EmberButton(
              key: const Key('botMemories.loadMore'),
              label: '加载更多',
              variant: EmberButtonVariant.text,
              loading: state.loadingMore,
              onPressed: state.loadingMore
                  ? null
                  : () async {
                      try {
                        await controller.loadMore();
                      } on ApiException catch (error) {
                        if (context.mounted) {
                          EmberToast.show(context, error.message);
                        }
                      }
                    },
            ),
          ),
        ],
      ],
    );
  }

  /// 行间分割线(1px `border.divider`,§5.3)。
  Widget _divider(BuildContext context) => Padding(
    padding: EdgeInsets.symmetric(horizontal: tokens.space20),
    child: Container(
      height: tokens.space4 / 4,
      color: context.ember.borderDivider,
    ),
  );
}

/// 一行记忆:类型 chip + 正文(最多 3 行)+ 写入时间 + 右侧删除。
///
/// 删除成功时这一行**淡出消失**(`spring.fast`),淡完回调 [onFaded] 让控制器把它
/// 从列表里去掉 —— 不留白色空洞,也不弹 Toast(§4.2)。
class _MemoryRow extends StatefulWidget {
  const _MemoryRow({
    super.key,
    required this.memory,
    required this.deleting,
    required this.fading,
    required this.onDelete,
    required this.onFaded,
  });

  final BotMemory memory;

  /// 删除请求在飞:右侧换 16 转圈,行不可点。
  final bool deleting;

  /// 删除成功、正在淡出。
  final bool fading;

  final VoidCallback onDelete;
  final VoidCallback onFaded;

  @override
  State<_MemoryRow> createState() => _MemoryRowState();
}

class _MemoryRowState extends State<_MemoryRow>
    with SingleTickerProviderStateMixin {
  late final AnimationController _fade = AnimationController(
    vsync: this,
    duration: EmberMotion.reduced,
    value: 1,
  );

  @override
  void initState() {
    super.initState();
    if (widget.fading) _startFade();
  }

  @override
  void didUpdateWidget(covariant _MemoryRow oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (!oldWidget.fading && widget.fading) _startFade();
  }

  /// 从 1 弹到 0:有位移/透明度一律走 spring(§7.1);减弱动态效果时直接收尾。
  void _startFade() {
    if (EmberMotion.reducedOf(context)) {
      // 不能在这里直接改 provider(build 阶段):下一帧再说
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) widget.onFaded();
      });
      return;
    }
    _fade
        .animateWith(SpringSimulation(EmberMotion.fast, _fade.value, 0, 0))
        .whenCompleteOrCancel(() {
          if (mounted) widget.onFaded();
        });
  }

  @override
  void dispose() {
    _fade.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    return AnimatedBuilder(
      animation: _fade,
      builder: (context, child) => Opacity(
        // 弹簧可能过冲到 0 以下(§7.1 有位移的曲线可以过冲),透明度必须夹住
        opacity: _fade.value.clamp(0.0, 1.0),
        child: child,
      ),
      child: Padding(
        padding: EdgeInsets.symmetric(
          horizontal: tokens.space20,
          vertical: tokens.space12,
        ),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  EmberChip(label: widget.memory.kind.label, readOnly: true),
                  SizedBox(height: tokens.space8),
                  Text(
                    widget.memory.content,
                    // 正文最多 3 行(§4.1 第 2 条)
                    maxLines: 3,
                    overflow: TextOverflow.ellipsis,
                    style: AppText.body.copyWith(color: colors.textPrimary),
                  ),
                  SizedBox(height: tokens.space4),
                  Text(
                    formatPostTime(widget.memory.createdAt),
                    style: AppText.caption.copyWith(color: colors.textTertiary),
                  ),
                ],
              ),
            ),
            SizedBox(width: tokens.space12),
            if (widget.deleting)
              // 删除中:16 转圈占住按钮的位置,行不可再点(§4.2)
              SizedBox(
                width: tokens.sizeTouchApp,
                height: tokens.sizeTouchApp,
                child: Center(
                  child: SizedBox(
                    width: tokens.sizeIcon16,
                    height: tokens.sizeIcon16,
                    child: CircularProgressIndicator(
                      strokeWidth: 2,
                      color: colors.brandDefault,
                    ),
                  ),
                ),
              )
            else
              _DangerTextButton(
                key: Key('botMemories.row.delete.${widget.memory.id}'),
                label: '删除',
                onTap: widget.fading ? null : widget.onDelete,
              ),
          ],
        ),
      ),
    );
  }
}

/// 危险文字按钮(「删除」/「清空全部记忆」):`status.danger` 15/w600,热区 ≥48。
///
/// 危险动作的实底只在二次确认之后(§8.3),所以这里只有字色、没有底色。
class _DangerTextButton extends StatelessWidget {
  const _DangerTextButton({super.key, required this.label, this.onTap});

  final String label;

  /// `null` = 不可点(淡出中的行)。
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    final enabled = onTap != null;
    final text = Text(
      label,
      maxLines: 1,
      style: AppText.body.copyWith(
        fontWeight: FontWeight.w600,
        color: enabled ? colors.statusDanger : colors.textTertiary,
      ),
    );
    if (!enabled) {
      return SizedBox(
        height: tokens.sizeTouchApp,
        child: Center(child: text),
      );
    }
    return EmberPressable(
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

/// 加载态:3 行骨架(`surface.sunken` 色块,透明度 .5↔1,1.2s 循环)。
class _MemoriesSkeleton extends StatelessWidget {
  const _MemoriesSkeleton();

  @override
  Widget build(BuildContext context) {
    return ListView(
      key: const Key('botMemories.skeleton'),
      padding: EdgeInsets.only(top: tokens.space16),
      children: [
        for (var index = 0; index < 3; index++)
          Padding(
            padding: EdgeInsets.only(bottom: tokens.space12),
            child: EmberCard(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  EmberSkeleton(
                    width: tokens.space40 * 2,
                    height: EmberComponentSizes.chipHeight,
                    radius: tokens.radiusPill,
                  ),
                  SizedBox(height: tokens.space12),
                  const EmberSkeleton(height: tokens.fontSizeBody),
                  SizedBox(height: tokens.space8),
                  EmberSkeleton(
                    width: tokens.space40 * 4,
                    height: tokens.fontSizeCaption,
                  ),
                ],
              ),
            ),
          ),
      ],
    );
  }
}

/// 空态 / 错误态的居中包装:内容矮时居中,放不下就能滚(矮屏不抛 overflow)。
class _CenteredCard extends StatelessWidget {
  const _CenteredCard({required this.child});

  final Widget child;

  @override
  Widget build(BuildContext context) {
    return LayoutBuilder(
      builder: (context, constraints) => SingleChildScrollView(
        child: ConstrainedBox(
          constraints: BoxConstraints(minHeight: constraints.maxHeight),
          child: Center(
            child: EmberCard(
              padding: EdgeInsets.symmetric(
                horizontal: tokens.space20,
                vertical: tokens.space24,
              ),
              child: child,
            ),
          ),
        ),
      ),
    );
  }
}
