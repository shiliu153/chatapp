import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/api_client.dart';
import '../../core/providers.dart';
import 'models.dart';

/// 二维码互加好友的数据层(`docs/api/users.md` §2.15 + `docs/api/discovery.md` §3.12–§3.17)。
///
/// 七个接口都在这里,页面不直接碰 [ApiClient]:错误统一由它翻成 [ApiException]
/// (`core/api_client.dart`),页面只管展示 `message`。
class FriendsRepository {
  /// 构造仓储。
  ///
  /// 参数说明:
  /// - [_api]:业务请求通道。
  FriendsRepository(this._api);

  final ApiClient _api;

  /// 拉一张新的邀请二维码(`GET /users/me/qr`)。
  ///
  /// 服务端每次调用都签一张新的,所以「刷新」「到期自动重拉」都只是再调一次;
  /// 限流 60 次/小时,页面不要做成高频轮询(倒计时到 0 才拉)。
  ///
  /// 返回参数:邀请码(`payload` / `expiresAt` / `ttl`)。
  Future<QrInvite> myQr() async =>
      QrInvite.fromJson(await _api.get('/users/me/qr') as Map<String, dynamic>);

  /// 解析扫到的二维码(`POST /friends/qr/resolve`),不写库、可反复调用。
  ///
  /// 参数说明:
  /// - [payload]:二维码内容,原样回传(不要自行解析)。
  ///
  /// 返回参数:对方摘要 + 当前关系。
  ///
  /// Throws:
  ///   [ApiException]:`40007` 邀请码无效 / 过期 / 签名不对(提示对方刷新二维码);
  ///   `404` 对方账号已注销。
  Future<QrTarget> resolveQr(String payload) async => QrTarget.fromJson(
      await _api.post('/friends/qr/resolve', data: {'payload': payload})
          as Map<String, dynamic>);

  /// 用对方的邀请码发起好友申请(`POST /friends/requests`)。
  ///
  /// 参数说明:
  /// - [payload]:对方的二维码内容。
  /// - [message]:附言(≤100 字,可空;含违规词后端回 `422` + `42201`)。
  ///
  /// 返回参数:新建的申请(`status` 恒为 `pending`)。
  ///
  /// Throws:
  ///   [ApiException]:`40903` 这一对现在不能加;`42905` 当日额度用尽;
  ///   `42906` 被拒冷却中(两个 429 都带 `retryAfter`)。
  Future<FriendRequest> createRequest(String payload, {String? message}) async {
    final trimmed = message?.trim() ?? '';
    return FriendRequest.fromJson(await _api.post('/friends/requests', data: {
      'payload': payload,
      // 空附言不必占一个字段:契约里它是可选的。
      if (trimmed.isNotEmpty) 'message': trimmed,
    }) as Map<String, dynamic>);
  }

  /// 拉收件箱 / 发件箱(`GET /friends/requests`)。
  ///
  /// 参数说明:
  /// - [direction]:`in`=收到的(别人申请我)/ `out`=我发出的。
  /// - [status]:`pending`=只看待处理 / `all`=含历史。
  /// - [limit]:每页条数(上限 100)。
  /// - [before]:游标,首页不传。
  ///
  /// 返回参数:一页申请。
  Future<FriendRequestPage> requests({
    required String direction,
    String status = 'pending',
    int limit = 20,
    String? before,
  }) async =>
      FriendRequestPage.fromJson(await _api.get('/friends/requests', query: {
        'direction': direction,
        'status': status,
        'limit': limit,
        if (before != null) 'before': before,
      }) as Map<String, dynamic>);

  /// 同意一条待处理申请(`POST /friends/requests/{id}/accept`)。
  ///
  /// 同意即建立配对:双方各收到一条系统灰条与站内通知,之后可以直接聊天。
  ///
  /// 参数说明:
  /// - [id]:申请 ID。
  ///
  /// 返回参数:状态已变为 `accepted` 的申请(拿 `from_user.user_id` 去跳聊天页)。
  Future<FriendRequest> accept(int id) async => FriendRequest.fromJson(
      await _api.post('/friends/requests/$id/accept') as Map<String, dynamic>);

  /// 拒绝一条待处理申请(`POST /friends/requests/{id}/reject`,204)。
  ///
  /// 参数说明:
  /// - [id]:申请 ID。
  Future<void> reject(int id) async {
    await _api.post('/friends/requests/$id/reject');
  }

  /// 撤回自己发出的待处理申请(`POST /friends/requests/{id}/cancel`,204)。
  ///
  /// 参数说明:
  /// - [id]:申请 ID。
  Future<void> cancel(int id) async {
    await _api.post('/friends/requests/$id/cancel');
  }
}

/// 好友相关仓储的单例 provider。
final friendsRepositoryProvider =
    Provider<FriendsRepository>((ref) => FriendsRepository(ref.watch(apiClientProvider)));
