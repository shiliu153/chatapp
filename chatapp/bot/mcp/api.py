"""已废弃的 MCP 用户授权接口兼容层（保留一个发版周期）。"""

from rest_framework.decorators import api_view
from rest_framework.response import Response

from ..views import _active_binding, _error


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


@api_view(["POST"])
def request_access(request):
    """空操作：丢弃旧客户端的消息能力登记。

    参数说明:
        request: 旧客户端请求（请求体不再校验）。
    """
    return Response(status=204)


@api_view(["POST"])
def decision(request, request_id):
    """旧授权决定入口已失效。

    参数说明:
        request: 旧客户端请求。
        request_id: 旧申请编号。
    """
    return _error(404, "授权已停用")


@api_view(["DELETE"])
def revoke(request, grant_id):
    """旧撤销入口已失效。

    参数说明:
        request: 旧客户端请求。
        grant_id: 旧授权编号。
    """
    return _error(404, "授权已停用")
