"""资料相关的领域服务:资料懒创建、照片审核、IM 资料同步、账号注销。

设计要点:
    1. **资料是懒创建的**:第一次访问时才建空 ``Profile`` 与空 ``Preference``,
       避免注册路径上多做两次写库;
    2. **IM 副作用一律走 Celery 且挂在 ``transaction.on_commit`` 上**:响应路径不做
       外部调用,入队也必须晚于提交,否则事务回滚了 IM 侧却已经改了;
    3. **账号注销的顺序不可调换**,详见 ``delete_account`` 的说明。

关联文档:
    - 踩坑记录:docs/pitfalls/backend.md「账号注销」
"""

import logging
import time

from django.conf import settings
from django.core.cache import cache
from django.core.files.storage import default_storage
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from accounts.device_session import CLIENT_TYPES
from im import tasks as im_tasks

from . import presence
from .exceptions import PhotoNotApproved
from .models import (Photo, PhotoStatus, Preference, Profile, ProfileStatus, ProfileVisit,
                     ProfileVoice)

logger = logging.getLogger(__name__)

# 浏览计数按「自然小时」分桶,key 存活 1 小时即可覆盖整个窗口。
PROFILE_VIEW_TTL_SECONDS = 3600

# 访客记录:同一对 (viewer, owner) 30 分钟内只写一次,避免下拉刷新造成写放大。
PROFILE_VISIT_TTL_SECONDS = 1800
# 访客记录保留期:超过这个天数的行由 purge_profile_visits 清理。
PROFILE_VISIT_RETENTION_DAYS = 90


def record_profile_view(viewer_id: int, target_id: int, *, viewer_profile=None) -> None:
    """记录一次「看了谁的资料」:落库访客记录,并按小时统计不同目标数(超阈值告警)。

    参数说明:
        viewer_id: 浏览者账号 id。
        target_id: 被浏览者账号 id。
        viewer_profile: 可选;调用方已加载的浏览者 ``Profile``(请求用户缓存),
            传入后跳过按 ``viewer_id`` 重复查资料。

    返回参数:
        无返回值。

    使用示例:
        ``record_profile_view(request.user.id, target.id)``(见 ``users/views.py`` 的 ``public_profile``)

    备注信息:
        同一小时内重复看同一个人只算一次(``cache.add`` 返回 False 即已记过),
        这样阈值衡量的是**抓取广度**而不是刷新次数。
        Redis / 数据库异常时只写 debug 日志,绝不影响资料接口。
    """
    bucket = int(time.time()) // PROFILE_VIEW_TTL_SECONDS
    try:
        first_time = cache.add(f"profile_view:{viewer_id}:{target_id}:{bucket}", 1,
                               timeout=PROFILE_VIEW_TTL_SECONDS)
        if first_time:
            count_key = f"profile_view_count:{viewer_id}:{bucket}"
            try:
                count = cache.incr(count_key)
            except ValueError:      # key 不存在时 incr 抛 ValueError,补一次 set
                cache.set(count_key, 1, timeout=PROFILE_VIEW_TTL_SECONDS)
                count = 1
            if count == settings.PROFILE_SCRAPE_ALERT_PER_HOUR + 1:
                logger.warning("疑似资料抓取: viewer=%s 一小时内浏览了 %s 个不同用户",
                               viewer_id, count)
    except Exception:
        logger.debug("资料浏览计数失败(不影响响应)", exc_info=True)
    # 访客记录与上面的抓取监控是两套独立窗口(30 分钟 vs 1 小时),不能共用 early return。
    try:
        _record_visit(viewer_id, target_id, viewer_profile=viewer_profile)
    except Exception:
        logger.debug("访客记录失败(不影响响应)", exc_info=True)


