"""IM 与媒体的后台任务:IM 管理端调用、账号同步,以及语音异步转码。

设计要点:
    1. ``im/client.py`` 的函数对外永不抛异常(失败返回 ``False`` 只记日志);
       这里把 ``False`` 转成异常,让 Celery 的重试策略真正生效;
    2. **任务参数是任务相关的 id,任务体内自己查库** —— 不传对象、不传 request。
       多数任务是账号 id,命名随语义变而含义相同(``user_id`` / ``reporter_id`` /
       ``owner_id`` / ``other_id`` / ``user_a_id`` / ``user_b_id``);``post_commented``
       与 ``post_replied`` 传的是评论主键 ``comment_id``,由任务体查出动态作者与被回复者。
       唯一**不查库**的例外是 ``delete_account``:参数是 ``im_user_id`` 字符串,因为它由
       注销流程在用户行已删除之后入队,原因见该函数的说明;
    3. 统一套用 ``RETRY_POLICY``(指数退避 + 抖动,最多 5 次);**语音转码的两个任务例外**,
       它们不重试 —— 坏文件重试多少次都是坏的,失败原因落到行上由客户端轮询;
    4. 多端在线后「踢谁」要分清:按端踢(同类互顶 / 登录 / 设备页下线)带
       ``client_type``,踢全部端(封禁 / 注销)不带它;「退出所有设备」两端都要踢,
       但按端各踢一次 —— 因为每端要带**自己**的会话版本(见 ``kick_all_devices``);
       **按端踢的每一条都要带撤销版本**(``kick_device`` / ``kick_pending`` 在任务体里
       查 ``device_session.version_of``),只有封禁 / 注销这两条 ``client_type=None``
       的路不带 —— 它们只断连接、不撤销版本;
    5. 配对灰条**一个方向一个任务**(``send_match_notice_one``),且任务体内先幂等同步一次
       聊天权限再发 —— 两条灰条不能互相拖累重发,也不能排在「聊天权限同步」前面,原因见
       ``send_match_notice_one`` 的备注;
    6. **关系类任务同步的是「最终状态」而不是「动作」**:``im_sync_pair`` /
       ``im_sync_blacklist`` 在任务体里读库算出现在该是什么状态,再决定加还是删。同一对关系
       投递几次、以什么顺序执行,结果都等于按 DB 当时算出来的那一个 —— 丢投递、消费中断、
       旧任务重试都不会把过时动作再执行一遍(契约见
       ``docs/superpowers/archive/specs/2026-12-11-s3-relation-sync-reconcile-design.md`` §3)。

关联文档:
    - 踩坑记录:docs/pitfalls/im.md
    - 接口契约:docs/api/im.md(6.4 / 6.5)、docs/api/users.md(2.11 / 2.12)
"""

import logging
import uuid

from celery import shared_task
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import FieldDoesNotExist
from django.core.files.base import ContentFile
from django.db.models import Q
from django.utils import timezone

from accounts import device_session
from accounts.device_session import CLIENT_APP, CLIENT_TYPES
from bot.models import BotBinding
from config import error_codes, storage, transcode_gate
from discovery.models import Match
from moderation.models import Block
from users.models import PhotoStatus

from . import client as im_client
from . import self_client
from . import transcode_queue
from . import voice as voice_lib
from .models import ChatVoice, TranscodeStatus

logger = logging.getLogger(__name__)

RETRY_POLICY = dict(autoretry_for=(Exception,), retry_backoff=True,
                    retry_jitter=True, max_retries=5)

KICK_PENDING_TTL = 300        # 「待踢旧会话」标记有效期(秒)
KICK_BACKSTOP_DELAY = 20      # 兜底任务延迟(秒):App 一直不拉签名时才补踢


def kick_pending_key(user_id: int, client_type: str = CLIENT_APP) -> str:
    """拼出「待踢旧会话」标记的缓存键(**按端**)。

    参数说明:
        user_id: 账号 id。
        client_type: 端的类型,``app`` 或 ``web``。

    返回参数:
        Redis 键名,形如 ``im:kick_pending:{user_id}:{client_type}``。

    使用示例:
        ``kick_flag = kick_pending_key(user.id, client_type)``(见 ``im/views.py`` 的 ``user_sig``)

    备注信息:
        为什么键里必须带端:一个 App + 一个网页同时在线时,Web 登录只能踢 Web 的旧
        IM 会话。键不带端的话,两端共用一个标记,谁先来拉签名谁就把对方的在线会话踢了。
        登录时按本端置位(``KICK_PENDING_TTL`` 秒),``im/views.user_sig`` 踢完本端
        旧会话后清除;注销流程两端都清。
    """
    return f"im:kick_pending:{user_id}:{client_type}"


def _require(ok: bool, what: str) -> None:
    """把 ``im/client.py`` 的 ``False`` 返回值转成异常,以触发 Celery 重试。

    参数说明:
        ok: 客户端调用结果。
        what: 调用名,用于异常信息。

    返回参数:
        无返回值;``ok`` 为真时直接返回。

    使用示例:
        ``_require(im_client.kick_user(user.im_user_id, client_type=client_type,
        version=version), "kick_device")``(见本模块 ``kick_device``)

    备注信息:
        RuntimeError: ``ok`` 为 ``False`` 时抛出中文异常信息,由 ``RETRY_POLICY`` 接手重试。
    """
    if not ok:
        raise RuntimeError(f"IM {what} 失败")


def _user(user_id: int):
    """按主键取用户。

    参数说明:
        user_id: 账号 id。

    返回参数:
        用户实例;不存在时返回 ``None``(账号可能已被注销,属正常情况)。

    使用示例:
        ``a, b = _user(user_a_id), _user(user_b_id)``(见本模块 ``sync_pair_now``)

    备注信息:
        用 ``filter(...).first()`` 而不是 ``get``:账号可能已被注销,调用方必须自己判
        ``None`` 后静默返回,这一层不抛异常。
    """
    return get_user_model().objects.filter(id=user_id).first()


def _match_pair_expected(user_a_id: int, user_b_id: int) -> bool:
    """配对真相的第一条:配对仍有效,且双方没有互相拉黑。

    参数说明:
        user_a_id: 配对一方账号 id。
        user_b_id: 配对另一方账号 id。

    返回参数:
        ``Match`` 行存在且 ``unmatched_at`` 为空、两个方向都没有拉黑记录时返回 ``True``。

    使用示例:
        ``if not _match_pair_expected(a_id, b_id): return``(见本模块 ``_pair_expected``)

    备注信息:
        ``Match`` 恒按 id 升序存储,查询前先排序;拉黑要查两个方向,拉黑只删不软删。
        用户主动解除配对后 ``unmatched_at`` 非空,这一条就为假 —— 聊天权限应当移除。
    """
    low, high = min(user_a_id, user_b_id), max(user_a_id, user_b_id)
    if not Match.objects.filter(user_a_id=low, user_b_id=high,
                                unmatched_at__isnull=True).exists():
        return False
    return not Block.objects.filter(
        Q(blocker_id=user_a_id, blocked_id=user_b_id)
        | Q(blocker_id=user_b_id, blocked_id=user_a_id)).exists()


