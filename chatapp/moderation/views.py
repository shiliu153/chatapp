"""举报与拉黑接口。

设计要点:
    1. **举报幂等**:同一对「举报人 → 被举报人」若已有待处理举报,直接返回已有记录
       (201 仅表示本次新建),避免刷单式重复举报;
    2. **拉黑要同步 IM**:拉黑/解除拉黑除了写本地 ``Block`` 表,还要入队同步 IM 黑名单,
       否则对方仍能发来消息;
    3. 拉黑是单向的,但**可见性按双向计算**(见 ``moderation.services.blocked_user_ids``)。

关联文档:
    - 接口契约:docs/api/moderation.md
"""

from django.contrib.auth import get_user_model
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import api_view, throttle_classes
from rest_framework.exceptions import ValidationError
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response

from config.pagination import DefaultLimitOffsetPagination
from config.schema_helpers import offset_page, offset_params

from .models import Block, Report, ReportStatus
from .serializers import (BlockCreateSerializer, BlockSerializer, ReportCreateSerializer,
                          ReportSerializer)
from .services import sync_im_blacklist, sync_im_pair
from .throttles import BlockThrottle, ReportThrottle, UnblockThrottle

User = get_user_model()


@extend_schema(request=ReportCreateSerializer,
               responses={200: ReportSerializer, 201: ReportSerializer})
@api_view(["POST"])
@throttle_classes([ReportThrottle])
def create_report(request):
    """提交举报(POST /api/v1/reports)。

    参数说明:
        request: DRF 请求对象,body 需带 ``target_user_id`` / ``type`` / 可选 ``detail``。

    返回参数:
        ``{id, type, status}``;本次新建返回 201,命中已有待处理举报返回 200。

    使用示例:
        ``resp = self.client.post("/api/v1/reports", {"target_user_id": self.target.id,
        "type": "harassment", "detail": "一直发骚扰消息"}, format="json")``(见
        ``moderation/tests.py`` 的 ``ReportApiTests.test_creates_pending_report``)

    备注信息:
        幂等:同一被举报人若已有待处理举报,返回已有记录且状态码为 200;本次新建时返回 201。
        主动抛出 ``ValidationError``(举报自己,400)与 ``NotFound``(被举报人不存在,404);
        请求体非法时 ``ReportCreateSerializer`` 同样抛 ``ValidationError``。计数走
        ``ReportThrottle``,额度 20/天。
    """
    serializer = ReportCreateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    if data["target_user_id"] == request.user.id:
        raise ValidationError("不能举报自己")
    target = get_object_or_404(User, id=data["target_user_id"])
    # 幂等:同一对「举报人 → 被举报人」的待处理举报共用同一个 dedupe_key。
    # 并发提交时由数据库唯一约束兜底,get_or_create 会回查已有记录,不会产生重复行。
    dedupe_key = f"{request.user.id}:{target.id}:{ReportStatus.PENDING}"
    report, created = Report.objects.get_or_create(
        dedupe_key=dedupe_key,
        defaults={"reporter": request.user, "target": target,
                  "type": data["type"], "detail": data["detail"]},
    )
    return Response(ReportSerializer(report).data, status=201 if created else 200)


@extend_schema(methods=["GET"], parameters=offset_params(),
               responses={200: offset_page("BlockPage", BlockSerializer)})
@extend_schema(methods=["POST"], request=BlockCreateSerializer,
               responses={200: BlockSerializer, 201: BlockSerializer})
@api_view(["GET", "POST"])
@throttle_classes([BlockThrottle])
def blocks(request):
    """黑名单:读取列表与新增拉黑(GET/POST /api/v1/blocks)。

    参数说明:
        request: DRF 请求对象;POST 时 body 需带 ``target_user_id``,GET 支持 ``limit`` /
            ``offset`` 分页参数。

    返回参数:
        GET 返回分页后的黑名单条目;POST 返回拉黑对象(新建为 201,已存在为 200)。

    使用示例:
        ``data = self.client.get("/api/v1/blocks").json()``(见 ``moderation/tests.py`` 的
        ``BlockApiTests.test_list_shows_nickname_and_avatar``);
        ``self.client.post("/api/v1/blocks", {"target_user_id": self.target.id}, format="json")``
        (见同文件 ``BlockApiTests.test_block_creates_row_and_syncs_im``)

    备注信息:
        POST 幂等(重复拉黑返回已有记录)。**每次请求都发收敛信号**,不只在新建立关系时:
        IM 侧若已经错掉(丢投递 / 旧任务乱序),再拉一次黑必须让它自愈,而信号本身幂等,
        重复发送没有额外副作用。
        主动抛出 ``ValidationError``(拉黑自己,400)与 ``NotFound``(目标用户不存在,404)。
        限流只作用于 POST(见 ``BlockThrottle.allow_request``)。GET 列表带对方的昵称与头像,
        由 ``BlockSerializer`` 内联,前端不需要再逐条查资料。
    """
    if request.method == "POST":
        serializer = BlockCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        target_id = serializer.validated_data["target_user_id"]
        if target_id == request.user.id:
            raise ValidationError("不能拉黑自己")
        target = get_object_or_404(User, id=target_id)
        block, created = Block.objects.get_or_create(blocker=request.user, blocked=target)
        # 拉黑即双向影响 IM:黑名单加一条,聊天权限按 DB 真相收敛(拉黑后应移除)
        sync_im_blacklist(request.user, target)
        sync_im_pair(request.user.id, target.id)
        return Response(BlockSerializer(block, context={"request": request}).data,
                        status=201 if created else 200)

    entries = (Block.objects.filter(blocker=request.user)
               .select_related("blocked__profile").prefetch_related("blocked__photos"))
    paginator = DefaultLimitOffsetPagination()
    page = paginator.paginate_queryset(entries, request)
    return paginator.get_paginated_response(
        [BlockSerializer(block, context={"request": request}).data for block in page])


@extend_schema(responses={204: None})
@api_view(["DELETE"])
@throttle_classes([UnblockThrottle])
def unblock(request, user_id):
    """解除拉黑(DELETE /api/v1/blocks/{user_id})。

    参数说明:
        request: DRF 请求对象。
        user_id: 被解除拉黑的账号 id。

    返回参数:
        204 空响应。

    使用示例:
        ``resp = self.client.delete(f"/api/v1/blocks/{self.target.id}")``(见 ``moderation/tests.py``
        的 ``BlockApiTests.test_unblock_removes_and_syncs_im``)

    备注信息:
        幂等:没有该条拉黑记录时直接返回 204,不报错。**每次请求都发收敛信号**,理由同
        ``blocks``:重复拉黑后解除、或解除时那条拉黑记录早已不在,IM 侧都必须被重新收敛。
        解除后是否恢复聊天权限由任务体按 DB 真相判断(两人仍是有效配对才恢复),本视图不再
        自己查一次 ``Match`` —— 那个判断在请求内做会被并发变更绕过。限流走
        ``UnblockThrottle``,额度默认 60/小时(``UNBLOCK_RATE``)。
    """
    block = Block.objects.filter(blocker=request.user, blocked_id=user_id).first()
    if block is not None:
        block.delete()
    target = User.objects.filter(id=user_id).first()
    if target is None or target.id == request.user.id:
        # 目标已注销 / 拉黑自己:没有可同步的关系,保持幂等的 204。
        return Response(status=204)
    sync_im_blacklist(request.user, target)
    sync_im_pair(request.user.id, target.id)
    return Response(status=204)
