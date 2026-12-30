"""OPS 端系统监控与运行日志的只读数据访问层。

设计要点:
    1. 只访问本机回环上的观测服务:Prometheus 默认 ``http://127.0.0.1:13090``
       (4C8G 监控隧道反向转发到 4C8G:9090),Loki 默认 ``http://127.0.0.1:13100``
       (同一隧道反向转发到 4C8G:3100)。浏览器不直连任何监控端口。
    2. 仅用标准库 urllib,并显式禁用代理(``ProxyHandler({})``):生产环境可能设置了
       出站 ``HTTP_PROXY``,本机回环请求不能被交给代理。
    3. 所有请求使用短超时;观测服务不可用时返回降级上下文,由模板显示提示,不让
       OPS 页面返回 500。
    4. LogQL 只由固定模板拼装:用户输入先经白名单校验,再经 JSON 字符串转义后进入
       查询,不允许用户直接提交表达式。

注意事项:
    本模块只读、不写数据库、不发 Celery 任务;访问控制由 ``ops/views.py`` 的
    ``@staff_required`` 负责。指标与日志口径见 docs/ops/observability.md。
"""

import http.client
import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

from django.conf import settings
from django.utils import timezone

from . import charts

DEFAULT_RANGE = "6h"
RANGE_CHOICES = (
    ("1h", "近 1 小时", 3600, 30),
    ("6h", "近 6 小时", 21600, 60),
    ("24h", "近 24 小时", 86400, 300),
    ("7d", "近 7 天", 604800, 1800),
)
DEFAULT_LOG_RANGE = "1h"
LOG_RANGE_CHOICES = (
    ("15m", "近 15 分钟", 900),
    ("1h", "近 1 小时", 3600),
    ("6h", "近 6 小时", 21600),
    ("24h", "近 24 小时", 86400),
    ("7d", "近 7 天", 604800),
)
LOG_SOURCES = (
    ("app", "Django 应用日志"),
    ("celery", "Celery 错误"),
    ("nginx", "Nginx 错误"),
)
LOG_LEVELS = (("", "全部"), ("ERROR", "ERROR / CRITICAL"), ("WARNING", "WARNING"),
              ("INFO", "INFO"))
LOG_STATUSES = (("", "全部"), ("5xx", "5xx"), ("4xx", "4xx"), ("3xx", "3xx"),
                ("2xx", "2xx"))
LOG_DURATIONS = (("", "全部"), ("500", "> 500ms"), ("1000", "> 1s"),
                 ("2000", "> 2s"))
LOG_LIMIT = 200
_ROUTING_P99_LIMIT = 8
_READY_TIMEOUT = 1.5

_SOURCE_SELECTORS = {
    "app": '{job="chatapp", source="app"}',
    "celery": '{job="chatapp-celery"}',
    "nginx": '{job="chatapp-nginx"}',
}
_LOG_RANGE_MAP = {key: (label, seconds) for key, label, seconds in LOG_RANGE_CHOICES}
# 显式禁用代理:生产机的 HTTP_PROXY 不能吃掉 127.0.0.1 的回环观测请求。
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class MonitoringUnavailable(Exception):
    """本机回环上的监控服务暂时不可用(超时、连接失败或返回异常)。"""


class LogFilterError(ValueError):
    """用户提交的日志筛选参数不合法。"""


def _service_base(setting_name, default):
    """读取设置里的观测服务根地址。

    参数说明:
        setting_name: settings 中的配置名。
        default: 设置为空或缺失时的默认地址。

    返回参数:
        去掉末尾斜杠的服务根地址。

    使用示例:
        ``base = _service_base("OPS_MONITORING_LOKI_URL", "http://127.0.0.1:13100")``
    """
    return str(getattr(settings, setting_name, default) or default).rstrip("/")


def _request_timeout():
    """返回单次观测服务请求的超时秒数。

    返回参数:
        float 超时秒数(设置 ``OPS_MONITORING_TIMEOUT`` 可覆盖,默认 3 秒)。

    使用示例:
        ``timeout = _request_timeout()``(见本模块 ``_fetch``)
    """
    return float(getattr(settings, "OPS_MONITORING_TIMEOUT", 3.0))


