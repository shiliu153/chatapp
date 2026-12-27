"""MCP 服务后台管理：新增/修改/删除、探测目录、审核启用、停用与导入远端工具。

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
    2026-12-28        改为后台服务管理与工具导入，去掉日历硬编码
"""

import json
import re
from types import SimpleNamespace
from urllib.parse import urlsplit

import anyio
import httpx
from asgiref.sync import async_to_sync
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from ..agent.tools.registry import (ERR_INVALID_ARGUMENTS, ERR_UNKNOWN_TOOL, ToolError,
                                    ToolRegistry, validate_schema)
from ..models import BotMcpServer, BotTool, BotToolRegistryState
from . import authorization, client


def _bump_registry() -> None:
    """递增注册表版本并清空进程内快照。"""
    BotToolRegistryState.bump()
    ToolRegistry.reset_cache()


async def _inspect(server):
    """只握手和列目录，使用业务调用相同的目标限制，不发送用户参数。"""
    with anyio.fail_after(min(5, settings.BOT_MCP_TIMEOUT_SECONDS, server.timeout_ms / 1000)):
        await client._public_host(urlsplit(server.endpoint).hostname)
        async with client._http_client(server.endpoint, server.credential_ref) as session:
            return await client._discover(session, server)


@transaction.atomic
def create_server(actor, *, key, name, endpoint, credential_ref="", protocol_version="2025-11-25",
                  timeout_ms=3000, max_concurrency=2):
    """新增 MCP 服务（初始 draft）；保存前校验目标与凭据引用。

    参数说明:
        actor: 操作人（超级管理员账号）。
        key: 服务 slug，创建后不可改。
        name: 人类可读服务名。
        endpoint: HTTPS 公网地址。
        credential_ref: 可空的 ``BOT_MCP_TOKEN_*`` 环境变量名。
        protocol_version: 协议版本（固定 2025-11-25）。
        timeout_ms: 单次调用超时毫秒。
        max_concurrency: 最大并发数。
    """
    key = str(key or "").strip()
    name = str(name or "").strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,49}", key) or not name:
        raise ToolError(ERR_INVALID_ARGUMENTS)
    if BotMcpServer.objects.filter(key=key).exists():
        raise ToolError(ERR_INVALID_ARGUMENTS)
    server = BotMcpServer(key=key, name=name, endpoint=str(endpoint or ""),
                          credential_ref=str(credential_ref or ""),
                          protocol_version=str(protocol_version or "2025-11-25"),
                          timeout_ms=int(timeout_ms or 0),
                          max_concurrency=int(max_concurrency or 0),
                          status="draft", created_by=actor, updated_by=actor)
    if not authorization.target_allowed(server):
        raise ToolError(client.BLOCKED)
    server.definition_hash = ""
    server.save()
    _bump_registry()
    return server


@transaction.atomic
def update_server(server_id, actor, **fields):
    """更新服务配置；改 endpoint/credential_ref/protocol_version 会退回 draft 并要求重新审核。

    参数说明:
        server_id: 服务主键。
        actor: 操作人。
        fields: 要更新的字段（name / endpoint / credential_ref / protocol_version /
            timeout_ms / max_concurrency）。
    """
    server = BotMcpServer.objects.select_for_update().get(pk=server_id)
    allowed = {"name", "endpoint", "credential_ref", "protocol_version", "timeout_ms",
               "max_concurrency"}
    if "key" in fields:
        if str(fields.pop("key") or "") != server.key:
            raise ToolError(ERR_INVALID_ARGUMENTS)
    if set(fields) - allowed:
        raise ToolError(ERR_INVALID_ARGUMENTS)
    changed = {key: value for key, value in fields.items()
               if hasattr(server, key) and getattr(server, key) != value}
    if not changed:
        return server
    candidate = SimpleNamespace(
        key=server.key,
        endpoint=changed.get("endpoint", server.endpoint),
        credential_ref=changed.get("credential_ref", server.credential_ref),
        protocol_version=changed.get("protocol_version", server.protocol_version),
        timeout_ms=changed.get("timeout_ms", server.timeout_ms),
        max_concurrency=changed.get("max_concurrency", server.max_concurrency),
    )
    if not authorization.target_allowed(candidate):
        raise ToolError(client.BLOCKED)
    security = {"endpoint", "credential_ref", "protocol_version"} & set(changed)
    for key, value in changed.items():
        setattr(server, key, value)
    if security:
        server.status = "draft"
        server.definition_hash = ""
        server.last_verified_at = None
        server.health = "unknown"
        server.candidate = {}
        server.candidate_digest = ""
    server.updated_by = actor
    server.save()
    _bump_registry()
    return server


@transaction.atomic
def delete_server(server_id, actor):
    """物理删除服务并级联删除绑定工具，递增注册表版本。

    参数说明:
        server_id: 服务主键。
        actor: 操作人。
    """
    server = BotMcpServer.objects.select_for_update().get(pk=server_id)
    BotTool.objects.filter(server_id=server.pk).delete()
    server.delete()
    _bump_registry()


