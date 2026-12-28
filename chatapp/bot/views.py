"""用户侧 bot 接口:发现页推荐、绑定/解绑、开关(读 / 写)、状态、记忆、质量反馈与轮次映射。

**一个用户同时只有一个 active bot**,所以路径里不带 id(``/bots/bind`` 而不是
``/bots/{id}/bind``)。消息不走这里 —— 必须走 IM WS,否则同一段对话会有两套落库路径。

设计要点:
    1. **预览与绑定同源**:两者都走 ``selection.build_preview`` 的同一天 seed,
       所以「点开卡片看到谁,进去就是谁」;
    2. **绑定是同步的**:``/bind`` 内建 ``User`` / ``Profile`` / ``BotInstance`` /
       ``BotBinding``,并同步调 ``im/tasks.py`` 的 helper 建 IM 账号与配对;IM 失败整笔回滚
       并返回 503(客户端可重试),不让「绑定成功但发不出消息」出现;
    3. **不碰第三方**:响应路径只写库 + 调 imserver 内部 API,不调模型、不碰 Qdrant;
    4. **「可评价的轮次」只有一份口径**:``FEEDBACK_TURN_STATUSES`` 在 ``bot/constants.py``,
       ``POST /feedback``(写入)与 ``GET /turns``(读映射)共用,不会出现「列出来却点不动」。

注意事项:
    绑定行上的两个开关对外叫 ``memory_enabled`` / ``proactive_enabled``(正向语义),
    库里存的是 ``*_opt_out``(默认关闭 = 开着),转换只在 ``binding`` 视图里做。

关联文档:
    - 接口契约:docs/api/bot.md
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§8.1)

文件信息:
    文件名称          bot/views.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-03        shiliu153          感情 bot P0:用户侧接口
    2026-12-06        shiliu153          感情 bot P1:记忆三接口(列表 / 删一条 / 清空)
    2026-12-06        shiliu153          新增只读 GET /bots/binding(与 PATCH 同路径)
    2026-12-06        shiliu153          感情 bot P3:POST /bots/feedback(幂等按 (turn, user))
    2026-12-06        shiliu153          新增只读 GET /bots/turns(bot 消息 → 轮次映射)
    2026-12-11        shiliu153          清空记忆改走待办表;清空失败真的回 503(S4)
    2026-12-22        shiliu153          搭子扩展 P0:改记忆开关 / 解绑推进 memory_revision
"""

import logging
import uuid
from datetime import date

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import F, FilteredRelation, Q
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.decorators import api_view
from rest_framework.response import Response

from config import error_codes
from config.cursor import apply_before, decode_cursor, encode_cursor
from config.params import int_param
from im import tasks as im_tasks
from users.models import Profile, ProfileStatus

from . import memory, purge, recovery, revisions, selection, services
from .constants import FEEDBACK_TURN_STATUSES
from .models import (BotBinding, BotFeedback, BotInstance, BotMemoryPurge, BotMemorySwitchEvent,
                     BotPersona, BotSession, BotTurn)
from .serializers import (BotBindRequestSerializer, BotBindResponseSerializer,
                          BotBindingPatchSerializer, BotBindingReadSerializer,
                          BotBindingStateSerializer, BotFeedbackPostSerializer,
                          BotFeedbackResponseSerializer, BotMemoryListSerializer,
                          BotRecommendedSerializer, BotStatusSerializer,
                          BotTurnListSerializer)
from .tasks import close_binding, open_binding

logger = logging.getLogger(__name__)

User = get_user_model()

BIND_SKIP_MAX = 32          # 「换一个」最多带多少个已看过的原型


def _error(status: int, message: str, code: int | None = None) -> Response:
    """按项目错误契约返回 ``{"code", "message"}``。

    参数说明:
        status: HTTP 状态码。
        message: 中文说明。
        code: 业务码;不传时用 ``status``(纯 HTTP 语义的错误,例如 503)。

    返回参数:
        DRF 响应对象。

    使用示例:
        ``return _error(403, "还没有建立会话", error_codes.BOT_NOT_BOUND)``(本模块各视图)

    备注信息:
        ``request_id`` 由全局异常处理器/中间件补,这里不重复。
    """
    return Response({"code": code or status, "message": message}, status=status)


