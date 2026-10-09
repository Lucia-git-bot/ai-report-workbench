"""Orchestrate complete Kongtong monthly HTML generation without API or UI concerns."""

from __future__ import annotations

import hashlib
import json
import os
import re
from html import unescape
from pathlib import Path
from typing import Any, Mapping
from uuid import uuid4

from app.config.clients import canonical_customer_id
from app.services.kongtong_monthly_html_writer import (
    KongtongMonthlyHtmlWriterError,
    audit_kongtong_daily_svgs,
    render_kongtong_monthly_html_with_daily_svg,
)
from app.services.kongtong_monthly_report_data import (
    REPORT_DATA_SCHEMA_VERSION,
    UNKNOWN_ISSUE_INPUT_SCHEMA_VERSION,
    KongtongMonthlyReportDataError,
    build_kongtong_monthly_report_data,
    build_kongtong_monthly_report_data_from_historical_fixture,
)
from app.services.monthly_report_cycle_store import MonthlyReportCycleStore, normalize_period_key
from app.services.report_cycle_store import (
    ReportCycleIntegrityError,
    ReportCycleNotConfirmedError,
    ReportCycleNotFoundError,
)


UNKNOWN_ISSUE_FINAL_DATA_FILENAME = "unknown-issue-final.json"
UNKNOWN_ISSUE_FINAL_METADATA_FILENAME = "unknown-issue-final-metadata.json"
UNKNOWN_ISSUE_FINAL_EXCEL_DATA_FILENAME = "unknown-issue-final-excel.json"
UNKNOWN_ISSUE_FINAL_EXCEL_METADATA_FILENAME = "unknown-issue-final-excel-metadata.json"
UNKNOWN_ISSUE_FINAL_METADATA_VERSION = "1.0.0"
REPORT_FILE_PREFIX = "崆峒胜境数据月报"


class KongtongMonthlyReportGenerationError(RuntimeError):
    """A complete monthly report cannot be generated safely."""

    def __init__(self, message: str, *, code: str, source: str | None = None):
        super().__init__(message)
        self.code = code
        self.source = source

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": str(self), "source": self.source}


def _sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _previous_period_key(period_key: str) -> str:
    year, month = (int(part) for part in period_key.split("-"))
    return f"{year - 1}-12" if month == 1 else f"{year}-{month - 1:02d}"


def _report_filename(period_key: str) -> str:
    year, month = (int(part) for part in period_key.split("-"))
    return f"{REPORT_FILE_PREFIX}_{year}年{month}月.html"


def locate_previous_month_html(reports_directory: str | Path, period_key: str) -> Path:
    """Resolve exactly the immediately preceding natural-month report master."""

    normalized = normalize_period_key(period_key)
    previous = _previous_period_key(normalized)
    path = Path(reports_directory) / _report_filename(previous)
    if not path.is_file():
        raise KongtongMonthlyReportGenerationError(
            "未找到上月最终HTML母版。", code="PREVIOUS_HTML_NOT_FOUND", source="previous_html"
        )
    return path


