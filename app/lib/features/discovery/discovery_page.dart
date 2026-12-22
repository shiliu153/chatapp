import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:mingcute_icons/mingcute_icons.dart';

import '../../core/api_exception.dart';
import '../../core/theme/app_typography.dart';
import '../../core/theme/ember_theme_context.dart';
import '../../core/theme/tokens.g.dart' as tokens;
import '../../core/ui/ember_ui.dart';
import '../bot/bot_card_controller.dart';
import '../bot/bot_repository.dart';
import '../bot/widgets/bot_entry_card.dart';
import '../chat/match_cache.dart';
import '../presence/presence_controller.dart';
import '../profile/models.dart';
import '../profile/profile_controller.dart';
import '../shell/shell_tab.dart';
import 'discovery_clock.dart';
import 'discovery_controller.dart';
import 'like_quota_controller.dart';
import 'likes_received_controller.dart';
import 'models.dart';
import 'swipe_undo_controller.dart';
import 'visits_controller.dart';
import 'widgets/daily_strip.dart';
import 'widgets/deck_skeleton.dart';
import 'widgets/discovery_filter_sheet.dart';
import 'widgets/discovery_illustration.dart';
import 'widgets/match_overlay.dart';
import 'widgets/swipe_deck.dart';
import 'widgets/undo_button.dart';

/// 额度用完时的统一提示(discovery.md §3.10)。
const likeQuotaExhaustedHint = '今日喜欢次数已用完,明天再来';

/// 卡组至少要保留的高度:卡组上内边距 + 卡面下限 + 操作行 + 底部间距。
///
/// 为什么需要它:顶部区块(大标题 + bot 入口卡 + 两个入口 + 筛选 + 今日精选)在
/// 411×914 上就能占掉 468dp,卡面只剩 ~196dp(照片被裁成一条、底部叠字区几乎
/// 顶满,简介两行或标签换行就溢出);360×640 上卡面甚至是 0。
/// 2026-12-22 主人走查起,卡组档也按卡面下限([SwipeDeck.minCardHeight])反推
/// 顶部区块的上限 —— 放不下就让今日精选整块落到折叠线以下(顶部区块自己滚),
/// 不再拿卡面去补。
const _deckReservedHeight = tokens.space8 + // 卡组上内边距(SwipeDeck 的 Padding)
    SwipeDeck.minCardHeight + // 卡面下限
    SwipeDeck.actionRowHeight + // 操作钮行
    tokens.space20; // 卡组底部间距

/// 空 / 错 / 引导三态的**整列**高度预算(逐段量自 [EmberEmpty] 的 build)。
///
/// | 段 | 取值 | 来源 |
/// |---|---|---|
/// | 上 / 下内边距 | 24 + 24 | [_CenteredScrollable];下内边距同时是「与底栏的安全间距」 |
/// | 插画 | 96 | `EmberComponentSizes.illustrationMax`(§8.3「插画 72–96」,预算按上沿算) |
/// | 插画 → 标题 | 20 | `tokens.space20` |
/// | 标题一行 | 17 × 1.35 | `fontSizeSubtitle × fontLineHeightSubtitle` |
/// | 标题 → 说明 | 8 | `tokens.space8` |
/// | 说明一行 | 13 × 1.45 | `fontSizeCaption × fontLineHeightCaption` |
/// | 说明 → 主按钮 | 24 | `tokens.space24` |
/// | 主按钮 | 48 | `tokens.sizeTouchApp`(可视胶囊 44 + 热区补到 48;2026-12-18 收紧) |
///
/// 合计约 290dp。**它是版面预算的一半**(另一半是顶部区块的 `maxHeight`),所以随视口
/// 一起缩放:360×640、360×600、411×914 都由同一套加减算出来。
///
/// 空态的两个操作(主 + 次)放在同一行 `Wrap`(与 Web #844 一致),行高仍是
/// `sizeTouchApp`,所以本预算不变;只有系统字号过大导致换行时由
/// [_CenteredScrollable] 的滚动兜底。
///
/// 为什么必须由父层算:三态与卡组共用同一个 `Expanded`,顶部区块的上限 = 视口 −
/// 本预算。预算给小了(比如只按卡组的 [_deckReservedHeight]),360×640 + 今日精选下
/// 三态只剩 108dp,`_CenteredScrollable` 只能滚 —— 「刷新」整块滚出视口、被底栏压住
/// (#630)。预算是「量出来的」而不是「把按钮往上挪几个 px」:挪 px 只会把坏点从
/// 640 搬到 600。
const _stateColumnBudget = tokens.space24 + // 上内边距
    EmberComponentSizes.illustrationMax + // 插画
    tokens.space20 + // 插画 → 标题
    tokens.fontSizeSubtitle * tokens.fontLineHeightSubtitle + // 标题一行
    tokens.space8 + // 标题 → 说明
    tokens.fontSizeCaption * tokens.fontLineHeightCaption + // 说明一行
    tokens.space24 + // 说明 → 主按钮
    tokens.sizeTouchApp + // 主按钮(可视 44,热区 48)
    tokens.space24; // 下内边距 + 与底栏的安全间距

