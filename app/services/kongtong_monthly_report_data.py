"""Build canonical Kongtong monthly report data without rendering HTML."""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Mapping

from app.config.clients import canonical_customer_id
from app.services.excel_compat import ExcelCompatibilityError, load_excel_workbook
from app.services.monthly_report_cycle_store import (
    MonthlyReportCycleStore,
    monthly_date_range,
    normalize_period_key,
)
from app.services.report_cycle_store import ReportCycleArtifactRecord, ReportCycleIntegrityError


REPORT_DATA_SCHEMA_VERSION = "1.0.0"
UNKNOWN_ISSUE_INPUT_SCHEMA_VERSION = "1.0.0"
UNKNOWN_ISSUE_SHEET = "知识库未覆盖问题"
UNKNOWN_ISSUE_HEADERS = ("序号", "分类", "游客自然问法", "回复答案")
# Report-only exclusions.  These non-business intents stay in the analysis
# artifact (and in the workbench page / downloaded analysis workbook) but never
# enter the finalized monthly HTML, matching the customer's own reports: the
# 2026-08 HTML removed 请求人工协助 (which the analysis kept at rank 26).
REPORT_EXCLUDED_INTENTS = frozenset({"请求人工协助"})
REQUIRED_PREVIOUS_METRICS = {
    "inbound.total": ("inbound_total_calls", "number"),
    "inbound.answerRate": ("inbound_human_answer_rate", "percent"),
    "outbound.total": ("outbound_total_calls", "number"),
    "outbound.successRate": ("outbound_success_rate", "percent"),
    "ai.solveRate": ("ai_self_service_resolution_rate", "percent"),
    "im.totalConversations": ("im_total_sessions", "number"),
    "im.autoResolutionRate": ("im_auto_resolution_rate", "percent"),
}


class KongtongMonthlyReportDataError(ReportCycleIntegrityError):
    """The monthly report inputs cannot produce trustworthy report data."""


def _text(value: object) -> str:
    return "" if value is None else str(value).strip()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _source_metadata(path: Path, *, role: str) -> dict[str, Any]:
    return {
        "role": role,
        "file_name": path.name,
        "size_bytes": path.stat().st_size,
        "sha256": _sha256(path),
    }


def _coerce_sequence(value: object, fallback: int) -> int | str:
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return _text(value) or fallback


def parse_uncovered_questions_excel(
    source: str | Path | object,
    *,
    customer_id: str = "kongtong",
    period_key: str,
) -> dict[str, Any]:
    """Read the historical/future final uncovered-question workbook as a fixture input."""

    canonical_id = canonical_customer_id(customer_id)
    normalized_period = normalize_period_key(period_key)
    source_name = Path(str(getattr(source, "name", source))).name
    month_match = re.search(r"(20\d{2})年(0?[1-9]|1[0-2])月", source_name)
    if month_match:
        file_period = f"{month_match.group(1)}-{int(month_match.group(2)):02d}"
        if file_period != normalized_period:
            raise KongtongMonthlyReportDataError("知识库未覆盖问题文件月份与目标月份不一致。")
    try:
        workbook = load_excel_workbook(source, read_only=True, data_only=True)
    except ExcelCompatibilityError as exc:
        raise KongtongMonthlyReportDataError(str(exc)) from exc
    try:
        if UNKNOWN_ISSUE_SHEET not in workbook.sheetnames:
            raise KongtongMonthlyReportDataError(
                f"知识库未覆盖问题文件缺少工作表：{UNKNOWN_ISSUE_SHEET}。"
            )
        sheet = workbook[UNKNOWN_ISSUE_SHEET]
        header = [_text(value) for value in next(sheet.iter_rows(min_row=1, max_row=1, values_only=True), ())]
        missing = [name for name in UNKNOWN_ISSUE_HEADERS if name not in header]
        if missing:
            raise KongtongMonthlyReportDataError(
                f"知识库未覆盖问题文件缺少字段：{'、'.join(missing)}。"
            )
        positions = {name: header.index(name) for name in UNKNOWN_ISSUE_HEADERS}
        items: list[dict[str, Any]] = []
        answered_count = 0
        for row_number, row in enumerate(sheet.iter_rows(min_row=2, values_only=True), start=2):
            if not any(_text(value) for value in row):
                continue
            category = _text(row[positions["分类"]] if positions["分类"] < len(row) else None)
            question = _text(row[positions["游客自然问法"]] if positions["游客自然问法"] < len(row) else None)
            answer = _text(row[positions["回复答案"]] if positions["回复答案"] < len(row) else None)
            if not category or not question:
                raise KongtongMonthlyReportDataError(
                    f"知识库未覆盖问题第{row_number}行缺少分类或游客自然问法。"
                )
            if answer:
                answered_count += 1
                continue
            sequence = row[positions["序号"]] if positions["序号"] < len(row) else None
            items.append(
                {
                    "source_order": _coerce_sequence(sequence, len(items) + 1),
                    "category": category,
                    "visitor_question": question,
                    "current_status": "待景区补充答案",
                }
            )
    finally:
        workbook.close()

    metadata = None
    if isinstance(source, (str, Path)):
        metadata = _source_metadata(Path(source), role="unknown_issue_fixture")
    return {
        "schema_version": UNKNOWN_ISSUE_INPUT_SCHEMA_VERSION,
        "customer_id": canonical_id,
        "report_type": "monthly",
        "period_key": normalized_period,
        "status": "fixture",
        "items": items,
        "statistics": {
            "unanswered_count": len(items),
            "answered_excluded_count": answered_count,
        },
        "source_file": metadata,
    }