def _fetch(url, params=None, timeout=None):
    """GET 一个监控接口并返回响应字节。

    参数说明:
        url: 完整 http URL。
        params: 追加的查询参数字典;``None`` 表示不加查询串。
        timeout: 超时秒数;省略时用 ``_request_timeout()``。

    返回参数:
        bytes 响应体。

    异常:
        MonitoringUnavailable:连接失败、超时或 HTTP 错误。

    使用示例:
        ``raw = _fetch(base + "/-/ready", timeout=1.5)``
    """
    target = url
    if params:
        target = f"{url}?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(target, headers={"Accept": "application/json"})
    try:
        with _OPENER.open(request, timeout=timeout if timeout is not None else _request_timeout()) as response:
            return response.read()
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError, ValueError) as exc:
        raise MonitoringUnavailable(str(exc)) from exc


def _fetch_json(url, params=None, timeout=None):
    """GET 一个监控 JSON 接口并解码为字典。

    参数说明:
        url: 完整 http URL。
        params: 追加的查询参数字典。
        timeout: 超时秒数。

    返回参数:
        解码后的 dict。

    异常:
        MonitoringUnavailable:请求失败或响应不是 JSON。

    使用示例:
        ``data = _fetch_json(base + "/api/v1/query", {"query": expr})``
    """
    raw = _fetch(url, params=params, timeout=timeout)
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise MonitoringUnavailable(f"invalid json: {exc}") from exc


def prometheus_ready():
    """探测 Prometheus 是否就绪(``/-/ready`` 返回 HTTP 200)。

    返回参数:
        bool:就绪为 True;连接失败、超时或非 200 为 False。

    使用示例:
        ``if not prometheus_ready(): ...``(见本模块 ``build_monitoring_context``)
    """
    try:
        _fetch(_service_base("OPS_MONITORING_PROMETHEUS_URL", "http://127.0.0.1:13090") + "/-/ready",
               timeout=_READY_TIMEOUT)
        return True
    except MonitoringUnavailable:
        return False


def loki_ready():
    """探测 Loki 是否就绪(``/ready`` 返回 HTTP 200)。

    返回参数:
        bool:就绪为 True;连接失败、超时或非 200 为 False。

    使用示例:
        ``if not loki_ready(): ...``(见本模块 ``build_logs_context``)
    """
    try:
        _fetch(_service_base("OPS_MONITORING_LOKI_URL", "http://127.0.0.1:13100") + "/ready",
               timeout=_READY_TIMEOUT)
        return True
    except MonitoringUnavailable:
        return False


def prometheus_instant(expr):
    """执行一次 Prometheus 即时查询并返回首个样本的数值。

    参数说明:
        expr: PromQL 表达式(只由本模块构造,不接收用户输入)。

    返回参数:
        float 或 None(无结果、NaN、Inf 均返回 None)。

    异常:
        MonitoringUnavailable:Prometheus 请求失败或返回非 success。

    使用示例:
        ``rate = prometheus_instant("sum(rate(http_requests_total[5m]))")``
    """
    base = _service_base("OPS_MONITORING_PROMETHEUS_URL", "http://127.0.0.1:13090")
    data = _fetch_json(base + "/api/v1/query", {"query": expr})
    if data.get("status") != "success":
        raise MonitoringUnavailable(str(data.get("error") or "prometheus query failed"))
    result = (data.get("data") or {}).get("result") or []
    if not result:
        return None
    try:
        value = float(result[0]["value"][1])
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    if math.isnan(value) or math.isinf(value):
        return None
    return value


def prometheus_range(expr, start, end, step):
    """执行一次 Prometheus 区间查询并返回原始 result 列表。

    参数说明:
        expr: PromQL 表达式。
        start: 起始 Unix 秒。
        end: 结束 Unix 秒。
        step: 采样步长(秒)。

    返回参数:
        list[dict]:Prometheus ``data.result`` 列表;无数据时为空列表。

    异常:
        MonitoringUnavailable:Prometheus 请求失败或返回非 success。

    使用示例:
        ``raw = prometheus_range(expr, start, end, 60)``
    """
    base = _service_base("OPS_MONITORING_PROMETHEUS_URL", "http://127.0.0.1:13090")
    data = _fetch_json(base + "/api/v1/query_range", {
        "query": expr,
        "start": f"{float(start):.3f}",
        "end": f"{float(end):.3f}",
        "step": str(int(step)),
    })
    if data.get("status") != "success":
        raise MonitoringUnavailable(str(data.get("error") or "prometheus query failed"))
    return (data.get("data") or {}).get("result") or []


