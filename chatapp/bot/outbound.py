"""模型出站目的地的守卫:主机白名单 + SSRF 地址校验。

worker 会带着 ``Authorization`` 头(模型密钥)向 ``BotModelConfig.chat_base_url`` 发请求,
所以「往哪里发」既是安全问题也是权限问题:运营页能把地址改成 ``http://127.0.0.1:6379/``
或 ``http://169.254.169.254/``,worker 就会替他去打内网。本模块把这件事收敛成一个判定口,
**入库前**与**真正发请求前**各调一次。

设计要点:
    1. **判定只有一份实现**:运营页保存(``bot/ops_views.py``)与 worker 发请求
       (``bot/agent/models.py``)都调 :func:`validate_base_url`,口径不会两处漂移 —— 只守一处的话,
       直接改库(``manage.py bot_set_model`` / 手写 SQL)就绕过去了;
    2. **按解析结果判,不按字面量判**:``2130706433`` / ``0x7f.0.0.1`` / ``127.1`` 这类写法
       解析后都落到回环地址,只看字符串必然漏;所以先解析,再逐地址判「是否公网」;
    3. **白名单为空时 fail-closed**:生产漏配 ⇒ 保存 400、探针不发请求(bot 静默 deferred),
       与 ``SMS_ALLOWLIST_STRICT`` 同一口径(判定口见 :func:`strict_mode`);
    4. **只允许 https**:出站带密钥,降级成 http 等于把密钥明文丢到链路上;
       「明确批准的 HTTPS 目的地」是审查报告 §S8 的整改要求。

注意事项:
    - 解析会做两次(保存时一次、发请求前一次),这是刻意的:DNS 记录在两次之间可能被改;
    - 本模块**不发任何请求**,只做判定;发请求与「不跟随重定向」在 ``bot/agent/models.py``;
    - 回环 / 私网 / 链路本地 / 元数据地址一律拒绝,本地模型服务(``127.0.0.1``)也在拒绝范围内 ——
      这是 fail-closed 的代价,需要本地模型时改用公网域名并写进白名单。

关联文档:
    - 运维口径:docs/ops/bot-model.md
    - 契约:docs/superpowers/archive/specs/2026-12-11-s8-s12-ops-auth-and-transcode-design.md §A

文件信息:
    文件名称          bot/outbound.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-12        shiliu153          S8:模型出站白名单与 SSRF 兜底
"""

import ipaddress
import logging
import socket
from urllib.parse import urlsplit

from django.conf import settings

logger = logging.getLogger(__name__)

#: 允许的 base_url 协议:出站带密钥,只认 https
ALLOWED_SCHEMES = ("https",)

#: 元数据服务 / 本机别名:这些名字解析出来的地址也可能「看起来公网」(DNS 被指向别处),
#: 所以按名字先挡一道,再按地址判一道。
BLOCKED_HOSTS = frozenset({
    "metadata",
    "metadata.google.internal",
    "metadata.goog",
    "instance-data",
    "instance-data.ec2.internal",
    "localhost",
    "localhost.localdomain",
})

#: 拒绝原因(机器可读短码:进审计日志、进测试断言,人读的那句走异常消息)
REASON_SCHEME = "scheme-not-https"
REASON_NO_HOST = "no-host"
REASON_ALLOWLIST_EMPTY = "allowlist-empty"
REASON_NOT_ALLOWED = "host-not-allowed"
REASON_UNRESOLVABLE = "host-unresolvable"
REASON_NOT_PUBLIC = "address-not-public"
REASON_REDIRECT = "redirect-refused"


class OutboundRejected(Exception):
    """出站目的地被守卫拒绝。

    Attributes:
        reason: 机器可读的拒绝原因(本模块的 ``REASON_*`` 常量)。
        message: 给人看的一句话,可直接贴到运营页的提示里。
    """

    def __init__(self, reason: str, message: str):
        """构造一个拒绝结果。

        参数说明:
            reason: 机器可读短码(``REASON_*``)。
            message: 人读的原因,含「允许的名单」这类可操作信息。

        返回参数:
            无返回值(异常对象)。

        使用示例:
            ``raise OutboundRejected(REASON_NOT_ALLOWED, "主机 x 不在白名单内")``

        备注信息:
            ``str(exc)`` 就是 ``message``:运营页直接把它塞进 ``messages.error``。
        """
        super().__init__(message)
        self.reason = reason
        self.message = message


def parse_hosts(raw) -> frozenset:
    """把白名单配置(集合或逗号分隔字符串)归一成主机集合。

    参数说明:
        raw: ``frozenset`` / 字符串 / 容器;元素或逗号项是主机名。

    返回参数:
        小写、去掉尾部点的 ``frozenset``。

    使用示例:
        ``parse_hosts("a.example.com, b.example.com")``

    备注信息:
        同时接受字符串与容器:``override_settings(BOT_LLM_ALLOWED_HOSTS="a,b")`` 这种写法
        不能被静默当成「未配置」。
    """
    items = raw.split(",") if isinstance(raw, str) else list(raw or ())
    return frozenset(
        str(item).strip().lower().rstrip(".") for item in items if str(item).strip()
    )