def _active_binding(user):
    """取用户当前进行中的绑定(没有就返回 None)。

    参数说明:
        user: 真实用户。

    返回参数:
        ``BotBinding`` 实例或 ``None``。

    使用示例:
        ``binding = _active_binding(request.user)``(本模块各视图)

    备注信息:
        「一个用户同时只有一个 active binding」在 MySQL 上没有库约束兜底
        (条件唯一索引不生效),所以读的时候按最新一条取,写的时候由 ``bind`` 先查后建。
    """
    return (BotBinding.objects.filter(user=user, status=BotBinding.Status.ACTIVE)
            .select_related("instance").order_by("-created_at").first())


def _skip_slugs(request) -> tuple[str, ...]:
    """解析 ``?skip=a,b,c``。"""
    raw = str(request.query_params.get("skip", "") or "")
    slugs = tuple(part.strip() for part in raw.split(",") if part.strip())
    return slugs[:BIND_SKIP_MAX]


def _instance_payload(binding) -> dict:
    """把绑定整理成对外结构(不含任何 bot 标识)。"""
    instance = binding.instance
    session = BotSession.objects.filter(binding=binding).order_by("-seq").first()
    return {
        "user_id": instance.user_id,
        "name": instance.display_name,
        "city": instance.city,
        "occupation": instance.occupation,
        "avatar_url": instance.avatar_url,
        "session_id": session.pk if session else None,
    }


def _preview_payload(user, persona, day: date) -> dict:
    """整理发现页卡片结构。"""
    preview = selection.build_preview(user, persona, day)
    from . import routing

    config = routing.primary_config(routing.PURPOSE_CHAT)
    return {
        "persona_slug": preview["persona_slug"],
        "name": preview["name"],
        "gender": preview["gender"],
        "age": preview["age"],
        "city": preview["city"],
        "occupation": preview["occupation"],
        "avatar_url": preview["avatar_url"],
        "tagline": preview["tagline"],
        "online": services.llm_available(config),
    }


def _binding_switches(binding) -> dict:
    """把绑定行上的两个 ``*_opt_out`` 翻成对外正向语义的两个开关。

    参数说明:
        binding: 进行中的 ``BotBinding``。

    返回参数:
        ``{"memory_enabled": bool, "proactive_enabled": bool}``。

    使用示例:
        ``return Response(_binding_switches(binding))``(见 ``binding`` 的 PATCH 分支)

    备注信息:
        库里存的是「关闭」(`*_opt_out` 默认为 False = 开着),对外只暴露正向语义;
        翻转只在这一处做,读(GET)与写(PATCH)共用,避免两边口径漂移。
    """
    return {
        "memory_enabled": not binding.memory_opt_out,
        "proactive_enabled": not binding.proactive_opt_out,
    }


@extend_schema(
    parameters=[OpenApiParameter(
        name="skip", type=str, required=False,
        description="已看过的原型代号,逗号分隔(「换一个」用)")],
    responses={200: BotRecommendedSerializer},
)
@api_view(["GET"])
def recommended(request):
    """发现页卡片:推荐预览,已绑定则返回当前实例(GET /api/v1/bots/recommended)。

    参数说明:
        request: DRF 请求对象,可选 ``skip`` 查询参数。

    返回参数:
        200:``{"bound": false, "preview": {...}}`` 或 ``{"bound": true, "instance": {...}}``;
        403 + 40303:一个可用原型都没有(``bot_seed`` 还没跑)。

    使用示例:
        ``self.client.get("/api/v1/bots/recommended")``(见 ``bot/tests.py``)

    备注信息:
        已有 active binding 时**直接返回它**,不换人 —— 「换一个」只对未绑定的用户生效。
    """
    binding = _active_binding(request.user)
    if binding is not None:
        return Response({"bound": True, "instance": _instance_payload(binding)})

    day = selection.today()
    persona = selection.pick_persona(request.user, day, _skip_slugs(request))
    if persona is None:
        return _error(403, "暂时没有可用的推荐", error_codes.BOT_DISABLED)
    return Response({"bound": False, "preview": _preview_payload(request.user, persona, day)})


@extend_schema(methods=["POST"], request=BotBindRequestSerializer,
               responses={201: BotBindResponseSerializer})
