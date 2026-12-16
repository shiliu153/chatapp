import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:phosphor_glyphs/phosphor_glyphs.dart';

import '../../core/api_exception.dart';
import '../../core/theme/app_typography.dart';
import '../../core/theme/ember_theme_context.dart';
import '../../core/theme/tokens.g.dart' as tokens;
import '../../core/ui/ember_ui.dart';
import '../../im/im_repository.dart';
import 'matches_controller.dart';
import 'widgets/chat_illustration.dart';

/// 「我的配对」页(路由 `/matches`,二级页 shell)。
///
/// 数据只用 `GET /matches`(服务端已过滤拉黑 / 已解除),不新增接口;只解决
/// 「删掉会话后找不到只配对过的人」这一个入口问题,不做全站搜人 / 手机号查询 /
/// 陌生人私信。列表顺序沿用服务端(配对时间倒序),页面不自己再排。
///
/// 交互:
/// - 顶部搜索框按昵称过滤(忽略大小写与首尾空格,纯本地过滤);
/// - 点一行进 `/chat/{imUserId}`,权限校验沿用聊天页原来的那套;
/// - 进入页面(provider `autoDispose`)与下拉刷新都重新拉一次 `GET /matches`;
/// - 加载失败给可重试错误态,**不**渲染成「还没有配对」;名单为空才给空态。
class MatchesPage extends ConsumerStatefulWidget {
  /// 构造「我的配对」页。
  const MatchesPage({super.key});

  @override
  ConsumerState<MatchesPage> createState() => _MatchesPageState();
}

class _MatchesPageState extends ConsumerState<MatchesPage> {
  final _search = TextEditingController();

  /// 当前过滤词(已 trim + 小写);空串 = 不过滤。
  var _term = '';

  @override
  void dispose() {
    _search.dispose();
    super.dispose();
  }

  void _onSearchChanged(String value) {
    final term = value.trim().toLowerCase();
    if (term == _term) return;
    setState(() => _term = term);
  }

  @override
  Widget build(BuildContext context) {
    final matches = ref.watch(matchesProvider);
    return EmberPageScaffold(
      title: '我的配对',
      backKey: const Key('matches.back'),
      // 列表行要整行铺满(分隔线横贯),横向 20 由行自己给(与通知页同一口径)。
      contentPadding: EdgeInsets.zero,
      body: Column(
        children: [
          Padding(
            padding: EdgeInsets.fromLTRB(
              tokens.space20,
              tokens.space12,
              tokens.space20,
              tokens.space8,
            ),
            child: EmberField(
              fieldKey: const Key('matches.search'),
              controller: _search,
              placeholder: '搜索昵称',
              label: '搜索配对昵称',
              prefixIcon: PhosphorIconsRegular.magnifyingGlass,
              onChanged: _onSearchChanged,
            ),
          ),
          Expanded(
            child: matches.when(
              loading: () => const _MatchesSkeleton(),
              error: (error, _) => _MatchesError(
                message: apiMessageOf(error),
                onRetry: () => ref.read(matchesProvider.notifier).refresh(),
              ),
              data: (items) {
                if (items.isEmpty) return const _MatchesEmpty();
                final results = _term.isEmpty
                    ? items
                    : items
                        .where((item) => item.nickname.toLowerCase().contains(_term))
                        .toList();
                if (results.isEmpty) return const _MatchesNoResults();
                return _MatchesList(
                  items: results,
                  onTap: (item) => context.push('/chat/${item.imUserId}'),
                  onRefresh: () => ref.read(matchesProvider.notifier).refresh(),
                );
              },
            ),
          ),
        ],
      ),
    );
  }
}

/// 配对列表:下拉刷新 + 分隔线行。
class _MatchesList extends StatelessWidget {
  const _MatchesList({
    required this.items,
    required this.onTap,
    required this.onRefresh,
  });

  final List<MatchEntry> items;
  final ValueChanged<MatchEntry> onTap;
  final Future<void> Function() onRefresh;

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    return RefreshIndicator(
      backgroundColor: colors.surfaceCard,
      color: colors.brandDefault,
      onRefresh: onRefresh,
      child: ListView.builder(
        key: const Key('matches.list'),
        physics: const AlwaysScrollableScrollPhysics(),
        padding: EdgeInsets.only(bottom: tokens.space24),
        itemCount: items.length,
        itemBuilder: (context, index) {
          final item = items[index];
          return _MatchRow(
            entry: item,
            onTap: () => onTap(item),
          );
        },
      ),
    );
  }
}

/// 一行配对:头像 48 + 昵称 17/w600 + 配对日期 13 `text.secondary`。
///
/// 读屏整行播报「昵称,配对日期」,内部文字一律 `ExcludeSemantics` —— 否则同一段
/// 内容会被念两遍(与通知行同一口径)。
class _MatchRow extends StatelessWidget {
  const _MatchRow({required this.entry, required this.onTap});

  final MatchEntry entry;
  final VoidCallback onTap;

