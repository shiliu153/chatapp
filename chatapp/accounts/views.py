"""账号与鉴权接口:健康检查、发码、校验登录、刷新令牌、注销、退出所有设备、登录设备。

设计要点:
    1. **响应路径不做任何第三方网络调用**:短信发送与 IM 建号/踢会话一律入队
       Celery 任务,避免第三方抖动拖垮接口响应;
    2. 登录成功即把**本端**的会话版本 +1(``accounts.device_session.bump``),
       同类端的旧设备令牌随即失效;另一端不受影响(多端在线,批次 K);
    3. 短信任务入队失败时回滚限流占位并返回 503(fail-closed)—— 否则用户会被
       60 秒重发间隔卡死,既拿不到码也不能重试;
    3b. **凭证形态不在视图里判**:每账号 PIN 与固定码的分支由
       ``accounts.services.challenge_mode`` 一处给出,``sms_send`` 只按它决定
       「直接回 ok」还是「照旧发码」;校验一律只经 ``services.check_code``;
    4. 登录设备(批次 M)的「看」与「踢单端」都只经 ``accounts.device_session``
       与 ``im.tasks`` 两个入口,视图里不直接读写 ``DeviceSession``。

关联文档:
    - 接口契约:docs/api/auth.md、docs/api/health.md

文件信息:
    文件名称          accounts/views.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-11-14        shiliu153          补齐文件头与函数注释
"""

import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import IntegrityError, connection, transaction
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.exceptions import (APIException, AuthenticationFailed, ParseError,
                                       PermissionDenied)
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework_simplejwt.exceptions import TokenBackendError, TokenError
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.state import token_backend
from rest_framework_simplejwt.views import TokenRefreshView
from django_redis import get_redis_connection

from config import metrics
from im import tasks as im_tasks
from notifications.tasks import send_sms_code

from . import device_session, pins, services
from .cookies import (clear_refresh_cookie, same_origin, set_refresh_cookie,
                      wants_cookie)
from .exceptions import (AdmissionPinNotIssued, InvalidClientType,
                        SingleDeviceSessionConflict, SmsServiceUnavailable)
from .serializers import PhoneSerializer, SmsVerifySerializer
from .throttles import (DevicesReadThrottle, DevicesWriteThrottle, LogoutThrottle,
                        ProbeThrottle, SmsSendThrottle, SmsVerifyThrottle)
from .tokens import SessionRefreshToken

User = get_user_model()

logger = logging.getLogger(__name__)


@extend_schema(responses={200: inline_serializer("HealthStatus", fields={
    "status": serializers.CharField(),
})})
@api_view(["GET"])
@permission_classes([AllowAny])
@throttle_classes([ProbeThrottle])
def health(request):
    """存活探针(GET /api/v1/health)。

    参数说明:
        request: DRF 请求对象。

    返回参数:
        固定 ``{"status": "ok"}``,不触碰数据库与 Redis。

    使用示例:
        ``client.get("/api/v1/health")``

    备注信息:
        不查数据库也不查 Redis,依赖故障时本接口仍可应答;依赖健康度看
        ``/api/v1/readyz``。
    """
    return Response({"status": "ok"})


def _probe_db():
    """数据库探针:执行一次 ``SELECT 1``,失败时抛异常。

    参数说明:
        无。

    返回参数:
        无返回值;连接不可用时由数据库驱动抛异常。

    使用示例:
        ``_probe_db()``

    备注信息:
        由 ``readyz`` 捕获异常后记成 ``checks["db"] = "error"``,异常不会逃出视图。
    """
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")


def _probe_redis():
    """Redis 探针:写入后读回并校验往返一致,失败时抛异常。

    参数说明:
        无。

    返回参数:
        无返回值;读回值与写入值不一致时抛 ``RuntimeError``。

    使用示例:
        ``_probe_redis()``

    备注信息:
        探针键 ``readyz:probe`` 带 10 秒过期,不会在 Redis 里留下长期脏数据。
    """
    conn = get_redis_connection("default")
    conn.set("readyz:probe", "1", ex=10)
    if conn.get("readyz:probe") != b"1":
        raise RuntimeError("redis round-trip mismatch")


