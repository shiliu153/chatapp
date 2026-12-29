"""LangChain 模型与 embedding 工厂:ChatOpenAI / OpenAIEmbeddings + 出站守卫。

设计要点:
    1. **所有出站过同一道守卫**:``bot/outbound.py`` 的白名单 + 公网地址校验在
       ``httpx`` 的 transport 层执行(``GuardedTransport``):每个请求发出前都会按
       URL 的主机与解析结果判定一次,不在白名单 / 解析到内网 / http 一律拒绝;
       ``follow_redirects=False`` 且 3xx 直接判失败(白名单只约束第一跳);
    2. **模型与 embedding 都从配置行构造**:``build_chat_model`` 读 ``BotModelConfig``,
       ``build_embeddings`` 读 ``BotEmbeddingConfig``(默认且启用的那条);
       ``max_retries=0``:重试预算由单轮 ``TurnBudget`` 统一管,不让每次调用各自重试;
    3. **密钥只在内存里用一次**:解密后的明文只传给 ``ChatOpenAI`` / ``OpenAIEmbeddings``,
       不进日志、不进 ``str()``(Pydantic 的 ``SecretStr`` 会把明文打成星号);
    4. **可注入 transport**:测试用 ``httpx.MockTransport`` 替换真实网络,
       守卫仍然生效 —— 这样「不跟随重定向 / 未授权主机不发 Authorization」都能被断言。

注意事项:
    出站被拒时在 transport 层抛 ``OutboundGuardError``(``httpx.HTTPError`` 的子类),
    调用方将网络错误映射成「模型不可用 → deferred」。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-22-bot-langgraph-migration-design.md §5.1
    - 运维手册:docs/ops/bot-model.md
"""

import logging

import httpx
from django.conf import settings
from langchain_core.messages import HumanMessage
from langchain_openai import ChatOpenAI, OpenAIEmbeddings

from .. import outbound
from ..crypto import decrypt_secret
from ..models import BotEmbeddingConfig

logger = logging.getLogger(__name__)


class ModelUnavailable(Exception):
    """模型 / embedding 当前不可用(超时、连接失败、5xx、限流、未配置)。"""


class OutboundGuardError(httpx.HTTPError):
    """出站目的地被守卫拒绝(请求没有发出)。

    Attributes:
        reason: ``bot/outbound.py`` 的 ``REASON_*`` 短码。
    """

    def __init__(self, reason: str, message: str):
        """构造一条被拒绝的出站请求。

        参数说明:
            reason: 机器可读短码(白名单 / SSRF / 重定向)。
            message: 人读的原因。

        返回参数:
            无返回值(异常对象)。

        使用示例:
            ``raise OutboundGuardError(outbound.REASON_REDIRECT, "拒绝跟随重定向")``
        """
        super().__init__(message)
        self.reason = reason


