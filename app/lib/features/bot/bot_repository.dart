import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/api_client.dart';
import '../../core/providers.dart';
import 'models.dart';

/// 「换一个」最多能带多少个已看过的原型(后端 `BIND_SKIP_MAX = 32`,`docs/api/bot.md` §1.1)。
///
/// 攒满之后「换一个」按钮置灰:再点也不会有新结果,不如把这件事说出来。
const botSkipMax = 32;

/// 「一个可用原型都没有」的业务码(`403` + `40303`):`bot_seed` 还没跑。
///
/// 发现页拿到它要**整行不渲染**(不显示空卡片),而不是摆一个错误条。
const botDisabledCode = 40303;

/// 「还没建立会话」的业务码(`403` + `40304`):没绑定却访问记忆 / 状态。
const botNotBoundCode = 40304;

/// 感情 bot 的六类接口(`docs/api/bot.md`):推荐 / 绑定 / 解绑 / 开关 / 记忆三件套。
///
/// 全部**不带 bot id**(一个用户同时只有一个进行中的 bot),所以这里的路径都是固定串。
/// 聊天不走 HTTP(消息一律走 IM WS),所以这里没有「发消息」那种方法 —— 见 `docs/api/bot.md` §5。
class BotRepository {
  BotRepository(this._api);

  final ApiClient _api;

  /// 发现页推荐卡;已绑定时后端直接返回当前实例(不换人)。
  ///
  /// 参数说明:
  /// - [skip] 已经看过的原型代号,「换一个」把上一个追加进来;空列表时不发这个参数
  ///   (发空串会让后端把 `skip` 当成一个空 slug)。
  Future<BotRecommendation> fetchRecommended({
    List<String> skip = const [],
  }) async {
    final data = await _api.get(
      '/bots/recommended',
      query: {if (skip.isNotEmpty) 'skip': skip.join(',')},
    ) as Map<String, dynamic>;
    return BotRecommendation.fromJson(data);
  }

  /// 绑定态 / 在线状态;没绑定时后端回 `403` + `40304`。
  ///
  /// 卡片「已绑定」那一态要靠它拿 `online`(推荐接口的 `instance` 里没有在线字段)。
  Future<BotStatus> fetchStatus() async {
    final data = await _api.get('/bots/status') as Map<String, dynamic>;
    return BotStatus.fromJson(data);
  }

  /// 绑定一个 bot;返回 bot 的账号 id(把它拼成 `u{id}` 进聊天页)。
  ///
  /// 幂等:已有绑定时后端返回同一个实例。失败(IM 不可用)时整笔回滚并回 `503`,
  /// 调用方提示「Ta 现在有点忙」,卡片保持原样。
  Future<int> bind(String personaSlug) async {
    final data = await _api.post(
      '/bots/bind',
      data: {'persona_slug': personaSlug},
    ) as Map<String, dynamic>;
    return (data['user_id'] ?? 0) as int;
  }

  /// 结束当前会话;[purge] 为真时同时清空长期记忆(`?purge=1`)。
  Future<void> unbind({bool purge = false}) =>
      _api.delete('/bots/bind', query: purge ? {'purge': '1'} : null);

  /// 只读当前绑定的两个开关与绑定状态(`GET /bots/binding`,#596)。
  ///
  /// 读开关**只能**用它:用空 body 的 `PATCH` 冒充读是写语义(会连带把没提交的字段
  /// 一起当成「不变」并留下一次写操作)。没有进行中的绑定时后端回 `403` + `40304`,
  /// 与 `GET /bots/memories` 同口径。
  Future<BotBindingState> fetchBinding() async {
    final data = await _api.get('/bots/binding') as Map<String, dynamic>;
    return BotBindingState.fromJson(data);
  }

  /// 改记忆开关;返回两个开关的当前状态。
  Future<BotBindingState> setMemoryEnabled(bool enabled) async {
    final data = await _api.patch(
      '/bots/binding',
      data: {'memory_enabled': enabled},
    ) as Map<String, dynamic>;
    return BotBindingState.fromJson(data);
  }

  /// 记忆列表的一页(按写入时间倒序)。
  ///
  /// 参数说明:
  /// - [cursor] 上一页的 `next_cursor`,原样回传;首页传 `null`(不带这个参数)。
  Future<BotMemoryPage> fetchMemories({int limit = 20, String? cursor}) async {
    final data = await _api.get(
      '/bots/memories',
      query: {'limit': limit, 'cursor': ?cursor},
    ) as Map<String, dynamic>;
    return BotMemoryPage.fromJson(data);
  }

  /// 删一条记忆([id] 是字符串 UUID,原样回传)。
  Future<void> deleteMemory(String id) => _api.delete('/bots/memories/$id');

  /// 清空当前会话的全部长期记忆(不可恢复)。
  Future<void> clearMemories() => _api.delete('/bots/memories');
}

final botRepositoryProvider = Provider<BotRepository>(
  (ref) => BotRepository(ref.watch(apiClientProvider)),
);