@extend_schema(responses={200: inline_serializer("ReadyStatus", fields={
    "status": serializers.CharField(),
    "checks": serializers.DictField(),
})})
@api_view(["GET"])
@permission_classes([AllowAny])
@throttle_classes([ProbeThrottle])
def readyz(request):
    """就绪探针:逐项检查数据库与 Redis(GET /api/v1/readyz)。

    参数说明:
        request: DRF 请求对象。

    返回参数:
        全部依赖可用时返回 200 + ``{"status": "ok", "checks": {...}}``;
        任一依赖不可用时返回 503 + ``status="unavailable"``,便于负载均衡摘除实例。

    使用示例:
        ``client.get("/api/v1/readyz")``

    备注信息:
        单个探针失败只记 ``logger.exception`` 并把该项标成 ``error``,其余项继续检查,
        因此返回体能同时看出是数据库还是 Redis 不可用。
    """
    checks = {}
    for name, probe in (("db", _probe_db), ("redis", _probe_redis)):
        try:
            probe()
            checks[name] = "ok"
        except Exception:
            logger.exception("readyz 探针失败: %s", name)
            checks[name] = "error"
    ok = all(v == "ok" for v in checks.values())
    return Response(
        {"status": "ok" if ok else "unavailable", "checks": checks},
        status=200 if ok else 503,
    )


@extend_schema(request=PhoneSerializer, responses={200: inline_serializer(
    "SmsSendStatus", fields={"status": serializers.CharField()})})
@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([SmsSendThrottle])
def sms_send(request):
    """申请准入凭证(POST /api/v1/auth/sms/send)。

    该号码已迁移到**每账号 PIN** 时,本接口**不发码、不落 Redis 码、不占重发限流**,
    直接回 ``{"status": "ok"}`` —— 客户端接着用 ``/auth/sms/verify`` 提交 PIN 即可
    (路径与响应形状刻意不变,见 docs/api/auth.md 顶部说明)。仍是固定码形态的号码
    (迁移窗口内)才真的生成并下发验证码,入队失败会回滚限流占位与验证码。

    参数说明:
        request: DRF 请求对象,body 需带 ``phone``。

    返回参数:
        ``{"status": "ok"}``;PIN 形态与固定码形态的响应体完全一致。

    使用示例:
        ``client.post("/api/v1/auth/sms/send", {"phone": "13900009000"})``

    备注信息:
        白名单闸门放在发码之前:非受邀号码不占限流键、不落码、不入队。
        PIN 形态下连 60 秒重发间隔也不占 —— 这里根本不发东西,占一个间隔只会让
        「连点两次登录」的客户端莫名其妙等一分钟。
        ``PhoneNotAllowed``: 号码不在封闭测试白名单内。
        ``AdmissionPinNotIssued``: 该号码没有 PIN 且固定码窗口已关(400 + 40006)。
        ``SmsSendTooFrequent``: 距上次发送不足重发间隔(仅固定码形态)。
        ``SmsServiceUnavailable``: 短信任务入队失败(fail-closed)。
    """
    serializer = PhoneSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    phone = serializer.validated_data["phone"]
    # B-1:白名单闸门放在发码之前 —— 非受邀号码不占限流键、不落码、不入队
    services.ensure_phone_allowed(phone)
    mode = services.challenge_mode(phone)
    if mode == pins.MODE_PIN:
        # 凭证在名单行上,服务端没有任何要发的东西:不落 Redis 码、不占重发限流
        return Response({"status": "ok"})
    if mode == pins.MODE_CLOSED:
        raise AdmissionPinNotIssued()
    code = services.issue_code(phone)
    try:
        send_sms_code.delay(phone, code)
    except Exception:
        # 入队失败用户拿不到码:回滚占位与码并 fail-closed,否则用户被 60 秒间隔卡死
        services.rollback_send(phone)
        logger.exception("短信任务入队失败 phone=%s", phone)
        raise SmsServiceUnavailable()
    return Response({"status": "ok"})


@extend_schema(request=SmsVerifySerializer, responses={200: inline_serializer(
    "SmsVerifyResult", fields={
        "access": serializers.CharField(),
        "refresh": serializers.CharField(required=False),
        "is_new_user": serializers.BooleanField(),
        "user_id": serializers.IntegerField(),
    })})