def probe(server_id):
    """探测 MCP 服务目录并复核已审核版本，不自动启用服务。

    参数说明:
        server_id: 服务主键。
    """
    server = BotMcpServer.objects.get(pk=server_id)
    if not authorization.target_allowed(server):
        raise ToolError(client.BLOCKED)
    rows = BotMcpServer.objects.filter(pk=server.pk, endpoint=server.endpoint,
                                       credential_ref=server.credential_ref,
                                       definition_hash=server.definition_hash)
    try:
        catalog = async_to_sync(_inspect)(server)
        checksum = authorization.digest(catalog)
    except (ValueError, RecursionError, OSError, TimeoutError, httpx.HTTPError, ToolError) as exc:
        reason = exc.category if isinstance(exc, ToolError) else client.TRANSIENT
        fields = {"health": reason, "candidate": {}, "candidate_digest": ""}
        if reason in (client.DRIFT, client.BLOCKED, client.CREDENTIAL):
            fields["status"] = "disabled"
        rows.update(**fields)
        _bump_registry()
        return reason
    fields = {"candidate": catalog, "candidate_digest": checksum, "health": "ok",
              "last_verified_at": timezone.now()}
    if server.definition_hash and checksum != server.definition_hash:
        fields.update(status="disabled", health=client.DRIFT)
    rows.update(**fields)
    _bump_registry()
    return fields["health"]


@transaction.atomic
def approve(server_id, checksum, actor):
    """审核启用：提交的摘要必须与最近一次探测目录一致，且目录 Schema 可被网关解析。

    参数说明:
        server_id: 服务主键。
        checksum: 审核页面展示的候选摘要。
        actor: 操作人。
    """
    server = BotMcpServer.objects.select_for_update().get(pk=server_id)
    if not authorization.target_allowed(server):
        raise ToolError(client.BLOCKED)
    if server.status == "active":
        raise ToolError(ERR_INVALID_ARGUMENTS)
    candidate = server.candidate or {}
    if (not candidate or not server.candidate_digest or checksum != server.candidate_digest
            or checksum != authorization.digest(candidate)):
        raise ToolError(client.DRIFT)
    for raw in candidate.values():
        if not isinstance(raw, dict):
            raise ToolError(client.DRIFT)
        validate_schema(raw.get("inputSchema"))
        validate_schema(raw.get("outputSchema"))
    server.definition_hash = checksum
    server.last_verified_at = timezone.now()
    server.status = "active"
    server.health = "ok"
    server.updated_by = actor
    server.save()
    _bump_registry()
    return server


@transaction.atomic
def disable(server_id, actor):
    """停用服务，立即生效（下一个轮次不可见）。

    参数说明:
        server_id: 服务主键。
        actor: 操作人。
    """
    server = BotMcpServer.objects.select_for_update().get(pk=server_id)
    server.status = "disabled"
    server.updated_by = actor
    server.save()
    _bump_registry()
    return server


@transaction.atomic
def import_tool(server_id, remote_tool_name, actor):
    """从已审核服务的候选目录导入一个远端工具为 draft 的 ``BotTool``。

    参数说明:
        server_id: 服务主键。
        remote_tool_name: 远端工具名。
        actor: 操作人。
    """
    server = BotMcpServer.objects.select_for_update().get(pk=server_id)
    if not authorization.approved(server):
        raise ToolError(client.BLOCKED)
    remote_tool_name = str(remote_tool_name or "")
    raw = (server.candidate or {}).get(remote_tool_name)
    if not isinstance(raw, dict):
        raise ToolError(ERR_UNKNOWN_TOOL)
    if BotTool.objects.filter(server=server, remote_tool=remote_tool_name).exists():
        raise ToolError(ERR_INVALID_ARGUMENTS)
    existing = BotTool.objects.filter(name=remote_tool_name).first()
    if existing is not None:
        if (existing.server_id is None and existing.executor_type == "mcp"
                and existing.remote_tool == remote_tool_name and existing.status == "draft"):
            existing.server = server
            existing.description = str(raw.get("description") or existing.description or "")
            existing.input_schema = raw.get("inputSchema") or {}
            existing.output_schema = raw.get("outputSchema") or {}
            existing.timeout_seconds = min(5.0, server.timeout_ms / 1000)
            existing.updated_by = actor
            existing.save()
            _bump_registry()
            return existing
        raise ToolError(ERR_INVALID_ARGUMENTS)
    return ToolRegistry.create(
        actor, name=remote_tool_name, display_name=remote_tool_name,
        description=str(raw.get("description") or ""),
        input_schema=raw.get("inputSchema") or {}, output_schema=raw.get("outputSchema") or {},
        scenarios=[], data_scope="", executor_type="mcp", server=server,
        remote_tool=remote_tool_name,
        timeout_seconds=min(5.0, server.timeout_ms / 1000), max_result_tokens=128)


def summary(server):
    """展示审核原文与摘要，模板对远端文本执行自动转义。

    参数说明:
        server: 当前服务（可为 None）。
    """
    if server is None:
        return {"server": None, "checksum": "", "catalog": "{}"}
    return {"server": server, "checksum": server.candidate_digest or "",
            "catalog": json.dumps(server.candidate or {}, ensure_ascii=False, indent=2,
                                  sort_keys=True)}
