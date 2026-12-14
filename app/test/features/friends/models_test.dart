import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/features/friends/models.dart';

/// 好友模型的纯逻辑用例:关系枚举、邀请码过期时间、列表分页。
///
/// 这些字段都是**手写 fromJson**(App 不生成模型代码),后端改名不会崩、只会静默变空值
/// —— 所以逐字段断言一遍,配合 `scripts/check_app_models.py` 的契约比对。
void main() {
  test('relation 五种取值都能解析,未知取值退化成 unknown', () {
    expect(FriendRelation.parse('none'), FriendRelation.none);
    expect(FriendRelation.parse('pending_out'), FriendRelation.pendingOut);
    expect(FriendRelation.parse('pending_in'), FriendRelation.pendingIn);
    expect(FriendRelation.parse('matched'), FriendRelation.matched);
    expect(FriendRelation.parse('self'), FriendRelation.self);
    // 契约外的取值 + null 都不许崩
    expect(FriendRelation.parse('brand_new'), FriendRelation.unknown);
    expect(FriendRelation.parse(null), FriendRelation.unknown);
  });

  test('只有 none 能发申请', () {
    expect(FriendRelation.none.canRequest, isTrue);
    for (final relation in [
      FriendRelation.pendingOut,
      FriendRelation.pendingIn,
      FriendRelation.matched,
      FriendRelation.self,
      FriendRelation.unknown,
    ]) {
      expect(relation.canRequest, isFalse, reason: '$relation 不该能发申请');
    }
  });

  test('QrInvite 把 expires_at(Unix 秒)换算成本地时间', () {
    final invite = QrInvite.fromJson({
      'payload': 'chatapp://add/u/8?e=1765000000&k=9f2c',
      'expires_at': 1765000600,
      'ttl': 600,
    });
    expect(invite.payload, 'chatapp://add/u/8?e=1765000000&k=9f2c');
    expect(invite.ttl, const Duration(seconds: 600));
    expect(invite.expiresAt.millisecondsSinceEpoch, 1765000600 * 1000);
  });

  test('QrInvite 缺 expires_at 时按 ttl 兜底,不崩', () {
    final before = DateTime.now();
    final invite = QrInvite.fromJson({'payload': 'p', 'ttl': 60});
    expect(invite.ttl, const Duration(seconds: 60));
    expect(invite.expiresAt.isAfter(before), isTrue);
  });

  test('QrTarget 解析对方摘要与关系', () {
    final target = QrTarget.fromJson({
      'user_id': 8,
      'nickname': 'Bob',
      'avatar_url': 'http://test/media/a.png',
      'relation': 'pending_in',
    });
    expect(target.userId, 8);
    expect(target.nickname, 'Bob');
    expect(target.avatarUrl, 'http://test/media/a.png');
    expect(target.relation, FriendRelation.pendingIn);
  });

  test('FriendRequest 解析状态 / 附言 / 双方摘要', () {
    final request = FriendRequest.fromJson({
      'id': 12,
      'status': 'pending',
      'message': '你好',
      'created_at': '2026-12-14T03:20:11.482193Z',
      'from_user': {'user_id': 21, 'nickname': '可欣21', 'avatar_url': null},
      'to_user': {'user_id': 8, 'nickname': 'Bob', 'avatar_url': 'http://test/b.png'},
    });
    expect(request.id, 12);
    expect(request.isPending, isTrue);
    expect(request.statusLabel, '待处理');
    expect(request.message, '你好');
    expect(request.createdAt?.toUtc().year, 2026);
    expect(request.fromUser.userId, 21);
    expect(request.toUser.avatarUrl, 'http://test/b.png');
  });

  test('FriendRequest 空附言 / 坏时间不崩', () {
    final request = FriendRequest.fromJson({
      'id': 1,
      'status': 'accepted',
      'created_at': '不是时间',
    });
    expect(request.message, '');
    expect(request.createdAt, isNull);
    expect(request.isPending, isFalse);
    expect(request.statusLabel, '已同意');
    // 摘要缺失时退化成空对象,页面按空串渲染
    expect(request.fromUser.nickname, '');
  });

  test('FriendRequestList 解析游标分页三件套', () {
    final page = FriendRequestList.fromJson({
      'count': 1,
      'next_cursor': 'cursor-2',
      'has_more': true,
      'results': [
        {
          'id': 12,
          'status': 'pending',
          'message': '',
          'created_at': '2026-12-14T03:20:11.482193Z',
          'from_user': {'user_id': 21, 'nickname': '可欣21', 'avatar_url': null},
          'to_user': {'user_id': 8, 'nickname': 'Bob', 'avatar_url': null},
        },
      ],
    });
    expect(page.count, 1);
    expect(page.hasMore, isTrue);
    expect(page.nextCursor, 'cursor-2');
    expect(page.items.single.id, 12);
  });
}