@extend_schema(methods=["DELETE"], parameters=[
    OpenApiParameter(name="purge", type=bool, required=False,
                     description="同时清空记忆(长期记忆点与跨会话摘要;默认只结束会话)"),
    OpenApiParameter(name="retire", type=bool, required=False,
                     description="同时退休这个实例(默认保留,下次可继续用)"),
], responses={204: None})
@api_view(["POST", "DELETE"])
def bind(request):
    """绑定一个 bot(POST),或结束当前会话(DELETE)。

    参数说明:
        request: DRF 请求对象。POST 的 body 见 ``BotBindRequestSerializer``;
            DELETE 支持 ``purge`` / ``retire`` 查询参数。

    返回参数:
        POST:201 绑定结果 / 200 已经绑过(幂等)/ 403 + 40303 原型不存在或已下线 /
        503 IM 不可用(整笔已回滚);
        DELETE:204 已结束 / 403 + 40304 当前没有绑定。

    使用示例:
        ``self.client.post("/api/v1/bots/bind", {"persona_slug": "xiaoman"}, format="json")``
        ``self.client.delete("/api/v1/bots/bind?retire=1")``

    备注信息:
        POST 整笔在一个事务里:库写入 + ``ensure_account`` + ``pair_add`` 任一失败都回滚。
        开场白与 ``bot:uids`` 的重建放在 ``on_commit`` 里 —— 提交之后才排任务,
        避免 worker 在库还没落定时抢跑。DELETE 的分支见 ``_unbind``。
    """
    if request.method == "DELETE":
        return _unbind(request)
    serializer = BotBindRequestSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    slug = str(serializer.validated_data["persona_slug"]).strip()
    day = serializer.validated_data.get("preview_date") or selection.today()

    binding = _active_binding(request.user)
    if binding is not None:
        return Response({"bound": True, **_instance_payload(binding)}, status=200)

    if not services.globally_enabled():
        return _error(403, "bot 当前已下线", error_codes.BOT_DISABLED)
    persona = BotPersona.objects.filter(slug=slug, is_active=True).first()
    if persona is None:
        return _error(403, "没有这个角色", error_codes.BOT_DISABLED)

    preview = selection.build_preview(request.user, persona, day)
    try:
        with transaction.atomic():
            binding = _create_binding(request.user, persona, preview)
            bot_user_id = binding.instance.user_id
            if not im_tasks.ensure_account_now(bot_user_id):
                raise RuntimeError("IM 账号创建失败")
            if not im_tasks.pair_add_now(request.user.id, bot_user_id):
                raise RuntimeError("IM 配对失败")
            binding_id = binding.pk
            transaction.on_commit(lambda: _after_bind(binding_id))
    except RuntimeError:
        logger.warning("绑定失败,已回滚 user=%s slug=%s", request.user.id, slug)
        return _error(503, "IM 服务暂时不可用,请稍后重试")

    return Response({"bound": True, **_instance_payload(binding)}, status=201)


def _after_bind(binding_id: int) -> None:
    """绑定提交后的收尾:重建 bot:uids 并排开场白。"""
    services.rebuild_uids()
    open_binding.delay(binding_id)


def _create_binding(user, persona, preview: dict) -> BotBinding:
    """在一个事务里建 bot 账号、资料、实例、绑定与第一段会话。

    参数说明:
        user: 真实用户(绑定方)。
        persona: 选定的原型。
        preview: ``selection.build_preview`` 的结果(名字/城市/职业/年龄/头像)。

    返回参数:
        新建的 ``BotBinding``(带 ``instance``)。

    使用示例:
        ``binding = _create_binding(request.user, persona, preview)``(见 ``bind``)

    备注信息:
        bot 账号的手机号用保留前缀 ``bot-`` + 原型代号 + 随机串(≤20 字),密码不可用,
        且**永不被登录** —— 一旦有人登录拿到 WS 会话,「离线事件」这条触发链路就失效了。
    """
    bot_user = User.objects.create_user(phone=f"bot-{persona.slug[:6]}-{uuid.uuid4().hex[:8]}")
    today = timezone.localdate()
    Profile.objects.create(
        user=bot_user, nickname=preview["name"], gender=persona.gender,
        birthday=date(max(1900, today.year - int(preview["age"])), 6, 15),
        city=preview["city"], bio=preview["tagline"],
        # 状态停在 incomplete:bot 不进候选池,也不参与「资料完善度」统计
        status=ProfileStatus.INCOMPLETE,
    )
    instance = BotInstance.objects.create(
        user=bot_user, persona=persona, display_name=preview["name"],
        city=preview["city"], occupation=preview["occupation"],
        avatar_url=preview["avatar_url"],
    )
    binding = BotBinding.objects.create(user=user, instance=instance,
                                        status=BotBinding.Status.ACTIVE)
    BotSession.objects.create(binding=binding, seq=1)
    return binding


