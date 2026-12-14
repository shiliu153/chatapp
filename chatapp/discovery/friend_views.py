"""好友申请接口:解析邀请码、发起申请、收件箱 / 发件箱、同意 / 拒绝 / 撤回。

设计要点:
    1. **判定全在** ``discovery/friend_services.py``:视图只做「解析请求 → 调服务 → 拼响应」;
    2. **坏码只在一处判**:``POST /friends/qr/resolve`` 与 ``POST /friends/requests`` 都先过
       ``users.qr_invite.parse``,失败一律 ``400`` + ``40007``(不区分过期 / 签名错 / 格式错);
    3. **列表口径与既有列表一致**:游标分页(``limit`` + ``before``,兼容 ``offset``),
       按 ``-created_at, -id`` 排序,只回与当前用户相关的那一侧;
    4. **IM 副作用不在这里**:同意申请后的配对、灰条、站内通知全在
       ``friend_services.accept_request`` → ``services.notify_match`` 这条既有链路上。

关联文档:
    - 接口契约:docs/api/discovery.md(好友申请)
    - 设计与状态机:docs/superpowers/specs/2026-12-14-nickname-unique-and-qr-friend-design.md §4.5–§4.7
"""

from django.contrib.auth import get_user_model
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.decorators import api_view, throttle_classes
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response

from config.cursor import paginated_response
from config.schema_helpers import cursor_page, cursor_params
from moderation.text_check import find_blocked_word
from users import qr_invite

from . import friend_services
from .exceptions import InvalidFriendRequest, InvalidQrInvite
from .models import FriendRequest, FriendRequestStatus
from .throttles import (FriendRequestReadThrottle, FriendRequestsThrottle,
                        FriendRequestWriteThrottle)

User = get_user_model()

# 好友卡片(扫码解析的响应):摘要口径与广场动态的作者摘要同一份,见 ``feed/serializers.py``
FRIEND_CARD_SCHEMA = inline_serializer("FriendCard", fields={
    "user_id": serializers.IntegerField(),
    "nickname": serializers.CharField(),
    "avatar_url": serializers.CharField(allow_null=True),
    "relation": serializers.CharField(),
})

def _brief_schema(name: str):
    """构造「作者摘要」子结构的 schema(字段与 ``feed.serializers.author_brief`` 一致)。

    参数说明:
        name: 组件名。同一个 ``inline_serializer`` **实例**不能在两个字段上复用:
            drf-spectacular 会把它当成同一个字段、只保留一个键(实测 ``from_user`` 被
            ``to_user`` 吃掉),所以两侧各建一份。

    返回参数:
        ``{user_id, nickname, avatar_url}`` 的内联序列化器实例。

    使用示例:
        ``"from_user": _brief_schema("FriendRequestFromUser")``(见本模块
        ``FRIEND_REQUEST_SCHEMA``)

    备注信息:
        字段必须与 ``feed.serializers.AUTHOR_BRIEF_SCHEMA`` 逐字一致 —— 两处摘要本来就是
        同一份口径,只是 schema 组件要各建一份实例。
    """
    return inline_serializer(name, fields={
        "user_id": serializers.IntegerField(),
        "nickname": serializers.CharField(),
        "avatar_url": serializers.CharField(allow_null=True),
    })


# 一条好友申请的对外表示(创建 / 列表 / 同意三处共用同一份形状)
FRIEND_REQUEST_SCHEMA = inline_serializer("FriendRequestEntry", fields={
    "id": serializers.IntegerField(),
    "status": serializers.CharField(),
    "message": serializers.CharField(),
    "created_at": serializers.DateTimeField(),
    "from_user": _brief_schema("FriendRequestFromUser"),
    "to_user": _brief_schema("FriendRequestToUser"),
})

# 申请附言的长度上限:与 ``FriendRequest.message`` 的 max_length 一致
MESSAGE_MAX_LENGTH = 100


def _friend_entry(friend_request, request) -> dict:
    """把一条申请整理成列表项。

    参数说明:
        friend_request: 申请记录(需已 ``select_related`` 双方与资料)。
        request: 当前请求,用于把头像拼成绝对 URL。

    返回参数:
        列表项字典,字段见 ``FRIEND_REQUEST_SCHEMA``。

    使用示例:
        ``_friend_entry(row, request)``(见本模块 ``_list_requests`` 的序列化回调)

    备注信息:
        同时回 ``from_user`` 与 ``to_user``:收件箱与发件箱共用同一个形状,
        客户端不必按 ``direction`` 猜「哪一侧才是对方」。
    """
    return {
        "id": friend_request.id,
        "status": friend_request.status,
        "message": friend_request.message,
        "created_at": friend_request.created_at,
        "from_user": friend_services.card(friend_request.from_user, request),
        "to_user": friend_services.card(friend_request.to_user, request),
    }