def _bot_pair_expected(user_a_id: int, user_b_id: int) -> bool:
    """配对真相的第二条:两人之间存在**未结束**的 bot 绑定(两个方向都算)。

    参数说明:
        user_a_id: 关系一方账号 id。
        user_b_id: 关系另一方账号 id。

    返回参数:
        存在 ``status != closed`` 的 ``BotBinding``(``user`` 与 ``instance.user`` 恰为这两人)
        时返回 ``True``;``active`` / ``paused`` 都算「该有」,``closed`` 才算「不该有」。

    使用示例:
        ``if _bot_pair_expected(user_id, bot_user_id):``(见本模块 ``_pair_expected``)

    备注信息:
        为什么配对真相要包含 bot 绑定:``BotBinding`` **有意不建 ``Match``**
        (见 ``bot/models.py``:「配对语义不该被 bot 污染」),绑定 / 解绑走的是
        ``pair_add_now`` / ``pair_remove_now`` 直接在 IM 侧建删 ``im_pair``。若这里只认
        ``Match``,``im_reconcile`` 的删余腿会把每条 active 绑定的 ``im_pair`` 当成
        「IM 侧多余项」删掉,AI 搭子的发送权限会在夜间对账之后消失(imserver 回 40302),
        bot 账号自己那一侧同理。``paused`` 算「该有」是因为暂停只停「主动消息/触发」,
        会话与发送权限仍保留(与 ``bot/tasks.py::close_binding`` 只在关绑定时
        ``pair_remove_now`` 一致)。
    """
    return BotBinding.objects.filter(
        ~Q(status=BotBinding.Status.CLOSED),
        Q(user_id=user_a_id, instance__user_id=user_b_id)
        | Q(user_id=user_b_id, instance__user_id=user_a_id),
    ).exists()


def _pair_expected(user_a_id: int, user_b_id: int) -> bool:
    """配对真相:有效配对且双方无拉黑,**或**两人之间存在未结束的 bot 绑定。

    参数说明:
        user_a_id: 关系一方账号 id。
        user_b_id: 关系另一方账号 id。

    返回参数:
        ``_match_pair_expected`` 或 ``_bot_pair_expected`` 任一为真即返回 ``True``。

    使用示例:
        ``if not _pair_expected(from_user_id, to_user_id): return``
        (见本模块 ``send_match_notice_one``);``sync_pair_now`` 也用它决定加还是删

    备注信息:
        灰条任务(``send_match_notice_one``)、聊天权限收敛任务(``im_sync_pair``)与对账
        命令(``im/reconcile.py::_pair_truth``)共用这一条口径 —— 灰条能不能发、``im_pair``
        该不该存在、对账该不该删,本来就是同一个问题,拆成两套判据迟早对不上
        (契约 §3.1:配对真相 = ``Match`` ∪ 未 ``closed`` 的 ``BotBinding``)。
        imserver 对「未配对」与「任一方拉黑对方」都回 40302,而 ``im/client.py`` 对外只给
        ``True`` / ``False``、不透出状态码(见 ``docs/pitfalls/backend.md`` 的「失败分类靠回读
        库」),所以这里用回读库区分「可预期竞态」与「IM 真的坏了」。配对已失效时发灰条没有
        意义(用户看不到那个会话),重试更会把刚被解除的聊天权限又补回去。
    """
    return (_match_pair_expected(user_a_id, user_b_id)
            or _bot_pair_expected(user_a_id, user_b_id))


def _blacklist_expected(owner_id: int, other_id: int) -> bool:
    """IM 黑名单的 DB 真相:``owner`` 拉黑了 ``other``,或者两人的配对已经解除。

    参数说明:
        owner_id: 黑名单发起方(imserver 的 ``owner_id``)账号 id。
        other_id: 被拉黑一方(imserver 的 ``peer_id``)账号 id。

    返回参数:
        该方向应有黑名单记录时返回 ``True``。

    使用示例:
        ``if _blacklist_expected(owner_id, other_id):``(见本模块 ``sync_blacklist_now``)

    备注信息:
        两条来源:
        1. ``Block`` 行存在 —— 用户主动拉黑;
        2. 两人的 ``Match`` 行存在但 ``unmatched_at`` 非空 —— 解除配对是不可恢复的出口,
           IM 侧留**双向**黑名单(两个方向各发一次信号),``Block`` 表里没有对应行,只能从
           ``Match`` 推。少了这一条,``im_reconcile`` 会把解除配对写下的黑名单当成「IM 侧
           多余项」删掉,「解除配对 = 彻底断开」就失去 IM 侧那一层保险。
        解除配对的历史行保留不删,所以这里不带软删过滤。
    """
    if Block.objects.filter(blocker_id=owner_id, blocked_id=other_id).exists():
        return True
    low, high = min(owner_id, other_id), max(owner_id, other_id)
    return Match.objects.filter(user_a_id=low, user_b_id=high,
                                unmatched_at__isnull=False).exists()


def _notice_rate_limit():
    """notify 类任务的消费速率上限。

    参数说明:
        无。

    返回参数:
        Celery 的 rate limit 字符串(如 ``50/s``);配置为 0 时返回 ``None``(不限速)。

    使用示例:
        ``@shared_task(rate_limit=_notice_rate_limit(), **RETRY_POLICY)``(见本模块 ``post_commented``)

    备注信息:
        为什么只限 notify:配对/评论/举报通知是突发流量的主要来源,而且可以等;
        ``critical`` 队列(封禁/踢人)不能限速,否则会把紧急操作排到通知后面。
        只在模块导入时求值一次,读 ``settings.IM_NOTICE_RATE_PER_SEC``(缺省 0)。
    """
    rate = int(getattr(settings, "IM_NOTICE_RATE_PER_SEC", 0) or 0)
    return f"{rate}/s" if rate > 0 else None


@shared_task(rate_limit=_notice_rate_limit(), **RETRY_POLICY)
def send_match_notice_one(from_user_id: int, to_user_id: int) -> None:
    """配对成功:按**一个方向**发灰条(``from`` 发给 ``to``)。

    参数说明:
        from_user_id: 灰条发送方账号 id。
        to_user_id: 灰条接收方账号 id;反方向由另一次独立入队负责。

    返回参数:
        无返回值。

    使用示例:
        ``send_match_notice_one.delay(a_id, b_id)``(见 ``discovery/services.py`` 的 ``notify_match``)

    备注信息:
        为什么一个方向一个任务:灰条要出现在双方会话里就得发两次,但两次放在同一个任务里时
        「任一条失败 → 整任务重试 → 已发出的那条被重发」,用户会看到重复灰条。拆开后失败
        只重试自己那一条。
        为什么任务体内还要再同步一次聊天权限:``im_sync_pair`` 任务与灰条任务之间没有顺序
        保证,灰条先到 imserver 会因「未配对」被拒(40302 → HTTP 400 → 整任务重试)。imserver
        的 ``/internal/pair`` 是覆盖写 ``(user_a, user_b)`` 这一对,重复调用幂等,所以这里每次
        发送前补一次是安全的,代价只有一次内部 HTTP 调用。
        为什么失败还要回读库:40302 属可预期竞态(配对刚被解除 / 刚被拉黑),不是网络故障;
        配对已失效时记 warning 后放弃,把重试留给「配对仍在但 IM 出错」的真故障。
        限速由 ``_notice_rate_limit()`` 决定;任一方账号已不存在则静默跳过(不重试)。
        RuntimeError: 配对仍有效时的发送失败,交给 ``RETRY_POLICY`` 重试。
    """
    sender, receiver = _user(from_user_id), _user(to_user_id)
    if sender is None or receiver is None:
        return
    if not _pair_expected(from_user_id, to_user_id):
        logger.warning("跳过配对灰条:配对已解除或已拉黑 from=%s to=%s", from_user_id, to_user_id)
        return
    _require(im_client.pair_add(sender.im_user_id, receiver.im_user_id), "pair_add")
    ok = im_client.send_match_notice_one(sender.im_user_id, receiver.im_user_id)
    if not ok and not _pair_expected(from_user_id, to_user_id):
        logger.warning("配对灰条未发出且配对已失效,不再重试 from=%s to=%s",
                       from_user_id, to_user_id)
        return
    _require(ok, "send_match_notice_one")


