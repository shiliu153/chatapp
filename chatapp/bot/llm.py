"""OpenAI 兼容模型客户端:健康探针与对话补全。

只做两件事:**探针**(``GET {base_url}/models``,不实现时退化成 1 token 的补全)与
**一次成型**的对话补全(不流式)。所有调用都发生在 Celery 任务里,响应路径不碰第三方。

设计要点:
    1. **base_url / model / key 全部来自 ``BotModelConfig``**:换供应商只改后台配置,
       不发版、不进 ``.env``;密钥由 ``bot.crypto`` 解密,本模块只拿着明文用一次;
    2. **失败分类**:超时、连接错误、5xx 归为 ``LlmUnavailable``(调用方据此进 deferred),
       4xx 里除了 429 也归为 ``LlmUnavailable`` —— 对聊天来说「现在不可用」比「谁配错了」
       更有用,配置错误由运维页的「测试连接」暴露;
    3. **重试只做 1 次**:免费代理偶发抖动值得再试一次,再失败就应该让 bot 显示离线
       (静默 deferred),而不是让用户在界面上等;
    4. **原生工具调用**(搭子扩展 P2,spec §5):带 ``tools`` 发请求时,把响应分成
       「最终文本」「一个结构化工具请求 ``tool_calls``」「协议错误 ``protocol_error``」三类 ——
       只有供应商原生的 ``tool_calls`` 字段才算工具请求;**绝不**从正文、Markdown 代码块或
       宽松 JSON 里抠命令(那是注入面,不是能力)。并行 / 多个 / 嵌套调用一律判协议错误。

注意事项:
    日志里**永远不打 Authorization 头**,也不打完整 URL 的查询串。
    ``requests`` 的超时是 (连接, 读取) 两段,这里统一用 ``BOT_LLM_TIMEOUT``。

    **每一次发包前都过出站守卫**(``bot/outbound.py``):主机要在 ``BOT_LLM_ALLOWED_HOSTS``
    里、解析出来必须是公网地址。守卫拒绝时抛 ``LlmBlocked``(``LlmUnavailable`` 的子类),
    请求根本不会发出 —— 即使那条配置是被直接改库塞进来的内网地址。
    **不跟随重定向**:一律 ``allow_redirects=False``,3xx 直接判失败。「每一跳都重新校验」
    的等价做法就是「一跳都不走」:白名单只约束了第一跳,跟随重定向等于把目的地交给响应头。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§0.1、§5.5、§8.7)
    - 搭子扩展工具调用:docs/superpowers/specs/2026-12-22-bot-agent-design.md(§5、§7.1)
    - 出站白名单与上线动作:docs/ops/bot-model.md
    - 工具登记 / 网关 / date_diff:docs/ops/bot-tools.md

文件信息:
    文件名称          bot/llm.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-03        shiliu153          感情 bot P0:模型客户端与探针
    2026-12-12        shiliu153          S8:发包前过出站守卫、不跟随重定向
    2026-12-22        shiliu153          搭子扩展 P0:可注入的模拟模型(测试用)
    2026-12-22        shiliu153          搭子扩展 P2:原生工具请求 / 协议错误分类
"""

import json
import logging
import time
from typing import NamedTuple

import requests
from django.conf import settings

from config import metrics

from . import outbound
from .crypto import BotSecretError, decrypt_secret

logger = logging.getLogger(__name__)


class LlmError(Exception):
    """模型调用相关错误的基类。"""


class LlmUnavailable(LlmError):
    """模型当前不可用(超时、连接失败、5xx、限流)。"""


class LlmBlocked(LlmUnavailable):
    """出站目的地被守卫拒绝(不在白名单 / 解析到内网 / 重定向),请求没有发出去。

    Attributes:
        reason: ``bot/outbound.py`` 的 ``REASON_*`` 短码,进日志用。
    """

    def __init__(self, reason: str, message: str):
        """构造一条被拒绝的出站调用。

        参数说明:
            reason: 机器可读短码(白名单 / SSRF / 重定向)。
            message: 人读的原因。

        返回参数:
            无返回值(异常对象)。

        使用示例:
            ``raise LlmBlocked(outbound.REASON_REDIRECT, "探针拒绝跟随重定向")``

        备注信息:
            继承 ``LlmUnavailable``:调用方原有的「不可用 → deferred」分支不必改,
            守卫拒绝天然被当成「模型现在不可用」处理。
        """
        super().__init__(message)
        self.reason = reason


