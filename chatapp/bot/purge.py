"""清空记忆的待办:先登记意图、再执行删除、失败留给重试。

为什么要有这一层:长期记忆点只存在 Qdrant,而「该删哪些」的唯一线索是 ``BotBinding`` 主键 ——
绑定行一删(账号注销时随 ``User`` 级联)就再也查不到,所以删除意图必须在删行的**同一事务**
里先落到 ``bot_memory_purge`` 表,之后才谈得上「删得掉」。清空动作本身走存储层
(``memory.clear_binding``),失败就把待办行留在 ``pending``,由
``bot.tasks.bot_memory_purge`` 与 ``bot_memory_purge_pending`` 命令接着做。

2026-12-12(S9)起,一次清空**同时清两层记忆**:Qdrant 里的层 C(长期记忆点)与
``BotSession.summary`` 里的层 B(跨会话摘要)。两者同受记忆开关控制,所以「删」也必须
同一口径 —— 只删层 C 会留下「清空过记忆、下次开场 bot 还记得上次聊了什么」的裂缝。
摘要是**就地清空文本**(``update(summary="")``),不删 ``BotSession`` 行:对话记录是另一条
保留策略(S4 设计 §3),这里只清记忆内容。

设计要点:
    1. **登记与执行分开**:``register`` 只写待办行(可以在调用方的事务里安全执行,
       回滚就一起回滚);``execute`` 才碰 Qdrant,并且**不**包在事务里 —— 外部存储的失败
       不该把已经写好的待办行回滚掉;
    2. **只有删成功才置 ``done``**:失败记 ``attempts`` 与 ``last_error`` 后原样抛出,
       让调用方决定变成 503(用户侧接口)还是 Celery 重试(注销 / 解绑);
    3. **幂等靠唯一约束**:``unique(binding_id, reason)`` + ``ignore_conflicts``,
       用户连点两次、任务重跑、注销后人工再入队都只会有一行;
    4. **两层记忆一起清**:Qdrant 点(层 C)删成功后,顺手把该绑定留下的摘要文本(层 B)
       清空 —— 只清了层 C 等于「记忆还在,只是换了张表」(S9 契约 §2.2 第 3、4 条)。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-11-s4-ai-memory-deletion-design.md(§2.1、§2.4)
    - 踩坑记录:docs/pitfalls/backend.md「账号注销」

文件信息:
    文件名称          bot/purge.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-11        shiliu153          记忆清空待办表:登记 / 执行 / 重试
    2026-12-12        shiliu153          清空时连跨会话摘要一起清(S9 接到 S4 的待办路径)
    2026-12-22        shiliu153          搭子扩展 P0:清空/解绑递增记忆版本,回提串行化
"""

import logging

from django.db.models import F
from django.utils import timezone

from . import memory, recovery, revisions
from .models import BotBinding, BotMemoryPurge, BotSession

logger = logging.getLogger(__name__)

#: ``last_error`` 只存一行摘要:排障看的是「哪一类失败」,不是完整栈(栈在日志里)
MAX_ERROR_CHARS = 200


def register(binding_ids, reason: str, user_id: int | None = None) -> list[int]:
    """登记一批待清空的绑定(幂等),返回待办行主键。

    参数说明:
        binding_ids: 要清空的 ``BotBinding`` 主键集合(可重复,内部去重、排序)。
        reason: 发起原因,取值见 ``BotMemoryPurge.Reason``。
        user_id: 发起方账号 id,只用于排查;孤儿对账这类没有发起人的场景留空。

    返回参数:
        这些 ``(binding_id, reason)`` 对应的待办行主键列表(按主键升序);
        输入为空时返回空列表。

    使用示例:
        ``ids = register([binding.pk], BotMemoryPurge.Reason.UNBIND_PURGE, user_id=user.pk)``
        (见 ``bot/views.py`` 的 ``_unbind``)

    备注信息:
        只有**新行**才带 ``created_at``;已存在的行原样复用(不重置、不新增),「重复入队幂等」
        指的就是行不重复长出来 —— 而「这次真的要再删一遍」由 ``execute`` 保证:它不因
        行已是 ``done`` 就跳过,否则「清空过、又聊出新的记忆、再解绑并清空」会漏删。
        ``ignore_conflicts`` 在 MySQL 上落成 ``INSERT IGNORE``,与唯一约束配合即可,
        不需要先查再插(那会多一次竞态窗口)。
    """
    ids = sorted({int(value) for value in binding_ids if value is not None})
    if not ids:
        return []
    rows = [BotMemoryPurge(binding_id=binding_id, user_id=user_id, reason=reason)
            for binding_id in ids]
    BotMemoryPurge.objects.bulk_create(rows, ignore_conflicts=True)
    return list(BotMemoryPurge.objects.filter(binding_id__in=ids, reason=reason)
                .order_by("pk").values_list("pk", flat=True))


