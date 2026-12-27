"""按消息确认客户端能力，按轮次持久化授权与恢复状态。

文件信息:
    文件名称          bot/mcp/consent.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-27        新增日历授权流程
"""

import re
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from ..agent.tools.gateway import validate
from ..agent.tools.holiday import HOLIDAY
from ..models import BotBinding, BotMcpGrant, BotMcpRequest, BotMcpServer, BotTurn
from . import authorization


def marker(binding, msg_id):
    """按绑定和 IM 确认的消息编号隔离客户端能力。

    参数说明:
        binding: 当前有效绑定。
        msg_id: 消息编号。
    """
    return f"bot:mcp:ui:{binding.pk}:{msg_id}"


def capable(binding, items):
    """聚合轮次的每条消息都须来自支持授权的客户端。

    参数说明:
        binding: 当前绑定。
        items: 通过 IM 事件收到的消息。
    """
    if not settings.BOT_MCP_ENABLED or not binding.agent_enabled:
        return False
    return bool(items) and all(str(item.get("from_user_id")) == str(binding.user_id)
                               and cache.get(marker(binding, item["msg_id"])) for item in items)


def arguments(turn):
    """从原文重建唯一的日历参数并经过与模型同一套网关校验。

    参数说明:
        turn: 需要展示或恢复的轮次。
    """
    match = re.search(r"([0-9]{4})[-年]([0-9]{1,2})[-月]([0-9]{1,2})", turn.user_text)
    if match:
        year, month, day = match.groups()
        args = {"region": "CN", "date": f"{year}-{month:0>2}-{day:0>2}"}
        if validate(HOLIDAY.name, args, user_text=turn.user_text, scenario="chat").ok:
            return args
    return None


def _eligible(turn, server):
    """审核、绑定与记忆版本变化时，旧卡片失效。"""
    return (settings.BOT_ENABLED and settings.BOT_AGENT_ENABLED and settings.BOT_MCP_ENABLED
            and turn.user_msg_id and turn.mcp_capable and not turn.mcp_claimed
            and turn.binding.status == "active" and turn.binding.agent_enabled
            and turn.binding.memory_revision == turn.memory_revision
            and server and server.key == HOLIDAY.server_key and authorization._approved(server))


@transaction.atomic
def pause(turn):
    """仅在生成图首次处理明确查询时创建卡片，提交即释放工作进程。

    参数说明:
        turn: 通过安全检查且没有可用授权的用户轮次。
    """
    if turn.status != BotTurn.Status.GENERATING or not settings.BOT_MCP_ENABLED:
        return False
    args = arguments(turn)
    if not args:
        return False
    server = BotMcpServer.objects.filter(key=HOLIDAY.server_key).first()
    if not _eligible(turn, server) or BotMcpRequest.objects.filter(turn=turn).exists():
        return False
    if not BotTurn.objects.filter(pk=turn.pk, status="generating").update(status="consent"):
        return False
    BotMcpRequest.objects.create(turn=turn, server=server, arguments_hash=authorization.digest(args),
                                 provider_hash=authorization.fingerprint(server),
                                 expires_at=timezone.now() + timedelta(minutes=5))
    return True


def valid(card):
    """核对服务、原参数、轮次和截止时间。

    参数说明:
        card: 附带绑定及原轮次的申请。
    """
    return (card.expires_at > timezone.now() and card.turn.status == "consent"
            and _eligible(card.turn, card.server)
            and authorization.fingerprint(card.server) == card.provider_hash
            and authorization.digest(arguments(card.turn)) == card.arguments_hash)


def _close(card, reason):
    """终结等待中的申请，避免拒绝或超时后再次启动生成。"""
    card.decision = reason
    card.save(update_fields=["decision"])
    BotTurn.objects.filter(pk=card.turn_id, status="consent").update(
        status="skipped", skip_reason=f"mcp_{reason}", updated_at=timezone.now())


@transaction.atomic
def decide(binding, card_id, choice):
    """对同一绑定内的申请串行决策，重复点击不能新建授权。

    参数说明:
        binding: 请求用户的有效绑定。
        card_id: 申请主键。
        choice: once、always 或 deny。
    """
    from ..tasks import resume_mcp

    BotBinding.objects.select_for_update().get(pk=binding.pk)
    card = (BotMcpRequest.objects.select_for_update().select_related("turn__binding", "server")
            .filter(pk=card_id, turn__binding=binding).first())
    if not card:
        return 404
    if card.decision != "pending":
        return 409
    if not valid(card):
        _close(card, "expired")
        return 409
    if choice == "deny":
        _close(card, "denied")
        return 204
    single = choice == "once"
    fields = dict(binding=binding, server=card.server, tool_name=HOLIDAY.name,
                  scope=HOLIDAY.data_scope, provider_hash=card.provider_hash)
    grant = None
    if not single:
        grant = BotMcpGrant.objects.filter(**fields, turn=None, revoked_at=None, expires_at=None).first()
    card.grant = grant or BotMcpGrant.objects.create(
        **fields, turn=card.turn if single else None,
        arguments_hash=card.arguments_hash if single else "",
        expires_at=card.expires_at if single else None)
    card.decision = choice
    card.save(update_fields=["decision", "grant"])
    transaction.on_commit(lambda: resume_mcp.delay(card.pk), robust=True)
    return 204


@transaction.atomic
def revoke(binding, grant_id):
    """只推进未撤销授权的版本，并作废同服务的旧卡片。

    参数说明:
        binding: 用户当前绑定。
        grant_id: 授权编号。
    """
    BotBinding.objects.select_for_update().get(pk=binding.pk)
    grant = BotMcpGrant.objects.filter(pk=grant_id, binding=binding).first()
    if not grant:
        return False
    if BotMcpGrant.objects.filter(pk=grant.pk, revoked_at=None).update(
            revoked_at=timezone.now(), revision=F("revision") + 1):
        for card in BotMcpRequest.objects.select_for_update().filter(
                turn__binding=binding, server=grant.server, turn__status="consent", resumed_at=None):
            if card.decision == "pending" or card.grant_id == grant.pk:
                _close(card, "revoked")
    return True


@transaction.atomic
def claim(card_id):
    """任务投递、补偿和过期清理共用一次性恢复认领。

    参数说明:
        card_id: 授权申请编号。
    """
    card = (BotMcpRequest.objects.select_for_update().select_related("turn__binding__instance", "server")
            .filter(pk=card_id, resumed_at=None, turn__status="consent").first())
    if not card:
        return None
    if not valid(card):
        _close(card, "expired")
        return None
    if card.decision not in ("once", "always"):
        return None
    if authorization.offered(card.turn, "chat").get(HOLIDAY.name) != (card.grant_id, 1):
        _close(card, "revoked")
        return None
    card.resumed_at = timezone.now()
    card.save(update_fields=["resumed_at"])
    card.turn.status = BotTurn.Status.PENDING
    card.turn.save(update_fields=["status", "updated_at"])
    return card.turn
