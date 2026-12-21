"""运营看板的内联 SVG 图表工具:纯函数、无数据库、无 IO。

设计要点:
    1. 图表只在服务端拼字符串:不引第三方 JS / CDN,不依赖前端框架,所有几何坐标、
       百分比与图例文案都在这里算好,模板只负责贴值(不做除法与数字格式化);
    2. 「没采到」不是 0:折线遇 ``None`` 断线,饼图跳过非正值,合计 ≤ 0 或全 ``None``
       返回空串,调用方据此不渲染图;
    3. 所有文本(标签、系列名、aria 文案)都经 ``django.utils.html.escape`` 转义,
       输出可直接经模板 ``|safe`` 拼进页面。

注意事项:
    本模块只收内存里的数字列表,不查库、不读文件;数据准备与口径在调用方
    (``ops/views.py``、``bot/ops_views.py``),这里不关心快照表与 bot 用量表。
"""

from math import cos, pi, sin

from django.utils.html import escape

#: 没显式给颜色时轮换用的配色,沿用 ops.css 的既有色值。
DEFAULT_COLORS = ("#2c7be5", "#1e9e57", "#e8890c", "#d93025", "#6b7280")

_CHART_WIDTH = 640
_CHART_HEIGHT = 200
_PAD_LEFT = 48
_PAD_RIGHT = 16
_PAD_TOP = 16
_PAD_BOTTOM = 30
_PIE_SIZE = 200
_PIE_RADIUS = 88


def _format_number(value) -> str:
    """把图表上的数字压成紧凑文本。

    参数说明:
        value: 要格式化的数值。

    返回参数:
        整数不带小数点;非整数保留一位小数。

    使用示例:
        ``_format_number(12.0) == "12"``

    备注信息:
        只用于轴标签与图例,不参与统计口径;空值不在这里兜,调用方先判掉。
    """
    rounded = round(float(value), 1)
    if rounded == int(rounded):
        return str(int(rounded))
    return f"{rounded:.1f}"


def _normalize_series(series) -> list:
    """把外部传入的系列列表整理成内部结构(补默认色、把非数值当空值)。

    参数说明:
        series: 系列列表,每项含 ``name`` / ``values`` / 可选 ``color``。

    返回参数:
        清洗后的列表;非数值项转成 ``None``(折线在该点断线)。

    使用示例:
        ``normalized = _normalize_series(series)``(见本模块 ``line_chart``)

    备注信息:
        ``bool`` 虽是 ``int`` 的子类,但不该被当成数值画进图里,这里一并转成 ``None``。
    """
    normalized = []
    for index, item in enumerate(series or []):
        values = []
        for value in item.get("values", []) or []:
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                values.append(float(value))
            else:
                values.append(None)
        normalized.append({
            "name": str(item.get("name", "")),
            "values": values,
            "color": str(item.get("color") or DEFAULT_COLORS[index % len(DEFAULT_COLORS)]),
        })
    return normalized


def _legend_html(items, css_class) -> str:
    """把 ``(文案, 颜色)`` 列表渲染成一行图例。

    参数说明:
        items: 图例条目列表,每项是 ``(文案, 颜色)`` 二元组。
        css_class: 图例容器的 CSS 类名。

    返回参数:
        图例 HTML 片段;``items`` 为空时返回空串。

    使用示例:
        ``_legend_html([("DAU", "#2c7be5")], "ops-chart-legend")``

    备注信息:
        文案与颜色都经 ``escape`` 转义,防止调用方传入的标签破坏 HTML 结构。
    """
    if not items:
        return ""
    entries = "".join(
        '<span class="ops-legend-item">'
        f'<span class="ops-swatch" style="background:{escape(str(color))}"></span>'
        f"{escape(str(text))}</span>"
        for text, color in items
    )
    return f'<div class="{escape(css_class)}">{entries}</div>'


