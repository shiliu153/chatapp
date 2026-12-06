import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';

import 'bot_repository.dart';
import 'models.dart';

/// 发现页 bot 卡片的状态:后端推荐 + 本地「已经看过哪些原型」。
class BotCard {
  const BotCard({
    required this.recommendation,
    required this.online,
    this.skip = const [],
  });

  /// `GET /bots/recommended` 的原样结构(未绑定给 `preview`,已绑定给 `instance`)。
  final BotRecommendation recommendation;

  /// 当前这张卡是不是「在线」。
  ///
  /// 未绑定取 `preview.online`;已绑定取 `GET /bots/status` 的 `online`(推荐接口的
  /// `instance` 没有在线字段)。status 拿不到时退回「在线」—— 把可用的入口误标成
  /// 离线比反过来更糟(用户会以为功能坏了)。
  final bool online;

  /// 已经看过的原型代号(「换一个」攒的);满 [botSkipMax] 个后按钮置灰。
  final List<String> skip;

  /// 是否已绑定。
  bool get bound => recommendation.bound;

  /// 未绑定时的推荐卡。
  BotPreview? get preview => recommendation.preview;

  /// 已绑定时的当前实例。
  BotInstance? get instance => recommendation.instance;

  /// 还能不能再「换一个」。
  bool get canShuffle => !bound && skip.length < botSkipMax;

  /// 追加一个已看过的原型,返回新的 skip。
  List<String> withSkipped(String? slug) => [
    ...skip,
    if (slug != null && slug.isNotEmpty) slug,
  ];
}

/// 发现页 bot 卡片的控制器。
///
/// 三条业务口径(页面规范 §3.3):
/// 1. **点「换一个」不建绑定**:只把当前 `persona_slug` 追加进 `skip` 再拉一次;
/// 2. **skip 攒到 [botSkipMax] 个后按钮禁用**(接口上限);
/// 3. **绑定是 tap,不是滑卡**:绑定成功后由页面 `context.push('/chat/u{id}')`。
class BotCardController extends AsyncNotifier<BotCard> {
  /// 有请求在飞(换一个 / 重试):连点不会叠出两条请求。
  bool _busy = false;

  @override
  Future<BotCard> build() => _fetch(const []);

  /// 拉一次推荐卡;[skip] 原样发给后端。
  Future<BotCard> _fetch(List<String> skip) async {
    final repository = ref.read(botRepositoryProvider);
    final recommendation = await repository.fetchRecommended(skip: skip);
    var online = recommendation.preview?.online ?? true;
    if (recommendation.bound) {
      try {
        online = (await repository.fetchStatus()).online;
      } catch (_) {
        // status 挂了不影响卡片本身:按「在线」展示,点进去照样能聊
        online = true;
      }
    }
    return BotCard(recommendation: recommendation, online: online, skip: skip);
  }

  /// 重新拉推荐(错误态「重试」、绑定成功后同步成「继续聊」都走这里)。
  ///
  /// 保留上一份数据:换一个 / 重试期间卡片不闪成骨架,新数据到了原位替换。
  Future<void> reload() async {
    if (_busy) return;
    final skip = state.value?.skip ?? const <String>[];
    await _run(() => _fetch(skip));
  }

  /// 「换一个」:把当前原型记进 skip 再拉下一张,**不建绑定**。
  Future<void> shuffle() async {
    final current = state.value;
    if (current == null || !current.canShuffle || _busy) return;
    final skip = current.withSkipped(current.preview?.personaSlug);
    await _run(() => _fetch(skip));
  }

  /// 请求在飞时不置 `AsyncLoading`:卡片停在原位等新数据(换一个 / 重试都是
  /// 「原位替换」,闪一下骨架反而像页面重载了);首屏仍然走 load。
  Future<void> _run(Future<BotCard> Function() fetch) async {
    _busy = true;
    try {
      state = await AsyncValue.guard(fetch);
    } finally {
      _busy = false;
    }
  }

  /// 绑定当前推荐,返回 bot 的账号 id(失败时抛 [ApiException],由页面提示)。
  ///
  /// 成功后顺手把「入口」那条缓存放掉:聊天页 / 设置页的「Ta 的记忆」要靠它才出现。
  Future<int> bind() async {
    final slug = state.value?.preview?.personaSlug;
    if (slug == null || slug.isEmpty) {
      throw StateError('没有可绑定的推荐卡');
    }
    final userId = await ref.read(botRepositoryProvider).bind(slug);
    ref.invalidate(botBindingProvider);
    unawaited(reload());
    return userId;
  }
}

final botCardProvider = AsyncNotifierProvider<BotCardController, BotCard>(
  BotCardController.new,
  // 失败就是失败:卡片位置本来就给了「重试」,自动重试会让错误态一闪而过,
  // 用户只看到骨架,不知道推荐拉不到
  retry: (retryCount, error) => null,
);

/// 当前绑定(bot 实例);没绑定 / 没种原型 / 接口挂了都返回 `null`。
///
/// 只给「入口」用(聊天页「Ta 的记忆」、设置页「感情 bot」):拿不到就不显示入口,
/// 不打扰页面本身。发现页卡片有自己的 [botCardProvider](还要带 `skip`)。
final botBindingProvider = FutureProvider<BotInstance?>(
  (ref) async {
    try {
      final recommendation = await ref
          .watch(botRepositoryProvider)
          .fetchRecommended();
      return recommendation.bound ? recommendation.instance : null;
    } catch (_) {
      return null;
    }
  },
  // 入口是锦上添花:失败不自动重试,免得每次进聊天页都打一串请求
  retry: (retryCount, error) => null,
);