def loki_query_range(query, start_ns, end_ns, limit=LOG_LIMIT):
    """执行 Loki 区间查询并返回按时间倒序的日志条目列表。

    参数说明:
        query: LogQL 查询串(只由 ``build_log_query`` 构造)。
        start_ns: 起始 Unix 纳秒。
        end_ns: 结束 Unix 纳秒。
        limit: 最多返回多少条。

    返回参数:
        list[dict]:每项含 ``ts_ns``(int)、``line``(str)、``labels``(dict),按时间倒序。

    异常:
        MonitoringUnavailable:Loki 请求失败或返回非 success。

    使用示例:
        ``entries = loki_query_range(query, start_ns, end_ns)``
    """
    base = _service_base("OPS_MONITORING_LOKI_URL", "http://127.0.0.1:13100")
    data = _fetch_json(base + "/loki/api/v1/query_range", {
        "query": query,
        "start": str(int(start_ns)),
        "end": str(int(end_ns)),
        "limit": str(int(limit)),
        "direction": "backward",
    })
    if data.get("status") != "success":
        raise MonitoringUnavailable(str(data.get("error") or "loki query failed"))
    entries = []
    for stream in (data.get("data") or {}).get("result") or []:
        labels = stream.get("stream") or {}
        for pair in stream.get("values") or []:
            try:
                ts_ns = int(pair[0])
                line = str(pair[1])
            except (IndexError, TypeError, ValueError):
                continue
            entries.append({"ts_ns": ts_ns, "line": line, "labels": labels})
    entries.sort(key=lambda item: item["ts_ns"], reverse=True)
    return entries[:int(limit)]


def loki_scalar(query, when_ns=None, timeout=None):
    """执行 Loki 即时查询并返回首个向量样本的数值。

    参数说明:
        query: LogQL 查询串。
        when_ns: 评估时刻(Unix 纳秒);省略时由 Loki 使用当前时间。
        timeout: 超时秒数。

    返回参数:
        float 或 None(无结果返回 None)。

    异常:
        MonitoringUnavailable:Loki 请求失败或返回非 success。

    使用示例:
        ``count = loki_scalar("sum(count_over_time({job=\\"chatapp\\"}[1h]))")``
    """
    base = _service_base("OPS_MONITORING_LOKI_URL", "http://127.0.0.1:13100")
    params = {"query": query}
    if when_ns is not None:
        params["time"] = str(int(when_ns))
    data = _fetch_json(base + "/loki/api/v1/query", params, timeout=timeout)
    if data.get("status") != "success":
        raise MonitoringUnavailable(str(data.get("error") or "loki query failed"))
    result = (data.get("data") or {}).get("result") or []
    if not result:
        return None
    try:
        value = float(result[0]["value"][1])
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    if math.isnan(value) or math.isinf(value):
        return None
    return value


def _dashboard_range(range_key):
    """把监控页的 range 参数归一化为时间范围四元组。

    参数说明:
        range_key: GET 中的 range 值(1h/6h/24h/7d)。

    返回参数:
        ``(key, label, seconds, step)``;非法值退回默认 6h。

    使用示例:
        ``key, label, seconds, step = _dashboard_range("1h")``
    """
    for item in RANGE_CHOICES:
        if item[0] == range_key:
            return item
    return RANGE_CHOICES[1]


def _log_range(range_key):
    """把日志页的 range 参数归一化为时间范围三元组。

    参数说明:
        range_key: GET 中的 range 值(15m/1h/6h/24h/7d)。

    返回参数:
        ``(key, label, seconds)``;非法值退回默认 1h。

    使用示例:
        ``key, label, seconds = _log_range("1h")``
    """
    for item in LOG_RANGE_CHOICES:
        if item[0] == range_key:
            return item
    return LOG_RANGE_CHOICES[1]


def _range_options(choices, selected):
    """把时间范围选项转成模板使用的字典列表。

    参数说明:
        choices: 时间范围常量元组。
        selected: 当前选中的 key。

    返回参数:
        ``[{"key", "label", "selected"}]`` 列表。

    使用示例:
        ``context["ranges"] = _range_options(RANGE_CHOICES, key)``
    """
    return [{"key": item[0], "label": item[1], "selected": item[0] == selected}
            for item in choices]


def _select_options(options, selected):
    """把 ``(value, label)`` 选项转成模板使用的字典列表。

    参数说明:
        options: ``(value, label)`` 元组序列。
        selected: 当前选中的 value。

    返回参数:
        ``[{"value", "label", "selected"}]`` 列表。

    使用示例:
        ``context["levels"] = _select_options(LOG_LEVELS, level)``
    """
    return [{"value": value, "label": label, "selected": value == selected}
            for value, label in options]


