"""日历服务发现与审核，禁止从远端自动注册工具。

文件信息:
    文件名称          bot/mcp/operations.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-27        新增 MCP 授权与运维
"""

import json
from urllib.parse import urlsplit

import anyio
import httpx
from asgiref.sync import async_to_sync
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from ..agent.tools.holiday import HOLIDAY
from ..agent.tools.registry import ToolError
from ..models import BotMcpServer
from . import authorization, client


def configured():
    """仅按部署白名单获取或初始化禁用状态的服务。"""
    endpoint, credential = settings.BOT_MCP_ENDPOINTS.get(HOLIDAY.server_key, ("", ""))
    target = BotMcpServer(key=HOLIDAY.server_key, endpoint=endpoint, credential_ref=credential)
    if not authorization.target_allowed(target):
        raise ToolError(client.BLOCKED)
    with transaction.atomic():
        server, _ = BotMcpServer.objects.select_for_update().get_or_create(
            key=target.key, defaults={"endpoint": endpoint, "credential_ref": credential,
                                      "name": urlsplit(endpoint).hostname})
        if not authorization.target_allowed(server):
            server.endpoint, server.credential_ref = endpoint, credential
            server.name, server.enabled = urlsplit(endpoint).hostname, False
            server.candidate, server.definition_hash, server.last_verified_at = {}, "", None
            server.health = ""
            server.save()
        return server


async def _inspect(server):
    """只握手和列目录，使用业务调用相同的目标限制，不发送用户参数。"""
    with anyio.fail_after(min(5, settings.BOT_MCP_TIMEOUT_SECONDS, server.timeout_ms / 1000)):
        await client._public_host(urlsplit(server.endpoint).hostname)
        async with client._http_client(server.endpoint, server.credential_ref) as session:
            return await client._discover(session, server)


def _compatible(catalog):
    """仅接受本地契约覆盖的只读日历。"""
    tool = catalog.get(HOLIDAY.remote_tool, {})
    return (tool.get("inputSchema") == HOLIDAY.input_schema
            and tool.get("outputSchema") == HOLIDAY.output_schema)


def probe(server_id):
    """发现候选工具并检查已审核版本，健康检查绝不自动启用服务。

    参数说明:
        server_id: 运营台或命令行指定的服务主键。
    """
    server = BotMcpServer.objects.get(pk=server_id)
    if not authorization.target_allowed(server):
        raise ToolError(client.BLOCKED)
    rows = BotMcpServer.objects.filter(pk=server.pk, endpoint=server.endpoint,
                                       credential_ref=server.credential_ref,
                                       definition_hash=server.definition_hash)
    try:
        catalog = async_to_sync(_inspect)(server)
        if not _compatible(catalog):
            raise ToolError(client.DRIFT)
        checksum = authorization.digest(catalog)
    except (ValueError, RecursionError, OSError, TimeoutError, httpx.HTTPError, ToolError) as exc:
        reason = exc.category if isinstance(exc, ToolError) else client.TRANSIENT
        fields = {"health": reason, "candidate": {}}
        if reason in (client.DRIFT, client.BLOCKED, client.CREDENTIAL):
            fields["enabled"] = False
        rows.update(**fields)
        return reason
    fields = {"candidate": catalog, "health": "ok"}
    if server.definition_hash and checksum != server.definition_hash:
        fields.update(enabled=False, health=client.DRIFT)
    rows.update(**fields)
    return fields["health"]


@transaction.atomic
def review(action, checksum=""):
    """停用立即生效，只有运营确认看到的目录摘要才启用。

    参数说明:
        action: approve 或 disable。
        checksum: 审核页面展示的候选摘要。
    """
    server = BotMcpServer.objects.select_for_update().filter(key=HOLIDAY.server_key).first()
    if not server:
        raise ToolError("mcp_missing")
    if action == "disable":
        server.enabled = False
        server.candidate = {}
    elif (action == "approve" and authorization.target_allowed(server)
          and _compatible(server.candidate) and checksum == authorization.digest(server.candidate)):
        server.enabled = True
        server.definition_hash = checksum
        server.last_verified_at = timezone.now()
    else:
        raise ToolError(client.DRIFT)
    server.save()
    return server


def summary(server):
    """展示审核原文与摘要，模板对远端文本执行自动转义。

    参数说明:
        server: 当前服务。
    """
    return {"server": server, "checksum": authorization.digest(server.candidate) if server.candidate else "",
            "catalog": json.dumps(server.candidate, ensure_ascii=False, indent=2, sort_keys=True)}