def line_chart(labels, series, aria_label: str = "") -> str:
    """把一条或多条数值序列画成内联 SVG 折线图(带图例与 aria 说明)。

    参数说明:
        labels: x 轴标签列表(通常是日期字符串),与 ``values`` 下标一一对应。
        series: 序列列表,每项 ``{"name": 名称, "values": [数值或 None, ...], "color": 颜色}``;
            ``color`` 可省略,按默认配色轮换。
        aria_label: 图表的无障碍说明,写进 ``aria-label`` 与 ``<title>``。

    返回参数:
        内联 ``<svg>`` 片段(后跟一行 HTML 图例);没有数据或全为 ``None`` 时返回空串。
        线上带 ``class="ops-chart-svg"``、``role="img"`` 与 ``aria-label``。

    使用示例:
        ``line_chart(["2026-12-20"], [{"name": "DAU", "values": [12]}], "近 30 天日活趋势")``

    备注信息:
        ``None`` 会把折线拆成多段,不会当 0 连过去;单点画圆点;最大值为 0 时按 1 缩放,
        避免除零。x 轴只画首尾两个标签,y 轴只标最大值。
    """
    normalized = _normalize_series(series)
    if not normalized:
        return ""
    point_count = len(labels or [])
    for item in normalized:
        point_count = max(point_count, len(item["values"]))
    if point_count <= 0:
        return ""
    values = [value for item in normalized for value in item["values"] if value is not None]
    if not values:
        return ""
    max_value = max(values)
    scale_max = max_value if max_value > 0 else 1.0

    plot_width = _CHART_WIDTH - _PAD_LEFT - _PAD_RIGHT
    plot_height = _CHART_HEIGHT - _PAD_TOP - _PAD_BOTTOM

    def x_at(index):
        """第 ``index`` 个点的 x 坐标。"""
        if point_count == 1:
            return _PAD_LEFT + plot_width / 2
        return _PAD_LEFT + index * plot_width / (point_count - 1)

    def y_at(value):
        """数值 ``value`` 对应的 y 坐标。"""
        return _PAD_TOP + (1 - value / scale_max) * plot_height

    baseline = _PAD_TOP + plot_height
    parts = [
        f'<svg class="ops-chart-svg" role="img" aria-label="{escape(aria_label)}" '
        f'viewBox="0 0 {_CHART_WIDTH} {_CHART_HEIGHT}" xmlns="http://www.w3.org/2000/svg">',
        f"<title>{escape(aria_label)}</title>",
        f'<line x1="{_PAD_LEFT}" y1="{_PAD_TOP}" x2="{_PAD_LEFT}" y2="{baseline}" '
        f'stroke="#e8eaed" stroke-width="1"/>',
        f'<line x1="{_PAD_LEFT}" y1="{baseline}" x2="{_PAD_LEFT + plot_width}" '
        f'y2="{baseline}" stroke="#e8eaed" stroke-width="1"/>',
        f'<text x="{_PAD_LEFT - 6}" y="{_PAD_TOP + 4}" text-anchor="end" '
        f'font-size="11" fill="#6b7280">{escape(_format_number(scale_max))}</text>',
    ]
    for item in normalized:
        color = escape(item["color"])
        segments = []
        current = []
        for index, value in enumerate(item["values"]):
            if value is None:
                if current:
                    segments.append(current)
                    current = []
                continue
            current.append((x_at(index), y_at(value)))
        if current:
            segments.append(current)
        for segment in segments:
            if len(segment) == 1:
                x, y = segment[0]
                parts.append(
                    f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="{color}"/>'
                )
            else:
                coords = " ".join(f"{x:.1f},{y:.1f}" for x, y in segment)
                parts.append(
                    f'<polyline fill="none" stroke="{color}" stroke-width="2" '
                    f'stroke-linejoin="round" stroke-linecap="round" points="{coords}"/>'
                )
    if labels:
        parts.append(
            f'<text x="{x_at(0):.1f}" y="{_CHART_HEIGHT - 8}" text-anchor="start" '
            f'font-size="11" fill="#6b7280">{escape(str(labels[0]))}</text>'
        )
        if len(labels) > 1:
            parts.append(
                f'<text x="{x_at(len(labels) - 1):.1f}" y="{_CHART_HEIGHT - 8}" '
                f'text-anchor="end" font-size="11" '
                f'fill="#6b7280">{escape(str(labels[-1]))}</text>'
            )
    parts.append("</svg>")
    legend = _legend_html(
        [(item["name"], item["color"]) for item in normalized], "ops-chart-legend"
    )
    return "".join(parts) + legend