class _KongtongTemplateParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.section_stack: list[str | None] = []
        self.section_ids: list[str] = []
        self.metrics: dict[str, dict[str, Any]] = {}
        self.intent_rows: list[list[str]] = []
        self.intent_table_count = 0
        self.title_parts: list[str] = []
        self.cover_heading_parts: list[str] = []
        self.cover_period_parts: list[str] = []
        self._capture_title = False
        self._capture_cover_heading = False
        self._capture_cover_period = False
        self._intent_table_depth = 0
        self._intent_row: list[str] | None = None
        self._intent_cell: list[str] | None = None

    @property
    def current_section(self) -> str | None:
        return self.section_stack[-1] if self.section_stack else None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        classes = set((values.get("class") or "").split())
        if tag == "section":
            section_id = values.get("id") or ("__cover__" if "cover" in classes else None)
            self.section_stack.append(section_id)
            if section_id and section_id != "__cover__":
                self.section_ids.append(section_id)
        if tag == "title":
            self._capture_title = True
        if self.current_section is None:
            return
        if self.current_section == "intent" and tag == "table" and "intent-table" in classes:
            self._intent_table_depth += 1
            self.intent_table_count += 1
        if self._intent_table_depth and tag == "tr":
            self._intent_row = []
        if self._intent_row is not None and tag in {"td", "th"}:
            self._intent_cell = []
        metric_key = values.get("data-metric-key")
        if metric_key:
            self.metrics[metric_key] = dict(values)
        if self.current_section == "__cover__":
            if tag == "h1":
                self._capture_cover_heading = True
            if tag == "p" and "period" in classes:
                self._capture_cover_period = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._capture_title = False
        if tag == "h1":
            self._capture_cover_heading = False
        if tag == "p":
            self._capture_cover_period = False
        if self._intent_row is not None and tag in {"td", "th"} and self._intent_cell is not None:
            self._intent_row.append("".join(self._intent_cell).strip())
            self._intent_cell = None
        if self._intent_table_depth and tag == "tr" and self._intent_row is not None:
            if self._intent_row:
                self.intent_rows.append(self._intent_row)
            self._intent_row = None
        if self._intent_table_depth and tag == "table":
            self._intent_table_depth -= 1
        if tag == "section" and self.section_stack:
            self.section_stack.pop()

    def handle_data(self, data: str) -> None:
        if self._capture_title:
            self.title_parts.append(data)
        if self._capture_cover_heading:
            self.cover_heading_parts.append(data)
        if self._capture_cover_period:
            self.cover_period_parts.append(data)
        if self._intent_cell is not None:
            self._intent_cell.append(data)


