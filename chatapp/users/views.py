"""资料、照片、标签、择偶偏好与在线状态的接口。

设计要点:
    1. **可见性规则集中在两处**:双向拉黑的人互相「不存在」(``blocked_user_ids``);
       重封禁(``banned_heavy``)的人对外不可见,轻封禁仍可见、仍能聊天;
    2. ``DELETE /users/me`` 是账号注销,要求 body 带手机号二次确认,成功后**立即硬删除**
       全部数据并释放手机号(同号可重新注册为全新账号);
    3. 照片数量变化会影响「资料完善」判定,因此上传与删除后都要 ``refresh_status()``;
       资料语音(批次 R)刻意**不**参与该判定,所以语音上传/删除都不调 ``refresh_status()``。
    4. 资料语音上传接受可选请求头 ``Idempotency-Key``(逻辑在 ``config/idempotency.py``):
       同 key 的重试不重复转码、不多留文件;不带时行为与加这一层之前逐字一致。

关联文档:
    - 接口契约:docs/api/users.md
    - 踩坑记录:docs/pitfalls/backend.md「账号注销」
"""

import logging
import uuid

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.decorators import api_view, throttle_classes
from rest_framework.exceptions import NotFound
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response

from config import error_codes, idempotency, images, storage, transcode_gate
from discovery.cache_keys import invalidate_candidates, invalidate_pool_globally
from feed.services import follow_state_for_profiles
from im import media_sign, transcode_queue, voice
from im.models import TranscodeStatus
from im.serializers import VOICE_QUEUED_RESPONSE, VoiceStatusSerializer
from im.tasks import transcode_profile_voice
from im.throttles import VoiceStatusThrottle
from moderation.services import blocked_user_ids

from . import nickname_bloom, nicknames, qr_invite
from .exceptions import NicknameTaken
from .models import Photo, PhotoStatus, Profile, ProfileStatus, ProfileVoice, Tag
from .presence import PRESENCE_MAX_IDS, get_presence
from .serializers import (DeleteAccountSerializer, PhotoSerializer, PhotoUploadSerializer,
                          PreferenceSerializer, ProfileSerializer, ProfileVoiceSerializer,
                          ProfileVoiceUploadSerializer, ProfileUpdateSerializer,
                          PublicProfileSerializer, TagSerializer)
from .services import (delete_account, get_profile, record_profile_view, set_photo_as_avatar,
                       sync_im_avatar, sync_im_nickname)
from .visibility import visible_profile_or_404
from .throttles import (NicknameCheckThrottle, PhotoUploadThrottle, PresenceThrottle,
                        ProfileVoiceThrottle, PublicProfileThrottle, QrInviteThrottle)

User = get_user_model()
logger = logging.getLogger(__name__)


def _nickname_taken(nickname: str, *, viewer) -> bool:
    """昵称是否已被别人占用。

    参数说明:
        nickname: 已 strip 的昵称。
        viewer: 当前用户;自己的当前昵称不算占用。

    返回参数:
        ``True`` 表示被占用。

    使用示例:
        ``if _nickname_taken(new_nickname, viewer=request.user): raise NicknameTaken()``
        (见本模块 ``me``)

    备注信息:
        只用数据库判定(写入前必须精确),不走布隆过滤器 —— 过滤器会假阳性,
        拿它当「拒绝理由」会误伤用户。过滤器只服务「实时提示」那条链路。
    """
    return Profile.objects.filter(nickname=nickname).exclude(user=viewer).exists()


@extend_schema(methods=["GET"], responses={200: ProfileSerializer})
@extend_schema(methods=["PATCH"], request=ProfileUpdateSerializer,
               responses={200: ProfileSerializer})