def _unbind(request) -> Response:
    """结束当前会话(DELETE /api/v1/bots/bind 的实现)。

    参数说明:
        request: DRF 请求对象,可选 ``purge`` / ``retire`` 查询参数。

    返回参数:
        204:已结束;403 + 40304:当前没有绑定。

    使用示例:
        ``return _unbind(request)``(见 ``bind`` 的 DELETE 分支)

    备注信息:
        ``purge=1`` 会真的清掉记忆,走「先登记待办行再删」的路径:待办行在**同一事务**里写
        (绑定行一删就查不到主键),提交后同步删一次,删不掉就留给 ``bot_memory_purge`` 重试
        —— 解绑是用户的主诉求,不能被记忆清理拖住,所以两种情况都回 204(与用户侧「清空记忆」
        不同:那个必须让用户看到 503)。清的是**两层**:Qdrant 里的长期记忆点(层 C)与该绑定
        留下的会话摘要(层 B,``BotSession.summary`` 就地清空,不删会话行),口径见
        ``docs/api/bot.md`` §4.0。
        ``retire=1`` 会把实例标成退休,名字随后可被复用。
    """
    binding = _active_binding(request.user)
    if binding is None:
        return _error(403, "还没有建立会话", error_codes.BOT_NOT_BOUND)
    purge_memory = str(request.query_params.get("purge", "")) in ("1", "true", "True")
    retire = str(request.query_params.get("retire", "")) in ("1", "true", "True")

    purge_id = None
    with transaction.atomic():
        binding.status = BotBinding.Status.CLOSED
        binding.save(update_fields=["status", "updated_at"])
        recovery.clear_binding_inbound(binding.pk)
        # 解绑一律推进记忆版本:在途轮次 / 抽取任务据此作废旧上下文与候选输出
        revisions.bump(binding.pk)
        if retire:
            instance = binding.instance
            instance.retired_at = timezone.now()
            instance.save(update_fields=["retired_at"])
        binding_id = binding.pk
        if purge_memory:
            # 与状态变更同一事务:绑定行还在,主键查得到,记忆清空这件事才留得下依据
            purge_ids = purge.register([binding_id], BotMemoryPurge.Reason.UNBIND_PURGE,
                                       user_id=request.user.pk)
            purge_id = purge_ids[0] if purge_ids else None
        transaction.on_commit(lambda: _after_unbind(binding_id))

    if purge_id is not None:
        # 解绑是主诉求:清记忆失败只记日志 + 交给任务重试(用户之后也能在记忆页再清一次)
        try:
            removed = purge.execute_id(purge_id)
            logger.info("解绑并清空记忆 binding=%s removed=%s", binding_id, removed)
        except memory.MemoryUnavailable as exc:
            logger.warning("解绑清记忆失败 binding=%s:%s", binding_id, exc)
            purge.retry_later(purge_id)
    return Response(status=204)


def _after_unbind(binding_id: int) -> None:
    """解绑提交后的收尾:重建 bot:uids 并排 IM 解绑。"""
    services.rebuild_uids()
    close_binding.delay(binding_id)


#: PATCH 的对外说明单独写一份:GET 与 PATCH 共用一个函数,描述里混着对方的内容会让
#: 「读开关」这条纯读接口看起来像会写审计。三层口径的原文在 ``docs/api/bot.md`` §4。
BINDING_PATCH_DESCRIPTION = """改两个开关,两个字段都可以单独提交。

- 关掉记忆(`memory_enabled=false`):**不生成**新摘要、**不注入**已有摘要、不检索也不抽取
  长期记忆;最近几轮对话照常带上(那不属于「记忆」:三层划分见 `docs/api/bot.md` §4);
- 开关只管「用不用」,**不删任何已有数据**;删除只走 `DELETE /bots/memories` 或解绑
  `DELETE /bots/bind?purge=1`,重新打开后之前的摘要与记忆点照旧可用;
- **每次真的改了记忆开关都留一条审计**(谁、何时、改成什么);提交与当前值相同不写行,
  客户端重试不会把审计刷成噪音。审计只给运营排查用,接口本身不返回;
- 关掉主动消息:不再发「6 小时没回」的问候。"""


@extend_schema(methods=["GET"], operation_id="bots_binding_read",
               responses={200: BotBindingReadSerializer})
@extend_schema(methods=["PATCH"], request=BotBindingPatchSerializer,
               responses={200: BotBindingStateSerializer},
               description=BINDING_PATCH_DESCRIPTION)