class ToolCall(NamedTuple):
    """模型通过原生 ``tool_calls`` 提出的一个结构化工具请求(spec §5)。

    Attributes:
        call_id: 供应商给的调用 id(结果回填时按它关联)。
        name: 工具名(网关还要判断它是否已登记)。
        arguments: **已经严格解析**成字典的参数;解析失败时不会构造出本对象。
    """

    call_id: str
    name: str
    arguments: dict


class ChatResult(NamedTuple):
    """一次补全的结果。

    Attributes:
        text: 模型返回的正文。
        prompt_tokens: 输入 token 数(供应商没给时为 0)。
        completion_tokens: 输出 token 数(供应商没给时为 0)。
        model: 实际使用的模型 id。
        latency_ms: 本次调用耗时(毫秒)。
        tool_calls: 原生工具请求(首期最多一个);没有时为空元组。
        protocol_error: 协议错误的短码(并行 / 嵌套 / 参数不是合法 JSON 等);
            空串表示协议正常。**报告协议错误时不带可执行的 ``tool_calls``**。
    """

    text: str
    prompt_tokens: int
    completion_tokens: int
    model: str
    latency_ms: int
    tool_calls: tuple = ()
    protocol_error: str = ""


class SimulatedModel:
    """测试用的模拟模型:固定回复、可抛错、可在每次调用前挂钩子。

    设计要点:
        1. **不依赖真实网关**:单元 / 竞态用例直接把它传给 ``orchestrator.generate(..., model=...)``,
           或 ``patch("bot.llm.chat_complete", side_effect=sim)``;
        2. **可抛错**:``error`` 给一个异常实例,每次调用都抛它(模拟超时 / 5xx / 密钥错误);
        3. **可观察到输入**:``calls`` 是调用次数,``messages`` 保留每次收到的消息数组,
           ``kwargs`` 保留每次的 ``timeout`` / ``attempts``,用于断言预算与提示隔离。

    Attributes:
        replies: 依次返回的文本(``str``)或 ``ChatResult``;用完后重复最后一个。
        error: 调用时抛出的异常;不为 ``None`` 时忽略 ``replies``。
        on_call: 每次调用前的回调 ``on_call(index, config, messages, kwargs)``。
        model: 写进 ``ChatResult.model`` 的模型名。
        calls / messages / kwargs: 调用记录。
    """

    DEFAULT_REPLY = '{"bubbles": ["嗯,我在"], "mood": 4}'

    def __init__(self, *replies, error=None, on_call=None, model: str = "simulated",
                 prompt_tokens: int = 10, completion_tokens: int = 5):
        """构造一个模拟模型。

        参数说明:
            replies: 依次返回的文本或 ``ChatResult``;一个都不给时返回 ``DEFAULT_REPLY``。
            error: 每次调用都抛出的异常实例;给了就不看 ``replies``。
            on_call: 每次调用前的回调 ``(index, config, messages, kwargs)``。
            model: 写进 ``ChatResult.model`` 的模型名。
            prompt_tokens: 每次返回的输入 token 数。
            completion_tokens: 每次返回的输出 token 数。

        返回参数:
            无返回值(构造函数)。

        使用示例:
            ``fake = SimulatedModel("旧回答", "新回答", on_call=bump)``

        备注信息:
            ``on_call`` 在抛出 ``error`` 之前调用:竞态用例可以「先改库再让模型失败」。
        """
        self.replies = list(replies) or [self.DEFAULT_REPLY]
        self.error = error
        self.on_call = on_call
        self.model = model
        self.prompt_tokens = int(prompt_tokens)
        self.completion_tokens = int(completion_tokens)
        self.calls = 0
        self.messages: list[list[dict]] = []
        self.kwargs: list[dict] = []

    def __call__(self, config, messages, **kwargs) -> ChatResult:
        """按调用次序返回一条模拟回复,或抛出配置好的异常。

        参数说明:
            config: ``BotModelConfig``(未使用,保留与 ``chat_complete`` 同形)。
            messages: 本轮发往模型的消息数组(会记进 ``self.messages``)。
            **kwargs: 传给 ``chat_complete`` 的其余参数(会记进 ``self.kwargs``)。

        返回参数:
            ``ChatResult``。

        使用示例:
            ``result = fake(config, messages, timeout=30, attempts=1)``

        备注信息:
            调用序号从 0 开始传给 ``on_call``;回复用完后重复最后一条,便于「每次都返回同一句」。
        """
        index = self.calls
        self.calls += 1
        self.messages.append(list(messages))
        self.kwargs.append(dict(kwargs))
        if self.on_call is not None:
            self.on_call(index, config, messages, kwargs)
        if self.error is not None:
            raise self.error
        item = self.replies[min(index, len(self.replies) - 1)]
        if isinstance(item, ChatResult):
            return item
        return ChatResult(text=str(item), prompt_tokens=self.prompt_tokens,
                          completion_tokens=self.completion_tokens,
                          model=self.model, latency_ms=1)


