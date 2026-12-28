"""感情 bot 的运营页:模型配置、记忆、危机、破甲,以及只读的成本看板(``/ops/bots/usage/``)。

**密钥永不回显**:页面只显示 ``crypto.mask_secret`` 的指纹,编辑框留空表示「不改 key」。
测试连接不在响应路径里调模型 —— 只入队一次 ``probe_llm``,结果写进 Redis 后回到列表看
「健康」列(``AGENTS.md`` 的「响应路径禁止第三方调用」对运营页同样成立)。

设计要点:
    1. **只做后台**:用户侧没有任何模型选择入口,``GET /api/v1/bots`` 只回 ``llm_available``;
    2. **默认唯一在代码里保证**:MySQL 不建条件唯一索引,``bot_model_default`` 先清后设;
    3. **每次变更留痕**:``updated_by`` + 一行结构化日志(操作人、动作、配置 id、改了哪些字段、
       判定用的权限点、拒绝原因),密钥本身永远不进日志;
    4. **成本看板只读**:``/ops/bots/usage/`` 与 ``manage.py bot_usage_report`` 共用本模块里的
       取数与成本展示口径,既不写库也不碰 ``bot/tasks.py``(那是回复链路,改它等于改 bot 行为);
    5. **权限按职责分离**:模型四件事(保存 / 启停 / 设默认 / 测试连接)要 ``bot.manage_model``,
       记忆三个视图要 ``bot.view_memory``,两者互不蕴含 —— 能改模型出站地址不等于能读用户的
       长期记忆(代码安全审查 §S8)。列表页仍只要求运营台准入:它只显示掩码后的密钥。
    6. **出站地址入库前过守卫**:白名单 + SSRF 判定在 ``bot/outbound.py``,被拒时回 400 并把
       允许的名单写进提示;真正发请求前 ``bot/agent/models.py`` 还会再判一次。

注意事项:
    成本列在单价未配置时写「未配置单价」而不是 ``0.00``:把「没算」显示成 0 会被读成「免费」。
    白名单未配置时保存会直接 400(fail-closed),上线前必须先配 ``BOT_LLM_ALLOWED_HOSTS``,
    否则模型配置改不动、探针也不发请求 —— 见 docs/ops/bot-model.md。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§8.7、§9.3、§10.3)
    - 运维口径:docs/ops/capacity-and-reliability.md(成本看板与告警建议)
    - 权限与出站白名单:docs/ops/bot-model.md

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
    2026-12-06        shiliu153          感情 bot P3:只读成本看板 /ops/bots/usage/
    2026-12-11        shiliu153          运营清空记忆改走清空待办表(可重试)
"""

import logging

from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render, reverse
from django.views.decorators.http import require_POST

from ops import charts
from ops.decorators import staff_permission, staff_required

from . import crypto, outbound, routing, services
from .models import BotEmbeddingConfig, BotModelConfig
from .tasks import probe_embedding, probe_llm

logger = logging.getLogger(__name__)

# 页面上可编辑的字段(密钥单独处理:空值表示「不改」)
EDITABLE_NUMBERS = ("temperature", "max_output_tokens")


#: 模型四件事(保存 / 启停 / 设默认 / 测试连接)用的权限点
PERM_MANAGE_MODEL = "bot.manage_model"
#: 记忆查看(含删除 / 清空)用的权限点
PERM_VIEW_MEMORY = "bot.view_memory"


def _audit(request, action: str, config: BotModelConfig | None = None, changed: str = "",
           reason: str = "", perm: str = "", extra: str = "") -> None:
    """写一行运营动作日志(办成的与拒绝的都走这里)。

    参数说明:
        request: Django 请求对象(取操作人)。
        action: 动作名(``save`` / ``save-rejected`` / ``toggle`` / ``default`` / ``probe`` /
            ``probe-rejected`` / ``memories`` / ``memory-delete`` / ``memory-clear``)。
        config: 被改的配置;拒绝时可能还没有配置行,允许 ``None``。
        changed: 改了哪些字段(逗号分隔);密钥只记「改了」不记内容。
        reason: 拒绝原因(``bot/outbound.py`` 的 ``REASON_*`` 短码);成功时留空。
        perm: 本次动作的权限点,便于与 ``ops.audit`` 的授权日志按 operator 对照。
        extra: 额外上下文(如 ``binding=12``),原样拼进日志。

    返回参数:
        无返回值。

    使用示例:
        ``_audit(request, "toggle", config, f"enabled={config.enabled}", perm=PERM_MANAGE_MODEL)``
        (本模块各视图)

    备注信息:
        不落库(十张表里没有审计表),靠 ``updated_by`` 与日志两侧对照;
        **拒绝也要留痕**:只有成功的日志会让「谁试图把地址改成内网」这件事凭空消失。
        需要更强的可追溯时再单开审计表。
    """
    logger.info(
        "bot 运营动作 operator=%s action=%s config=%s perm=%s changed=%s reason=%s %s",
        getattr(request.user, "pk", None), action,
        getattr(config, "pk", None) if config is not None else "-",
        perm or "-", changed or "-", reason or "-", extra,
    )