/// `Expanded` 里当前放的是**整列三态**(空 / 错 / 资料不全),还是卡组 / 骨架?
///
/// 版面预算按它分档:卡组与骨架只要操作行([_deckReservedHeight]),三态要整列
/// ([_stateColumnBudget])。判据与下面的 `profile.when` / `deck.when` 一一对应,
/// 别在这里另立一套状态机。
bool _showsStateColumn(
  AsyncValue<Profile> profile,
  AsyncValue<List<Candidate>> deck,
) {
  if (profile.hasError) return true; // → `_ErrorView`
  final me = profile.value;
  if (me == null) return false; // 资料还在路上 → `DeckSkeleton`,与卡组同档
  if (!me.isComplete) return true; // → `_IncompleteView`
  if (deck.hasError) return true; // → `_ErrorView`
  final candidates = deck.value;
  return candidates != null && candidates.isEmpty; // → `_EmptyView`
}

/// 首屏块(「遇见」大标题 + bot 入口卡 + 筛选与两个入口同一行 + 额度行)的自然高度。
///
/// 顶部区块被限高时,这一整块**必须**完整露出 —— 裁成半截的筛选入口等于把主入口藏起来:
/// #632 评审实测 360×640dp 下筛选只剩 21px(≈7dp)、字完全看不见,用户也想不到去滚。
///
/// 为什么敢用「算」的而不是抄实测值:这一块全由**固定盒 + 单行标题**构成,
/// 三段盒高都有出处(`BotEntryCard.cardHeight` 76 / 两行 `sizeTouchApp` 48),
/// 标题行高是 `fontSizeDisplay × fontLineHeightDisplay`(倍数由 token 给,不随字体文件
/// 漂移)。唯一会随系统字号变的就是标题那一行,所以它过一遍 `TextScaler`。
double _firstScreenBlockHeight(BuildContext context,
    {required bool botRow, required bool quotaShown}) {
  final titleLine = MediaQuery.textScalerOf(context).scale(tokens.fontSizeDisplay) *
      tokens.fontLineHeightDisplay;
  // bot 入口卡这一行(卡片 + 它下面的 space12):`40303` 时整行不渲染,首屏块就矮这么多。
  final botBlock = botRow ? BotEntryCard.cardHeight + tokens.space12 : 0.0;
  return tokens.space16 + // 上内边距
      titleLine + // 「遇见」
      tokens.space12 + // → bot 入口卡
      botBlock + // bot 入口卡(§3.2「高 76」;骨架 / 错误态同高)
      tokens.sizeTouchApp + // 筛选 + 喜欢我的人 / 谁看过我(同一行)
      (quotaShown
          ? tokens.space4 + tokens.fontSizeCaption * tokens.fontLineHeightCaption
          : 0.0) + // 今日额度行(仅 like_limit > 0 时渲染)
      tokens.space12; // 下内边距
}