def sync_blacklist_now(owner_id: int, other_id: int) -> bool | None:
    """按 DB 真相把一个方向的 IM 黑名单收敛到位(同步执行,自己不抛异常)。

    参数说明:
        owner_id: 黑名单发起方的账号 id。
        other_id: 被拉黑一方的账号 id。

    返回参数:
        IM 调用成败(``True`` / ``False``);任一方账号已不存在时返回 ``None``,表示无事可做。

    使用示例:
        ``ok = sync_blacklist_now(owner.id, other.id)``(见本模块 ``im_sync_blacklist``)

    备注信息:
        加还是删由 ``_blacklist_expected`` 当场算,与投递顺序、投递次数无关 —— 这就是幂等与
        乱序安全的来源。任务(``im_sync_blacklist``)与对账命令(``im/reconcile.py``)共用本
        函数:对账只负责发现「这一对要重算」,真相仍然在这里读库,不会出现第二套口径。
        账号已不存在时静默返回 ``None``:注销路径自己会清 IM 侧残留(契约 §3.3 不扩大范围)。
    """
    owner, other = _user(owner_id), _user(other_id)
    if owner is None or other is None:
        return None
    if _blacklist_expected(owner_id, other_id):
        return im_client.black_list_add(owner.im_user_id, other.im_user_id)
    return im_client.black_list_delete(owner.im_user_id, other.im_user_id)


@shared_task(**RETRY_POLICY)
def im_sync_blacklist(owner_id: int, other_id: int) -> None:
    """拉黑 / 解除拉黑信号:把一个方向的 IM 黑名单收敛到 DB 真相(幂等、乱序安全)。

    参数说明:
        owner_id: 黑名单发起方的账号 id。
        other_id: 被拉黑一方的账号 id。

    返回参数:
        无返回值。

    使用示例:
        ``im_sync_blacklist.delay(owner.id, other.id)``(见 ``moderation/services.py`` 的
        ``sync_im_blacklist``)

    备注信息:
        任务体不执行调用方指定的动作,而是读库算出「现在该不该有」再决定加还是删:同一对
        关系连投三次不报错、不多写,先后投递「加」与「删」并倒序执行,最终结果也等于 DB
        真相。重复拉黑、重复解除拉黑因此都能自愈(现状只有新建关系才投递,已错的状态不会
        自愈)。任一方账号已不存在则静默跳过(不重试)。
        RuntimeError: IM 调用失败,交给 ``RETRY_POLICY`` 重试。
    """
    ok = sync_blacklist_now(owner_id, other_id)
    if ok is None:
        return
    _require(ok, "blacklist_sync")


@shared_task(**RETRY_POLICY)
def ban_notice(user_id: int, level: str, reason: str = "") -> None:
    """封禁说明;heavy 先发消息再踢下线(同一任务内串行,顺序不被多 worker 打乱)。

    参数说明:
        user_id: 被封禁用户的账号 id。
        level: ``heavy`` 为全域封禁,其余按轻度限制处理。
        reason: 封禁原因,可为空。

    返回参数:
        无返回值。

    使用示例:
        ``ban_notice.delay(user.id, "light", reason or "")``
        (见 ``moderation/services.py`` 的 ``log_ban_change``)

    备注信息:
        先发系统通知再踢下线,两步都在本任务内串行,顺序不被多 worker 打乱;只有
        ``heavy`` 才踢全部端。用户不存在则静默跳过。
        RuntimeError: 发送或踢下线失败,交给 ``RETRY_POLICY`` 重试。
    """
    user = _user(user_id)
    if user is None:
        return
    sent = im_client.send_ban_notice(user.im_user_id, level, reason)
    kicked = True
    if level == "heavy":
        kicked = im_client.kick_user(user.im_user_id, block=True)
    _require(sent and kicked, "ban_notice")


@shared_task(**RETRY_POLICY)
def ban_lifted(user_id: int) -> None:
    """解封:以系统通知身份告知用户限制已解除。

    参数说明:
        user_id: 被解封用户的账号 id。

    返回参数:
        无返回值。

    使用示例:
        ``ban_lifted.delay(user.id)``(见 ``moderation/services.py`` 的 ``log_ban_change``)

    备注信息:
        用户不存在则静默跳过(不重试)。
        RuntimeError: 发送失败,交给 ``RETRY_POLICY`` 重试。
    """
    user = _user(user_id)
    if user is None:
        return
    _require(im_client.send_ban_lifted(user.im_user_id), "ban_lifted")


@shared_task(rate_limit=_notice_rate_limit(), **RETRY_POLICY)
def report_handled(reporter_id: int) -> None:
    """举报处理完成:告知举报者(收件人是举报者,不是被举报人)。

    参数说明:
        reporter_id: 举报者的账号 id。

    返回参数:
        无返回值。

    使用示例:
        ``report_handled.delay(report.reporter_id)``
        (见 ``moderation/services.py`` 的 ``notify_report_handled``)

    备注信息:
        只在举报首次标记为「已处理」时入队,重复处理会重复打扰举报者;用户不存在则
        静默跳过。限速由 ``_notice_rate_limit()`` 决定。
        RuntimeError: 发送失败,交给 ``RETRY_POLICY`` 重试。
    """
    user = _user(reporter_id)
    if user is None:
        return
    _require(im_client.send_report_handled(user.im_user_id), "report_handled")


@shared_task(rate_limit=_notice_rate_limit(), **RETRY_POLICY)
def post_commented(comment_id: int) -> None:
    """动态被评论:告知动态作者(自己评自己不打扰;内容缺失静默)。

    参数说明:
        comment_id: 新评论的主键;任务内再查库取作者与内容。

    返回参数:
        无返回值。

    使用示例:
        ``post_commented.delay(comment.id)``(见 ``feed/services.py`` 的 ``notify_comment_created``)

    备注信息:
        任务参数是评论主键而非账号 id,任务体内自己查出动态作者与被回复者。评论或
        动态已删除、自己评自己时静默返回;内容摘要截前 50 字。
        RuntimeError: 发送失败,交给 ``RETRY_POLICY`` 重试。
    """
    from feed.models import PostComment   # 延迟导入,避免 app 加载顺序问题

    comment = (PostComment.objects.filter(id=comment_id)
               .select_related("post__author__profile", "author__profile").first())
    if comment is None or comment.post is None:
        return
    author = comment.post.author
    if author.id == comment.author_id:
        return
    profile = getattr(comment.author, "profile", None)
    nickname = (profile.nickname if profile else "") or f"u{comment.author_id}"
    _require(im_client.send_post_commented(author.im_user_id, nickname, comment.text[:50]),
             "post_commented")


@shared_task(rate_limit=_notice_rate_limit(), **RETRY_POLICY)
def post_replied(comment_id: int) -> None:
    """回复通知:告知被回复者(自己回复自己不发;内容缺失静默)。

    参数说明:
        comment_id: 新回复的主键;任务内再查库取被回复者与作者昵称。

    返回参数:
        无返回值。

    使用示例:
        ``post_replied.delay(comment.id)``(见 ``feed/services.py`` 的 ``notify_comment_created``)

    备注信息:
        任务参数是评论主键而非账号 id,任务体内自己查出动态作者与被回复者。不是回复、
        评论已删、自己回复自己时静默返回;内容摘要截前 50 字。
        RuntimeError: 发送失败,交给 ``RETRY_POLICY`` 重试。
    """
    from feed.models import PostComment   # 延迟导入,避免 app 加载顺序问题

    comment = (PostComment.objects.filter(id=comment_id)
               .select_related("author__profile", "reply_to__profile").first())
    if comment is None or comment.reply_to_id is None:
        return
    if comment.reply_to_id == comment.author_id:
        return
    profile = getattr(comment.author, "profile", None)
    nickname = (profile.nickname if profile else "") or f"u{comment.author_id}"
    _require(im_client.send_post_replied(comment.reply_to.im_user_id, nickname,
                                         comment.text[:50]), "post_replied")