@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([SmsVerifyThrottle])
def sms_verify(request):
    """校验验证码并登录(POST /api/v1/auth/sms/verify)。

    号码未注册过则自动建号;登录成功即把**本端**的会话版本 +1,使同类端的旧设备
    令牌失效(另一端不受影响),并在事务提交后入队 IM 建号或标记待踢旧会话。

    端类型由请求头 ``X-Client`` 决定(``web`` / 其余与缺省一律 ``app``);
    之后一律按令牌里的 ``ct`` 回查,不再看请求头。

    参数说明:
        request: DRF 请求对象,body 需带 ``phone`` 与 ``code`` —— ``code`` 的语义是
            「该号码的 6 位准入凭证」:已迁移的号码填 PIN,迁移窗口内的号码仍是固定码。

    返回参数:
        ``{access, is_new_user, user_id}``;带 ``X-Client: web`` 的请求不返回
        ``refresh``,改为下发 HttpOnly Cookie(App 分支保持原样)。

    使用示例:
        ``client.post("/api/v1/auth/sms/verify", {"phone": "13900009000", "code": "123456"})``

    备注信息:
        运营账号(staff/superuser)默认不走短信登录,确需登录须显式设
        ``SMS_ALLOW_STAFF_LOGIN=1``;并发建号撞 phone 唯一约束时回查一次即返回老账号。
        ``PhoneNotAllowed``: 号码不在封闭测试白名单内(B-1 / K-1)。
        ``SmsCodeExpired``: 验证码已过期或不存在(仅固定码形态)。
        ``SmsCodeWrong``: 凭证不对(PIN 输错,或迁移窗口内固定码输错;同一个业务码
            40002,文案固定为 ``PIN 不正确,请重新输入``)。
        ``SmsLocked``: 连续错误次数超限(两种形态共用同一套计数与锁定)。
        ``AdmissionPinNotIssued``: 该号码没有 PIN 且固定码窗口已关(400 + 40006)。
        ``PermissionDenied``: 运营账号未开启短信登录时被拒(403)。
    """
    serializer = SmsVerifySerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    phone = serializer.validated_data["phone"]
    # 业务指标(E-4 ③):只分「成功 / 被拒」两档。标签里不放手机号,也不细分被拒原因
    # —— 那会把时间序列基数撑开,而「被拒有多少次」已经够判断「是不是有人在试探」。
    try:
        # B-1:校验入口再拦一次(纵深防御)—— 白名单可能在码已下发之后才收紧
        services.ensure_phone_allowed(phone)
        services.check_code(phone, serializer.validated_data["code"])
    except APIException:
        metrics.LOGINS.labels(result="rejected").inc()
        raise

    try:
        user, created = User.objects.get_or_create(phone=phone)
    except IntegrityError:
        # 全新号码并发登录时,后到者会撞 phone 的唯一约束:回查一次即可(L-1)
        user = User.objects.get(phone=phone)
        created = False
    # C-1:运营账号(staff/superuser)不走短信登录。固定验证码 + 可猜的管理员手机号
    # 会让「最高权限的 API 身份」被直接接管;运营后台用账号口令 + TOTP。
    # 封闭测试环境确需用运营账号登 App 时,显式设 SMS_ALLOW_STAFF_LOGIN=1。
    if (user.is_staff or user.is_superuser) and not settings.SMS_ALLOW_STAFF_LOGIN:
        metrics.LOGINS.labels(result="rejected").inc()
        raise PermissionDenied("运营账号请使用运营后台登录")
    # 多端:只递增**本端**版本(同类互顶),另一端不受影响。用 F() 在数据库内自增,
    # 避免「读—加一—写」在并发登录时两个请求都拿到同一个旧版本,结果两台设备都以为
    # 自己是有效会话(M12)。IM 建号/踢旧会话交给队列(响应路径不做外部调用)。
    # 同一个入口顺带清掉该端的「已下线」标记与刷新活跃时间:被下线过的端重新登录后
    # 必须重新出现在登录设备列表里,而版本号继续单调递增,下线前的旧令牌仍然无效。
    client_type = device_session.client_type_of(request)
    device_session.login(user, client_type)

    def _after_commit():
        """登录事务提交后触发 IM 建号、待踢旧会话标记与会话版本同步。

        参数说明:
            无。

        返回参数:
            无返回值;三个任务只入队,不等待执行结果。

        使用示例:
            ``transaction.on_commit(_after_commit, robust=True)``

        备注信息:
            由 ``sms_verify`` 交给 ``transaction.on_commit``,因此必然在事务提交后
            运行;``robust=True`` 保证 broker 抖动不会把已提交的登录拖成 500。
            新账号只入队建号,老账号才写「本端待踢旧 IM 会话」标记 —— 标记必须带端
            维度,否则 Web 登录会把 App 的在线 IM 会话也踢掉。
        """
        # robust=True:broker 抖动不会把已提交的登录拖成 500
        if created:
            im_tasks.import_account.delay(user.id)
        else:
            # 标记「本端待踢旧 IM 会话」,由新设备在 /im/user_sig 拉签名前同步踢
            # (踢必须早于新会话建立;延迟任务只兜底 App 不来拉签名的情况)。
            # 标记必须带端维度:否则 Web 登录会把 App 的在线 IM 会话也踢掉。
            cache.set(im_tasks.kick_pending_key(user.id, client_type), 1,
                      im_tasks.KICK_PENDING_TTL)
            im_tasks.kick_pending.apply_async(
                args=[user.id, client_type], countdown=im_tasks.KICK_BACKSTOP_DELAY)
        # 会话版本同步给 imserver:新设备即使不拉签名,旧 token 也会在任务完成后失效
        im_tasks.sync_session_version.delay(user.id)

    transaction.on_commit(_after_commit, robust=True)

    refresh = SessionRefreshToken.for_user(user, client_type)
    payload = {
        "access": str(refresh.access_token),
        "is_new_user": created,
        "user_id": user.id,
    }
    metrics.LOGINS.labels(result="success").inc()
    if wants_cookie(request):
        # Web:refresh 只进 HttpOnly Cookie,JS 读不到,30 天的长期凭证不再暴露给页面脚本。
        response = Response(payload)
        set_refresh_cookie(response, str(refresh))
        return response
    payload["refresh"] = str(refresh)
    return Response(payload)