def _models_context(request, error: str = "") -> dict:
    """拼模型配置页的上下文(列表行、密钥掩码、健康、总开关)。

    参数说明:
        request: Django 请求对象(取「能不能管模型」用于隐藏操作按钮)。
        error: 非空的错误提示;有值时由调用方用 400 渲染同一页。

    返回参数:
        渲染 ``bot/models.html`` 用的上下文字典。

    使用示例:
        ``return render(request, "bot/models.html", _models_context(request), status=400)``
        (见 ``bot_model_save`` 的拒绝分支)

    备注信息:
        抽出来是为了「拒绝时也要给运营看到列表与允许的名单」:返一个裸 400 白页会让人以为
        运营台挂了,而这里能顺手看到该改哪个配置。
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
    return {
        "rows": rows,
        "has_secret_key": crypto.has_secret_key(),
        "bot_enabled": services.globally_enabled(),
        "can_manage": request.user.has_perm(PERM_MANAGE_MODEL),
        "allowed_hosts": outbound.allowlist_text(),
        "error": error,
    }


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
        本页只要求运营台准入(不是 ``bot.manage_model``):它显示的密钥是掩码,
        而操作按钮按权限隐藏 —— 没有权限的人点进来只是「看得到、改不动」。
    """
    return render(request, "bot/models.html", _models_context(request))


@require_POST
@staff_permission(PERM_MANAGE_MODEL)
def bot_model_save(request):
    """新增或更新一条模型配置(POST /ops/bots/models/save)。

    参数说明:
        request: Django 请求对象;POST 字段 ``base_url`` / ``model`` 必填,
            ``api_key``(留空表示不改)、``provider``、``temperature``、
            ``max_output_tokens`` 可选。

    返回参数:
        重定向回列表页(PRG),结果通过 ``messages`` 展示;``base_url`` 被出站守卫拒绝时
        用 400 渲染同一页并给出原因(含允许的主机名)。

    使用示例:
        ``self.client.post("/ops/bots/models/save", {"base_url": ..., "model": ...})``

    备注信息:
        缺 ``BOT_SECRET_KEY`` 时拒绝写入 —— 不允许存明文。同一个
        ``(base_url, model)`` 组合存在就更新那一行,不产生重复配置。
        权限点 ``bot.manage_model``;``base_url`` 必须过 ``bot/outbound.py`` 的
        白名单 + SSRF 判定(未配置白名单时 fail-closed)。
    """
    base_url = str(request.POST.get("base_url", "")).strip().rstrip("/")
    model = str(request.POST.get("model", "")).strip()
    if not base_url or not model:
        messages.error(request, "base_url 与模型 id 都不能为空")
        return redirect("ops:bot_models")
    try:
        outbound.validate_base_url(base_url)
    except outbound.OutboundRejected as exc:
        _audit(request, "save-rejected", None, f"base_url={base_url}", reason=exc.reason,
               perm=PERM_MANAGE_MODEL)
        return render(request, "bot/models.html", _models_context(request, error=exc.message),
                      status=400)
    api_key = str(request.POST.get("api_key", "")).strip()
    if api_key and not crypto.has_secret_key():
        messages.error(request, "BOT_SECRET_KEY 未配置,无法加密密钥;请先在 .env 里配好")
        return redirect("ops:bot_models")
    raw_scope = str(request.POST.get("data_scope", "")).strip()
    normalized_scope = ""
    if raw_scope:
        normalized_scope, scope_error = routing.normalize_data_scope(raw_scope)
        if scope_error:
            messages.error(request, scope_error)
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
        if raw_scope:
            config.data_scope = normalized_scope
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
    _audit(request, "save", config, changed, perm=PERM_MANAGE_MODEL)
    messages.success(request, f"已保存配置 #{config.pk}({config.chat_model})")
    return redirect("ops:bot_models")


@require_POST
@staff_permission(PERM_MANAGE_MODEL)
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
    _audit(request, "toggle", config, f"enabled={config.enabled}", perm=PERM_MANAGE_MODEL)
    services.refresh_online()
    messages.success(request, f"配置 #{config.pk} 已{'启用' if config.enabled else '停用'}")
    return redirect("ops:bot_models")


