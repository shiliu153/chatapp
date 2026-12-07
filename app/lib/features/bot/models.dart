// 感情 bot 的 App 侧模型;字段与 `docs/api/bot.md` 的响应一一对应(只取 UI 用得到的)。
//
// 门禁提醒:`scripts/check_app_models.py` 会扫本文件里所有 `json` 下标取值的键,断言它们
// 都能在 `docs/api/openapi.yml` 找到 —— 后端改名后这里会静默变空值,只有门禁拦得住。

/// 发现页卡片:今天推荐的那个人(未绑定时后端给 `preview`)。
class BotPreview {
  const BotPreview({
    required this.personaSlug,
    required this.name,
    required this.gender,
    required this.age,
    required this.city,
    required this.occupation,
    required this.avatarUrl,
    required this.tagline,
    required this.online,
  });

  factory BotPreview.fromJson(Map<String, dynamic> json) => BotPreview(
    personaSlug: (json['persona_slug'] ?? '') as String,
    name: (json['name'] ?? '') as String,
    gender: (json['gender'] ?? '') as String,
    age: (json['age'] ?? 0) as int,
    city: (json['city'] ?? '') as String,
    occupation: (json['occupation'] ?? '') as String,
    avatarUrl: (json['avatar_url'] ?? '') as String,
    tagline: (json['tagline'] ?? '') as String,
    online: json['online'] != false,
  );

  /// 原型代号,`POST /bots/bind` 时要原样带回。
  final String personaSlug;
  final String name;
  final String gender;
  final int age;
  final String city;
  final String occupation;

  /// 头像地址;可能为空,调用方回落到「首字 + 柔色底」。
  final String avatarUrl;

  /// 一句话简介(卡片第二行,1 行 ellipsis)。
  final String tagline;

  /// 模型可用即 true(与心跳无关,见 `docs/api/bot.md` §5)。
  final bool online;
}

/// 已绑定的那个实例(后端刻意不含任何 bot 标识,对外按真人展示)。
class BotInstance {
  const BotInstance({
    required this.userId,
    required this.name,
    required this.city,
    required this.occupation,
    required this.avatarUrl,
    required this.sessionId,
  });

  factory BotInstance.fromJson(Map<String, dynamic> json) => BotInstance(
    userId: (json['user_id'] ?? 0) as int,
    name: (json['name'] ?? '') as String,
    city: (json['city'] ?? '') as String,
    occupation: (json['occupation'] ?? '') as String,
    avatarUrl: (json['avatar_url'] ?? '') as String,
    sessionId: json['session_id'] as int?,
  );

  /// bot 的账号 id,同时是 IM 会话对端(`/chat/u{userId}`)。
  final int userId;
  final String name;
  final String city;
  final String occupation;
  final String avatarUrl;

  /// 当前会话 id;没有会话时为 `null`。
  final int? sessionId;

  /// IM 对端 id 口径:`u{userId}`(与 `accounts/models.py::im_user_id` 一致)。
  String get peerId => 'u$userId';
}

/// `GET /bots/recommended` 的响应:未绑定给 `preview`,已绑定给 `instance`。
class BotRecommendation {
  const BotRecommendation({required this.bound, this.preview, this.instance});

  factory BotRecommendation.fromJson(Map<String, dynamic> json) =>
      BotRecommendation(
        bound: json['bound'] == true,
        preview: json['preview'] is Map<String, dynamic>
            ? BotPreview.fromJson(json['preview'] as Map<String, dynamic>)
            : null,
        instance: json['instance'] is Map<String, dynamic>
            ? BotInstance.fromJson(json['instance'] as Map<String, dynamic>)
            : null,
      );

  /// 是否已绑定。
  final bool bound;

  /// 未绑定时的推荐卡;已绑定时为 `null`。
  final BotPreview? preview;

  /// 已绑定时的当前实例;未绑定时为 `null`。
  final BotInstance? instance;
}

/// `GET /bots/status` 的响应(绑定态才有;没绑定是 403 + `40304`)。
class BotStatus {
  const BotStatus({
    required this.bound,
    required this.online,
    required this.replyPending,
    required this.sessionId,
  });