class GuardedTransport(httpx.BaseTransport):
    """在 transport 层做白名单 + 公网地址校验的 httpx 传输。

    设计要点:
        把判定放在最靠近网络的一层:无论调用方是 ``ChatOpenAI`` 还是
        ``OpenAIEmbeddings``,只要请求真的要走这个 transport,就一定先过守卫。
    """

    def __init__(self, allowed_hosts, *, env_name: str = "BOT_LLM_ALLOWED_HOSTS",
                 transport: httpx.BaseTransport | None = None):
        """记下白名单与底层 transport(不发起任何请求)。

        参数说明:
            allowed_hosts: 主机白名单(集合 / 字符串均可,按 ``outbound.parse_hosts`` 归一)。
            env_name: 白名单对应的环境变量名(只用于报错文本)。
            transport: 真正发包的 transport;为空用默认 ``httpx.HTTPTransport``
                (测试注入 ``httpx.MockTransport``)。

        返回参数:
            无返回值(构造函数)。
        """
        self.allowed_hosts = outbound.parse_hosts(allowed_hosts)
        self.env_name = env_name
        self._transport = transport if transport is not None else httpx.HTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        """发请求前先过守卫;3xx 响应判重定向失败。

        参数说明:
            request: httpx 的请求对象。

        返回参数:
            底层 transport 的响应(2xx / 4xx / 5xx)。

        使用示例:
            ``transport.handle_request(request)``(由 ``httpx.Client`` 调用)

        备注信息:
            拒绝时抛 ``OutboundGuardError``(``httpx.HTTPError`` 子类),
            调用方按「模型不可用」处理;请求根本不会到网络上。
        """
        url = str(request.url)
        try:
            outbound.validate_base_url(url, allowed_hosts=self.allowed_hosts,
                                       env_name=self.env_name)
        except outbound.OutboundRejected as exc:
            logger.warning("出站被拒绝 host=%s reason=%s", request.url.host, exc.reason)
            raise OutboundGuardError(exc.reason, exc.message) from exc
        response = self._transport.handle_request(request)
        if 300 <= response.status_code < 400:
            response.close()
            raise OutboundGuardError(outbound.REASON_REDIRECT, "拒绝跟随重定向")
        return response

    def close(self) -> None:
        """关闭底层 transport(``httpx.Client.close()`` 会调用它)。"""
        self._transport.close()


