import 'package:flutter_riverpod/flutter_riverpod.dart';

import 'bot_repository.dart';
import 'models.dart';

/// 记忆管理页的状态(页面规范 §4)。
///
/// 四个字段各自独立,因为它们对应四种**不同的**反馈:
/// - [deleting] / [fading] 只影响那一行(转圈 → 淡出),不影响整页;
/// - [savingSwitch] 只禁住开关本身,列表照常可读可删(设计稿 §6.6:关掉记忆后
///   已有记忆保留);
/// - [nextCursor] 驱动底部「加载更多」,**不做无限滚动**(§4.1 第 4 条)。
class BotMemoriesState {
  const BotMemoriesState({
    required this.items,
    required this.memoryEnabled,
    this.nextCursor,
    this.savingSwitch = false,
    this.deleting = const {},
    this.fading = const {},
    this.loadingMore = false,
  });

  /// 已加载的记忆(按写入时间倒序,与后端一致)。
  final List<BotMemory> items;

  /// 「让 Ta 记住我」开关的当前值。
  ///
  /// 初值来自 `GET /bots/binding` 的真值(#596);之后每次 `PATCH /bots/binding`
  /// 仍以**响应**为准(写接口回的就是最新状态)。
  final bool memoryEnabled;

  /// 下一页游标;`null` = 没有更多了。
  final String? nextCursor;

  /// 开关正在提交:期间开关不可再切(避免连点把状态打乱)。
  final bool savingSwitch;

  /// 正在删除的记忆 id:该行右侧换成 16 转圈,行不可点(§4.2)。
  final Set<String> deleting;

  /// 删除成功、正在淡出的记忆 id:淡完由页面回调 [BotMemoriesController.markFaded] 移除。
  final Set<String> fading;

  /// 「加载更多」请求在飞。
  final bool loadingMore;

  /// 还有没有下一页。
  bool get hasMore => nextCursor != null;

  /// 是否整页都没有记忆(空态)。
  bool get isEmpty => items.isEmpty;

  BotMemoriesState copyWith({
    List<BotMemory>? items,
    bool? memoryEnabled,
    String? nextCursor,
    bool? savingSwitch,
    Set<String>? deleting,
    Set<String>? fading,
    bool? loadingMore,
    bool clearCursor = false,
  }) => BotMemoriesState(
    items: items ?? this.items,
    memoryEnabled: memoryEnabled ?? this.memoryEnabled,
    nextCursor: clearCursor ? null : (nextCursor ?? this.nextCursor),
    savingSwitch: savingSwitch ?? this.savingSwitch,
    deleting: deleting ?? this.deleting,
    fading: fading ?? this.fading,
    loadingMore: loadingMore ?? this.loadingMore,
  );
}

/// 记忆管理页的控制器:首屏一页 + 「加载更多」翻页 + 删一条 / 清空 / 记忆开关。
///
/// 三个接口都是**立即生效**的(后端直接读写 Qdrant),所以这里不做乐观更新:
/// 删成功才从列表里去掉,清空成功才切空态 —— 失败时列表保持原样并弹 Toast。
class BotMemoriesController extends AsyncNotifier<BotMemoriesState> {
  /// 每页条数(接口默认 20,上限 100)。
  static const pageSize = 20;

  /// 首屏:记忆列表 + **开关真值**(`GET /bots/binding`,#596)。
  ///
  /// 开关不再「假定为开」:没有进行中的绑定时这两个接口都回 `40304`,这里不另起一套
  /// 状态 —— 让异常照常上抛,页面落到既有的「记忆暂时读不到 + 重试」错误态,与
  /// `GET /bots/memories` 的 40304 完全同一条路径。
  @override
  Future<BotMemoriesState> build() async {
    final repository = ref.read(botRepositoryProvider);
    final page = await repository.fetchMemories(limit: pageSize);
    final binding = await repository.fetchBinding();
    return BotMemoriesState(
      items: page.items,
      nextCursor: page.nextCursor,
      memoryEnabled: binding.memoryEnabled,
    );
  }