def _grace_key(jti: str) -> str:
    """拼出「旧 refresh 的 jti → 轮换后的新 refresh」缓存键。

    参数说明:
        jti: 旧 refresh token 的唯一标识。

    返回参数:
        缓存键字符串。

    使用示例:
        ``_grace_key("3f2a9c...")``

    备注信息:
        键里必须带 jti:同一账号的多次刷新各占一条,互不覆盖。
    """
    return f"auth:refresh_grace:{jti}"


def _body_refresh(request) -> str:
    """读取请求体里的 refresh token。

    Web 走 Cookie 时请求体是空的,而 DRF 解析空 JSON 体会抛 ``ParseError``;
    这里把它当作「没带」处理,交给 Cookie 分支。

    参数说明:
        request: DRF 请求对象。

    返回参数:
        请求体里的 refresh 原文;没有或解析失败时返回空串。

    使用示例:
        ``_body_refresh(request)``

    备注信息:
        解析失败按「没带」处理而不是抛 400,否则 Web 端走 Cookie 刷新时会被空请求体
        打成错误。
    """
    try:
        data = request.data
    except ParseError:
        return ""
    return data.get("refresh", "") if hasattr(data, "get") else ""


def _reuse_within_grace(raw_token: str) -> str | None:
    """宽限期内复用旧 refresh 时,取回轮换时缓存的新 refresh。

    多标签页同时刷新会先后打到同一个旧 refresh:先到者轮换并把它拉黑,
    后到者落在宽限期内,应当拿到同一对新令牌而不是被判会话失效。

    参数说明:
        raw_token: 客户端提交的旧 refresh token。

    返回参数:
        缓存的新 refresh 原文;不在宽限期内(或签名/会话已失效)返回 ``None``。

    使用示例:
        ``_reuse_within_grace(raw)``

    备注信息:
        签名无效时返回 ``None``;令牌本身有效但账号已被其它设备顶下线时抛
        ``SingleDeviceSessionConflict``。
    """
    try:
        claims = token_backend.decode(raw_token, verify=True)
    except TokenBackendError:
        return None
    cached = cache.get(_grace_key(claims.get("jti", "")))
    if not cached:
        return None
    user = User.objects.filter(id=claims.get("user_id")).first()
    client_type = device_session.client_type_of_token(claims)
    if user is None or device_session.legacy_token_version(claims) != \
            device_session.current_version(user, client_type):
        raise SingleDeviceSessionConflict()
    return cached