def _base_url(config) -> str:
    """取去掉末尾斜杠的 base_url。"""
    return str(config.chat_base_url or "").rstrip("/")


def _guarded_base(config) -> str:
    """取 base_url,并在发请求前过一遍出站守卫。

    参数说明:
        config: ``BotModelConfig`` 实例。

    返回参数:
        去掉末尾斜杠的 base_url。

    使用示例:
        ``base = _guarded_base(config)``(见本模块 ``probe`` / ``chat_complete``)

    备注信息:
        拒绝时抛 ``LlmBlocked``(带 ``bot/outbound.py`` 的 ``REASON_*`` 短码),请求不会发出。
        这一步不能省:保存时的校验只保护「从运营页进来的地址」,直接改库
        (``manage.py bot_set_model`` / 手写 SQL)会绕过它,所以发包前必须再判一次。
    """
    base = _base_url(config)
    try:
        outbound.validate_base_url(base)
    except outbound.OutboundRejected as exc:
        logger.warning("模型出站被拒绝 config=%s reason=%s detail=%s",
                       getattr(config, "pk", None), exc.reason, exc.message)
        raise LlmBlocked(exc.reason, exc.message) from exc
    return base


def _headers(config) -> dict:
    """拼请求头(Authorization 只在内存里,不进日志)。

    参数说明:
        config: ``BotModelConfig`` 实例。

    返回参数:
        请求头字典。

    使用示例:
        ``requests.get(url, headers=_headers(config), timeout=5)``(本模块内部)

    备注信息:
        密钥解不开时抛 ``BotSecretError``,由调用方转成「配置有问题」。
    """
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    token = decrypt_secret(config.chat_api_key_cipher)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _timeout(seconds=None) -> tuple[float, float]:
    """统一的 (连接, 读取) 超时。"""
    value = float(seconds if seconds is not None else getattr(settings, "BOT_LLM_TIMEOUT", 30))
    return (min(value, 10.0), value)


def probe(config, timeout: float = 10.0) -> bool:
    """探一次模型是否可用;不抛异常。

    参数说明:
        config: ``BotModelConfig`` 实例。
        timeout: 本次探测的超时(秒),默认 10 —— 探针不该占用对话那 30 秒预算。

    返回参数:
        True 表示可用;False 表示不可用(网络、鉴权、5xx、配置都算不可用)。

    使用示例:
        ``ok = probe(config)``(见 ``bot/tasks.py`` 的 ``probe_llm``)

    备注信息:
        先 ``GET {base_url}/models``;某些代理没实现这个端点(404/405)时退化成
        「1 token 的补全」——**探针不消耗对话额度**,但极少数供应商按次计费,
        所以只在必要时才走补全。
        出站被守卫拒绝时直接判不可用并打一条 ``reason=`` 警告:探针是「有没有配错」的
        唯一可见窗口,失败原因必须能在日志里读出来。
    """
    try:
        base = _guarded_base(config)
    except LlmBlocked:
        # 原因已经由 _guarded_base 记进日志(带 reason=),这里只把探针判成不可用
        return False
    try:
        headers = _headers(config)
    except BotSecretError:
        logger.warning("探针跳过:模型密钥无法解密 config=%s", config.pk)
        return False
    try:
        resp = requests.get(f"{base}/models", headers=headers, timeout=_timeout(timeout),
                            allow_redirects=False)
    except requests.RequestException as exc:
        logger.warning("探针失败(网络) config=%s err=%s", config.pk, type(exc).__name__)
        return False
    if 300 <= resp.status_code < 400:
        logger.warning("探针失败(拒绝跟随重定向) config=%s status=%s location=%s",
                       config.pk, resp.status_code, resp.headers.get("Location", "-"))
        return False
    if resp.status_code == 200:
        return True
    if resp.status_code not in (404, 405):
        logger.warning("探针失败(HTTP %s) config=%s", resp.status_code, config.pk)
        return False
    # 端点不存在:用最小补全兜底,顺便验证鉴权与模型 id 都对
    try:
        result = chat_complete(config, [{"role": "user", "content": "ping"}],
                               max_tokens=1, timeout=timeout, attempts=1)
    except (LlmError, BotSecretError) as exc:
        logger.warning("探针失败(补全兜底) config=%s err=%s", config.pk, exc)
        return False
    return bool(result.text or result.completion_tokens or result.prompt_tokens)