def _record_visit(viewer_id: int, target_id: int, viewer_profile=None) -> None:
    """把一次资料页访问写进 ``ProfileVisit``(每人一行,30 分钟窗口内只写一次)。

    参数说明:
        viewer_id: 浏览者账号 id。
        target_id: 被浏览者账号 id。
        viewer_profile: 可选;已加载的浏览者资料,用于省掉一次重复的 Profile 查询。

    返回参数:
        无返回值。

    使用示例:
        ``_record_visit(viewer_id, target_id)``(见本模块 ``record_profile_view``)

    备注信息:
        隐身判断取 ``Profile.visits_hidden``:资料是懒创建的,取不到 profile 视为「未隐身」。
        写库放在内层 ``atomic()`` 里,失败只回滚到保存点,不会毒化外层事务
        (``GET /users/{id}`` 本身没有外层事务,但测试与嵌套调用有)。
        **只记录「会展示在访客列表里的人」**:访客列表只展示资料完善且有过审照片的人,
        所以资料未完善的访问者即使落库也不会被看到 —— 批量造号可以拿它把表写爆。
        判断口径与 ``discovery.services.visits_received_queryset`` 保持一致。
    """
    if viewer_id == target_id:      # 自己看自己不算
        return
    if viewer_profile is not None and viewer_profile.user_id == viewer_id:
        if viewer_profile.visits_hidden or viewer_profile.status != ProfileStatus.COMPLETE:
            return
        if not Photo.objects.filter(user_id=viewer_id,
                                    status=PhotoStatus.APPROVED).exists():
            return
    else:
        # 没有传入已加载的资料时,资料状态与「有已过审照片」合成一条 SQL。
        viewer = (Profile.objects.filter(user_id=viewer_id)
                  .annotate(has_approved_photo=Exists(
                      Photo.objects.filter(user_id=OuterRef("user_id"),
                                           status=PhotoStatus.APPROVED)))
                  .values("visits_hidden", "status", "has_approved_photo").first())
        if viewer is None or viewer["visits_hidden"]:
            return
        if viewer["status"] != ProfileStatus.COMPLETE:
            return
        if not viewer["has_approved_photo"]:
            return
    if not cache.add(f"visit:{viewer_id}:{target_id}", 1, timeout=PROFILE_VISIT_TTL_SECONDS):
        return
    now = timezone.now()
    try:
        with transaction.atomic():
            ProfileVisit.objects.update_or_create(
                viewer_id=viewer_id, owner_id=target_id, defaults={"last_at": now})
            _trim_owner_visits(target_id)
    except IntegrityError:      # 并发插入撞唯一约束:退化成一次更新
        ProfileVisit.objects.filter(viewer_id=viewer_id, owner_id=target_id).update(last_at=now)


def _trim_owner_visits(owner_id: int) -> None:
    """每个 owner 只保留最近 N 条访客记录(第二道闸)。

    参数说明:
        owner_id: 被访问者账号 id。

    返回参数:
        无返回值。

    使用示例:
        ``_trim_owner_visits(target_id)``(见本模块 ``_record_visit``)

    备注信息:
        ``N`` 取 ``settings.PROFILE_VISIT_MAX_PER_OWNER``(默认 500);``<=0`` 表示关闭。
        先 ``COUNT`` 再决定是否淘汰:超过上限的账号极少,正常写入只多一条索引计数。
    """
    limit = settings.PROFILE_VISIT_MAX_PER_OWNER
    if limit <= 0:
        return
    visits = ProfileVisit.objects.filter(owner_id=owner_id)
    if visits.count() <= limit:
        return
    stale = list(visits.order_by("-last_at").values_list("id", flat=True)[limit:])
    if stale:
        ProfileVisit.objects.filter(id__in=stale).delete()



