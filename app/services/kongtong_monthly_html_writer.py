"""Write Kongtong monthly report data into an existing HTML master with minimal edits."""

from __future__ import annotations

import hashlib
import json
import re
from calendar import monthrange
from datetime import date
from html import escape
from pathlib import Path
from typing import Any, Callable, Mapping


class KongtongMonthlyHtmlWriterError(ValueError):
    """The report data or HTML master cannot be written safely."""


_SECTION_IDS = (
    "call-data",
    "inbound-data",
    "outbound-data",
    "ai-service",
    "im-service",
    "intent",
    "observation",
    "uncovered",
)

_METRICS = {
    "inbound.total": ("inbound", "total_calls", "inbound_total_calls", "number", "通", "呼入总量"),
    "inbound.answerRate": (
        "inbound",
        "human_answer_rate",
        "inbound_human_answer_rate",
        "percent",
        "%",
        "人工接通率",
    ),
    "outbound.total": ("outbound", "total_calls", "outbound_total_calls", "number", "通", "呼出总量"),
    "outbound.successRate": (
        "outbound",
        "success_rate",
        "outbound_success_rate",
        "percent",
        "%",
        "呼出成功率",
    ),
    "ai.solveRate": (
        "ai",
        "self_service_resolution_rate",
        "ai_self_service_resolution_rate",
        "percent",
        "%",
        "AI自助解决率",
    ),
    "im.totalConversations": ("im", "total_sessions", "im_total_sessions", "number", "次", "IM会话总量"),
    "im.autoResolutionRate": (
        "im",
        "auto_resolution_rate",
        "im_auto_resolution_rate",
        "percent",
        "%",
        "会话自动解决率",
    ),
}

_DAILY_CHARTS = {
    "inbound-data": ("inbound", "human_answered_calls", "total_calls", "human_answer_rate"),
    "outbound-data": ("outbound", "successful_calls", "total_calls", "success_rate"),
    "ai-service": ("ai", "connected_sessions", "fully_resolved_sessions", "self_service_resolution_rate"),
    "im-service": ("im", "robot_sessions", "total_sessions", "auto_resolution_rate"),
}
_PLOT_LEFT = 72.0
_PLOT_RIGHT = 1545.0
_PLOT_TOP = 64.0
_PLOT_BOTTOM = 440.0
_PLOT_HEIGHT = _PLOT_BOTTOM - _PLOT_TOP
_SOURCE_SLOT_COUNT = 31

_BAR_PATTERN = r'<rect\b(?=[^>]*\brx="2")(?=[^>]*\bwidth="13\.3")[^>]*></rect>'
_CIRCLE_PATTERN = r'<circle\b[^>]*></circle>'
_DATE_LABEL_PATTERN = r'<text\b(?=[^>]*\bclass="[^"]*\bmonth-label\b[^"]*")[^>]*>[\s\S]*?</text>'
_VALUE_LABEL_PATTERN = r'<text\b(?=[^>]*\bclass="[^"]*\bmonth-value\b[^"]*")[^>]*>[\s\S]*?</text>'


def _canonical_slot_centers(count: int = _SOURCE_SLOT_COUNT) -> list[float]:
    step = (_PLOT_RIGHT - _PLOT_LEFT) / (count * 2)
    return [_PLOT_LEFT + step * (2 * index + 1) for index in range(count)]


def _rebuild_family(svg: str, nodes: list[re.Match[str]], tags: list[str]) -> str:
    """Replace one node family with ``tags``, keeping the family's position."""

    if not nodes:
        raise KongtongMonthlyHtmlWriterError("每日SVG缺少可重建的节点族。")
    for index in range(len(nodes) - 1, -1, -1):
        node = nodes[index]
        replacement = "".join(tags) if index == 0 else ""
        svg = svg[: node.start()] + replacement + svg[node.end() :]
    return svg


def _ensure_canonical_day_slots(svg: str) -> str:
    """Normalise a daily chart whose day slots are not the canonical 31 grid.

    The original PPTX-derived charts omit slots for days without data — the
    customer's 2026-08 IM chart has 28 slots because three August days had no IM
    record.  The rest of this writer (and its audit) is built on the canonical
    31-slot grid, so the missing slots are rebuilt here on exactly the same
    geometry grid, reusing each family's own node markup.  CSS, plot area, bar
    width, colours, legend and every non-slot node stay untouched, and a chart
    that already uses the canonical grid is returned byte-for-byte unchanged.
    """

    bar_nodes = list(re.finditer(_BAR_PATTERN, svg))
    circle_nodes = list(re.finditer(_CIRCLE_PATTERN, svg))
    date_nodes = list(re.finditer(_DATE_LABEL_PATTERN, svg))
    value_nodes = list(re.finditer(_VALUE_LABEL_PATTERN, svg))
    if (
        len(bar_nodes) == _SOURCE_SLOT_COUNT * 2
        and len(circle_nodes) == _SOURCE_SLOT_COUNT
        and len(date_nodes) == 16
        and len(value_nodes) == 16
    ):
        return svg
    if len(bar_nodes) % 2 or len(bar_nodes) // 2 != len(circle_nodes):
        raise KongtongMonthlyHtmlWriterError("每日SVG的柱状节点与折线点数量不一致。")
    if not bar_nodes or not circle_nodes:
        raise KongtongMonthlyHtmlWriterError("每日SVG缺少柱状或折线节点。")

    if not date_nodes or not value_nodes:
        raise KongtongMonthlyHtmlWriterError("每日SVG缺少隔日日期或比例标签槽位。")
    centers = _canonical_slot_centers()
    existing_centers = [_svg_float(node.group(0), "cx") for node in circle_nodes]
    offsets = (
        _svg_float(bar_nodes[0].group(0), "x") - existing_centers[0],
        _svg_float(bar_nodes[1].group(0), "x") - existing_centers[0],
    )
    bar_templates = (bar_nodes[-2].group(0), bar_nodes[-1].group(0))
    circle_template = circle_nodes[-1].group(0)
    date_template = date_nodes[-1].group(0)
    value_template = value_nodes[-1].group(0)

    # Bars: one pair per canonical day, document order (series 0, series 1).
    rebuilt_bars: list[str] = []
    for day in range(_SOURCE_SLOT_COUNT):
        for series in range(2):
            tag = _svg_attribute(
                bar_templates[series], "x", f"{centers[day] + offsets[series]:.1f}"
            )
            tag = _svg_attribute(tag, "height", "0.0")
            tag = _svg_attribute(tag, "y", f"{_PLOT_BOTTOM:.1f}")
            rebuilt_bars.append(tag)
    svg = _rebuild_family(svg, bar_nodes, rebuilt_bars)

    circle_nodes = list(re.finditer(_CIRCLE_PATTERN, svg))
    svg = _rebuild_family(
        svg,
        circle_nodes,
        [
            _svg_attribute(circle_template, "cx", f"{centers[day]:.1f}")
            for day in range(_SOURCE_SLOT_COUNT)
        ],
    )

    date_nodes = list(re.finditer(_DATE_LABEL_PATTERN, svg))
    svg = _rebuild_family(
        svg,
        date_nodes,
        [
            _svg_attribute(date_template, "x", f"{centers[(slot * 2) % _SOURCE_SLOT_COUNT]:.1f}")
            for slot in range(16)
        ],
    )

    value_nodes = list(re.finditer(_VALUE_LABEL_PATTERN, svg))
    return _rebuild_family(
        svg,
        value_nodes,
        [
            _svg_attribute(value_template, "x", f"{centers[(slot * 2) % _SOURCE_SLOT_COUNT]:.1f}")
            for slot in range(16)
        ],
    )


