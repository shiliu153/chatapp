"""已废弃的 MCP 用户授权接口兼容层（保留一个发版周期）。"""

from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from ..views import _active_binding, _error


class McpStateSerializer(serializers.Serializer):
    """旧授权面板的空状态响应。"""

    bot_user_id = serializers.IntegerField()
    enabled = serializers.BooleanField()
    requests = serializers.ListField(child=serializers.DictField())
    grants = serializers.ListField(child=serializers.DictField())
    last_call = serializers.CharField(allow_blank=True)


class McpDecisionSerializer(serializers.Serializer):
    """旧授权决定请求体（已废弃，仅保留契约形状）。"""

    choice = serializers.ChoiceField(choices=["once", "always", "deny"])


@extend_schema(request=None, responses={200: McpStateSerializer})
@api_view(["GET"])
def state(request):
    """返回空状态，旧客户端不再展示授权卡。

    参数说明:
        request: 已认证的用户请求。
    """
    binding = _active_binding(request.user)
    if not binding:
        return _error(404, "当前搭子不可用")
    response = Response({"bot_user_id": binding.instance.user_id, "enabled": False,
                         "requests": [], "grants": [], "last_call": ""})
    response["Cache-Control"] = "no-store"
    return response


@extend_schema(request=None, responses={204: None})
@api_view(["POST"])
def request_access(request):
    """空操作：丢弃旧客户端的消息能力登记。

    参数说明:
        request: 旧客户端请求（请求体不再校验）。
    """
    return Response(status=204)


@extend_schema(request=McpDecisionSerializer, responses={404: None})
@api_view(["POST"])
def decision(request, request_id):
    """旧授权决定入口已失效。

    参数说明:
        request: 旧客户端请求。
        request_id: 旧申请编号。
    """
    return _error(404, "授权已停用")


@extend_schema(request=None, responses={404: None})
@api_view(["DELETE"])
def revoke(request, grant_id):
    """旧撤销入口已失效。

    参数说明:
        request: 旧客户端请求。
        grant_id: 旧授权编号。
    """
    return _error(404, "授权已停用")