def get_profile(user):
    """取当前用户资料;没有就建空 Profile + 空 Preference(资料是懒创建的)。

    参数说明:
        user: 当前用户。

    返回参数:
        该用户的 ``Profile`` 实例。

    使用示例:
        ``profile = get_profile(request.user)``(见 ``users/views.py`` 的 ``me``)

    备注信息:
        结果挂在 ``user`` 实例上做**请求内记忆**:一次请求里视图、权限类、序列化器
        会各调一次,不记忆就是每处两次 ``get_or_create``(候选接口实测因此多打 6 条 SQL)。
        同一请求内 ``profile.save()`` 改的就是这个实例,不会读到旧值。
    """
    cached = getattr(user, "_profile_cache", None)
    if cached is not None:
        return cached
    profile, _ = Profile.objects.get_or_create(user=user)
    # 复用调用方刚加载/鉴权得到的 User 实例:否则序列化器读 ``profile.user.id``
    # 会再查一次 accounts_user(GET /users/me 实测多 1 条)。
    profile.user = user
    preference, _ = Preference.objects.get_or_create(profile=profile)
    # 把 preference 挂到反向一对一缓存上:否则随后的 ``profile.preference``
    # 还要再查一次(候选接口实测多打 1 条 SQL)。
    profile.preference = preference
    user._profile_cache = profile
    return profile


def review_photos(queryset, status, operator=None) -> int:
    """通过/驳回照片:落审核审计 + 重算资料完善状态;状态变化后同步 IM 头像。admin 与 ops 共用。

    参数说明:
        queryset: 待审核照片的查询集。
        status: 目标审核状态(``PhotoStatus`` 取值)。
        operator: 执行审核的运营账号,可为 ``None``。

    返回参数:
        实际更新的照片条数。

    使用示例:
        ``review_photos(targets, status_map[action], request.user)``(见 ``ops/views.py`` 的批量审核)

    备注信息:
        照片数量变化会影响「资料完善」判定(掉回未完善 = 失去候选资格),所以必然重算;
        审核状态变化会改变头像来源(通过 = 可能新增头像,驳回 = 回退到下一张已过审照片),
        所以任何状态变更后都同步 IM 头像。
    """
    user_ids = set(queryset.values_list("user_id", flat=True))
    count = queryset.update(status=status, reviewed_by=operator, reviewed_at=timezone.now())
    # 照片数量变化会影响「资料完善」判定(掉回未完善 = 失去候选资格),必须重算
    for profile in Profile.objects.filter(user_id__in=user_ids):
        profile.refresh_status()
    for user_id in user_ids:
        sync_im_avatar(user_id)
    return count


def set_photo_as_avatar(user, photo) -> None:
    """把本人已过审照片设为头像:置首并显式重排,再经既有入口同步 IM 头像。

    参数说明:
        user: 照片所属用户(当前登录账号)。
        photo: 目标照片,必须属于 ``user`` 且 ``status=approved``。

    返回参数:
        无返回值。

    使用示例:
        ``set_photo_as_avatar(request.user, photo)``(见 ``users/views.py`` 的 ``set_photo_avatar``)

    备注信息:
        按显式序号 ``0..n-1`` 重排,消除历史数据里同 ``order`` 并列的歧义;目标照片置首,
        其余照片保持相对顺序不变。非已过审照片抛 ``PhotoNotApproved``(422/``42201``)。
        照片行在事务提交后才由 ``sync_im_avatar`` 入队同步,响应路径不直接调 IM。
    """
    if photo.status != PhotoStatus.APPROVED:
        raise PhotoNotApproved()
    with transaction.atomic():
        photos = list(Photo.objects.select_for_update().filter(user=user)
                      .order_by("order", "id"))
        ordered = [photo] + [item for item in photos if item.pk != photo.pk]
        for index, item in enumerate(ordered):
            item.order = index
        Photo.objects.bulk_update(ordered, ["order"])
    sync_im_avatar(user.id)


def sync_im_nickname(user) -> None:
    """昵称变更后同步到 IM 资料(经任务队列;失败可重试,不影响业务)。

    参数说明:
        user: 昵称已变更的用户。

    返回参数:
        无返回值。

    使用示例:
        ``sync_im_nickname(profile.user)``(见 ``users/views.py`` 的 ``me``)

    备注信息:
        任务挂在 ``transaction.on_commit`` 上并以 ``robust=True`` 入队,事务回滚时不会改 IM;
        昵称为空时直接返回,不发任务。
    """
    nickname = getattr(getattr(user, "profile", None), "nickname", "")
    if not nickname:
        return
    transaction.on_commit(lambda: im_tasks.sync_profile.delay(user.id, "nick"), robust=True)