def chat_complete(config, messages: list[dict], temperature: float | None = None,
                  max_tokens: int | None = None, timeout: float | None = None,
                  attempts: int = 2, tools: list[dict] | None = None) -> ChatResult:
    """调一次对话补全(可选带原生工具定义)。

    参数说明:
        config: ``BotModelConfig`` 实例(提供 base_url / model / 密钥 / 默认参数)。
        messages: OpenAI 兼容的消息数组,如 ``[{"role": "system", "content": "..."}]``。
        temperature: 采样温度;缺省用配置里的值(抽取类调用固定传 0.2)。
        max_tokens: 输出上限;缺省用配置里的值。
        timeout: 单次请求超时(秒);缺省用 ``BOT_LLM_TIMEOUT``。
        attempts: 最多尝试次数(含首次),默认 2。
        tools: OpenAI 形状的工具定义列表(``[{"type": "function", "function": {...}}]``);
            为 ``None`` 时不带 ``tools`` 字段(与 P0/P1 的请求完全一致)。

    返回参数:
        ``ChatResult``;失败抛 ``LlmUnavailable``(超时/网络/5xx/限流)或
        ``BotSecretError``(密钥解不开)。

    使用示例:
        ``result = chat_complete(config, messages, temperature=0.2)``
        ``result = chat_complete(config, messages, tools=defs)``

    备注信息:
        重试只针对「可能自己好起来」的失败(超时、连接错误、5xx、429);
        其余 4xx 与 3xx(重定向)直接抛,避免把配置错误重试两次。
        每次调用都记 ``bot_llm_seconds`` 与 ``bot_tokens_total``。
        出站守卫拒绝时抛 ``LlmBlocked``,请求根本不会发出。
        带 ``tools`` 时响应若结构不合约(并行 / 嵌套 / 参数不是合法 JSON),
        不抛异常而是返回 ``protocol_error`` 短码,由编排器拒绝执行并给出安全提示。
    """
    base = _guarded_base(config)
    payload = {
        "model": config.chat_model,
        "messages": messages,
        "temperature": config.temperature if temperature is None else temperature,
        "max_tokens": config.max_output_tokens if max_tokens is None else max_tokens,
        "stream": False,
    }
    if tools:
        payload["tools"] = tools
    headers = _headers(config)
    url = f"{base}/chat/completions"
    last_error = "未知错误"
    for attempt in range(1, max(1, attempts) + 1):
        started = time.monotonic()
        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=_timeout(timeout),
                                 allow_redirects=False)
        except requests.RequestException as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            logger.warning("模型调用失败(网络) model=%s attempt=%s", config.chat_model, attempt)
            continue
        elapsed = time.monotonic() - started
        metrics.BOT_LLM_SECONDS.labels(model=config.chat_model or "unknown").observe(elapsed)
        if resp.status_code == 200:
            return _parse_response(resp, config, int(elapsed * 1000))
        if 300 <= resp.status_code < 400:
            # 不跟随重定向:白名单只约束了第一跳,跟着 Location 走等于把目的地交出去
            last_error = f"HTTP {resp.status_code}(拒绝跟随重定向)"
            logger.warning("模型调用被重定向,拒绝跟随 model=%s status=%s",
                           config.chat_model, resp.status_code)
            break
        last_error = f"HTTP {resp.status_code}"
        retryable = resp.status_code >= 500 or resp.status_code == 429
        logger.warning("模型调用失败 model=%s status=%s attempt=%s",
                       config.chat_model, resp.status_code, attempt)
        if not retryable:
            break
    raise LlmUnavailable(last_error)


def _parse_response(resp, config, latency_ms: int) -> ChatResult:
    """解析 200 响应;结构不对时抛 ``LlmUnavailable``。

    参数说明:
        resp: ``requests`` 的响应对象。
        config: 对应的 ``BotModelConfig``(取模型 id 兜底)。
        latency_ms: 本次调用耗时(毫秒)。

    返回参数:
        ``ChatResult``;带原生 ``tool_calls`` 时填 ``tool_calls`` 与 ``protocol_error``。

    使用示例:
        ``return _parse_response(resp, config, 320)``(见 ``chat_complete``)

    备注信息:
        ``choices[0].message.content`` 是最终文本;只有 ``message.tool_calls`` 才算结构化
        工具请求。供应商返回 ``reasoning_content`` 之类字段时忽略 —— 我们要的是给用户看的那句话。
    """
    try:
        data = resp.json()
        message = data["choices"][0]["message"]
        text = str(message.get("content") or "")
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise LlmUnavailable(f"响应结构异常:{type(exc).__name__}") from exc
    tool_calls, protocol_error = _parse_tool_calls(message.get("tool_calls"))
    usage = data.get("usage") or {}
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or 0)
    metrics.BOT_TOKENS.labels(kind="prompt").inc(prompt_tokens)
    metrics.BOT_TOKENS.labels(kind="completion").inc(completion_tokens)
    return ChatResult(text=text, prompt_tokens=prompt_tokens,
                      completion_tokens=completion_tokens,
                      model=str(data.get("model") or config.chat_model), latency_ms=latency_ms,
                      tool_calls=tool_calls, protocol_error=protocol_error)