def _format_time(ts, span):
    """把 Unix 秒格式化成图表 x 轴标签。

    参数说明:
        ts: Unix 秒。
        span: 整个图表时间跨度(秒),用来决定是否显示日期。

    返回参数:
        标签字符串(6 小时内为 ``HH:MM``,更长为 ``MM-DD HH:MM``)。

    使用示例:
        ``labels = [_format_time(ts, span) for ts in timestamps]``
    """
    moment = datetime.fromtimestamp(ts, tz=timezone.get_current_timezone())
    if span <= 21600:
        return moment.strftime("%H:%M")
    return moment.strftime("%m-%d %H:%M")


def _fetch_series(queries, start, end, step):
    """按查询规格拉取多条曲线并整理成统一结构。

    参数说明:
        queries: 查询规格列表,每项含 ``expr``、可选 ``name`` 与 ``label_key``。
        start: 起始 Unix 秒。
        end: 结束 Unix 秒。
        step: 采样步长(秒)。

    返回参数:
        ``[{"name": 显示名, "points": {时间戳: 数值}}]``;单个查询失败时跳过该查询。

    使用示例:
        ``series = _fetch_series(spec["queries"], start, end, step)``
    """
    series = []
    for spec in queries:
        try:
            result = prometheus_range(spec["expr"], start, end, step)
        except MonitoringUnavailable:
            continue
        label_key = spec.get("label_key")
        for index, item in enumerate(result):
            metric = item.get("metric") or {}
            if label_key:
                suffix = metric.get(label_key)
                if suffix is None:
                    continue
                name = f"{spec['name']} {suffix}".strip() if spec.get("name") else str(suffix)
            else:
                name = spec.get("name") or spec["expr"]
                if index > 0:
                    name = f"{name} #{index + 1}"
            points = {}
            for pair in item.get("values") or []:
                try:
                    ts = int(float(pair[0]))
                    value = float(pair[1])
                except (IndexError, TypeError, ValueError):
                    continue
                if math.isnan(value) or math.isinf(value):
                    continue
                points[ts] = value
            if points:
                series.append({"name": name, "points": points})
    return series


def _chart_svg(series, aria_label, limit=None):
    """把整理后的曲线数据渲染成内联 SVG 折线图。

    参数说明:
        series: ``_fetch_series`` 返回的曲线列表。
        aria_label: 图表无障碍文案。
        limit: 最多保留多少条曲线(按峰值降序截断);``None`` 表示不截断。

    返回参数:
        SVG HTML 片段;无数据时返回空串。

    使用示例:
        ``svg = _chart_svg(series, "各路由 p99", _ROUTING_P99_LIMIT)``
    """
    if limit is not None and len(series) > limit:
        series = sorted(series, key=lambda item: max(item["points"].values(), default=0),
                        reverse=True)[:limit]
    if not series:
        return ""
    timestamps = sorted({ts for item in series for ts in item["points"]})
    if not timestamps:
        return ""
    span = max(timestamps[-1] - timestamps[0], 1)
    labels = [_format_time(ts, span) for ts in timestamps]
    chart_series = [
        {"name": item["name"], "values": [item["points"].get(ts) for ts in timestamps]}
        for item in series
    ]
    return charts.line_chart(labels, chart_series, aria_label)


def _stat_percent(value):
    """把 0–1 的比例格式化成百分比文本。

    参数说明:
        value: ratio 数值或 None。

    返回参数:
        ``"12.34%"`` 或 ``"—"``。
    """
    return "—" if value is None else f"{value * 100:.2f}%"


def _stat_ms(value):
    """把秒值格式化成毫秒文本。

    参数说明:
        value: 秒数或 None。

    返回参数:
        ``"123 ms"`` 或 ``"—"``。
    """
    return "—" if value is None else f"{value * 1000:.0f} ms"


def _stat_rate(value):
    """把请求速率格式化成两位小数文本。

    参数说明:
        value: req/s 数值或 None。

    返回参数:
        ``"12.50"`` 或 ``"—"``。
    """
    return "—" if value is None else f"{value:.2f}"


def _stat_count(value):
    """把计数值格式化成整数文本。

    参数说明:
        value: 数值或 None。

    返回参数:
        ``"3"`` 或 ``"—"``。
    """
    return "—" if value is None else f"{value:.0f}"