def allowed_hosts() -> frozenset:
    """取 ``BOT_LLM_ALLOWED_HOSTS`` 解析出的主机集合。

    返回参数:
        小写、去掉尾部点的 ``frozenset``;未配置时为空集。

    使用示例:
        ``if host in allowed_hosts(): ...``(见本模块 ``validate_base_url``)

    备注信息:
        每次调用重读 settings(而不是模块级缓存),测试用 ``override_settings`` 就能改口径;
        也顺手接受字符串形式(逗号分隔),免得 ``override_settings(BOT_LLM_ALLOWED_HOSTS="a,b")``
        这种写法被静默当成「未配置」。
    """
    return parse_hosts(getattr(settings, "BOT_LLM_ALLOWED_HOSTS", ""))


def allowlist_text(hosts: frozenset | None = None) -> str:
    """把白名单渲染成一句可贴进提示/日志的文本。

    参数说明:
        hosts: 要渲染的主机集合;为空时取 ``BOT_LLM_ALLOWED_HOSTS``。

    返回参数:
        ``"a.example.com, b.example.com"``;未配置时是 ``"(未配置)"``。

    使用示例:
        ``f"允许的主机:{allowlist_text()}"``(见 :func:`validate_base_url`)

    备注信息:
        排序后再拼:同一份名单在日志里顺序固定,便于比对。
    """
    resolved = sorted(allowed_hosts() if hosts is None else hosts)
    return ", ".join(resolved) if resolved else "(未配置)"


def strict_mode() -> bool:
    """判断白名单为空时是拒绝(严格)还是放行。

    ``settings.BOT_LLM_ALLOWLIST_STRICT`` 为空(默认)时按环境自动:生产(``DEBUG`` 为假
    且不是测试运行)走严格模式,其余放行。显式写 ``"0"`` 一律放行(本地调试的逃生口),
    其它非空值(``"1"``、``"true"`` 等)一律严格 —— 判定口留在「显式关闭」这一侧。

    返回参数:
        真表示严格模式:白名单为空时拒绝所有出站。

    使用示例:
        ``if not hosts and strict_mode(): raise OutboundRejected(...)``

    备注信息:
        与 ``accounts/services.py::_strict`` 同一口径:两处都靠「显式 0 才放行」这条规则,
        避免生产因为漏配一个变量就静默变成「谁都能配地址」。
    """
    raw = str(getattr(settings, "BOT_LLM_ALLOWLIST_STRICT", "") or "").strip()
    if raw == "":
        return not settings.DEBUG and not getattr(settings, "TESTING", False)
    return raw != "0"


def resolve_host(host: str) -> list:
    """解析主机名到 IP 地址列表。

    参数说明:
        host: 主机名或 IP 字面量(``urlsplit(...).hostname`` 的产物,已小写、无端口)。

    返回参数:
        ``ipaddress`` 地址对象列表(去重);解析不出任何地址时为空列表。

    使用示例:
        ``addresses = resolve_host("api.example.com")``(见本模块 ``check_addresses``)

    备注信息:
        测试的注入点就是本函数:单测里 patch 它返回指定地址,不依赖真实 DNS;
        解析失败抛 ``OSError``(含 ``socket.gaierror``),由调用方转成拒绝。
    """
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    addresses = []
    for info in infos:
        try:
            address = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if address not in addresses:
            addresses.append(address)
    return addresses


def is_public(address) -> bool:
    """判断一个 IP 地址是否属于公网可达范围。

    参数说明:
        address: ``ipaddress`` 的 IPv4 / IPv6 地址对象。

    返回参数:
        公网地址为 ``True``;回环、私网、链路本地、元数据网段(``169.254.0.0/16``、
        阿里云 ``100.100.100.200``)、保留段、组播等一律 ``False``。

    使用示例:
        ``if not is_public(address): raise OutboundRejected(...)``

    备注信息:
        判据用 ``is_global`` 而不是 ``not is_private``:``100.64.0.0/10``(运营商级 NAT,
        阿里云元数据就在里面)在标准库里 ``is_private`` 为假但 ``is_global`` 也为假,
        只判 ``is_private`` 会把它放过去。IPv4-mapped IPv6(``::ffff:127.0.0.1``)
        先归一成 IPv4 再判,否则同一地址换个写法就漏判。
    """
    if address.version == 6 and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_global


