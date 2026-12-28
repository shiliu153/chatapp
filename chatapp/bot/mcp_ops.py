"""MCP 服务管理运营页（仅 bot.manage_tools）：服务 CRUD、探测、审核、导入工具与停用删除。"""

import re

from django.conf import settings
from django.contrib import messages
from django.db import IntegrityError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from ops.decorators import staff_permission

from .agent.tools.registry import ToolError
from .mcp import operations
from .models import BotMcpServer
from .ops_views import _audit
from .tasks import probe_mcp
from .tool_ops import _available_reason

PERM_MANAGE_TOOLS = "bot.manage_tools"


def _page_context(rows, **extra):
    """拼 MCP 服务管理页上下文。"""
    context = {
        "rows": rows,
        "is_mcp": True,
        "settings_route": "bot_mcp",
        "mcp_enabled": bool(getattr(settings, "BOT_MCP_ENABLED", False)),
        "proxy_configured": bool(getattr(settings, "BOT_MCP_PROXY", "")),
    }
    context.update(extra)
    return context


@staff_permission(PERM_MANAGE_TOOLS)
def bot_mcp(request):
    """MCP 服务列表页：状态、健康、候选目录、摘要与操作入口。

    参数说明:
        request: 具备 ``bot.manage_tools`` 的后台请求。
    """
    rows = []
    servers = BotMcpServer.objects.prefetch_related("tools").order_by("key")
    for server in servers:
        tools = sorted(server.tools.all(), key=lambda tool: tool.name)
        review = bool(server.candidate and server.candidate_digest and server.status != "active")
        rows.append({
            "server": server,
            "enabled_count": sum(tool.status == "active" for tool in tools),
            "review": review,
            "unhealthy": server.health not in ("ok", "", "unknown"),
            "summary": operations.summary(server),
            "tools": [{"tool": tool, "reason": _available_reason(tool)} for tool in tools],
        })
    return render(request, "bot/mcp.html", _page_context(rows))


@staff_permission(PERM_MANAGE_TOOLS)
def server_form(request, server_id=None):
    """新建或编辑 MCP 服务表单。

    参数说明:
        request: 具备 ``bot.manage_tools`` 的后台请求。
        server_id: 编辑的服务主键；为空表示新建。
    """
    server = get_object_or_404(BotMcpServer, pk=server_id) if server_id else None
    return render(request, "bot/mcp_form.html", _page_context([], server=server, values=server))


def _server_list(server):
    """返回服务所在行，便于接着探测或审核。"""
    return redirect(f'{reverse("ops:bot_mcp")}#server-{server.pk}')


@staff_permission(PERM_MANAGE_TOOLS)
@require_POST
def server_save(request):
    """保存新建/编辑的 MCP 服务；校验失败不落库并提示原因。

    参数说明:
        request: 带服务表单字段的 POST 请求。
    """
    data = request.POST
    server_id = data.get("server_id")
    if server_id and not re.fullmatch(r"[0-9]{1,19}", server_id):
        raise Http404
    server = get_object_or_404(BotMcpServer, pk=server_id) if server_id else None
    key = server.key if server else data.get("key", "").strip()
    ref = data.get("credential_ref", "").strip()
    endpoint = data.get("endpoint", "").strip()
    error = "请检查超时和并发数，均需填写正整数。"
    try:
        fields = {
            "name": data.get("name", "").strip() or key, "endpoint": endpoint,
            "credential_ref": ref,
            "protocol_version": data.get("protocol_version", "2025-11-25"),
            "timeout_ms": int(data.get("timeout_ms") or 3000),
            "max_concurrency": int(data.get("max_concurrency") or 2),
        }
        if not (0 < fields["timeout_ms"] <= 2147483647 and 0 < fields["max_concurrency"] <= 32767):
            raise ValueError
        if len(fields["name"]) > 80 or not re.fullmatch("[a-z0-9][a-z0-9_-]{0,49}", key):
            error = "请填写显示名和有效的服务标识。"
            raise ValueError
        if ref and not re.fullmatch(r"BOT_MCP_TOKEN_[A-Z0-9_]{1,50}", ref):
            error = "凭据只能填写 BOT_MCP_TOKEN_ 开头的环境变量名，请勿填写密钥。"
            raise ValueError
        if not server and BotMcpServer.objects.filter(key=key).exists():
            error = "服务标识已存在，请换一个标识或编辑已有服务。"
            raise ValueError
        error = "请检查公网 HTTPS 地址、协议版本及出口代理配置。"
        if len(endpoint) > 200:
            raise ValueError
        if server:
            server = operations.update_server(server.pk, request.user, **fields)
            action = "mcp-update"
        else:
            server = operations.create_server(request.user, key=key, **fields)
            action = "mcp-create"
    except (KeyError, ValueError, TypeError, ToolError, IntegrityError) as exc:
        reason = exc.category if isinstance(exc, ToolError) else type(exc).__name__
        _audit(request, "mcp-save-rejected", None, reason=reason, perm=PERM_MANAGE_TOOLS)
        values = data.dict()
        values["key"] = key
        if not re.fullmatch(r"BOT_MCP_TOKEN_[A-Z0-9_]{1,50}", ref):
            values["credential_ref"] = ""
        if any(char in endpoint for char in "?@#"):
            values["endpoint"] = ""
        return render(request, "bot/mcp_form.html", _page_context(
            [], server=server, values=values, error=error), status=400)
    _audit(request, action, None, f"server={server.pk}", perm=PERM_MANAGE_TOOLS)
    messages.success(request, "配置已保存，请探测服务并审核目录。" if server.status == "draft" else "服务配置已保存。")
    return _server_list(server)