@require_POST
@staff_permission(PERM_MANAGE_MODEL)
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
    _audit(request, "default", config, perm=PERM_MANAGE_MODEL)
    services.refresh_online()
    messages.success(request, f"配置 #{config.pk} 已设为默认")
    return redirect("ops:bot_models")


@require_POST
@staff_permission(PERM_MANAGE_MODEL)
def bot_model_test(request, config_id: int):
    """排一次模型探针(POST /ops/bots/models/<config_id>/test)。

    参数说明:
        request: Django 请求对象。
        config_id: 配置主键。

    返回参数:
        重定向回列表页(结果异步出现在「健康」列);该配置的出站目的地被守卫拒绝时
        用 400 渲染同一页,并且**不入队**任何探针任务。

    使用示例:
        ``self.client.post(f"/ops/bots/models/{config.pk}/test")``

    备注信息:
        只入队 ``probe_llm``,请求路径里**不**调模型 —— 第三方抖动不该让运营页转圈,
        也不该让运维以为「页面卡了就是模型挂了」。
        入队前先过出站守卫(与保存同一份判定):库里的地址若已被改成内网/不在白名单,
        探针任务里的守卫也会拒绝,但那要等 worker 跑完才看得见;在这里先挡能立刻给出原因。
    """
    config = get_object_or_404(BotModelConfig, pk=config_id)
    try:
        outbound.validate_base_url(config.chat_base_url)
    except outbound.OutboundRejected as exc:
        _audit(request, "probe-rejected", config, reason=exc.reason, perm=PERM_MANAGE_MODEL)
        return render(request, "bot/models.html", _models_context(request, error=exc.message),
                      status=400)
    probe_llm.delay(config.pk)
    _audit(request, "probe", config, perm=PERM_MANAGE_MODEL)
    messages.success(request, f"已排入探针任务(配置 #{config.pk}),几秒后看「健康」列")
    return redirect("ops:bot_models")


# --- embedding 配置(向量检索的 4C8G 入口;权限与模型配置同一套 ``bot.manage_model``)---

def _embedding_context(request, error: str = "") -> dict:
    """拼 embedding 配置页的上下文(配置行、密钥掩码、白名单、权限)。

    参数说明:
        request: Django 请求对象。
        error: 非空时在页面上展示的错误提示。

    返回参数:
        渲染 ``bot/embedding.html`` 的上下文字典。
    """
    rows = []
    for config in BotEmbeddingConfig.objects.all().order_by("-is_default", "-updated_at"):
        rows.append({"config": config,
                     "key_mask": crypto.mask_secret(config.api_key_cipher)})
    return {
        "rows": rows,
        "has_secret_key": crypto.has_secret_key(),
        "can_manage": request.user.has_perm(PERM_MANAGE_MODEL),
        "allowed_hosts": outbound.allowlist_text(
            outbound.parse_hosts(getattr(settings, "BOT_EMBEDDING_ALLOWED_HOSTS", ""))),
        "error": error,
    }


@staff_required
def bot_embedding(request):
    """Embedding 配置列表与编辑页(GET /ops/bots/embedding/)。

    参数说明:
        request: Django 请求对象。

    返回参数:
        渲染后的整页。
    """
    return render(request, "bot/embedding.html", _embedding_context(request))