@extend_schema(methods=["DELETE"], request=DeleteAccountSerializer, responses={204: None})
@api_view(["GET", "PATCH", "DELETE"])
def me(request):
    """我的资料:读取、局部更新与账号注销(GET/PATCH/DELETE /api/v1/users/me)。

    参数说明:
        request: DRF 请求对象。``DELETE`` 时 body 需带 ``phone``。

    返回参数:
        GET/PATCH 返回完整资料;DELETE 返回 204 空响应。

    使用示例:
        ``self.client.get("/api/v1/users/me")``(见 ``users/tests.py`` 的 ``MeTests``)
        注销:``self.client.delete("/api/v1/users/me", {"phone": "13800138000"}, format="json")``(见 ``users/tests.py`` 的 ``_delete``)

    备注信息:
        DELETE 是账号注销,由序列化器校验手机号二次确认后硬删除全部数据;
        PATCH 在昵称变化时顺带把新昵称同步到 IM 资料。
        重封禁用户由全局权限类拦成 403(白名单只放行 GET),防「注销洗白」。
    """
    if request.method == "DELETE":
        # 手机号二次确认:不可恢复操作,body 必须带上当前账号的手机号。
        # 重封禁用户由全局 IsNotHeavyBanned 拦成 403(白名单只放行 GET),防「注销洗白」。
        serializer = DeleteAccountSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        delete_account(request.user)
        return Response(status=204)
    profile = get_profile(request.user)
    if request.method == "PATCH":
        serializer = ProfileUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        tag_ids = data.pop("tag_ids", None)
        old_nickname = profile.nickname
        new_nickname = data.get("nickname")
        # 昵称唯一性:先精确查库(快,覆盖 99% 的冲突),并发窗口由下面的唯一索引兜底。
        if new_nickname and _nickname_taken(new_nickname, viewer=request.user):
            raise NicknameTaken()
        try:
            with transaction.atomic():
                for field, value in data.items():
                    setattr(profile, field, value)
                profile.save()
                if tag_ids is not None:
                    profile.tags.set(Tag.objects.filter(id__in=tag_ids))
                if new_nickname and new_nickname != old_nickname:
                    # 写入成功后把新昵称放进过滤器(「一定没被占用」的判定靠这一步);
                    # 失败只记日志(robust=True),由 nickname_bloom_rebuild 自愈。
                    transaction.on_commit(
                        lambda value=new_nickname: nickname_bloom.add(value), robust=True)
        except IntegrityError:
            # 并发:两个请求同时通过上面的检查,数据库唯一索引只放行一个。
            raise NicknameTaken() from None
        profile.refresh_status()
        if profile.nickname != old_nickname:
            sync_im_nickname(profile.user)
        # 资料字段(性别/城市/生日)参与别人的候选过滤,必须让全局候选池失效。
        invalidate_pool_globally()
        invalidate_candidates(request.user.id)
    return Response(ProfileSerializer(profile, context={"request": request}).data)


@extend_schema(responses={200: inline_serializer("MyQrPayload", fields={
    "payload": serializers.CharField(),
    "expires_at": serializers.IntegerField(),
    "ttl": serializers.IntegerField(),
})})
@api_view(["GET"])
@throttle_classes([QrInviteThrottle])
def my_qr(request):
    """签发我的好友邀请二维码内容(GET /api/v1/users/me/qr)。

    参数说明:
        request: DRF 请求对象;用户取自令牌。

    返回参数:
        ``{payload, expires_at, ttl}``;``payload`` 由客户端本地渲染成二维码图片
        (**服务端不生成图片**:App/Web 各自用原生库画,避免给后端加重依赖)。

    使用示例:
        ``client.get("/api/v1/users/me/qr")``(见 ``users/test_qr_invite.py`` 的 ``MyQrApiTests``)

    备注信息:
        短 TTL 是设计的一部分(见 ``users.qr_invite`` 的模块注释);页面应做倒计时,
        到期自动刷新。签名无效/过期的二维码在 ``POST /friends/qr/resolve`` 处被拒
        (``400`` + ``40007``)。
    """
    return Response(qr_invite.issue(request.user.id))