  factory BotStatus.fromJson(Map<String, dynamic> json) => BotStatus(
    bound: json['bound'] == true,
    online: json['online'] != false,
    replyPending: json['reply_pending'] == true,
    sessionId: json['session_id'] as int?,
  );

  final bool bound;

  /// 模型可用即在线。
  final bool online;

  /// 是否正在生成回复(聊天页「对方正在输入…」的另一条来源)。
  final bool replyPending;
  final int? sessionId;
}

/// 一条长期记忆(设计稿 §6.6 的用户可见字段)。
class BotMemory {
  const BotMemory({
    required this.id,
    required this.kind,
    required this.content,
    required this.salience,
    required this.pinned,
    required this.createdAt,
  });

  factory BotMemory.fromJson(Map<String, dynamic> json) => BotMemory(
    // id 是 Qdrant 点 id(UUID 字符串):只原样回传,不要解析成数字
    id: (json['id'] ?? '') as String,
    kind: BotMemoryKind.fromSlug((json['kind'] ?? '') as String),
    content: (json['content'] ?? '') as String,
    salience: (json['salience'] ?? 0) as int,
    pinned: json['pinned'] == true,
    createdAt:
        DateTime.tryParse((json['created_at'] ?? '') as String)?.toLocal() ??
        DateTime.fromMillisecondsSinceEpoch(0),
  );

  /// 记忆 id(字符串,原样回传给删除接口)。
  final String id;
  final BotMemoryKind kind;
  final String content;

  /// 显著度 1–5(列表不展示,留给以后排序用)。
  final int salience;

  /// 用户明确要求「记住」的事(不参与裁剪)。
  final bool pinned;

  /// 写入时间。
  final DateTime createdAt;
}

/// 记忆类型六种(设计稿 §6.6);中文名只在 UI 层出现,接口里永远是英文 slug。
enum BotMemoryKind {
  /// 事实(「她叫林夏」)。
  fact('fact', '事实'),

  /// 偏好(「不喜欢香菜」)。
  preference('preference', '偏好'),

  /// 事件(「明天面试」)。
  event('event', '事件'),

  /// 关系(「养了一只猫」)。
  relation('relation', '关系'),

  /// 边界(「别问家里的事」)。
  boundary('boundary', '边界'),

  /// 目标(「在准备考研」)。
  goal('goal', '目标'),

  /// 后端加了新类型而 App 还没跟上:按「事实」展示,不丢行、不崩。
  unknown('unknown', '记忆');

  const BotMemoryKind(this.slug, this.label);

  /// 接口里的英文 slug。
  final String slug;

  /// 列表里展示的中文名。
  final String label;

  /// 按 slug 取枚举;不认识的一律 [unknown]。
  static BotMemoryKind fromSlug(String slug) =>
      values.firstWhere((kind) => kind.slug == slug, orElse: () => unknown);
}

/// `GET /bots/memories` 的一页(游标分页)。
class BotMemoryPage {
  const BotMemoryPage({required this.items, this.nextCursor});

  factory BotMemoryPage.fromJson(Map<String, dynamic> json) => BotMemoryPage(
    items: ((json['items'] ?? const []) as List<dynamic>)
        .map((item) => BotMemory.fromJson(item as Map<String, dynamic>))
        .toList(),
    nextCursor: json['next_cursor'] as String?,
  );

  final List<BotMemory> items;

  /// 下一页游标;`null` 表示没有更多了。
  final String? nextCursor;
}

/// `PATCH /bots/binding` 的响应:两个开关的当前状态。
class BotBindingState {
  const BotBindingState({
    required this.memoryEnabled,
    required this.proactiveEnabled,
  });

  factory BotBindingState.fromJson(Map<String, dynamic> json) =>
      BotBindingState(
        memoryEnabled: json['memory_enabled'] != false,
        proactiveEnabled: json['proactive_enabled'] != false,
      );

  /// 是否允许长期记忆(关掉后不再抽取、不再检索,已有记忆保留)。
  final bool memoryEnabled;