@shared_task(**RETRY_POLICY)
def sync_profile(user_id: int, kind: str) -> None:
    """把资料同步到 IM(kind: nick|avatar);昵称为空或用户/资料不存在时静默跳过。

    参数说明:
        user_id: 目标用户账号 id。
        kind: ``nick`` 同步昵称,``avatar`` 同步第一张已过审照片(没有时清空为默认头像)。

    返回参数:
        无返回值。

    使用示例:
        ``sync_profile.delay(user.id, "nick")``(见 ``users/services.py`` 的 ``sync_im_nickname``)

    备注信息:
        昵称为空、用户或资料不存在时静默返回;``avatar`` 没有已过审照片时把 IM 头像清空,
        让客户端显示默认头像(否则删光照片后 IM 里会留着旧图)。任务参数是任务相关
        的 id,任务体内自己查库。
        ValueError: ``kind`` 不是 ``nick`` / ``avatar`` 时抛出。
    """
    user = _user(user_id)
    if user is None:
        return
    profile = getattr(user, "profile", None)
    if profile is None:
        return
    if kind == "nick":
        if not profile.nickname:
            return
        _require(im_client.set_profile_nick(user.im_user_id, profile.nickname), "sync_profile:nick")
    elif kind == "avatar":
        photo = user.photos.filter(status=PhotoStatus.APPROVED).first()
        url = (f"{settings.MEDIA_BASE_URL.rstrip('/')}{photo.file.url}"
               if photo is not None else "")
        _require(im_client.set_profile_avatar(user.im_user_id, url), "sync_profile:avatar")
    else:
        raise ValueError(f"未知的资料同步类型 kind={kind}")


@shared_task(**RETRY_POLICY)
def import_account(user_id: int) -> None:
    """新用户注册后导入 IM 账号。

    参数说明:
        user_id: 新用户的账号 id。

    返回参数:
        无返回值。

    使用示例:
        ``import_account.delay(user.id)``(见 ``accounts/views.py`` 的 ``sms_verify._after_commit``)

    备注信息:
        走 ``im_client.import_account`` 而非 ``ensure_account``:此处场景确定是新建账号,
        不需要先查状态。用户不存在则静默跳过。
        RuntimeError: 建号失败,交给 ``RETRY_POLICY`` 重试。
    """
    user = get_user_model().objects.filter(id=user_id).first()
    if user is None:
        return
    _require(im_client.import_account(user.im_user_id), "account_import")


@shared_task(**RETRY_POLICY)
def kick_pending(user_id: int, client_type: str = CLIENT_APP) -> None:
    """兜底:登录后 App 没来拉签名(标记仍在)时,补踢一次本端的旧 IM 会话。

    参数说明:
        user_id: 刚登录用户的账号 id。
        client_type: 刚登录的端(``app`` / ``web``);只踢这一端。

    返回参数:
        无返回值。

    使用示例:
        ``kick_pending.apply_async(args=[user.id, client_type], countdown=im_tasks.KICK_BACKSTOP_DELAY)``
        (见 ``accounts/views.py`` 的 ``sms_verify._after_commit``)

    备注信息:
        正常路径由 ``im/views.user_sig`` 在签发签名前同步踢掉并清标记(顺序保证踢的
        永远是新会话建立之前的旧会话);本任务只覆盖「App 从未登 IM」的情况,因此唯一
        入队点带 ``KICK_BACKSTOP_DELAY`` 秒延迟,不用 ``delay``。标记不存在时直接返回,
        踢成功即清标记。
        **撤销版本在任务体里查库**(``device_session.version_of``),不放进任务参数:
        登录已经把该端版本 +1,这里读到的就是撤销边界;不带它的话只断连接,旧 IM 令牌
        还能重新握手,撤销窗口一直开着(#783)。该端没有会话行时版本是 ``None``,
        退化成只断连接、不发明新值(与 ``kick_device`` 同口径)。
        RuntimeError: 踢下线失败,交给 ``RETRY_POLICY`` 重试(标记保留,下次再踢)。
    """
    key = kick_pending_key(user_id, client_type)
    if not cache.get(key):
        return
    user = get_user_model().objects.filter(id=user_id).first()
    if user is None:
        cache.delete(key)
        return
    version = device_session.version_of(user.id, client_type)
    if im_client.kick_user(user.im_user_id, client_type=client_type, version=version):
        cache.delete(key)
    else:
        raise RuntimeError("IM kick 失败")


@shared_task(**RETRY_POLICY)
def kick_all_devices(user_id: int) -> None:
    """把账号**所有端**的在线 IM 会话踢下线,并按端撤销旧令牌(退出所有设备)。

    参数说明:
        user_id: 账号 id(任务参数是任务相关的 id,任务内自己查库)。

    返回参数:
        无返回值。

    使用示例:
        ``kick_all_devices.delay(user.id)``(见 ``accounts/views.py`` 的 ``logout_all``)

    备注信息:
        两端各踢一次、各带该端刚递增后的版本:只用一次「``client_type=None`` +
        单个 ``version``」会让 imserver 把**同一个**版本写给两端,而两端的
        ``DeviceSession.version`` 各自独立递增、通常并不相等 —— 被写高的那一端下次
        登录会签出对不上的 ``sv``,自己被 40101 挡住(见 ``im/client.py::kick_user``)。
        版本在任务体里查(``device_session.version_of``),不放进任务参数。
        账号不存在则静默跳过。
        ``reason="revoked"`` 是**下线原因契约**(#789):这条路径是「用户自己退出所有
        设备」,不是被封禁 —— 以前不带 reason,imserver 按缺省推出 ``multi_device``,
        客户端于是弹「账号已在其他设备登录」。封禁 / 注销**不走这里**,它们的
        ``banned`` / ``deleted`` 由 imserver 按缺省产出,运营语义不变。
        RuntimeError: 踢下线失败,交给 ``RETRY_POLICY`` 重试(版本写入单调,重跑无害)。
    """
    user = _user(user_id)
    if user is None:
        return
    for client_type in CLIENT_TYPES:
        version = device_session.version_of(user.id, client_type)
        _require(im_client.kick_user(user.im_user_id, client_type=client_type,
                                     version=version, reason="revoked"),
                 "kick_all_devices")


@shared_task(**RETRY_POLICY)
def kick_device(user_id: int, client_type: str) -> None:
    """把账号**某一端**的在线 IM 会话踢下线,并按端撤销该端旧令牌(设备页「下线该设备」)。

    参数说明:
        user_id: 账号 id(任务参数是任务相关的 id,任务内自己查库)。
        client_type: ``app`` / ``web``;只踢这一端。

    返回参数:
        无返回值。

    使用示例:
        ``kick_device.delay(request.user.id, client_type)``(见 ``accounts/views.py`` 的 ``device_logout``)

    备注信息:
        与 ``kick_all_devices`` 的区别只在踢的范围:这里带 ``client_type`` 只踢该端,
        另一端的 IM 连接必须留着 —— 用户点掉网页,手机上的 App 不能跟着掉线。
        带 ``version`` 是为了关掉「连接被踢、旧令牌还能重新握手」的窗口
        (``docs/superpowers/archive/specs/2026-12-11-im-session-revocation-design.md`` §1):
        调用方已把该端版本 +1,任务体查出这个新值交给 imserver,旧令牌随即 40101。
        账号不存在则静默跳过;该端没有会话行时 ``version`` 为 ``None``,退化成
        「只断连接」,不写版本。
        RuntimeError: 踢下线失败,交给 ``RETRY_POLICY`` 重试。
    """
    user = _user(user_id)
    if user is None:
        return
    version = device_session.version_of(user.id, client_type)
    _require(im_client.kick_user(user.im_user_id, client_type=client_type,
                                 version=version), "kick_device")


