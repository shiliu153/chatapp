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

/// 「还没建立会话」的业务码(`403` + `40304`):没绑定却访问记忆 / 状态 / 反馈。
const botNotBoundCode = 40304;

/// 「轮次不存在」的业务码(`404` + `40404`):不存在与不属于我后端**不区分**(防信息泄漏)。
const botTurnNotFoundCode = 40404;

/// 「这一轮还不能评价」的业务码(`422` + `42201`):`rating` 非法,或那一轮还没回复完。
const botInvalidRatingCode = 42201;

/// 可评价轮次的每页条数(`GET /bots/turns` 默认 50,上限 200)。
///
/// 聊天页**只拉一页**:能评价的本来就是最近几轮,更早的轮次拿不到 `turn_id` 就不给
/// 入口 —— 这是「绝不猜」的另一半(见 `docs/api/bot.md` §6.1)。
const botTurnPageSize = 50;

/// 点踩原因的字符上限(契约 `reason` max_length=200,见 `docs/api/bot.md` §5.1)。
const botReasonMaxLength = 200;

/// 感情 bot 的八类接口(`docs/api/bot.md`):推荐 / 绑定 / 解绑 / 开关 / 记忆三件套 /
/// 质量反馈两件套(轮次映射 + 点赞点踩)。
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

  /// 可评价轮次列表(`GET /bots/turns`):把 IM 消息 id 映射到轮次 id。
  ///
  /// 参数说明:
  /// - [limit] 每页条数,默认 [botTurnPageSize](50);聊天页只拉一页,不收 `next_cursor`。
  ///
  /// 返回参数:
  /// - [BotTurnPage],`items[]` 里每条的 `bot_msg_id` 就是气泡上找的那把钥匙。
  ///
  /// 备注信息:
  /// 后端**只回可评价的轮次**(`bot_msg_id` 非空且状态是 `sent` / `skipped`),前端不再
  /// 过滤状态;没有进行中的绑定时回 `403` + `40304` —— 调用方按「拿不到映射」处理
  /// (不渲染入口),不报错。
  Future<BotTurnPage> fetchTurns({int limit = botTurnPageSize}) async {
    final data = await _api.get(
      '/bots/turns',
      query: {'limit': limit},
    ) as Map<String, dynamic>;
    return BotTurnPage.fromJson(data);
  }

  /// 对某一轮 bot 回复点赞 / 点踩(`POST /bots/feedback`)。
  ///
  /// 参数说明:
  /// - [turnId] 轮次 id(只从 [fetchTurns] 的映射里取,**绝不猜**)。
  /// - [rating] `up` / `down`。
  /// - [reason] 可选原因,≤[botReasonMaxLength] 字;空 / `null` 时**不带这个字段**
  ///   (不是发空串 —— 空串会被当成「用户写了一个空原因」落库)。
  ///
  /// 返回参数:
  /// - 服务端**落库后**的评价,调用方拿它覆盖映射里的那一条(后端是覆盖语义)。
  ///
  /// 备注信息:
  /// 幂等键是「轮次 + 用户」:同一轮重复提交是**更新**,新建与更新都回 200,所以调用方
  /// 不需要「是不是第一次」的分支。错误口径:`403` + `40304` 没有绑定;
  /// `404` + [botTurnNotFoundCode] 轮次不存在或不属于我;`422` + [botInvalidRatingCode]
  /// 这一轮还不能评价。三种都由调用方翻成用户看得懂的一句话,**不许静默**。
  Future<BotTurnRating> postFeedback({
    required int turnId,
    required BotTurnRating rating,
    String? reason,
  }) async {
    final text = (reason ?? '').trim();
    final data = await _api.post(
      '/bots/feedback',
      data: {
        'turn_id': turnId,
        'rating': rating.slug,
        if (text.isNotEmpty) 'reason': text,
      },
    ) as Map<String, dynamic>;
    // 响应里的 `rating` 是落库后的真值;认不出来就退回请求里的那一档(不比本地状态更差)
    return BotTurnRating.fromSlug(data['rating'] as String?) ?? rating;
  }
}

final botRepositoryProvider = Provider<BotRepository>(
  (ref) => BotRepository(ref.watch(apiClientProvider)),
);
