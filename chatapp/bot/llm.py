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
       (静默 deferred),而不是让用户在界面上等。

注意事项:
    日志里**永远不打 Authorization 头**,也不打完整 URL 的查询串。
    ``requests`` 的超时是 (连接, 读取) 两段,这里统一用 ``BOT_LLM_TIMEOUT``。

关联文档:
    - 设计与决策:docs/superpowers/specs/2026-12-03-emotion-bot-design.md(§0.1、§5.5、§8.7)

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
"""

import logging
import time
from typing import NamedTuple

import requests
from django.conf import settings

from config import metrics

from .crypto import BotSecretError, decrypt_secret

logger = logging.getLogger(__name__)


class LlmError(Exception):
    """模型调用相关错误的基类。"""


class LlmUnavailable(LlmError):
    """模型当前不可用(超时、连接失败、5xx、限流)。"""


class ChatResult(NamedTuple):
    """一次补全的结果。

    Attributes:
        text: 模型返回的正文。
        prompt_tokens: 输入 token 数(供应商没给时为 0)。
        completion_tokens: 输出 token 数(供应商没给时为 0)。
        model: 实际使用的模型 id。
        latency_ms: 本次调用耗时(毫秒)。
    """

    text: str
    prompt_tokens: int
    completion_tokens: int
    model: str
    latency_ms: int


def _base_url(config) -> str:
    """取去掉末尾斜杠的 base_url。"""
    return str(config.chat_base_url or "").rstrip("/")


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
    """
    base = _base_url(config)
    if not base:
        return False
    try:
        headers = _headers(config)
    except BotSecretError:
        logger.warning("探针跳过:模型密钥无法解密 config=%s", config.pk)
        return False
    try:
        resp = requests.get(f"{base}/models", headers=headers, timeout=_timeout(timeout))
    except requests.RequestException as exc:
        logger.warning("探针失败(网络) config=%s err=%s", config.pk, type(exc).__name__)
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
                  attempts: int = 2) -> ChatResult:
    """调一次对话补全。

    参数说明:
        config: ``BotModelConfig`` 实例(提供 base_url / model / 密钥 / 默认参数)。
        messages: OpenAI 兼容的消息数组,如 ``[{"role": "system", "content": "..."}]``。
        temperature: 采样温度;缺省用配置里的值(抽取类调用固定传 0.2)。
        max_tokens: 输出上限;缺省用配置里的值。
        timeout: 单次请求超时(秒);缺省用 ``BOT_LLM_TIMEOUT``。
        attempts: 最多尝试次数(含首次),默认 2。

    返回参数:
        ``ChatResult``;失败抛 ``LlmUnavailable``(超时/网络/5xx/限流)或
        ``BotSecretError``(密钥解不开)。

    使用示例:
        ``result = chat_complete(config, messages, temperature=0.2)``

    备注信息:
        重试只针对「可能自己好起来」的失败(超时、连接错误、5xx、429);
        其余 4xx 直接抛,避免把配置错误重试两次。
        每次调用都记 ``bot_llm_seconds`` 与 ``bot_tokens_total``。
    """
    base = _base_url(config)
    if not base:
        raise LlmUnavailable("模型 base_url 未配置")
    payload = {
        "model": config.chat_model,
        "messages": messages,
        "temperature": config.temperature if temperature is None else temperature,
        "max_tokens": config.max_output_tokens if max_tokens is None else max_tokens,
        "stream": False,
    }
    headers = _headers(config)
    url = f"{base}/chat/completions"
    last_error = "未知错误"
    for attempt in range(1, max(1, attempts) + 1):
        started = time.monotonic()
        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=_timeout(timeout))
        except requests.RequestException as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            logger.warning("模型调用失败(网络) model=%s attempt=%s", config.chat_model, attempt)
            continue
        elapsed = time.monotonic() - started
        metrics.BOT_LLM_SECONDS.labels(model=config.chat_model or "unknown").observe(elapsed)
        if resp.status_code == 200:
            return _parse_response(resp, config, int(elapsed * 1000))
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
        ``ChatResult``。

    使用示例:
        ``return _parse_response(resp, config, 320)``(见 ``chat_complete``)

    备注信息:
        只取第一条 ``choices[0].message.content``;供应商返回 ``reasoning_content``
        之类字段时忽略 —— 我们要的是给用户看的那句话。
    """
    try:
        data = resp.json()
        message = data["choices"][0]["message"]
        text = str(message.get("content") or "")
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise LlmUnavailable(f"响应结构异常:{type(exc).__name__}") from exc
    usage = data.get("usage") or {}
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or 0)
    metrics.BOT_TOKENS.labels(kind="prompt").inc(prompt_tokens)
    metrics.BOT_TOKENS.labels(kind="completion").inc(completion_tokens)
    return ChatResult(text=text, prompt_tokens=prompt_tokens,
                      completion_tokens=completion_tokens,
                      model=str(data.get("model") or config.chat_model), latency_ms=latency_ms)
