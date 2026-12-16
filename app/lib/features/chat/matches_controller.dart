import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../im/im_repository.dart';
import '../auth/session.dart';

/// 「我的配对」列表控制器:只读 `GET /matches`(服务端已过滤拉黑 / 已解除)。
///
/// 与 `matchCacheProvider` 的分工:缓存负责会话列表 / 聊天页的 `imUserId → 昵称头像`
/// 翻译,常驻内存;本控制器是「我的配对」页自己的数据源,`autoDispose` —— 每次进
/// 页面都会重新拉一次,离开即丢。同时 `watch(sessionProvider)`:换号(退出 → 登录)
/// 时即使页面还挂着也会重建,不会把上一个账号的名单露给下一个。
class MatchesController extends AsyncNotifier<List<MatchEntry>> {
  @override
  Future<List<MatchEntry>> build() async {
    final session = ref.watch(sessionProvider);
    if (session is! SessionLoggedIn) return const [];
    return _fetch();
  }

  /// 下拉刷新 / 错误态重试:重新拉一次,顺序沿用服务端(配对时间倒序)。
  ///
  /// 失败交给 `AsyncValue.guard` —— 状态变成错误,页面据此显示可重试错误态,
  /// 而不是把失败渲染成「还没有配对」。
  Future<void> refresh() async {
    state = await AsyncValue.guard(_fetch);
  }

  Future<List<MatchEntry>> _fetch() => ref.read(imRepositoryProvider).fetchMatches();
}

/// 我的配对页数据源。关掉 Riverpod 3 的自动重试:页面自己有「重试」按钮,
/// 否则错误态会一闪而过、测试断言不稳(与其它带重试按钮的页同一个口径)。
final matchesProvider =
    AsyncNotifierProvider.autoDispose<MatchesController, List<MatchEntry>>(
  MatchesController.new,
  retry: (retryCount, error) => null,
);
