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

from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from ..agent.tools.gateway import validate
from ..agent.tools.registry import (SCENARIO_CHAT, all_tools,
                                    visible_specs)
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


def _validate_arguments(spec, turn, scenario):
    """按工具登记项的解析口径从原话重建参数，再过一遍与模型相同的网关校验。"""
    extract = getattr(spec, "extract", None)
    if extract is None:
        return None
    args = extract(str(turn.user_text or ""))
    if not isinstance(args, dict):
        return None
    checked = validate(spec.name, args, user_text=turn.user_text, scenario=scenario)
    return dict(checked.arguments) if checked.ok else None


def _candidate(turn, scenario):
    """找出当前场景下可由原话唯一确定参数的 MCP 工具与参数。"""
    for spec in visible_specs(scenario, executor_type="mcp"):
        args = _validate_arguments(spec, turn, scenario)
        if args is not None:
            return spec, args
    return None, None


def _spec_for_server(server):
    """按服务 key 找对应的 MCP 工具登记项。"""
    for spec in all_tools():
        if spec.executor_type == "mcp" and spec.server_key == server.key:
            return spec
    return None


def _scenario_arguments(spec, turn):
    """按登记项允许的场景逐个尝试重建参数。"""
    for scenario in spec.scenarios:
        args = _validate_arguments(spec, turn, scenario)
        if args is not None:
            return scenario, args
    return "", None


def arguments(turn, scenario=None):
    """从原文重建唯一的工具参数并经过与模型同一套网关校验。

    参数说明:
        turn: 需要展示或恢复的轮次。
        scenario: 当前工具场景;为空时按登记项允许的场景依次尝试。
    """
    if scenario is not None:
        return _candidate(turn, scenario)[1]
    for spec in all_tools():
        if spec.executor_type != "mcp":
            continue
        _scenario, args = _scenario_arguments(spec, turn)
        if args is not None:
            return args
    return None


def _eligible(turn, server, spec):
    """审核、绑定与记忆版本变化时，旧卡片失效。"""
    return (settings.BOT_ENABLED and settings.BOT_AGENT_ENABLED and settings.BOT_MCP_ENABLED
            and turn.user_msg_id and turn.mcp_capable and not turn.mcp_claimed
            and turn.binding.status == "active" and turn.binding.agent_enabled
            and turn.binding.memory_revision == turn.memory_revision
            and spec is not None and spec.executor_type == "mcp"
            and server and server.key == spec.server_key and authorization._approved(server))


@transaction.atomic
def pause(turn, scenario=SCENARIO_CHAT):
    """仅在生成图首次处理明确查询时创建卡片，提交即释放工作进程。

    参数说明:
        turn: 通过安全检查且没有可用授权的用户轮次。
        scenario: 当前工具场景。
    """
    if turn.status != BotTurn.Status.GENERATING or not settings.BOT_MCP_ENABLED:
        return False
    spec, args = _candidate(turn, scenario)
    if spec is None:
        return False
    server = BotMcpServer.objects.filter(key=spec.server_key).first()
    if not _eligible(turn, server, spec) or BotMcpRequest.objects.filter(turn=turn).exists():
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
    if not (card.expires_at > timezone.now() and card.turn.status == "consent"):
        return False
    spec = _spec_for_server(card.server)
    if spec is None or not _eligible(card.turn, card.server, spec):
        return False
    if authorization.fingerprint(card.server) != card.provider_hash:
        return False
    _scenario, args = _scenario_arguments(spec, card.turn)
    return args is not None and authorization.digest(args) == card.arguments_hash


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
    spec = _spec_for_server(card.server)
    single = choice == "once"
    fields = dict(binding=binding, server=card.server, tool_name=spec.name,
                  scope=spec.data_scope, provider_hash=card.provider_hash)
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
    spec = _spec_for_server(card.server)
    snapshot = None
    for scenario in (spec.scenarios if spec is not None else ()):
        snapshot = authorization.offered(card.turn, scenario).get(spec.name)
        if snapshot:
            break
    if snapshot != (card.grant_id, 1):
        _close(card, "revoked")
        return None
    card.resumed_at = timezone.now()
    card.save(update_fields=["resumed_at"])
    card.turn.status = BotTurn.Status.PENDING
    card.turn.save(update_fields=["status", "updated_at"])
    return card.turn