/// 顶部区块的限高 = 视口 − 下面那块要的高度,并且**只落在块边界上**。
///
/// 三条约束,按优先级:
/// 1. 整列三态(空 / 错 / 资料不全)要 [_stateColumnBudget]、卡组(有卡 / 骨架)要
///    [_deckReservedHeight](含卡面下限):给小了主按钮被底栏压住(#630)或卡面被压扁
///    (2026-12-22 主人走查);
/// 2. 首屏块(见 [_firstScreenBlockHeight])**必须整块露出**:半截的筛选入口等于藏起来(#632);
/// 3. 今日精选要么整块露出、要么整块落到折叠线以下:只露一条小标题行同样算「半截元素」。
///
/// 所以:预算够放下「首屏块 + 今日精选」就照预算走;不够就让今日精选整块滚到折叠线以下,
/// 顶部区块只留首屏块 —— 剩余空间不够整列三态时三态自己降一档到紧凑档(插画 72),
/// 连紧凑档都放不下的极端视口则由三态自己滚(**首屏块永远整块露出**,这是 #632 的底线)。
/// 卡组档同理:411×914 上预算放不下首屏块 + 今日精选,顶部区块只留首屏块,今日精选
/// 往下滚才能看到,卡面拿回 [SwipeDeck.minCardHeight] 以上(实测 ≈431dp)。
double _topBlockLimit(
  BuildContext context, {
  required double viewport,
  required bool stateColumn,
  required bool dailyShown,
  required bool botRow,
  required bool quotaShown,
}) {
  final firstScreen =
      _firstScreenBlockHeight(context, botRow: botRow, quotaShown: quotaShown);
  final daily = dailyShown ? DailyStrip.blockHeight : 0.0;
  // 下面那块要留多少:三态档是整列空态,卡组档是卡面下限 + 操作行。
  final budget = viewport - (stateColumn ? _stateColumnBudget : _deckReservedHeight);
  if (budget >= firstScreen + daily) return budget;
  // 首屏块优先(它一裁就是「藏入口」),今日精选整块让到折叠线以下;
  // 三态这边剩下的空间不够整列就自己降到紧凑档,连紧凑档都不够时才轮到它滚 ——
  // 滚的是内边距/装饰,主按钮仍在可见区内(见 [_CenteredScrollable])。
  return firstScreen;
}

