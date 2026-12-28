"""工具管理运营页（仅 bot.manage_tools）：DB 工具 CRUD、状态与派生可用性。"""

import json
import math

from django.conf import settings
from django.contrib import messages
from django.db import IntegrityError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from ops.decorators import staff_permission

from .agent.tools import handlers
from .agent.tools.registry import ToolError, ToolRegistry, validate_schema
from .models import BotModelConfig, BotTool
from .ops_views import _audit

PERM_MANAGE_TOOLS = "bot.manage_tools"


def _available_reason(tool):
    """按 spec §4.4 返回工具实际不可用原因；可用返回空串。"""
    if tool.status == "draft":
        return "草稿（未审核）"
    if tool.status == "disabled":
        return "远端工具已移除（自动停用）" if getattr(tool, "remote_missing", False) else "已停用"
    if not tool.scenarios:
        return "未选择场景"
    if tool.executor_type == "local" and handlers.get(tool.handler_key) is None:
        return "处理器缺失"
    if tool.executor_type == "mcp":
        if not getattr(settings, "BOT_MCP_ENABLED", False):
            return "MCP 总开关关闭"
        if tool.server is None:
            return "所属服务不存在"
        if tool.server.status != "active":
            return "所属服务" + ("未审核" if tool.server.status == "draft" else "已停用")
        if not tool.server.definition_hash:
            return "缺少审核摘要"
        if tool.server.health in ("mcp_definition_changed", "mcp_unavailable", "mcp_timeout",
                                  "mcp_target_denied", "mcp_credential"):
            return "服务健康异常：" + tool.server.health
    return ""


def _page_context(rows, **extra):
    """拼工具管理页的公共上下文（全局开关与模型验证状态）。"""
    context = {
        "rows": rows,
        "settings_route": "bot_tools",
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
    tools = BotTool.objects.select_related("server", "updated_by")
    for tool in tools.order_by("executor_type", "server__key", "name"):
        rows.append({"tool": tool, "reason": _available_reason(tool)})
    return render(request, "bot/tools.html", _page_context(rows))


def _tool_editor(request, tool, error=""):
    """校验失败时保留输入，MCP 的只读定义始终从数据库读取。"""
    values = request.POST.dict() if error else tool
    selected = request.POST.getlist("scenarios") if error else (tool.scenarios if tool else ["chat"])

    def schema_text(field):
        if error and (not tool or tool.executor_type == "local"):
            return values.get(field, "")
        schema = getattr(tool, field) if tool else {"type": "object", "properties": {}}
        return json.dumps(schema, ensure_ascii=False, indent=2)

    return render(request, "bot/tool_form.html", _page_context(
        [], tool=tool, values=values, selected=selected, error=error,
        input_schema_text=schema_text("input_schema"), output_schema_text=schema_text("output_schema")),
        status=400 if error else 200)


@staff_permission(PERM_MANAGE_TOOLS)
def bot_tool_form(request, tool_id=None):
    """新建或编辑工具的表单（MCP 锁定字段只读展示）。

    参数说明:
        request: 具备 ``bot.manage_tools`` 的后台请求。
        tool_id: 编辑的工具主键；为空表示新建。
    """
    tool = get_object_or_404(BotTool.objects.select_related("server"), pk=tool_id) if tool_id else None
    return _tool_editor(request, tool)


@staff_permission(PERM_MANAGE_TOOLS)
@require_POST
def bot_tool_save(request):
    """保存新建/编辑工具；校验失败 400 不落库。

    参数说明:
        request: 带表单字段的 POST 请求。
    """
    data = request.POST
    tool_id = data.get("tool_id")
    if tool_id and (not tool_id.isdecimal() or len(tool_id) > 19):
        raise Http404
    tool = get_object_or_404(BotTool, pk=tool_id) if tool_id else None
    error = "请补全描述、数据范围与使用限额。"
    try:
        fields = {
            "display_name": data.get("display_name", "").strip(),
            "description": data["description"].strip(), "guidance": data.get("guidance", ""),
            "scenarios": data.getlist("scenarios"), "data_scope": data["data_scope"].strip(),
            "timeout_seconds": float(data["timeout_seconds"]),
            "max_result_tokens": int(data["max_result_tokens"]),
        }
        if (not fields["description"] or not fields["data_scope"] or len(fields["data_scope"]) > 80
                or len(fields["display_name"]) > 80 or not math.isfinite(fields["timeout_seconds"])
                or fields["timeout_seconds"] <= 0 or not 0 < fields["max_result_tokens"] <= 2147483647):
            raise ValueError
        if not fields["scenarios"] or set(fields["scenarios"]) - {"chat", "evidence"}:
            error = "请至少选择一个使用场景。"
            raise ValueError
        if tool and tool.executor_type == "mcp":
            error = "缓存时间需填写非负整数。"
            for key in ("cache_ttl", "stale_seconds"):
                fields[key] = int(data.get(key) or 0)
                if not 0 <= fields[key] <= 2147483647:
                    raise ValueError
        else:
            for key, label in (("input_schema", "输入"), ("output_schema", "输出")):
                error = f"{label} Schema 有误，请填写包含 type 和 properties 的 JSON 对象。"
                fields[key] = json.loads(data[key])
                validate_schema(fields[key])
            error = "请选择已部署的本地处理器。"
            if not handlers.get(data["handler_key"]):
                raise ValueError
            fields["handler_key"] = data["handler_key"]
        if tool:
            error = "请检查工具绑定的服务、处理器和使用范围。"
            ToolRegistry.update(tool.pk, request.user, **fields)
            action = "tool-update"
        else:
            error = "请填写不超过 64 个字符且未被占用的工具名。"
            name = data["name"].strip()
            if not name or len(name) > 64:
                raise ValueError
            tool = ToolRegistry.create(request.user, name=name, executor_type="local", **fields)
            action = "tool-create"
    except (KeyError, ValueError, TypeError, RecursionError, IntegrityError, ToolError) as exc:
        _audit(request, "tool-save-rejected", None, reason=type(exc).__name__,
               perm=PERM_MANAGE_TOOLS)
        return _tool_editor(request, tool, error)
    _audit(request, action, None, f"tool={tool.pk}", perm=PERM_MANAGE_TOOLS)
    messages.success(request, "已保存为草稿，请确认后启用。" if tool.status == "draft" else "工具配置已保存。")
    return redirect("ops:bot_tools")


@staff_permission(PERM_MANAGE_TOOLS)
@require_POST
def bot_tool_status(request, tool_id):
    """启用/停用/退回草稿。

    参数说明:
        request: POST 请求（``status`` 为目标状态）。
        tool_id: 工具主键。
    """
    target = reverse("ops:bot_tools")
    if request.POST.get("source") == "mcp":
        tool = get_object_or_404(BotTool, pk=tool_id)
        if tool.server_id:
            target = f'{reverse("ops:bot_mcp")}#server-{tool.server_id}'
    try:
        ToolRegistry.set_status(tool_id, request.POST.get("status"), request.user)
    except ToolError as exc:
        _audit(request, "tool-status-rejected", None, reason=exc.category,
               perm=PERM_MANAGE_TOOLS)
        messages.error(request, "切换失败，请检查处理器、服务审核状态和工具配置。")
        return redirect(target)
    _audit(request, "tool-status", None,
           f"tool={tool_id} status={request.POST.get('status')}", perm=PERM_MANAGE_TOOLS)
    return redirect(target)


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