@extend_schema(parameters=[OpenApiParameter(
    name="nickname", location="query", required=True,
    description="待检查的昵称(会 strip)")],
    responses={200: inline_serializer("NicknameAvailable", fields={
        "nickname": serializers.CharField(),
        "available": serializers.BooleanField(),
        "reason": serializers.CharField(required=False, allow_null=True),
        "degraded": serializers.BooleanField(),
    })})
@api_view(["GET"])
@throttle_classes([NicknameCheckThrottle])
def nickname_available(request):
    """检查昵称是否可用(GET /api/v1/users/nickname/available)。

    参数说明:
        request: DRF 请求对象,query 里带 ``nickname``。

    返回参数:
        ``{nickname, available, reason, degraded}``;输入不合法也返回 200,
        用 ``available=false`` + ``reason`` 表达(输入框要逐字提示,不弹错误页)。

    使用示例:
        ``client.get("/api/v1/users/nickname/available", {"nickname": "小明"})``

    备注信息:
        判定链条见 ``users.nicknames.availability``:格式 → 布隆过滤器 → 数据库。
        本接口**只做提示**,硬拦截在 ``PATCH /users/me``(撞唯一索引回 409 + ``40902``)。
    """
    data = nicknames.availability(request.query_params.get("nickname", ""),
                                  viewer=request.user)
    return Response(data)


@extend_schema(responses={200: TagSerializer(many=True)})
@api_view(["GET"])
def tag_list(request):
    """标签池全量列表(GET /api/v1/users/tags)。

    参数说明:
        request: DRF 请求对象。

    返回参数:
        全部标签(12 个,由数据迁移写入);重封禁用户由全局权限类放行本接口。

    使用示例:
        ``self.client.get("/api/v1/users/tags")``(见 ``users/tests.py`` 的 ``MeTests``)

    备注信息:
        标签池不接受写接口,只能由数据迁移维护;``feed`` 与资料卡展示都取这一份。
    """
    return Response(TagSerializer(Tag.objects.all(), many=True).data)


@extend_schema(responses={200: PublicProfileSerializer})
@api_view(["GET"])
@throttle_classes([PublicProfileThrottle])
def public_profile(request, user_id):
    """他人资料卡(GET /api/v1/users/{user_id})。

    参数说明:
        request: DRF 请求对象。
        user_id: 目标账号 id。

    返回参数:
        公开资料(不含手机号、生日、偏好与缺失项),含共同标签与关注态
        (``is_followed`` / ``follower_count`` / ``following_count``)。

    使用示例:
        ``self.client.get(f"/api/v1/users/{self.other.id}")``(见 ``users/tests.py`` 的 ``PublicProfileTests._get``)

    备注信息:
        对方与当前用户互相拉黑、资料不存在,或对方处于重封禁状态时统一抛 ``NotFound``,
        按「用户不存在」处理,不泄漏账号是否存在(判断集中在
        ``users.visibility.visible_profile_or_404``,与关注、按作者看动态同口径)。
        关注态一次算好注入 context,单条资料卡只多一条聚合 SQL。
    """
    # 双向拉黑 = 互相不存在;heavy 封禁的人对外不可见(轻封禁仍可见,还能聊天)
    target, profile = visible_profile_or_404(request.user, user_id)
    # 权限类已通过 get_profile(request.user) 取过当前用户资料,这里直接复用请求内缓存,
    # 避免 record_profile_view 再按 viewer_id 查一次 Profile。
    viewer_profile = getattr(request.user, "_profile_cache", None)
    record_profile_view(request.user.id, target.id,
                        viewer_profile=viewer_profile)   # 抓取广度监控,失败不影响响应
    # 关注态一次算好注入(单条资料卡只多一条聚合 SQL),序列化器不再逐字段查库
    follow_state = follow_state_for_profiles([profile], request.user)
    return Response(PublicProfileSerializer(
        profile,
        context={"request": request, "follow_state_map": follow_state}).data)