def _resolve_target(payload):
    """把邀请码解析成目标用户;坏码 / 用户已注销分别抛对应异常。

    参数说明:
        payload: 请求体里的 ``payload``。

    返回参数:
        目标用户实例。

    使用示例:
        ``target = _resolve_target(request.data.get("payload", ""))``(见本模块
        ``qr_resolve`` 与 ``_create_request``)

    备注信息:
        坏码 → ``400`` + ``40007``(``InvalidQrInvite``);对方已注销 → ``404``。
        扫自己的码**不在这里**拦:``resolve`` 要能正常回 ``relation=self``(客户端据此提示
        「这是你自己的二维码」),拦截放在 ``create_request`` 里回 ``422`` + ``42201``。
    """
    target_id = qr_invite.parse(payload or "")
    if target_id is None:
        raise InvalidQrInvite("二维码已失效,请让对方刷新后再扫")
    target = User.objects.filter(id=target_id, is_active=True).first()
    if target is None:
        raise NotFound("这个用户已不存在")
    return target


@extend_schema(request=inline_serializer("QrPayload", fields={
    "payload": serializers.CharField()}), responses={200: FRIEND_CARD_SCHEMA})
@api_view(["POST"])
@throttle_classes([FriendRequestReadThrottle])
def qr_resolve(request):
    """解析邀请码,返回对方摘要与当前关系(POST /api/v1/friends/qr/resolve)。

    参数说明:
        request: DRF 请求对象,body 带 ``payload``。

    返回参数:
        ``{user_id, nickname, avatar_url, relation}``;``relation`` 取值 ``none`` /
        ``pending_out`` / ``pending_in`` / ``matched`` / ``self``。

    使用示例:
        ``client.post("/api/v1/friends/qr/resolve", {"payload": p})``(见
        ``discovery/test_friend_api.py`` 的 ``FriendRequestApiTests``)

    备注信息:
        坏码统一 ``400`` + ``40007``(不区分过期 / 签名错 / 格式错,避免信息泄漏);
        对方账号已注销 → ``404``。这个接口**不写库**,只回答「扫到了谁、现在什么关系」。
    """
    target = _resolve_target(request.data.get("payload", ""))
    return Response({**friend_services.card(target, request),
                     "relation": friend_services.relation_of(request.user, target)})


@extend_schema(methods=["GET"], parameters=[
    OpenApiParameter("direction", str, OpenApiParameter.QUERY, required=False,
                     description="in=收到的(默认) / out=我发出的"),
    OpenApiParameter("status", str, OpenApiParameter.QUERY, required=False,
                     description="pending=待处理(默认) / all=全部状态"),
] + cursor_params(), responses={200: cursor_page("FriendRequestPage", FRIEND_REQUEST_SCHEMA)})
@extend_schema(methods=["POST"], request=inline_serializer("FriendRequestCreate", fields={
    "payload": serializers.CharField(),
    "message": serializers.CharField(required=False, allow_blank=True),
}), responses={201: FRIEND_REQUEST_SCHEMA})
@api_view(["GET", "POST"])
@throttle_classes([FriendRequestsThrottle])
def friend_requests(request):
    """好友申请列表(GET)与发起申请(POST)(/api/v1/friends/requests)。

    参数说明:
        request: DRF 请求对象。GET 支持 ``direction`` / ``status`` 与分页参数
            (``limit`` / ``before``,兼容 ``offset``);POST 的 body 带 ``payload``
            与可选的 ``message``。

    返回参数:
        GET:分页后的申请列表,``results[]`` 字段见 ``FRIEND_REQUEST_SCHEMA``;
        POST:201 + 申请详情(``id`` / ``status`` / ``message`` / ``created_at`` /
        ``from_user`` / ``to_user``)。

    使用示例:
        ``client.get("/api/v1/friends/requests", {"direction": "in"})``、
        ``client.post("/api/v1/friends/requests", {"payload": p})``(见
        ``discovery/test_friend_api.py`` 的 ``FriendRequestApiTests``)

    备注信息:
        **为什么一个视图两个动作**:两个动作共用同一条路径,而 Django 按 URL 只解析到
        第一个视图 —— 拆成两个视图函数的话,``GET`` 会落到只声明了 ``POST`` 的那个上变成 405。
        额度按方法分流(``FriendRequestsThrottle``):GET 记读额度、POST 记写额度。
        创建侧的判定顺序与业务码见 ``friend_services.create_request``:坏码 ``400``+``40007`` →
        自己 ``422``+``42201`` → 拉黑 / 已配对 / 重复待处理 ``409``+``40903`` →
        被拒冷却 ``429``+``42906`` → 日额度 ``429``+``42905``;附言超 100 字回 ``400``,
        命中违规词回 ``422`` + ``42201``。
        列表只回与当前用户相关的一侧:``direction=in`` 是「别人申请我」(``to_user=me``),
        ``direction=out`` 是「我申请别人」(``from_user=me``);非法取值按缺省处理,
        与既有列表接口的口径一致。已配对 / 已拉黑的人不会被过滤掉 —— 那是历史记录。
    """
    if request.method == "POST":
        return _create_request(request)
    return _list_requests(request)


