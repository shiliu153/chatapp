"""模型配置的运营页(``/ops/bots/models/``):列表、编辑、启停、设默认、测试连接。

**密钥永不回显**:页面只显示 ``crypto.mask_secret`` 的指纹,编辑框留空表示「不改 key」。
测试连接不在响应路径里调模型 —— 只入队一次 ``probe_llm``,结果写进 Redis 后回到列表看
「健康」列(``AGENTS.md`` 的「响应路径禁止第三方调用」对运营页同样成立)。

设计要点:
    1. **只做后台**:用户侧没有任何模型选择入口,``GET /api/v1/bots`` 只回 ``llm_available``;
    2. **默认唯一在代码里保证**:MySQL 不建条件唯一索引,``bot_model_default`` 先清后设;
    3. **每次变更留痕**:``updated_by`` + 一行结构化日志(操作人、动作、配置 id、改了哪些字段),
       密钥本身永远不进日志。

关联文档:
    - 设计与决策:docs/superpowers/specs/2026-12-03-emotion-bot-design.md(§8.7、§10.3)

文件信息:
    文件名称          bot/ops_views.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-03        shiliu153          感情 bot P0:模型配置运维页
    2026-12-06        shiliu153          感情 bot P1:记忆 / 危机 / 破甲三个页面
"""

import logging

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render, reverse
from django.views.decorators.http import require_POST

from ops.decorators import staff_required

from . import crypto, services
from .models import BotModelConfig
from .tasks import probe_llm

logger = logging.getLogger(__name__)

# 页面上可编辑的字段(密钥单独处理:空值表示「不改」)
EDITABLE_NUMBERS = ("temperature", "max_output_tokens")


def _audit(request, action: str, config: BotModelConfig, changed: str = "") -> None:
    """写一行模型配置变更日志。

    参数说明:
        request: Django 请求对象(取操作人)。
        action: 动作名(``save`` / ``toggle`` / ``default`` / ``probe``)。
        config: 被改的配置。
        changed: 改了哪些字段(逗号分隔);密钥只记「改了」不记内容。

    返回参数:
        无返回值。

    使用示例:
        ``_audit(request, "toggle", config, "enabled=False")``(本模块各视图)

    备注信息:
        不落库(十张表里没有审计表),靠 ``updated_by`` 与日志两侧对照;
        需要更强的可追溯时再单开审计表。
    """
    logger.info("bot 模型配置变更 operator=%s action=%s config=%s changed=%s",
                getattr(request.user, "pk", None), action, config.pk, changed or "-")


@staff_required
def bot_models(request):
    """模型配置列表与编辑页(GET /ops/bots/models/)。

    参数说明:
        request: Django 请求对象。

    返回参数:
        渲染后的整页。

    使用示例:
        ``self.client.get("/ops/bots/models/")``(见 ``bot/tests.py``)

    备注信息:
        「健康」列读的是 Redis 里的探针结果,不在这里发起任何网络请求。
    """
    configs = list(BotModelConfig.objects.all().order_by("-is_default", "-updated_at"))
    rows = []
    for config in configs:
        rows.append({
            "config": config,
            "key_mask": crypto.mask_secret(config.chat_api_key_cipher),
            "available": services.llm_available(config),
            "breaker": services.breaker_open(config.pk),
        })
    return render(request, "bot/models.html", {
        "rows": rows,
        "has_secret_key": crypto.has_secret_key(),
        "bot_enabled": services.globally_enabled(),
    })