@extend_schema(request=inline_serializer("TokenRefreshBody", fields={
    "refresh": serializers.CharField(required=False)}),
    responses={200: inline_serializer("TokenRefreshResult", fields={
        "access": serializers.CharField(),
        "refresh": serializers.CharField(required=False)})})
class SessionTokenRefreshView(TokenRefreshView):
    """刷新 access token:Web 走 Cookie,App 走请求体(POST /api/v1/auth/token/refresh)。

    轮换后的 refresh 会写进 ``REFRESH_REUSE_GRACE`` 秒的宽限缓存,
    让并发刷新的多个标签页都能拿到可用的令牌。

    参数说明:
        无构造参数;父类 ``as_view()`` 的 ``**initkwargs`` 原样透传。

    返回参数:
        类本身,由 ``accounts.urls`` 以 ``as_view()`` 挂载;实例由 DRF 按请求创建。

    使用示例:
        ``SessionTokenRefreshView.as_view()``

    备注信息:
        请求体与 Cookie 两个来源都要看:App 从请求体读,Web 从 HttpOnly Cookie 读。
    """

    def post(self, request, *args, **kwargs):
        """校验会话版本后换发新令牌(POST /api/v1/auth/token/refresh)。

        参数说明:
            request: DRF 请求对象;``refresh`` 可放在请求体(App)或 Cookie(Web)。
            *args: 透传给父类的位置参数。
            **kwargs: 透传给父类的关键字参数。

        返回参数:
            Web:``{access}`` + 轮换后的 Cookie;App:``{access, refresh}``。

        使用示例:
            ``SessionTokenRefreshView.as_view()(request)``

        备注信息:
            没有令牌、令牌无效或超出宽限期的重复使用抛 ``AuthenticationFailed``;
            该 refresh 来自已被顶下线的设备抛 ``SingleDeviceSessionConflict``;
            跨站请求抛 ``PermissionDenied``。
        """
        cookie_value = request.COOKIES.get(settings.REFRESH_COOKIE_NAME, "")
        raw = _body_refresh(request) or cookie_value
        web = wants_cookie(request) or bool(cookie_value)
        if not same_origin(request):
            # Cookie 会自动随请求带上,必须确认请求来自本站页面(M-3/L-4)
            raise PermissionDenied("跨站请求被拒绝")
        if not raw:
            raise AuthenticationFailed("登录状态已失效,请重新登录")

        try:
            token = SessionRefreshToken(raw)
        except TokenError as exc:
            if "blacklist" in str(exc).lower():
                cached = _reuse_within_grace(raw)
                if cached is not None:
                    return self._respond(str(SessionRefreshToken(cached).access_token), cached, web)
            raise AuthenticationFailed("登录状态已失效,请重新登录")

        user = User.objects.filter(id=token.get("user_id")).first()
        # 按令牌里的 ct 校验**该端**版本:Web 的 refresh 换出来的 access 仍是 web 端,
        # 不会把 App 顶掉;轮换后的 refresh 由 simplejwt 从旧 refresh 复制全部 claim,
        # 因此 ct / session_version 自动带过去(有专门的用例钉住)。
        client_type = device_session.client_type_of_token(token)
        if user is None or device_session.legacy_token_version(token) != \
                device_session.current_version(user, client_type):
            raise SingleDeviceSessionConflict()

        serializer = TokenRefreshSerializer(data={"refresh": raw})
        try:
            serializer.is_valid(raise_exception=True)
        except TokenError as exc:
            # 解码旧 refresh 之后、序列化器轮换之前,另一并发请求可能已完成轮换并把它拉黑。
            # 与入口处同一口径:宽限期内复用先到者轮换出的新令牌,不能让竞态冒成 500。
            if "blacklist" in str(exc).lower():
                cached = _reuse_within_grace(raw)
                if cached is not None:
                    return self._respond(str(SessionRefreshToken(cached).access_token), cached, web)
            raise AuthenticationFailed("登录状态已失效,请重新登录")
        # 刷新成功 = 这一端确实还在用,顺带刷新登录设备列表的「最近活跃时间」
        device_session.touch(user, client_type)
        new_refresh = serializer.validated_data.get("refresh", "")
        if new_refresh:
            cache.set(_grace_key(token.get("jti", "")), new_refresh,
                      settings.REFRESH_REUSE_GRACE)
        return self._respond(serializer.validated_data["access"], new_refresh, web)

    @staticmethod
    def _respond(access: str, refresh: str, web: bool) -> Response:
        """按客户端类型拼响应体与 Cookie。

        参数说明:
            access: 新签发的 access token。
            refresh: 当前有效的 refresh token(Web 会写进 Cookie)。
            web: 是否 Web 客户端。

        返回参数:
            响应对象:Web 只返回 ``access`` 并下发 Cookie;App 返回两者。

        使用示例:
            ``SessionTokenRefreshView._respond(access, refresh, True)``

        备注信息:
            ``refresh`` 为空串时既不写 Cookie 也不放进响应体,避免下发空令牌。
        """
        if web:
            response = Response({"access": access})
            if refresh:
                set_refresh_cookie(response, refresh)
            return response
        payload = {"access": access}
        if refresh:
            payload["refresh"] = refresh
        return Response(payload)