def guarded_httpx_client(allowed_hosts, timeout: float, *,
                         env_name: str = "BOT_LLM_ALLOWED_HOSTS",
                         transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """构造一个带出站守卫、不跟随重定向的 ``httpx.Client``。

    参数说明:
        allowed_hosts: 主机白名单(``BOT_LLM_ALLOWED_HOSTS`` 等)。
        timeout: 单次请求超时(秒)。
        env_name: 白名单对应的环境变量名(只用于报错文本)。
        transport: 测试注入点(如 ``httpx.MockTransport``);为空走真实网络。

    返回参数:
        配置好的 ``httpx.Client``(``follow_redirects=False``)。

    使用示例:
        ``client = guarded_httpx_client(settings.BOT_LLM_ALLOWED_HOSTS, 10)``
    """
    return httpx.Client(
        follow_redirects=False,
        timeout=timeout,
        transport=GuardedTransport(allowed_hosts, env_name=env_name, transport=transport),
    )


def _timeout_for(budget=None, override: float | None = None) -> float:
    """按预算剩余时间收紧本次模型调用的超时(秒)。

    参数说明:
        budget: ``TurnBudget``(有 ``io_timeout()`` 方法);为空表示不收紧。
        override: 显式超时覆盖(如记忆抽取专用 ``BOT_EXTRACT_TIMEOUT``);为空用
            ``BOT_LLM_TIMEOUT``。

    返回参数:
        超时秒数(至少 1 秒)。

    使用示例:
        ``timeout = _timeout_for(budget)``
    """
    base = float(override if override is not None
                 else getattr(settings, "BOT_LLM_TIMEOUT", 30))
    if budget is not None:
        remaining = budget.io_timeout()
        if remaining is not None:
            return max(1.0, min(base, float(remaining)))
    return base


def build_chat_model(config, budget=None, *, temperature: float | None = None,
                     max_tokens: int | None = None,
                     timeout: float | None = None) -> ChatOpenAI:
    """按 ``BotModelConfig`` 构造 ``ChatOpenAI``。

    参数说明:
        config: ``BotModelConfig`` 实例(提供 base_url / 模型 / 密钥 / 温度与输出上限)。
        budget: ``TurnBudget``;给了就按剩余时间收紧超时(增强路径),为空用 ``BOT_LLM_TIMEOUT``。
        temperature: 温度覆盖;为空沿用配置里的温度(抽取 / 摘要要低温度)。
        max_tokens: 输出上限覆盖;为空沿用配置里的 ``max_output_tokens``。
        timeout: 单次调用超时覆盖(秒);为空沿用预算 / ``BOT_LLM_TIMEOUT``。

    返回参数:
        配置好的 ``ChatOpenAI``(``max_retries=0``,``http_client`` 带出站守卫)。

    使用示例:
        ``model = build_chat_model(config, budget)``
    """
    request_timeout = _timeout_for(budget, timeout)
    client = guarded_httpx_client(
        getattr(settings, "BOT_LLM_ALLOWED_HOSTS", frozenset()), request_timeout,
        env_name="BOT_LLM_ALLOWED_HOSTS")
    return ChatOpenAI(
        model=config.chat_model,
        base_url=config.chat_base_url,
        api_key=decrypt_secret(config.chat_api_key_cipher),
        temperature=config.temperature if temperature is None else float(temperature),
        max_tokens=config.max_output_tokens if max_tokens is None else int(max_tokens),
        timeout=request_timeout,
        max_retries=0,
        http_client=client,
    )


def build_embeddings(config=None) -> OpenAIEmbeddings:
    """按 ``BotEmbeddingConfig`` 构造 ``OpenAIEmbeddings``(指向 4C8G 的 /v1/embeddings)。

    参数说明:
        config: ``BotEmbeddingConfig`` 实例;为空取默认且启用的那条。

    返回参数:
        配置好的 ``OpenAIEmbeddings``(``check_embedding_ctx_length=False``)。

    使用示例:
        ``embeddings = build_embeddings()``

    备注信息:
        未配置时抛 ``ModelUnavailable``;密钥为空时用占位串 ``not-needed``
        (4C8G 的 TEI 服务不校验 key,但 OpenAI 客户端要求 api_key 非空)。
    """
    cfg = config or BotEmbeddingConfig.objects.filter(is_default=True, enabled=True).first()
    if cfg is None:
        raise ModelUnavailable("embedding 未配置")
    timeout = float(cfg.timeout_seconds or 10.0)
    client = guarded_httpx_client(
        getattr(settings, "BOT_EMBEDDING_ALLOWED_HOSTS", frozenset()), timeout,
        env_name="BOT_EMBEDDING_ALLOWED_HOSTS")
    return OpenAIEmbeddings(
        base_url=cfg.base_url,
        api_key=cfg.decrypt_key() or "not-needed",
        model=cfg.model,
        dimensions=int(cfg.dimensions or 0) or None,
        check_embedding_ctx_length=False,
        chunk_size=16,  # 与 TEI 的 max-client-batch-size 一致，重嵌入可按更大批次读库
        max_retries=0,
        timeout=timeout,
        http_client=client,
    )


def _probe_chat(config, timeout: float = 10.0, *, max_tokens: int = 1) -> ChatOpenAI:
    """构造一个用于探针的最小 ``ChatOpenAI``(``max_tokens=1``,短超时)。

    参数说明:
        config: ``BotModelConfig`` 实例。
        timeout: 本次探测超时(秒)。
        max_tokens: 健康检查只需一个 token，原生工具验证要留出完整参数的生成空间。

    返回参数:
        ``ChatOpenAI`` 实例。

    使用示例:
        ``model = _probe_chat(config)``
    """
    client = guarded_httpx_client(
        getattr(settings, "BOT_LLM_ALLOWED_HOSTS", frozenset()), timeout,
        env_name="BOT_LLM_ALLOWED_HOSTS")
    return ChatOpenAI(
        model=config.chat_model,
        base_url=config.chat_base_url,
        api_key=decrypt_secret(config.chat_api_key_cipher),
        temperature=0.0,
        max_tokens=max_tokens,
        timeout=timeout,
        max_retries=0,
        http_client=client,
    )


def probe_chat_model(config, timeout: float = 10.0) -> tuple[bool, str]:
    """探一次模型是否可用(发一条 1 token 的最小对话请求)。

    参数说明:
        config: ``BotModelConfig`` 实例。
        timeout: 本次探测超时(秒),默认 10。

    返回参数:
        ``(是否可用, 原因)``:可用时原因为空串;不可用时是短码(``blocked`` /
        ``secret`` / 异常类名)。

    使用示例:
        ``ok, reason = probe_chat_model(config)``
    """
    try:
        model = _probe_chat(config, timeout=timeout)
    except Exception as exc:  # noqa: BLE001  密钥解不开等配置问题也算不可用
        logger.warning("模型探针跳过 config=%s err=%s", getattr(config, "pk", None),
                       type(exc).__name__)
        return False, "secret"
    try:
        model.invoke([HumanMessage(content="ping")])
    except Exception as exc:  # noqa: BLE001  网络 / 鉴权 / 5xx 都算不可用
        reason = "blocked" if _has_guard_error(exc) else type(exc).__name__
        logger.warning("模型探针失败 config=%s reason=%s", getattr(config, "pk", None), reason)
        return False, reason
    return True, ""


def _has_guard_error(exc: BaseException) -> bool:
    """判断异常链里有没有出站守卫的拒绝(``OutboundGuardError``)。

    参数说明:
        exc: 捕获到的异常。

    返回参数:
        True 表示是被守卫拒绝的(目的地不合规,不是模型本身的问题)。
    """
    seen = set()
    current = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, OutboundGuardError):
            return True
        current = current.__cause__ or current.__context__
    return False


