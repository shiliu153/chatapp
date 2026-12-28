"""单调用 MCP 会话。使用官方 SDK 类型与受限 Streamable HTTP，不启用反向能力。"""

import asyncio
import ipaddress
import json
import os
import re
import socket

import anyio
import httpx
from asgiref.sync import async_to_sync, sync_to_async
from django.conf import settings
from mcp import types

from ..agent.tools.registry import ToolError
from .authorization import ensure_server_current

DRIFT = "mcp_definition_changed"
PROTOCOL = "mcp_protocol"
BLOCKED = "mcp_target_denied"
CREDENTIAL = "mcp_credential"
TRANSIENT = "mcp_unavailable"


async def _public_host(host):
    """所有解析结果必须为公网单播。实际连接再由强制出口代理检查。"""
    answers = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    if not answers:
        raise ToolError(BLOCKED)
    for answer in answers:
        ip = ipaddress.ip_address(answer[4][0])
        if not ip.is_global or ip.is_multicast or ip.is_reserved or getattr(ip, "ipv4_mapped", None):
            raise ToolError(BLOCKED)


def _http_client(endpoint, credential):
    """每次调用新建会话，凭据仅来自经过审核的独立引用。"""
    headers = {"Accept": "application/json, text/event-stream", "Accept-Encoding": "identity"}
    if credential:
        token = os.environ.get(credential)
        if not token:
            raise ToolError(CREDENTIAL)
        headers["Authorization"] = f"Bearer {token}"
    return httpx.AsyncClient(base_url=endpoint, headers=headers, timeout=httpx.Timeout(3, connect=1),
                             trust_env=False, follow_redirects=False, proxy=settings.BOT_MCP_PROXY)


def _unique(pairs):
    """不接受 JSON 重名字段。"""
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ToolError(PROTOCOL)
    return obj


def _decode(raw, request_id):
    """只接受对应 ID 的单个结果，拒绝服务端请求与列表变化通知。"""
    obj = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(obj, dict):
        raise ToolError(PROTOCOL)
    if obj.get("method") == "notifications/tools/list_changed":
        raise ToolError(DRIFT)
    if set(obj) != {"jsonrpc", "id", "result"} or obj["id"] != request_id:
        raise ToolError(PROTOCOL)
    return types.JSONRPCResponse.model_validate(obj, strict=True).result


async def _result(response, request_id, limit):
    """对 JSON 与 SSE 都先限原始字节，再解析；SSE 首个有效事件即须为目标响应。"""
    mime = response.headers.get("content-type", "").split(";")[0].strip()
    if (mime not in {"application/json", "text/event-stream"}
            or response.headers.get("content-encoding", "identity") != "identity"):
        raise ToolError(PROTOCOL)
    data = bytearray()
    async for part in response.aiter_bytes():
        if len(data) + len(part) > limit:
            raise ToolError("result_too_large")
        data.extend(part)
        if mime == "text/event-stream":
            for event in bytes(data).replace(b"\r\n", b"\n").split(b"\n\n")[:-1]:
                lines = [s[5:].lstrip() for s in event.splitlines() if s.startswith(b"data:")]
                if lines and any(lines):
                    return _decode(b"\n".join(lines), request_id)
    if mime == "application/json":
        return _decode(data, request_id)
    raise ToolError(PROTOCOL)


