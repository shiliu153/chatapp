"""工具管理运营页（仅 bot.manage_tools）：DB 工具 CRUD、状态与派生可用性。"""

import json

from django.conf import settings
from django.contrib import messages
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from ops.decorators import staff_permission

from .agent.tools import handlers
from .agent.tools.registry import ToolError, ToolRegistry
from .models import BotModelConfig, BotTool
from .ops_views import _audit

PERM_MANAGE_TOOLS = "bot.manage_tools"


def _available_reason(tool):
    """按 spec §4.4 返回工具实际不可用原因；可用返回空串。"""
    if tool.status == "draft":
        return "草稿（未审核）"
    if tool.status == "disabled":
        return "远端工具已移除（自动停用）" if getattr(tool, "remote_missing", False) else "已停用"
    if tool.executor_type == "local" and handlers.get(tool.handler_key) is None:
        return "处理器缺失"
    if tool.executor_type == "mcp":
        if not getattr(settings, "BOT_MCP_ENABLED", False):
            return "MCP 总开关关闭"
        if tool.server is None:
            return "所属服务不存在"
        if tool.server.status != "active":
            return "所属服务" + ("未审核" if tool.server.status == "draft" else "已停用")
        if tool.server.health in ("mcp_definition_changed", "mcp_unavailable", "mcp_timeout",
                                  "mcp_target_denied", "mcp_credential"):
            return "服务健康异常：" + tool.server.health
    return ""


def _page_context(rows, **extra):
    """拼工具管理页的公共上下文（全局开关与模型验证状态）。"""
    context = {
        "rows": rows,
        "can_manage": True,
        "handlers": [item.key for item in handlers.all_handlers()],
        "bot_enabled": bool(getattr(settings, "BOT_ENABLED", False)),
        "agent_enabled": bool(getattr(settings, "BOT_AGENT_ENABLED", False)),
        "mcp_enabled": bool(getattr(settings, "BOT_MCP_ENABLED", False)),
        "verified_models": BotModelConfig.objects.filter(enabled=True, tools_verified=True).count(),
    }
    context.update(extra)
    return context


@staff_permission(PERM_MANAGE_TOOLS)
def bot_tools(request):
    """工具列表：配置状态、实际可用原因与操作入口。

    参数说明:
        request: 具备 ``bot.manage_tools`` 的后台请求。
    """
    rows = []
    for tool in BotTool.objects.select_related("server").order_by("name"):
        rows.append({"tool": tool, "reason": _available_reason(tool)})
    return render(request, "bot/tools.html", _page_context(rows))


def _parse_schema(raw):
    """解析后台 JSON Schema 文本；失败抛 ValueError。"""
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("schema_not_object")
    return value


@staff_permission(PERM_MANAGE_TOOLS)
def bot_tool_form(request, tool_id=None):
    """新建或编辑工具的表单（MCP 锁定字段只读展示）。

    参数说明:
        request: 具备 ``bot.manage_tools`` 的后台请求。
        tool_id: 编辑的工具主键；为空表示新建。
    """
    tool = get_object_or_404(BotTool.objects.select_related("server"), pk=tool_id) if tool_id else None
    return render(request, "bot/tool_form.html", _page_context(
        [], tool=tool, scenarios=["chat", "evidence"], error="",
        input_schema_text=json.dumps(tool.input_schema if tool else {}, ensure_ascii=False, indent=2),
        output_schema_text=json.dumps(tool.output_schema if tool else {}, ensure_ascii=False, indent=2)))


@staff_permission(PERM_MANAGE_TOOLS)
@require_POST
def bot_tool_save(request):
    """保存新建/编辑工具；校验失败 400 不落库。

    参数说明:
        request: 带表单字段的 POST 请求。
    """
    data = request.POST
    tool_id = data.get("tool_id")
    try:
        input_schema = _parse_schema(data["input_schema"])
        output_schema = _parse_schema(data["output_schema"])
        scenarios = data.getlist("scenarios")
        if tool_id:
            existing = get_object_or_404(BotTool, pk=int(tool_id))
            if existing.executor_type == "mcp":
                fields = {"display_name": data.get("display_name", ""),
                          "description": data["description"],
                          "guidance": data.get("guidance", ""), "scenarios": scenarios,
                          "data_scope": data["data_scope"],
                          "timeout_seconds": float(data["timeout_seconds"]),
                          "max_result_tokens": int(data["max_result_tokens"]),
                          "cache_ttl": int(data.get("cache_ttl") or 0),
                          "stale_seconds": int(data.get("stale_seconds") or 0)}
            else:
                fields = {"display_name": data.get("display_name", ""),
                          "description": data["description"],
                          "guidance": data.get("guidance", ""), "scenarios": scenarios,
                          "data_scope": data["data_scope"],
                          "timeout_seconds": float(data["timeout_seconds"]),
                          "max_result_tokens": int(data["max_result_tokens"]),
                          "input_schema": input_schema, "output_schema": output_schema,
                          "handler_key": data["handler_key"]}
            ToolRegistry.update(existing.pk, request.user, **fields)
            tool = existing
            _audit(request, "tool-update", None, f"tool={tool.pk}", perm=PERM_MANAGE_TOOLS)
        else:
            tool = ToolRegistry.create(
                request.user, name=data["name"], display_name=data.get("display_name", ""),
                description=data["description"], input_schema=input_schema,
                output_schema=output_schema, scenarios=scenarios, data_scope=data["data_scope"],
                guidance=data.get("guidance", ""), executor_type="local",
                handler_key=data["handler_key"], timeout_seconds=float(data["timeout_seconds"]),
                max_result_tokens=int(data["max_result_tokens"]))
            _audit(request, "tool-create", None, f"tool={tool.pk}", perm=PERM_MANAGE_TOOLS)
    except (KeyError, ValueError, TypeError, json.JSONDecodeError, ToolError) as exc:
        _audit(request, "tool-save-rejected", None, reason=type(exc).__name__,
               perm=PERM_MANAGE_TOOLS)
        messages.error(request, "保存失败，请检查字段与 JSON Schema。")
        return HttpResponseBadRequest("保存失败，请检查字段与 JSON Schema。")
    return redirect("ops:bot_tools")


@staff_permission(PERM_MANAGE_TOOLS)
@require_POST
def bot_tool_status(request, tool_id):
    """启用/停用/退回草稿。

    参数说明:
        request: POST 请求（``status`` 为目标状态）。
        tool_id: 工具主键。
    """
    try:
        ToolRegistry.set_status(tool_id, request.POST.get("status"), request.user)
    except ToolError as exc:
        _audit(request, "tool-status-rejected", None, reason=exc.category,
               perm=PERM_MANAGE_TOOLS)
        return HttpResponseBadRequest("状态切换失败：处理器或服务不可用")
    _audit(request, "tool-status", None,
           f"tool={tool_id} status={request.POST.get('status')}", perm=PERM_MANAGE_TOOLS)
    return redirect("ops:bot_tools")


@staff_permission(PERM_MANAGE_TOOLS)
@require_POST
def bot_tool_delete(request, tool_id):
    """物理删除工具（模板已有确认页）。

    参数说明:
        request: POST 请求。
        tool_id: 工具主键。
    """
    ToolRegistry.delete(tool_id, request.user)
    _audit(request, "tool-delete", None, f"tool={tool_id}", perm=PERM_MANAGE_TOOLS)
    return redirect("ops:bot_tools")