def sync_pair_now(user_a_id: int, user_b_id: int) -> bool | None:
    """按 DB 真相把一对用户的 IM 聊天权限收敛到位(同步执行,自己不抛异常)。

    参数说明:
        user_a_id: 配对一方账号 id。
        user_b_id: 配对另一方账号 id。

    返回参数:
        IM 调用成败(``True`` / ``False``);任一方账号已不存在时返回 ``None``,表示无事可做。

    使用示例:
        ``ok = sync_pair_now(a.id, b.id)``(见本模块 ``im_sync_pair``)

    备注信息:
        加还是删由 ``_pair_expected`` 当场算(配对仍有效且双方无拉黑),因此幂等且乱序安全:
        解除配对之后再执行一条迟到的「配对成功」信号,结果仍然是移除权限。
        任务(``im_sync_pair``)、灰条任务与对账命令(``im/reconcile.py``)共用这一条真相。
    """
    a, b = _user(user_a_id), _user(user_b_id)
    if a is None or b is None:
        return None
    if _pair_expected(user_a_id, user_b_id):
        return im_client.pair_add(a.im_user_id, b.im_user_id)
    return im_client.pair_remove(a.im_user_id, b.im_user_id)


@shared_task(**RETRY_POLICY)
def im_sync_pair(user_a_id: int, user_b_id: int) -> None:
    """配对信号:把一对用户的聊天权限收敛到 DB 真相(幂等、乱序安全)。

    参数说明:
        user_a_id: 配对一方账号 id。
        user_b_id: 配对另一方账号 id。

    返回参数:
        无返回值。

    使用示例:
        ``im_sync_pair.delay(a_id, b_id)``(见 ``discovery/services.py`` 的 ``notify_match``)

    备注信息:
        配对成功、解除配对、拉黑、解除拉黑都发这一条信号,不再区分 add / remove:任务体读库
        决定加还是删,所以重复投递多次、迟到任务乱序执行,最终状态都等于按 DB 算出来的那
        一个。任一方账号已不存在则静默跳过(不重试)。
        RuntimeError: IM 调用失败,交给 ``RETRY_POLICY`` 重试。
    """
    ok = sync_pair_now(user_a_id, user_b_id)
    if ok is None:
        return
    _require(ok, "pair_sync")


@shared_task(**RETRY_POLICY)
def sync_session_version(user_id: int) -> None:
    """把账号**两端**的会话版本同步给自建 IM(旧 token 随即失效,H3)。

    参数说明:
        user_id: 刚登录用户的账号 id。

    返回参数:
        无返回值。

    使用示例:
        ``sync_session_version.delay(user.id)``
        (见 ``accounts/views.py`` 的 ``sms_verify._after_commit``)

    备注信息:
        登录时先入队一次:即使新设备还没来拉签名,旧设备的 token 也会在任务完成后
        被 imserver 拒绝;``user_sig`` 里还有一次同步,保证签发前版本一定已落库。
        循环两端而不是只同步登录那一端:登录只递增本端版本,另一端的在线会话必须继续
        有效,而它的 imserver 侧版本号也需要在「该端还没登过 IM」时补齐 —— 否则
        imserver 按 ``(uid, ct)`` 查不到行,无法判断新旧。某端没有会话版本时跳过该端。
        RuntimeError: 同步失败,交给 ``RETRY_POLICY`` 重试。
    """
    user = _user(user_id)
    if user is None:
        return
    for client_type in CLIENT_TYPES:
        version = device_session.version_of(user.id, client_type)
        if version is None:
            continue
        _require(im_client.set_session_version(user.im_user_id, version,
                                               client_type=client_type),
                 "set_session_version")


@shared_task(**RETRY_POLICY)
def delete_account(im_user_id: str) -> None:
    """注销账号:先踢下线,再删 IM 账号。

    参数说明:
        im_user_id: 注销前取好的 IM 账号字符串,如 ``u12``。

    返回参数:
        无返回值。

    使用示例:
        ``delete_account.delay(im_user_id)``(见 ``users/services.py`` 的 ``delete_account``)

    备注信息:
        注意:参数是 **im_user_id 字符串**,不是 ``user_id`` —— 这是全项目唯一**不查库**的
        例外(其余任务的参数都是任务相关的 id,由任务体自己查库)。本任务由注销流程在
        **用户行已删除之后**入队,任务内查库必然拿到 ``None``,沿用 ``_user()`` 兜底会
        静默跳过、删号永不发生。调用方在事务提交后传入注销前取好的 ``user.im_user_id``
        (即 ``f"u{user.id}"``)。踢失败不阻塞删号(删号才是目的)。
        RuntimeError: 删号失败,交给 ``RETRY_POLICY`` 重试。
    """
    im_client.kick_user(im_user_id)
    _require(im_client.delete_account(im_user_id), "delete_account")


# --- 语音异步转码(第五轮审计 M-3)---
# 抢不到转码槽的上传不再同步转码,而是落临时区 + 入队(bulk 队列),由下面两个任务在
# worker 里转码。槽的语义从「保护 gunicorn 请求线程」变成「保护 worker 并发」。
#
# **归属校验(2026-12-11 审查 S6)**:资料语音一人一行、覆盖式替换,任务只带行 id,所以
# 一个任务醒来时行上可能已经是**另一次上传**。行上的 ``pending_token``(受理时写入的
# ``uuid4().hex``)是「这一行上这份待转码内容是哪一次上传」的唯一凭据:任务开始时把
# ``(pending_token, file)`` 抄成快照,读到暂存字节后重读一次(:func:`_lost_ownership`),
# 发布 / 失败时再用条件更新把快照比对交给数据库(:func:`_owned_update`)。任何一次比对
# 不符都只清理**自己**产出的文件,不动行、不动别人的 ``bytes``。


def _owned_update(model, pk: int, token: str, staged: str, **fields) -> bool:
    """按「id + 上传代次 + 暂存路径 + 仍是 ``pending``」条件更新行(归属校验的机械落点)。

    参数说明:
        model: ``im.models.ChatVoice`` 或 ``users.models.ProfileVoice``(转码相关字段同口径)。
        pk: 行主键。
        token: 任务开始时从行上读到的 ``pending_token``(代次快照)。
        staged: 任务开始时从行上读到的 ``file``(暂存路径快照)。
        **fields: 要写的列与值。

    返回参数:
        ``True`` 表示行仍属于这一代、更新已生效(命中 1 行);
        ``False`` 表示行已变(被新上传覆盖 / 已被另一次投递发布 / 已删除),本次一行都没写。

    使用示例:
        ``_owned_update(type(row), row.pk, token, staged, transcode_status=TranscodeStatus.FAILED)``
        (见本模块 ``_mark_failed`` 与 ``_publish``)

    备注信息:
        设计契约 §3 要求 worker 在发布前「重读一次行再比对」。这里把「读 + 比 + 写」
        压成**一条条件 UPDATE**:Django 的 ``QuerySet.update()`` 生成的 ``WHERE`` 由数据库
        原子求值,读取与写入之间没有 TOCTOU 窗口(先 ``SELECT`` 再 ``save()`` 会有)。
        条件里带上 ``file`` 是为了挡住「代次没变但暂存路径已换」的极端情况;带上
        ``transcode_status=pending`` 则让**重复投递**里慢的那一个自然落空。
        ``ProfileVoice.updated_at`` 是 ``auto_now``,``update()`` 不触发它,这里显式补一列。
    """
    try:
        model._meta.get_field("updated_at")
    except FieldDoesNotExist:
        pass
    else:
        fields["updated_at"] = timezone.now()
    return bool(model.objects.filter(
        id=pk, pending_token=token, file=staged,
        transcode_status=TranscodeStatus.PENDING,
    ).update(**fields))