@extend_schema(request=PhotoUploadSerializer, responses={201: PhotoSerializer})
@api_view(["POST"])
@throttle_classes([PhotoUploadThrottle])
def upload_photo(request):
    """上传照片(POST /api/v1/users/me/photos)。

    参数说明:
        request: DRF 请求对象,multipart 字段为 ``file``。

    返回参数:
        201 + 照片对象;超出张数上限时返回 400。

    使用示例:
        ``self.client.post("/api/v1/users/me/photos", {"file": SimpleUploadedFile(...)}, format="multipart")``(见 ``users/tests.py`` 的 ``PhotoTests.upload``)

    备注信息:
        上传后按 ``settings.AUTO_APPROVE`` 决定是否直接过审(开发期上传即过审);
        过审时会顺带把头像同步到 IM。图片缺失或超过大小上限抛
        ``serializers.ValidationError``;配额已满抛 ``config.storage.StorageQuotaExceeded``
        (413/``41301``)。
    """
    serializer = PhotoUploadSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    count = request.user.photos.count()
    if count >= settings.PHOTO_MAX_COUNT:
        return Response({"code": 400, "message": f"最多上传 {settings.PHOTO_MAX_COUNT} 张照片"}, status=400)
    try:
        normalized = images.normalize(images.open_checked(
            serializer.validated_data["file"].read()))
    except images.ImageError as error:
        return Response({"code": 400, "message": str(error)}, status=400)
    status = PhotoStatus.APPROVED if settings.AUTO_APPROVE else PhotoStatus.PENDING
    filename = f"{request.user.id}-{uuid.uuid4().hex}{normalized.extension}"
    storage.ensure_quota(request.user, len(normalized.data))
    photo = Photo.objects.create(user=request.user,
                                 file=ContentFile(normalized.data, name=filename),
                                 bytes=len(normalized.data),
                                 order=count, status=status)
    get_profile(request.user).refresh_status()
    if status == PhotoStatus.APPROVED:
        sync_im_avatar(request.user.id)
    # 照片决定「谁有资格进候选池」,上传/过审后全站候选池都要重算。
    invalidate_pool_globally()
    invalidate_candidates(request.user.id)
    return Response(PhotoSerializer(photo, context={"request": request}).data, status=201)


@extend_schema(responses={204: None})
@api_view(["DELETE"])
def delete_photo(request, photo_id):
    """删除自己的照片(DELETE /api/v1/users/me/photos/{photo_id})。

    参数说明:
        request: DRF 请求对象。
        photo_id: 照片主键。

    返回参数:
        204 空响应。

    使用示例:
        ``self.client.delete(f"/api/v1/users/me/photos/{photo.id}")``(见 ``users/tests.py`` 的 ``PhotoTests``)

    备注信息:
        只允许删除本人照片(查询集限定在 ``request.user.photos`` 上);
        删除后重算资料完善状态,照片不足会掉回「未完善」并失去候选资格。
        删除的是已过审照片时经 ``sync_im_avatar`` 同步 IM 头像(自动回退到下一张已过审照片)。
        非本人或不存在时 ``get_object_or_404`` 抛 404。
    """
    photo = get_object_or_404(request.user.photos, id=photo_id)
    was_approved = photo.status == PhotoStatus.APPROVED
    photo.file.delete(save=False)   # 连磁盘文件一起删
    photo.delete()
    get_profile(request.user).refresh_status()
    if was_approved:
        sync_im_avatar(request.user.id)
    invalidate_pool_globally()
    invalidate_candidates(request.user.id)
    return Response(status=204)


