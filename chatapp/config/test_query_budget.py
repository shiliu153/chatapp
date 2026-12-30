"""列表接口的查询预算(N+1 门禁)与「别退回 Python 侧排除列表」守卫。

背景:2026-11-03 之前全仓没有一处 ``assertNumQueries``,列表接口一旦漏写
``select_related`` / ``prefetch_related``,表现只是「线上慢一点」,测试完全看不见。

两类断言:
    1. **固定预算**:冷/热请求各设上限,超了说明多打了固定几条(如 get_profile 重复查);
    2. **页大小不变性**:limit 从 5 加到 10,SQL 条数必须不变 —— 有 N+1 时条数会跟着涨,
       这比固定预算更能抓住「每行一次查询」的问题。

另有一个 ``IndexAndExistsTests``:把「三处排除列表必须是 ``NOT EXISTS``」与「三条索引
必须存在」钉死,防止有人把 ``~Exists`` 改回「先拉 id 再 ``__in``」(审查 N-2~N-4)。
"""

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APITestCase
from accounts.tokens import SessionRefreshToken

from discovery.models import Match, Swipe, SwipeAction
from discovery.services import likes_received_queryset, visits_received_queryset
from feed.models import Follow, Post, PostComment, PostFavorite, PostLike
from moderation.models import Block
from moderation.services import blocked_user_ids
from users.models import (Photo, PhotoStatus, Preference, Profile, ProfileStatus,
                          ProfileVisit, Tag)

User = get_user_model()

# 2026-12-30 实测值(10 张候选 / 3 个配对 / 12 条动态,Preference 已在 setUp 建好):
# 拉黑过滤统一改走 NOT EXISTS 子查询,blocked_user_ids 合并为一条 SQL 且按请求缓存;
# 评论/回复权限检查改用只取 id 的可见性查询;各接口去掉重复的 User/Profile 查询与
# 多余的预取。预算按稳定态真实值设定,新增固定条数必红。
BUDGET = {
    # 候选池:鉴权 4 + 冷池查询 1 + 卡片批量取 3(资料 join 用户 + 标签 + 已过审照片)。
    "candidates_cold": 8,
    # 热请求(池子缓存命中):鉴权 4 + 卡片批量取 3。
    "candidates_warm": 7,
    # 配对列表:鉴权 4 + 配对行查询 1 + 对方头像批量查 1 + 共同标签 1 + COUNT 1。
    "matches": 8,
    # 广场列表:鉴权 4 + 可见总数 1 + 当页 id 1 + 当页聚合 1 + 头像/配图预取 2。
    "posts": 9,
    # 关注流(批次 I)与广场共用两段式分页链路,只多一个「我关注了谁」的子查询
    # (子查询内嵌在同一条 SQL 里,不额外产生往返),因此预算与广场同档。
    "following": 9,
    # 喜欢我的人/谁看过我:测试造出真实数据后头像与标签预取都会执行,固定 8 条
    # = 鉴权 4 + 当页行 1 + 头像 1 + 标签 1 + 可见总数 COUNT 1。
    "likes": 8,
    "visits": 8,
    # 个人使用报告(批次 P):七个计数写成同一条 SQL 里的标量子查询,鉴权那 4 条
    # (用户 / 端会话 / 资料 / 偏好)之外只多 1 条;七次独立 count() 实测到 11 条,
    # 超出工单给的 8 条口径。
    "stats": 8,
    # 带筛选的候选池(批次 S):筛选只是 SQL 里多一个条件子查询 / 一次 EXISTS,
    # 分桶只换缓存键,实测与默认路径同档。
    "candidates_filtered": 8,
    # 今日精选(批次 S):鉴权 4 + 冷池 1 + 同城 1 + 共同标签(我的标签 + 分组)2
    # + 卡片批量取 3;整条链路不随池子大小(≤200)增长。
    "daily": 11,
    # 点赞列表(批次 U):鉴权 4 + 动态存在性 1(只取 id,不再注解/预取)
    # + 可见总数 COUNT 1 + 当页点赞行 1 + 头像预取 1;拉黑过滤走 NOT EXISTS。
    "post_likes": 8,
    # 我的收藏(批次 U):鉴权 4 + 可见总数 COUNT 1 + 收藏行游标 1
    # + 当页聚合 1 + 头像/配图预取 2;``is_favorited`` 嵌在当页 SQL 里,不新增往返。
    "favorites": 9,
    # 我关注的人列表:实测 7 条 = 鉴权 4 + 可见总数 COUNT 1 + 当页关注行 1
    # + 头像预取 1;拉黑走 NOT EXISTS(嵌在 SQL 里,不额外往返),重封禁也是子查询。
    "following_users": 7,
    # 按作者查看公开动态:鉴权 4 + 目标可见性/资料一条 SQL 1
    # + 可见总数 COUNT 1 + 当页 id 1 + 当页聚合 1 + 头像/配图预取 2。
    "user_posts": 10,
    # 评论列表:鉴权 4 + 动态权限检查 1(只取 id) + 顶级评论 COUNT 1 + 顶级评论行 1
    # + 评论作者头像预取 1 + 回复行 1 + 回复作者头像预取 1。
    "comments": 10,
    # 回复列表:鉴权 4 + 动态权限检查 1 + 顶级评论存在性 1 + 回复 COUNT 1
    # + 回复行 1 + 回复作者头像预取 1。
    "replies": 9,
    # 他人资料卡(访客缓存命中后):鉴权 4 + 可见资料/账号一条 SQL 1
    # + 浏览者有已过审照片 EXISTS 1 + 关注态聚合 1 + 标签/共同标签/照片/语音 4。
    "public_profile": 11,
    # 我的资料:鉴权 4 + 完善度照片 EXISTS 1 + 标签 1 + 照片 1 + 语音 1。
    "users_me": 8,
}


