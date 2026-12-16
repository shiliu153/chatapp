// 二维码互加好友的模型;字段与后端 `docs/api/users.md` §2.15 与
// `docs/api/discovery.md` §3.12–§3.17 一一对应。

/// 我和「扫到的这个人」当前的关系(`POST /friends/qr/resolve` 的 `relation`)。
///
/// 契约只列了五种;这里多一个 [unknown] 是**防御**而不是新语义:后端将来加一种关系
/// 时,客户端要退化成「不知道怎么处理」而不是崩在 `switch` 上。
enum FriendRelation {
  /// 还不认识,可以发申请。
  none,

  /// 我已经申请过对方,等对方同意。
  pendingOut,

  /// 对方申请过我,该去收件箱处理。
  pendingIn,

  /// 已经是好友。
  matched,

  /// 扫的是自己的码。
  self,

  /// 契约里没有的取值。
  unknown;

  /// 把接口里的字符串翻成枚举。
  ///
  /// 参数说明:
  /// - [raw]:`relation` 字段原值。
  ///
  /// 返回参数:枚举值;`null` / 未知取值一律 [unknown]。
  static FriendRelation parse(String? raw) => switch (raw) {
        'none' => FriendRelation.none,
        'pending_out' => FriendRelation.pendingOut,
        'pending_in' => FriendRelation.pendingIn,
        'matched' => FriendRelation.matched,
        'self' => FriendRelation.self,
        _ => FriendRelation.unknown,
      };

  /// 是否还能发好友申请(只有 [none] 能发)。
  bool get canRequest => this == FriendRelation.none;
}

/// 我的邀请二维码(`GET /users/me/qr`)。
///
/// 服务端只给字符串,**图片由 App 本地渲染**(`QrImageView`)—— 后端不引图片依赖。
class QrInvite {
  const QrInvite({required this.payload, required this.expiresAt, required this.ttl});

  /// 解析响应体。
  ///
  /// 参数说明:
  /// - [json]:`{payload, expires_at, ttl}`。
  ///
  /// 返回参数:邀请码对象;`expires_at` 缺失时按「现在 + ttl」兜底(页面照样能跑,
  /// 只是倒计时的起点由本地估)。
  factory QrInvite.fromJson(Map<String, dynamic> json) {
    final ttl = (json['ttl'] as num?)?.toInt() ?? 600;
    final expiresAtSeconds = (json['expires_at'] as num?)?.toInt();
    return QrInvite(
      payload: (json['payload'] ?? '') as String,
      expiresAt: expiresAtSeconds == null
          ? DateTime.now().add(Duration(seconds: ttl))
          : DateTime.fromMillisecondsSinceEpoch(expiresAtSeconds * 1000),
      ttl: Duration(seconds: ttl),
    );
  }

  /// 二维码内容(`chatapp://add/u/<user_id>?e=…&k=…`),原样编码,不要解析或截断。
  final String payload;

  /// 过期时间(服务端给的 Unix 秒换算成本地时间)。
  final DateTime expiresAt;

  /// 有效期(服务端配置,默认 600 秒)。
  final Duration ttl;
}

/// 扫到的二维码指向的人 + 我们现在的关系(`POST /friends/qr/resolve`)。
class QrTarget {
  const QrTarget({
    required this.userId,
    required this.nickname,
    required this.avatarUrl,
    required this.relation,
  });

  /// 解析响应体。
  ///
  /// 参数说明:
  /// - [json]:`{user_id, nickname, avatar_url, relation}`。
  ///
  /// 返回参数:解析结果。
  factory QrTarget.fromJson(Map<String, dynamic> json) => QrTarget(
        userId: (json['user_id'] as num?)?.toInt() ?? 0,
        nickname: (json['nickname'] ?? '') as String,
        avatarUrl: json['avatar_url'] as String?,
        relation: FriendRelation.parse(json['relation'] as String?),
      );

  /// 对方账号 ID。
  final int userId;

  /// 对方昵称。
  final String nickname;

  /// 对方头像(第一张已过审照片);无照片为 `null`。
  final String? avatarUrl;