def _empty_stats():
    """返回 Prometheus 不可用时的占位统计卡。

    返回参数:
        四张统计卡的字典列表,数值均为 ``"—"``。

    使用示例:
        ``context["stats"] = _empty_stats()``
    """
    return [
        {"id": "rate", "label": "请求速率", "hint": "5 分钟平均 · req/s", "value": "—"},
        {"id": "ratio", "label": "5xx 比例", "hint": "5 分钟", "value": "—"},
        {"id": "p99", "label": "API p99", "hint": "5 分钟", "value": "—"},
        {"id": "inflight", "label": "在途请求", "hint": "当前", "value": "—"},
    ]


def _safe_instant(expr):
    """执行即时查询,失败时返回 None 供页面降级显示。

    参数说明:
        expr: PromQL 表达式。

    返回参数:
        float 或 None。

    使用示例:
        ``rate = _safe_instant("sum(rate(http_requests_total[5m]))")``
    """
    try:
        return prometheus_instant(expr)
    except MonitoringUnavailable:
        return None


def _build_monitoring_charts(start, end, step):
    """按 Grafana 概览看板口径组装 12 组内联 SVG 趋势图。

    参数说明:
        start: 起始 Unix 秒。
        end: 结束 Unix 秒。
        step: 采样步长(秒)。

    返回参数:
        ``[{"id", "title", "subtitle", "svg"}]`` 列表。

    使用示例:
        ``charts_out = _build_monitoring_charts(start, end, step)``
    """
    specs = [
        {"id": "route_p99", "title": "各路由 p99", "subtitle": "Top 8 · ms",
         "queries": [{
             "expr": "histogram_quantile(0.99, sum(rate(http_request_duration_seconds_bucket[5m])) by (le, route)) * 1000",
             "label_key": "route"}], "limit": _ROUTING_P99_LIMIT},
        {"id": "im_connections", "title": "IM 在线连接", "subtitle": "当前连接数",
         "queries": [{"expr": "im_connections", "name": "在线连接"}]},
        {"id": "im_sends", "title": "IM 消息发送", "subtitle": "条/秒",
         "queries": [{"expr": "sum by (result) (rate(im_sends_total[5m]))",
                      "name": "发送", "label_key": "result"}]},
        {"id": "im_deadlock", "title": "IM 死锁重试", "subtitle": "5 分钟增量",
         "queries": [{"expr": "increase(im_deadlock_retries_total[5m])", "name": "死锁重试"}]},
        {"id": "im_db_pool", "title": "IM DB 池等待", "subtitle": "秒",
         "queries": [{"expr": "im_db_pool_wait_seconds", "name": "池等待"}]},
        {"id": "host", "title": "主机 CPU / 内存 / 磁盘", "subtitle": "%",
         "queries": [
             {"expr": '100 - avg(rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100',
              "name": "CPU"},
             {"expr": "(1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes) * 100",
              "name": "内存"},
             {"expr": '(1 - node_filesystem_avail_bytes{mountpoint="/",fstype!~"tmpfs|overlay"} / node_filesystem_size_bytes{mountpoint="/",fstype!~"tmpfs|overlay"}) * 100',
              "name": "磁盘 /"},
         ]},
        {"id": "funnel", "title": "业务漏斗（登录 → 滑卡 → 配对）",
         "subtitle": "次/秒 · 10 分钟窗口",
         "queries": [
             {"expr": 'sum(rate(logins_total{result="success"}[10m]))', "name": "登录成功"},
             {"expr": 'sum(rate(logins_total{result="rejected"}[10m]))', "name": "登录被拒"},
             {"expr": "sum by (action) (rate(swipes_total[10m]))",
              "name": "滑卡", "label_key": "action"},
             {"expr": "sum(rate(matches_total[10m]))", "name": "配对"},
         ]},
        {"id": "celery_tasks", "title": "Celery 任务速率", "subtitle": "次/秒 · 5 分钟窗口",
         "queries": [
             {"expr": "sum(rate(celery_task_succeeded_total[5m]))", "name": "成功"},
             {"expr": "sum(rate(celery_task_failed_total[5m]))", "name": "失败"},
         ]},
        {"id": "celery_queue", "title": "Celery Worker / 队列积压", "subtitle": "个",
         "queries": [
             {"expr": "sum(celery_worker_up)", "name": "在线 worker"},
             {"expr": "sum by (queue_name) (celery_queue_length)",
              "name": "队列", "label_key": "queue_name"},
         ]},
        {"id": "cache_im", "title": "候选池缓存命中率 / Django→IM 失败率", "subtitle": "%",
         "queries": [
             {"expr": "(sum(rate(cache_hits_total[5m])) / clamp_min(sum(rate(cache_hits_total[5m])) + sum(rate(cache_misses_total[5m])), 0.001)) * 100",
              "name": "缓存命中率"},
             {"expr": '(sum(rate(im_calls_total{result="error"}[5m])) / clamp_min(sum(rate(im_calls_total[5m])), 0.001)) * 100',
              "name": "Django→IM 失败率"},
         ]},
        {"id": "connections", "title": "MySQL / Redis 连接数", "subtitle": "连接",
         "queries": [
             {"expr": "sum(mysql_global_status_threads_connected)", "name": "MySQL 连接"},
             {"expr": "sum(redis_connected_clients)", "name": "Redis 连接"},
         ]},
        {"id": "redis_memory", "title": "Redis 内存", "subtitle": "MB",
         "queries": [{"expr": "sum(redis_memory_used_bytes) / 1024 / 1024",
                      "name": "Redis 内存"}]},
    ]
    output = []
    for spec in specs:
        series = _fetch_series(spec["queries"], start, end, step)
        svg = _chart_svg(series, spec["title"], spec.get("limit"))
        output.append({
            "id": spec["id"],
            "title": spec["title"],
            "subtitle": spec.get("subtitle", ""),
            "svg": svg,
        })
    return output