def register_account_bindings(user_id: int) -> list[int]:
    """注销专用:把该用户**所有状态**(含已解绑)的绑定主键写进待办表。

    参数说明:
        user_id: 待注销账号的 id(``accounts.User`` 主键)。

    返回参数:
        待办行主键列表;该用户没有绑定过 bot 时返回空列表。

    使用示例:
        ``purge_ids = register_account_bindings(user.id)``
        (见 ``users/services.py`` 的 ``delete_account``)

    备注信息:
        **必须在 ``user.delete()`` 之前、同一个事务里调用**:绑定行随 ``User`` 级联删除,
        删完再查就是空集;而这条待办是「这个人曾经和哪些 bot 有记忆」的唯一记录。
        不过滤 ``status``:``closed`` 的绑定同样可能在 Qdrant 里留着点。
    """
    binding_ids = list(BotBinding.objects.filter(user_id=user_id)
                       .values_list("pk", flat=True))
    return register(binding_ids, BotMemoryPurge.Reason.ACCOUNT_DELETE, user_id=user_id)


def _short_error(exc: Exception) -> str:
    """把异常压成一行摘要(超长截断,不存栈)。"""
    text = f"{type(exc).__name__}: {exc}".strip()
    return text[:MAX_ERROR_CHARS]


def _mark_failure(row: BotMemoryPurge, exc: Exception) -> None:
    """记一次失败:``attempts`` +1、写下摘要,状态保持 ``pending``。"""
    BotMemoryPurge.objects.filter(pk=row.pk).update(
        attempts=F("attempts") + 1, last_error=_short_error(exc))
    logger.warning("清空记忆失败 purge=%s binding=%s:%s",
                   row.pk, row.binding_id, _short_error(exc))


def _mark_done(row: BotMemoryPurge) -> None:
    """把待办置 ``done``:同时清掉 ``last_error``,保留累计尝试次数便于对账。"""
    BotMemoryPurge.objects.filter(pk=row.pk).update(
        state=BotMemoryPurge.State.DONE, attempts=F("attempts") + 1,
        last_error="", done_at=timezone.now())


def _clear_summaries(binding_id: int) -> int:
    """把该绑定留下的跨会话摘要清空(层 B),返回清了几个会话。

    参数说明:
        binding_id: ``BotBinding`` 主键;绑定行已删时按它查不到会话,返回 0。

    返回参数:
       本次被清空摘要的会话数;``0`` 表示这个绑定本来就没有摘要。

    使用示例:
        ``cleared = _clear_summaries(row.binding_id)``(见 ``execute``)

    备注信息:
        只把 ``summary`` 清成空串,**不删 ``BotSession`` 行**:摘要随会话走,会话本身属于
        对话记录(另一条保留策略,见 S4 设计 §3)。清空之后 ``_recent_summaries`` 自然读不到
        它,「解绑并清空」就真的清干净了两层记忆。
    """
    return BotSession.objects.filter(binding_id=int(binding_id)).exclude(summary="") \
        .update(summary="")