  /// 重新拉第一页(错误态的「重试」)。
  Future<void> reload() async {
    state = await AsyncValue.guard(() async {
      final repository = ref.read(botRepositoryProvider);
      final page = await repository.fetchMemories(limit: pageSize);
      final binding = await repository.fetchBinding();
      return BotMemoriesState(
        items: page.items,
        nextCursor: page.nextCursor,
        memoryEnabled: binding.memoryEnabled,
      );
    });
  }

  /// 底部「加载更多」:用响应里的 `next_cursor` 追加一页。
  Future<void> loadMore() async {
    final current = state.value;
    if (current == null || current.loadingMore || current.nextCursor == null) {
      return;
    }
    state = AsyncValue.data(current.copyWith(loadingMore: true));
    try {
      final page = await ref
          .read(botRepositoryProvider)
          .fetchMemories(limit: pageSize, cursor: current.nextCursor);
      state = AsyncValue.data(
        current.copyWith(
          items: [...current.items, ...page.items],
          nextCursor: page.nextCursor,
          loadingMore: false,
          clearCursor: page.nextCursor == null,
        ),
      );
    } catch (_) {
      // 翻页失败不把整页打成错误态:已经看到的记忆仍然有用,底部按钮可以再点
      state = AsyncValue.data(current.copyWith(loadingMore: false));
      rethrow;
    }
  }

  /// 删一条:该行转圈 → 成功后进入淡出,淡完由页面调 [markFaded] 移除。
  ///
  /// 失败时抛给页面弹 Toast(页面规范 §4.2 只说「删除成功不弹 Toast」)。
  Future<void> deleteOne(String id) async {
    final current = state.value;
    if (current == null) return;
    state = AsyncValue.data(
      current.copyWith(deleting: {...current.deleting, id}),
    );
    try {
      await ref.read(botRepositoryProvider).deleteMemory(id);
    } finally {
      final latest = state.value ?? current;
      state = AsyncValue.data(
        latest.copyWith(deleting: {...latest.deleting}..remove(id)),
      );
    }
    final latest = state.value ?? current;
    state = AsyncValue.data(latest.copyWith(fading: {...latest.fading, id}));
  }

  /// 淡出结束:把这条真正从列表里去掉。
  void markFaded(String id) {
    final current = state.value;
    if (current == null) return;
    state = AsyncValue.data(
      current.copyWith(
        items: current.items.where((item) => item.id != id).toList(),
        fading: {...current.fading}..remove(id),
      ),
    );
  }

  /// 清空全部记忆;成功后整列表切空态(页面再弹 Toast「已清空」)。
  Future<void> clearAll() async {
    await ref.read(botRepositoryProvider).clearMemories();
    final current = state.value;
    if (current == null) return;
    state = AsyncValue.data(
      current.copyWith(
        items: const [],
        clearCursor: true,
        deleting: const {},
        fading: const {},
      ),
    );
  }

  /// 切换「让 Ta 记住我」;以 `PATCH /bots/binding` 的响应为准。
  Future<void> setMemoryEnabled(bool enabled) async {
    final current = state.value;
    if (current == null || current.savingSwitch) return;
    state = AsyncValue.data(current.copyWith(savingSwitch: true));
    try {
      final result = await ref
          .read(botRepositoryProvider)
          .setMemoryEnabled(enabled);
      final latest = state.value ?? current;
      state = AsyncValue.data(
        latest.copyWith(
          memoryEnabled: result.memoryEnabled,
          savingSwitch: false,
        ),
      );
    } finally {
      final latest = state.value ?? current;
      if (latest.savingSwitch) {
        state = AsyncValue.data(latest.copyWith(savingSwitch: false));
      }
    }
  }
}

final botMemoriesProvider =
    AsyncNotifierProvider<BotMemoriesController, BotMemoriesState>(
  BotMemoriesController.new,
  // 失败就是失败:页面在内容区给「记忆暂时读不到 + 重试」,自动重试会让这个错误态
  // 一闪而过(用户只看到骨架,以为还在加载)
  retry: (retryCount, error) => null,
);