def build_monitoring_context(range_key="6h", now=None):
    """组装 ``/ops/monitoring/`` 页面上下文。

    参数说明:
        range_key: GET 的 range 参数(1h/6h/24h/7d;非法值退回 6h)。
        now: 可注入的当前 Unix 秒(测试用);默认取 ``time.time()``。

    返回参数:
        dict:含 ``range_key`` / ``range_label`` / ``ranges`` / ``error`` /
        ``stats`` / ``charts``。

    使用示例:
        ``context = build_monitoring_context("24h")``

    备注信息:
        先探测 Prometheus 就绪;不可用时直接返回降级上下文(统计为 ``—``、无图),
        不再继续发 20 多个必然失败的查询。
    """
    key, label, seconds, step = _dashboard_range((range_key or "").strip())
    end = int(now if now is not None else time.time())
    start = end - seconds
    context = {
        "range_key": key,
        "range_label": label,
        "ranges": _range_options(RANGE_CHOICES, key),
        "error": "",
        "stats": _empty_stats(),
        "charts": [],
    }
    if not prometheus_ready():
        context["error"] = "监控数据暂不可用:连接不到 Prometheus(检查 2C2G 回环 13090 反向隧道)。"
        return context
    p99 = _safe_instant("histogram_quantile(0.99, sum(rate(http_request_duration_seconds_bucket[5m])) by (le))")
    context["stats"] = [
        {"id": "rate", "label": "请求速率", "hint": "5 分钟平均 · req/s",
         "value": _stat_rate(_safe_instant("sum(rate(http_requests_total[5m]))"))},
        {"id": "ratio", "label": "5xx 比例", "hint": "5 分钟",
         "value": _stat_percent(_safe_instant(
             '(sum(rate(http_requests_total{status=~"5.."}[5m])) or vector(0)) / clamp_min(sum(rate(http_requests_total[5m])), 0.001)'))},
        {"id": "p99", "label": "API p99", "hint": "5 分钟", "value": _stat_ms(p99)},
        {"id": "inflight", "label": "在途请求", "hint": "当前",
         "value": _stat_count(_safe_instant("max(http_inflight)"))},
    ]
    context["charts"] = _build_monitoring_charts(start, end, step)
    return context