def _lost_ownership(row, token: str, staged: str) -> bool:
    """重读行,判断这一行是否已经不是本次任务处理的那一代(审查 S6 的「开始时刻」校验)。

    参数说明:
        row: 任务开始时读到的那一行(只用它的模型类与主键)。
        token: 任务开始时读到的 ``pending_token`` 快照。
        staged: 任务开始时读到的 ``file`` 快照。

    返回参数:
        ``True`` 表示行已被新上传接管、已被另一次投递发布或已删除,本任务必须直接退出;
        ``False`` 表示仍是本次任务处理的那一代。

    使用示例:
        ``if _lost_ownership(row, token, staged): return``(见本模块 ``transcode_chat_voice``)

    备注信息:
        在**读到暂存字节之后**调用:读过文件再重读一次行,才能发现「读到文件之前」
        发生过的覆盖。查出结论后**不动行、不标 ``failed``** —— 新一代的上传有自己的任务,
        老任务把它标成失败就是把用户刚录的语音标成了坏文件。真正的写入口另有
        :func:`_owned_update` 兜底,这里只是为了不白转码一份注定被丢弃的文件。
    """
    return not type(row).objects.filter(
        id=row.pk, pending_token=token, file=staged,
        transcode_status=TranscodeStatus.PENDING,
    ).exists()


def _mark_failed(row, reason: str, staged: str = "", token: str = "") -> None:
    """把一条 ``pending`` 行标成 ``failed``,并删掉暂存文件(幂等,且只在归属未变时动行)。

    参数说明:
        row: 待标记的行(``ChatVoice`` 或 ``ProfileVoice``,两者字段同口径)。
        reason: 失败原因:业务码字符串(如 ``41301``)或一句短文案,落库前截到 64 字。
        staged: 要顺带删掉的暂存文件路径;空串表示没有。
        token: 任务开始时读到的 ``pending_token``(代次快照),归属判定的基线。

    返回参数:
        无返回值。

    使用示例:
        ``_mark_failed(row, str(error_codes.STORAGE_QUOTA_EXCEEDED), staged, token)``
        (见本模块 ``_normalize_or_fail``)

    备注信息:
        **不许把别人的新上传标成 ``failed``**(审查 S6 第 3 条):行已被覆盖 / 已发布 /
        已删除时条件更新落空,这里一行都不写,只把自己那份暂存删掉(此时已无人引用)。
        ``file`` 一并清空:暂存路径不能留在行上,否则兜底清理与 ``signed_file_url``
        都会把它当成正式文件。只写失败相关的列,不动审核 ``status`` 与时间戳。
    """
    _owned_update(type(row), row.pk, token, staged,
                  file="", bytes=0, duration_ms=0,
                  transcode_status=TranscodeStatus.FAILED,
                  transcode_error=(reason or "")[:64], pending_token="")
    transcode_queue.discard(staged)


def _publish(row, token: str, staged: str, data: bytes, duration_ms: int,
             stem: str, **fields) -> bool:
    """把转码结果落成正式文件并把行推进到 ``ready``(发布前的归属校验)。

    参数说明:
        row: 待发布的行(``ChatVoice`` 或 ``ProfileVoice``)。
        token: 任务开始时读到的代次快照。
        staged: 任务开始时读到的暂存路径快照。
        data: 转码后的 m4a 字节。
        duration_ms: ``ffprobe`` 实测毫秒。
        stem: 正式文件名前缀(``<账号 id>-<uuid>.m4a`` 的前半段)。
        **fields: 额外要写的列(聊天语音写 ``mime``)。

    返回参数:
        ``True`` 表示已发布;``False`` 表示归属已变 —— 自己刚产出的正式文件已删、
        行一行没动。

    使用示例:
        ``if not _publish(row, token, staged, data, duration_ms, stem=str(row.owner_id), mime="audio/mp4"): return``
        (见本模块 ``transcode_chat_voice``)

    备注信息:
        顺序是先落盘再写行(``file.save(..., save=False)`` 拿到正式名字),反过来会留下
        一条指向不存在文件的行。
        「发布前重读行」落在 :func:`_owned_update` 的条件更新上:被新上传覆盖时**不写行**,
        并删掉自己产出的正式文件与暂存文件 —— 配额只按行上的 ``bytes`` 求和,无引用的
        媒体一个都不许留(审查 S6 第 4 条)。
    """
    row.file.save(f"{stem}-{uuid.uuid4().hex}.m4a", ContentFile(data), save=False)
    published = _owned_update(type(row), row.pk, token, staged,
                              file=row.file.name, duration_ms=duration_ms,
                              bytes=len(data), transcode_status=TranscodeStatus.READY,
                              transcode_error="", pending_token="", **fields)
    if not published:
        row.file.storage.delete(row.file.name)
        logger.info("voice_transcode_lost_race", extra={"voice_id": row.pk})
    transcode_queue.discard(staged)
    return published


def _normalize_or_fail(user, row, staged: str, token: str,
                       normalize, retry) -> tuple[bytes, int] | None:
    """在转码槽里跑 ``normalize`` 并顺手查配额;已知失败当场把行标成 ``failed``。

    参数说明:
        user: 这一行属于的账号(配额按账号求和)。
        row: 待转码的行。
        staged: 临时文件的存储相对路径(失败时删掉它)。
        token: 任务开始时读到的 ``pending_token``(代次快照,失败落库前要比对)。
        normalize: 无参回调,返回 ``(m4a 字节, 实测毫秒)``;由调用方决定用哪个
            ``voice`` 函数(聊天语音比声明时长,资料语音比 30 秒上限)。
        retry: 无参回调,抢不到槽时调用(Celery 的 ``self.retry``,抛出重试)。

    返回参数:
        ``(data, duration_ms)``;行已被标成 ``failed`` 时返回 ``None``。

    使用示例:
        ``result = _normalize_or_fail(row.owner, row, staged, lambda: ..., self.retry)``
        (见本模块 ``transcode_chat_voice``)

    备注信息:
        抢不到槽**不是**失败:槽只保护 worker 并发,这里交给 ``retry`` 退避重试,行保持
        ``pending``、临时文件保留。配额检查在落正式文件之前,超限只能异步失败
        (写 ``transcode_error=41301``),因为响应早已返回 202。
    """
    with transcode_gate.slot() as acquired:
        if not acquired:
            logger.warning("voice_transcode_slot_busy", extra={"voice_id": row.pk})
            retry()
            return None
        try:
            data, duration_ms = normalize()
            storage.ensure_quota(user, len(data))
        except voice_lib.VoiceUnavailable:
            logger.error("语音转码失败:服务器缺少 ffmpeg/ffprobe")
            _mark_failed(row, str(error_codes.CHAT_VOICE_UNAVAILABLE), staged, token)
            return None
        except voice_lib.VoiceError as error:
            _mark_failed(row, str(error), staged, token)
            return None
        except storage.StorageQuotaExceeded:
            _mark_failed(row, str(error_codes.STORAGE_QUOTA_EXCEEDED), staged, token)
            return None
    return data, duration_ms