def _refresh_claims(raw: str) -> dict | None:
    """尽力解析 refresh 的 claims,供「普通退出」按令牌撤销整条会话。

    参数说明:
        raw: 客户端提交的 refresh token 原文(可能已过期、已被拉黑,甚至被伪造)。

    返回参数:
        签名与有效期都通过、且 ``token_type`` claim 是 ``refresh`` 的 payload 字典;
        签名不对、已过期、类型不对都返回 ``None``。

    使用示例:
        ``claims = _refresh_claims(raw)``(见本模块 ``logout``)

    备注信息:
        这里必须用 ``token_backend.decode`` 而不是 ``SessionRefreshToken(raw)``:后者
        还会查黑名单,而「刚被轮换掉、正在宽限缓存里供并发标签页复用」的那条旧
        refresh 一定在黑名单里 —— 退出必须认它,否则宽限里派生出来的新 refresh 就
        漏在本次撤销之外(契约 ``docs/superpowers/archive/specs/2026-12-11-s10-s11-session-and-draft-design.md``
        §A.2)。伪造与已过期的令牌仍不认:它们派生不出任何有效凭证,也无从谈起撤销。
        ``verify=True`` 保证签名一定校验过 —— 别为了「多认几条」把它关掉,那等于让
        匿名调用者按任意 ``user_id`` 顶掉别人的会话。
    """
    try:
        claims = token_backend.decode(raw, verify=True)
    except TokenBackendError:
        return None
    if claims.get("token_type") != SessionRefreshToken.token_type:
        return None
    return claims


def _revoke_client_session(user, client_type: str) -> None:
    """撤销某一端的整条会话:版本 +1(含下线标记)并经 Celery 撤销该端 IM 会话。

    参数说明:
        user: 目标账号。
        client_type: ``"app"`` 或 ``"web"``,要撤销的端。

    返回参数:
        无返回值。

    使用示例:
        ``_revoke_client_session(request.user, client_type)``(见本模块 ``device_logout``
        与 ``logout``)

    备注信息:
        **两条入口共用这一条路径**(设备页单端下线 ``DELETE /devices/{ct}`` 与普通退出
        ``POST /auth/logout``),不要为退出另写一套:版本推进负责让该端所有旧令牌 ——
        包括刷新宽限里并发派生出来的那条 —— 下次请求即被拒;入队任务负责让 imserver
        先单调写版本、再断连接(见 ``im/tasks.py::kick_device``)。响应路径不做外部调用。
        另一端不受影响(版本按端独立递增)。
    """
    device_session.logout(user, client_type)
    im_tasks.kick_device.delay(user.id, client_type)


@extend_schema(request=inline_serializer("LogoutBody", fields={
    "refresh": serializers.CharField(required=False)}),
    responses={204: None})