  /// 是否允许主动消息(本期 App 侧不展示)。
  final bool proactiveEnabled;
}

/// 评价两档:`up`(有用)/ `down`(没用),接口只认这两个值(`docs/api/bot.md` §5.1)。
///
/// 为什么做成枚举而不是 `String`:`rating` 在两个方向上都用(读回来的 `BotTurn.rating`、
/// 发出去的 `POST /bots/feedback`),拼错一个字母后端就回 `422` + `42201`;
/// 枚举把这件事提前到编译期。不认识的取值一律当「没评过」([fromSlug] 返回 `null`)——
/// 宁可显示未选中,也不要让一个脏值把两个钮同时点亮(与 Web 半边同口径)。
enum BotTurnRating {
  /// 有用。
  up('up'),

  /// 没用。
  down('down');

  const BotTurnRating(this.slug);

  /// 接口里的字面值(`up` / `down`)。
  final String slug;

  /// 按接口字面值取枚举;`null` / 不认识的一律回 `null`(= 没评过)。
  ///
  /// 参数说明:
  /// - [slug] 接口返回的 `rating`(可能为 `null`)。
  ///
  /// 返回参数:
  /// - 认识的字面值对应的枚举;其余一律 `null`。
  static BotTurnRating? fromSlug(String? slug) {
    for (final value in values) {
      if (value.slug == slug) return value;
    }
    return null;
  }
}

/// `GET /bots/turns` 的一条:bot 消息 → 轮次(`docs/api/bot.md` §6.1)。
///
/// **只有 id 与状态,没有消息内容**:原文已经在 IM 历史里,接口再给一份等于多开一条
/// 隐私出口。这里的唯一职责是「这条气泡对应哪一轮」。
class BotTurn {
  const BotTurn({
    required this.turnId,
    required this.botMsgId,
    required this.rating,
    required this.status,
  });

  factory BotTurn.fromJson(Map<String, dynamic> json) => BotTurn(
    turnId: (json['turn_id'] ?? 0) as int,
    botMsgId: (json['bot_msg_id'] ?? 0) as int,
    rating: BotTurnRating.fromSlug(json['rating'] as String?),
    status: (json['status'] ?? '') as String,
  );

  /// 轮次 id,原样传给 `POST /bots/feedback`。
  final int turnId;

  /// bot 那条 IM 消息的 id(数字形态)。
  final int botMsgId;

  /// 当前用户对这一轮的评价;没评过为 `null`。
  final BotTurnRating? rating;

  /// 轮次状态:`sent` / `skipped`(后端只回这两种,前端不再过滤)。
  final String status;

  /// 映射的键:`ChatMessage.msgId` 是 IM 消息 id 的**字符串**形态,这里同口径转一次。
  String get msgId => '$botMsgId';

  /// 换一条只改了 [rating] 的副本(后端是覆盖语义,提交成功后用它替换映射里的那一条)。
  ///
  /// 参数说明:
  /// - [next] 服务端落库后回来的评价。
  ///
  /// 返回参数:
  /// - 新的 [BotTurn](其余字段原样)。
  BotTurn withRating(BotTurnRating next) =>
      BotTurn(turnId: turnId, botMsgId: botMsgId, rating: next, status: status);
}

/// `GET /bots/turns` 的一页(游标分页)。
class BotTurnPage {
  const BotTurnPage({required this.items, this.nextCursor});

  factory BotTurnPage.fromJson(Map<String, dynamic> json) => BotTurnPage(
    items: ((json['items'] ?? const []) as List<dynamic>)
        .map((item) => BotTurn.fromJson(item as Map<String, dynamic>))
        .toList(),
    nextCursor: json['next_cursor'] as String?,
  );

  /// 可评价轮次(按创建时间倒序)。
  final List<BotTurn> items;

  /// 下一页游标;`null` 表示没有更多。
  ///
  /// 聊天页**只拉一页**:能评价的是最近几轮,更早的轮次拿不到 id 就不给入口 ——
  /// 这就是「绝不猜」的另一半(见 `docs/api/bot.md` §6.1)。
  final String? nextCursor;
}