async def _rpc(client, endpoint, method, request_id=None, params=None):
    """单个 POST，禁止重定向、隐式重试、未知响应与跨会话复用。"""
    packet = {"jsonrpc": "2.0", "method": method}
    if request_id:
        packet["id"] = request_id
    if params is not None:
        packet["params"] = params
    async with client.stream("POST", endpoint, json=packet) as response:
        if response.is_redirect:
            raise ToolError(BLOCKED)
        if response.status_code in (401, 403):
            raise ToolError(CREDENTIAL)
        if response.status_code == 429 or response.status_code >= 500:
            raise ToolError(TRANSIENT)
        if not request_id and response.status_code == 202:
            return None
        if not request_id or response.status_code != 200:
            raise ToolError(PROTOCOL)
        session = response.headers.get("Mcp-Session-Id")
        if session:
            if not re.fullmatch("[!-~]{1,256}", session):
                raise ToolError(PROTOCOL)
            if method == "initialize":
                client.headers["Mcp-Session-Id"] = session
            elif session != client.headers.get("Mcp-Session-Id"):
                # 允许服务端在每个响应里回显同一个会话号；换号或凭空冒出新会话仍按协议错误处理。
                raise ToolError(PROTOCOL)
        return await _result(response, request_id, settings.BOT_MCP_MAX_RESPONSE_BYTES)


async def _initialize(client, server):
    """握手：initialize + notifications/initialized，不获取工具目录。"""
    init = await _rpc(client, server.endpoint, "initialize", "init", {
        "protocolVersion": server.protocol_version, "capabilities": {},
        "clientInfo": {"name": "HeyChance", "version": "1"}})
    info = types.InitializeResult.model_validate(init)
    if info.protocolVersion != server.protocol_version or info.capabilities.tools is None:
        raise ToolError(DRIFT)
    client.headers["MCP-Protocol-Version"] = server.protocol_version
    await _rpc(client, server.endpoint, "notifications/initialized")


async def _discover(client, server):
    """只获取候选定义。至多四页，拒绝重名与超长列表。"""
    await _initialize(client, server)
    catalog = {}
    cursor = None
    for page in range(4):
        result = await _rpc(client, server.endpoint, "tools/list", f"list-{page}",
                            {"cursor": cursor} if cursor else {})
        listing = types.ListToolsResult.model_validate(result)
        for tool, raw in zip(listing.tools, result["tools"]):
            if tool.name in catalog or len(catalog) >= 64:
                raise ToolError(DRIFT)
            catalog[tool.name] = raw
        cursor = listing.nextCursor
        if not cursor:
            return catalog
    raise ToolError(DRIFT)


def _serialize_result(result):
    """把 MCP 调用结果原样转成可缓存、可回填的字典：content / structuredContent / isError。"""
    return {
        "content": [item.model_dump(mode="json", exclude_none=True) for item in result.content],
        "structuredContent": result.structuredContent,
        "isError": bool(result.isError),
    }


async def _session(run, server, spec, arguments, timeout):
    """初始化、调用和读完响应共享一个可取消的硬时限；结果原样返回，不重新解析。"""
    with anyio.fail_after(timeout):
        await _public_host(httpx.URL(server.endpoint).host)
        async with _http_client(server.endpoint, server.credential_ref) as client:
            await _initialize(client, server)
            current = await sync_to_async(ensure_server_current)(run)
            if (current.endpoint, current.credential_ref, current.definition_hash) != (
                    server.endpoint, server.credential_ref, server.definition_hash):
                raise ToolError(DRIFT)
            data = await _rpc(client, server.endpoint, "tools/call", "query",
                              {"name": spec.remote_tool, "arguments": arguments})
            result = types.CallToolResult.model_validate(data, strict=True)
            return _serialize_result(result)


def call(run, server, spec, arguments, timeout):
    """从同步 Celery worker 进入短生命周期的异步客户端。

    参数说明:
        run: 本轮认领的审计行。
        server: 已授权的服务。
        spec: 本地只读工具。
        arguments: 已通过白名单校验的参数。
        timeout: 扣除前期耗时后的剩余秒数。
    """
    if timeout <= 0:
        raise ToolError("timeout")
    try:
        return async_to_sync(_session)(run, server, spec, arguments, timeout)
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise ToolError("timeout") from exc
    except (httpx.TransportError, OSError) as exc:
        raise ToolError(TRANSIENT) from exc
    except (ValueError, RecursionError) as exc:
        raise ToolError(PROTOCOL) from exc