def sync_im_avatar(user_id: int) -> None:
    """把当前头像同步到 IM(任务内部取第一张已过审照片的绝对 URL,没有则清空)。

    参数说明:
        user_id: 目标用户账号 id。

    返回参数:
        无返回值。

    使用示例:
        ``sync_im_avatar(request.user.id)``(见 ``users/views.py`` 的 ``upload_photo``)

    备注信息:
        同样挂在 ``transaction.on_commit`` 上:照片行先提交,IM 侧才读得到过审照片。
        上传/设为头像/删除/审核状态变化后都走这一个入口。
    """
    transaction.on_commit(lambda: im_tasks.sync_profile.delay(user_id, "avatar"), robust=True)


def delete_account(user) -> None:
    """注销账号:删除该用户的全部数据,并清理磁盘文件 / 缓存 / IM 账号。

    参数说明:
        user: 待注销的用户实例。

    返回参数:
        无返回值。

    使用示例:
        ``delete_account(request.user)``(见 ``users/views.py`` 的 ``me`` 的 DELETE 分支)

    备注信息:
        顺序有讲究,不可调换:
        1. 事务内先**收集**待删文件路径与 im_user_id(删行之后就取不到了,
           且 ``user.delete()`` 会把实例主键置为 ``None``);
        2. 事务内把该用户**所有状态**的 ``BotBinding`` 主键写进 ``bot_memory_purge``
           待办表 —— 长期记忆只存在 Qdrant,绑定行随 CASCADE 一删就再也查不到,
           这是唯一能记住「要清哪些点的」时刻;
        3. 事务内删 User 行(CASCADE 清掉全部关联数据);
        4. 事务提交后(on_commit)删磁盘文件、清 Redis、入队 IM 删号与记忆清空 ——
           响应路径禁止外部调用,且入队必须晚于提交(否则事务回滚了 IM 号却没了,
           记忆待办也会指向一个其实没注销的账号)。
    """
    from bot import purge   # 延迟导入:bot 侧反过来要 import 本项目模型,避免加载顺序问题
    from feed.models import PostImage   # 延迟导入,避免 app 加载顺序问题(同 im/tasks.py)
    from im.models import ChatImage, ChatVoice

    file_names = list(user.photos.values_list("file", flat=True))
    file_names += list(PostImage.objects.filter(post__author=user).values_list("file", flat=True))
    file_names += list(ChatImage.objects.filter(owner=user).values_list("file", flat=True))
    file_names += list(ChatImage.objects.filter(owner=user).values_list("thumb", flat=True))
    file_names += list(ChatVoice.objects.filter(owner=user).values_list("file", flat=True))
    file_names += list(ProfileVoice.objects.filter(profile__user=user)
                       .values_list("file", flat=True))
    user_id = user.id
    im_user_id = user.im_user_id

    with transaction.atomic():
        # 必须在删行之前、同一事务里:绑定行一删,「这个人和哪些 bot 有记忆」就无从得知
        purge_ids = purge.register_account_bindings(user_id)
        user.delete()

    def _cleanup():
        for name in file_names:
            try:
                default_storage.delete(name)
            except Exception:
                logger.warning("注销删文件失败 name=%s", name, exc_info=True)
        presence.clear(user_id)
        # 「待踢旧会话」标记是按端的(多端在线),两端都要清
        for client_type in CLIENT_TYPES:
            cache.delete(im_tasks.kick_pending_key(user_id, client_type))
        im_tasks.delete_account.delay(im_user_id)
        # 记忆点清空走待办表:逐个入队,失败由 bot_memory_purge_pending 兜底
        for purge_id in purge_ids:
            purge.retry_later(purge_id)

    transaction.on_commit(_cleanup, robust=True)