def verify_native_tools(config, timeout: float = 10.0) -> bool:
    """向真实模型发一次最小工具请求,验证它是否支持原生工具调用。

    参数说明:
        config: ``BotModelConfig`` 实例。
        timeout: 本次探测超时(秒)。

    返回参数:
        True 表示返回了合法的原生 ``tool_calls``(且工具名为 ``echo``);
        结果会写回 ``BotModelConfig.tools_verified``。

    使用示例:
        ``ok = verify_native_tools(config)``(见 ``manage.py bot_tools verify``)

    备注信息:
        只在运维命令 / 后台任务里跑;验证失败时保留普通对话与 RAG,不向模型提供任何工具。
    """
    from langchain_core.tools import StructuredTool

    def _echo(value: int) -> dict:
        """把入参原样返回(探针工具,不登记进工具表)。"""
        return {"value": value}

    probe_tool = StructuredTool.from_function(
        func=_echo, name="echo", description="把 value 原样返回。",
        args_schema=_EchoArgs, handle_tool_error=False,
    )
    ok = False
    try:
        model = _probe_chat(config, timeout=timeout, max_tokens=128)
        bound = model.bind_tools([probe_tool])
        reply = bound.invoke([HumanMessage(content="请调用 echo 工具,把 value 设为 1。")])
        calls = list(getattr(reply, "tool_calls", None) or [])
        ok = (len(calls) == 1 and not getattr(reply, "invalid_tool_calls", None)
              and bool(calls[0].get("id")) and calls[0].get("name") == "echo"
              and calls[0].get("args") == {"value": 1})
    except Exception as exc:  # noqa: BLE001  探针失败只记类型
        logger.warning("原生工具能力验证失败 config=%s err=%s",
                       getattr(config, "pk", None), type(exc).__name__)
        ok = False
    if getattr(config, "pk", None):
        from ..models import BotModelConfig

        BotModelConfig.objects.filter(pk=config.pk).update(tools_verified=bool(ok))
    logger.info("原生工具能力验证 config=%s ok=%s", getattr(config, "pk", None), ok)
    return ok


def _build_echo_args():
    """构造探针工具的参数模型(延迟导入 pydantic,避免模块导入期开销)。"""
    from pydantic import BaseModel, ConfigDict

    class EchoArgs(BaseModel):
        """探针工具 ``echo`` 的参数。"""

        model_config = ConfigDict(extra="forbid")
        value: int

    return EchoArgs


_EchoArgs = _build_echo_args()