@shared_task(bind=True, max_retries=None)
def transcode_chat_voice(self, voice_id: int) -> None:
    """把一条排队中的聊天语音转码落盘(异步路径,第五轮审计 M-3)。

    参数说明:
        voice_id: ``im.ChatVoice`` 主键。``pending`` 期间行的 ``file`` 是临时区路径,
            ``duration_ms`` 存的是客户端声明值(转码完成后覆盖为 ``ffprobe`` 实测值)。

    返回参数:
        无返回值;结果写在行上(``transcode_status`` / ``transcode_error`` / 文件与字节数)。

    使用示例:
        ``transcode_chat_voice.delay(chat_voice.id)``(见 ``im/views.py`` 的 ``upload_voice``)

    备注信息:
        行不存在或已不是 ``pending``(重复投递、兜底清理已收走)时直接返回,幂等。
        抢不到槽时 ``self.retry`` 退避重试,行保持 ``pending`` —— 客户端继续轮询即可。
        **不用 ``RETRY_POLICY``**:已知失败(坏文件、配额满、缺 ffmpeg)一律落到行上,
        未预期的异常留给 worker 日志与 24 小时兜底清理,不无限重试。
        归属校验(审查 S6)两个时刻各一次:读到暂存字节后 :func:`_lost_ownership`,
        发布前由 :func:`_publish` 的条件更新兜底 —— 聊天语音每次上传都是新行,理论上
        不存在复用,但统一口径后才能保证「一份上传只有一个任务能落盘」。
    """
    row = ChatVoice.objects.filter(id=voice_id).first()
    if row is None or row.transcode_status != TranscodeStatus.PENDING:
        return
    token = row.pending_token or ""
    staged = row.file.name or ""
    try:
        raw = transcode_queue.read(staged)
    except OSError:
        _mark_failed(row, "临时文件已丢失", staged, token)
        return
    if _lost_ownership(row, token, staged):
        # 行已被新上传接管/已删除:不转码、不动行、不标 failed;自己那份暂存已无人引用。
        transcode_queue.discard(staged)
        return
    declared_ms = row.duration_ms
    result = _normalize_or_fail(
        row.owner, row, staged, token,
        lambda: voice_lib.normalize(raw, voice_lib.content_type_for(staged), declared_ms),
        lambda: self.retry(countdown=transcode_gate.retry_after()))
    if result is None:
        return
    data, duration_ms = result
    _publish(row, token, staged, data, duration_ms, stem=str(row.owner_id),
             mime="audio/mp4")


@shared_task(bind=True, max_retries=None)
def transcode_profile_voice(self, voice_id: int) -> None:
    """把一条排队中的资料语音自我介绍转码落盘(异步路径,第五轮审计 M-3)。

    参数说明:
        voice_id: ``users.ProfileVoice`` 主键(资料语音一人一条,覆盖式替换)。

    返回参数:
        无返回值;结果写在行上(``transcode_status`` / ``transcode_error`` / 文件与字节数)。

    使用示例:
        ``transcode_profile_voice.delay(record.id)``(见 ``users/views.py`` 的 ``my_voice``)

    备注信息:
        转码用 ``voice.normalize_profile``(资料语音不接收客户端声明时长,先 ``ffprobe``
        再比对 30 秒上限),因此任务参数同样只有行 id。
        行不存在或已不是 ``pending`` 时直接返回;抢不到槽时退避重试,行保持 ``pending``。
        **一人一行、覆盖式替换**,归属校验是硬需求(审查 S6):读到暂存字节后先看这一行
        还是不是自己那一代,发布前再由条件更新兜底 —— 上传 B 顶掉在途的 A 之后,
        A 的任务绝不能把旧音频写成用户的新介绍,也不能把 B 的行标成 ``failed``。
        ``users.models`` 在函数体内导入:``users`` 依赖 ``im.models``,模块级导入会成环。
    """
    from users.models import ProfileVoice   # 延迟导入,避免 app 加载顺序成环

    row = (ProfileVoice.objects.filter(id=voice_id)
           .select_related("profile__user").first())
    if row is None or row.transcode_status != TranscodeStatus.PENDING:
        return
    user = row.profile.user
    token = row.pending_token or ""
    staged = row.file.name or ""
    try:
        raw = transcode_queue.read(staged)
    except OSError:
        _mark_failed(row, "临时文件已丢失", staged, token)
        return
    if _lost_ownership(row, token, staged):
        # 行已被新上传接管/已删除:不转码、不动行、不标 failed;自己那份暂存已无人引用。
        transcode_queue.discard(staged)
        return
    result = _normalize_or_fail(
        user, row, staged, token,
        lambda: voice_lib.normalize_profile(raw, voice_lib.content_type_for(staged)),
        lambda: self.retry(countdown=transcode_gate.retry_after()))
    if result is None:
        return
    data, duration_ms = result
    _publish(row, token, staged, data, duration_ms, stem=str(user.id))


# --- 同步 helper:bot 的绑定与回复需要当场知道成败 ---
# 为什么不是任务:``bot`` 的绑定要在同一个请求里决定「成功返回 201 / 失败回滚 + 503」,
# 回复要在同一个轮次里决定 ``BotTurn.status`` 与是否重试 —— 这两处都需要**同步拿到结果**。
# 但「IM 副作用唯一入口是 im/tasks.py」这条纪律不能破,所以入口仍是本文件,
# 只是下面这几个函数是普通函数(不 ``.delay``),``bot/`` 只许调它们,不许直接 import ``im_client``。

def _display_name_of(user) -> str:
    """取账号的展示名(没有资料时回退空串)。"""
    return str(getattr(getattr(user, "profile", None), "nickname", "") or "")


def ensure_account_now(user_id: int) -> bool:
    """同步确保该账号在自建 IM 里存在(绑定 bot 时用)。

    参数说明:
        user_id: 账号 id。

    返回参数:
        True 表示 IM 侧账号就绪;账号不存在或调用失败返回 False(不抛异常)。

    使用示例:
        ``ok = im.tasks.ensure_account_now(bot_user_id)``(见 ``bot/views.py`` 的 ``bind``)

    备注信息:
        内部走 ``im_client.ensure_account``(对外永不抛异常);绑定流程据此决定是否回滚,
        所以这里**不能**把失败吞成 None 之外的东西 —— 调用方只看 True/False。
    """
    user = _user(user_id)
    if user is None:
        return False
    return im_client.ensure_account(user.im_user_id, _display_name_of(user))


def pair_add_now(user_a_id: int, user_b_id: int) -> bool:
    """同步建立两人的聊天权限。

    参数说明:
        user_a_id: 一方账号 id。
        user_b_id: 另一方账号 id。

    返回参数:
        True 表示 ``im_pair`` 已建立;任一方不存在或调用失败返回 False。

    使用示例:
        ``im.tasks.pair_add_now(me.id, bot_user_id)``(见 ``bot/views.py`` 的 ``bind``)

    备注信息:
        与 ``sync_pair_now`` 的区别只在执行方式:本函数**同步**执行、按调用方意图建
        ``im_pair``,不在任务体里另算真相 —— bot 绑定要在请求内立刻知道成败(失败就回滚),
        不能「先返回 201 再说 IM 配对失败」。bot 绑定不建 ``Match``,所以配对真相
        (``_pair_expected``)把「未 ``closed`` 的 ``BotBinding``」也算进来,两处口径一致,
        否则夜间对账会把绑定出来的 ``im_pair`` 当多余项删掉。
    """
    a, b = _user(user_a_id), _user(user_b_id)
    if a is None or b is None:
        return False
    return im_client.pair_add(a.im_user_id, b.im_user_id)