def pie_chart(slices, aria_label: str = "") -> str:
    """把若干分类占比画成内联 SVG 饼图,并附算好占比文案的图例。

    参数说明:
        slices: 切片列表,每项 ``{"label": 名称, "value": 数值, "color": 颜色}``;
            ``color`` 可省略,按默认配色轮换。
        aria_label: 图表的无障碍说明,写进 ``aria-label`` 与 ``<title>``。

    返回参数:
        包裹 ``<svg>`` 与图例的 HTML 片段;非正值切片被跳过,合计 ≤ 0 时返回空串。
        图例文案形如 ``喜欢 12（60.0%）``,模板直接输出。

    使用示例:
        ``pie_chart([{"label": "喜欢", "value": 12}, {"label": "跳过", "value": 8}], "滑卡选择")``

    备注信息:
        只剩一个切片时画整圆(不退化成空 path);图例里的数量与占比都在这里算好,
        模板不做除法。所有文本经 ``escape`` 转义。
    """
    positive = []
    for index, item in enumerate(slices or []):
        value = item.get("value")
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
            continue
        positive.append({
            "label": str(item.get("label", "")),
            "value": value,
            "color": str(item.get("color") or DEFAULT_COLORS[index % len(DEFAULT_COLORS)]),
        })
    total = sum(item["value"] for item in positive)
    if total <= 0:
        return ""

    center = _PIE_SIZE / 2
    parts = [
        f'<svg class="ops-chart-svg" role="img" aria-label="{escape(aria_label)}" '
        f'viewBox="0 0 {_PIE_SIZE} {_PIE_SIZE}" xmlns="http://www.w3.org/2000/svg">',
        f"<title>{escape(aria_label)}</title>",
    ]
    if len(positive) == 1:
        item = positive[0]
        parts.append(
            f'<circle cx="{center:.1f}" cy="{center:.1f}" r="{_PIE_RADIUS}" '
            f'fill="{escape(item["color"])}"/>'
        )
    else:
        start_angle = -pi / 2
        for item in positive:
            angle = item["value"] / total * 2 * pi
            end_angle = start_angle + angle
            x1 = center + _PIE_RADIUS * cos(start_angle)
            y1 = center + _PIE_RADIUS * sin(start_angle)
            x2 = center + _PIE_RADIUS * cos(end_angle)
            y2 = center + _PIE_RADIUS * sin(end_angle)
            large_arc = 1 if angle > pi else 0
            parts.append(
                f'<path d="M {center:.1f} {center:.1f} L {x1:.1f} {y1:.1f} '
                f'A {_PIE_RADIUS} {_PIE_RADIUS} 0 {large_arc} 1 {x2:.1f} {y2:.1f} Z" '
                f'fill="{escape(item["color"])}"/>'
            )
            start_angle = end_angle
    parts.append("</svg>")
    legend_items = "".join(
        "<li>"
        f'<span class="ops-swatch" style="background:{escape(item["color"])}"></span>'
        f'{escape(item["label"])} {escape(_format_number(item["value"]))}'
        f'（{item["value"] / total * 100:.1f}%）'
        "</li>"
        for item in positive
    )
    return (
        '<div class="ops-pie-wrap">'
        + "".join(parts)
        + f'<ul class="ops-pie-legend">{legend_items}</ul></div>'
    )
