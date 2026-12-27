"""搭子只读工具的用户授权接口。

文件信息:
    文件名称          bot/mcp/api.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-27        新增 MCP 授权与运维
"""

from django.conf import settings
from django.core.cache import cache
from django.db.models import Q
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from ..models import BotMcpGrant, BotMcpRequest, BotToolRun
from ..views import _active_binding, _error
from . import consent


class McpMessageSerializer(serializers.Serializer):
    """仅登记消息编号和收件搭子，不传聊天内容。"""

    msg_id = serializers.RegexField(r"^[1-9][0-9]{0,18}$")
    bot_user_id = serializers.IntegerField(min_value=1)


class McpDecisionSerializer(serializers.Serializer):
    """每张卡只接受一次选择。"""

    choice = serializers.ChoiceField(choices=["once", "always", "deny"])


class McpCardSerializer(serializers.Serializer):
    """等待确认的出站字段。"""

    id = serializers.IntegerField()
    provider = serializers.CharField()
    date = serializers.DateField()
    region = serializers.CharField()
    expires_at = serializers.DateTimeField()


class McpGrantSerializer(serializers.Serializer):
    """可撤销的服务和范围。"""

    id = serializers.IntegerField()
    provider = serializers.CharField()
    once = serializers.BooleanField()


class McpStateSerializer(serializers.Serializer):
    """当前绑定的授权面板。"""

    bot_user_id = serializers.IntegerField()
    enabled = serializers.BooleanField()
    requests = McpCardSerializer(many=True)
    grants = McpGrantSerializer(many=True)
    last_call = serializers.CharField(allow_blank=True)


@extend_schema(request=McpMessageSerializer, responses={204: None})
@api_view(["POST"])
def request_access(request):
    """登记支持授权的消息（POST /api/v1/bots/mcp/requests）。

    参数说明:
        request: 当前用户发送成功的消息编号及搭子账号。
    """
    data = McpMessageSerializer(data=request.data)
    data.is_valid(raise_exception=True)
    binding = _active_binding(request.user)
    if not binding or binding.instance.user_id != data.validated_data["bot_user_id"]:
        return _error(404, "当前搭子不可用")
    if settings.BOT_MCP_ENABLED and binding.agent_enabled:
        cache.set(consent.marker(binding, data.validated_data["msg_id"]), True, 60)
    return Response(status=204)


@extend_schema(responses={200: McpStateSerializer})
@api_view(["GET"])
def state(request):
    """查询待确认的申请、有效授权及最近调用（GET /api/v1/bots/mcp）。

    参数说明:
        request: 已认证的用户请求。
    """
    binding = _active_binding(request.user)
    if not binding:
        return _error(404, "当前搭子不可用")
    now = timezone.now()
    cards = (BotMcpRequest.objects.select_related("turn__binding", "server")
             .filter(turn__binding=binding, decision="pending", expires_at__gt=now).order_by("pk"))
    grants = (BotMcpGrant.objects.select_related("server").filter(binding=binding, revoked_at=None)
              .filter(Q(expires_at=None) | Q(expires_at__gt=now)).order_by("-pk"))
    run = BotToolRun.objects.filter(turn__binding=binding, executor_type="mcp").order_by("-pk").first()
    last = ""
    if run:
        last = {"running": "正在查询", "succeeded": "查询成功", "rejected": "未获授权"}.get(
            run.status, "查询失败")
        if run.cache_hit:
            last = "已使用较早的缓存" if run.fallback_type == "stale_cache" else "已使用缓存"
    result = {
        "bot_user_id": binding.instance.user_id,
        "enabled": (settings.BOT_MCP_ENABLED and settings.BOT_AGENT_ENABLED
                    and settings.BOT_ENABLED and binding.agent_enabled),
        "requests": [dict(id=c.pk, provider=c.server.name, expires_at=c.expires_at,
                          **consent.arguments(c.turn)) for c in cards if consent.valid(c)],
        "grants": [dict(id=g.pk, provider=g.server.name, once=bool(g.turn_id)) for g in grants],
        "last_call": last,
    }
    response = Response(McpStateSerializer(result).data)
    response["Cache-Control"] = "no-store"
    return response


@extend_schema(request=McpDecisionSerializer, responses={204: None})
@api_view(["POST"])
def decision(request, request_id):
    """确认或拒绝并异步恢复原轮次（POST /api/v1/bots/mcp/requests/{request_id}/decision）。

    参数说明:
        request: 当前用户的选择。
        request_id: 申请编号。
    """
    data = McpDecisionSerializer(data=request.data)
    data.is_valid(raise_exception=True)
    binding = _active_binding(request.user)
    status = consent.decide(binding, request_id, data.validated_data["choice"]) if binding else 404
    if status == 204:
        return Response(status=204)
    return _error(status, "申请已处理或过期" if status == 409 else "申请不存在")


@extend_schema(responses={204: None})
@api_view(["DELETE"])
def revoke(request, grant_id):
    """撤销绑定下的一项授权（DELETE /api/v1/bots/mcp/grants/{grant_id}）。

    参数说明:
        request: 当前用户请求。
        grant_id: 授权编号。
    """
    binding = _active_binding(request.user)
    if not binding or not consent.revoke(binding, grant_id):
        return _error(404, "授权不存在")
    return Response(status=204)