@api_view(["GET", "PATCH"])
def binding(request):
    """读两个开关的真值(GET)或改它们(PATCH)(/api/v1/bots/binding)。

    参数说明:
        request: DRF 请求对象。PATCH 的 body 见 ``BotBindingPatchSerializer``(两个字段都可选);
            GET 没有参数。

    返回参数:
        GET:200 ``{"memory_enabled", "proactive_enabled", "status"}``;
        PATCH:200 当前两个开关的状态;
        两者都是 403 + 40304:当前没有绑定。

    使用示例:
        ``self.client.get("/api/v1/bots/binding")``
        ``self.client.patch("/api/v1/bots/binding", {"memory_enabled": False}, format="json")``

    备注信息:
        GET 是**纯读**:只查一次库、不写库、不排任何任务(客户端读开关不必再用空 body 的
        PATCH 冒充读)。``status`` 取 ``BotBinding.status`` 原值,不做语义加工 ——
        ``active`` 之外的状态下 ``_active_binding`` 本来就取不到,所以这里实际恒为 ``active``。

        开关只管「用不用」,三层数据的分工见 ``docs/api/bot.md`` §4:A 当前会话上下文
        **不受**它控制,B 跨会话摘要与 C 长期记忆受控;关掉不删任何已有数据(删除只走
        ``DELETE /bots/memories`` 或解绑 ``?purge=1``)。关掉主动消息后
        ``proactive_checkin`` 不会再给这个 binding 发消息。PATCH 的完整口径见
        ``BINDING_PATCH_DESCRIPTION``。
    """
    binding = _active_binding(request.user)
    if binding is None:
        return _error(403, "还没有建立会话", error_codes.BOT_NOT_BOUND)
    if request.method == "GET":
        return Response({**_binding_switches(binding), "status": binding.status})
    serializer = BotBindingPatchSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    before_memory = binding.memory_opt_out
    if "memory_enabled" in data:
        binding.memory_opt_out = not bool(data["memory_enabled"])
    if "proactive_enabled" in data:
        binding.proactive_opt_out = not bool(data["proactive_enabled"])
    with transaction.atomic():
        binding.save(update_fields=["memory_opt_out", "proactive_opt_out", "updated_at"])
        if binding.memory_opt_out != before_memory:
            # 开关真的变了:版本 +1 并留一条审计(同一事务:要么都留痕,要么都不落地)
            revisions.bump(binding.pk)
            BotMemorySwitchEvent.objects.create(
                user_id=request.user.pk, binding_id=binding.pk,
                enabled=not binding.memory_opt_out)
    return Response(_binding_switches(binding))


@extend_schema(responses={200: BotStatusSerializer})
@api_view(["GET"])
def status(request):
    """绑定态、是否在线、是否正在生成(GET /api/v1/bots/status)。

    参数说明:
        request: DRF 请求对象。

    返回参数:
        200:``{"bound", "online", "reply_pending", "session_id"}``;
        403 + 40304:当前没有绑定。

    使用示例:
        ``self.client.get("/api/v1/bots/status")``

    备注信息:
        ``online`` 读的是 ``bot:online`` 集合(模型可用即在线),与心跳无关;
        ``reply_pending`` 只看有没有 ``pending`` / ``generating`` 的轮次。
    """
    binding = _active_binding(request.user)
    if binding is None:
        return _error(403, "还没有建立会话", error_codes.BOT_NOT_BOUND)
    online = binding.instance.user_id in services.online_bot_ids()
    pending = BotTurn.objects.filter(
        binding=binding, status__in=(BotTurn.Status.PENDING, BotTurn.Status.GENERATING)).exists()
    session = BotSession.objects.filter(binding=binding).order_by("-seq").first()
    return Response({
        "bound": True,
        "online": online,
        "reply_pending": pending,
        "session_id": session.pk if session else None,
    })


# --- 记忆(设计稿 §8.1:路径里不带 bot id,一个用户同时只有一个 active bot)---

MEMORY_PAGE_SIZE = 20
MEMORY_MAX_PAGE_SIZE = 100


def _memory_store_error():
    """记忆存储不可用时统一的 503 响应。

    返回参数:
        DRF 响应对象(503 + 中文说明)。

    使用示例:
        ``return _memory_store_error()``(见 ``memories`` / ``memory_detail``)

    备注信息:
        **不占业务码**:503 表达的是「现在读不到」,不是「你请求错了」,客户端重试即可。
        Qdrant 是自建内网存储(默认 ``127.0.0.1:6333``),这里按「自建数据库」而非
        第三方服务对待 —— 记忆只存在 Qdrant(设计稿 §0.2 明令不进 MySQL),
        要「读得到、删得掉」就只能在这一层同步访问它;调用带 2 秒超时,读不到就快速降级,
        绝不把聊天链路拖下水。
    """
    return _error(503, "记忆服务暂时不可用,请稍后再试")