@staff_permission(PERM_MANAGE_TOOLS)
@require_POST
def server_probe(request, server_id):
    """入队探测/健康检查任务。

    参数说明:
        request: POST 请求。
        server_id: 服务主键。
    """
    server = get_object_or_404(BotMcpServer, pk=server_id)
    probe_mcp.delay(server.pk)
    _audit(request, "mcp-probe", None, f"server={server.pk}", perm=PERM_MANAGE_TOOLS)
    messages.info(request, "已提交服务检查，请稍后刷新查看结果。")
    return _server_list(server)


@staff_permission(PERM_MANAGE_TOOLS)
@require_POST
def server_approve(request, server_id):
    """按提交的候选摘要审核启用服务。

    参数说明:
        request: POST 请求（``digest`` 为审核页面展示的摘要）。
        server_id: 服务主键。
    """
    try:
        server = operations.approve(server_id, request.POST.get("digest", ""), request.user)
    except ToolError as exc:
        _audit(request, "mcp-approve-rejected", None, reason=exc.category,
               perm=PERM_MANAGE_TOOLS)
        messages.error(request, "审核失败：摘要不一致或目录格式不合法。")
        return redirect("ops:bot_mcp")
    _audit(request, "mcp-approve", None, f"server={server.pk}", perm=PERM_MANAGE_TOOLS)
    messages.success(request, "服务已启用，工具目录已同步。")
    return _server_list(server)


@staff_permission(PERM_MANAGE_TOOLS)
@require_POST
def server_disable(request, server_id):
    """停用服务，立即生效。

    参数说明:
        request: POST 请求。
        server_id: 服务主键。
    """
    server = operations.disable(server_id, request.user)
    _audit(request, "mcp-disable", None, f"server={server.pk}", perm=PERM_MANAGE_TOOLS)
    messages.success(request, "服务已停用。")
    return _server_list(server)


@staff_permission(PERM_MANAGE_TOOLS)
@require_POST
def server_delete(request, server_id):
    """物理删除服务并级联删除绑定工具。

    参数说明:
        request: POST 请求。
        server_id: 服务主键。
    """
    operations.delete_server(server_id, request.user)
    _audit(request, "mcp-delete", None, f"server={server_id}", perm=PERM_MANAGE_TOOLS)
    messages.success(request, "服务及其绑定工具已删除。")
    return redirect("ops:bot_mcp")


@staff_permission(PERM_MANAGE_TOOLS)
@require_POST
def server_import(request, server_id):
    """从候选目录导入远端工具为草稿，然后跳到工具编辑页。

    参数说明:
        request: POST 请求（``remote_tool`` 为远端工具名）。
        server_id: 服务主键。
    """
    remote_tool = request.POST.get("remote_tool", "")
    try:
        tool = operations.import_tool(server_id, remote_tool, request.user)
    except ToolError as exc:
        _audit(request, "mcp-import-rejected", None, reason=exc.category,
               perm=PERM_MANAGE_TOOLS)
        messages.error(request, "导入失败：工具不存在、重复导入或服务未审核。")
        return redirect("ops:bot_mcp")
    _audit(request, "mcp-import", None, f"server={server_id} tool={tool.pk}",
           perm=PERM_MANAGE_TOOLS)
    messages.success(request, "已生成工具草稿，请补全场景、数据范围与限额后启用。")
    return redirect("ops:bot_tool_edit", tool.pk)