@extend_schema(request=None, responses={204: None})
@api_view(["POST"])
def set_photo_avatar(request, photo_id):
    """把本人已过审照片设为头像(POST /api/v1/users/me/photos/{photo_id}/avatar)。

    参数说明:
        request: DRF 请求对象。
        photo_id: 照片主键。

    返回参数:
        204 空响应;照片不存在或非本人 404,照片未过审 422 + ``42201``。

    使用示例:
        ``self.client.post(f"/api/v1/users/me/photos/{photo.id}/avatar")``(见 ``users/tests.py`` 的 ``PhotoAvatarTests``)

    备注信息:
        成功即把该照片置为 ``order`` 最小的照片(头像),其余照片保持相对顺序;
        已过审照片重复置首同样 204(幂等)。提交后经 ``sync_im_avatar`` 异步同步 IM。
    """
    photo = get_object_or_404(request.user.photos, id=photo_id)
    set_photo_as_avatar(request.user, photo)
    return Response(status=204)


def _queue_profile_voice(user, profile, upload, session) -> Response:
    """把一次资料语音上传改走异步:落临时区 + 标 pending + 入队,回 202。

    参数说明:
        user: 当前登录账号。
        profile: 当前账号的资料(语音是一对一,没有就现建一行 ``pending``)。
        upload: 已通过浅校验的上传文件。
        session: 本次请求的幂等会话(``config.idempotency.Session``);行提交后把
            ``key → {id, status: pending}`` 写进 Redis,``pending`` 期间同 key 重试
            拿回同一个 id,不会又落一份临时文件。

    返回参数:
        202 + ``{id, status, retry_after}``;服务器缺 ``ffmpeg`` / ``ffprobe`` 时回
        503 + ``50302``。

    使用示例:
        ``return _queue_profile_voice(request.user, profile, upload, session)``
        (见本模块 ``my_voice``)

    备注信息:
        **覆盖式**在异步路径上的表现:受理的同时就把旧语音下线(删旧文件、``bytes`` 归零),
        旧行因此不会既占配额又停在 ``pending`` 上;转码失败时该行是 ``failed`` 且没有文件,
        用户重录即可(失败重试 UI 另单处理)。
        行先提交、任务后入队(``transaction.on_commit``),worker 才查得到它。
        缺 ffmpeg 时不受理,幂等 key 由 ``with`` 退出时释放(所以修好环境后同 key 能重传)。
        **每次受理都换一个 ``pending_token``**:一人一行,先发起的任务可能晚于这次上传完成,
        worker 靠代次戳确认「这一行还是不是我处理的那一次」(审查 S6);旧代的暂存文件
        留给旧任务自己删(它要么落败清理,要么被兜底命令收走),这里不碰。
    """
    if not voice.ffmpeg_available():
        logger.error("资料语音上传失败:服务器缺少 ffmpeg/ffprobe")
        return Response({"code": error_codes.CHAT_VOICE_UNAVAILABLE,
                         "message": "语音自我介绍暂不可用"}, status=503)
    staged = transcode_queue.stage(upload.read(),
                                   transcode_queue.staged_name(upload.content_type))
    record = getattr(profile, "voice", None) or ProfileVoice(profile=profile)
    old_name = record.file.name or ""
    record.file = staged
    record.bytes = 0
    record.duration_ms = 0
    record.transcode_status = TranscodeStatus.PENDING
    record.transcode_error = ""
    record.pending_token = uuid.uuid4().hex
    record.save()
    if old_name and not transcode_queue.is_staged(old_name):
        record.file.storage.delete(old_name)
    voice_id = record.pk
    transaction.on_commit(lambda: transcode_profile_voice.delay(voice_id), robust=True)
    session.remember(voice_id, idempotency.PENDING)
    logger.info("profile_voice_queued", extra={"user_id": user.id, "voice_id": voice_id})
    return Response({"id": voice_id, "status": TranscodeStatus.PENDING,
                     "retry_after": transcode_gate.retry_after()}, status=202)