@extend_schema(methods=["GET"], operation_id="bots_memories_list", parameters=[
    OpenApiParameter(name="limit", type=int, required=False,
                     description="每页条数,默认 20,上限 100"),
    OpenApiParameter(name="cursor", type=str, required=False,
                     description="上一页返回的 next_cursor,原样回传;首页不传"),
], responses={200: BotMemoryListSerializer})
@extend_schema(methods=["DELETE"], operation_id="bots_memories_clear", responses={204: None},
               description="清空当前会话的全部长期记忆与该绑定留下的跨会话摘要(立即生效,"
                           "不影响对话记录)")
@api_view(["GET", "DELETE"])
def memories(request):
    """列出(GET)或清空(DELETE)当前会话的长期记忆。

    参数说明:
        request: DRF 请求对象。GET 支持 ``limit`` / ``cursor`` 查询参数。

    返回参数:
        GET:200 ``{"items": [...], "next_cursor": ...}``;
        DELETE:204 已清空;
        403 + 40304 当前没有绑定;503 记忆存储暂时不可用。

    使用示例:
        ``self.client.get("/api/v1/bots/memories")``
        ``self.client.delete("/api/v1/bots/memories")``(见 ``bot/test_memory.py``)

    备注信息:
        DELETE 清的是**两层记忆**:Qdrant 里的长期记忆点(层 C)与该绑定留下的会话摘要
        (层 B,``BotSession.summary`` 就地清空);清空走 ``purge.clear_now``,待办行先落库,
        失败回 503 而删除意图留给后台重试(见 S4)。删除**立即生效**(下一轮就读不到),但
        **不删 ``BotTurn`` / ``BotSession`` 行** —— 对话记录是另一条保留策略(设计稿 §6.6)。
        响应里不出现内部打分、来源消息 id 与向量。
    """
    binding = _active_binding(request.user)
    if binding is None:
        return _error(403, "还没有建立会话", error_codes.BOT_NOT_BOUND)
    if request.method == "DELETE":
        try:
            removed, _row = purge.clear_now(
                binding, BotMemoryPurge.Reason.USER_CLEAR, user_id=request.user.pk)
        except memory.MemoryUnavailable:
            # 待办行已经落库(pending),后台任务会继续重试;这个用户现在必须知道「没删掉」
            return _memory_store_error()
        logger.info("用户清空记忆 user=%s binding=%s removed=%s",
                    request.user.pk, binding.pk, removed)
        return Response(status=204)

    try:
        limit = int(request.query_params.get("limit") or MEMORY_PAGE_SIZE)
    except (TypeError, ValueError):
        limit = MEMORY_PAGE_SIZE
    limit = max(1, min(MEMORY_MAX_PAGE_SIZE, limit))
    try:
        items, next_cursor = memory.list_memories(
            binding, limit=limit, cursor=request.query_params.get("cursor"))
    except memory.MemoryUnavailable:
        return _memory_store_error()
    return Response({
        "items": [{
            "id": item["id"],
            "kind": item["kind"],
            "content": item["content"],
            "salience": item["salience"],
            "pinned": item["pinned"],
            "created_at": item["created_at"],
        } for item in items],
        "next_cursor": next_cursor,
    })


@extend_schema(operation_id="bots_memories_delete", parameters=[
    OpenApiParameter(name="memory_id", type=str, location=OpenApiParameter.PATH,
                     description="记忆 id(Qdrant 点 id,UUID 字符串)"),
], responses={204: None})
@api_view(["DELETE"])
def memory_detail(request, memory_id: str):
    """删掉一条长期记忆(DELETE /api/v1/bots/memories/{memory_id})。

    参数说明:
        request: DRF 请求对象。
        memory_id: 记忆 id(字符串;Qdrant 点 id 是 UUID,设计稿里的 ``id: 7`` 只是示意)。

    返回参数:
        204:已删除;403 + 40304:当前没有绑定;404 + 40404:记忆不存在或不属于当前用户;
        503:记忆存储暂时不可用。

    使用示例:
        ``self.client.delete(f"/api/v1/bots/memories/{memory_id}")``

    备注信息:
        「不存在」与「别人的记忆」返回同一个 404 —— 分开回会变成「这个 id 存在」的
        信息泄漏。删除即时生效,下一轮拼 prompt 时就读不到了。
    """
    binding = _active_binding(request.user)
    if binding is None:
        return _error(403, "还没有建立会话", error_codes.BOT_NOT_BOUND)
    try:
        removed = memory.delete_memory(binding, memory_id)
    except memory.MemoryUnavailable:
        return _memory_store_error()
    if not removed:
        return _error(404, "没有这条记忆", error_codes.BOT_MEMORY_NOT_FOUND)
    logger.info("用户删除记忆 user=%s binding=%s memory=%s",
                request.user.pk, binding.pk, memory_id)
    return Response(status=204)


