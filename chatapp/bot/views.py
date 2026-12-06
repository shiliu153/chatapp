"""用户侧 bot 接口:发现页推荐、绑定/解绑、开关与状态。

**一个用户同时只有一个 active bot**,所以路径里不带 id(``/bots/bind`` 而不是
``/bots/{id}/bind``)。消息不走这里 —— 必须走 IM WS,否则同一段对话会有两套落库路径。

设计要点:
    1. **预览与绑定同源**:两者都走 ``selection.build_preview`` 的同一天 seed,
       所以「点开卡片看到谁,进去就是谁」;
    2. **绑定是同步的**:``/bind`` 内建 ``User`` / ``Profile`` / ``BotInstance`` /
       ``BotBinding``,并同步调 ``im/tasks.py`` 的 helper 建 IM 账号与配对;IM 失败整笔回滚
       并返回 503(客户端可重试),不让「绑定成功但发不出消息」出现;
    3. **不碰第三方**:响应路径只写库 + 调 imserver 内部 API,不调模型、不碰 Qdrant。

注意事项:
    绑定行上的两个开关对外叫 ``memory_enabled`` / ``proactive_enabled``(正向语义),
    库里存的是 ``*_opt_out``(默认关闭 = 开着),转换只在 ``binding`` 视图里做。

关联文档:
    - 接口契约:docs/api/bot.md
    - 设计与决策:docs/superpowers/specs/2026-12-03-emotion-bot-design.md(§8.1)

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
"""

import logging
import uuid
from datetime import date

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.decorators import api_view
from rest_framework.response import Response

from config import error_codes
from im import tasks as im_tasks
from users.models import Profile, ProfileStatus

from . import selection, services
from .models import BotBinding, BotInstance, BotPersona, BotSession, BotTurn
from .serializers import (BotBindRequestSerializer, BotBindResponseSerializer,
                          BotBindingPatchSerializer, BotBindingStateSerializer,
                          BotRecommendedSerializer, BotStatusSerializer)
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
    config = services.default_config()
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
                     description="同时清空记忆(默认只结束会话)"),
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
        ``purge=1`` 现在只是**占位**:记忆存在 Qdrant(P1 才有),没有记忆可清时
        按「已清空」返回,不报错。``retire=1`` 会把实例标成退休,名字随后可被复用。
    """
    binding = _active_binding(request.user)
    if binding is None:
        return _error(403, "还没有建立会话", error_codes.BOT_NOT_BOUND)
    purge = str(request.query_params.get("purge", "")) in ("1", "true", "True")
    retire = str(request.query_params.get("retire", "")) in ("1", "true", "True")

    with transaction.atomic():
        binding.status = BotBinding.Status.CLOSED
        binding.save(update_fields=["status", "updated_at"])
        if retire:
            instance = binding.instance
            instance.retired_at = timezone.now()
            instance.save(update_fields=["retired_at"])
        binding_id = binding.pk
        transaction.on_commit(lambda: _after_unbind(binding_id))

    if purge:
        # P1 接 Qdrant 之后在这里删记忆;当前没有记忆表,按「已清空」处理
        logger.info("解绑并清空记忆(当前无记忆存储)binding=%s", binding_id)
    return Response(status=204)


def _after_unbind(binding_id: int) -> None:
    """解绑提交后的收尾:重建 bot:uids 并排 IM 解绑。"""
    services.rebuild_uids()
    close_binding.delay(binding_id)


@extend_schema(request=BotBindingPatchSerializer, responses={200: BotBindingStateSerializer})
@api_view(["PATCH"])
def binding(request):
    """改两个开关:长期记忆与主动消息(PATCH /api/v1/bots/binding)。

    参数说明:
        request: DRF 请求对象,body 见 ``BotBindingPatchSerializer``(两个字段都可选)。

    返回参数:
        200:当前两个开关的状态;403 + 40304:当前没有绑定。

    使用示例:
        ``self.client.patch("/api/v1/bots/binding", {"memory_enabled": False}, format="json")``

    备注信息:
        关掉记忆不会删已有记忆,只是不再抽取、不再检索;关掉主动消息后
        ``proactive_checkin`` 不会再给这个 binding 发消息。
    """
    binding = _active_binding(request.user)
    if binding is None:
        return _error(403, "还没有建立会话", error_codes.BOT_NOT_BOUND)
    serializer = BotBindingPatchSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    if "memory_enabled" in data:
        binding.memory_opt_out = not bool(data["memory_enabled"])
    if "proactive_enabled" in data:
        binding.proactive_opt_out = not bool(data["proactive_enabled"])
    binding.save(update_fields=["memory_opt_out", "proactive_opt_out", "updated_at"])
    return Response({
        "memory_enabled": not binding.memory_opt_out,
        "proactive_enabled": not binding.proactive_opt_out,
    })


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