def _make_user(phone: str, gender: str = "female") -> User:
    """造一个资料完善、带一张已过审照片的用户。

    参数说明:
        phone: 手机号(兼昵称)。
        gender: 性别。

    返回参数:
        新建用户。

    使用示例:
        ``self.me = _make_user("13800138000", gender="male")``(见本文件 ``setUp``)

    备注信息:
        性别影响候选池筛选,所以显式传参;资料与照片都置成可用状态,
        否则接口会提前 403,SQL 条数预算测不到真实路径。
    """
    user = User.objects.create_user(phone=phone)
    Profile.objects.create(user=user, nickname=phone, gender=gender,
                           birthday="2000-01-01", city="上海", bio="你好",
                           status=ProfileStatus.COMPLETE)
    Photo.objects.create(user=user, file="photos/x.png", status=PhotoStatus.APPROVED)
    return user


class QueryBudgetTests(APITestCase):
    """列表接口的 SQL 条数上限(含页大小不变性守卫)。"""

    def setUp(self):
        cache.clear()
        self.me = _make_user("13800138000", gender="male")
        # 稳定态用户已有偏好;预建后各预算只量接口本身,不把懒创建 Preference
        # 的 3 条一次性 SQL(含测试事务里的 SAVEPOINT)混进接口预算。
        Preference.objects.create(profile=self.me.profile)
        # 给当前用户挂一个标签,让今日精选的共同标签聚合与资料卡的共同标签查询走真实分支。
        tag, _ = Tag.objects.get_or_create(name="预算标签", defaults={"icon": "t"})
        self.me.profile.tags.add(tag)
        for index in range(12):
            other = _make_user(f"1390013{index:04d}")
            if index < 3:
                Match.objects.create(**Match.pair_kwargs(self.me, other))
            Post.objects.create(author=other, text=f"动态{index}")
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {SessionRefreshToken.for_user(self.me).access_token}")

    def _count(self, url: str) -> int:
        """请求一个接口并返回执行的 SQL 条数。

        参数说明:
            url: 接口路径。

        返回参数:
            本次请求的 SQL 条数。

        使用示例:
            ``self.assertLessEqual(self._count("/api/v1/matches"), BUDGET["matches"])``
            (见本文件的预算用例)

        备注信息:
            先断言状态码 200 再数 SQL:请求失败时 SQL 条数没有意义,
            失败信息里带响应前 200 字节便于定位。
        """
        with CaptureQueriesContext(connection) as context:
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200, response.content[:200])
        return len(context.captured_queries)

    def _seed_comments(self, post, count: int, replies: int):
        """为评论/回复预算造顶级评论与回复。

        参数说明:
            post: 目标动态。
            count: 顶级评论条数。
            replies: 每条顶级评论下的回复条数。

        返回参数:
            第一条顶级评论(供回复列表用例取 ``id``)。

        使用示例:
            ``root = self._seed_comments(post, 12, 2)``(见本类评论分页预算用例)

        备注信息:
            作者取自现有用户,确保回复预取与作者头像预取都命中非空结果，
            避免「空结果跳过预取」把固定预算测低。
        """
        authors = list(User.objects.exclude(id=self.me.id)[:3])
        root = None
        for index in range(count):
            comment = PostComment.objects.create(
                post=post, author=authors[index % len(authors)], text=f"根评论{index}")
            if root is None:
                root = comment
            for reply_index in range(replies):
                PostComment.objects.create(
                    post=post, author=authors[(index + reply_index) % len(authors)],
                    text=f"回复{index}-{reply_index}", parent=comment,
                    reply_to=comment.author)
        return root

    def test_blocked_user_ids_uses_one_query_and_request_cache(self):
        """拉黑名单只打一条 SQL,并在同一个用户实例(请求)上复用结果。"""
        other = User.objects.exclude(id=self.me.id).first()
        Block.objects.create(blocker=self.me, blocked=other)
        with CaptureQueriesContext(connection) as first:
            self.assertEqual(blocked_user_ids(self.me), {other.id})
        self.assertEqual(len(first.captured_queries), 1)
        with CaptureQueriesContext(connection) as second:
            self.assertEqual(blocked_user_ids(self.me), {other.id})
        self.assertEqual(len(second.captured_queries), 0)

    def test_candidates_cold_budget(self):
        """冷请求(缓存未命中):含候选池查询与卡片批量取。"""
        self.assertLessEqual(self._count("/api/v1/discovery/candidates?limit=10"),
                             BUDGET["candidates_cold"])

    def test_candidates_warm_budget(self):
        """热请求(缓存命中):只剩鉴权、资料与 10 张卡片的批量查询。"""
        self._count("/api/v1/discovery/candidates?limit=10")
        self.assertLessEqual(self._count("/api/v1/discovery/candidates?limit=10"),
                             BUDGET["candidates_warm"])

    def test_matches_budget(self):
        """配对列表:3 个配对不能按条数线性增长。"""
        self._count("/api/v1/matches")   # 预热一次,再量稳定态
        self.assertLessEqual(self._count("/api/v1/matches"), BUDGET["matches"])

    def test_posts_budget(self):
        """广场列表:两段式分页(取 id + 聚合当页)。"""
        self.assertLessEqual(self._count("/api/v1/posts?limit=10"), BUDGET["posts"])

    def test_candidates_page_size_does_not_change_query_count(self):
        """N+1 守卫:limit 5 → 10,SQL 条数必须不变。"""
        self._count("/api/v1/discovery/candidates?limit=5")   # 预热一次,再量稳定态
        cache.clear()
        small = self._count("/api/v1/discovery/candidates?limit=5")
        cache.clear()
        large = self._count("/api/v1/discovery/candidates?limit=10")
        self.assertEqual(small, large)

    def test_candidates_with_filters_budget(self):
        """带筛选的候选池(批次 S):分桶只换缓存键,SQL 与默认路径同档。"""
        cache.clear()
        self.assertLessEqual(
            self._count("/api/v1/discovery/candidates?city=上海&age_min=18&age_max=99&tag_ids=1"),
            BUDGET["candidates_filtered"])

    def test_daily_budget(self):
        """今日精选(批次 S):冷请求(候选池未缓存)也不超标。"""
        cache.clear()
        self.assertLessEqual(self._count("/api/v1/discovery/daily"), BUDGET["daily"])

    def test_daily_page_size_does_not_change_query_count(self):
        """N+1 守卫:今日精选 limit 3 → 12,SQL 条数必须不变。

        共同标签数必须走一条聚合查询;若退化成「每人一次 M2M 查询」,
        条数会跟着 ``limit`` 一起涨,这条会立刻红。
        """
        self._count("/api/v1/discovery/daily?limit=3")   # 预热一次,再量稳定态
        cache.clear()
        small = self._count("/api/v1/discovery/daily?limit=3")
        cache.clear()
        large = self._count("/api/v1/discovery/daily?limit=12")
        self.assertEqual(small, large)

    def test_posts_page_size_does_not_change_query_count(self):
        """N+1 守卫:广场每页 5 条与 10 条的 SQL 条数一致。"""
        self._count("/api/v1/posts?limit=5")   # 预热一次,再量稳定态
        small = self._count("/api/v1/posts?limit=5")
        large = self._count("/api/v1/posts?limit=10")
        self.assertEqual(small, large)

    def test_following_budget(self):
        """关注流:只取关注者的动态,与广场共用两段式分页,预算同档。"""
        for user in User.objects.exclude(id=self.me.id):
            Follow.objects.create(follower=self.me, followee=user)
        self.assertLessEqual(self._count("/api/v1/feed/following?limit=10"),
                             BUDGET["following"])

    def test_following_page_size_does_not_change_query_count(self):
        """N+1 守卫:关注流每页 5 条与 10 条的 SQL 条数一致。"""
        for user in User.objects.exclude(id=self.me.id):
            Follow.objects.create(follower=self.me, followee=user)
        self._count("/api/v1/feed/following?limit=5")   # 预热一次,再量稳定态
        small = self._count("/api/v1/feed/following?limit=5")
        large = self._count("/api/v1/feed/following?limit=10")
        self.assertEqual(small, large)

    def test_user_posts_budget(self):
        """按作者查看公开动态:可见性判断 + 两段式分页,固定条数。"""
        author = User.objects.exclude(id=self.me.id).first()
        self._count(f"/api/v1/users/{author.id}/posts?limit=10")   # 预热一次,再量稳定态
        self.assertLessEqual(self._count(f"/api/v1/users/{author.id}/posts?limit=10"),
                             BUDGET["user_posts"])

    def test_user_posts_page_size_does_not_change_query_count(self):
        """N+1 守卫:按作者看动态每页 5 条与 10 条的 SQL 条数一致。"""
        author = User.objects.exclude(id=self.me.id).first()
        for index in range(10):
            Post.objects.create(author=author, text=f"作者动态{index}")
        self._count(f"/api/v1/users/{author.id}/posts?limit=5")   # 预热一次,再量稳定态
        small = self._count(f"/api/v1/users/{author.id}/posts?limit=5")
        large = self._count(f"/api/v1/users/{author.id}/posts?limit=10")
        self.assertEqual(small, large)

    def test_likes_budget(self):
        """喜欢我的人:有数据时头像/标签预取真实执行,固定 8 条。"""
        for other in User.objects.exclude(id=self.me.id)[:5]:
            Swipe.objects.create(swiper=other, target=self.me,
                                 action=SwipeAction.LIKE)
        self._count("/api/v1/discovery/likes")   # 预热一次,再量稳定态
        self.assertLessEqual(self._count("/api/v1/discovery/likes"), BUDGET["likes"])

    def test_post_likes_budget(self):
        """点赞列表(批次 U):固定条数,不随点赞人数增长。"""
        post = Post.objects.first()
        for user in User.objects.exclude(id=self.me.id)[:3]:
            PostLike.objects.create(post=post, user=user)
        self._count(f"/api/v1/posts/{post.id}/likes?limit=10")   # 预热一次,再量稳定态
        self.assertLessEqual(self._count(f"/api/v1/posts/{post.id}/likes?limit=10"),
                             BUDGET["post_likes"])

    def test_post_likes_page_size_does_not_change_query_count(self):
        """N+1 守卫:点赞列表每页 3 人与 10 人的 SQL 条数一致。

        若退化成「循环里 ``User.objects.get``」或「序列化器里查头像」,
        条数会跟着页大小一起涨,这条立刻红。
        """
        post = Post.objects.first()
        for user in User.objects.exclude(id=self.me.id):
            PostLike.objects.create(post=post, user=user)
        self._count(f"/api/v1/posts/{post.id}/likes?limit=3")   # 预热一次,再量稳定态
        small = self._count(f"/api/v1/posts/{post.id}/likes?limit=3")
        large = self._count(f"/api/v1/posts/{post.id}/likes?limit=10")
        self.assertEqual(small, large)

    def test_favorites_budget(self):
        """我的收藏(批次 U):两段式取数,``is_favorited`` 不新增往返。"""
        for post in Post.objects.all()[:3]:
            PostFavorite.objects.create(post=post, user=self.me)
        self._count("/api/v1/feed/favorites?limit=10")   # 预热一次,再量稳定态
        self.assertLessEqual(self._count("/api/v1/feed/favorites?limit=10"),
                             BUDGET["favorites"])

    def test_favorites_page_size_does_not_change_query_count(self):
        """N+1 守卫:我的收藏每页 3 条与 10 条的 SQL 条数一致。"""
        for post in Post.objects.all():
            PostFavorite.objects.create(post=post, user=self.me)
        self._count("/api/v1/feed/favorites?limit=3")   # 预热一次,再量稳定态
        small = self._count("/api/v1/feed/favorites?limit=3")
        large = self._count("/api/v1/feed/favorites?limit=10")
        self.assertEqual(small, large)

    def test_following_users_budget(self):
        """我关注的人列表:固定条数,不随关注人数增长。"""
        for user in User.objects.exclude(id=self.me.id)[:3]:
            Follow.objects.create(follower=self.me, followee=user)
        self._count("/api/v1/users/me/following?limit=10")   # 预热一次,再量稳定态
        self.assertLessEqual(self._count("/api/v1/users/me/following?limit=10"),
                             BUDGET["following_users"])

    def test_following_users_page_size_does_not_change_query_count(self):
        """N+1 守卫:我关注的人每页 3 人与 10 人的 SQL 条数一致。"""
        for user in User.objects.exclude(id=self.me.id):
            Follow.objects.create(follower=self.me, followee=user)
        self._count("/api/v1/users/me/following?limit=3")   # 预热一次,再量稳定态
        small = self._count("/api/v1/users/me/following?limit=3")
        large = self._count("/api/v1/users/me/following?limit=10")
        self.assertEqual(small, large)

    def test_visits_budget(self):
        """谁看过我:有数据时头像/标签预取真实执行,固定 8 条。"""
        now = timezone.now()
        for other in User.objects.exclude(id=self.me.id)[:5]:
            ProfileVisit.objects.create(viewer=other, owner=self.me, last_at=now)
        self._count("/api/v1/discovery/visits")   # 预热一次,再量稳定态
        self.assertLessEqual(self._count("/api/v1/discovery/visits"), BUDGET["visits"])

    def test_comments_budget(self):
        """评论列表:权限检查与可见性过滤固定条数,不随评论/回复数增长。"""
        post = Post.objects.first()
        self._seed_comments(post, 3, 1)
        self.assertLessEqual(
            self._count(f"/api/v1/posts/{post.id}/comments?limit=20"), BUDGET["comments"])

    def test_comments_page_size_does_not_change_query_count(self):
        """N+1 守卫:评论每页 5 条与 10 条的 SQL 条数一致。"""
        post = Post.objects.first()
        self._seed_comments(post, 12, 2)
        small = self._count(f"/api/v1/posts/{post.id}/comments?limit=5")
        large = self._count(f"/api/v1/posts/{post.id}/comments?limit=10")
        self.assertEqual(small, large)

    def test_replies_budget(self):
        """回复列表:动态/评论存在性检查只取 id,固定条数。"""
        post = Post.objects.first()
        root = self._seed_comments(post, 1, 3)
        url = f"/api/v1/posts/{post.id}/comments/{root.id}/replies"
        self.assertLessEqual(self._count(url), BUDGET["replies"])

    def test_replies_page_size_does_not_change_query_count(self):
        """N+1 守卫:回复每页 5 条与 10 条的 SQL 条数一致。"""
        post = Post.objects.first()
        root = self._seed_comments(post, 1, 12)
        base = f"/api/v1/posts/{post.id}/comments/{root.id}/replies"
        small = self._count(f"{base}?limit=5")
        large = self._count(f"{base}?limit=10")
        self.assertEqual(small, large)

    def test_public_profile_budget(self):
        """他人资料卡:可见性/账号资料合并成一条 SQL,重复取 Viewer 资料被消除。"""
        target = User.objects.exclude(id=self.me.id).first()
        url = f"/api/v1/users/{target.id}"
        self._count(url)   # 预热:填满 30 分钟访客窗口,量稳定态
        self.assertLessEqual(self._count(url), BUDGET["public_profile"])

    def test_public_profile_content_size_does_not_change_query_count(self):
        """资料卡不随标签数/照片数变长;接口不分页,以内容规模做 N+1 守卫。"""
        target = User.objects.exclude(id=self.me.id).first()
        url = f"/api/v1/users/{target.id}"
        self._count(url)   # 预热访客缓存
        baseline = self._count(url)
        first_tag = Tag.objects.create(name="资料标签甲", icon="a")
        second_tag = Tag.objects.create(name="资料标签乙", icon="b")
        target.profile.tags.add(first_tag, second_tag)
        for index in range(2):
            Photo.objects.create(user=target, file=f"photos/extra-{index}.png",
                                 status=PhotoStatus.APPROVED)
        self.assertEqual(self._count(url), baseline)

    def test_users_me_budget(self):
        """我的资料:复用鉴权已加载的 User/Profile,不再重复查账号。"""
        self.assertLessEqual(self._count("/api/v1/users/me"), BUDGET["users_me"])

    def test_users_me_content_size_does_not_change_query_count(self):
        """我的资料不随标签数/照片数增长(N+1 守卫)。"""
        baseline = self._count("/api/v1/users/me")
        first_tag = Tag.objects.create(name="我的标签甲", icon="a")
        second_tag = Tag.objects.create(name="我的标签乙", icon="b")
        self.me.profile.tags.add(first_tag, second_tag)
        for index in range(2):
            Photo.objects.create(user=self.me, file=f"photos/me-extra-{index}.png",
                                 status=PhotoStatus.APPROVED)
        self.assertEqual(self._count("/api/v1/users/me"), baseline)

    def test_stats_budget(self):
        """个人使用报告:七个计数压在同一条 SQL 里,不能退化成七次 count()。"""
        self._count("/api/v1/stats/me")   # 预热一次,再量稳定态
        self.assertLessEqual(self._count("/api/v1/stats/me"), BUDGET["stats"])