@require_POST
@staff_required
def bot_model_save(request):
    """新增或更新一条模型配置(POST /ops/bots/models/save)。

    参数说明:
        request: Django 请求对象;POST 字段 ``base_url`` / ``model`` 必填,
            ``api_key``(留空表示不改)、``provider``、``temperature``、
            ``max_output_tokens`` 可选。

    返回参数:
        重定向回列表页(PRG),结果通过 ``messages`` 展示。

    使用示例:
        ``self.client.post("/ops/bots/models/save", {"base_url": ..., "model": ...})``

    备注信息:
        缺 ``BOT_SECRET_KEY`` 时拒绝写入 —— 不允许存明文。同一个
        ``(base_url, model)`` 组合存在就更新那一行,不产生重复配置。
    """
    base_url = str(request.POST.get("base_url", "")).strip().rstrip("/")
    model = str(request.POST.get("model", "")).strip()
    if not base_url or not model:
        messages.error(request, "base_url 与模型 id 都不能为空")
        return redirect("ops:bot_models")
    api_key = str(request.POST.get("api_key", "")).strip()
    if api_key and not crypto.has_secret_key():
        messages.error(request, "BOT_SECRET_KEY 未配置,无法加密密钥;请先在 .env 里配好")
        return redirect("ops:bot_models")

    with transaction.atomic():
        config = (BotModelConfig.objects
                  .filter(chat_base_url=base_url, chat_model=model)
                  .order_by("-updated_at").first())
        created = config is None
        if config is None:
            config = BotModelConfig(chat_base_url=base_url, chat_model=model)
        config.provider = str(request.POST.get("provider") or "openai_compatible").strip()
        if api_key:
            config.chat_api_key_cipher = crypto.encrypt_secret(api_key)
        for field in EDITABLE_NUMBERS:
            raw = str(request.POST.get(field, "")).strip()
            if raw:
                try:
                    setattr(config, field, float(raw) if field == "temperature" else int(raw))
                except ValueError:
                    messages.error(request, f"{field} 不是合法数字:{raw}")
                    return redirect("ops:bot_models")
        config.updated_by = request.user
        config.save()

    changed = "created" if created else "updated"
    if api_key:
        changed += ",key"
    _audit(request, "save", config, changed)
    messages.success(request, f"已保存配置 #{config.pk}({config.chat_model})")
    return redirect("ops:bot_models")


@require_POST
@staff_required
def bot_model_toggle(request, config_id: int):
    """启用或停用一条配置(POST /ops/bots/models/<config_id>/toggle)。

    参数说明:
        request: Django 请求对象。
        config_id: 配置主键。

    返回参数:
        重定向回列表页。

    使用示例:
        ``self.client.post(f"/ops/bots/models/{config.pk}/toggle")``

    备注信息:
        停用后 ``llm_available`` 立刻为 False,探针下一次会把 ``bot:online`` 刷成空,
        前端随即显示离线 —— 不需要发版。
    """
    config = get_object_or_404(BotModelConfig, pk=config_id)
    config.enabled = not config.enabled
    config.updated_by = request.user
    config.save(update_fields=["enabled", "updated_by", "updated_at"])
    _audit(request, "toggle", config, f"enabled={config.enabled}")
    services.refresh_online()
    messages.success(request, f"配置 #{config.pk} 已{'启用' if config.enabled else '停用'}")
    return redirect("ops:bot_models")


@require_POST
@staff_required
def bot_model_default(request, config_id: int):
    """把一条配置设为默认(POST /ops/bots/models/<config_id>/default)。

    参数说明:
        request: Django 请求对象。
        config_id: 配置主键。

    返回参数:
        重定向回列表页。

    使用示例:
        ``self.client.post(f"/ops/bots/models/{config.pk}/default")``

    备注信息:
        先清掉其他行的 ``is_default`` 再设 —— MySQL 的条件唯一约束不生效,
        「只有一条默认」只能在这里保证。
    """
    config = get_object_or_404(BotModelConfig, pk=config_id)
    with transaction.atomic():
        BotModelConfig.objects.exclude(pk=config.pk).update(is_default=False)
        config.is_default = True
        config.updated_by = request.user
        config.save(update_fields=["is_default", "updated_by", "updated_at"])
    _audit(request, "default", config)
    services.refresh_online()
    messages.success(request, f"配置 #{config.pk} 已设为默认")
    return redirect("ops:bot_models")


@require_POST
@staff_required
def bot_model_test(request, config_id: int):
    """排一次模型探针(POST /ops/bots/models/<config_id>/test)。

    参数说明:
        request: Django 请求对象。
        config_id: 配置主键。

    返回参数:
        重定向回列表页(结果异步出现在「健康」列)。

    使用示例:
        ``self.client.post(f"/ops/bots/models/{config.pk}/test")``

    备注信息:
        只入队 ``probe_llm``,请求路径里**不**调模型 —— 第三方抖动不该让运营页转圈,
        也不该让运维以为「页面卡了就是模型挂了」。
    """
    config = get_object_or_404(BotModelConfig, pk=config_id)
    probe_llm.delay(config.pk)
    _audit(request, "probe", config)
    messages.success(request, f"已排入探针任务(配置 #{config.pk}),几秒后看「健康」列")
    return redirect("ops:bot_models")


# --- 记忆、危机与破甲三个页面(设计稿 §10.3:运营必看,但都不进 prompt)---

#: 运营页一次最多展示多少条(再多的请按绑定筛选)
OPS_PAGE_LIMIT = 100
#: 记忆页一次最多列几条
OPS_MEMORY_LIMIT = 200