# --- 质量反馈(设计稿 §8.1 的最后一个用户侧接口)---

FEEDBACK_RATINGS = tuple(BotFeedback.Rating.values)


@extend_schema(request=BotFeedbackPostSerializer,
               responses={200: BotFeedbackResponseSerializer},
               description="对某一轮 bot 回复点赞 / 点踩;同一用户重复提交是更新(幂等)")
@api_view(["POST"])
def feedback(request):
    """对某一轮 bot 回复点赞 / 点踩(POST /api/v1/bots/feedback)。

    参数说明:
        request: DRF 请求对象。body 见 ``BotFeedbackPostSerializer``
            (``turn_id`` 必填、``rating`` 是 ``up`` / ``down``、``reason`` 可选 ≤200 字)。

    返回参数:
        200:``{"ok": true, "rating": "up"}``(新建与更新都是 200);
        403 + 40304:当前没有进行中的绑定(与 ``GET /bots/memories`` 同口径);
        404 + 40404:``turn_id`` 不存在,**或不属于当前用户的绑定**(两者不区分);
        422 + 42201:``rating`` 不是 ``up`` / ``down``,或那一轮不是 ``sent`` / ``skipped``
            (``pending`` / ``generating`` / ``deferred`` / ``failed`` / ``superseded``)。

    使用示例:
        ``self.client.post("/api/v1/bots/feedback",
        {"turn_id": 7, "rating": "up"}, format="json")``(见 ``bot/tests.py``)

    备注信息:
        1. **幂等键是 ``(turn, user)``**:``update_or_create`` 覆盖,不堆重复行 ——
           刷票改不了统计口径,也省得客户端为「是不是第一次」写分支;
        2. **只写 ``BotFeedback``**:不调模型、不排任务、不改 bot 行为。P3 的情绪阶梯调优
           是**之后按数据做**,不是实时反馈;
        3. 404 不区分「不存在」与「是别人的」:分开回就变成「这个 id 存在」的信息泄漏;
        4. 轮次状态用**白名单**(``sent`` / ``skipped``)而不是黑名单:以后加状态时
           默认是「不能评价」,不会因为漏配黑名单把没回过的轮次也放进来。
    """
    binding = _active_binding(request.user)
    if binding is None:
        return _error(403, "还没有建立会话", error_codes.BOT_NOT_BOUND)

    # rating 先查:序列化器里的 ChoiceField 只为导出 enum,取值不合法要回 422 而不是 400
    rating = str(request.data.get("rating") or "").strip()
    if rating not in FEEDBACK_RATINGS:
        return _error(422, "rating 只能是 up 或 down", error_codes.INVALID_PARAM)
    serializer = BotFeedbackPostSerializer(data=request.data)
    if not serializer.is_valid():
        return _error(422, "请求参数不合法:turn_id 必填且必须是整数", error_codes.INVALID_PARAM)
    turn_id = serializer.validated_data["turn_id"]
    reason = str(serializer.validated_data.get("reason") or "").strip()

    turn = BotTurn.objects.filter(pk=turn_id, binding=binding).first()
    if turn is None:
        return _error(404, "没有这一轮对话", error_codes.BOT_MEMORY_NOT_FOUND)
    if turn.status not in FEEDBACK_TURN_STATUSES:
        return _error(422, "这一轮还没有可评价的回复", error_codes.INVALID_PARAM)

    BotFeedback.objects.update_or_create(
        turn=turn, user=request.user,
        defaults={"binding": binding, "rating": rating, "reason": reason},
    )
    logger.info("用户反馈 user=%s binding=%s turn=%s rating=%s",
                request.user.pk, binding.pk, turn.pk, rating)
    return Response({"ok": True, "rating": rating})


# --- 轮次映射(把「这条 bot 消息」对到「哪一轮」,#618)---

TURN_PAGE_SIZE = 50
TURN_MAX_PAGE_SIZE = 200