def build_log_query(source, keyword="", level="", status="", min_duration="", request_id=""):
    """构造受控的 LogQL 查询串。

    参数说明:
        source: 日志来源:``app`` / ``celery`` / ``nginx``。
        keyword: 原文包含过滤(可选,最长 200 字符,经 JSON 转义)。
        level: app 日志级别筛选:``ERROR`` / ``WARNING`` / ``INFO``(可选)。
        status: HTTP 状态段筛选:``5xx`` / ``4xx`` / ``3xx`` / ``2xx``(可选)。
        min_duration: 慢请求阈值:``500`` / ``1000`` / ``2000`` 毫秒(可选)。
        request_id: 精确 request_id(可选,字母数字与 ``_.:-``,最长 80 字符)。

    返回参数:
        可直接发给 Loki 的 LogQL 查询串。

    异常:
        LogFilterError:来源或任一筛选值不合法。

    使用示例:
        ``query = build_log_query("app", level="ERROR", status="5xx")``

    备注信息:
        非 app 来源只应用 stream 选择器与关键词过滤,其余筛选参数被忽略。
    """
    if source not in _SOURCE_SELECTORS:
        raise LogFilterError("不支持的日志来源")
    keyword = (keyword or "").strip()
    if len(keyword) > 200:
        raise LogFilterError("关键词最长 200 个字符")
    parts = [_SOURCE_SELECTORS[source]]
    if keyword:
        parts.append("|= " + json.dumps(keyword, ensure_ascii=False))
    if source == "app":
        parts.append("| json")
        level = (level or "").strip()
        level_map = {
            "ERROR": '| level=~"ERROR|CRITICAL"',
            "WARNING": '| level="WARNING"',
            "INFO": '| level="INFO"',
        }
        if level:
            if level not in level_map:
                raise LogFilterError("不支持的日志级别")
            parts.append(level_map[level])
        status = (status or "").strip()
        status_map = {
            "5xx": '| status=~"5.."',
            "4xx": '| status=~"4.."',
            "3xx": '| status=~"3.."',
            "2xx": '| status=~"2.."',
        }
        if status:
            if status not in status_map:
                raise LogFilterError("不支持的 HTTP 状态筛选")
            parts.append(status_map[status])
        min_duration = (min_duration or "").strip()
        if min_duration:
            if min_duration not in {"500", "1000", "2000"}:
                raise LogFilterError("不支持的慢请求阈值")
            parts.append(f"| duration_ms > {min_duration}")
        request_id = (request_id or "").strip()
        if request_id:
            if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", request_id):
                raise LogFilterError(
                    "request_id 只允许字母、数字、下划线、点、冒号、连字符(最长 80 字符)")
            parts.append("| request_id=" + json.dumps(request_id))
    return " ".join(parts)


def _format_log_entry(entry, source):
    """把 Loki 原始日志条目转成模板展示字段。

    参数说明:
        entry: ``loki_query_range`` 返回的单条记录。
        source: 日志来源(app / celery / nginx)。

    返回参数:
        含 ``time`` / ``raw`` / ``is_json`` 等展示字段的字典。

    使用示例:
        ``row = _format_log_entry(entry, "app")``
    """
    stamp = datetime.fromtimestamp(
        entry["ts_ns"] / 1_000_000_000, tz=timezone.get_current_timezone()
    ).strftime("%Y-%m-%d %H:%M:%S")
    raw = entry.get("line") or ""
    result = {
        "time": stamp,
        "raw": raw,
        "is_json": False,
        "level": "",
        "level_class": "",
        "logger": "",
        "message": "",
        "request_id": "",
        "route": "",
        "status": "",
        "duration_ms": "",
        "exc": "",
    }
    if source != "app":
        return result
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return result
    if not isinstance(data, dict):
        return result
    level = str(data.get("level") or "")
    result.update({
        "is_json": True,
        "level": level,
        "level_class": level.lower(),
        "logger": str(data.get("logger") or ""),
        "message": str(data.get("message") or ""),
        "request_id": str(data.get("request_id") or ""),
        "route": str(data.get("route") or ""),
        "status": str(data.get("status")) if data.get("status") is not None else "",
        "duration_ms": str(data.get("duration_ms")) if data.get("duration_ms") is not None else "",
        "exc": str(data.get("exc") or "")[:4000],
    })
    return result


def _loki_count(expr, end_ns):
    """执行一次 Loki 计数查询并返回整数值。

    参数说明:
        expr: LogQL 计数查询串。
        end_ns: 评估时刻(Unix 纳秒)。

    返回参数:
        int(无匹配日志按 0);Loki 查询失败返回 None。

    使用示例:
        ``count = _loki_count("sum(count_over_time({job=\\"chatapp\\"}[1h]))", end_ns)``
    """
    try:
        value = loki_scalar(expr, when_ns=end_ns)
    except MonitoringUnavailable:
        return None
    if value is None:
        return 0
    return int(value)


def _empty_log_stats(source):
    """返回 Loki 不可用时的日志概览占位统计。

    参数说明:
        source: 日志来源。

    返回参数:
        统计卡字典列表,数值均为 ``"—"``。

    使用示例:
        ``context["stats"] = _empty_log_stats("app")``
    """
    if source == "app":
        specs = (("error", "错误日志"), ("5xx", "5xx 请求"), ("slow", "慢请求 >500ms"),
                 ("total", "日志总量"))
    else:
        specs = (("total", "日志总量"),)
    return [{"id": key, "label": label, "value": "—"} for key, label in specs]