def _binding_candidates(request):
    """按 ``binding`` / ``user`` 过滤出待查看的绑定(最多 50 条)。

    参数说明:
        request: Django 请求对象,支持 ``binding``(绑定 id)与 ``user``(账号 id 或手机号)。

    返回参数:
        ``(绑定列表, 选中的那一条或 None)``。

    使用示例:
        ``bindings, selected = _binding_candidates(request)``(见 ``bot_memories``)

    备注信息:
        不给参数时返回空列表:记忆内容属于隐私,运营页**不该默认把所有人的记忆
        列出来**,必须显式指定一个绑定。
    """
    from django.db.models import Q

    from config.params import optional_id

    from .models import BotBinding

    binding_id = optional_id(request.GET.get("binding"))
    user_key = str(request.GET.get("user") or "").strip()
    queryset = BotBinding.objects.select_related("user", "instance").order_by("-created_at")
    if binding_id:
        queryset = queryset.filter(pk=binding_id)
    elif user_key:
        if user_key.isdigit():
            queryset = queryset.filter(Q(user_id=int(user_key)) | Q(user__phone=user_key))
        else:
            queryset = queryset.filter(user__phone=user_key)
    else:
        return [], None
    rows = list(queryset[:50])
    selected = rows[0] if binding_id and rows else None
    return rows, selected


@staff_required
def bot_memories(request):
    """记忆查看 / 删除页(GET /ops/bots/memories/)。

    参数说明:
        request: Django 请求对象,支持 ``binding``(绑定 id)与 ``user``(账号 id / 手机号)。

    返回参数:
        渲染后的整页;``binding`` 命中时列出该绑定的记忆与画像。

    使用示例:
        ``self.client.get(f"/ops/bots/memories/?binding={binding.pk}")``

    备注信息:
        记忆只存在 Qdrant(设计稿 §0.2),所以这一页是**唯一**能看到记忆原文的入口 ——
        也正因如此它只给运营,且必须显式指定绑定。Qdrant 不可用时页面照常打开,
        只是记忆区显示「暂时读不到」。
    """
    from . import memory

    bindings, selected = _binding_candidates(request)
    rows: list[dict] = []
    card: dict | None = None
    store_error = False
    if selected is not None:
        try:
            items, _ = memory.list_memories(selected, limit=OPS_MEMORY_LIMIT)
            rows = items
            card = memory.load_card(selected)
        except memory.MemoryUnavailable:
            store_error = True
    return render(request, "bot/memories.html", {
        "bindings": bindings,
        "selected": selected,
        "rows": rows,
        "card": card,
        "store_error": store_error,
        "query": request.GET.get("binding") or request.GET.get("user") or "",
    })


@require_POST
@staff_required
def bot_memory_delete(request, binding_id: int, memory_id: str):
    """删掉某条记忆(POST /ops/bots/memories/<binding_id>/<memory_id>/delete)。

    参数说明:
        request: Django 请求对象。
        binding_id: 绑定主键(URL 里带,避免「删到了别人的记忆」)。
        memory_id: Qdrant 点 id。

    返回参数:
        重定向回记忆页(PRG)。

    使用示例:
        ``self.client.post(f"/ops/bots/memories/{binding.pk}/{point_id}/delete")``

    备注信息:
        运营删记忆是**用户请求的补救动作**(例如用户要求清掉某件事),所以走真删除而不是
        「标过期」:用户看到的就是「没了」。每次删除都留一行结构化日志。
    """
    from . import memory
    from .models import BotBinding

    binding = get_object_or_404(BotBinding, pk=binding_id)
    try:
        removed = memory.delete_memory(binding, memory_id)
    except memory.MemoryUnavailable:
        messages.error(request, "记忆服务暂时不可用,删除未生效")
        return redirect(f"{reverse('ops:bot_memories')}?binding={binding.pk}")
    logger.info("运营删除记忆 operator=%s binding=%s memory=%s removed=%s",
                getattr(request.user, "pk", None), binding.pk, memory_id, removed)
    if removed:
        messages.success(request, "已删除这条记忆")
    else:
        messages.error(request, "没有这条记忆(可能已被删除)")
    return redirect(f"{reverse('ops:bot_memories')}?binding={binding.pk}")


