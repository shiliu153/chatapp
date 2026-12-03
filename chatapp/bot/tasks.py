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

from config import metrics

from . import llm, services
from .models import BotModelConfig

logger = logging.getLogger(__name__)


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