def _create_request(request):
    """``POST /friends/requests`` 的实体:校验入参后交给服务层。

    参数说明:
        request: DRF 请求对象。

    返回参数:
        201 + 申请详情。

    使用示例:
        ``return _create_request(request)``(见本模块 ``friend_requests``)

    备注信息:
        附言先 strip 再判长度与违规词:长度超限是「参数不合法」(``400``,不新增业务码),
        命中违规词是「取值不允许」(``422`` + ``42201``,复用通用码)。
    """
    me = request.user
    target = _resolve_target(request.data.get("payload", ""))
    message = (request.data.get("message") or "").strip()
    if len(message) > MESSAGE_MAX_LENGTH:
        raise ValidationError(f"申请附言最多 {MESSAGE_MAX_LENGTH} 个字")
    if find_blocked_word(message):
        raise InvalidFriendRequest("申请附言包含违规内容,请修改")
    friend_request = friend_services.create_request(me=me, target=target, message=message)
    return Response(_friend_entry(friend_request, request), status=201)


def _list_requests(request):
    """``GET /friends/requests`` 的实体:按方向与状态过滤后游标分页。

    参数说明:
        request: DRF 请求对象。

    返回参数:
        分页后的申请列表。

    使用示例:
        ``return _list_requests(request)``(见本模块 ``friend_requests``)

    备注信息:
        预取双方资料与照片:列表项要拼两个头像摘要,不预取就是每行两次查询。
    """
    me = request.user
    direction = "out" if request.query_params.get("direction") == "out" else "in"
    show_all = request.query_params.get("status") == "all"
    queryset = (FriendRequest.objects
                .select_related("from_user__profile", "to_user__profile")
                .prefetch_related("from_user__photos", "to_user__photos"))
    queryset = (queryset.filter(from_user=me) if direction == "out"
                else queryset.filter(to_user=me))
    if not show_all:
        queryset = queryset.filter(status=FriendRequestStatus.PENDING)
    queryset = queryset.order_by("-created_at", "-id")
    return paginated_response(
        request, queryset, lambda rows: [_friend_entry(row, request) for row in rows])


@extend_schema(request=None, responses={200: FRIEND_REQUEST_SCHEMA})
@api_view(["POST"])
@throttle_classes([FriendRequestWriteThrottle])
def friend_request_accept(request, request_id):
    """同意一条好友申请(POST /api/v1/friends/requests/{request_id}/accept)。

    参数说明:
        request: DRF 请求对象。
        request_id: 申请主键(路径参数)。

    返回参数:
        200 + 申请详情(``status`` 已是 ``accepted``)。

    使用示例:
        ``client.post(f"/api/v1/friends/requests/{pk}/accept")``(见
        ``discovery/test_friend_api.py`` 的 ``FriendAcceptTests``)

    备注信息:
        同意即建配对:``Match`` 建立(或复活解除过的那一行)+ 双向 IM 灰条 + 双方站内通知,
        全部由 ``friend_services.accept_request`` 走既有 ``notify_match`` 链路完成。
        只有接收者能同意,其他人(含申请人自己)一律 ``404`` —— 不泄漏「这条申请存在」。
        两人互相申请时,反向那条也一并置 ``accepted``。
    """
    friend_services.accept_request(request_id=request_id, me=request.user)
    friend_request = FriendRequest.objects.select_related(
        "from_user__profile", "to_user__profile").get(id=request_id)
    return Response(_friend_entry(friend_request, request))


@extend_schema(request=None, responses={204: None})
@api_view(["POST"])
@throttle_classes([FriendRequestWriteThrottle])
def friend_request_reject(request, request_id):
    """拒绝一条好友申请(POST /api/v1/friends/requests/{request_id}/reject)。

    参数说明:
        request: DRF 请求对象。
        request_id: 申请主键(路径参数)。

    返回参数:
        204 空响应。

    使用示例:
        ``client.post(f"/api/v1/friends/requests/{pk}/reject")``(见
        ``discovery/test_friend_api.py`` 的 ``FriendAcceptTests``)

    备注信息:
        只有接收者能拒绝,其他人 ``404``。拒绝不建配对、不发灰条、不通知申请人
        (安静地不回应);申请人此后在冷却窗口内再申请会被 ``429`` + ``42906`` 挡住。
    """
    friend_services.reject_request(request_id=request_id, me=request.user)
    return Response(status=204)


@extend_schema(request=None, responses={204: None})
@api_view(["POST"])
@throttle_classes([FriendRequestWriteThrottle])
def friend_request_cancel(request, request_id):
    """撤回自己发出的好友申请(POST /api/v1/friends/requests/{request_id}/cancel)。

    参数说明:
        request: DRF 请求对象。
        request_id: 申请主键(路径参数)。

    返回参数:
        204 空响应。

    使用示例:
        ``client.post(f"/api/v1/friends/requests/{pk}/cancel")``(见
        ``discovery/test_friend_api.py`` 的 ``FriendAcceptTests``)

    备注信息:
        只有申请人能撤回,其他人 ``404``。撤回不建配对、不发灰条,也**不**触发对方的冷却窗口。
    """
    friend_services.cancel_request(request_id=request_id, me=request.user)
    return Response(status=204)