@require_POST
@staff_required
def bot_memory_clear(request, binding_id: int):
    """清空某个绑定的全部记忆(POST /ops/bots/memories/<binding_id>/clear)。

    参数说明:
        request: Django 请求对象,可选 ``reason``(写进审计日志)。
        binding_id: 绑定主键。

    返回参数:
        重定向回记忆页(PRG)。

    使用示例:
        ``self.client.post(f"/ops/bots/memories/{binding.pk}/clear", {"reason": "用户要求"})``

    备注信息:
        清空是不可恢复的(记忆不进备份的 MySQL),所以必须写明原因 —— 审计日志里
        没有原因的清空,事后无法判断是用户要求还是运营误点。
    """
    from . import memory
    from .models import BotBinding

    binding = get_object_or_404(BotBinding, pk=binding_id)
    reason = str(request.POST.get("reason", "")).strip()[:200]
    try:
        removed = memory.clear(binding)
    except memory.MemoryUnavailable:
        messages.error(request, "记忆服务暂时不可用,清空未生效")
        return redirect(f"{reverse('ops:bot_memories')}?binding={binding.pk}")
    logger.info("运营清空记忆 operator=%s binding=%s removed=%s reason=%s",
                getattr(request.user, "pk", None), binding.pk, removed, reason or "-")
    messages.success(request, f"已清空 {removed} 条记忆")
    return redirect(f"{reverse('ops:bot_memories')}?binding={binding.pk}")


@staff_required
def bot_crisis(request):
    """危机事件页(GET /ops/bots/crisis/):默认只看未处理。

    参数说明:
        request: Django 请求对象,支持 ``status``(``pending`` / ``handled`` / ``all``)。

    返回参数:
        渲染后的整页(最多 ``OPS_PAGE_LIMIT`` 条)。

    使用示例:
        ``self.client.get("/ops/bots/crisis/?status=all")``

    备注信息:
        危机事件**永不进 prompt**,也不会回显给用户:它只回答运营的两个问题 ——
        「谁需要我关注」「处理过没有」。命中词只在这页可见。
    """
    from .models import BotCrisisEvent

    status = str(request.GET.get("status") or "pending")
    queryset = BotCrisisEvent.objects.select_related("binding__user", "turn").order_by(
        "-created_at", "-id")
    if status == "pending":
        queryset = queryset.filter(handled_at__isnull=True)
    elif status == "handled":
        queryset = queryset.filter(handled_at__isnull=False)
    return render(request, "bot/crisis.html", {
        "events": list(queryset[:OPS_PAGE_LIMIT]),
        "status": status,
        "pending_count": BotCrisisEvent.objects.filter(handled_at__isnull=True).count(),
    })


@require_POST
@staff_required
def bot_crisis_handle(request, event_id: int):
    """把一条危机事件标记为已处理(POST /ops/bots/crisis/<event_id>/handle)。

    参数说明:
        request: Django 请求对象。
        event_id: 事件主键。

    返回参数:
        重定向回列表页(PRG)。

    使用示例:
        ``self.client.post(f"/ops/bots/crisis/{event.pk}/handle")``

    备注信息:
        只记「谁在什么时候处理过」,不记录处理过程:过程属于线下判断,
        把它塞进一个备注框只会得到「已处理」三个字。
    """
    from django.utils import timezone as dj_timezone

    from .models import BotCrisisEvent

    event = get_object_or_404(BotCrisisEvent, pk=event_id)
    if event.handled_at is None:
        event.handled_at = dj_timezone.now()
        event.handled_by = request.user
        event.save(update_fields=["handled_at", "handled_by"])
    logger.info("运营处理危机事件 operator=%s event=%s", getattr(request.user, "pk", None),
                event.pk)
    messages.success(request, f"事件 #{event.pk} 已标记为已处理")
    return redirect("ops:bot_crisis")


@staff_required
def bot_probes(request):
    """破甲事件页(GET /ops/bots/probes/):按时间倒序抽检用。

    参数说明:
        request: Django 请求对象,支持 ``binding``(绑定 id)过滤。

    返回参数:
        渲染后的整页(最多 ``OPS_PAGE_LIMIT`` 条)。

    使用示例:
        ``self.client.get("/ops/bots/probes/")``

    备注信息:
        破甲事件是**人设稳定性**的信号:某个 binding 反复试探,说明 pua / 套设定的
        人在持续攻击;某类试探集中出现,说明模板要补词表。
    """
    from config.params import optional_id

    from .models import BotProbeEvent

    binding_id = optional_id(request.GET.get("binding"))
    queryset = BotProbeEvent.objects.select_related("binding__user", "turn").order_by(
        "-created_at", "-id")
    if binding_id:
        queryset = queryset.filter(binding_id=binding_id)
    return render(request, "bot/probes.html", {
        "events": list(queryset[:OPS_PAGE_LIMIT]),
        "binding_id": binding_id,
    })