def _read_json(path: Path, *, source: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise KongtongMonthlyReportGenerationError(
            f"{source}不存在。", code="DEPENDENCY_NOT_FOUND", source=source
        ) from exc
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise KongtongMonthlyReportGenerationError(
            f"{source}损坏或无法读取。", code="DEPENDENCY_CORRUPTED", source=source
        ) from exc
    if not isinstance(value, dict):
        raise KongtongMonthlyReportGenerationError(
            f"{source}格式错误。", code="DEPENDENCY_CORRUPTED", source=source
        )
    return value


def _read_unknown_issue_final_candidate(
    directory: Path,
    *,
    data_filename: str,
    metadata_filename: str,
    module: str,
    customer_id: str,
    period_key: str,
    data_source: str,
    metadata_source: str,
) -> dict[str, Any] | None:
    """Strict read-only reader for one final-result source.

    Returns ``None`` when the source has never been written (both files absent).
    A partially written or structurally inconsistent artifact raises instead of
    silently falling back to the other source.
    """

    data_path = directory / data_filename
    metadata_path = directory / metadata_filename
    if not data_path.is_file() and not metadata_path.is_file():
        return None
    data = _read_json(data_path, source=data_source)
    metadata = _read_json(metadata_path, source=metadata_source)
    if (
        metadata.get("schemaVersion") != UNKNOWN_ISSUE_FINAL_METADATA_VERSION
        or metadata.get("customerId") != customer_id
        or metadata.get("reportType") != "monthly"
        or metadata.get("periodKey") != period_key
        or metadata.get("module") != module
    ):
        raise KongtongMonthlyReportGenerationError(
            "未知问题最终结果metadata身份不一致。",
            code="DEPENDENCY_CORRUPTED",
            source="unknown_issue",
        )
    if (
        data.get("schema_version") != UNKNOWN_ISSUE_INPUT_SCHEMA_VERSION
        or data.get("customer_id") != customer_id
        or data.get("report_type") != "monthly"
        or data.get("period_key") != period_key
    ):
        raise KongtongMonthlyReportGenerationError(
            "未知问题最终结果与目标月报不一致。",
            code="DEPENDENCY_CORRUPTED",
            source="unknown_issue",
        )
    data_bytes = data_path.read_bytes()
    actual_sha256 = _sha256_bytes(data_bytes)
    if metadata.get("dataSha256") != actual_sha256:
        raise KongtongMonthlyReportGenerationError(
            "未知问题最终结果SHA256校验失败。",
            code="DEPENDENCY_CORRUPTED",
            source="unknown_issue",
        )
    status = metadata.get("status")
    if status not in {"draft", "confirmed"} or data.get("status") != status:
        raise KongtongMonthlyReportGenerationError(
            "未知问题最终结果状态不一致。",
            code="DEPENDENCY_CORRUPTED",
            source="unknown_issue",
        )
    return {
        "data": data,
        "status": status,
        "confirmed_at": metadata.get("confirmedAt"),
        "data_sha256": actual_sha256,
        "data_file": data_path.name,
        "metadata_file": metadata_path.name,
    }


def load_confirmed_unknown_issue_final(
    store: MonthlyReportCycleStore, customer_id: str, period_key: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read the confirmed monthly final unknown-issue artifact.

    Two mutually exclusive channels are supported and neither overwrites the
    other: the AI (Stage B) artifact and an Excel-imported artifact.  When both
    exist as confirmed, the most recently confirmed one wins; a draft never
    satisfies the monthly report.
    """

    directory = store.cycle_directory(customer_id, period_key)
    candidates: list[tuple[str, dict[str, Any]]] = []
    for source, data_filename, metadata_filename, module, label in (
        (
            "ai_analysis",
            UNKNOWN_ISSUE_FINAL_DATA_FILENAME,
            UNKNOWN_ISSUE_FINAL_METADATA_FILENAME,
            "unknownIssueFinal",
            "",
        ),
        (
            "excel_import",
            UNKNOWN_ISSUE_FINAL_EXCEL_DATA_FILENAME,
            UNKNOWN_ISSUE_FINAL_EXCEL_METADATA_FILENAME,
            "unknownIssueFinalExcel",
            "（Excel导入）",
        ),
    ):
        record = _read_unknown_issue_final_candidate(
            directory,
            data_filename=data_filename,
            metadata_filename=metadata_filename,
            module=module,
            customer_id=customer_id,
            period_key=period_key,
            data_source=f"未知问题最终结果{label}",
            metadata_source=f"未知问题最终结果{label}metadata",
        )
        if record is not None:
            candidates.append((source, record))
    if not candidates:
        raise KongtongMonthlyReportGenerationError(
            "未知问题最终结果不存在。", code="DEPENDENCY_NOT_FOUND", source="unknown_issue"
        )
    confirmed = [
        (source, record)
        for source, record in candidates
        if record["status"] == "confirmed" and record["confirmed_at"]
    ]
    if not confirmed:
        raise KongtongMonthlyReportGenerationError(
            "未知问题最终结果尚未确认。",
            code="DEPENDENCY_NOT_CONFIRMED",
            source="unknown_issue",
        )
    source, record = max(confirmed, key=lambda item: str(item[1]["confirmed_at"]))
    data = record["data"]
    return data, {
        "status": "confirmed",
        "schema_version": data.get("schema_version"),
        "metadata_schema_version": UNKNOWN_ISSUE_FINAL_METADATA_VERSION,
        "confirmed_at": record["confirmed_at"],
        "data_sha256": record["data_sha256"],
        "data_file": record["data_file"],
        "metadata_file": record["metadata_file"],
        # Provenance of the confirmed channel: ai_analysis or excel_import.
        "source": source,
    }


def _load_confirmed_monthly_dependencies(
    store: MonthlyReportCycleStore, customer_id: str, period_key: str
) -> dict[str, dict[str, Any]]:
    traces: dict[str, dict[str, Any]] = {}
    for source, loader in (
        ("data_cleaning", store.load_data_cleaning),
        ("hot_intent", store.load_hot_intent),
    ):
        try:
            record = loader(customer_id, period_key, require_confirmed=True)
        except ReportCycleNotFoundError as exc:
            raise KongtongMonthlyReportGenerationError(
                f"{source}结果不存在。", code="DEPENDENCY_NOT_FOUND", source=source
            ) from exc
        except ReportCycleNotConfirmedError as exc:
            raise KongtongMonthlyReportGenerationError(
                f"{source}结果尚未确认。", code="DEPENDENCY_NOT_CONFIRMED", source=source
            ) from exc
        except ReportCycleIntegrityError as exc:
            raise KongtongMonthlyReportGenerationError(
                f"{source}artifact损坏：{exc}", code="DEPENDENCY_CORRUPTED", source=source
            ) from exc
        traces[source] = {
            "status": record.status,
            "schema_version": record.data.get("schema_version") or record.data.get("schemaVersion"),
            "metadata_schema_version": record.metadata.get("schemaVersion"),
            "confirmed_at": record.metadata.get("confirmedAt"),
            "data_sha256": record.metadata.get("dataSha256"),
        }
    return traces


def _extract_section(html: str, section_id: str) -> str:
    matches = list(
        re.finditer(rf'<section\b(?=[^>]*\bid="{re.escape(section_id)}")[^>]*>[\s\S]*?</section>', html)
    )
    if len(matches) != 1:
        raise KongtongMonthlyReportGenerationError(
            f"生成HTML缺少或重复section：{section_id}。", code="VALIDATION_FAILED", source="html"
        )
    return matches[0].group(0)


def _tag_fragments(html: str, tag: str) -> list[str]:
    return re.findall(rf'<{tag}\b[^>]*>[\s\S]*?</{tag}>', html, flags=re.IGNORECASE)


def _table_rows_after_heading(section: str, heading: str) -> list[list[str]]:
    match = re.search(
        rf'<h2>{re.escape(heading)}</h2>[\s\S]*?<table\b[^>]*>[\s\S]*?<tbody>([\s\S]*?)</tbody>',
        section,
    )
    if not match:
        raise KongtongMonthlyReportGenerationError(
            f"生成HTML缺少表格：{heading}。", code="VALIDATION_FAILED", source="html"
        )
    rows: list[list[str]] = []
    for raw_row in re.findall(r'<tr>([\s\S]*?)</tr>', match.group(1)):
        cells = [
            unescape(re.sub(r'<[^>]+>', "", cell)).strip()
            for cell in re.findall(r'<td\b[^>]*>([\s\S]*?)</td>', raw_row)
        ]
        if cells:
            rows.append(cells)
    return rows


def _format_number(value: object) -> str:
    return f"{int(value):,}"


def _format_rate(value: object) -> str:
    return f"{float(value) * 100:.1f}%"


def _validate_generated_html(
    template_html: str, rendered_html: str, report_data: Mapping[str, Any]
) -> dict[str, Any]:
    checks: list[str] = []
    expected_sections = [
        "call-data", "inbound-data", "outbound-data", "ai-service",
        "im-service", "intent", "observation", "uncovered",
    ]
    if report_data.get("schema_version") != REPORT_DATA_SCHEMA_VERSION:
        raise KongtongMonthlyReportGenerationError(
            "report-data版本不受支持。", code="VALIDATION_FAILED", source="report_data"
        )
    if report_data.get("customer_id") != "kongtong" or report_data.get("report_type") != "monthly":
        raise KongtongMonthlyReportGenerationError(
            "report-data身份错误。", code="VALIDATION_FAILED", source="report_data"
        )
    period = report_data["period"]
    title = f'<title>{REPORT_FILE_PREFIX}_{period["month_label"]}</title>'
    if title not in rendered_html:
        raise KongtongMonthlyReportGenerationError("HTML title校验失败。", code="VALIDATION_FAILED", source="html")
    period_text = f'{period["start_date"]} 至 {period["end_date"]}'
    if period_text not in rendered_html:
        raise KongtongMonthlyReportGenerationError("HTML统计周期校验失败。", code="VALIDATION_FAILED", source="html")
    checks.extend(["identity", "title", "cover_period"])

    actual_sections = [
        match.group(1)
        for match in re.finditer(r'<section\b[^>]*\bid="([^"]+)"[^>]*>', rendered_html)
    ]
    if any(section_id not in actual_sections for section_id in expected_sections):
        raise KongtongMonthlyReportGenerationError("HTML section结构不完整。", code="VALIDATION_FAILED", source="html")
    if _tag_fragments(template_html, "style") != _tag_fragments(rendered_html, "style"):
        raise KongtongMonthlyReportGenerationError("HTML CSS发生非预期变化。", code="VALIDATION_FAILED", source="html")
    if _tag_fragments(template_html, "script") != _tag_fragments(rendered_html, "script"):
        raise KongtongMonthlyReportGenerationError("HTML JavaScript发生非预期变化。", code="VALIDATION_FAILED", source="html")
    checks.extend(["section_structure", "css_unchanged", "javascript_unchanged"])

    body_expectations = {
        "inbound-data": [
            _format_number(report_data["inbound"]["monthly"]["total_calls"]),
            _format_number(report_data["inbound"]["monthly"]["human_answered_calls"]),
            _format_rate(report_data["inbound"]["monthly"]["human_answer_rate"]),
            _format_number(report_data["inbound"]["monthly"]["answered_within_30_seconds"]),
            _format_rate(report_data["inbound"]["monthly"]["answered_within_30_seconds_rate"]),
        ],
        "outbound-data": [
            _format_number(report_data["outbound"]["monthly"]["total_calls"]),
            _format_number(report_data["outbound"]["monthly"]["successful_calls"]),
            _format_rate(report_data["outbound"]["monthly"]["success_rate"]),
        ],
        "ai-service": [
            _format_number(report_data["ai"]["monthly"]["connected_sessions"]),
            _format_number(report_data["ai"]["monthly"]["fully_resolved_sessions"]),
            _format_rate(report_data["ai"]["monthly"]["self_service_resolution_rate"]),
        ],
        "im-service": [
            _format_number(report_data["im"]["monthly"]["total_sessions"]),
            _format_number(report_data["im"]["monthly"]["robot_sessions"]),
            _format_number(report_data["im"]["monthly"]["human_sessions"]),
            _format_rate(report_data["im"]["monthly"]["auto_resolution_rate"]),
        ],
    }
    for section_id, expected_values in body_expectations.items():
        section = _extract_section(rendered_html, section_id)
        if any(value not in section for value in expected_values):
            raise KongtongMonthlyReportGenerationError(
                f"{section_id}正文与report-data不一致。", code="VALIDATION_FAILED", source="html"
            )
    checks.append("business_copy")

    metric_tags = re.findall(r'<div\b(?=[^>]*\bdata-metric-key="[^"]+")[^>]*></div>', rendered_html)
    if len(metric_tags) != 7:
        raise KongtongMonthlyReportGenerationError("七个环比组件不完整。", code="VALIDATION_FAILED", source="html")
    metric_keys = {re.search(r'data-metric-key="([^"]+)"', tag).group(1) for tag in metric_tags}
    expected_metric_keys = {
        "inbound.total", "inbound.answerRate", "outbound.total", "outbound.successRate",
        "ai.solveRate", "im.totalConversations", "im.autoResolutionRate",
    }
    if metric_keys != expected_metric_keys:
        raise KongtongMonthlyReportGenerationError("环比组件数据校验失败。", code="VALIDATION_FAILED", source="html")
    metric_expectations = {
        "inbound.total": ("inbound_total_calls", report_data["inbound"]["monthly"]["total_calls"], False),
        "inbound.answerRate": ("inbound_human_answer_rate", report_data["inbound"]["monthly"]["human_answer_rate"], True),
        "outbound.total": ("outbound_total_calls", report_data["outbound"]["monthly"]["total_calls"], False),
        "outbound.successRate": ("outbound_success_rate", report_data["outbound"]["monthly"]["success_rate"], True),
        "ai.solveRate": ("ai_self_service_resolution_rate", report_data["ai"]["monthly"]["self_service_resolution_rate"], True),
        "im.totalConversations": ("im_total_sessions", report_data["im"]["monthly"]["total_sessions"], False),
        "im.autoResolutionRate": ("im_auto_resolution_rate", report_data["im"]["monthly"]["auto_resolution_rate"], True),
    }
    previous_metrics = report_data["previous_month"]["metrics"]
    for tag in metric_tags:
        key = re.search(r'data-metric-key="([^"]+)"', tag).group(1)
        previous_field, current, is_rate = metric_expectations[key]
        values = json.loads(re.search(r'data-values="([^"]+)"', tag).group(1))
        expected_values = [previous_metrics[previous_field], current]
        if is_rate:
            expected_values = [round(float(value) * 100, 1) for value in expected_values]
        else:
            expected_values = [int(value) if float(value).is_integer() else float(value) for value in expected_values]
        # Every monthly comparison uses the master's relative mode, so counts and
        # rates both render as a relative change percentage with a single "%".
        if 'data-change-mode="relative"' not in tag:
            raise KongtongMonthlyReportGenerationError(
                "环比组件未使用相对变化模式。", code="VALIDATION_FAILED", source="html"
            )
        if values != expected_values:
            raise KongtongMonthlyReportGenerationError("环比组件值与report-data不一致。", code="VALIDATION_FAILED", source="html")
    checks.append("seven_comparisons")

    intent_section = _extract_section(rendered_html, "intent")
    top_rows = _table_rows_after_heading(intent_section, "本月热门意图TOP20")
    tail_rows = _table_rows_after_heading(intent_section, "长尾意图明细")
    all_items = list(report_data["hot_intent"]["top20"]) + list(report_data["hot_intent"]["long_tail"])
    if len(top_rows) != min(20, len(all_items)) or len(tail_rows) != max(0, len(all_items) - 20):
        raise KongtongMonthlyReportGenerationError("Top20或长尾数量不一致。", code="VALIDATION_FAILED", source="html")
    if [int(row[0]) for row in top_rows + tail_rows] != list(range(1, len(all_items) + 1)):
        raise KongtongMonthlyReportGenerationError("热门意图排名不连续。", code="VALIDATION_FAILED", source="html")
    for row, item in zip(top_rows + tail_rows, all_items):
        if row[1] != str(item["intentName"]) or int(row[2].replace(",", "")) != item["hitCount"]:
            raise KongtongMonthlyReportGenerationError("热门意图表与report-data不一致。", code="VALIDATION_FAILED", source="html")
        if abs(float(row[3].rstrip("%")) / 100 - float(item["share"])) > 0.000051:
            raise KongtongMonthlyReportGenerationError("热门意图占比与report-data不一致。", code="VALIDATION_FAILED", source="html")
    previous_ranks = report_data["previous_month"].get("intent_rank_map") or {}
    for row, item in zip(top_rows, all_items[:20]):
        current_rank = int(item["rank"])
        previous_rank = previous_ranks.get(item["intentName"])
        expected_change = "新增" if previous_rank is None else (
            "不变" if int(previous_rank) == current_rank else
            f"↑{int(previous_rank) - current_rank}" if int(previous_rank) > current_rank else
            f"↓{current_rank - int(previous_rank)}"
        )
        if len(row) < 5 or row[4] != expected_change:
            raise KongtongMonthlyReportGenerationError("热门意图排名变化与上月HTML不一致。", code="VALIDATION_FAILED", source="html")
    if sum(int(item["hitCount"]) for item in all_items) != report_data["hot_intent"]["total_hit_count"]:
        raise KongtongMonthlyReportGenerationError("热门意图总命中数不一致。", code="VALIDATION_FAILED", source="report_data")
    # Report-only exclusions must be absent from the HTML intent detail while the
    # analysis scope keeps them: reconcile both sides so nothing is silently
    # dropped, and never accept an excluded intent back into the report.
    excluded_items = report_data["hot_intent"].get("excluded_intents") or []
    excluded_hits = sum(int(item["hit_count"]) for item in excluded_items)
    if report_data["hot_intent"].get("analysis_total_hit_count") != (
        report_data["hot_intent"]["total_hit_count"] + excluded_hits
    ):
        raise KongtongMonthlyReportGenerationError(
            "热门意图报告口径与冲销口径无法对账。", code="VALIDATION_FAILED", source="report_data"
        )
    for entry in excluded_items:
        name = str(entry.get("intent_name") or "")
        if name and name in intent_section:
            raise KongtongMonthlyReportGenerationError(
                f"报告专属排除意图仍出现在HTML中：{name}。", code="VALIDATION_FAILED", source="html"
            )
    checks.append("hot_intent_tables")

    unknown_section = _extract_section(rendered_html, "uncovered")
    unknown_rows = re.findall(r'<table\b[^>]*\bclass="[^"]*\bkb-table\b[^"]*"[^>]*>[\s\S]*?<tbody>([\s\S]*?)</tbody>', unknown_section)
    if len(unknown_rows) != 1 or len(re.findall(r'<tr>', unknown_rows[0])) != report_data["unknown_issue"]["count"]:
        raise KongtongMonthlyReportGenerationError("未覆盖问题数量不一致。", code="VALIDATION_FAILED", source="html")
    if any(item.get("current_status") != "待景区补充答案" for item in report_data["unknown_issue"]["items"]):
        raise KongtongMonthlyReportGenerationError("未覆盖问题包含非待补充项目。", code="VALIDATION_FAILED", source="report_data")
    if any(
        str(item.get(key) or "").strip()
        for item in report_data["unknown_issue"]["items"]
        for key in ("reply_answer", "answer", "回复答案")
    ):
        raise KongtongMonthlyReportGenerationError("未覆盖问题中存在已有答案项目。", code="VALIDATION_FAILED", source="report_data")
    checks.append("unknown_issue_table")

    observation = _extract_section(rendered_html, "observation")
    observation_values = [
        _format_number(report_data["data_observation"]["inbound"]["total_calls"]),
        _format_number(report_data["data_observation"]["outbound"]["total_calls"]),
        _format_number(report_data["data_observation"]["ai"]["connected_sessions"]),
        _format_number(report_data["data_observation"]["im"]["total_sessions"]),
        str(report_data["data_observation"]["unknown_issue_count"]),
    ]
    if any(value not in observation for value in observation_values):
        raise KongtongMonthlyReportGenerationError("数据观察与report-data不一致。", code="VALIDATION_FAILED", source="html")
    checks.append("data_observation")

    try:
        svg_audit = audit_kongtong_daily_svgs(rendered_html, report_data)
    except KongtongMonthlyHtmlWriterError as exc:
        raise KongtongMonthlyReportGenerationError(
            f"每日SVG校验失败：{exc}", code="VALIDATION_FAILED", source="svg"
        ) from exc
    checks.append("daily_svg")
    return {"status": "passed", "checks": checks, "errors": [], "warnings": [], "daily_svg": svg_audit}


def _safe_atomic_output(path: Path, content: bytes) -> None:
    if path.exists():
        raise KongtongMonthlyReportGenerationError(
            "输出文件已存在，禁止覆盖。", code="OUTPUT_ALREADY_EXISTS", source="output"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temporary.open("xb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise KongtongMonthlyReportGenerationError(
            "月报HTML无法安全写入。", code="OUTPUT_WRITE_FAILED", source="output"
        ) from exc


def _generate(
    *,
    customer_id: str,
    period_key: str,
    reports_directory: str | Path,
    output_path: str | Path | None,
    store: MonthlyReportCycleStore,
    unknown_issue: Mapping[str, Any],
    unknown_trace: Mapping[str, Any],
    allow_fixture: bool,
) -> dict[str, Any]:
    canonical_id = canonical_customer_id(customer_id)
    normalized_period = normalize_period_key(period_key)
    if canonical_id != "kongtong":
        raise KongtongMonthlyReportGenerationError(
            "完整月报生成service当前仅支持崆峒胜境。", code="UNSUPPORTED_CUSTOMER", source="customer_id"
        )
    template_path = locate_previous_month_html(reports_directory, normalized_period)
    target = Path(output_path) if output_path is not None else Path(reports_directory) / _report_filename(normalized_period)
    if target.resolve() == template_path.resolve() or target.exists():
        raise KongtongMonthlyReportGenerationError(
            "输出文件已存在或与母版相同，禁止覆盖。", code="OUTPUT_ALREADY_EXISTS", source="output"
        )
    try:
        report_data = (
            build_kongtong_monthly_report_data_from_historical_fixture(
                customer_id=canonical_id,
                period_key=normalized_period,
                unknown_issue_excel=unknown_trace["fixture_path"],
                previous_month_html=template_path,
                store=store,
            )
            if allow_fixture
            else build_kongtong_monthly_report_data(
                customer_id=canonical_id,
                period_key=normalized_period,
                unknown_issue_final=unknown_issue,
                previous_month_html=template_path,
                store=store,
            )
        )
        template_bytes = template_path.read_bytes()
        template_html = template_bytes.decode("utf-8")
        rendered_html = render_kongtong_monthly_html_with_daily_svg(template_html, report_data)
        validation = _validate_generated_html(template_html, rendered_html, report_data)
    except (KongtongMonthlyReportDataError, KongtongMonthlyHtmlWriterError, OSError, UnicodeError) as exc:
        raise KongtongMonthlyReportGenerationError(
            f"月报生成失败：{exc}", code="GENERATION_FAILED", source="report"
        ) from exc
    _safe_atomic_output(target, rendered_html.encode("utf-8"))
    source_artifacts = dict(report_data["source_artifacts"])
    source_artifacts["unknown_issue"] = dict(unknown_trace)
    source_artifacts["previous_html"] = {
        "period_key": _previous_period_key(normalized_period),
        "file_name": template_path.name,
        "size_bytes": len(template_bytes),
        "sha256": _sha256_bytes(template_bytes),
    }
    return {
        "output_path": str(target),
        "output_sha256": _sha256_bytes(target.read_bytes()),
        "customer_id": canonical_id,
        "period_key": normalized_period,
        "template_month": _previous_period_key(normalized_period),
        "validation": validation,
        "source_artifacts": source_artifacts,
        "report_data": report_data,
    }


def generate_kongtong_monthly_report(
    *,
    customer_id: str,
    period_key: str,
    reports_directory: str | Path,
    output_path: str | Path | None = None,
    store: MonthlyReportCycleStore | None = None,
) -> dict[str, Any]:
    """Production entry: require three confirmed artifacts and the exact previous-month HTML."""

    cycle_store = store or MonthlyReportCycleStore()
    canonical_id = canonical_customer_id(customer_id)
    normalized_period = normalize_period_key(period_key)
    if canonical_id != "kongtong":
        raise KongtongMonthlyReportGenerationError(
            "完整月报生成service当前仅支持崆峒胜境。", code="UNSUPPORTED_CUSTOMER", source="customer_id"
        )
    traces = _load_confirmed_monthly_dependencies(cycle_store, canonical_id, normalized_period)
    unknown, unknown_trace = load_confirmed_unknown_issue_final(cycle_store, canonical_id, normalized_period)
    result = _generate(
        customer_id=canonical_id,
        period_key=normalized_period,
        reports_directory=reports_directory,
        output_path=output_path,
        store=cycle_store,
        unknown_issue=unknown,
        unknown_trace=unknown_trace,
        allow_fixture=False,
    )
    result["source_artifacts"]["data_cleaning"] = traces["data_cleaning"]
    result["source_artifacts"]["hot_intent"] = traces["hot_intent"]
    return result


def generate_kongtong_monthly_report_from_historical_fixture(
    *,
    customer_id: str,
    period_key: str,
    reports_directory: str | Path,
    unknown_issue_excel: str | Path,
    output_path: str | Path,
    store: MonthlyReportCycleStore | None = None,
) -> dict[str, Any]:
    """Explicit validation-only entry; never used as a production fallback."""

    cycle_store = store or MonthlyReportCycleStore()
    canonical_id = canonical_customer_id(customer_id)
    normalized_period = normalize_period_key(period_key)
    traces = _load_confirmed_monthly_dependencies(cycle_store, canonical_id, normalized_period)
    fixture_path = Path(unknown_issue_excel)
    if not fixture_path.is_file():
        raise KongtongMonthlyReportGenerationError(
            "未知问题历史fixture不存在。", code="DEPENDENCY_NOT_FOUND", source="unknown_issue_fixture"
        )
    unknown_trace = {
        "status": "fixture",
        "fixture_path": fixture_path,
        "file_name": fixture_path.name,
        "size_bytes": fixture_path.stat().st_size,
        "sha256": _sha256_bytes(fixture_path.read_bytes()),
    }
    result = _generate(
        customer_id=canonical_id,
        period_key=normalized_period,
        reports_directory=reports_directory,
        output_path=output_path,
        store=cycle_store,
        unknown_issue={},
        unknown_trace=unknown_trace,
        allow_fixture=True,
    )
    result["source_artifacts"]["data_cleaning"] = traces["data_cleaning"]
    result["source_artifacts"]["hot_intent"] = traces["hot_intent"]
    result["source_artifacts"]["unknown_issue"].pop("fixture_path", None)
    return result


__all__ = [
    "KongtongMonthlyReportGenerationError",
    "generate_kongtong_monthly_report",
    "generate_kongtong_monthly_report_from_historical_fixture",
    "load_confirmed_unknown_issue_final",
    "locate_previous_month_html",
]