def _replace_once(text: str, pattern: str, replacement: str, *, label: str) -> str:
    result, count = re.subn(pattern, lambda _: replacement, text, count=1, flags=re.DOTALL)
    if count != 1:
        raise KongtongMonthlyHtmlWriterError(f"HTML母版无法稳定定位：{label}。")
    return result


def _section_pattern(section_id: str) -> str:
    return rf'<section\b(?=[^>]*\bid="{re.escape(section_id)}")[^>]*>[\s\S]*?</section>'


def _update_section(html: str, section_id: str, update: Callable[[str], str]) -> str:
    pattern = _section_pattern(section_id)
    matches = list(re.finditer(pattern, html))
    if len(matches) != 1:
        raise KongtongMonthlyHtmlWriterError(f"HTML母版无法稳定定位section：{section_id}。")
    match = matches[0]
    return html[: match.start()] + update(match.group(0)) + html[match.end() :]


def _number(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise KongtongMonthlyHtmlWriterError("report-data中的数量指标不是数字。")
    return f"{int(value):,}" if float(value).is_integer() else f"{value:,}"


def _rate(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise KongtongMonthlyHtmlWriterError("report-data中的比例指标不是数字。")
    return f"{float(value) * 100:.1f}%"


def _raw_metric(value: object, format_name: str) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise KongtongMonthlyHtmlWriterError("report-data中的环比指标不是数字。")
    if format_name == "percent":
        return round(float(value) * 100, 1)
    return int(value) if float(value).is_integer() else float(value)


def _validate_report_data(report_data: Mapping[str, Any]) -> None:
    if report_data.get("customer_id") != "kongtong" or report_data.get("report_type") != "monthly":
        raise KongtongMonthlyHtmlWriterError("HTML写入器仅支持崆峒胜境月报。")
    validation = report_data.get("validation")
    if not isinstance(validation, Mapping) or validation.get("status") != "valid":
        raise KongtongMonthlyHtmlWriterError("report-data尚未通过校验。")
    if not isinstance(report_data.get("previous_month"), Mapping):
        raise KongtongMonthlyHtmlWriterError("HTML母版写入需要上月正式报告数据。")


def _preserved_fragments(html: str, tag: str) -> list[str]:
    return re.findall(rf'<{tag}\b[^>]*>[\s\S]*?</{tag}>', html, flags=re.IGNORECASE)


def _structure_signature(html: str) -> dict[str, Any]:
    section_tags = re.findall(r'<section\b[^>]*>', html, flags=re.IGNORECASE)
    section_ids = [
        match.group(1)
        for tag in section_tags
        if (match := re.search(r'\bid="([^"]+)"', tag))
    ]
    metric_keys = re.findall(r'\bdata-metric-key="([^"]+)"', html)
    return {
        "styles": _preserved_fragments(html, "style"),
        "scripts": _preserved_fragments(html, "script"),
        "svgs": _preserved_fragments(html, "svg"),
        "section_tags": section_tags,
        "section_ids": section_ids,
        "metric_keys": metric_keys,
    }


def _assert_structure_preserved(before: str, after: str) -> None:
    original = _structure_signature(before)
    rendered = _structure_signature(after)
    for key, label in (
        ("styles", "CSS"),
        ("scripts", "JavaScript"),
        ("svgs", "SVG"),
        ("section_tags", "section结构"),
        ("section_ids", "section id"),
        ("metric_keys", "环比组件"),
    ):
        if original[key] != rendered[key]:
            raise KongtongMonthlyHtmlWriterError(f"写入保护校验失败：{label}发生了非预期变化。")
    if rendered["metric_keys"] != list(_METRICS):
        raise KongtongMonthlyHtmlWriterError("HTML母版的7个环比组件不完整或顺序异常。")


def _replace_bullets(html: str, section_id: str, items: list[str]) -> str:
    markup = '<ul class="pptx-bullets">' + "".join(f"<li>{item}</li>" for item in items) + "</ul>"
    return _update_section(
        html,
        section_id,
        lambda section: _replace_once(
            section,
            r'<ul\b[^>]*\bclass="[^"]*\bpptx-bullets\b[^"]*"[^>]*>[\s\S]*?</ul>',
            markup,
            label=f"#{section_id} .pptx-bullets",
        ),
    )


def _set_attribute(tag: str, name: str, value: object) -> str:
    pattern = rf'(\s{re.escape(name)}=)([\'\"])(.*?)(\2)'
    result, count = re.subn(pattern, lambda m: f'{m.group(1)}{m.group(2)}{value}{m.group(2)}', tag, count=1)
    if count != 1:
        raise KongtongMonthlyHtmlWriterError(f"环比组件缺少属性：{name}。")
    return result


def _svg_attribute(tag: str, name: str, value: object | None) -> str:
    opening_end = tag.find(">")
    if opening_end < 0:
        raise KongtongMonthlyHtmlWriterError("每日SVG节点格式错误。")
    opening, remainder = tag[: opening_end + 1], tag[opening_end + 1 :]
    pattern = rf'(\s{re.escape(name)}=)([\'\"])(.*?)(\2)'
    if value is None:
        return re.sub(pattern, "", opening, count=1) + remainder
    result, count = re.subn(
        pattern,
        lambda match: f'{match.group(1)}{match.group(2)}{value}{match.group(2)}',
        opening,
        count=1,
    )
    if count:
        return result + remainder
    close = "/>" if opening.endswith("/>") else ">"
    return opening[: -len(close)] + f' {name}="{value}"' + close + remainder


def _svg_float(tag: str, name: str) -> float:
    match = re.search(rf'\b{re.escape(name)}="([^"]+)"', tag)
    if not match:
        raise KongtongMonthlyHtmlWriterError(f"每日SVG节点缺少属性：{name}。")
    try:
        return float(match.group(1))
    except ValueError as exc:
        raise KongtongMonthlyHtmlWriterError(f"每日SVG属性{name}不是数字。") from exc


def _nice_axis_max(maximum: float) -> float:
    if maximum <= 0:
        return 5.0
    exponent = 10 ** (len(str(int(maximum))) - 1)
    normalized = maximum / exponent
    candidates = (1.0, 1.2, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0)
    chosen = next((candidate for candidate in candidates if normalized <= candidate), 10.0)
    return chosen * exponent


def _format_axis(value: float) -> str:
    return f"{int(round(value)):,}"


def _daily_rows(report_data: Mapping[str, Any], module: str) -> list[Mapping[str, Any]]:
    period_key = str(report_data.get("period_key") or "")
    try:
        year, month = (int(part) for part in period_key.split("-"))
        expected_days = monthrange(year, month)[1]
    except (TypeError, ValueError) as exc:
        raise KongtongMonthlyHtmlWriterError("report-data的period_key不是有效自然月。") from exc
    rows = report_data.get(module, {}).get("daily")
    if not isinstance(rows, list) or len(rows) != expected_days:
        raise KongtongMonthlyHtmlWriterError(f"report-data的{module}每日数据天数与目标月份不一致。")
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, Mapping):
            raise KongtongMonthlyHtmlWriterError(f"report-data的{module}每日数据格式错误。")
        expected_date = date(year, month, index).isoformat()
        if row.get("date") != expected_date:
            raise KongtongMonthlyHtmlWriterError(f"report-data的{module}每日日期不连续或顺序错误。")
    return rows


def _daily_values(
    rows: list[Mapping[str, Any]], first_field: str, second_field: str, rate_field: str
) -> tuple[list[float], list[float], list[float | None]]:
    first: list[float] = []
    second: list[float] = []
    rates: list[float | None] = []
    for row in rows:
        values: list[float] = []
        for field in (first_field, second_field):
            value = row.get(field)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                raise KongtongMonthlyHtmlWriterError(f"每日SVG数量字段{field}必须为非负数字。")
            values.append(float(value))
        rate = row.get(rate_field)
        if rate is not None and (
            isinstance(rate, bool) or not isinstance(rate, (int, float)) or not 0 <= float(rate) <= 1
        ):
            raise KongtongMonthlyHtmlWriterError(f"每日SVG比例字段{rate_field}必须为0至1或null。")
        first.append(values[0])
        second.append(values[1])
        rates.append(None if rate is None else float(rate))
    return first, second, rates


def _replace_tag_text(tag: str, value: str) -> str:
    return re.sub(r'(?<=>)[\s\S]*?(?=</[^>]+>$)', lambda _: value, tag, count=1)


def _line_segments(rates: list[float | None], centers: list[float]) -> list[list[tuple[float, float]]]:
    segments: list[list[tuple[float, float]]] = []
    current: list[tuple[float, float]] = []
    for index, rate in enumerate(rates):
        if rate is None:
            if current:
                segments.append(current)
                current = []
            continue
        current.append((centers[index], _PLOT_BOTTOM - rate * _PLOT_HEIGHT))
    if current:
        segments.append(current)
    return segments


def _update_daily_svg_fragment(
    svg: str,
    rows: list[Mapping[str, Any]],
    first_field: str,
    second_field: str,
    rate_field: str,
) -> tuple[str, dict[str, Any]]:
    opening = re.match(r'<svg\b[^>]*>', svg)
    if not opening or not re.search(r'\bviewbox="0 0 1581 510"', opening.group(0), flags=re.IGNORECASE):
        raise KongtongMonthlyHtmlWriterError("每日SVG的viewBox不是受支持的1581×510结构。")
    first, second, rates = _daily_values(rows, first_field, second_field, rate_field)
    axis_max = _nice_axis_max(max(first + second, default=0.0))

    axis_pattern = r'<text\b(?=[^>]*\bclass="pptx-axis")[^>]*>[\s\S]*?</text>'
    axis_nodes = list(re.finditer(axis_pattern, svg))
    if len(axis_nodes) != 6:
        raise KongtongMonthlyHtmlWriterError("每日SVG左侧数量轴必须包含6个刻度。")
    replacements = [
        _replace_tag_text(match.group(0), _format_axis(axis_max * (5 - index) / 5))
        for index, match in enumerate(axis_nodes)
    ]
    for match, replacement in reversed(list(zip(axis_nodes, replacements))):
        svg = svg[: match.start()] + replacement + svg[match.end() :]

    # Charts authored without the canonical 31 day slots (because the source
    # month had days without data) are rebuilt onto the canonical grid first.
    svg = _ensure_canonical_day_slots(svg)
    bar_nodes = list(re.finditer(_BAR_PATTERN, svg))
    if len(bar_nodes) != _SOURCE_SLOT_COUNT * 2:
        raise KongtongMonthlyHtmlWriterError("每日SVG必须包含31组双柱节点。")
    bar_replacements: list[str] = []
    for index, match in enumerate(bar_nodes):
        day_index, series_index = divmod(index, 2)
        active = day_index < len(rows)
        value = (first if series_index == 0 else second)[day_index] if active else 0.0
        height = value / axis_max * _PLOT_HEIGHT if axis_max else 0.0
        tag = _svg_attribute(match.group(0), "height", f"{height:.1f}")
        tag = _svg_attribute(tag, "y", f"{_PLOT_BOTTOM - height:.1f}")
        tag = _svg_attribute(tag, "visibility", None if active else "hidden")
        bar_replacements.append(tag)
    for match, replacement in reversed(list(zip(bar_nodes, bar_replacements))):
        svg = svg[: match.start()] + replacement + svg[match.end() :]

    circle_nodes = list(re.finditer(_CIRCLE_PATTERN, svg))
    if len(circle_nodes) != _SOURCE_SLOT_COUNT:
        raise KongtongMonthlyHtmlWriterError("每日SVG必须包含31个折线点。")
    centers = [_svg_float(match.group(0), "cx") for match in circle_nodes]
    circle_replacements: list[str] = []
    for index, match in enumerate(circle_nodes):
        rate = rates[index] if index < len(rates) else None
        tag = match.group(0)
        if rate is None:
            tag = _svg_attribute(tag, "visibility", "hidden")
        else:
            tag = _svg_attribute(tag, "cy", f"{_PLOT_BOTTOM - rate * _PLOT_HEIGHT:.1f}")
            tag = _svg_attribute(tag, "visibility", None)
        circle_replacements.append(tag)
    for match, replacement in reversed(list(zip(circle_nodes, circle_replacements))):
        svg = svg[: match.start()] + replacement + svg[match.end() :]

    polyline_pattern = r'<polyline\b[^>]*>[\s\S]*?</polyline>'
    polylines = list(re.finditer(polyline_pattern, svg))
    if len(polylines) != 1:
        raise KongtongMonthlyHtmlWriterError("每日SVG必须包含一条原始比率折线。")
    source_polyline = polylines[0].group(0)
    segments = _line_segments(rates, centers)
    rendered_segments: list[str] = []
    for segment in segments:
        points = " ".join(f"{x:.1f},{y:.1f}" for x, y in segment)
        rendered_segments.append(_svg_attribute(_svg_attribute(source_polyline, "points", points), "visibility", None))
    if not rendered_segments:
        rendered_segments.append(_svg_attribute(_svg_attribute(source_polyline, "points", ""), "visibility", "hidden"))
    svg = svg[: polylines[0].start()] + "".join(rendered_segments) + svg[polylines[0].end() :]

    date_nodes = list(re.finditer(_DATE_LABEL_PATTERN, svg))
    if len(date_nodes) != 16:
        raise KongtongMonthlyHtmlWriterError("每日SVG必须包含16个隔日日期标签槽位。")
    month = int(str(rows[0]["date"])[5:7])
    date_replacements: list[str] = []
    for slot, match in enumerate(date_nodes):
        day = slot * 2 + 1
        active = day <= len(rows)
        tag = _replace_tag_text(match.group(0), f"{month}/{day}" if active else "")
        tag = _svg_attribute(tag, "visibility", None if active else "hidden")
        date_replacements.append(tag)
    for match, replacement in reversed(list(zip(date_nodes, date_replacements))):
        svg = svg[: match.start()] + replacement + svg[match.end() :]

    label_nodes = list(re.finditer(_VALUE_LABEL_PATTERN, svg))
    label_replacements: list[str] = []
    for match in label_nodes:
        x = _svg_float(match.group(0), "x")
        day_index = min(range(_SOURCE_SLOT_COUNT), key=lambda index: abs(centers[index] - x))
        rate = rates[day_index] if day_index < len(rates) else None
        tag = match.group(0)
        if rate is None:
            tag = _replace_tag_text(tag, "")
            tag = _svg_attribute(tag, "visibility", "hidden")
        else:
            y = _PLOT_BOTTOM - rate * _PLOT_HEIGHT
            label_y = 76.0 if y <= 73.0 else y - 9.0
            tag = _svg_attribute(tag, "y", f"{label_y:.1f}")
            tag = _replace_tag_text(tag, f"{rate * 100:.1f}%")
            tag = _svg_attribute(tag, "visibility", None)
        label_replacements.append(tag)
    for match, replacement in reversed(list(zip(label_nodes, label_replacements))):
        svg = svg[: match.start()] + replacement + svg[match.end() :]

    return svg, {
        "day_count": len(rows),
        "left_axis_max": int(axis_max) if axis_max.is_integer() else axis_max,
        "left_axis_tick_count": 6,
        "rate_axis_min": 0,
        "rate_axis_max": 1,
        "right_axis_labels_present": False,
        "line_segment_count": len(segments),
        "null_rate_count": sum(value is None for value in rates),
    }


def _update_daily_chart_section(
    html: str,
    section_id: str,
    report_data: Mapping[str, Any],
) -> tuple[str, dict[str, Any]]:
    module, first_field, second_field, rate_field = _DAILY_CHARTS[section_id]
    rows = _daily_rows(report_data, module)
    audit: dict[str, Any] = {}

    def update(section: str) -> str:
        nonlocal audit
        pattern = r'<svg\b(?=[^>]*\bclass="[^"]*\bwide-chart\b[^"]*")[^>]*>[\s\S]*?</svg>'
        matches = list(re.finditer(pattern, section))
        if len(matches) != 1:
            raise KongtongMonthlyHtmlWriterError(f"HTML母版无法稳定定位每日SVG：#{section_id} svg.wide-chart。")
        match = matches[0]
        rendered, audit = _update_daily_svg_fragment(
            match.group(0), rows, first_field, second_field, rate_field
        )
        return section[: match.start()] + rendered + section[match.end() :]

    return _update_section(html, section_id, update), audit


def _mask_daily_svgs(html: str) -> str:
    masked = html
    for section_id in _DAILY_CHARTS:
        def update(section: str, current_id: str = section_id) -> str:
            return _replace_once(
                section,
                r'<svg\b(?=[^>]*\bclass="[^"]*\bwide-chart\b[^"]*")[^>]*>[\s\S]*?</svg>',
                f"<svg-daily-placeholder data-section=\"{current_id}\"></svg-daily-placeholder>",
                label=f"#{current_id} svg.wide-chart",
            )

        masked = _update_section(masked, section_id, update)
    return masked


def _render_daily_svgs(
    base_html: str, report_data: Mapping[str, Any]
) -> tuple[str, dict[str, dict[str, Any]]]:
    html = base_html
    audit: dict[str, dict[str, Any]] = {}
    for section_id in _DAILY_CHARTS:
        html, audit[section_id] = _update_daily_chart_section(html, section_id, report_data)
    if _mask_daily_svgs(base_html) != _mask_daily_svgs(html):
        raise KongtongMonthlyHtmlWriterError("每日SVG写入影响了SVG以外的已验证HTML内容。")
    before_openings = re.findall(
        r'<svg\b(?=[^>]*\bclass="[^"]*\bwide-chart\b[^"]*")[^>]*>', base_html
    )
    after_openings = re.findall(
        r'<svg\b(?=[^>]*\bclass="[^"]*\bwide-chart\b[^"]*")[^>]*>', html
    )
    if before_openings != after_openings:
        raise KongtongMonthlyHtmlWriterError("每日SVG的viewBox或外层属性发生了变化。")
    return html, audit


def _update_metric_components(html: str, report_data: Mapping[str, Any]) -> str:
    previous = report_data["previous_month"]
    previous_metrics = previous.get("metrics")
    if not isinstance(previous_metrics, Mapping):
        raise KongtongMonthlyHtmlWriterError("report-data缺少上月环比指标。")
    previous_label = str(previous.get("month_label") or "")
    current_label = str(report_data["period"]["month_label"])
    previous_short = re.sub(r"^\d{4}年", "", previous_label)
    current_short = re.sub(r"^\d{4}年", "", current_label)
    months_json = json.dumps([previous_short, current_short], ensure_ascii=False, separators=(",", ":"))

    for metric_key, (module, field, previous_field, format_name, unit, title) in _METRICS.items():
        pattern = rf'<div\b(?=[^>]*\bdata-metric-key="{re.escape(metric_key)}")[^>]*></div>'
        matches = list(re.finditer(pattern, html))
        if len(matches) != 1:
            raise KongtongMonthlyHtmlWriterError(f"HTML母版无法稳定定位环比组件：{metric_key}。")
        monthly = report_data.get(module, {}).get("monthly", {})
        if field not in monthly or previous_field not in previous_metrics:
            raise KongtongMonthlyHtmlWriterError(f"report-data缺少环比指标：{metric_key}。")
        old_value = _raw_metric(previous_metrics[previous_field], format_name)
        current_value = _raw_metric(monthly[field], format_name)
        values_json = json.dumps([old_value, current_value], ensure_ascii=False, separators=(",", ":"))
        scale_max = 100 if format_name == "percent" else max(float(old_value), float(current_value))
        scale_text = str(int(scale_max)) if float(scale_max).is_integer() else str(scale_max)
        tag = matches[0].group(0)
        for attr_name, attr_value in (
            ("aria-label", f"{title}{previous_label}与{current_label}数据"),
            # The master renders every comparison as a relative change
            # percentage (single "%"); keep that mode for rates and counts alike.
            ("data-change-mode", "relative"),
            ("data-months", months_json),
            ("data-values", values_json),
            ("data-scale-max", scale_text),
            ("data-unit", unit),
        ):
            tag = _set_attribute(tag, attr_name, attr_value)
        html = html[: matches[0].start()] + tag + html[matches[0].end() :]
    return html


def _rank_change(rank: int, name: str, previous_ranks: Mapping[str, Any]) -> str:
    previous = previous_ranks.get(name)
    if previous is None:
        return '<span class="rank-new">新增</span>'
    try:
        difference = int(previous) - rank
    except (TypeError, ValueError) as exc:
        raise KongtongMonthlyHtmlWriterError("上月热门意图排名不是整数。") from exc
    if difference > 0:
        return f'<span class="rank-up">↑{difference}</span>'
    if difference < 0:
        return f'<span class="rank-down">↓{abs(difference)}</span>'
    return '<span class="rank-flat">不变</span>'


def _intent_rows(items: list[Mapping[str, Any]], previous_ranks: Mapping[str, Any], *, changes: bool) -> str:
    rows: list[str] = []
    for fallback_rank, item in enumerate(items, start=1):
        rank = int(item.get("rank", fallback_rank))
        name = escape(str(item.get("intentName") or ""))
        if not name:
            raise KongtongMonthlyHtmlWriterError("热门意图名称不能为空。")
        hits = item.get("hitCount")
        share = item.get("share")
        if isinstance(hits, bool) or not isinstance(hits, (int, float)):
            raise KongtongMonthlyHtmlWriterError("热门意图命中次数不是数字。")
        if isinstance(share, bool) or not isinstance(share, (int, float)):
            raise KongtongMonthlyHtmlWriterError("热门意图占比不是数字。")
        cells = (
            f'<td style="text-align:center">{rank:02d}</td><td>{name}</td>'
            f'<td style="text-align:right">{_number(hits)}</td>'
            f'<td style="text-align:right">{float(share) * 100:.2f}%</td>'
        )
        if changes:
            cells += f'<td style="text-align:center">{_rank_change(rank, str(item.get("intentName")), previous_ranks)}</td>'
        rows.append(f"<tr>{cells}</tr>")
    return "".join(rows)


def _replace_table_after_heading(section: str, heading: str, tbody: str) -> str:
    heading_pattern = rf'(<h2>{re.escape(heading)}</h2>[\s\S]*?<table\b[^>]*\bclass="[^"]*\bintent-table\b[^"]*"[^>]*>[\s\S]*?<tbody>)[\s\S]*?(</tbody>)'
    matches = list(re.finditer(heading_pattern, section))
    if len(matches) != 1:
        raise KongtongMonthlyHtmlWriterError(f"HTML母版无法按标题稳定定位意图表：{heading}。")
    match = matches[0]
    return section[: match.start()] + match.group(1) + tbody + match.group(2) + section[match.end() :]


def _update_intents(html: str, report_data: Mapping[str, Any]) -> str:
    hot = report_data["hot_intent"]
    previous_ranks = report_data["previous_month"].get("intent_rank_map") or {}

    def update(section: str) -> str:
        section = _replace_table_after_heading(
            section,
            "本月热门意图TOP20",
            _intent_rows(hot["top20"], previous_ranks, changes=True),
        )
        section = _replace_table_after_heading(
            section,
            "长尾意图明细",
            _intent_rows(hot["long_tail"], previous_ranks, changes=False),
        )
        summary = (
            f'<p class="long-tail-summary">长尾意图共{int(hot["long_tail_count"])}项，'
            f'命中{_number(hot["long_tail_hit_count"])}次，占全部有效意图命中次数'
            f'{float(hot["long_tail_ratio"] or 0) * 100:.2f}%。</p>'
        )
        return _replace_once(
            section,
            r'<p\b[^>]*\bclass="[^"]*\blong-tail-summary\b[^"]*"[^>]*>[\s\S]*?</p>',
            summary,
            label="#intent .long-tail-summary",
        )

    return _update_section(html, "intent", update)


def _update_observation(html: str, report_data: Mapping[str, Any]) -> str:
    observation = report_data["data_observation"]
    inbound, outbound, ai, im = (observation[name] for name in ("inbound", "outbound", "ai", "im"))
    top3 = "、".join(escape(str(item["intentName"])) for item in observation["hot_intent_top3"])
    markup = (
        '<div class="weekly-overview"><h3>本月数据概览</h3><ol>'
        f'<li>本月400呼入电话量<span class="pptx-em">{_number(inbound["total_calls"])}</span>通，人工接通<span class="pptx-em">{_number(inbound["human_answered_calls"])}</span>通，整体接通率为<span class="pptx-em">{_rate(inbound["human_answer_rate"])}</span>；30秒内接通<span class="pptx-em">{_number(inbound["answered_within_30_seconds"])}</span>通，占已接通电话<span class="pptx-em">{_rate(inbound["answered_within_30_seconds_rate"])}</span>。</li>'
        f'<li>本月呼出总量<span class="pptx-em">{_number(outbound["total_calls"])}</span>通，呼出成功<span class="pptx-em">{_number(outbound["successful_calls"])}</span>通，整体呼出成功率为<span class="pptx-em">{_rate(outbound["success_rate"])}</span>。</li>'
        f'<li>本月AI接入会话总数<span class="pptx-em">{_number(ai["connected_sessions"])}</span>次，全自动解决会话<span class="pptx-em">{_number(ai["fully_resolved_sessions"])}</span>次，AI自助解决率<span class="pptx-em">{_rate(ai["self_service_resolution_rate"])}</span>。</li>'
        f'<li>本月IM会话总量<span class="pptx-em">{_number(im["total_sessions"])}</span>次，其中机器人会话<span class="pptx-em">{_number(im["robot_sessions"])}</span>次、人工会话<span class="pptx-em">{_number(im["human_sessions"])}</span>次，会话自动解决率<span class="pptx-em">{_rate(im["auto_resolution_rate"])}</span>。</li>'
        f'<li>本月业务咨询意图TOP3为<span class="pptx-em">{top3}</span>；长尾意图<span class="pptx-em">{int(observation["long_tail_count"])}</span>项，命中<span class="pptx-em">{_number(observation["long_tail_hit_count"])}</span>次。</li>'
        f'<li>本月新增未覆盖问题<span class="pptx-em">{int(observation["unknown_issue_count"])}</span>项，均作为待景区补充答案的问题清单单独展示。</li>'
        "</ol></div>"
    )
    return _update_section(
        html,
        "observation",
        lambda section: _replace_once(
            section,
            r'<div\b[^>]*\bclass="[^"]*\bweekly-overview\b[^"]*"[^>]*>[\s\S]*?</ol></div>',
            markup,
            label="#observation .weekly-overview",
        ),
    )


def _update_uncovered(html: str, report_data: Mapping[str, Any]) -> str:
    items = report_data["unknown_issue"]["items"]
    rows = "".join(
        '<tr>'
        f'<td style="text-align:center">{index:02d}</td>'
        f'<td>{escape(str(item["category"]))}</td>'
        f'<td>{escape(str(item["visitor_question"]))}</td>'
        f'<td style="white-space:nowrap;color:#b7791f;font-weight:800">{escape(str(item["current_status"]))}</td>'
        "</tr>"
        for index, item in enumerate(items, start=1)
    )

    def update_with_rows(section: str) -> str:
        pattern = r'(<table\b[^>]*\bclass="[^"]*\bkb-table\b[^"]*"[^>]*>[\s\S]*?<tbody>)[\s\S]*?(</tbody>)'
        matches = list(re.finditer(pattern, section))
        if len(matches) != 1:
            raise KongtongMonthlyHtmlWriterError("HTML母版无法稳定定位：#uncovered .kb-table tbody。")
        match = matches[0]
        section = section[: match.start()] + match.group(1) + rows + match.group(2) + section[match.end() :]
        return _replace_once(
            section,
            r'<span\b[^>]*\bclass="[^"]*\bkb-badge\b[^"]*"[^>]*>[\s\S]*?</span>',
            f'<span class="kb-badge">{len(items)}项</span>',
            label="#uncovered .kb-badge",
        )

    return _update_section(html, "uncovered", update_with_rows)


def render_kongtong_monthly_html(template_html: str, report_data: Mapping[str, Any]) -> str:
    """Return a minimally edited copy of a Kongtong monthly HTML master."""

    _validate_report_data(report_data)
    before = template_html
    period = report_data["period"]
    month_label = escape(str(period["month_label"]))
    period_text = f'{period["start_date"]} 至 {period["end_date"]}'
    html = _replace_once(
        template_html,
        r'<title>[\s\S]*?</title>',
        f"<title>崆峒胜境数据月报_{month_label}</title>",
        label="head > title",
    )
    html = _replace_once(
        html,
        r'<p\b[^>]*\bclass="[^"]*\bperiod\b[^"]*"[^>]*>[\s\S]*?</p>',
        f'<p class="period">{period_text}</p>',
        label="section.cover .period",
    )

    inbound = report_data["inbound"]["monthly"]
    html = _replace_bullets(
        html,
        "inbound-data",
        [
            f'本月400呼入电话量为<span class="pptx-em">{_number(inbound["total_calls"])}</span>通，人工接通<span class="pptx-em">{_number(inbound["human_answered_calls"])}</span>通，整体接通率为<span class="pptx-em">{_rate(inbound["human_answer_rate"])}</span>。',
            f'30秒内接通<span class="pptx-em">{_number(inbound["answered_within_30_seconds"])}</span>通，占已接通电话<span class="pptx-em">{_rate(inbound["answered_within_30_seconds_rate"])}</span>。',
        ],
    )
    outbound = report_data["outbound"]["monthly"]
    html = _replace_bullets(
        html,
        "outbound-data",
        [f'本月呼出总量<span class="pptx-em">{_number(outbound["total_calls"])}</span>通，呼出成功<span class="pptx-em">{_number(outbound["successful_calls"])}</span>通，整体呼出成功率为<span class="pptx-em">{_rate(outbound["success_rate"])}</span>。'],
    )
    ai = report_data["ai"]["monthly"]
    html = _replace_bullets(
        html,
        "ai-service",
        [f'本月AI接入会话总数<span class="pptx-em">{_number(ai["connected_sessions"])}</span>次，全自动解决会话<span class="pptx-em">{_number(ai["fully_resolved_sessions"])}</span>次，AI自助解决率<span class="pptx-em">{_rate(ai["self_service_resolution_rate"])}</span>。'],
    )
    im = report_data["im"]["monthly"]
    html = _replace_bullets(
        html,
        "im-service",
        [
            f'本月IM会话总量<span class="pptx-em">{_number(im["total_sessions"])}</span>次，其中机器人会话<span class="pptx-em">{_number(im["robot_sessions"])}</span>次、人工会话<span class="pptx-em">{_number(im["human_sessions"])}</span>次。',
            f'会话自动解决率为<span class="pptx-em">{_rate(im["auto_resolution_rate"])}</span>。',
        ],
    )
    html = _update_metric_components(html, report_data)
    html = _update_intents(html, report_data)
    html = _update_observation(html, report_data)
    html = _update_uncovered(html, report_data)
    _assert_structure_preserved(before, html)
    return html


def write_kongtong_monthly_html(
    template_path: str | Path,
    report_data: Mapping[str, Any],
    output_path: str | Path,
) -> dict[str, Any]:
    """Copy and minimally update a master without ever overwriting the source file."""

    source = Path(template_path)
    target = Path(output_path)
    if source.resolve() == target.resolve():
        raise KongtongMonthlyHtmlWriterError("输出文件不能覆盖HTML母版。")
    original_bytes = source.read_bytes()
    try:
        template_html = original_bytes.decode("utf-8")
    except UnicodeError as exc:
        raise KongtongMonthlyHtmlWriterError("HTML母版不是有效的UTF-8文件。") from exc
    rendered = render_kongtong_monthly_html(template_html, report_data)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(rendered.encode("utf-8"))
    if source.read_bytes() != original_bytes:
        raise KongtongMonthlyHtmlWriterError("HTML母版在写入期间发生变化，已停止。")
    return {
        "output_path": str(target),
        "template_sha256": hashlib.sha256(original_bytes).hexdigest(),
        "output_sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        "daily_svg_updated": False,
        "updated_metric_keys": list(_METRICS),
    }


def render_kongtong_monthly_html_with_daily_svg(
    template_html: str, report_data: Mapping[str, Any]
) -> str:
    """Render V1 content, then update only the four existing daily SVG regions."""

    base_html = render_kongtong_monthly_html(template_html, report_data)
    rendered, _ = _render_daily_svgs(base_html, report_data)
    return rendered


def audit_kongtong_daily_svgs(
    rendered_html: str, report_data: Mapping[str, Any]
) -> dict[str, dict[str, Any]]:
    """Recalculate and verify all generated daily SVG coordinates from report-data."""

    audit: dict[str, dict[str, Any]] = {}
    for section_id, (module, first_field, second_field, rate_field) in _DAILY_CHARTS.items():
        section_match = re.search(_section_pattern(section_id), rendered_html)
        if not section_match:
            raise KongtongMonthlyHtmlWriterError(f"生成HTML缺少section：{section_id}。")
        svg_match = re.search(
            r'<svg\b(?=[^>]*\bclass="[^"]*\bwide-chart\b[^"]*")[^>]*>[\s\S]*?</svg>',
            section_match.group(0),
        )
        if not svg_match:
            raise KongtongMonthlyHtmlWriterError(f"生成HTML缺少每日SVG：{section_id}。")
        svg = svg_match.group(0)
        rows = _daily_rows(report_data, module)
        first, second, rates = _daily_values(rows, first_field, second_field, rate_field)
        axis_max = _nice_axis_max(max(first + second, default=0.0))
        bars = re.findall(
            r'<rect\b(?=[^>]*\brx="2")(?=[^>]*\bwidth="13\.3")[^>]*></rect>', svg
        )
        circles = re.findall(r'<circle\b[^>]*></circle>', svg)
        dates = re.findall(
            r'<text\b(?=[^>]*\bclass="[^"]*\bmonth-label\b[^"]*")[^>]*>[\s\S]*?</text>', svg
        )
        if len(bars) != 62 or len(circles) != 31 or len(dates) != 16:
            raise KongtongMonthlyHtmlWriterError(f"{section_id}生成后的每日SVG节点数量异常。")
        for index, tag in enumerate(bars):
            day_index, series_index = divmod(index, 2)
            if day_index >= len(rows):
                if 'visibility="hidden"' not in tag:
                    raise KongtongMonthlyHtmlWriterError(f"{section_id}多余月份槽位未隐藏。")
                continue
            expected_value = (first if series_index == 0 else second)[day_index]
            expected_height = expected_value / axis_max * _PLOT_HEIGHT
            if abs(_svg_float(tag, "height") - expected_height) > 0.11:
                raise KongtongMonthlyHtmlWriterError(f"{section_id}柱高与report-data不一致。")
            y = _svg_float(tag, "y")
            if not _PLOT_TOP - 0.11 <= y <= _PLOT_BOTTOM + 0.11:
                raise KongtongMonthlyHtmlWriterError(f"{section_id}柱状图超出绘图区。")
        visible_points = 0
        centers = [_svg_float(tag, "cx") for tag in circles]
        for index, tag in enumerate(circles):
            rate = rates[index] if index < len(rates) else None
            hidden = 'visibility="hidden"' in tag
            if rate is None:
                if not hidden:
                    raise KongtongMonthlyHtmlWriterError(f"{section_id}的null比例点未隐藏。")
                continue
            if hidden:
                raise KongtongMonthlyHtmlWriterError(f"{section_id}有效比例点被隐藏。")
            expected_y = _PLOT_BOTTOM - rate * _PLOT_HEIGHT
            if abs(_svg_float(tag, "cy") - expected_y) > 0.11:
                raise KongtongMonthlyHtmlWriterError(f"{section_id}折线点与report-data不一致。")
            if not _PLOT_TOP - 0.11 <= _svg_float(tag, "cy") <= _PLOT_BOTTOM + 0.11:
                raise KongtongMonthlyHtmlWriterError(f"{section_id}折线点超出绘图区。")
            visible_points += 1
        expected_segments = _line_segments(rates, centers)
        polyline_tags = re.findall(r'<polyline\b[^>]*>[\s\S]*?</polyline>', svg)
        if len(polyline_tags) != max(1, len(expected_segments)):
            raise KongtongMonthlyHtmlWriterError(f"{section_id}折线分段数量与null比例不一致。")
        if expected_segments:
            for tag, expected_segment in zip(polyline_tags, expected_segments):
                points_match = re.search(r'\bpoints="([^"]*)"', tag)
                if not points_match:
                    raise KongtongMonthlyHtmlWriterError(f"{section_id}折线缺少points。")
                actual_points = []
                for pair in points_match.group(1).split():
                    try:
                        x_text, y_text = pair.split(",", 1)
                        actual_points.append((float(x_text), float(y_text)))
                    except ValueError as exc:
                        raise KongtongMonthlyHtmlWriterError(f"{section_id}折线points格式错误。") from exc
                if len(actual_points) != len(expected_segment) or any(
                    abs(actual_x - expected_x) > 0.11 or abs(actual_y - expected_y) > 0.11
                    for (actual_x, actual_y), (expected_x, expected_y) in zip(actual_points, expected_segment)
                ):
                    raise KongtongMonthlyHtmlWriterError(f"{section_id}折线路径与report-data不一致。")
        month = int(str(rows[0]["date"])[5:7])
        for slot, tag in enumerate(dates):
            day = slot * 2 + 1
            text_match = re.search(r'>([^<]*)</text>$', tag)
            actual_text = text_match.group(1) if text_match else ""
            if day <= len(rows):
                if actual_text != f"{month}/{day}" or 'visibility="hidden"' in tag:
                    raise KongtongMonthlyHtmlWriterError(f"{section_id}横轴日期与目标月份不一致。")
            elif actual_text or 'visibility="hidden"' not in tag:
                raise KongtongMonthlyHtmlWriterError(f"{section_id}多余日期槽位未隐藏。")
        axis_labels = re.findall(
            r'<text\b(?=[^>]*\bclass="pptx-axis")[^>]*>([^<]*)</text>', svg
        )
        if not axis_labels or axis_labels[0] != _format_axis(axis_max) or axis_labels[-1] != "0":
            raise KongtongMonthlyHtmlWriterError(f"{section_id}左侧数量轴与数据范围不一致。")
        audit[section_id] = {
            "day_count": len(rows),
            "bar_count": len(rows) * 2,
            "visible_rate_point_count": visible_points,
            "null_rate_count": sum(rate is None for rate in rates),
            "line_segment_count": len(expected_segments),
            "left_axis_max": int(axis_max) if axis_max.is_integer() else axis_max,
            "rate_axis_min": 0,
            "rate_axis_max": 1,
            "right_axis_labels_present": False,
            "within_plot_bounds": True,
        }
    return audit


def write_kongtong_monthly_html_with_daily_svg(
    template_path: str | Path,
    report_data: Mapping[str, Any],
    output_path: str | Path,
) -> dict[str, Any]:
    """Write the V1 report plus four data-driven daily SVG charts to a new file."""

    source = Path(template_path)
    target = Path(output_path)
    if source.resolve() == target.resolve():
        raise KongtongMonthlyHtmlWriterError("输出文件不能覆盖HTML母版。")
    original_bytes = source.read_bytes()
    try:
        template_html = original_bytes.decode("utf-8")
    except UnicodeError as exc:
        raise KongtongMonthlyHtmlWriterError("HTML母版不是有效的UTF-8文件。") from exc
    rendered = render_kongtong_monthly_html_with_daily_svg(template_html, report_data)
    daily_audit = audit_kongtong_daily_svgs(rendered, report_data)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(rendered.encode("utf-8"))
    if source.read_bytes() != original_bytes:
        raise KongtongMonthlyHtmlWriterError("HTML母版在写入期间发生变化，已停止。")
    return {
        "output_path": str(target),
        "template_sha256": hashlib.sha256(original_bytes).hexdigest(),
        "output_sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        "daily_svg_updated": True,
        "daily_svg_audit": daily_audit,
        "updated_metric_keys": list(_METRICS),
    }