def _json_attribute(attributes: Mapping[str, Any], name: str, metric_key: str) -> list[Any]:
    try:
        value = json.loads(str(attributes[name]))
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise KongtongMonthlyReportDataError(
            f"上月HTML指标{metric_key}的{name}无法解析。"
        ) from exc
    if not isinstance(value, list) or not value:
        raise KongtongMonthlyReportDataError(f"上月HTML指标{metric_key}的{name}为空。")
    return value


def parse_previous_month_html(source: str | Path, *, expected_period_key: str | None = None) -> dict[str, Any]:
    """Read stable machine-readable markers from a finalized Kongtong HTML report."""

    path = Path(source)
    try:
        html = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise KongtongMonthlyReportDataError("上月HTML母版不存在或无法读取。") from exc
    parser = _KongtongTemplateParser()
    parser.feed(html)
    missing_metrics = [key for key in REQUIRED_PREVIOUS_METRICS if key not in parser.metrics]
    if missing_metrics:
        raise KongtongMonthlyReportDataError(
            f"上月HTML缺少机器可读指标：{'、'.join(missing_metrics)}。"
        )
    metrics: dict[str, int | float] = {}
    month_labels: set[str] = set()
    metric_markers: dict[str, dict[str, Any]] = {}
    for metric_key, (output_key, metric_type) in REQUIRED_PREVIOUS_METRICS.items():
        attrs = parser.metrics[metric_key]
        months = _json_attribute(attrs, "data-months", metric_key)
        values = _json_attribute(attrs, "data-values", metric_key)
        if len(months) != len(values):
            raise KongtongMonthlyReportDataError(f"上月HTML指标{metric_key}的月份和值数量不一致。")
        raw_value = values[-1]
        if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)):
            raise KongtongMonthlyReportDataError(f"上月HTML指标{metric_key}的值不是数字。")
        metrics[output_key] = float(raw_value) / 100 if metric_type == "percent" else raw_value
        month_labels.add(_text(months[-1]))
        metric_markers[metric_key] = {
            "data_months": months,
            "data_values": values,
            "data_scale_max": attrs.get("data-scale-max"),
            "data_unit": attrs.get("data-unit"),
            "data_metric_key": metric_key,
            "data_change_mode": attrs.get("data-change-mode"),
            "data_format": attrs.get("data-format"),
        }
    if len(month_labels) != 1:
        raise KongtongMonthlyReportDataError("上月HTML的7类环比指标月份不一致。")
    raw_month_label = next(iter(month_labels))
    label_match = re.fullmatch(r"(20\d{2})年(0?[1-9]|1[0-2])月", raw_month_label)
    if label_match:
        year, month = int(label_match.group(1)), int(label_match.group(2))
    else:
        short_match = re.fullmatch(r"(0?[1-9]|1[0-2])月", raw_month_label)
        cover_period = "".join(parser.cover_period_parts).strip()
        cover_match = re.search(r"(20\d{2})年(0?[1-9]|1[0-2])月", cover_period)
        title_text = "".join(parser.title_parts).strip()
        title_match = re.search(r"(20\d{2})年(0?[1-9]|1[0-2])月", title_text)
        iso_match = re.search(r"(20\d{2})-(0[1-9]|1[0-2])-\d{2}", cover_period)
        inferred = cover_match or title_match or iso_match
        if not short_match or not inferred or int(short_match.group(1)) != int(inferred.group(2)):
            raise KongtongMonthlyReportDataError("上月HTML的月份标记无法识别。")
        year, month = int(inferred.group(1)), int(short_match.group(1))
    period_key = f"{year}-{month:02d}"
    month_label = f"{year}年{month}月"
    if expected_period_key and period_key != normalize_period_key(expected_period_key):
        raise KongtongMonthlyReportDataError("上月HTML月份与预期上月不一致。")
    intent_ranks: dict[str, int] = {}
    for row in parser.intent_rows:
        if len(row) < 2 or not re.fullmatch(r"\d+", row[0]):
            continue
        name = row[1].strip()
        rank = int(row[0])
        if not name or name in intent_ranks:
            raise KongtongMonthlyReportDataError("上月HTML热门意图名称为空或重复。")
        intent_ranks[name] = rank
    if not intent_ranks:
        raise KongtongMonthlyReportDataError("上月HTML无法读取热门意图排名。")
    return {
        "source_file": _source_metadata(path, role="previous_month_html"),
        "period_key": period_key,
        "month_label": month_label,
        "page_title": "".join(parser.title_parts).strip(),
        "cover_title": "".join(parser.cover_heading_parts).strip(),
        "cover_period_text": "".join(parser.cover_period_parts).strip(),
        "metrics": metrics,
        "intent_rank_map": intent_ranks,
        "template_audit": {
            "section_ids": parser.section_ids,
            "metric_markers": metric_markers,
            "intent_table_count": parser.intent_table_count,
            "stable_locators": {
                "report_root": "#report-root",
                "inbound": "#inbound-data",
                "outbound": "#outbound-data",
                "ai": "#ai-service",
                "im": "#im-service",
                "hot_intent": "#intent .intent-table",
                "observation": "#observation",
                "unknown_issue": "#uncovered .kb-table",
            },
            "text_or_structure_only": [
                "head > title",
                "section.cover > .period",
                "#inbound-data .pptx-bullets",
                "#outbound-data .pptx-bullets",
                "#ai-service .pptx-bullets",
                "#im-service .pptx-bullets",
                "#observation .weekly-overview",
            ],
            "rendered_svg_only": [
                "#inbound-data svg.wide-chart",
                "#outbound-data svg.wide-chart",
                "#ai-service svg.wide-chart",
                "#im-service svg.wide-chart",
            ],
        },
    }