@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([LogoutThrottle])
def logout(request):
    """注销:撤销该端会话并清除 Cookie(POST /api/v1/auth/logout)。

    从 refresh(请求体 / Cookie 任一来处)尽力解析出 ``(user_id, ct)``,解析得出就走
    **与单端下线同一条路径** —— 该端会话版本 +1(旧 access / refresh 随即失效)、
    入队撤销该端 IM 会话、拉黑本次 refresh;解析不出(缺失 / 已过期 / 伪造)只清 Cookie。
    幂等 —— 令牌缺失、已过期或已拉黑都返回 204,前端只关心「本地会话已结束」。
    按 IP 限流,避免匿名调用把黑名单表刷大(L-5)。

    参数说明:
        request: DRF 请求对象;``refresh`` 可放在请求体或 Cookie。

    返回参数:
        204 空响应,附带清除 Cookie 的 ``Set-Cookie``。

    使用示例:
        ``client.post("/api/v1/auth/logout", {"refresh": raw})``

    备注信息:
        为什么要推进会话版本:刷新轮换有 ``REFRESH_REUSE_GRACE`` 宽限缓存,并发标签页
        可能已经拿到一条**不在本次黑名单里**的新 refresh;只拉黑手里这一条覆盖不住
        整条会话。宽限缓存**不单独清理** —— 版本推进之后,宽限里派生的令牌都带着旧
        ``sv``,下一次请求即被 ``40101`` 拒绝(``accounts/test_logout_revocation.py``
        有用例钉住,别把它「优化」掉)。
        ``Origin`` 与本站不同源时抛 ``PermissionDenied``(仅 Cookie 场景,见
        ``same_origin``);该端本来就没有会话行时 ``device_session.logout`` 会补建一行
        并按已下线处理,因此重复调用仍 204。
    """
    if not same_origin(request):
        raise PermissionDenied("跨站请求被拒绝")
    raw = _body_refresh(request) or request.COOKIES.get(settings.REFRESH_COOKIE_NAME, "")
    if raw:
        claims = _refresh_claims(raw)
        if claims is not None:
            user = User.objects.filter(id=claims.get("user_id")).first()
            if user is not None:
                _revoke_client_session(
                    user, device_session.client_type_of_token(claims))
        try:
            SessionRefreshToken(raw).blacklist()
        except Exception:
            # 已过期/已拉黑/缺 OutstandingToken 都无需处理:注销的目标是「以后不能用」。
            logger.info("注销时 refresh 已失效,忽略")
    response = Response(status=204)
    clear_refresh_cookie(response)
    return response


@extend_schema(request=None, responses={204: None})
@api_view(["POST"])
@permission_classes([IsAuthenticated])
@throttle_classes([LogoutThrottle])
def logout_all(request):
    """退出所有设备:两端会话版本各 +1,并踢掉全部在线 IM 会话(POST /api/v1/auth/logout/all)。

    为什么两个端都 +1:这是「手机丢了,一键全端下线」的语义 —— 只递增本端会让
    另一台设备继续在线。踢 IM 会话必须走 Celery:响应路径禁止外部调用。

    两端同样打上 ``logged_out_at`` 标记(下线 = 打标记不是删行),于是退出之后
    ``GET /api/v1/devices`` 是空列表 —— 与 1.7 单端下线的可观察语义保持一致;
    哪一端重新登录,哪一端就重新出现,版本号继续单调递增,旧令牌始终无效。

    参数说明:
        request: DRF 请求对象(必须已认证)。

    返回参数:
        204 空响应,附带清除 Cookie 的 ``Set-Cookie``;之后两端的 access 与
        refresh 全部失效。

    使用示例:
        ``client.post("/api/v1/auth/logout/all")``

    备注信息:
        两端都打 ``logged_out_at`` 标记,因此退出之后 ``GET /api/v1/devices`` 是空
        列表;哪一端重新登录,哪一端就重新出现。
    """
    user = request.user
    # 两端各 +1 并打下线标记的唯一实现(与运营重置 PIN 共用同一份)
    device_session.logout_all(user)
    im_tasks.kick_all_devices.delay(user.id)   # 响应路径不做外部调用
    response = Response(status=204)
    clear_refresh_cookie(response)
    return response


@extend_schema(parameters=[OpenApiParameter(
    "X-Client", str, OpenApiParameter.HEADER, required=False,
    description="客户端类型。填 web 表示网页端,current 落在 web 那行;"
                "缺省(含不带该头)按 app 处理")],
    responses={200: inline_serializer("DeviceListResult", fields={
        "results": serializers.ListField(child=inline_serializer("DeviceItem", fields={
            "client_type": serializers.CharField(),
            "client_label": serializers.CharField(),
            "current": serializers.BooleanField(),
            "created_at": serializers.DateTimeField(),
            "last_active_at": serializers.DateTimeField(allow_null=True),
        }))})})