/// 遇见(发现)页(「余烬 Ember」§9.1 主轴 + E-5.2 page spec §1 / §3)。
///
/// 本单只换视觉与动效,业务逻辑零改动:`discoveryProvider` / `likeQuotaProvider` /
/// `swipeUndoProvider` 的请求与状态机一行没动。
///
/// 与心跳期的三处明显差别(page spec §1 的「用户可见的变化」表):
/// 1. 页面标题「发现」→ **「遇见」**(与底栏 tab 对齐,§9.1);
/// 2. 页内边距 16 → **20**(§5.2),顶部入口换 MingCute 图标;
/// 3. 筛选入口自绘胶囊 → **[EmberChip]**(§8.3 Chip 行,本单在 `core/ui` 新增)。
class DiscoveryPage extends ConsumerWidget {
  /// 构造页面。
  const DiscoveryPage({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final colors = context.ember;
    final profile = ref.watch(profileProvider);
    // 每日喜欢额度(discovery.md §3.10)。只有当 `like_limit > 0` 时才有文案,
    // 后端默认不限(0)—— 那种情况下 provider 返回 null,整行不渲染。
    // 资料没完善时滑不了卡,也就没必要为它多拉一次额度。
    final remaining = profile.value?.isComplete == true
        ? ref.watch(likeQuotaProvider).likesRemaining
        : null;
    // 卡组 / 骨架与整列三态的预算不同(见 [_showsStateColumn]):顶部区块的上限按
    // 「下面那块要多少」反推,而不是钉死一个卡组下限。
    final deck = ref.watch(discoveryProvider);
    final stateColumn = _showsStateColumn(profile, deck);
    // 今日精选是否真的会画出来(空数组 / 失败时它整块不渲染),限高要靠这个判断
    // 「能不能把这一整块露出来」。
    final dailyShown = profile.value?.isComplete == true &&
        (ref.watch(dailyProvider).value?.candidates.isNotEmpty ?? false);
    // bot 入口卡整行不渲染的那一格(`40303` 一个原型都没种,见 `BotEntryCard`):首屏块矮一截,
    // 限高要跟着矮,否则今日精选会被裁成半张卡。
    final botError = ref.watch(botCardProvider).error;
    final botRow = !(botError is ApiException && botError.code == botDisabledCode);
    return Scaffold(
      body: SafeArea(
        bottom: false,
        // 顶部区块(标题 / bot 入口卡 / 两个入口 / 筛选 / 今日精选)在矮屏上会占掉
        // 大半个屏幕:它既会把卡组挤到 `RenderFlex overflowed`(360×600 + 今日精选
        // 实测溢出 50px),也会把空态的主按钮挤到视口外(#630)。这里按下面这块的预算
        // 给顶部区块限高(见 [_topBlockLimit]:限高只落在块边界上,不裁半截元素),
        // 超出部分自己滚动;正常屏上顶部区块本来就矮,限制不生效,页面不会多出一条滚动。
        child: LayoutBuilder(
          builder: (context, constraints) => Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              ConstrainedBox(
                constraints: BoxConstraints(
                  maxHeight: _topBlockLimit(
                    context,
                    viewport: constraints.maxHeight,
                    stateColumn: stateColumn,
                    dailyShown: dailyShown,
                    botRow: botRow,
                    quotaShown: remaining != null,
                  ).clamp(0.0, constraints.maxHeight),
                ),
                child: SingleChildScrollView(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Padding(
                        padding: EdgeInsets.fromLTRB(
                          tokens.space20,
                          tokens.space16,
                          tokens.space20,
                          tokens.space12,
                        ),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            // `display` 32 / Fraunces(§4.2 Tab 大标题档)。
                            Text(
                              '遇见',
                              style: AppText.display.copyWith(color: colors.textPrimary),
                            ),
                            SizedBox(height: tokens.space12),
                            // 感情 bot 的入口卡(2026-12-06 P2 页面规范 §2):**独立一行,放在
                            // 「喜欢我的人 / 谁看过我」那一行之上**,不进滑卡 deck —— deck 的
                            // 喜欢 / 跳过对 bot 有语义冲突,而绑定是 tap 不是 swipe。
                            //
                            // 布局上把原先挤在标题行右侧的两个入口拆成独立一行(卡片要整宽一行,
                            // 只能独占一行);两个入口的 key 与文案一字未动。
                            const BotEntryCard(),
                            SizedBox(height: tokens.space12),
                            // 筛选入口与「喜欢我的人 / 谁看过我」同一行(2026-12-22 主人走查):
                            // 筛选贴左(水平位置与改前一致),两个入口靠右;三者都是 48 热区,
                            // 默认交叉轴居中即齐平。
                            Row(
                              children: [
                                const _FilterEntry(),
                                const Spacer(),
                                _TopEntry(
                                  entryKey: const Key('discovery.likes'),
                                  icon: MingCuteIcons.heartLine,
                                  selectedIcon: MingCuteIcons.heartFill,
                                  label: '喜欢我的人',
                                  count: ref.watch(likesReceivedCountProvider).value ?? 0,
                                  onTap: () => context.push('/likes'),
                                ),
                                SizedBox(width: tokens.space8),
                                _TopEntry(
                                  entryKey: const Key('discovery.visits'),
                                  icon: MingCuteIcons.eyeLine,
                                  selectedIcon: MingCuteIcons.eyeFill,
                                  label: '谁看过我',
                                  count: ref.watch(visitsCountProvider).value ?? 0,
                                  onTap: () => context.push('/visits'),
                                ),
                              ],
                            ),
                            // 今日喜欢额度:筛选并进上面一行后,同一行右边放不下(360dp 会溢出),
                            // 有额度时在下面单独一行右对齐。
                            if (remaining != null) ...[
                              SizedBox(height: tokens.space4),
                              Align(
                                alignment: Alignment.centerRight,
                                child: Text(
                                  '今日还可喜欢 $remaining 次',
                                  key: const Key('discovery.quota'),
                                  style: AppText.caption.copyWith(color: colors.textSecondary),
                                ),
                              ),
                            ],
                          ],
                        ),
                      ),
                      // 今日精选(批次 S):空/失败/加载中都整块不渲染,不抢滑卡的注意力
                      if (profile.value?.isComplete == true) const DailyStrip(),
                    ],
                  ),
                ),
              ),
              Expanded(
                child: profile.when(
                  loading: () => const DeckSkeleton(),
                  error: (error, _) => _ErrorView(
                    message: apiMessageOf(error),
                    onRetry: () => ref.read(profileProvider.notifier).reload(),
                  ),
                  data: (data) =>
                      data.isComplete ? const _DeckView() : _IncompleteView(profile: data),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

/// 加载失败:unDraw「Connection lost」+ 说明 + 主按钮「重试」(§5 / §8.3 空态错误形态)。
class _ErrorView extends StatelessWidget {
  const _ErrorView({required this.message, required this.onRetry});

  /// 后端 / 网络给的文案(页面不再自己编)。
  final String message;

  /// 重试回调。
  final VoidCallback onRetry;

  @override
  Widget build(BuildContext context) {
    return _CenteredScrollable(
      builder: (context, compact) => _stateEmpty(
        context,
        compact: compact,
        illustration: DiscoveryIllustrationKind.loadFailed,
        title: '没能拉到人',
        description: message,
        actionLabel: '重试',
        actionKey: const Key('discovery.retry'),
        onAction: onRetry,
      ),
    );
  }
}

/// 三态的 [EmberEmpty]:常规档插画 96、紧凑档 72(§8.3「插画 72–96」的两端)。
///
/// 一处收口,三个调用点不用各自记「紧凑档该改哪两个参数」:
/// `size` 管插画自己画多大,`illustrationExtent` 管**插画槽**多高 —— 后者才是整列高度的
/// 决定者(`EmberEmpty` 里的 `Center` 会把槽撑到上限)。
Widget _stateEmpty(
  BuildContext context, {
  required bool compact,
  required DiscoveryIllustrationKind illustration,
  required String title,
  String? description,
  String? actionLabel,
  Key? actionKey,
  VoidCallback? onAction,
}) {
  final extent = compact
      ? EmberComponentSizes.illustrationMin
      : EmberComponentSizes.illustrationMax;
  return EmberEmpty(
    illustration: DiscoveryIllustration(illustration, size: extent),
    illustrationExtent: extent,
    title: title,
    description: description,
    actionLabel: actionLabel,
    actionKey: actionKey,
    onAction: onAction,
  );
}

/// 空 / 错 / 引导三态的**矮屏包装**:放得下就居中;不够就自己降一档(紧凑);再不够才滚。
///
/// 为什么需要:顶部有标题行 + 「今日精选」区块之后,卡组区在矮屏(600dp 上下)只剩
/// 两百多像素,而空态是「插画 + 标题 + 说明 + 主按钮」一整列 —— 直接 `Center`
/// 会抛 `RenderFlex overflowed`(紫黑条)。这是布局兜底,不是视觉的一部分。
///
/// 内边距本身承担两件事:上下留白,以及**下内边距同时就是主按钮与底栏之间的安全间距**
/// (底栏是浮在页面之上的胶囊,页面正文到它上沿就结束了)。所以常规情况下
/// 不该走到滚动:`DiscoveryPage` 按 [_stateColumnBudget] 把这一列的整列高度从顶部区块
/// 手里预留出来,只有「文案换行变多 / 多出一个撤销按钮」这种超预算的情况才会滚。
///
/// 给的空间小于整列预算([_stateColumnBudget])时(矮屏上首屏块要整块露出,见
/// [_topBlockLimit])就切**紧凑档**:上内边距 `space24 → space8`、插画 `96 → 72`
/// (§8.3 的下沿,见 [_stateEmpty]),整列高度约 290 → 250dp。下内边距(安全间距)
/// **任何档位都不动**。
///
/// 极端视口(360×600dp 的机器,正文约 502dp)连紧凑档都差 17dp:「首屏块 269 + 紧凑三态
/// 250」放不下,那时三态再滚 17dp —— 滚掉的是它自己的内边距,**主按钮仍在可见区内、
/// 筛选也没被裁**,这是两害相权后选的那一害。
class _CenteredScrollable extends StatelessWidget {
  const _CenteredScrollable({required this.builder});

  /// 建内容;`compact` = 该不该走紧凑档(插画与上内边距一起收)。
  final Widget Function(BuildContext context, bool compact) builder;

  @override
  Widget build(BuildContext context) {
    return LayoutBuilder(
      builder: (context, constraints) {
        final compact = constraints.maxHeight < _stateColumnBudget;
        return SingleChildScrollView(
          child: ConstrainedBox(
            constraints: BoxConstraints(minHeight: constraints.maxHeight),
            child: Center(
              child: Padding(
                padding: EdgeInsets.fromLTRB(
                  tokens.space24,
                  compact ? tokens.space8 : tokens.space24,
                  tokens.space24,
                  tokens.space24,
                ),
                child: builder(context, compact),
              ),
            ),
          ),
        );
      },
    );
  }
}

/// 资料不全时不能滑卡,先把人引去向导。
class _IncompleteView extends StatelessWidget {
  const _IncompleteView({required this.profile});

  final Profile profile;

  @override
  Widget build(BuildContext context) {
    return _CenteredScrollable(
      builder: (context, compact) => _stateEmpty(
        context,
        compact: compact,
        illustration: DiscoveryIllustrationKind.profileIncomplete,
        title: '完善资料后就能开始滑卡',
        description: '还差:${profile.missingFields.map(missingFieldLabel).join('、')}',
        actionLabel: '去完善',
        actionKey: const Key('discovery.goOnboarding'),
        onAction: () => context.go('/onboarding'),
      ),
    );
  }
}

class _DeckView extends ConsumerWidget {
  const _DeckView();

  /// 现在能不能点喜欢:`42904` 之后的冷却窗内不能(discovery.md §3.10)。
  bool _likeBlocked(WidgetRef ref) =>
      ref.read(likeQuotaProvider).isBlockedAt(ref.read(discoveryClockProvider)());

  /// 喜欢 / 跳过一张卡。
  ///
  /// 只有**成功**的滑卡才记进「最近一次可撤销」(失败的那次根本没落库);喜欢成功
  /// 顺手把额度文案减一,遇到 `42904` 则按 `Retry-After` 关掉喜欢按钮。
  Future<bool> _decide(BuildContext context, WidgetRef ref, Candidate candidate,
      {required bool like}) async {
    if (like && _likeBlocked(ref)) {
      // 按钮已经置灰,这条是拖拽右滑的兜底:不去撞后端,直接告诉用户今天没了
      EmberToast.show(context, likeQuotaExhaustedHint);
      return false;
    }
    try {
      final result =
          await ref.read(discoveryProvider.notifier).decide(candidate, like: like);
      // 已配对的滑卡后端一律拒绝撤销(§3.9),这时按钮也不该出现;没配对的才记一笔
      if (result.matched) {
        ref.read(swipeUndoProvider.notifier).forget();
      } else {
        ref.read(swipeUndoProvider.notifier).remember(candidate);
      }
      if (like) ref.read(likeQuotaProvider.notifier).consumeOne();
      if (result.matched && context.mounted) {
        final me = ref.read(profileProvider).value;
        ref.invalidate(matchCacheProvider); // 刚配对的人,昵称/头像要立刻能显示
        await showMatchOverlay(
          context,
          candidate: candidate,
          myAvatarUrl: me?.avatar?.url,
          sharedTags: result.sharedTags,
          myCity: me?.city ?? '',
          onGoChat: () => context.push('/chat/u${candidate.userId}'),
        );
      }
      return result.matched;
    } on ApiException catch (error) {
      if (error.code == likeQuotaExceededCode) {
        final quota = ref.read(likeQuotaProvider.notifier);
        quota.blockFor(error.retryAfter);
        unawaited(quota.refresh()); // 顺手把「还剩 0 次」拉回来,别再显示旧数字
      }
      if (context.mounted) {
        EmberToast.show(context,
            error.code == likeQuotaExceededCode ? likeQuotaExhaustedHint : error.message);
      }
      return false;
    }
  }

  /// 撤销最近一次滑卡(discovery.md §3.9)。
  ///
  /// 成功的卡由控制器放回卡堆顶部,这里只管提示;`40003` 意味着「没得撤」
  /// (超 30 秒 / 已配对 / 连撤两次),顺手把按钮收起来。
  Future<void> _undo(BuildContext context, WidgetRef ref) async {
    try {
      await ref.read(swipeUndoProvider.notifier).undo();
      if (context.mounted) EmberToast.show(context, '已撤销');
    } on ApiException catch (error) {
      if (error.code == undoSwipeUnavailableCode) {
        ref.read(swipeUndoProvider.notifier).forget();
        if (context.mounted) EmberToast.show(context, '没有可撤销的操作');
        return;
      }
      if (context.mounted) EmberToast.show(context, error.message);
    }
  }

  /// 撤销按钮:key 跟着「这一次滑卡」走,换一张卡就让倒计时从 30 秒重新开始。
  Widget _undoButton(BuildContext context, WidgetRef ref, UndoableSwipe undo) {
    final now = ref.read(discoveryClockProvider)();
    return UndoButton(
      key: ValueKey(undo),
      remaining: swipeUndoWindow - now.difference(undo.at),
      onUndo: () => _undo(context, ref),
    );
  }

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final deck = ref.watch(discoveryProvider);
    final presenceById = ref.watch(presenceProvider);
    final quota = ref.watch(likeQuotaProvider);
    final undo = ref.watch(swipeUndoProvider);
    final undoAction = undo == null ? null : _undoButton(context, ref, undo);
    // 我自己的标签 id(功能 03):只用已缓存的资料标签,不额外请求
    final myTagIds = <int>{
      for (final tag in ref.watch(profileProvider).value?.tags ?? const <Tag>[]) tag.id,
    };
    return deck.when(
      loading: () => const DeckSkeleton(),
      error: (error, _) => _ErrorView(
        message: apiMessageOf(error),
        onRetry: () => ref.read(discoveryProvider.notifier).reload(),
      ),
      data: (candidates) {
        ref.read(presenceProvider.notifier).track(
            'discovery', [for (final candidate in candidates) candidate.userId]);
        return candidates.isEmpty
            ? _EmptyView(
                onRefresh: () => ref.read(discoveryProvider.notifier).reload(),
                undoAction: undoAction,
              )
            : SwipeDeck(
                candidates: candidates,
                presenceById: presenceById,
                likeBlocked: quota.isBlockedAt(ref.read(discoveryClockProvider)()),
                undoAction: undoAction,
                myTagIds: myTagIds,
                // 卡照片 → 资料页的 Hero(E-5.4 落地):tag 与卡面照片层、
                // 资料页头图三处同名,资料页的 loading 骨架也带同名 Hero,
                // 所以首帧就能找到落点(否则 Hero 只在 push 后一帧扫描,永远不飞)。
                onOpenProfile: (candidate) => context.push(
                  '/users/${candidate.userId}',
                  extra: 'photo-user-${candidate.userId}',
                ),
                onDecide: (candidate, {required like}) =>
                    _decide(context, ref, candidate, like: like),
              );
      },
    );
  }
}

class _EmptyView extends ConsumerWidget {
  const _EmptyView({required this.onRefresh, this.undoAction});

  final VoidCallback onRefresh;

  /// 撤销按钮:把最后一张也划掉时,卡组空了但还应该能把那张要回来。
  final Widget? undoAction;

  /// 打开既有筛选面板;应用后的新筛选写进 [discoveryFilterProvider],
  /// 候选池 provider 会跟着 watch 自动重拉。
  Future<void> _adjustFilter(BuildContext context, WidgetRef ref) async {
    final preference =
        ref.read(profileProvider).value?.preference ?? const Preference();
    final picked = await showDiscoveryFilterSheet(
      context,
      preference: preference,
      initial: ref.read(discoveryFilterProvider),
    );
    if (picked == null) return;
    ref.read(discoveryFilterProvider.notifier).apply(picked);
  }

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final undo = undoAction;
    final filter = ref.watch(discoveryFilterProvider);
    final filtered = !filter.isEmpty;
    final preference =
        ref.read(profileProvider).value?.preference ?? const Preference();
    // 只有要列标签名时才拉 tagsProvider(没筛标签的空态不该多发一次请求);
    // 拉不到(加载中 / 失败)时摘要退成「N 个兴趣标签」,不挡住空态。
    final tags = filter.tagIds.isEmpty
        ? const <Tag>[]
        : (ref.watch(tagsProvider).value ?? const <Tag>[]);
    final summary =
        discoveryFilterSummary(filter, preference: preference, tags: tags);
    return _CenteredScrollable(
      builder: (context, compact) => Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          _stateEmpty(
            context,
            compact: compact,
            illustration: DiscoveryIllustrationKind.emptyNearby,
            title: filtered ? '这个范围里暂时没人' : '附近的卡都滑完了',
            description: filtered
                ? (summary.isEmpty ? '本次筛选' : '本次筛选 · $summary')
                : '过一会儿再来看看，或者去回声逛逛',
          ),
          SizedBox(height: tokens.space24),
          // 主 + 次两个操作同一行:行高与单按钮一致,不额外吃 [_stateColumnBudget];
          // 系统字号过大时 Wrap 自己换行,再由外层滚动兜底。
          Wrap(
            alignment: WrapAlignment.center,
            spacing: tokens.space12,
            runSpacing: tokens.space12,
            children: filtered
                ? [
                    EmberButton(
                      key: const Key('discovery.adjustFilter'),
                      label: '调整筛选',
                      onPressed: () => _adjustFilter(context, ref),
                    ),
                    EmberButton(
                      key: const Key('discovery.resetFilter'),
                      label: '恢复我的偏好',
                      variant: EmberButtonVariant.secondary,
                      onPressed: () =>
                          ref.read(discoveryFilterProvider.notifier).reset(),
                    ),
                  ]
                : [
                    EmberButton(
                      key: const Key('discovery.refresh'),
                      label: '刷新',
                      onPressed: onRefresh,
                    ),
                    EmberButton(
                      key: const Key('discovery.goSquare'),
                      label: '去回声看看',
                      variant: EmberButtonVariant.secondary,
                      onPressed: () => ref
                          .read(shellTabIndexProvider.notifier)
                          .select(ShellTab.square),
                    ),
                  ],
          ),
          if (undo != null) ...[
            SizedBox(height: tokens.space16),
            undo,
          ],
        ],
      ),
    );
  }
}