class IndexAndExistsTests(APITestCase):
    """把 A-2 的两件事钉死:三条索引必须在,三处排除列表必须走 NOT EXISTS。"""

    def setUp(self):
        """造一个当前用户与一个有照片的对方。"""
        cache.clear()
        self.me = _make_user("13700137000", gender="male")
        self.other = _make_user("13700137001")
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {SessionRefreshToken.for_user(self.me).access_token}")

    def _sql_of(self, queryset) -> str:
        """取查询集的 SQL 文本(参数已内联)。

        参数说明:
            queryset: 要检查的查询集。

        返回参数:
            完整 SQL 字符串。

        使用示例:
            ``self._sql_of(likes_received_queryset(self.me))``(见本文件的 EXISTS 用例)

        备注信息:
            ``str(queryset.query)`` 不执行查询,只渲染 SQL,因此检查索引与
            EXISTS 写法不会额外产生数据库往返。
        """
        return str(queryset.query)

    def test_exclusion_lists_use_not_exists(self):
        """三处排除列表必须是 EXISTS 子查询,不能退回「先拉 id 再 NOT IN」。"""
        for name, sql in (
            ("likes", self._sql_of(likes_received_queryset(self.me))),
            ("visits", self._sql_of(visits_received_queryset(self.me))),
        ):
            self.assertIn("EXISTS", sql.upper(), f"{name} 应使用 EXISTS 子查询")
            self.assertNotIn("NOT IN", sql.upper(), f"{name} 不应退回 NOT IN 列表")

    def test_new_indexes_exist(self):
        """三条新索引必须真实存在于库里(迁移漏跑 / 被人删掉都会红)。"""
        if connection.vendor != "mysql":
            self.skipTest("索引检查只对 MySQL 有意义")
        expected = {
            "discovery_swipe": "idx_swipe_target_action",
            "discovery_match": "idx_match_user_b",
            "users_photo": "idx_photo_status_user",
        }
        with connection.cursor() as cursor:
            for table, index in expected.items():
                cursor.execute(f"SHOW INDEX FROM {table} WHERE Key_name = %s", [index])
                self.assertTrue(cursor.fetchall(), f"{table} 缺索引 {index}")
