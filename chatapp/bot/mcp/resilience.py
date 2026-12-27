"""Redis 共享的用户限流、服务并发租约、熔断器和仅公开数据缓存。"""

import json
import time
import uuid
from functools import lru_cache

import redis
from django.conf import settings

from ..agent.tools.gateway import _check_object
from ..agent.tools.registry import ToolError, result_text
from . import authorization, client

# 过期租约可回收；进入半开后只给一个探测者放行，迟到的普通请求不能重置已打开的熔断器。
_ENTER = """
local now = tonumber(redis.call('TIME')[1])
local until_ts = tonumber(redis.call('GET', KEYS[1]) or '0')
if until_ts > now then return 'mcp_open' end
redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', now)
if redis.call('ZCARD', KEYS[2]) >= tonumber(ARGV[2]) then return 'mcp_busy' end
if until_ts > 0 and not redis.call('SET', KEYS[3], ARGV[1], 'NX', 'EX', 10) then
    return 'mcp_open'
end
redis.call('ZADD', KEYS[2], now + 10, ARGV[1])
redis.call('EXPIRE', KEYS[2], 11)
return 'ok'
"""
_LEAVE = """
if redis.call('ZREM', KEYS[2], ARGV[1]) == 0 then return end
local probe = redis.call('GET', KEYS[3]) == ARGV[1]
if probe then redis.call('DEL', KEYS[3])
elseif redis.call('EXISTS', KEYS[1]) == 1 then return end
if ARGV[2] == 'ok' then
    redis.call('DEL', KEYS[1], KEYS[4])
elseif ARGV[2] == 'fail' then
    local n = redis.call('INCR', KEYS[4])
    redis.call('EXPIRE', KEYS[4], 600)
    if probe or n >= tonumber(ARGV[3]) then
        redis.call('SET', KEYS[1], tonumber(redis.call('TIME')[1]) + tonumber(ARGV[4]))
    end
end
"""
_RATE = """
local n = redis.call('INCR', KEYS[1])
if n == 1 then redis.call('EXPIRE', KEYS[1], 60) end
return n
"""


@lru_cache(maxsize=2)
def _pool(url):
    """按测试或运行库复用短超时连接；故障时关闭外呼。"""
    return redis.Redis.from_url(url, decode_responses=True, socket_timeout=0.2,
                                socket_connect_timeout=0.2, retry=redis.retry.Retry(
                                    redis.backoff.NoBackoff(), 0))


def _validated(spec, arguments, value):
    """远端与缓存均按本地封闭输出契约和原查询条件验收。"""
    from ..agent.prompts import estimate_tokens

    if (_check_object(spec.output_schema, value)
            or any(value.get(k) != v for k, v in arguments.items())):
        raise ToolError("invalid_output")
    if estimate_tokens(result_text(value)) > min(spec.max_result_tokens, settings.BOT_TOOL_RESULT_MAX_TOKENS):
        raise ToolError("result_too_large")
    return value


def _cached(db, key, spec, arguments):
    """返回通过二次校验的结果及其年龄，损坏或超期数据视为未命中。"""
    raw = db.get(key)
    if raw:
        try:
            stamp, value = json.loads(raw)
            age = time.time() - stamp
            if 0 <= age < spec.cache_ttl + spec.stale_seconds:
                return _validated(spec, arguments, value), stamp, age
        except (TypeError, ValueError, ToolError):
            pass
    return None, None, None


def _request(db, prefix, run, server, spec, arguments, deadline):
    """按服务隔离并发与故障；拒绝参数或撤权不累计服务失败。"""
    keys = [prefix + name for name in ("open", "active", "probe", "failures")]
    lease = uuid.uuid4().hex
    state = db.eval(_ENTER, 3, *keys[:3], lease, server.max_concurrency)
    if state != "ok":
        raise ToolError(state if state in {"mcp_busy", "mcp_open"} else "mcp_unavailable")
    outcome = "ignore"
    try:
        value = client.call(run, server, spec, arguments, deadline - time.monotonic())
        value = _validated(spec, arguments, value)
        outcome = "ok"
        return value
    except ToolError as exc:
        if exc.category in {client.DRIFT, client.CREDENTIAL, client.BLOCKED}:
            type(server).objects.filter(pk=server.pk, definition_hash=server.definition_hash,
                                        endpoint=server.endpoint).update(
                                            status="disabled", health=exc.category)
            from ..agent.tools.registry import ToolRegistry
            from ..models import BotToolRegistryState

            BotToolRegistryState.bump()
            ToolRegistry.reset_cache()
        elif exc.category not in {authorization.DENIED, "mcp_tool_error"}:
            outcome = "fail"
        raise
    finally:
        db.eval(_LEAVE, 4, *keys, lease, outcome, settings.BOT_MCP_FAILURE_THRESHOLD,
                settings.BOT_MCP_COOLDOWN_SECONDS)


def execute(run, spec, arguments, deadline):
    """远程只读执行入口。缓存、实际请求、结果使用都受同一审核状态约束。

    参数说明:
        run: 已原子认领的步骤。
        spec: 本地工具登记。
        arguments: 严格归一后的白名单参数。
        deadline: 单调时钟上的工具阶段截止时间。
    """
    started = time.monotonic()
    server = authorization.ensure_server_current(run)
    deadline = min(deadline, started + min(settings.BOT_MCP_TIMEOUT_SECONDS, server.timeout_ms / 1000, 5))
    db = _pool(settings.REDIS_URL)
    prefix = f"bot:mcp:{server.key}:"
    key = prefix + "public:" + authorization.digest(
        [server.definition_hash, spec.name, spec.version, arguments])
    cacheable = settings.BOT_MCP_CACHE_ENABLED and spec.cache_ttl and spec.data_scope.startswith("public_")
    try:
        if db.eval(_RATE, 1, f"bot:mcp:rate:{run.turn.binding.user_id}") > settings.BOT_MCP_USER_RATE:
            raise ToolError("mcp_rate")
        value, stamp, age = _cached(db, key, spec, arguments) if cacheable else (None, None, None)
        if value is not None and age < spec.cache_ttl:
            run.cache_hit = True
        else:
            try:
                authorization.ensure_server_current(run)
                # 留出读取授权与渲染缓存的时间，远端超时时仍遵守外层总预算。
                network_deadline = deadline - 0.1 if value is not None else deadline
                value = _request(db, prefix, run, server, spec, arguments, network_deadline)
            except ToolError as exc:
                if (value is None or not spec.render_cached
                        or exc.category not in {"mcp_busy", "mcp_open", client.TRANSIENT, "timeout"}):
                    raise
                run.cache_hit = True
                run.fallback_type = "stale_cache"
                run.error_category = exc.category
                run.cached_at = stamp
        authorization.ensure_server_current(run)
        if time.monotonic() >= deadline and not run.cache_hit:
            raise ToolError("timeout")
        if cacheable and not run.cache_hit:
            db.set(key, json.dumps([time.time(), value]), ex=spec.cache_ttl + spec.stale_seconds)
        return value
    except redis.RedisError as exc:
        raise ToolError("mcp_redis") from exc