@require_POST
@staff_permission(PERM_MANAGE_MODEL)
def bot_embedding_save(request):
    """新增或更新一条 embedding 配置(POST /ops/bots/embedding/save)。

    参数说明:
        request: Django 请求对象;POST 字段 ``base_url`` / ``model`` 必填,
            ``api_key`` 留空表示不改,``dimensions`` / ``timeout_seconds`` 可选。

    返回参数:
        重定向回列表页;``base_url`` 被出站守卫拒绝时用 400 渲染同一页。

    备注信息:
        ``base_url`` 必须过 ``bot/outbound.py`` 的 ``BOT_EMBEDDING_ALLOWED_HOSTS`` 白名单
        + 公网地址校验(白名单为空时生产 fail-closed);密钥密文入库,永不回显明文。
    """
    base_url = str(request.POST.get("base_url", "")).strip().rstrip("/")
    model = str(request.POST.get("model", "")).strip()
    if not base_url or not model:
        messages.error(request, "base_url 与模型 id 都不能为空")
        return redirect("ops:bot_embedding")
    try:
        outbound.validate_base_url(
            base_url,
            allowed_hosts=outbound.parse_hosts(
                getattr(settings, "BOT_EMBEDDING_ALLOWED_HOSTS", "")),
            env_name="BOT_EMBEDDING_ALLOWED_HOSTS",
        )
    except outbound.OutboundRejected as exc:
        _audit(request, "embedding-save-rejected", None, f"base_url={base_url}",
               reason=exc.reason, perm=PERM_MANAGE_MODEL)
        return render(request, "bot/embedding.html",
                      _embedding_context(request, error=exc.message), status=400)
    api_key = str(request.POST.get("api_key", "")).strip()
    if api_key and not crypto.has_secret_key():
        messages.error(request, "BOT_SECRET_KEY 未配置,无法加密密钥;请先在 .env 里配好")
        return redirect("ops:bot_embedding")

    with transaction.atomic():
        config = (BotEmbeddingConfig.objects
                  .filter(base_url=base_url, model=model)
                  .order_by("-updated_at").first())
        created = config is None
        if config is None:
            config = BotEmbeddingConfig(base_url=base_url, model=model)
        if api_key:
            config.api_key_cipher = crypto.encrypt_secret(api_key)
        raw_dim = str(request.POST.get("dimensions", "")).strip()
        if raw_dim:
            try:
                config.dimensions = int(raw_dim)
            except ValueError:
                messages.error(request, f"dimensions 不是合法整数:{raw_dim}")
                return redirect("ops:bot_embedding")
        raw_timeout = str(request.POST.get("timeout_seconds", "")).strip()
        if raw_timeout:
            try:
                config.timeout_seconds = float(raw_timeout)
            except ValueError:
                messages.error(request, f"timeout_seconds 不是合法数字:{raw_timeout}")
                return redirect("ops:bot_embedding")
        config.updated_by = request.user
        if created and not BotEmbeddingConfig.objects.filter(is_default=True).exists():
            config.is_default = True
        config.save()
        if str(request.POST.get("is_default", "")).strip() in ("1", "on", "true"):
            BotEmbeddingConfig.objects.exclude(pk=config.pk).update(is_default=False)
            config.is_default = True
            config.save(update_fields=["is_default", "updated_at"])

    changed = "created" if created else "updated"
    if api_key:
        changed += ",key"
    _audit(request, "embedding-save", config, changed, perm=PERM_MANAGE_MODEL)
    messages.success(request, f"已保存 embedding 配置 #{config.pk}({config.model})")
    return redirect("ops:bot_embedding")


@require_POST
@staff_permission(PERM_MANAGE_MODEL)
def bot_embedding_default(request, config_id: int):
    """把一条 embedding 配置设为默认(POST /ops/bots/embedding/<id>/default)。

    参数说明:
        request: Django 请求对象。
        config_id: 配置主键。

    返回参数:
        重定向回列表页。
    """
    config = get_object_or_404(BotEmbeddingConfig, pk=config_id)
    with transaction.atomic():
        BotEmbeddingConfig.objects.exclude(pk=config.pk).update(is_default=False)
        config.is_default = True
        config.updated_by = request.user
        config.save(update_fields=["is_default", "updated_by", "updated_at"])
    _audit(request, "embedding-default", config, perm=PERM_MANAGE_MODEL)
    messages.success(request, f"embedding 配置 #{config.pk} 已设为默认")
    return redirect("ops:bot_embedding")


@require_POST
@staff_permission(PERM_MANAGE_MODEL)
def bot_embedding_test(request, config_id: int):
    """排一次 embedding 探针(POST /ops/bots/embedding/<id>/test)。

    参数说明:
        request: Django 请求对象。
        config_id: 配置主键。

    返回参数:
        重定向回列表页(结果异步写日志);出站目的地被守卫拒绝时用 400 渲染同一页。

    备注信息:
        响应路径不调 embedding 服务,只入队 ``probe_embedding``(第三方调用只能在 Celery 里)。
    """
    config = get_object_or_404(BotEmbeddingConfig, pk=config_id)
    try:
        outbound.validate_base_url(
            config.base_url,
            allowed_hosts=outbound.parse_hosts(
                getattr(settings, "BOT_EMBEDDING_ALLOWED_HOSTS", "")),
            env_name="BOT_EMBEDDING_ALLOWED_HOSTS",
        )
    except outbound.OutboundRejected as exc:
        _audit(request, "embedding-probe-rejected", config, reason=exc.reason,
               perm=PERM_MANAGE_MODEL)
        return render(request, "bot/embedding.html",
                      _embedding_context(request, error=exc.message), status=400)
    probe_embedding.delay(config.pk)
    _audit(request, "embedding-probe", config, perm=PERM_MANAGE_MODEL)
    messages.success(request, f"已排入 embedding 探针任务(配置 #{config.pk})")
    return redirect("ops:bot_embedding")


# --- 记忆、危机与破甲三个页面(设计稿 §10.3:运营必看,但都不进 prompt)---