#: 协议错误短码:并行 / 多个调用、嵌套调用、参数不是合法 JSON 对象、结构不合法 / 缺 id / 缺 name
PROTOCOL_PARALLEL = "parallel_tool_calls"
PROTOCOL_NESTED = "nested_tool_call"
PROTOCOL_ARGUMENTS = "invalid_arguments"
PROTOCOL_INVALID = "invalid_tool_calls"
PROTOCOL_MISSING_ID = "missing_call_id"
PROTOCOL_MISSING_NAME = "missing_tool_name"


def _looks_nested(value) -> bool:
    """判断参数里有没有夹带「调用里再套一个调用」的结构(拒绝嵌套调用)。

    参数说明:
        value: 已经解析成 Python 对象的工具参数。

    返回参数:
        True 表示看着像嵌套调用。

    使用示例:
        ``if _looks_nested(args): return (), PROTOCOL_NESTED``

    备注信息:
        只看形状不执行任何东西:出现 ``tool_calls`` 这类键,或某个子对象同时带 ``name``
        与 ``arguments`` 就当嵌套处理 —— 首期一个纯函数工具没有这种合法入参。
    """
    if isinstance(value, dict):
        for key, item in value.items():
            lowered = str(key).lower()
            if lowered in ("tool_calls", "tool_call", "function_call"):
                return True
            if (isinstance(item, dict) and "name" in item
                    and ("arguments" in item or "args" in item)):
                return True
            if _looks_nested(item):
                return True
    elif isinstance(value, list):
        return any(_looks_nested(item) for item in value)
    return False


def _parse_tool_calls(raw_calls) -> tuple[tuple, str]:
    """把响应里的 ``message.tool_calls`` 分成「一个合法调用」或「协议错误」。

    参数说明:
        raw_calls: 响应 JSON 里的 ``tool_calls`` 字段(可能为 ``None``)。

    返回参数:
        ``(tool_calls 元组, protocol_error 短码)``;有协议错误时元组为空。

    使用示例:
        ``tool_calls, error = _parse_tool_calls(message.get("tool_calls"))``

    备注信息:
        首期每轮只接受一个调用:并行 / 多个一律 ``parallel_tool_calls``;类型不是
        ``function``、缺 id、缺 name、arguments 不是 JSON 对象都是协议错误。
        ``arguments`` 必须是**严格** JSON(``json.loads``),不用任何宽松解析 ——
        那是供应商的原生字段,宽容会把注入文本变成可执行参数。
    """
    if raw_calls in (None, []):
        return (), ""
    if not isinstance(raw_calls, list):
        return (), PROTOCOL_INVALID
    if len(raw_calls) > 1:
        return (), PROTOCOL_PARALLEL
    call = raw_calls[0]
    if not isinstance(call, dict):
        return (), PROTOCOL_INVALID
    if str(call.get("type") or "function") != "function":
        return (), PROTOCOL_INVALID
    function = call.get("function")
    if not isinstance(function, dict):
        return (), PROTOCOL_INVALID
    call_id = str(call.get("id") or "").strip()
    if not call_id:
        return (), PROTOCOL_MISSING_ID
    name = str(function.get("name") or "").strip()
    if not name:
        return (), PROTOCOL_MISSING_NAME
    raw_arguments = function.get("arguments")
    if isinstance(raw_arguments, dict):
        arguments = raw_arguments
    elif isinstance(raw_arguments, str) and raw_arguments.strip():
        try:
            arguments = json.loads(raw_arguments)
        except ValueError:
            return (), PROTOCOL_ARGUMENTS
    elif raw_arguments in (None, ""):
        arguments = {}
    else:
        return (), PROTOCOL_ARGUMENTS
    if not isinstance(arguments, dict):
        return (), PROTOCOL_ARGUMENTS
    if _looks_nested(arguments):
        return (), PROTOCOL_NESTED
    return (ToolCall(call_id=call_id, name=name, arguments=arguments),), ""