def _previous_period_key(period_key: str) -> str:
    year, month = (int(part) for part in period_key.split("-"))
    return f"{year - 1}-12" if month == 1 else f"{year}-{month - 1:02d}"


def _validate_unknown_issue_input(
    value: Mapping[str, Any], customer_id: str, period_key: str, *, allow_fixture: bool
) -> list[dict[str, Any]]:
    if value.get("schema_version") != UNKNOWN_ISSUE_INPUT_SCHEMA_VERSION:
        raise KongtongMonthlyReportDataError("知识库未覆盖问题结果schema版本不受支持。")
    if value.get("customer_id") != customer_id or value.get("report_type") != "monthly":
        raise KongtongMonthlyReportDataError("未知问题结果与目标客户或报告类型不一致。")
    if value.get("period_key") != period_key:
        raise KongtongMonthlyReportDataError("未知问题结果与目标月份不一致。")
    status = value.get("status")
    if status != "confirmed" and not (allow_fixture and status == "fixture"):
        raise KongtongMonthlyReportDataError("知识库未覆盖问题结果尚未确认。")
    raw_items = value.get("items")
    if not isinstance(raw_items, list):
        raise KongtongMonthlyReportDataError("知识库未覆盖问题结果缺少items。")
    items: list[dict[str, Any]] = []
    source_orders: set[int | str] = set()
    for index, item in enumerate(raw_items, start=1):
        if not isinstance(item, Mapping):
            raise KongtongMonthlyReportDataError("知识库未覆盖问题items格式不正确。")
        category = _text(item.get("category"))
        # Stage B's auditable artifact keeps the public wording as natural_question
        # and a genuinely empty reply_answer.  The report-facing projection remains
        # unchanged for the existing HTML writer.
        question = _text(item.get("visitor_question") or item.get("natural_question"))
        if "natural_question" in item:
            if item.get("reply_answer") is not None:
                raise KongtongMonthlyReportDataError("知识库未覆盖问题回复答案必须为空。")
            current_status = "待景区补充答案"
        else:
            current_status = _text(item.get("current_status"))
        if not category or not question or current_status != "待景区补充答案":
            raise KongtongMonthlyReportDataError("知识库未覆盖问题items字段不完整。")
        source_order = _coerce_sequence(item.get("source_order"), index)
        if source_order in source_orders:
            raise KongtongMonthlyReportDataError("知识库未覆盖问题序号重复。")
        source_orders.add(source_order)
        items.append(
            {
                "source_order": source_order,
                "category": category,
                "visitor_question": question,
                "current_status": current_status,
            }
        )
    return items