def _replay_profile_voice(request, profile, saved: dict):
    """按 Redis 里存的结果重放一次资料语音上传响应。

    参数说明:
        request: DRF 请求对象(序列化器要拿它拼签名地址)。
        profile: 当前账号的资料(语音是一对一,重放必须先确认还是同一行)。
        saved: 幂等会话里读到的映射 ``{"id": 行主键, "status": ready|pending}``。

    返回参数:
        可重放的 ``Response``;行已不可用时返回 ``None``,由调用方丢掉映射后重新处理。

    使用示例:
        ``replay = _replay_profile_voice(request, profile, session.saved)``
        (见本模块 ``my_voice``)

    备注信息:
        资料语音是**覆盖式**的,所以要多比一次 id:同一个账号换了文件重录之后,
        旧 key 的映射指向的行已经不是当前那条了,此时重放会把别人(同一个用户)的新语音
        的地址当成旧请求的结果 —— 认准 id 才能只重放「那次请求自己的结果」。
        ``failed`` 的行不重放:上一次尝试已经失败,用户重传应当照常处理。
    """
    record = getattr(profile, "voice", None)
    if record is None or record.pk != saved["id"]:
        return None
    if record.transcode_status == TranscodeStatus.FAILED:
        return None
    if saved["status"] == idempotency.PENDING:
        return Response({"id": record.pk, "status": TranscodeStatus.PENDING,
                         "retry_after": transcode_gate.retry_after()}, status=202)
    if not record.file:
        return None
    return Response(ProfileVoiceSerializer(record, context={"request": request}).data,
                    status=201)


@extend_schema(methods=["GET"], responses={200: VoiceStatusSerializer})
@extend_schema(methods=["POST"], request=ProfileVoiceUploadSerializer,
               parameters=[idempotency.schema_parameter()],
               responses={201: ProfileVoiceSerializer, 202: VOICE_QUEUED_RESPONSE})