def _build_log_stats(source, range_key, end_ns):
    """组装日志页顶部的时间窗口概览统计。

    参数说明:
        source: 日志来源。
        range_key: 时间范围 key(15m/1h/6h/24h/7d)。
        end_ns: 窗口结束时刻(Unix 纳秒)。

    返回参数:
        统计卡字典列表 ``[{"id", "label", "value"}]``。

    使用示例:
        ``stats = _build_log_stats("app", "1h", end_ns)``
    """
    if source == "app":
        selector = '{job="chatapp", source="app"}'
        specs = (
            ("error", "错误日志",
             f'sum(count_over_time({selector} | json | level=~"ERROR|CRITICAL" [{range_key}]))'),
            ("5xx", "5xx 请求",
             f'sum(count_over_time({selector} | json | status=~"5.." [{range_key}]))'),
            ("slow", "慢请求 >500ms",
             f'sum(count_over_time({selector} | json | duration_ms > 500 [{range_key}]))'),
            ("total", "日志总量",
             f"sum(count_over_time({selector} [{range_key}]))"),
        )
    else:
        selector = _SOURCE_SELECTORS[source]
        specs = (("total", "日志总量", f"sum(count_over_time({selector} [{range_key}]))"),)
    stats = []
    for key, label, expr in specs:
        count = _loki_count(expr, end_ns)
        stats.append({"id": key, "label": label, "value": "—" if count is None else str(count)})
    return stats


def build_logs_context(params, now=None):
    """组装 ``/ops/run-logs/`` 页面上下文。

    参数说明:
        params: 类字典的 GET 参数(支持 ``.get``);支持 source/range/level/status/
            min_duration/request_id/keyword。
        now: 可注入的当前 Unix 秒(测试用);默认取 ``time.time()``。

    返回参数:
        dict:含筛选值、选项列表、``entries``、``stats``、``available`` 与 ``error``。

    使用示例:
        ``context = build_logs_context({"source": "app", "range": "1h"})``

    备注信息:
        筛选值不合法时记录错误信息并退回无筛选查询;Loki 不可用时返回降级上下文,
        页面保持 200。
    """
    source = (params.get("source") or "app").strip()
    if source not in _SOURCE_SELECTORS:
        source = "app"
    range_key = (params.get("range") or DEFAULT_LOG_RANGE).strip()
    if range_key not in _LOG_RANGE_MAP:
        range_key = DEFAULT_LOG_RANGE
    range_label, seconds = _LOG_RANGE_MAP[range_key]
    level = (params.get("level") or "").strip()
    status = (params.get("status") or "").strip()
    min_duration = (params.get("min_duration") or "").strip()
    request_id = (params.get("request_id") or "").strip()
    keyword = (params.get("keyword") or "").strip()
    error = ""
    try:
        query = build_log_query(source, keyword=keyword, level=level, status=status,
                                min_duration=min_duration, request_id=request_id)
    except LogFilterError as exc:
        error = f"{exc};已忽略筛选条件"
        level = status = min_duration = request_id = keyword = ""
        query = build_log_query(source)
    end_sec = int(now if now is not None else time.time())
    start_ns = (end_sec - seconds) * 1_000_000_000
    end_ns = end_sec * 1_000_000_000
    context = {
        "source": source,
        "range_key": range_key,
        "range_label": range_label,
        "ranges": _range_options(LOG_RANGE_CHOICES, range_key),
        "sources": _select_options(LOG_SOURCES, source),
        "levels": _select_options(LOG_LEVELS, level),
        "statuses": _select_options(LOG_STATUSES, status),
        "durations": _select_options(LOG_DURATIONS, min_duration),
        "level": level,
        "status": status,
        "min_duration": min_duration,
        "request_id": request_id,
        "keyword": keyword,
        "limit": LOG_LIMIT,
        "entries": [],
        "entry_count": 0,
        "stats": [],
        "available": True,
        "error": error,
    }
    try:
        if not loki_ready():
            raise MonitoringUnavailable("loki not ready")
        raw_entries = loki_query_range(query, start_ns, end_ns, limit=LOG_LIMIT)
        context["entries"] = [_format_log_entry(item, source) for item in raw_entries]
        context["entry_count"] = len(context["entries"])
        context["stats"] = _build_log_stats(source, range_key, end_ns)
    except MonitoringUnavailable:
        context["available"] = False
        context["error"] = (
            (error + "; " if error else "")
            + "日志服务暂不可用:连接不到 Loki(检查 2C2G 回环 13100 反向隧道)。"
        )
        context["entries"] = []
        context["entry_count"] = 0
        context["stats"] = _empty_log_stats(source)
    return context
