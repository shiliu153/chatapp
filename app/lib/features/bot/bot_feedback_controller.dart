import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/api_exception.dart';
import 'bot_card_controller.dart';
import 'bot_repository.dart';
import 'models.dart';

/// bot 会话里「点赞 / 点踩」的全部状态(issue #626;Web 半边 #619 的 App 版)。
///
/// 只有两件事:
/// - [turns] 是 `bot_msg_id → 轮次` 的映射 —— **映射里没有的 bot 消息就不渲染入口**,
///   拿不到 `turn_id` 时宁可不给入口,也绝不猜 id(猜出来的 id 要么 404、要么评到别人那轮上);
/// - [busyMsgId] 是「正在提交评价的那一条」:期间按钮不再响应点击(早退,**不是 `disabled`**),
///   目标那颗图标换成转圈。
class BotTurnsState {
  const BotTurnsState({this.turns = const {}, this.busyMsgId, this.busyRating});

  /// `bot_msg_id`(字符串形态)→ 轮次。
  final Map<String, BotTurn> turns;

  /// 正在提交评价的消息 id;`null` = 没有请求在飞。
  final String? busyMsgId;

  /// 正在提交的那一档(决定哪颗图标换转圈)。
  final BotTurnRating? busyRating;

  /// 这条消息对应哪一轮;`null` = 映射里没有 → 不渲染入口。
  ///
  /// 参数说明:
  /// - [msgId] IM 消息 id(`ChatMessage.msgId`)。
  ///
  /// 返回参数:
  /// - 映射里的那一条;[turns] 里没有就是 `null`。
  ///
  /// 备注信息:
  /// **只认映射,不做任何推断**:不按「第几条消息」「时间戳最接近」去猜 ——
  /// 评错轮次比没有入口更糟(用户以为在评价 A,数据落到 B 上)。
  BotTurn? turnFor(String msgId) => turns[msgId];

  /// 提交中(按钮早退 + 目标图标转圈)。
  bool get busy => busyMsgId != null;

  /// 换一份新的状态。[clearBusy] 为真时把「正在提交」清掉。
  ///
  /// 参数说明:
  /// - [turns] 新的映射;不传则保持原样。
  /// - [busyMsgId] / [busyRating] 新的「正在提交」;不传则保持原样。
  /// - [clearBusy] 是否把「正在提交」清空(`busyMsgId` 已经没法用 `null` 表达「不变」)。
  ///
  /// 返回参数:
  /// - 新的 [BotTurnsState]。
  BotTurnsState copyWith({
    Map<String, BotTurn>? turns,
    String? busyMsgId,
    BotTurnRating? busyRating,
    bool clearBusy = false,
  }) => BotTurnsState(
    turns: turns ?? this.turns,
    busyMsgId: clearBusy ? null : (busyMsgId ?? this.busyMsgId),
    busyRating: clearBusy ? null : (busyRating ?? this.busyRating),
  );
}

/// 一个 bot 会话的可评价轮次(按 peerId 分片,离开页面即销毁)。
///
/// 三条口径:
/// 1. **真人会话一个像素都不变**:对面不是当前绑定的 bot 时直接返回空映射,**连
///    `GET /bots/turns` 都不发**(不是「拉了但不显示」);
/// 2. **拉取失败静默降级**:评价是锦上添花,拉不到就整片没有入口 —— 不弹 Toast、
///    不把聊天页打成错误态(网络 / 接口失败一律吞成空映射,页面只在「有映射」时才画入口);
/// 3. **映射随绑定态失效**:`build` 里 `watch` 了 [botBindingProvider],换绑 / 结束会话
///    都会让它重建 —— 否则新 bot 的消息 id 可能撞上旧映射,评到错误的轮次上。
class BotTurnsController extends AsyncNotifier<BotTurnsState> {
  /// 构造控制器;family 的 key 是会话对端 id(`u{botUserId}`)。
  BotTurnsController(this.peerId);

  /// 会话对端 id(如 `u37`)。
  final String peerId;

  @override
  Future<BotTurnsState> build() async {
    // 绑定态是「对面到底是不是 bot」的唯一事实来源(与聊天页判「非配对」同一份)
    final binding = await ref.watch(botBindingProvider.future);
    if (binding == null || binding.peerId != peerId) {
      return const BotTurnsState();
    }
    try {
      final page = await ref.read(botRepositoryProvider).fetchTurns();
      return BotTurnsState(
        turns: {for (final item in page.items) item.msgId: item},
      );
    } on ApiException {
      // 静默降级(见类注释第 2 条):不抛、不提示,入口自然不出现
      return const BotTurnsState();
    }
  }

  /// 对某一轮提交评价(点赞 / 点踩,可带一句原因)。
  ///
  /// 参数说明:
  /// - [msgId] 这条 bot 消息的 IM 消息 id(映射的键)。
  /// - [rating] `up` 有用 / `down` 没用。
  /// - [reason] 可选原因(≤200 字),通常只在点踩时写;空串 = 不带这个字段。
  ///
  /// 返回参数:
  /// - 无(成功后把映射里那条的 `rating` 换成**响应回的值**)。
  ///
  /// 备注信息:
  /// 1. 后端是**覆盖语义**(幂等键 `(turn, user)`),所以「再点一次」就是再发一次同样的
  ///    请求、只改 `rating`,不需要先查旧值;
  /// 2. 成功后用**响应里的 `rating`** 更新映射,而不是只改按钮的本地状态 —— 否则下次
  ///    重建映射时界面与数据会打架;
  /// 3. 失败把 [ApiException] **原样抛出**,由页面翻成用户看得懂的一句话
  ///    (`42201`「这条还不能评价」/ `40404`「找不到这一轮」/ 网络错误可重试)。**不许静默**。
  Future<void> rate(
    String msgId,
    BotTurnRating rating, {
    String reason = '',
  }) async {
    final current = state.value;
    final turn = current?.turnFor(msgId);
    if (current == null || turn == null || current.busy) return;
    state = AsyncData(current.copyWith(busyMsgId: msgId, busyRating: rating));
    try {
      final stored = await ref
          .read(botRepositoryProvider)
          .postFeedback(turnId: turn.turnId, rating: rating, reason: reason);
      final latest = state.value ?? current;
      state = AsyncData(
        latest.copyWith(
          turns: {...latest.turns, msgId: turn.withRating(stored)},
          clearBusy: true,
        ),
      );
    } on ApiException {
      final latest = state.value ?? current;
      state = AsyncData(latest.copyWith(clearBusy: true));
      rethrow;
    }
  }
}

/// 某个会话的可评价轮次映射(按 peerId 分片)。
///
/// **autoDispose + family**:离开聊天页、切换 peer 都自然丢掉,上一段对话的映射不会
/// 带到下一段(换绑同理 —— 新 bot 是另一个 `u{id}`,是另一个 family key)。
final botTurnsProvider = AsyncNotifierProvider.autoDispose
    .family<BotTurnsController, BotTurnsState, String>(BotTurnsController.new);