def execute(row: BotMemoryPurge) -> int:
    """执行一条待办:清空该绑定的记忆点与摘要,成功置 ``done``。

    参数说明:
        row: ``BotMemoryPurge`` 实例。

    返回参数:
        删掉的 Qdrant 点条数;``0`` 表示存储里本来就没有这个绑定的点(同样算成功)。

    使用示例:
        ``removed = execute(row)``(见 ``clear_now`` 与 ``bot/tasks.py`` 的 ``bot_memory_purge``)

    备注信息:
        **失败必须能被调用方看见**:``MemoryUnavailable`` 记完 ``last_error`` 后原样抛出,
        不返回值糊弄过去。存储不可用时重试是有意义的(它读的是一张待办表,不是用户输入),
        所以这里不降级、不吞异常。

        **两层一起清,顺序是层 C 再层 B**:Qdrant 删成功之后才清摘要 —— 反过来的话,
        存储一挂就会留下「摘要清了、记忆点还在」的半截状态,而待办行还会被重试成功,
        再也看不出来。摘要清空走 MySQL,不会抛 ``MemoryUnavailable``。

        **已经是 ``done`` 的行也照删**:待办行按 ``(binding_id, reason)`` 只有一条,而
        「同一个 binding 再来一次清空」(用户先清空过、聊出新的记忆、又点解绑并清空)
        复用同一行 —— 按 ``done`` 跳过就会把新记忆漏掉。重复删的代价只是 ``delete`` 返回 0。
    """
    error: memory.MemoryUnavailable | None = None
    removed = 0
    cleared = 0
    with revisions.lock_binding(row.binding_id):
        try:
            removed = memory.clear_binding(row.binding_id)
        except memory.MemoryUnavailable as exc:
            error = exc
        else:
            cleared = _clear_summaries(row.binding_id)
            _mark_done(row)
    if error is not None:
        # 失败记账放在锁外:锁在事务里,里面 raise 会把 attempts / last_error 一起回滚
        _mark_failure(row, error)
        raise error
    logger.info("已清空记忆 purge=%s binding=%s 删掉 %s 条点、%s 段摘要",
                row.pk, row.binding_id, removed, cleared)
    recovery.clear_binding_inbound(row.binding_id)
    return removed


def execute_id(purge_id: int) -> int:
    """按主键执行一条待办(行不存在时视作已完成)。

    参数说明:
        purge_id: ``BotMemoryPurge`` 主键。

    返回参数:
        删掉的条数;行不存在或已 ``done`` 时为 0。

    使用示例:
        ``removed = execute_id(purge_id)``(见 ``bot/views.py`` 的 ``_unbind``)

    备注信息:
        任务与命令拿到的都是 id(与 ``im/tasks.py`` 同一约定),所以查询与执行拆在两处;
        行不存在**不是错误**:注销 / 解绑之后有人手工删过待办行属于正常运维动作。
    """
    row = BotMemoryPurge.objects.filter(pk=purge_id).first()
    if row is None:
        logger.info("清空待办不存在 purge=%s(按已完成处理)", purge_id)
        return 0
    return execute(row)


def clear_now(binding, reason: str, user_id: int | None = None) -> tuple[int, BotMemoryPurge]:
    """同步清空一个绑定的记忆:先登记待办,再立刻执行。

    参数说明:
        binding: ``BotBinding`` 实例(只用到主键)。
        reason: 发起原因,取值见 ``BotMemoryPurge.Reason``。
        user_id: 发起方账号 id,只用于排查。

    返回参数:
        ``(删掉的条数, 待办行)``;删除失败时抛 ``MemoryUnavailable``,待办行保留 ``pending``。

    使用示例:
        ``removed, row = clear_now(binding, BotMemoryPurge.Reason.USER_CLEAR, request.user.pk)``
        (见 ``bot/views.py`` 的 ``memories`` 的 DELETE)

    备注信息:
        用户点了「清空」之后要么看到成功,要么看到失败(503),所以这里同步删;
        待办行先写是为了「同步删除失败」也留得下重试依据 —— 用户不必再点第二次。

        失败时**顺手入队重试**再抛:调用方只管把失败告诉用户,「后台会接着删」这句话
        不能只活在注释里(没人入队的话,这一行要等到人工跑命令才会被捡起来)。
    """
    purge_ids = register([binding.pk], reason, user_id=user_id)
    row = BotMemoryPurge.objects.get(pk=purge_ids[0])
    # 版本先 +1:即使下面删除失败(待办留着重试),在途的生成与抽取也得立刻作废旧上下文
    revisions.bump(binding.pk)
    try:
        removed = execute(row)
    except memory.MemoryUnavailable:
        retry_later(row.pk)
        raise
    return removed, row


def retry_later(purge_id: int) -> None:
    """把一条 ``pending`` 待办交给 Celery 重试(入队失败只记日志)。

    参数说明:
        purge_id: ``BotMemoryPurge`` 主键。

    返回参数:
        无返回值。

    使用示例:
        ``retry_later(purge_id)``(见 ``bot/views.py`` 的 ``_unbind``)

    备注信息:
        入队失败**不能**让调用方的请求失败:待办行已经在库里,``bot_memory_purge_pending``
        还能再捡起来。这里延迟导入 ``bot.tasks``,因为任务模块要调回本模块(执行路径)。
    """
    from . import tasks   # 延迟导入:任务模块在执行路径上要调回 execute

    try:
        tasks.bot_memory_purge.delay(int(purge_id))
    except Exception:
        logger.warning("清空待办入队失败 purge=%s", purge_id, exc_info=True)