def _turn_cursor(request):
    """取出 ``?cursor=`` 并解成 ``(created_at, 主键)``(没有游标返回 ``None``)。

    参数说明:
        request: DRF 请求对象。

    返回参数:
        ``(created_at, 主键)`` 或 ``None``(首页)。

    使用示例:
        ``before = _turn_cursor(request)``(见本模块 ``turns``)

    备注信息:
        参数名是 ``cursor``(与 ``GET /bots/memories`` 一致),内部仍复用
        ``config.cursor`` 的 ``(时间, 主键)`` 复合游标编码 —— 不用 ``before`` 是为了
        和记忆接口的客户端代码保持同一个参数名。坏游标由 ``decode_cursor`` 抛
        ``ValidationError``,全局异常处理会转成 400 与「请从第一页重新拉取」。
    """
    raw = str(request.query_params.get("cursor") or "").strip()
    if not raw:
        return None
    return decode_cursor(raw)


@extend_schema(operation_id="bots_turns_list", parameters=[
    OpenApiParameter(name="limit", type=int, required=False,
                     description="每页条数,默认 50,上限 200"),
    OpenApiParameter(name="cursor", type=str, required=False,
                     description="上一页返回的 next_cursor,原样回传;首页不传"),
], responses={200: BotTurnListSerializer},
    description="把 bot 消息 id 映射到轮次 id(只读,供点赞点踩;不返回任何消息内容)")
@api_view(["GET"])
def turns(request):
    """列出可评价的轮次(GET /api/v1/bots/turns)。

    参数说明:
        request: DRF 请求对象。支持 ``limit``(默认 50、上限 200)与 ``cursor``
            (上一页的 ``next_cursor``,原样回传)。

    返回参数:
        200 ``{"items": [{"turn_id", "bot_msg_id", "rating", "status"}], "next_cursor": ...}``;
        403 + 40304:当前没有进行中的绑定;
        400:游标不是本接口返回的那串东西(统一错误信封)。

    使用示例:
        ``self.client.get("/api/v1/bots/turns", {"limit": 2})``(见 ``bot/tests.py``)

    备注信息:
        1. **只返回能评价的轮次**:``bot_msg_id`` 非空且状态在
           ``FEEDBACK_TURN_STATUSES``(``sent`` / ``skipped``)—— 与 ``POST /bots/feedback``
           共用同一个常量,列表里出现的一定点得动;
        2. **一次查询**:``BotTurn`` 左连接**当前用户**的 ``BotFeedback``(``FilteredRelation``
           把条件写进 JOIN 的 ``ON``),评价跟着行一起取回,不做逐行回表;
           聊天页会反复调这个接口,N+1 会立刻变成慢查询;
        3. **只做 id 映射**:不返回 ``user_text`` / ``bot_text`` —— 内容已经在 IM 历史里,
           这里再给一份等于多开一条隐私出口;
        4. 按 ``created_at`` 倒序、游标分页:与 ``GET /bots/memories`` 同一种不透明游标,
           翻页期间插入新轮次也不会重复或漏行。
    """
    binding = _active_binding(request.user)
    if binding is None:
        return _error(403, "还没有建立会话", error_codes.BOT_NOT_BOUND)

    limit = int_param(request, "limit", default=TURN_PAGE_SIZE, minimum=1,
                      maximum=TURN_MAX_PAGE_SIZE)
    queryset = (
        BotTurn.objects
        # 左连接「我」的反馈:条件写在 JOIN 的 ON 上,别的用户的评价不会串进来,
        # 也不会因为某轮没有反馈而把这一行丢掉(LEFT JOIN)。
        .annotate(mine=FilteredRelation("feedback", condition=Q(feedback__user=request.user)))
        .filter(binding=binding, bot_msg_id__isnull=False,
                status__in=FEEDBACK_TURN_STATUSES)
        .annotate(rating=F("mine__rating"))
        .order_by("-created_at", "-pk")
    )
    before = _turn_cursor(request)
    if before is not None:
        queryset = apply_before(queryset, "created_at", before)
    rows = list(queryset.values("pk", "bot_msg_id", "rating", "status", "created_at")[:limit + 1])
    has_more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = None
    if has_more and rows:
        # 游标 = 本页最后一行的 (created_at, 主键);取出来就是为了它,不额外查库。
        last = rows[-1]
        next_cursor = encode_cursor(last["created_at"], last["pk"])
    return Response({
        "items": [{
            "turn_id": row["pk"],
            "bot_msg_id": row["bot_msg_id"],
            "rating": row["rating"],
            "status": row["status"],
        } for row in rows],
        "next_cursor": next_cursor,
    })