/// 「筛选」入口(批次 S):[EmberChip],已生效时切到选中态,提示「现在不是默认池子」。
///
/// 点开面板 → 拿到用户选好的筛选(或重置)→ 写进 [discoveryFilterProvider];
/// 筛选态一变,候选池 provider 会自己重拉,这里不用手动 reload。
class _FilterEntry extends ConsumerWidget {
  const _FilterEntry();

  Future<void> _open(BuildContext context, WidgetRef ref) async {
    // 面板默认值来自偏好;偏好随 `GET /users/me` 一起来,不必再单独拉一次
    final preference = ref.read(profileProvider).value?.preference ?? const Preference();
    final picked = await showDiscoveryFilterSheet(
      context,
      preference: preference,
      initial: ref.read(discoveryFilterProvider),
    );
    if (picked == null) return; // 用户直接关掉面板:筛选态不变
    ref.read(discoveryFilterProvider.notifier).apply(picked);
  }

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final active = !ref.watch(discoveryFilterProvider).isEmpty;
    return EmberChip(
      key: const Key('discovery.filter'),
      label: '筛选',
      icon: MingCuteIcons.settingsHorizontalLine,
      selected: active,
      // 选中态自己会读「筛选,已选中」;这里只补「有筛选在生效」这层语义。
      semanticLabel: active ? '筛选，已生效' : '筛选',
      onTap: () => _open(context, ref),
    );
  }
}