def _relative_comparison(current: int | float, previous: int | float | None) -> dict[str, Any]:
    if previous is None:
        return {"current": current, "previous": None, "relative_change": None, "note": "无上月数据，暂不计算环比"}
    if previous == 0:
        return {"current": current, "previous": previous, "relative_change": None, "note": "上月为0，暂不计算环比"}
    return {"current": current, "previous": previous, "relative_change": (current - previous) / previous, "note": None}


def _rate_comparison(current: float, previous: float | None) -> dict[str, Any]:
    if previous is None:
        return {"current": current, "previous": None, "percentage_point_change": None, "note": "无上月数据，暂不计算环比"}
    return {"current": current, "previous": previous, "percentage_point_change": (current - previous) * 100, "note": None}


def _validate_record(record: ReportCycleArtifactRecord, module: str) -> None:
    if record.status != "confirmed":
        raise KongtongMonthlyReportDataError(f"{module}结果尚未确认。")


def _project_report_intents(
    hot: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int, int]:
    """Project the confirmed analysis intents onto the monthly report's scope.

    The analysis artifact is the source of truth for the workbench page and the
    downloaded analysis workbook; the finalized HTML uses the customer's report
    scope instead, which drops the excluded non-business intents and then
    re-ranks the remaining intents and recomputes every share against the
    reduced total.  Nothing is silently dropped: the excluded items and both
    totals are returned so the report-data can be reconciled and audited.
    """

    raw_items = hot.get("allIntents")
    if not isinstance(raw_items, list) or not raw_items:
        raise KongtongMonthlyReportDataError("热门意图结果缺少完整意图列表。")
    kept: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, Mapping):
            raise KongtongMonthlyReportDataError("热门意图列表格式不正确。")
        entry = deepcopy(dict(item))
        name = _text(entry.get("intentName"))
        hits = entry.get("hitCount")
        if isinstance(hits, bool) or not isinstance(hits, (int, float)):
            raise KongtongMonthlyReportDataError("热门意图命中次数不是数字。")
        if name in REPORT_EXCLUDED_INTENTS:
            excluded.append(
                {
                    "intent_name": name,
                    "hit_count": int(hits),
                    "analysis_rank": entry.get("rank"),
                }
            )
            continue
        kept.append(entry)
    if not kept:
        raise KongtongMonthlyReportDataError("热门意图结果在报告口径下为空。")
    report_total = sum(int(item["hitCount"]) for item in kept)
    for index, item in enumerate(kept, start=1):
        item["rank"] = index
        item["share"] = (int(item["hitCount"]) / report_total) if report_total else 0
    analysis_total = int(hot.get("totalHitCount") or 0)
    excluded_hits = sum(item["hit_count"] for item in excluded)
    if analysis_total != report_total + excluded_hits:
        raise KongtongMonthlyReportDataError(
            "热门意图分析口径与报告口径的命中总数无法对账。"
        )
    return kept, excluded, report_total, analysis_total