def pair_remove_now(user_a_id: int, user_b_id: int) -> bool:
    """同步移除两人的聊天权限(解除 bot 绑定时用)。

    参数说明:
        user_a_id: 一方账号 id。
        user_b_id: 另一方账号 id。

    返回参数:
        True 表示已移除;任一方不存在或调用失败返回 False。

    使用示例:
        ``im.tasks.pair_remove_now(me.id, bot_user_id)``(见 ``bot/views.py`` 的 ``unbind``)

    备注信息:
        解绑是**幂等**的:配对本来就不存在时 imserver 返回成功,这里同样返回 True。
    """
    a, b = _user(user_a_id), _user(user_b_id)
    if a is None or b is None:
        return False
    return im_client.pair_remove(a.im_user_id, b.im_user_id)


def send_text_to_user_now_with_id(from_user_id: int, to_user_id: int,
                                  text: str,
                                  client_msg_id: str | None = None) -> tuple[bool, int | None]:
    """同步给指定账号发一条文本,并把 imserver 的消息 id 一起带回来。

    参数说明:
        from_user_id: 发送方账号 id(bot 的账号)。
        to_user_id: 接收方账号 id(真实用户)。
        text: 文本正文;空串直接返回 ``(False, None)``(不发空消息)。

    返回参数:
        ``(是否发出, 消息 id)``。第一项 True 表示 imserver 已接收;False 表示失败
        (任一方不存在、被解除配对、网络问题)。第二项为 ``None`` 表示**发出去了但没有 id**
        (imserver 的响应里没带 ``msg_id``),不是失败。

    使用示例:
        ``ok, msg_id = im.tasks.send_text_to_user_now_with_id(bot.id, user.id, "我在")``
        (见 ``bot/tasks.py`` 的 ``_send_bubbles``)

    备注信息:
        回复要**同步拿到成败**才能决定 ``BotTurn.status`` 与是否重试,所以这里不是任务。
        失败不抛异常:调用方按 False 走「40302 = 已解除/拉黑,不重试;其它 = 重试」的分支。
        id 只来自**这一次**发送的响应:不许为了补 ``BotTurn.bot_msg_id`` 再发一次 ——
        那会让用户收到两条一模一样的消息,而且第二条的 id 与 ``bot_text`` 也对不上。
    """
    if not str(text or "").strip():
        return False, None
    sender, receiver = _user(from_user_id), _user(to_user_id)
    if sender is None or receiver is None:
        return False, None
    if client_msg_id is None:
        return im_client.send_text_with_id(sender.im_user_id, receiver.im_user_id, str(text))
    return im_client.send_text_with_id(sender.im_user_id, receiver.im_user_id, str(text),
                                       client_msg_id=client_msg_id)


def send_text_to_user_now(from_user_id: int, to_user_id: int, text: str,
                          client_msg_id: str | None = None) -> bool:
    """同步给指定账号发一条文本,只要成败(bot 开场白等不落轮次的场景用)。

    参数说明:
        from_user_id: 发送方账号 id(bot 的账号)。
        to_user_id: 接收方账号 id(真实用户)。
        text: 文本正文;空串直接返回 False(不发空消息)。

    返回参数:
        True 表示 imserver 已接收;False 表示失败(任一方不存在、被解除配对、网络问题)。

    使用示例:
        ``ok = im.tasks.send_text_to_user_now(bot.id, user.id, "我在")``
        (见 ``bot/tasks.py`` 的 ``open_binding``)

    备注信息:
        ``send_text_to_user_now_with_id`` 的薄包装(丢掉 id),两者是**同一次**发送,
        不是两条通道。要回填 ``BotTurn.bot_msg_id`` 的调用方用带 id 的那条。
    """
    return send_text_to_user_now_with_id(from_user_id, to_user_id, text,
                                         client_msg_id=client_msg_id)[0]


def typing_now(from_user_id: int, to_user_id: int) -> bool:
    """同步替某个账号向对端打一次「正在输入」(bot 回复前用)。

    参数说明:
        from_user_id: 正在打字的账号 id(bot 的账号)。
        to_user_id: 收帧的账号 id(真实用户)。

    返回参数:
        True 表示 imserver 已接受;任一方不存在或调用失败返回 False(不抛异常)。

    使用示例:
        ``im_tasks.typing_now(bot_user_id, binding.user_id)``(见 ``bot/tasks.py`` 的 ``_respond``)

    备注信息:
        typing 是**可丢信号**:不落库、不进未读、没有 id、不回 ack,对端离线也照样 200。
        所以这里不重试、也不把 False 转成异常(与上面那些 ``_now`` helper 相反):
        调用方拿到 False 什么都不该做,更不能因此改轮次状态。
        走 ``self_client`` 而不是 ``im_client``:这一层没有文案与消息类型可言,
        语义层没有可加的东西,见 ``docs/ops/imserver.md`` §22。
    """
    sender, receiver = _user(from_user_id), _user(to_user_id)
    if sender is None or receiver is None:
        return False
    return self_client.send_typing(sender.im_user_id, receiver.im_user_id)


def mark_read_now(owner_user_id: int, peer_user_id: int, seq: int = 0) -> int | None:
    """同步替某个账号把「读到哪」推到指定会话序号(bot 标记用户消息已读用)。

    参数说明:
        owner_user_id: 替谁标已读的账号 id(bot 的账号)。
        peer_user_id: 会话对端账号 id(真实用户)。
        seq: 读到的会话内序号;``0`` 表示「读到该会话最新」。

    返回参数:
        imserver 落库后的真实 ``read_seq``;任一方不存在、会话不存在或调用失败返回 ``None``。

    使用示例:
        ``im_tasks.mark_read_now(bot_user_id, binding.user_id)``(见 ``bot/tasks.py`` 的 ``handle_turn``)

    备注信息:
        与 ``typing_now`` 同为可丢信号:失败不改轮次状态、不重试。``seq`` 缺省 ``0``
        (「读到最新」)是刻意的 —— bot 侧只拿到事件里的 ``msg_id``,没有会话内序号,
        为它回查 imserver 不值当。``None`` 同时表示「会话不存在」与「调用失败」。
    """
    owner, peer = _user(owner_user_id), _user(peer_user_id)
    if owner is None or peer is None:
        return None
    return self_client.mark_read(owner.im_user_id, peer.im_user_id, seq)


@shared_task(**RETRY_POLICY)
def reconcile_relations(limit: int = 0, only: str = "") -> dict:
    """定时对账:把 IM 侧的配对 / 黑名单与数据库真相做双向差集。

    参数说明:
        limit: 每批处理的账号数;``0`` 表示用对账模块的缺省值。
        only: ``pairs`` / ``blacklist`` 只跑其中一条腿;空串表示两条都跑。

    返回参数:
        对账报告字典:账号数、配对补缺 / 删余、黑名单补缺 / 删余、失败数。

    使用示例:
        ``reconcile_relations.delay()``(见 ``config/settings.py`` 的 ``CELERY_BEAT_SCHEDULE``)

    备注信息:
        与 ``manage.py im_reconcile`` 调**同一个**实现(``im/reconcile.py::reconcile``):
        服务器上没有常驻 beat 时定时任务挂 cron 跑命令,有 beat 时跑本任务,两个入口共用
        一份口径,不新增第二套调度逻辑。
        本模块不能顶层 import 对账模块:对账要复用本模块的 ``sync_pair_now`` /
        ``sync_blacklist_now``,顶层互相 import 会成环,所以这里延迟导入。
        RuntimeError: 对账过程抛异常时交给 ``RETRY_POLICY`` 重试(对账本身幂等)。
    """
    from . import reconcile as reconcile_lib

    report = reconcile_lib.reconcile(limit=limit or None, only=only or None)
    return report.as_dict()