@extend_schema(methods=["DELETE"], request=None, responses={204: None})
@api_view(["GET", "POST", "DELETE"])
@throttle_classes([ProfileVoiceThrottle, VoiceStatusThrottle])
def my_voice(request):
    """资料语音自我介绍:读取转码状态、上传/覆盖与删除(GET/POST/DELETE /api/v1/users/me/voice)。

    参数说明:
        request: DRF 请求对象。``POST`` 的 multipart 字段为 ``file``;``POST`` 的请求头
            可带 ``Idempotency-Key``(可选,不带时行为与加幂等之前逐字一致)。

    返回参数:
        GET 200 + ``{id, status, url, duration_ms, size, code, message}``(``pending`` 时
        ``url`` / ``duration_ms`` / ``size`` 为 ``null``;``failed`` 时原因落在
        ``code`` / ``message``);没有语音时 404。
        POST 201 + ``{url, duration_ms, status}``(``url`` 为**限时签名**的绝对地址,带
        ``e``/``s``,TTL 与聊天媒体同源 ``IM_MEDIA_SIGN_TTL``,过期失效);
        POST 抢不到转码槽时 202 + ``{id, status: "pending", retry_after}``;
        POST 同一个 ``Idempotency-Key`` 的上一次还没处理完时 409 + ``40901``。
        DELETE 幂等 204(没有语音时也返回 204)。

    使用示例:
        ``self.client.post("/api/v1/users/me/voice", {"file": SimpleUploadedFile(...)}, format="multipart")``(见 ``users/tests.py`` 的 ``VoiceTests.upload``)

    备注信息:
        POST 是**覆盖式**的:一个账号只有一条语音,重复上传替换内容并删掉旧文件。
        处理顺序刻意写成「转码 → 时长 → 配额 → 落盘」:**配额检查必须在 ``file.save()`` 之前**,
        否则超限时会留下没有数据库行的孤儿文件。
        缺文件、超过 5MB 或格式不在白名单抛 ``serializers.ValidationError``(400);
        配额已满抛 ``config.storage.StorageQuotaExceeded``(413/``41301``)。
        转码前先抢 ``config.transcode_gate`` 的全局槽(与聊天语音共用一个槽):抢不到时
        **不再回 503**,改走异步并回 202 —— 资料语音要跑两次 ``ffprobe`` 加一次 ``ffmpeg``,
        占满 2 个 worker 期间连登录都会排队(第五轮审计 M-3)。异步路径的配额同样在
        worker 落盘前检查,超限时该行转 ``failed`` + ``transcode_error=41301``。
        GET 与 POST/DELETE 的限流分开:轮询走 ``voice_status``,不占 10 次/小时的改资料额度。
        ``Idempotency-Key`` 重放按 id 认行:换了文件重录之后旧 key 的映射不再命中
        (见 ``_replay_profile_voice``);失败(400/413/503)一律释放 key,用户改好文件
        用同一个 key 重传不会被自己挡住。
    """
    profile = get_profile(request.user)
    if request.method == "GET":
        record = getattr(profile, "voice", None)
        if record is None:
            raise NotFound("还没有语音自我介绍")
        url = None
        if record.transcode_status == TranscodeStatus.READY and record.file:
            # 与 ProfileVoiceSerializer.get_url / 聊天语音轮询接口同一套签名口径
            base = settings.MEDIA_BASE_URL.rstrip("/")
            url = media_sign.sign_url(f"{base}{record.file.url}")
        return Response(VoiceStatusSerializer(
            transcode_queue.status_payload(record, url)).data)

    if request.method == "DELETE":
        existing = getattr(profile, "voice", None)
        if existing is not None:
            if transcode_queue.is_staged(existing.file.name or ""):
                transcode_queue.discard(existing.file.name)
            existing.file.delete(save=False)   # 连磁盘文件一起删
            existing.delete()
        return Response(status=204)

    with idempotency.guard(request, idempotency.PROFILE_VOICE) as session:
        if session.saved is not None:
            replayed = _replay_profile_voice(request, profile, session.saved)
            if replayed is not None:
                return replayed
            # 行已被删 / 转码失败 / 已被另一次上传覆盖:映射作废,按首次请求重来
            session.discard()

        serializer = ProfileVoiceUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        upload = serializer.validated_data["file"]

        # 抢槽在真正转码之前:抢不到就改走异步,把请求线程让给别的接口(M-3)。
        with transcode_gate.slot() as acquired:
            if not acquired:
                logger.warning("profile_voice_transcode_busy",
                               extra={"user_id": request.user.id})
                return _queue_profile_voice(request.user, profile, upload, session)
            try:
                data, duration_ms = voice.normalize_profile(upload.read(), upload.content_type)
            except voice.VoiceUnavailable:
                logger.error("资料语音上传失败:服务器缺少 ffmpeg/ffprobe")
                return Response({"code": error_codes.CHAT_VOICE_UNAVAILABLE,
                                 "message": "语音自我介绍暂不可用"}, status=503)
            except voice.VoiceError as error:
                return Response({"code": 400, "message": str(error)}, status=400)

        # 配额检查在落盘之前(M7):超限时一个字节都不写进媒体目录。
        storage.ensure_quota(request.user, len(data))

        record = getattr(profile, "voice", None) or ProfileVoice(profile=profile)
        old_name = record.file.name or ""
        stem = f"{request.user.id}-{uuid.uuid4().hex}"
        record.file.save(f"{stem}.m4a", ContentFile(data), save=False)
        record.duration_ms = duration_ms
        record.bytes = len(data)
        record.transcode_status = TranscodeStatus.READY
        record.transcode_error = ""
        # 同步路径当场就是最新一代:清掉代次戳,让「token 非空 ⟺ 还有待转码的上传」
        # 这条不变式成立 —— 上一代遗留的任务醒来时看到 ready / token 不符就退出(审查 S6)。
        record.pending_token = ""
        record.save()
        if old_name and old_name != record.file.name:
            record.file.storage.delete(old_name)
        # 行已提交才写映射:重放路径按这个 id 回查那一行
        session.remember(record.pk, idempotency.READY)
        return Response(ProfileVoiceSerializer(record, context={"request": request}).data,
                        status=201)