/// 发现页右上角入口:图标 + 文案 + 角标;窄屏(<360dp)只留图标,靠 Semantics 读屏。
///
/// 图标口径(§6):未选中 = Line + `text.tertiary`;有计数时切 **Fill + `brand.default`**
/// —— 那正是「选中 / 未读」那一行,计数本身就说明有内容等着看。
class _TopEntry extends StatelessWidget {
  const _TopEntry({
    required this.entryKey,
    required this.icon,
    required this.selectedIcon,
    required this.label,
    required this.count,
    required this.onTap,
  });

  final Key entryKey;
  final IconData icon;
  final IconData selectedIcon;
  final String label;
  final int count;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    final showLabel = MediaQuery.sizeOf(context).width >= 360;
    final active = count > 0;
    final semantic = active ? '$label，$count 人' : label;
    return EmberPressable(
      key: entryKey,
      onTap: onTap,
      pressedScale: 0.97,
      borderRadius: BorderRadius.circular(tokens.radiusPill),
      semanticLabel: semantic,
      builder: (context, state) => SizedBox(
        // 热区 ≥48×48(§8.4):图标本体 20,靠内边距把可点区域撑起来。
        height: tokens.sizeTouchApp,
        child: Padding(
          padding: EdgeInsets.symmetric(horizontal: tokens.space8),
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(
                active ? selectedIcon : icon,
                size: tokens.sizeIcon20,
                color: active ? colors.brandDefault : colors.textTertiary,
              ),
              if (showLabel) ...[
                SizedBox(width: tokens.space4),
                Text(
                  label,
                  style: AppText.caption.copyWith(color: colors.textSecondary),
                ),
              ],
              if (active) ...[
                SizedBox(width: tokens.space4),
                // 计数已经写进外层 `Semantics(label:)`(「喜欢我的人，3 人」),
                // 角标自己再播一次会重复,所以只让它出画面、不出声。
                ExcludeSemantics(child: EmberBadge(count: count)),
              ],
            ],
          ),
        ),
      ),
    );
  }
}
