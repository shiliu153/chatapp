"""MCP 服务审核与目标校验：不再有按用户授权（grant/snapshot）逻辑。"""

import hashlib
import json
import re
from urllib.parse import urlsplit

from django.conf import settings

from ..agent.tools.registry import ToolError, get_tool

DENIED = "mcp_denied"


def digest(value):
    """对已归一的 JSON 取稳定 SHA-256 摘要（目录与参数用）。

    参数说明:
        value: 可 JSON 序列化的值。
    """
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def target_allowed(server):
    """保存与调用共用的目标校验：HTTPS 公网、端口 443、代理必须存在、凭据引用合规。

    参数说明:
        server: 待校验的 ``BotMcpServer`` 实例。
    """
    if (not settings.BOT_MCP_PROXY or not server.endpoint or not server.key
            or server.protocol_version != "2025-11-25" or not server.max_concurrency
            or not server.timeout_ms):
        return False
    if server.credential_ref and not re.fullmatch(r"BOT_MCP_TOKEN_[A-Z0-9_]+", server.credential_ref):
        return False
    if not re.fullmatch(r"https://[a-z0-9.-]+(?::443)?/[a-zA-Z0-9_/.-]*", server.endpoint or ""):
        return False
    host = urlsplit(server.endpoint).hostname or ""
    return (bool(host and "." in host and host.rsplit(".", 1)[1].isalpha())
            and not host.endswith((".local", ".localhost", ".internal")) and ".." not in server.endpoint)


def approved(server):
    """服务是否已审核启用且目标仍合规。

    参数说明:
        server: 待校验的 ``BotMcpServer`` 实例（可为 None）。
    """
    return bool(server and server.status == "active" and server.last_verified_at
                and server.definition_hash and re.fullmatch("[0-9a-f]{64}", server.definition_hash)
                and target_allowed(server))


def ensure_server_current(run):
    """回填/发送前/调用前复查：工具仍绑定同一已审核服务且定义未变。

    参数说明:
        run: 远程调用的 ``BotToolRun`` 审计记录。
    """
    from ..models import BotMcpServer

    spec = get_tool(run.tool_name)
    if (not getattr(settings, "BOT_MCP_ENABLED", False) or spec is None
            or spec.executor_type != "mcp" or run.tool_version != spec.version):
        raise ToolError(DENIED)
    server = BotMcpServer.objects.filter(key=run.server_key).first()
    if server is None or not approved(server) or spec.server is None or spec.server.pk != server.pk:
        raise ToolError(DENIED)
    return server