  /// 行高下沿 68(spec §5.2「列表行高 68–76」,与 [EmberSettingsTile] 同口径)。
  static const double _minRowHeight = 68;

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    final name = entry.nickname.isEmpty ? '神秘人' : entry.nickname;
    final avatarUrl = entry.avatarUrl;
    final date = matchedDateLabel(entry.matchedAt);
    final content = Padding(
      padding: EdgeInsets.symmetric(
        horizontal: tokens.space20,
        vertical: tokens.space12,
      ),
      child: Row(
        children: [
          EmberAvatar(
            image: (avatarUrl == null || avatarUrl.isEmpty) ? null : NetworkImage(avatarUrl),
            size: EmberComponentSizes.avatarLg,
            name: name,
          ),
          SizedBox(width: tokens.space12),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  name,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: AppText.subtitle.copyWith(color: colors.textPrimary),
                ),
                SizedBox(height: tokens.space4),
                Text(
                  date,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: AppText.caption.copyWith(color: colors.textSecondary),
                ),
              ],
            ),
          ),
        ],
      ),
    );

    return Semantics(
      container: true,
      button: true,
      label: '$name，$date',
      onTap: onTap,
      child: ExcludeSemantics(
        child: EmberPressable(
          key: Key('matches.row.${entry.imUserId}'),
          onTap: onTap,
          pressedScale: 0.97,
          builder: (context, state) => ColoredBox(
            color: state.pressed ? colors.surfaceSunken : Colors.transparent,
            child: DecoratedBox(
              decoration: BoxDecoration(
                border: Border(
                  bottom: BorderSide(color: colors.borderDivider, width: 1),
                ),
              ),
              child: ConstrainedBox(
                constraints: const BoxConstraints(minHeight: _minRowHeight),
                child: content,
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// 配对日期的展示文案(精确到天;缺时间时只说明「已配对」)。
///
/// 参数说明:
///   time: `GET /matches` 的 `matched_at`(可能为 null)。
///
/// Returns:
///   如 `配对于 2026-09-10`;时间为空时 `已配对`。
String matchedDateLabel(DateTime? time) {
  if (time == null) return '已配对';
  final local = time.toLocal();
  String two(int value) => value.toString().padLeft(2, '0');
  return '配对于 ${local.year}-${two(local.month)}-${two(local.day)}';
}

/// 名单为空:还没有任何有效配对。
class _MatchesEmpty extends StatelessWidget {
  const _MatchesEmpty();

  @override
  Widget build(BuildContext context) {
    return const _CenteredScrollable(
      child: EmberEmpty(
        key: Key('matches.empty'),
        illustration: ChatIllustration(ChatIllustrationKind.emptyThreads),
        title: '还没有配对',
        description: '互相喜欢之后,你们的配对会出现在这里',
      ),
    );
  }
}

/// 有配对但昵称搜索没命中:与「还没有配对」区分开。
class _MatchesNoResults extends StatelessWidget {
  const _MatchesNoResults();

  @override
  Widget build(BuildContext context) {
    return const _CenteredScrollable(
      child: EmberEmpty(
        key: Key('matches.noResults'),
        illustration: ChatIllustration(ChatIllustrationKind.emptyThreads),
        title: '没找到符合条件的配对',
        description: '换个昵称再试试',
      ),
    );
  }
}

/// 加载失败:错误形态 + 重试(不能拿空态冒充)。
class _MatchesError extends StatelessWidget {
  const _MatchesError({required this.message, required this.onRetry});

  /// 后端 / 网络给的文案(页面不自己编)。
  final String message;

  /// 重试回调。
  final VoidCallback onRetry;

  @override
  Widget build(BuildContext context) {
    return _CenteredScrollable(
      child: EmberEmpty(
        illustration: const ChatIllustration(ChatIllustrationKind.loadFailed),
        title: '加载失败',
        description: message,
        actionLabel: '重试',
        actionKey: const Key('matches.retry'),
        onAction: onRetry,
      ),
    );
  }
}

/// 骨架:6 行「圆头像 + 两行文字」(`surface.sunken` 呼吸,§8.3)。
class _MatchesSkeleton extends StatelessWidget {
  const _MatchesSkeleton();

  @override
  Widget build(BuildContext context) {
    return ListView(
      key: const Key('matches.skeleton'),
      padding: EdgeInsets.symmetric(vertical: tokens.space12),
      children: [
        for (var i = 0; i < 6; i++)
          Padding(
            padding: EdgeInsets.symmetric(
              horizontal: tokens.space20,
              vertical: tokens.space12,
            ),
            child: Row(
              children: [
                const EmberSkeleton(
                  width: EmberComponentSizes.avatarLg,
                  height: EmberComponentSizes.avatarLg,
                  shape: BoxShape.circle,
                ),
                SizedBox(width: tokens.space12),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      EmberSkeleton(height: tokens.fontSizeSubtitle),
                      SizedBox(height: tokens.space8),
                      EmberSkeleton(
                        width: 96,
                        height: tokens.fontSizeCaption,
                      ),
                    ],
                  ),
                ),
              ],
            ),
          ),
      ],
    );
  }
}

/// 空 / 错 / 无结果三态居中且可滚动(小屏 + 大字号下不溢出)。
class _CenteredScrollable extends StatelessWidget {
  const _CenteredScrollable({required this.child});

  final Widget child;

  @override
  Widget build(BuildContext context) {
    return LayoutBuilder(
      builder: (context, constraints) => SingleChildScrollView(
        child: ConstrainedBox(
          constraints: BoxConstraints(minHeight: constraints.maxHeight),
          child: Center(
            child: Padding(
              padding: EdgeInsets.all(tokens.space24),
              child: child,
            ),
          ),
        ),
      ),
    );
  }
}