@extend_schema(parameters=[OpenApiParameter(
    "user_ids", str, OpenApiParameter.QUERY, required=True,
    description="逗号分隔的账号 ID,一次最多 100 个")],
    responses={200: inline_serializer("PresenceResult", fields={
        "results": serializers.ListField(child=inline_serializer("PresenceItem", fields={
            "user_id": serializers.IntegerField(),
            "online": serializers.BooleanField(),
            "last_active_at": serializers.DateTimeField(allow_null=True),
        }))})})
@api_view(["GET"])
@throttle_classes([PresenceThrottle])
def presence_status(request):
    """批量查在线状态;被拉黑/不存在/自己/重封禁的人从结果里省略。

    参数说明:
        request: DRF 请求对象,``user_ids`` 为逗号分隔的账号 id,单次上限 100。

    返回参数:
        ``{"results": [{"user_id", "online", "last_active_at"}]}``。

    使用示例:
        ``self.client.get("/api/v1/presence", {"user_ids": str(self.other.id)})``(见 ``users/tests.py`` 的 ``PresenceApiTests``)

    备注信息:
        ``user_ids`` 缺失、非数字或超过上限时返回 400;结果去重且保持请求顺序。
        在线与否读 ``users.presence`` 的 Redis 键,Redis 不可用时降级成全部离线而不是报错。
    """
    raw = request.query_params.get("user_ids", "")
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    if not parts:
        return Response({"code": 400, "message": "user_ids 不能为空"}, status=400)
    try:
        ids = [int(part) for part in parts]
    except ValueError:
        return Response({"code": 400, "message": "user_ids 必须是数字"}, status=400)
    seen: set[int] = set()
    ids = [uid for uid in ids if not (uid in seen or seen.add(uid))]   # 去重保序
    if len(ids) > PRESENCE_MAX_IDS:
        return Response({"code": 400, "message": f"一次最多查询 {PRESENCE_MAX_IDS} 个用户"}, status=400)

    hidden = blocked_user_ids(request.user)
    visible = [uid for uid in ids if uid != request.user.id and uid not in hidden]
    if visible:
        existing = set(User.objects.filter(id__in=visible).values_list("id", flat=True))
        banned = set(Profile.objects.filter(user_id__in=visible,
                                            status=ProfileStatus.BANNED_HEAVY)
                     .values_list("user_id", flat=True))
        visible = [uid for uid in visible if uid in existing and uid not in banned]
    data = get_presence(visible)
    return Response({"results": [{"user_id": uid, **data[uid]} for uid in visible]})


@extend_schema(methods=["GET"], responses={200: PreferenceSerializer})
@extend_schema(methods=["PATCH"], request=PreferenceSerializer,
               responses={200: PreferenceSerializer})
@api_view(["GET", "PATCH"])
def my_preference(request):
    """我的择偶偏好:读取与局部更新(GET/PATCH /api/v1/users/me/preference)。

    参数说明:
        request: DRF 请求对象;``PATCH`` 支持部分字段。

    返回参数:
        更新后的完整偏好对象。

    使用示例:
        ``self.client.patch("/api/v1/users/me/preference", {"age_min": 22, "age_max": 30}, format="json")``(见 ``users/tests.py`` 的 ``PreferenceTests.test_update``)

    备注信息:
        偏好只影响自己的候选池,写入后立即让本人候选缓存失效;年龄区间由序列化器校验
        (下限不小于 18、下限不得大于上限)。
    """
    profile = get_profile(request.user)
    preference = profile.preference
    if request.method == "PATCH":
        serializer = PreferenceSerializer(preference, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        # 偏好只影响自己的候选池。
        invalidate_candidates(request.user.id)
    return Response(PreferenceSerializer(preference).data)
