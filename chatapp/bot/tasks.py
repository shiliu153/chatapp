"""bot 的 Celery 任务入口。

设计要点:
    1. **所有第三方调用都在这里**(模型、以后的 Qdrant):响应路径只入队,不等结果;
    2. 任务参数只传 id(``binding_id`` / ``config_id`` / ``turn_id``),任务体内自己查库 ——
       与 ``im/tasks.py`` 同一条纪律;
    3. 队列归属由 ``CELERY_TASK_ROUTES`` 的 ``bot.tasks.*`` 通配决定(``bot`` 队列),
       新增任务不必回去改路由表。

关联文档:
    - 设计与决策:docs/superpowers/specs/2026-12-03-emotion-bot-design.md(§8.3)

文件信息:
    文件名称          bot/tasks.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-03        shiliu153          感情 bot P0:模型健康探针
"""

import logging

from celery import shared_task
from django.utils import timezone

from config import metrics
from im import tasks as im_tasks

from . import llm, selection, services
from .models import BotBinding, BotModelConfig, BotSession

logger = logging.getLogger(__name__)

# 绑定/解绑这类「必须做成」的副作用:失败就退避重试,别让用户看到「绑定成功但发不出消息」
RETRY_POLICY = dict(autoretry_for=(Exception,), retry_backoff=True, retry_jitter=True,
                    max_retries=3)


@shared_task
def probe_llm(config_id: int | None = None) -> str:
    """探一次模型健康,写 Redis 并刷新「在线」集合。

    参数说明:
        config_id: 要探测的 ``BotModelConfig`` 主键;为空时取默认配置。

    返回参数:
        ``ok``(可用)/ ``down``(不可用)/ ``no-config``(库里还没有模型配置)。

    使用示例:
        ``probe_llm.delay()``(见 ``CELERY_BEAT_SCHEDULE`` 与 ``bot_probe_llm`` 命令)

    备注信息:
        探针**不消耗对话额度**;连续失败 3 次才判不可用(见 ``services.record_probe``)。
        无论结果如何都会重算 ``bot:online``,否则模型恢复后 bot 仍然显示离线。
    """
    if config_id is None:
        config = services.default_config()
    else:
        config = BotModelConfig.objects.filter(pk=config_id).first()
    if config is None:
        logger.info("模型健康探针跳过:还没有 BotModelConfig")
        return "no-config"
    ok = llm.probe(config)
    metrics.BOT_PROBE.labels(result="ok" if ok else "fail").inc()
    available = services.record_probe(config.pk, ok)
    services.refresh_online()
    if not ok:
        logger.warning("模型探针失败 config=%s model=%s", config.pk, config.chat_model)
    return "ok" if available else "down"


@shared_task(**RETRY_POLICY)
def open_binding(binding_id: int) -> str:
    """绑定后的兜底:确保 IM 账号与配对,开第一段会话,发开场白。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        ``ok``(已完成)/ ``skipped``(绑定不存在或已结束)。

    使用示例:
        ``open_binding.delay(binding.id)``(见 ``bot/views.py`` 的 ``bind`` 的 ``on_commit``)

    备注信息:
        ``/bind`` 已经**同步**做完 ``ensure_account`` 与 ``pair_add``(失败要回滚),
        这里只兜底重试 + 发开场白,所以重复执行是安全的:开场白只在
        ``last_bot_msg_at`` 为空时发一次。开场白不写 ``BotTurn`` —— 它不是用户触发的一轮,
        硬塞一个假 ``user_msg_id`` 会撞上唯一约束。
    """
    binding = (BotBinding.objects.select_related("instance__user", "instance__persona", "user")
               .filter(pk=binding_id, status=BotBinding.Status.ACTIVE).first())
    if binding is None:
        return "skipped"

    bot_user_id = binding.instance.user_id
    if not im_tasks.ensure_account_now(bot_user_id):
        raise RuntimeError("IM 账号创建失败")
    if not im_tasks.pair_add_now(binding.user_id, bot_user_id):
        raise RuntimeError("IM 配对失败")

    session = (BotSession.objects.filter(binding=binding, seq=1).first()
               or BotSession.objects.create(binding=binding, seq=1))
    if binding.last_bot_msg_at is not None:
        return "ok"

    persona = binding.instance.persona
    greetings = [str(item) for item in (persona.first_mes or []) if str(item).strip()]
    if not greetings:
        return "ok"
    created = binding.created_at or timezone.now()
    seed = selection.seed_for(binding.user_id, timezone.localdate(created), persona.slug)
    text = greetings[seed % len(greetings)]
    if im_tasks.send_text_to_user_now(bot_user_id, binding.user_id, text):
        binding.last_bot_msg_at = timezone.now()
        binding.save(update_fields=["last_bot_msg_at", "updated_at"])
        session.turn_count = session.turn_count + 1
        session.save(update_fields=["turn_count"])
        return "ok"
    raise RuntimeError("开场白发送失败")


@shared_task(**RETRY_POLICY)
def close_binding(binding_id: int) -> str:
    """解绑后的清理:移除 IM 配对(幂等)。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        ``ok``(已处理)/ ``skipped``(绑定不存在)。

    使用示例:
        ``close_binding.delay(binding.id)``(见 ``bot/views.py`` 的 ``unbind``)

    备注信息:
        只动 IM 侧的 ``im_pair``;绑定行本身由调用方在事务里改状态,两者分开是因为
        IM 调用可能重试,而数据库状态必须当场落定(用户点了「结束」就该立刻结束)。
    """
    binding = BotBinding.objects.select_related("instance").filter(pk=binding_id).first()
    if binding is None:
        return "skipped"
    if not im_tasks.pair_remove_now(binding.user_id, binding.instance.user_id):
        raise RuntimeError("IM 解除配对失败")
    return "ok"
