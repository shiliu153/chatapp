"""按绑定、服务、轮次和授权版本控制工具可见性、消费与重发。"""

import hashlib
import json
import re
from urllib.parse import urlsplit

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from ..agent.tools.registry import ToolError, all_tools, get_tool, visible_specs
from ..models import BotMcpGrant, BotToolRun, BotTurn

DENIED = "mcp_denied"


def digest(value):
    """对已归一的 JSON 取稳定摘要。

    参数说明:
        value: 已确认的参数或审核的工具定义。
    """
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def fingerprint(server):
    """绑定展示的服务身份、审核版本及数据范围。

    参数说明:
        server: 审核过的日历服务。
    """
    spec = next((item for item in all_tools()
                 if item.executor_type == "mcp" and item.server_key == server.key), None)
    fields = [server.key, server.name, server.endpoint, server.credential_ref,
              server.definition_hash]
    if spec is not None:
        fields.extend([spec.name, spec.version, spec.data_scope])
    return digest(fields)


def _approved(server):
    """只认经审核且与部署策略完全一致的服务，代理负责约束最终连接地址。"""
    return (server.enabled and server.last_verified_at and target_allowed(server)
            and bool(re.fullmatch("[0-9a-f]{64}", server.definition_hash)))


def target_allowed(server):
    """检查发现、健康检查和实际调用共用的出站策略。

    参数说明:
        server: 由部署配置指定的服务。
    """
    target = settings.BOT_MCP_ENDPOINTS.get(server.key)
    if (not settings.BOT_MCP_PROXY
            or target != (server.endpoint, server.credential_ref)
            or server.protocol_version != "2025-11-25"
            or not server.max_concurrency or not server.timeout_ms):
        return False
    if server.credential_ref and not re.fullmatch(r"BOT_MCP_TOKEN_[A-Z0-9_]+", server.credential_ref):
        return False
    if not re.fullmatch(r"https://[a-z0-9.-]+(?::443)?/[a-zA-Z0-9_/.-]*", server.endpoint):
        return False
    host = urlsplit(server.endpoint).hostname
    return (bool(host and "." in host and host.rsplit(".", 1)[1].isalpha())
            and not host.endswith((".local", ".localhost", ".internal"))
            and ".." not in server.endpoint)


def _available(turn, spec):
    """每次查权都复查归属、灰度与期限，不接受跨绑定或主动消息。"""
    if (not settings.BOT_MCP_ENABLED or not settings.BOT_AGENT_ENABLED or not settings.BOT_ENABLED
            or not turn.mcp_capable or not turn.user_msg_id or spec is None
            or spec.executor_type != "mcp"):
        return BotMcpGrant.objects.none()
    return (BotMcpGrant.objects.select_related("server")
            .filter(binding_id=turn.binding_id, binding__status="active", binding__agent_enabled=True,
                    binding__memory_revision=turn.memory_revision,
                    tool_name=spec.name, scope=spec.data_scope, server__key=spec.server_key,
                    server__enabled=True, revoked_at=None)
            .filter(Q(expires_at=None) | Q(expires_at__gt=timezone.now()))
            .filter(Q(turn=turn) | Q(turn=None, arguments_hash="")))


def offered(turn, scenario):
    """只向本轮模型提供通过授权的本地工具定义。

    参数说明:
        turn: 用户轮次。
        scenario: 当前图场景。
    """
    snapshots = {}
    if settings.BOT_MCP_ENABLED and turn.mcp_capable:
        # 已恢复的申请只能复用当时确认的授权，撤销后新建的授权不能接管旧轮次。
        from ..models import BotMcpRequest

        card = BotMcpRequest.objects.filter(turn=turn).first()
        for spec in visible_specs(scenario, executor_type="mcp"):
            grants = _available(turn, spec).filter(consumed_at=None)
            if card:
                grants = grants.filter(pk=card.grant_id, revision=1)
            grant = grants.order_by("-turn_id", "-pk").first()
            if grant and _approved(grant.server) and grant.provider_hash == fingerprint(grant.server):
                snapshots[spec.name] = (grant.pk, grant.revision)
    return snapshots


def verify(turn, spec, snapshot, arguments=None, *, used=False):
    """按最初提供给模型的授权快照复核，不替换成后来新增的另一条授权。

    参数说明:
        turn: 本轮记录。
        spec: 本地工具。
        snapshot: 授权主键和版本。
        arguments: 网关确认的参数，重发仅检查已消费的授权。
        used: 是否已经完成授权消费。
    """
    if not snapshot:
        raise ToolError(DENIED)
    grant = _available(turn, spec).filter(pk=snapshot[0], revision=snapshot[1]).first()
    if not grant or not _approved(grant.server) or grant.provider_hash != fingerprint(grant.server):
        raise ToolError(DENIED)
    if grant.turn_id:
        if used != bool(grant.consumed_at):
            raise ToolError(DENIED)
        if not used and (not arguments or digest(arguments) != grant.arguments_hash):
            raise ToolError(DENIED)
    return grant


@transaction.atomic
def consume(run, spec, snapshot, arguments):
    """原子消费单次授权，并在任何 I/O 前写下授权版本。

    参数说明:
        run: 已认领的唯一执行步骤。
        spec: 本地工具。
        snapshot: 本轮授权。
        arguments: 通过网关的参数。
    """
    grant = verify(run.turn, spec, snapshot, arguments)
    if not BotTurn.objects.filter(pk=run.turn_id, mcp_claimed=False).update(mcp_claimed=True):
        raise ToolError(DENIED)
    run.turn.mcp_claimed = True
    if grant.turn_id:
        changed = BotMcpGrant.objects.filter(pk=grant.pk, revision=grant.revision,
                                             revoked_at=None, consumed_at=None).update(
                                                 consumed_at=timezone.now())
        if not changed:
            raise ToolError(DENIED)
    run.grant_id, run.grant_revision = snapshot
    run.save(update_fields=["grant", "grant_revision"])
    return grant.server


def ensure_current(run):
    """回填、发送与重试都按同一份授权记录复查。

    参数说明:
        run: 远程调用的审计记录。
    """
    spec = get_tool(run.tool_name)
    if not spec or run.tool_version != spec.version or run.server_key != spec.server_key:
        raise ToolError(DENIED)
    return verify(run.turn, spec, (run.grant_id, run.grant_revision), used=True).server


def send_guard(turn):
    """已生成正文在每个气泡发送前再次检查授权；权限失效时不再复用。

    参数说明:
        turn: 首发或补发的轮次。
    """
    run = BotToolRun.objects.filter(turn=turn, executor_type="mcp").first()
    if (not run or not run.grant_revision) and BotTurn.objects.filter(pk=turn.pk, mcp_claimed=True).exists():
        return lambda: False
    if not run or run.status != BotToolRun.Status.SUCCEEDED:
        return None

    def allowed():
        try:
            ensure_current(run)
            return True
        except ToolError:
            return False

    return allowed
