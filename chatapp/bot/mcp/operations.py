"""MCP 服务后台管理：新增/修改/删除、探测目录、审核启用、停用、自动导入与周期同步工具。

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
    2026-12-28        审核后自动导入全部远端工具；探测时自动同步新增 / 消失的工具
"""

import json
import logging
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
                                    ToolRegistry)
from ..models import BotMcpServer, BotTool, BotToolRegistryState
from . import authorization, client

logger = logging.getLogger(__name__)


def _bump_registry() -> None:
    """递增注册表版本并清空进程内快照。"""
    BotToolRegistryState.bump()
    ToolRegistry.reset_cache()


def _input_schema(raw):
    """整理远端 ``inputSchema``：非 dict 或为空时给最小对象 Schema。"""
    schema = raw.get("inputSchema") if isinstance(raw, dict) else None
    if not isinstance(schema, dict) or not schema:
        return {"type": "object", "properties": {}}
    return schema


@transaction.atomic
def _sync_tools(server, actor=None):
    """按候选目录同步绑定工具：新工具自动启用、已有工具更新定义、消失的工具自动停用。

    参数说明:
        server: 已审核启用的 ``BotMcpServer``（读 ``candidate`` 与 ``timeout_ms``）。
        actor: 操作人（后台审核时传管理员，周期探测传 ``None``）。

    返回参数:
        True 表示注册表快照有变化（已 bump revision）。

    备注信息:
        - 新工具默认 ``scenarios=["chat"]``、不限缓存、超时取服务超时的 1~5 秒；
        - 已有工具的远端定义变化时 ``version+1``，管理员改过的场景 / 限额 / 缓存 / 启停保持不变；
        - 只自动停用从目录里消失的 active 工具并标 ``remote_missing``，重新出现时自动恢复；
          管理员手动停用的工具不会被自动重新启用。
    """
    candidate = server.candidate or {}
    remote_names = {str(name) for name, raw in candidate.items() if isinstance(raw, dict)}
    changed = False
    now = timezone.now()
    for remote_name in sorted(remote_names):
        raw = candidate[remote_name]
        description = str(raw.get("description") or remote_name)
        input_schema = _input_schema(raw)
        output_schema = raw.get("outputSchema") if isinstance(raw.get("outputSchema"), dict) else {}
        tool = BotTool.objects.filter(server=server, remote_tool=remote_name).first()
        if tool is None:
            default_scope = f"public_mcp:{server.key}:{remote_name}"[:80]
            default_timeout = max(0.1, min(5.0, server.timeout_ms / 1000))
            legacy = BotTool.objects.filter(
                name=remote_name, executor_type="mcp", remote_tool=remote_name,
                server__isnull=True, status="draft").first()
            if legacy is not None:
                legacy.server = server
                legacy.display_name = legacy.display_name or remote_name[:80]
                legacy.description = description
                legacy.input_schema = input_schema
                legacy.output_schema = output_schema
                legacy.scenarios = ["chat"]
                legacy.data_scope = default_scope
                legacy.timeout_seconds = default_timeout
                legacy.max_result_tokens = 600
                legacy.cache_ttl = 0
                legacy.stale_seconds = 0
                legacy.remote_missing = False
                legacy.status = "active"
                legacy.approved_by = actor
                legacy.approved_at = now
                legacy.updated_by = actor
                legacy.version += 1
                legacy.save()
                changed = True
                continue
            name = remote_name
            if BotTool.objects.filter(name=name).exists():
                name = f"{server.key}_{remote_name}"[:64]
                if BotTool.objects.filter(name=name).exists():
                    logger.warning("MCP 工具名冲突，跳过自动导入 server=%s tool=%s",
                                   server.key, remote_name)
                    continue
            BotTool.objects.create(
                name=name[:64], display_name=remote_name[:80], description=description,
                input_schema=input_schema, output_schema=output_schema, scenarios=["chat"],
                data_scope=default_scope,
                executor_type="mcp", server=server, remote_tool=remote_name,
                timeout_seconds=default_timeout,
                max_result_tokens=600, cache_ttl=0, stale_seconds=0, status="active",
                approved_by=actor, approved_at=now, created_by=actor, updated_by=actor,
            )
            changed = True
            continue
        fields = {}
        if tool.description != description:
            fields["description"] = description
        if tool.input_schema != input_schema:
            fields["input_schema"] = input_schema
        if tool.output_schema != output_schema:
            fields["output_schema"] = output_schema
        if tool.remote_missing and tool.status == "disabled":
            tool.status = "active"
            tool.remote_missing = False
            tool.approved_by = actor
            tool.approved_at = now
            fields.update(status="active", remote_missing=False,
                          approved_by=actor, approved_at=now)
        if not fields:
            continue
        for key, value in fields.items():
            setattr(tool, key, value)
        if {"description", "input_schema", "output_schema"} & set(fields):
            tool.version += 1
        if actor is not None:
            tool.updated_by = actor
            fields["updated_by"] = actor
        tool.save(update_fields=[*fields, "version", "updated_at"])
        changed = True
    for tool in BotTool.objects.filter(server=server).exclude(remote_tool__in=remote_names):
        if tool.status != "active":
            continue
        tool.status = "disabled"
        tool.remote_missing = True
        if actor is not None:
            tool.updated_by = actor
        tool.save(update_fields=["status", "remote_missing", "updated_by", "updated_at", "version"])
        changed = True
    if changed:
        _bump_registry()
    return changed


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
    """探测 MCP 服务目录；已启用的服务自动同步工具（新增 / 更新 / 消失停用），不自动启用服务。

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
        logger.warning("MCP 目录摘要变化（自动同步工具）server=%s", server.key)
        if server.status == "active":
            fields["definition_hash"] = checksum
    updated = rows.update(**fields)
    _bump_registry()
    if updated and server.status == "active":
        fresh = BotMcpServer.objects.filter(pk=server.pk, status="active").first()
        if fresh is not None:
            _sync_tools(fresh)
    return fields["health"]


@transaction.atomic
def approve(server_id, checksum, actor):
    """审核启用并自动导入全部远端工具为已启用（默认 chat 场景、不限缓存）；Schema 原样透传。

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
    server.definition_hash = checksum
    server.last_verified_at = timezone.now()
    server.status = "active"
    server.health = "ok"
    server.updated_by = actor
    server.save()
    _sync_tools(server, actor)
    _bump_registry()
    return server


def probe_all():
    """周期探测所有已启用（active）的 MCP 服务并自动同步工具目录。

    返回参数:
        ``{server_key: health}`` 字典；单个服务异常只记日志，不中断其余服务。
    """
    result = {}
    for server in BotMcpServer.objects.filter(status="active").only("pk", "key").order_by("key"):
        try:
            result[server.key] = probe(server.pk)
        except Exception as exc:  # noqa: BLE001  单服务故障不能打断整轮同步
            logger.warning("MCP 周期探测异常 server=%s err=%s", server.key, type(exc).__name__)
            result[server.key] = "mcp_unavailable"
    return result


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