def _build_report_data(
    *,
    customer_id: str,
    period_key: str,
    cleaning_record: ReportCycleArtifactRecord,
    hot_intent_record: ReportCycleArtifactRecord,
    unknown_issue_final: Mapping[str, Any],
    previous_month: Mapping[str, Any] | None,
    allow_unknown_fixture: bool,
) -> dict[str, Any]:
    _validate_record(cleaning_record, "数据清洗")
    _validate_record(hot_intent_record, "热门意图")
    cleaning = cleaning_record.data
    hot_data = hot_intent_record.data
    if (
        cleaning.get("customer_id") != customer_id
        or cleaning.get("report_type") != "monthly"
        or cleaning.get("period_key") != period_key
    ):
        raise KongtongMonthlyReportDataError("数据清洗结果与目标月报周期不一致。")
    report_period = hot_data.get("reportPeriod") or {}
    if (
        hot_data.get("customerId") != customer_id
        or hot_data.get("reportType") != "monthly"
        or report_period.get("periodKey") != period_key
    ):
        raise KongtongMonthlyReportDataError("热门意图结果与目标月报周期不一致。")
    unknown_items = _validate_unknown_issue_input(
        unknown_issue_final, customer_id, period_key, allow_fixture=allow_unknown_fixture
    )
    start, end = monthly_date_range(period_key)
    business = cleaning["data"]
    hot = hot_data["hotIntents"]
    all_intents, excluded_intents, total_hits, analysis_total_hits = _project_report_intents(hot)
    top20 = all_intents[:20]
    long_tail = all_intents[20:]
    long_tail_hits = sum(item["hitCount"] for item in long_tail)
    long_tail_ratio = long_tail_hits / total_hits if total_hits else None
    previous_metrics = previous_month.get("metrics", {}) if previous_month else {}
    inbound = deepcopy(business["inbound"])
    outbound = deepcopy(business["outbound"])
    ai = deepcopy(business["ai"])
    im = deepcopy(business["im"])
    comparisons = {
        "inbound_total_calls": _relative_comparison(inbound["monthly"]["total_calls"], previous_metrics.get("inbound_total_calls")),
        "inbound_human_answer_rate": _rate_comparison(inbound["monthly"]["human_answer_rate"], previous_metrics.get("inbound_human_answer_rate")),
        "outbound_total_calls": _relative_comparison(outbound["monthly"]["total_calls"], previous_metrics.get("outbound_total_calls")),
        "outbound_success_rate": _rate_comparison(outbound["monthly"]["success_rate"], previous_metrics.get("outbound_success_rate")),
        "ai_self_service_resolution_rate": _rate_comparison(ai["monthly"]["self_service_resolution_rate"], previous_metrics.get("ai_self_service_resolution_rate")),
        "im_total_sessions": _relative_comparison(im["monthly"]["total_sessions"], previous_metrics.get("im_total_sessions")),
        "im_auto_resolution_rate": _rate_comparison(im["monthly"]["auto_resolution_rate"], previous_metrics.get("im_auto_resolution_rate")),
    }
    warnings = deepcopy(cleaning.get("validation", {}).get("warnings", []))
    if previous_month is None:
        warnings.append({"code": "PREVIOUS_MONTH_UNAVAILABLE", "message": "无上月报告母版，环比暂不计算。"})
    report_data = {
        "schema_version": REPORT_DATA_SCHEMA_VERSION,
        "customer_id": customer_id,
        "report_type": "monthly",
        "period_key": period_key,
        "period": {
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "month_label": f"{start.year}年{start.month}月",
        },
        "inbound": inbound,
        "outbound": outbound,
        "ai": ai,
        "im": im,
        "hot_intent": {
            "top20": top20,
            "long_tail": long_tail,
            "top3": all_intents[:3],
            "total_hit_count": total_hits,
            "valid_intent_count": len(all_intents),
            "long_tail_count": len(long_tail),
            "long_tail_hit_count": long_tail_hits,
            "long_tail_ratio": long_tail_ratio,
            # Report-scope audit trail: the analysis scope stays authoritative for
            # the workbench page and the analysis workbook, so both are recorded.
            "analysis_valid_intent_count": int(hot["totalValidIntentCount"]),
            "analysis_total_hit_count": analysis_total_hits,
            "report_excluded_hit_count": sum(item["hit_count"] for item in excluded_intents),
            "excluded_intents": excluded_intents,
        },
        "unknown_issue": {"items": unknown_items, "count": len(unknown_items)},
        "previous_month": deepcopy(previous_month),
        "comparisons": comparisons,
        "data_observation": {
            "inbound": deepcopy(inbound["monthly"]),
            "outbound": deepcopy(outbound["monthly"]),
            "ai": deepcopy(ai["monthly"]),
            "im": deepcopy(im["monthly"]),
            "hot_intent_top3": deepcopy(all_intents[:3]),
            "long_tail_count": len(long_tail),
            "long_tail_hit_count": long_tail_hits,
            "unknown_issue_count": len(unknown_items),
        },
        "validation": {"status": "valid", "warnings": warnings, "errors": []},
        "source_artifacts": {
            "data_cleaning": {
                "status": cleaning_record.status,
                "confirmed_at": cleaning_record.metadata.get("confirmedAt"),
                "data_sha256": cleaning_record.metadata.get("dataSha256"),
            },
            "hot_intent": {
                "status": hot_intent_record.status,
                "confirmed_at": hot_intent_record.metadata.get("confirmedAt"),
                "data_sha256": hot_intent_record.metadata.get("dataSha256"),
            },
            "unknown_issue": {"status": unknown_issue_final.get("status")},
        },
    }
    return report_data