#: 运营页一次最多展示多少条(再多的请按绑定筛选)
OPS_PAGE_LIMIT = 100
#: 记忆页一次最多列几条
OPS_MEMORY_LIMIT = 200
#: 记忆页上「开关变更」列最近几条:排查看的是「哪次关的、之后再没改过」,不需要全量
OPS_SWITCH_EVENT_LIMIT = 10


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


@staff_permission(PERM_VIEW_MEMORY)
def bot_memories(request):
    """记忆查看 / 删除页(GET /ops/bots/memories/)。

    参数说明:
        request: Django 请求对象,支持 ``binding``(绑定 id)与 ``user``(账号 id / 手机号)。

    返回参数:
        渲染后的整页;``binding`` 命中时列出该绑定的记忆、画像与最近几次记忆开关变更。

    使用示例:
        ``self.client.get(f"/ops/bots/memories/?binding={binding.pk}")``

    备注信息:
        「开关变更」那一段读的是 ``BotMemorySwitchEvent``(S9):用户说「我早就关了记忆」
        时,要看的就是这条时间线 —— 只给最近 ``OPS_SWITCH_EVENT_LIMIT`` 条,全量走
        Django admin 的审计页。
        记忆正文只存在 Qdrant(设计稿 §0.2),所以这一页是**唯一**能看到记忆原文的入口 ——
        也正因如此它要 ``bot.view_memory``(与模型管理的 ``bot.manage_model`` 互不蕴含),
        且必须显式指定绑定。Qdrant 不可用时页面照常打开,只是记忆区显示「暂时读不到」。
        每次打开都留一行审计(谁在什么时候看了哪个绑定的记忆)。
    """
    from . import memory
    from .models import BotMemorySwitchEvent

    bindings, selected = _binding_candidates(request)
    rows: list[dict] = []
    card: dict | None = None
    store_error = False
    switch_events: list[BotMemorySwitchEvent] = []
    if selected is not None:
        switch_events = list(BotMemorySwitchEvent.objects
                             .filter(binding_id=selected.pk).order_by("-created_at", "-id")
                             [:OPS_SWITCH_EVENT_LIMIT])
        try:
            items, _ = memory.list_memories(selected, limit=OPS_MEMORY_LIMIT)
            rows = items
            card = memory.load_card(selected)
        except memory.MemoryUnavailable:
            store_error = True
    _audit(request, "memories", None,
           changed=f"binding={selected.pk if selected is not None else '-'}",
           perm=PERM_VIEW_MEMORY, extra=f"rows={len(rows)}")
    return render(request, "bot/memories.html", {
        "bindings": bindings,
        "selected": selected,
        "rows": rows,
        "card": card,
        "store_error": store_error,
        "switch_events": switch_events,
        "query": request.GET.get("binding") or request.GET.get("user") or "",
    })


@require_POST
@staff_permission(PERM_VIEW_MEMORY)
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
        权限点为 ``bot.view_memory``:删除与查看同属「记忆这块职责」,本单只拆两个权限点,
        不给记忆再拆第三个(进一步细分要等真有人只该看、不该删的时候再谈)。
    """
    from . import memory
    from .models import BotBinding

    binding = get_object_or_404(BotBinding, pk=binding_id)
    try:
        removed = memory.delete_memory(binding, memory_id)
    except memory.MemoryUnavailable:
        messages.error(request, "记忆服务暂时不可用,删除未生效")
        return redirect(f"{reverse('ops:bot_memories')}?binding={binding.pk}")
    _audit(request, "memory-delete", None, changed=f"binding={binding.pk}",
           perm=PERM_VIEW_MEMORY, extra=f"memory={memory_id} removed={removed}")
    if removed:
        messages.success(request, "已删除这条记忆")
    else:
        messages.error(request, "没有这条记忆(可能已被删除)")
    return redirect(f"{reverse('ops:bot_memories')}?binding={binding.pk}")


@require_POST
@staff_permission(PERM_VIEW_MEMORY)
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
        走 ``bot/purge.py``:先登记待办行再删,存储不可用时待办留在 ``pending``,
        交给 ``bot_memory_purge`` 重试(与用户侧「清空记忆」同一条路径、同一份口径)。
    """
    from . import memory, purge
    from .models import BotBinding, BotMemoryPurge

    binding = get_object_or_404(BotBinding, pk=binding_id)
    reason = str(request.POST.get("reason", "")).strip()[:200]
    try:
        removed, _row = purge.clear_now(binding, BotMemoryPurge.Reason.USER_CLEAR,
                                        user_id=getattr(request.user, "pk", None))
    except memory.MemoryUnavailable:
        messages.error(request, "记忆服务暂时不可用,清空未生效(已登记待办,稍后自动重试)")
        return redirect(f"{reverse('ops:bot_memories')}?binding={binding.pk}")
    _audit(request, "memory-clear", None, changed=f"binding={binding.pk}",
           perm=PERM_VIEW_MEMORY, extra=f"removed={removed} reason={reason or '-'}")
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


