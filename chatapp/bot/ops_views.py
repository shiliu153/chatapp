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
"""

import logging

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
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