def check_host(host: str, *, hosts: frozenset | None = None,
               env_name: str = "BOT_LLM_ALLOWED_HOSTS") -> None:
    """校验主机名在 ``BOT_LLM_ALLOWED_HOSTS`` 内(含「名单为空」的 fail-closed)。

    参数说明:
        host: 已小写的主机名。
        hosts: 白名单集合;为空时取 ``BOT_LLM_ALLOWED_HOSTS``(embedding / Qdrant 各传自己的)。
        env_name: 报错里显示的环境变量名(让运营知道该去 .env 加哪个变量)。

    返回参数:
        无返回值;命中名单(或名单为空且非严格模式)时正常返回。

    使用示例:
        ``check_host("api.example.com")``(见 :func:`validate_base_url`)

    备注信息:
        拒绝时抛 ``OutboundRejected``,消息里带上允许的名单 —— 运营看到 400 就知道该往
        ``.env`` 里加哪个主机,而不是去猜。
    """
    resolved = allowed_hosts() if hosts is None else hosts
    if not resolved:
        if strict_mode():
            raise OutboundRejected(
                REASON_ALLOWLIST_EMPTY,
                f"{env_name} 未配置:出站目的地一律拒绝(fail-closed);"
                "请先在 .env 里配成当前在用的模型主机",
            )
        logger.warning("%s 未配置,按开发/测试口径放行 host=%s", env_name, host)
        return
    if host not in resolved:
        raise OutboundRejected(
            REASON_NOT_ALLOWED,
            f"主机 {host} 不在 {env_name} 白名单内;允许的主机:{allowlist_text(resolved)}",
        )


def check_addresses(host: str) -> list:
    """解析主机名并拒绝任何非公网地址。

    参数说明:
        host: 已小写的主机名。

    返回参数:
        解析出的 ``ipaddress`` 地址列表(全部通过校验时)。

    使用示例:
        ``check_addresses("api.example.com")``(见 :func:`validate_base_url`)

    备注信息:
        「任一地址不是公网就整体拒绝」:一个域名同时挂公网与内网记录时,不能只挑公网那条
        发请求 —— 那等于把结果交给 DNS 的轮询顺序。解析失败同样拒绝(fail-closed)。
    """
    try:
        addresses = resolve_host(host)
    except OSError as exc:
        raise OutboundRejected(
            REASON_UNRESOLVABLE, f"无法解析主机 {host}:{type(exc).__name__}",
        ) from exc
    if not addresses:
        raise OutboundRejected(REASON_UNRESOLVABLE, f"主机 {host} 没有解析出任何地址")
    offenders = [str(address) for address in addresses if not is_public(address)]
    if offenders:
        raise OutboundRejected(
            REASON_NOT_PUBLIC,
            f"主机 {host} 解析到非公网地址({', '.join(offenders)}):"
            "拒绝回环 / 私网 / 链路本地 / 元数据地址",
        )
    return addresses


def validate_base_url(base_url: str, *, allowed_hosts: frozenset | None = None,
                      env_name: str = "BOT_LLM_ALLOWED_HOSTS") -> str:
    """校验一个模型 base_url 是否可以出站;返回它的主机名。

    参数说明:
        base_url: ``BotModelConfig.chat_base_url`` 的原文(允许带末尾斜杠)。
        allowed_hosts: 该用途自己的主机白名单(embedding / Qdrant);为空按
            ``BOT_LLM_ALLOWED_HOSTS``(旧调用保持原行为)。
        env_name: 白名单对应的环境变量名(只用于报错文本)。

    返回参数:
        通过校验的主机名(小写、无端口)。

    使用示例:
        ``host = validate_base_url("https://api.example.com/v1")``
        (见 ``bot/ops_views.py`` 的 ``bot_model_save`` 与 ``bot/agent/models.py`` 的 ``GuardedTransport.handle_request``)

    备注信息:
        判定顺序(命中即抛 ``OutboundRejected``):协议必须是 https → 必须有主机 →
        主机不在「本机 / 元数据别名」里 → 主机在白名单内(空名单看 :func:`strict_mode`)→
        解析出的每个地址都是公网。抛出的异常里 ``reason`` 是机器可读短码,``message``
        可直接展示给运营。
    """
    text = str(base_url or "").strip().rstrip("/")
    if not text:
        raise OutboundRejected(REASON_NO_HOST, "base_url 不能为空")
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").lower().rstrip(".")
    except ValueError as exc:
        raise OutboundRejected(REASON_NO_HOST, f"base_url 不是合法 URL:{exc}") from exc
    scheme = (parts.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        raise OutboundRejected(
            REASON_SCHEME,
            f"base_url 必须是 https:// 开头(当前是 {scheme or '空'}):出站会带模型密钥",
        )
    if not host:
        raise OutboundRejected(REASON_NO_HOST, "base_url 缺少主机名")
    if host in BLOCKED_HOSTS:
        raise OutboundRejected(
            REASON_NOT_PUBLIC, f"拒绝访问本机 / 元数据别名 {host}",
        )
    check_host(host, hosts=allowed_hosts, env_name=env_name)
    check_addresses(host)
    return host