def build_kongtong_monthly_report_data(
    *,
    customer_id: str,
    period_key: str,
    unknown_issue_final: Mapping[str, Any],
    previous_month_html: str | Path | None,
    store: MonthlyReportCycleStore | None = None,
) -> dict[str, Any]:
    """Production builder: every upstream artifact, including unknown issue, must be confirmed."""

    canonical_id = canonical_customer_id(customer_id)
    if canonical_id != "kongtong":
        raise KongtongMonthlyReportDataError("当前月报report-data仅支持崆峒胜境。")
    normalized_period = normalize_period_key(period_key)
    cycle_store = store or MonthlyReportCycleStore()
    cleaning_record = cycle_store.load_data_cleaning(canonical_id, normalized_period, require_confirmed=True)
    hot_record = cycle_store.load_hot_intent(canonical_id, normalized_period, require_confirmed=True)
    previous = (
        parse_previous_month_html(previous_month_html, expected_period_key=_previous_period_key(normalized_period))
        if previous_month_html else None
    )
    return _build_report_data(
        customer_id=canonical_id,
        period_key=normalized_period,
        cleaning_record=cleaning_record,
        hot_intent_record=hot_record,
        unknown_issue_final=unknown_issue_final,
        previous_month=previous,
        allow_unknown_fixture=False,
    )


def build_kongtong_monthly_report_data_from_historical_fixture(
    *,
    customer_id: str,
    period_key: str,
    unknown_issue_excel: str | Path,
    previous_month_html: str | Path | None,
    store: MonthlyReportCycleStore,
) -> dict[str, Any]:
    """Validation-only builder for the historical workbook before its artifact exists."""

    canonical_id = canonical_customer_id(customer_id)
    normalized_period = normalize_period_key(period_key)
    unknown = parse_uncovered_questions_excel(
        unknown_issue_excel, customer_id=canonical_id, period_key=normalized_period
    )
    cleaning_record = store.load_data_cleaning(canonical_id, normalized_period, require_confirmed=True)
    hot_record = store.load_hot_intent(canonical_id, normalized_period, require_confirmed=True)
    previous = (
        parse_previous_month_html(previous_month_html, expected_period_key=_previous_period_key(normalized_period))
        if previous_month_html else None
    )
    return _build_report_data(
        customer_id=canonical_id,
        period_key=normalized_period,
        cleaning_record=cleaning_record,
        hot_intent_record=hot_record,
        unknown_issue_final=unknown,
        previous_month=previous,
        allow_unknown_fixture=True,
    )


__all__ = [
    "KongtongMonthlyReportDataError",
    "REPORT_DATA_SCHEMA_VERSION",
    "build_kongtong_monthly_report_data",
    "build_kongtong_monthly_report_data_from_historical_fixture",
    "parse_previous_month_html",
    "parse_uncovered_questions_excel",
]