# --- 成本看板(设计稿 §9.3、§10.3:只读,不改任何 bot 行为)---

#: 成本看板主表一页多少行
USAGE_PAGE_SIZE = 50
#: 顶部汇总条固定看最近几天(不跟主表的日期区间联动)
USAGE_SUMMARY_DAYS = 7
#: 主表默认区间天数(近 30 天)
USAGE_DEFAULT_DAYS = 30
#: 筛选下拉框最多列几个 bot 实例
USAGE_INSTANCE_LIMIT = 200
#: 单价未配置时的成本列文案(写 0.00 会把「没算」看成「免费」)
COST_UNPRICED = "未配置单价"
#: P1-C 新增的用量明细字段(合计与表格共用)
USAGE_EXTRA_FIELDS = (
    "failed_calls", "unknown_usage_calls", "switch_calls",
    "extract_prompt_tokens", "extract_completion_tokens",
    "summary_prompt_tokens", "summary_completion_tokens", "aux_cost_micros",
)


def usage_price_configured() -> bool:
    """判断 ``BOT_PRICE_INPUT_PER_1K`` / ``BOT_PRICE_OUTPUT_PER_1K`` 是否配过单价。

    返回参数:
        任一侧单价大于 0 时为 ``True``,两侧都是 0(默认值)时为 ``False``。

    使用示例:
        ``if usage_price_configured(): ...``(见本文件 ``usage_cost_text``)

    备注信息:
        只看当前配置,不看历史行 —— 单价是记账那一刻读的,所以「现在配了单价」不代表
        旧行的 ``cost_micros`` 不再是 0。
    """
    from django.conf import settings

    price_in = float(getattr(settings, "BOT_PRICE_INPUT_PER_1K", 0) or 0)
    price_out = float(getattr(settings, "BOT_PRICE_OUTPUT_PER_1K", 0) or 0)
    return price_in > 0 or price_out > 0


def usage_cost_text(cost_micros: int) -> str:
    """把 ``cost_micros`` 渲染成看板上的成本列文案。

    参数说明:
        cost_micros: 该行或该窗口的成本,单位是元的百万分之一(与
            ``bot.services.record_usage`` 的换算口径一致)。

    返回参数:
        单价已配置时是两位小数的元(``"0.00"`` 也是合法结果);单价未配置时是
        ``"未配置单价"``。

    使用示例:
        ``text = usage_cost_text(row.cost_micros)``(见本文件 ``usage_row``)

    备注信息:
        页面与 ``bot_usage_report`` 都调这一个函数,两处的成本口径不会各自漂移。
    """
    if not usage_price_configured():
        return COST_UNPRICED
    return f"{cost_micros / 1_000_000:.2f}"


def usage_queryset(instance_id, start, end):
    """取某个日期区间(含两端)的用量行,按日期倒序。

    参数说明:
        instance_id: bot 实例主键;``None`` 表示全部 bot。
        start: 区间起始自然日(含)。
        end: 区间结束自然日(含)。

    返回参数:
        已 ``select_related("instance")`` 的 ``BotUsageDaily`` 查询集,排序为
        ``-date, instance_id``。

    使用示例:
        ``rows = usage_queryset(None, start, end)``(见本文件 ``bot_usage``)

    备注信息:
        排序必须显式给全:分页器逐页取数,顺序不定会让同一条记录出现在两页上。
    """
    from .models import BotUsageDaily

    queryset = BotUsageDaily.objects.select_related("instance").filter(
        date__gte=start, date__lte=end)
    if instance_id:
        queryset = queryset.filter(instance_id=instance_id)
    return queryset.order_by("-date", "instance_id")


def usage_totals(queryset) -> dict:
    """把一批用量行按轮次 / token / 失败 / 成本求和。

    参数说明:
        queryset: ``BotUsageDaily`` 查询集(已按区间与 bot 过滤)。

    返回参数:
        五个键的字典:``turns`` / ``prompt_tokens`` / ``completion_tokens`` /
        ``failures`` / ``cost_micros``;空集时五个数都是 0。

    使用示例:
        ``totals = usage_totals(usage_queryset(None, start, end))``

    备注信息:
        求和交给数据库(一条 ``SUM`` 聚合),不在 Python 里累加:看板要能开在几千行上,
        而主表一页只取 50 行 —— 合计必须覆盖整个窗口而不是当前页。
    """
    from django.db.models import Sum

    from .models import BotUsageDaily

    aggregated = queryset.aggregate(
        turns=Sum("turns"), prompt_tokens=Sum("prompt_tokens"),
        completion_tokens=Sum("completion_tokens"), failures=Sum("failures"),
        cost_micros=Sum("cost_micros"),
        **{field: Sum(field) for field in USAGE_EXTRA_FIELDS},
    )
    return {field: int(aggregated[field] or 0) for field in (
        "turns", "prompt_tokens", "completion_tokens", "failures", "cost_micros",
        *USAGE_EXTRA_FIELDS)}


