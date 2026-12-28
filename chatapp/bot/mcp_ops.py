"""MCP 服务管理运营页（仅 bot.manage_tools）：服务 CRUD、探测、审核、导入工具与停用删除。"""

import json

from django.conf import settings
from django.contrib import messages
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from ops.decorators import staff_permission

from .agent.tools.registry import ToolError
from .mcp import operations
from .models import BotMcpServer
from .ops_views import _audit
from .tasks import probe_mcp

PERM_MANAGE_TOOLS = "bot.manage_tools"


def _page_context(rows, **extra):
    """拼 MCP 服务管理页上下文。"""
    context = {
        "rows": rows,
        "can_manage": True,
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
    servers = (BotMcpServer.objects.annotate(tool_count=Count("tools"))
               .prefetch_related("tools").order_by("key"))
    for server in servers:
        catalog = server.candidate or {}
        rows.append({
            "server": server,
            "tool_count": server.tool_count,
            "summary": operations.summary(server),
            "remote_tools": list(catalog.keys()) if isinstance(catalog, dict) else [],
            "tools": list(server.tools.all()),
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
    return render(request, "bot/mcp_form.html", _page_context([], server=server))


@staff_permission(PERM_MANAGE_TOOLS)
@require_POST
def server_save(request):
    """保存新建/编辑的 MCP 服务；校验失败不落库并提示原因。

    参数说明:
        request: 带服务表单字段的 POST 请求。
    """
    data = request.POST
    server_id = data.get("server_id")
    try:
        fields = {
            "name": data.get("name", ""), "endpoint": data.get("endpoint", ""),
            "credential_ref": data.get("credential_ref", ""),
            "protocol_version": data.get("protocol_version", "2025-11-25"),
            "timeout_ms": int(data.get("timeout_ms") or 3000),
            "max_concurrency": int(data.get("max_concurrency") or 2),
        }
        if server_id:
            server = operations.update_server(int(server_id), request.user, **fields)
            action = "mcp-update"
        else:
            server = operations.create_server(request.user, key=data.get("key", ""), **fields)
            action = "mcp-create"
    except (KeyError, ValueError, TypeError, ToolError) as exc:
        reason = exc.category if isinstance(exc, ToolError) else type(exc).__name__
        _audit(request, "mcp-save-rejected", None, reason=reason, perm=PERM_MANAGE_TOOLS)
        messages.error(request, "保存失败：请检查服务地址、凭据引用、代理与超时配置。")
        return redirect("ops:bot_mcp")
    _audit(request, action, None, f"server={server.pk}", perm=PERM_MANAGE_TOOLS)
    messages.success(request, "服务配置已保存。")
    return redirect("ops:bot_mcp")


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
    return redirect("ops:bot_mcp")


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
    messages.success(request, "服务已审核启用，远端工具已自动导入并启用。")
    return redirect("ops:bot_mcp")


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
    return redirect("ops:bot_mcp")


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