@api_view(["GET"])
@permission_classes([IsAuthenticated])
@throttle_classes([DevicesReadThrottle])
def devices(request):
    """登录设备列表(GET /api/v1/devices)。

    只列**当前在用**的端(一类端一行,最多两行),``current`` 由请求头 ``X-Client``
    判定 —— 缺省与未知取值一律按 ``app``,与签发令牌时的口径完全一致。

    **已下线的端不返回**:被 ``DELETE /api/v1/devices/{client_type}``(或
    ``POST /auth/logout/all``)下线过的端,会话行还留着(版本号要单调递增,好让它的
    旧令牌一直失效),但 ``logged_out_at`` 有值,因此从列表里消失;该端**重新登录**
    后标记被清空,就会重新出现。

    为什么不在服务端判「在线」:在线是**账号级**的 ``presence``(120 秒窗口),
    按端拆要动心跳链路;这里只给「最近活跃时间」,让用户自己判断哪台设备还在用。

    参数说明:
        request: DRF 请求对象(必须已认证)。

    返回参数:
        ``{"results": [{client_type, client_label, current, created_at,
        last_active_at}]}``;``last_active_at`` 为 ``null`` 表示该端只有登录记录、
        还没刷新过令牌(批次 M 上线前建的行)。从没登录过、已下线的端不出现。

    使用示例:
        ``client.get("/api/v1/devices", HTTP_X_CLIENT="web")``

    备注信息:
        ``current`` 只看请求头 ``X-Client``(缺省与未知取值一律按 ``app``),
        与签发令牌时的口径完全一致;服务端不按端判在线。
        按用户限流见 ``accounts/throttles.py::DevicesReadThrottle``(480 次/小时),超限 429。
    """
    current = device_session.client_type_of(request)
    rows = [{
        "client_type": session.client_type,
        "client_label": device_session.label_of(session.client_type),
        "current": session.client_type == current,
        "created_at": session.created_at,
        "last_active_at": session.last_active_at,
    } for session in device_session.sessions_of(request.user)]
    return Response({"results": rows})


@extend_schema(responses={204: None})
@api_view(["DELETE"])
@permission_classes([IsAuthenticated])
@throttle_classes([DevicesWriteThrottle])
def device_logout(request, client_type):
    """下线指定端的登录会话(DELETE /api/v1/devices/{client_type})。

    三步走:① 该端的会话版本 +1,让这台设备的 access / refresh 立刻失效
    (下一次请求拿到 ``401`` + ``40101``);② 打上 ``logged_out_at`` 标记 ——
    **下线是标记,不是删行**,该端随即从 ``GET /api/v1/devices`` 里消失,但会话行
    留着、版本号继续单调递增,免得上线前的旧令牌因为「行没了、版本回到默认值」
    重新变有效;③ 经 Celery 踢掉该端在线的 IM 连接 —— 响应路径禁止外部调用。
    **另一端不受影响**。

    幂等:该端本来就没有会话行、或重复下线,都返回 204(与 ``POST /auth/logout``
    同口径),``logged_out_at`` 只刷新成最新时间。允许踢当前正在用的这一端:语义等同
    「注销本端」,服务端不做特判,客户端收到 204 后自行回登录页。

    参数说明:
        request: DRF 请求对象(必须已认证)。
        client_type: 路径参数,``app`` 或 ``web``。

    返回参数:
        204 空响应。

    使用示例:
        ``client.delete("/api/v1/devices/web")``

    备注信息:
        ``client_type`` 不是 ``app`` / ``web`` 时抛 ``InvalidClientType``
        (400 + 40004);允许踢当前正在用的这一端,语义等同「注销本端」。
        按用户限流见 ``accounts/throttles.py::DevicesWriteThrottle``(30 次/小时),
        超限 429 —— 每次调用都要写库两处并入队一个 Celery 任务,额度必须比读紧。
    """
    if client_type not in device_session.CLIENT_TYPES:
        raise InvalidClientType()
    # 与普通退出共用同一条撤销路径(推进版本 → 入队撤销 IM),别在这里另拼一套
    _revoke_client_session(request.user, client_type)
    return Response(status=204)