def usage_summary(instance_id, end, days: int = USAGE_SUMMARY_DAYS) -> dict:
    """算顶部汇总条:含 ``end`` 当天在内最近 ``days`` 天的合计。

    参数说明:
        instance_id: bot 实例主键;``None`` 表示全部 bot。
        end: 窗口最后一天(看板上是「今天」)。
        days: 窗口天数,默认 ``USAGE_SUMMARY_DAYS``。

    返回参数:
        ``usage_totals`` 的五个数字,外加 ``start`` / ``end`` / ``days`` /
        ``cost_text``(成本列的展示文案)。

    使用示例:
        ``summary = usage_summary(None, today)``(见本文件 ``bot_usage``)

    备注信息:
        窗口固定「从今天往回数」,不跟主表的日期区间联动:主表看历史,汇总条回答
        「最近一周花了多少」;两个窗口混用会让同一屏出现两种口径。
    """
    from datetime import timedelta

    start = end - timedelta(days=max(days, 1) - 1)
    summary = usage_totals(usage_queryset(instance_id, start, end))
    summary.update({
        "start": start,
        "end": end,
        "days": days,
        "cost_text": usage_cost_text(summary["cost_micros"]),
        "aux_cost_text": usage_cost_text(summary.get("aux_cost_micros", 0)),
    })
    return summary


def usage_row(item) -> dict:
    """把一行 ``BotUsageDaily`` 整理成模板与命令行共用的字典。

    参数说明:
        item: 一条 ``BotUsageDaily``;``instance`` 需已 ``select_related``,
            否则每行都会多一次查询。

    返回参数:
        ``date`` / ``instance_id`` / ``instance`` / ``turns`` / ``prompt_tokens`` /
        ``completion_tokens`` / ``failures`` / ``cost_micros`` / ``cost_text``。

    使用示例:
        ``rows = [usage_row(item) for item in page_obj.object_list]``

    备注信息:
        数字保留原值,只有成本另外给一个 ``cost_text``:CSV 要原始数字,
        页面要「未配置单价」这句人话。
    """
    return {
        "date": item.date,
        "instance_id": item.instance_id,
        "instance": item.instance,
        "turns": item.turns,
        "prompt_tokens": item.prompt_tokens,
        "completion_tokens": item.completion_tokens,
        "failures": item.failures,
        "cost_micros": item.cost_micros,
        "cost_text": usage_cost_text(item.cost_micros),
        "failed_calls": int(item.failed_calls or 0),
        "unknown_usage_calls": int(item.unknown_usage_calls or 0),
        "switch_calls": int(item.switch_calls or 0),
        "extract_prompt_tokens": int(item.extract_prompt_tokens or 0),
        "extract_completion_tokens": int(item.extract_completion_tokens or 0),
        "summary_prompt_tokens": int(item.summary_prompt_tokens or 0),
        "summary_completion_tokens": int(item.summary_completion_tokens or 0),
        "aux_cost_micros": int(item.aux_cost_micros or 0),
        "aux_cost_text": usage_cost_text(item.aux_cost_micros),
    }


def usage_daily_series(instance_id, start, end) -> list:
    """按日期汇总所选区间的轮次与 token(给成本看板的折线图与饼图用)。

    参数说明:
        instance_id: bot 实例主键;``None`` 表示全部 bot。
        start: 区间起始自然日(含)。
        end: 区间结束自然日(含)。

    返回参数:
        按日期升序的字典列表:``{"date", "turns", "prompt_tokens", "completion_tokens"}``;
        区间内没有用量时返回空列表。

    使用示例:
        ``daily = usage_daily_series(instance_id, start, end)``(见本文件 ``bot_usage``)

    备注信息:
        一条 ``values("date").annotate(Sum(...))`` 聚合完整个所选区间(不是当前页):
        分页只影响下面的明细表,曲线与饼图回答的是「这个区间整体」。``order_by()`` 清掉
        ``usage_queryset`` 的默认排序,避免它混进 GROUP BY。
    """
    from django.db.models import Sum

    rows = (
        usage_queryset(instance_id, start, end)
        .order_by()
        .values("date")
        .annotate(
            turns=Sum("turns"),
            prompt_tokens=Sum("prompt_tokens"),
            completion_tokens=Sum("completion_tokens"),
        )
        .order_by("date")
    )
    return [{
        "date": row["date"],
        "turns": int(row["turns"] or 0),
        "prompt_tokens": int(row["prompt_tokens"] or 0),
        "completion_tokens": int(row["completion_tokens"] or 0),
    } for row in rows]