  /// 当前关系。
  final FriendRelation relation;
}

/// 申请 / 被申请人的摘要(列表与详情共用同一份口径)。
class FriendUserBrief {
  const FriendUserBrief({required this.userId, required this.nickname, required this.avatarUrl});

  /// 解析摘要对象。
  ///
  /// 参数说明:
  /// - [json]:`{user_id, nickname, avatar_url}`。
  ///
  /// 返回参数:摘要。
  factory FriendUserBrief.fromJson(Map<String, dynamic> json) => FriendUserBrief(
        userId: (json['user_id'] as num?)?.toInt() ?? 0,
        nickname: (json['nickname'] ?? '') as String,
        avatarUrl: json['avatar_url'] as String?,
      );

  /// 账号 ID。
  final int userId;

  /// 昵称。
  final String nickname;

  /// 头像 URL;无照片为 `null`。
  final String? avatarUrl;
}

/// 一条好友申请(`FriendRequest` 的对外形态)。
class FriendRequest {
  const FriendRequest({
    required this.id,
    required this.status,
    required this.message,
    required this.createdAt,
    required this.fromUser,
    required this.toUser,
  });

  /// 解析响应体。
  ///
  /// 参数说明:
  /// - [json]:`{id, status, message, created_at, from_user, to_user}`。
  ///
  /// 返回参数:解析结果。
  factory FriendRequest.fromJson(Map<String, dynamic> json) => FriendRequest(
        id: (json['id'] as num?)?.toInt() ?? 0,
        status: (json['status'] ?? 'pending') as String,
        message: (json['message'] ?? '') as String,
        createdAt: DateTime.tryParse((json['created_at'] ?? '') as String),
        fromUser: FriendUserBrief.fromJson(
            (json['from_user'] as Map<String, dynamic>?) ?? const <String, dynamic>{}),
        toUser: FriendUserBrief.fromJson(
            (json['to_user'] as Map<String, dynamic>?) ?? const <String, dynamic>{}),
      );

  /// 申请 ID(同意 / 拒绝 / 撤回都用它)。
  final int id;

  /// `pending` / `accepted` / `rejected` / `cancelled`。
  final String status;

  /// 申请附言(可能为空串)。
  final String message;

  /// 申请时间;解析不了时为 `null`(列表里就不显示时间)。
  final DateTime? createdAt;

  /// 申请人。
  final FriendUserBrief fromUser;

  /// 被申请人。
  final FriendUserBrief toUser;

  /// 是否还等着处理。
  bool get isPending => status == 'pending';

  /// 状态的中文口径(收件箱里展示历史记录时用)。
  String get statusLabel => switch (status) {
        'pending' => '待处理',
        'accepted' => '已同意',
        'rejected' => '已拒绝',
        'cancelled' => '已撤回',
        _ => status,
      };
}

/// 好友申请列表的一页(`GET /friends/requests`,游标分页)。
///
/// 名字刻意不叫 `FriendRequestPage`:那是「发送好友申请」页的 widget 名(`friend_request_page.dart`)。
class FriendRequestList {
  const FriendRequestList({
    required this.items,
    required this.count,
    required this.hasMore,
    this.nextCursor,
  });

  /// 解析一页响应。
  ///
  /// 参数说明:
  /// - [json]:`{count, next_cursor, has_more, results}`。
  ///
  /// 返回参数:解析结果。
  factory FriendRequestList.fromJson(Map<String, dynamic> json) {
    final results = (json['results'] as List<dynamic>? ?? const [])
        .map((item) => FriendRequest.fromJson(item as Map<String, dynamic>))
        .toList();
    return FriendRequestList(
      items: results,
      count: (json['count'] as num?)?.toInt() ?? results.length,
      hasMore: json['has_more'] == true,
      nextCursor: json['next_cursor'] as String?,
    );
  }

  /// 这一页的申请。
  final List<FriendRequest> items;

  /// 总条数(服务端给的 `count`)。
  final int count;

  /// 还有下一页。
  final bool hasMore;

  /// 下一页游标。
  final String? nextCursor;
}