def usage_instances(limit: int = USAGE_INSTANCE_LIMIT) -> list:
    """列出有过记账记录的 bot 实例,给筛选下拉框用。

    参数说明:
        limit: 最多返回几个。

    返回参数:
        ``[{"instance_id": …, "display_name": …}]``,按昵称排序。

    使用示例:
        ``instances = usage_instances()``(见本文件 ``bot_usage``)

    备注信息:
        只列**有记账记录**的实例:一个从没跑过一轮的 bot 出现在筛选里,
        只会让人以为它的数据丢了。
    """
    from .models import BotUsageDaily

    rows = (BotUsageDaily.objects.values("instance_id", "instance__display_name")
            .distinct().order_by("instance__display_name", "instance_id")[:limit])
    return [{
        "instance_id": row["instance_id"],
        "display_name": row["instance__display_name"] or f"#{row['instance_id']}",
    } for row in rows]


def parse_usage_date(raw):
    """把页面 / 命令行传来的 ``YYYY-MM-DD`` 解析成自然日。

    参数说明:
        raw: 原始字符串,可能为空、可能非法。

    返回参数:
        ``datetime.date``;空串或格式非法时返回 ``None``(由调用方兜成默认值)。

    使用示例:
        ``start = parse_usage_date(request.GET.get("start"))``

    备注信息:
        运营页的筛选框是手输日期,非法值不该让页面 500 —— 退回默认区间比报错有用。
    """
    from datetime import date

    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


@staff_required
def bot_usage(request):
    """成本看板(GET /ops/bots/usage/):按天按 bot 的轮次、token、失败与成本。

    参数说明:
        request: Django 请求对象,支持 ``instance``(bot 实例 id)、``start`` / ``end``
            (``YYYY-MM-DD``,默认近 30 天)与 ``page``。

    返回参数:
        渲染后的整页(每页 ``USAGE_PAGE_SIZE`` 行);没有任何用量行时同样 200,
        表格里给一行「还没有用量记录」。

    使用示例:
        ``self.client.get("/ops/bots/usage/?instance=3&start=2026-12-01")``
        (见 ``bot/tests.py`` 的 ``BotOpsUsageViewTests``)

    备注信息:
        本页**只读**:只读 ``bot_usagedaily``,不写任何表、不查 IM 库、不碰回复链路。
        日期区间反了就地对调(运营在起止框里填反是常事,报错只会多一次来回)。
    """
    from datetime import timedelta

    from django.core.paginator import Paginator

    from config.params import optional_id

    today = services.timezone_localdate()
    end = parse_usage_date(request.GET.get("end")) or today
    start = parse_usage_date(request.GET.get("start")) or (
        end - timedelta(days=USAGE_DEFAULT_DAYS - 1))
    if start > end:
        start, end = end, start
    instance_id = optional_id(request.GET.get("instance"))
    queryset = usage_queryset(instance_id, start, end)
    page_obj = Paginator(queryset, USAGE_PAGE_SIZE).get_page(request.GET.get("page"))
    daily = usage_daily_series(instance_id, start, end)
    turns_values = [item["turns"] for item in daily]
    chart_turns = ""
    if any(turns_values):
        chart_turns = charts.line_chart(
            [item["date"].isoformat() for item in daily],
            [{"name": "轮次", "values": turns_values, "color": "#2c7be5"}],
            "所选区间每日轮次",
        )
    pie_tokens = charts.pie_chart([
        {"label": "输入 tokens", "value": sum(item["prompt_tokens"] for item in daily),
         "color": "#2c7be5"},
        {"label": "输出 tokens", "value": sum(item["completion_tokens"] for item in daily),
         "color": "#1e9e57"},
    ], "所选区间 token 构成")
    return render(request, "bot/usage.html", {
        "rows": [usage_row(item) for item in page_obj.object_list],
        "page_obj": page_obj,
        "page_size": USAGE_PAGE_SIZE,
        "summary": usage_summary(instance_id, today),
        "cost_unpriced": not usage_price_configured(),
        "chart_turns": chart_turns,
        "pie_tokens": pie_tokens,
        "start": start,
        "end": end,
        "today": today,
        "instance_id": instance_id,
        "instances": usage_instances(),
    })
