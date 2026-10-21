"""Inject validated report-data into the locked weekly-report HTML template.

The fixed template predates the canonical ``report-data.schema.json`` shape.  This
module is the only adapter between the canonical model and the template's view
model.  It never reads Excel files and it never changes HTML, CSS, or JavaScript
outside the ``<script id="report-data" type="application/json">`` payload.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence

from app.services.report_data_builder import (
    DEFAULT_SCHEMA_PATH,
    ReportSchemaValidationError,
    validate_report_data,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TEMPLATE_PATH = PROJECT_ROOT / "app" / "templates" / "weekly_report_template.html"
_REPORT_DATA_OPEN = re.compile(
    rb"<script\b(?=[^>]*\bid\s*=\s*['\"]report-data['\"])(?=[^>]*\btype\s*=\s*['\"]application/json['\"])[^>]*>",
    re.IGNORECASE,
)
_SCRIPT_CLOSE = re.compile(rb"</script\s*>", re.IGNORECASE)
_PLACEHOLDER = re.compile(r"\{\{.*?\}\}", re.DOTALL)
_RATE_TOLERANCE = 1e-9


class ReportHtmlGenerationError(Exception):
    """Base error with a user-readable message."""


class ReportDataReadError(ReportHtmlGenerationError):
    """The canonical report-data input cannot be read."""


class ReportDataConsistencyError(ReportHtmlGenerationError):
    """Canonical report-data contains conflicting values."""


class ReportTemplateError(ReportHtmlGenerationError):
    """The fixed template is unavailable or has an invalid data region."""


class ReportHtmlWriteError(ReportHtmlGenerationError):
    """The generated HTML cannot be written."""


@dataclass(frozen=True)
class HtmlValidationCheck:
    code: str
    label: str
    detail: str

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "label": self.label, "detail": self.detail}


@dataclass(frozen=True)
class ReportHtmlGenerationResult:
    output_path: Path
    template_view_data: dict[str, Any]
    checks: tuple[HtmlValidationCheck, ...]
    template_sha256: str
    output_sha256: str

    def checks_as_dicts(self) -> list[dict[str, str]]:
        return [check.as_dict() for check in self.checks]


@dataclass(frozen=True)
class _TemplateParts:
    prefix: bytes
    data_bytes: bytes
    suffix: bytes
    newline: bytes


def _check(
    checks: list[HtmlValidationCheck], code: str, label: str, detail: str
) -> None:
    checks.append(HtmlValidationCheck(code=code, label=label, detail=detail))


def _read_bytes(path: Path, *, kind: str) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ReportTemplateError(f"{kind}无法读取：{path}。") from exc


def _split_template(template_bytes: bytes) -> _TemplateParts:
    openings = list(_REPORT_DATA_OPEN.finditer(template_bytes))
    if len(openings) != 1:
        raise ReportTemplateError(
            "固定HTML模板必须且只能包含一个id=\"report-data\"的JSON数据区，"
            f"当前找到{len(openings)}个。"
        )
    opening = openings[0]
    closing = _SCRIPT_CLOSE.search(template_bytes, opening.end())
    if closing is None:
        raise ReportTemplateError("固定HTML模板的report-data数据区缺少结束</script>标签。")
    newline = b"\r\n" if b"\r\n" in template_bytes else b"\n"
    return _TemplateParts(
        prefix=template_bytes[: opening.end()],
        data_bytes=template_bytes[opening.end() : closing.start()],
        suffix=template_bytes[closing.start() :],
        newline=newline,
    )


def _decode_json_object(payload: bytes, *, label: str) -> dict[str, Any]:
    try:
        decoded = payload.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ReportTemplateError(f"{label}不是有效的UTF-8文本。") from exc
    try:
        value = json.loads(decoded)
    except json.JSONDecodeError as exc:
        raise ReportTemplateError(
            f"{label}不是有效JSON（第{exc.lineno}行，第{exc.colno}列）。"
        ) from exc
    if not isinstance(value, dict):
        raise ReportTemplateError(f"{label}顶层必须是JSON对象。")
    return value


def load_report_data(
    report_data_path: str | Path,
    *,
    schema_path: str | Path = DEFAULT_SCHEMA_PATH,
) -> dict[str, Any]:
    """Read canonical report-data JSON and validate it against the formal Schema."""

    path = Path(report_data_path)
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise ReportDataReadError(f"report-data.json无法读取：{path}。") from exc
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ReportDataReadError(
            f"report-data.json格式错误（第{exc.lineno}行，第{exc.colno}列）。"
        ) from exc
    if not isinstance(value, dict):
        raise ReportDataReadError("report-data.json顶层必须是JSON对象。")
    try:
        validate_report_data(value, schema_path=schema_path)
    except ReportSchemaValidationError as exc:
        raise ReportDataReadError(f"report-data.json未通过Schema校验：{exc}") from exc
    return value


def _sum_present(rows: Sequence[Mapping[str, Any]], key: str) -> int | None:
    values = [row.get(key) for row in rows]
    if not values or any(value is None for value in values):
        return None
    return sum(int(value) for value in values)


def _assert_equal(label: str, actual: object, expected: object) -> None:
    if actual != expected:
        raise ReportDataConsistencyError(
            f"{label}不一致：汇总值为{actual!r}，按明细复算为{expected!r}。"
        )


def _assert_rate(label: str, actual: float | None, numerator: int | None, denominator: int | None) -> None:
    if actual is None or numerator is None or denominator is None:
        return
    expected = None if denominator == 0 else numerator / denominator
    if expected is None:
        raise ReportDataConsistencyError(f"{label}分母为0，但结果不是空值。")
    if not math.isclose(float(actual), expected, rel_tol=0, abs_tol=_RATE_TOLERANCE):
        raise ReportDataConsistencyError(
            f"{label}无法由分子/分母复算：当前值为{actual!r}，复算值为{expected!r}。"
        )


def validate_report_data_for_html(report_data: Mapping[str, Any]) -> tuple[HtmlValidationCheck, ...]:
    """Run the cross-field checks required before rendering the fixed template."""

    checks: list[HtmlValidationCheck] = []
    try:
        validate_report_data(report_data)
    except ReportSchemaValidationError as exc:
        raise ReportDataConsistencyError(f"report-data未通过Schema校验：{exc}") from exc
    _check(checks, "schema-valid", "Schema验证", "report-data符合正式JSON Schema。")

    period = report_data["basicInfo"]["reportPeriod"]
    start = date.fromisoformat(period["startDate"])
    end = date.fromisoformat(period["endDate"])
    if start > end:
        raise ReportDataConsistencyError("报告周期开始日期不能晚于结束日期。")

    call = report_data["callOverview"]
    summary = call["summary"]
    daily = call["dailyTrend"]
    if not daily:
        raise ReportDataConsistencyError("通话按日趋势为空，无法生成固定周报。")
    daily_dates = [date.fromisoformat(row["date"]) for row in daily]
    if daily_dates != sorted(daily_dates) or len(daily_dates) != len(set(daily_dates)):
        raise ReportDataConsistencyError("通话按日趋势日期必须唯一并按升序排列。")
    if daily_dates[0] != start or daily_dates[-1] != end:
        raise ReportDataConsistencyError("报告周期与通话按日趋势的最早/最晚日期不一致。")

    for summary_key, daily_key, label in (
        ("totalInboundCalls", "totalInboundCalls", "总呼入电话量"),
        ("switchboardExternalInboundCalls", "switchboardExternalInboundCalls", "总机外线呼入量"),
        ("inbound400Calls", "inbound400Calls", "400呼入量"),
        ("serviceCenterInboundCalls", "serviceCenterInboundCalls", "400服务中心呼入量"),
        ("serviceCenterAnsweredCalls", "serviceCenterAnsweredCalls", "400服务中心接通量"),
        ("manualInboundCalls", "manualInboundCalls", "人工接入量"),
        ("manualAnsweredCalls", "manualAnsweredCalls", "人工接通量"),
        ("outboundCalls", "outboundCalls", "呼出电话量"),
        ("outboundAnsweredCalls", "outboundAnsweredCalls", "呼出接通量"),
    ):
        recalculated = _sum_present(daily, daily_key)
        if summary.get(summary_key) is not None and recalculated is not None:
            _assert_equal(label, summary[summary_key], recalculated)
    _assert_rate(
        "呼入整体接通率",
        summary["overallInboundAnswerRate"],
        summary["serviceCenterAnsweredCalls"],
        summary["serviceCenterInboundCalls"],
    )
    _assert_rate(
        "人工接通率",
        summary["manualAnswerRate"],
        summary["manualAnsweredCalls"],
        summary["manualInboundCalls"],
    )
    _assert_rate(
        "呼出接通率",
        summary["outboundAnswerRate"],
        summary["outboundAnsweredCalls"],
        summary["outboundCalls"],
    )
    _check(
        checks,
        "call-data-reconciled",
        "通话数据复算",
        f"总呼入{summary['totalInboundCalls']}通；接通率与平均通话时长字段已校验。",
    )

    within20 = report_data["answerWithin20Seconds"]
    _assert_rate(
        "20秒接通率",
        within20["currentRate"],
        within20["within20SecondsCalls"],
        within20["denominatorManualCalls"],
    )
    within_daily = within20["dailyTrend"]
    _assert_equal(
        "20秒接通分子",
        within20["within20SecondsCalls"],
        _sum_present(within_daily, "within20SecondsCalls"),
    )
    _assert_equal(
        "20秒接通分母",
        within20["denominatorManualCalls"],
        _sum_present(within_daily, "denominatorManualCalls"),
    )
    _check(
        checks,
        "within-20s-reconciled",
        "20秒接通率复算",
        f"{within20['within20SecondsCalls']}/{within20['denominatorManualCalls']}可复算。",
    )

    ai = report_data["aiAutoResolution"]
    _assert_rate(
        "AI全自动解决率",
        ai["currentRate"],
        ai["fullyResolvedSessions"],
        ai["aiSessions"],
    )
    _assert_equal("AI接入量", ai["aiSessions"], _sum_present(ai["dailyTrend"], "aiSessions"))
    _assert_equal(
        "AI全自动解决量",
        ai["fullyResolvedSessions"],
        _sum_present(ai["dailyTrend"], "fullyResolvedSessions"),
    )
    _check(
        checks,
        "ai-resolution-reconciled",
        "AI解决率复算",
        f"{ai['fullyResolvedSessions']}/{ai['aiSessions']}可复算。",
    )

    intents = report_data["hotIntents"]
    top20 = intents["top20"]
    tail = intents["longTail"]
    tail_items = tail["items"]
    if len(top20) != 20 or [row["rank"] for row in top20] != list(range(1, 21)):
        raise ReportDataConsistencyError("热门意图Top20必须正好包含排名1—20。")
    expected_tail_ranks = list(range(21, 21 + len(tail_items)))
    if [row["rank"] for row in tail_items] != expected_tail_ranks:
        raise ReportDataConsistencyError("热门意图长尾必须从排名21开始连续排列。")
    _assert_equal("长尾意图数", tail["intentCount"], len(tail_items))
    _assert_equal("长尾命中次数", tail["hitCount"], sum(row["hitCount"] for row in tail_items))
    all_items = list(top20) + list(tail_items)
    _assert_equal("有效意图数", intents["totalValidIntentCount"], len(all_items))
    _assert_equal("热门意图总命中次数", intents["totalHitCount"], sum(row["hitCount"] for row in all_items))
    if intents["top3"] != top20[:3]:
        raise ReportDataConsistencyError("热门意图Top3必须与Top20前三项完全一致。")
    _check(
        checks,
        "hot-intent-reconciled",
        "热门意图复算",
        f"Top20共20条，长尾{len(tail_items)}条，总命中{intents['totalHitCount']}次。",
    )

    knowledge = report_data["knowledgeBase"]
    rows = knowledge["items"]
    if knowledge["totalEntries"] is not None:
        _assert_equal("知识库总条数", knowledge["totalEntries"], len(rows))
    if knowledge["newEntryCount"] is not None:
        _assert_equal(
            "知识库新增数量",
            knowledge["newEntryCount"],
            sum(bool(row["isNew"]) for row in rows),
        )
    if knowledge["adjustedEntryCount"] is not None:
        _assert_equal(
            "知识库调整数量",
            knowledge["adjustedEntryCount"],
            sum(bool(row["isAdjusted"]) for row in rows),
        )
    _check(
        checks,
        "knowledge-base-reconciled",
        "知识库条数复算",
        f"共{len(rows)}条；原始问题和原始答案将逐条原样注入。",
    )
    return tuple(checks)


def _rate_to_percent(value: float | None) -> float | None:
    return None if value is None else float(value) * 100


def _previous_value(report_data: Mapping[str, Any], metric_key: str) -> int | float | None:
    matches = [
        item["previousValue"]
        for item in report_data["callOverview"]["weekOverWeek"]
        if item["metricKey"] == metric_key
    ]
    if len(matches) > 1:
        raise ReportDataConsistencyError(f"环比指标{metric_key!r}出现重复记录。")
    return matches[0] if matches else None


def _rank_text(rank: int | None) -> str:
    if rank is None:
        return ""
    return f"{rank:02d}" if rank < 100 else str(rank)


def _intent_view_row(item: Mapping[str, Any], *, show_change: bool) -> dict[str, Any]:
    change = item.get("rankChange") or {}
    return {
        "rank": _rank_text(item.get("rank")),
        "name": item.get("intentName", ""),
        "hits": item.get("hitCount"),
        "ratio": _rate_to_percent(item.get("share")),
        "rankChange": (change.get("displayText") or "") if show_change else "",
    }


def _static_template_settings(template_data: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any], Any]:
    old_meta = template_data.get("meta") if isinstance(template_data.get("meta"), Mapping) else {}
    old_baseline = (
        template_data.get("baseline")
        if isinstance(template_data.get("baseline"), Mapping)
        else {}
    )
    metric_config = template_data.get("metricConfig")
    if not isinstance(metric_config, Mapping):
        metric_config = {}
    meta = {
        "kicker": old_meta.get("kicker", "华客呼叫中心话务系统"),
        "toc": copy.deepcopy(old_meta.get("toc", [])),
        "footer": old_meta.get(
            "footer",
            "数据口径：以本周Excel数据表中可读取或可计算的通话、AI会话和意图数据为准。",
        ),
    }
    baseline = {"sections": copy.deepcopy(old_baseline.get("sections", []))}
    return meta, baseline, copy.deepcopy(dict(metric_config))


def build_template_view_data(
    report_data: Mapping[str, Any],
    *,
    template_data: Mapping[str, Any],
    template_name: str,
) -> dict[str, Any]:
    """Map canonical Schema 1.1 data to the locked template's existing view model."""

    validate_report_data_for_html(report_data)
    static_meta, baseline, metric_config = _static_template_settings(template_data)
    basic = report_data["basicInfo"]
    period = basic["reportPeriod"]
    start = date.fromisoformat(period["startDate"])
    end = date.fromisoformat(period["endDate"])
    span = (end - start).days + 1
    previous_start = start - timedelta(days=span)
    previous_end = start - timedelta(days=1)

    def short_range(first: date, last: date, separator: str = "-") -> str:
        return f"{first:%m.%d}{separator}{last:%m.%d}"

    source_files = basic["sourceFiles"]
    baseline.update(
        {
            "sourceFile": template_name,
            "dataSources": [
                value
                for value in (
                    source_files["mainDataWorkbook"],
                    source_files["hotIntentWorkbook"],
                    source_files["knowledgeBaseWorkbook"],
                )
                if value
            ],
        }
    )
    static_meta.update(
        {
            "title": f"{basic['clientName']}数据周报",
            "customerName": basic["clientName"],
            "period": f"{end.isocalendar().year}年第{end.isocalendar().week}周（{short_range(start, end, '—')}）",
            "previousWeekLabel": short_range(previous_start, previous_end),
            "currentWeekLabel": short_range(start, end),
        }
    )

    call = report_data["callOverview"]
    summary = call["summary"]
    daily = call["dailyTrend"]
    within20 = report_data["answerWithin20Seconds"]
    within_by_date = {row["date"]: row for row in within20["dailyTrend"]}
    call_dates = {row["date"] for row in daily}
    if set(within_by_date) != call_dates:
        raise ReportDataConsistencyError("20秒接通率按日日期与通话按日日期不一致。")

    ai = report_data["aiAutoResolution"]
    ai_dates = {row["date"] for row in ai["dailyTrend"]}
    if ai_dates != call_dates:
        raise ReportDataConsistencyError("AI解决率按日日期与通话按日日期不一致。")

    intents = report_data["hotIntents"]
    knowledge = report_data["knowledgeBase"]
    satisfaction = report_data["satisfaction"]

    return {
        "baseline": baseline,
        "meta": static_meta,
        "metricConfig": metric_config,
        "overview": {
            "daily": [
                {
                    "date": row["date"],
                    "switchboard": row["switchboardExternalInboundCalls"],
                    "service400": row["inbound400Calls"],
                }
                for row in daily
            ],
            "previousTotal": _previous_value(report_data, "totalInboundCalls"),
            "switchboardBreakdown": {
                "toServiceCenter": summary["transferTo400ServiceCenterCalls"],
                "toExtension": summary["transferToOfficeExtensionCalls"],
                "toLogistics": summary["afterHoursTransferToLogisticsCalls"],
                "hangupAfterGreeting": summary["hangupAfterWelcomeCalls"],
            },
        },
        "serviceInbound": {
            "daily": [
                {
                    "date": row["date"],
                    "connected": row["serviceCenterAnsweredCalls"],
                    "total": row["serviceCenterInboundCalls"],
                    "rate": _rate_to_percent(row["overallInboundAnswerRate"]),
                }
                for row in daily
            ],
            "previousTotal": _previous_value(report_data, "serviceCenterInboundCalls"),
            "previousRate": _rate_to_percent(
                _previous_value(report_data, "overallInboundAnswerRate")
            ),
        },
        "serviceManual": {
            "daily": [
                {
                    "date": row["date"],
                    "connected": row["manualAnsweredCalls"],
                    "total": row["manualInboundCalls"],
                    "answerRate": _rate_to_percent(row["manualAnswerRate"]),
                    "within20s": within_by_date[row["date"]]["within20SecondsCalls"],
                    "rate20s": _rate_to_percent(within_by_date[row["date"]]["rate"]),
                }
                for row in daily
            ],
            "previousAnswerRate": _rate_to_percent(
                _previous_value(report_data, "manualAnswerRate")
            ),
            "previous20sRate": _rate_to_percent(within20["previousRate"]),
        },
        "serviceDuration": {
            "averageDuration": {
                "previous": _previous_value(report_data, "averageCallDurationSeconds"),
                "current": summary["averageCallDurationSeconds"],
            },
            "satisfaction": {
                "previousReviews": satisfaction.get("previousResponseCount"),
                "previousPositive": satisfaction.get("previousPositiveCount"),
                "currentReviews": satisfaction["responseCount"],
                "currentPositive": satisfaction["positiveCount"],
            },
        },
        "serviceOutbound": {
            "daily": [
                {
                    "date": row["date"],
                    "connected": row["outboundAnsweredCalls"],
                    "total": row["outboundCalls"],
                    "rate": _rate_to_percent(row["outboundAnswerRate"]),
                }
                for row in daily
            ],
            "previousTotal": _previous_value(report_data, "outboundCalls"),
            "previousRate": _rate_to_percent(
                _previous_value(report_data, "outboundAnswerRate")
            ),
        },
        "aiService": {
            "daily": [
                {
                    "date": row["date"],
                    "sessions": row["aiSessions"],
                    "resolved": row["fullyResolvedSessions"],
                    "resolutionRate": _rate_to_percent(row["rate"]),
                }
                for row in ai["dailyTrend"]
            ],
            "previousResolutionRate": _rate_to_percent(ai["previousRate"]),
            "monthly": [
                {"month": row["month"].replace("-", "."), "rate": _rate_to_percent(row["rate"])}
                for row in ai["monthlyTrend"]
            ],
        },
        "intent": {
            "newQuestions": list(report_data["newQuestions"]),
            "totalHits": intents["totalHitCount"],
            "effectiveIntentCount": intents["totalValidIntentCount"],
            "top20": [
                _intent_view_row(row, show_change=True) for row in intents["top20"]
            ],
            "longTail": [
                _intent_view_row(row, show_change=False)
                for row in intents["longTail"]["items"]
            ],
        },
        "knowledgeBase": {
            "newEntryCount": knowledge["newEntryCount"],
            "adjustedEntryCount": knowledge["adjustedEntryCount"],
            "rows": [
                {
                    "no": _rank_text(row["sequenceNumber"]),
                    "intent": row["originalQuestion"],
                    "answer": row["originalAnswer"],
                    "isNew": row["isNew"],
                    "isAdjusted": row["isAdjusted"],
                    "status": row["status"] or "",
                    "remark": row["remark"] or "",
                }
                for row in knowledge["items"]
            ]
        },
    }


def _serialize_for_script(value: Mapping[str, Any], newline: bytes) -> bytes:
    text = json.dumps(value, ensure_ascii=False, indent=2)
    # Prevent user-provided text from terminating the inert JSON script element.
    text = text.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    if newline == b"\r\n":
        text = text.replace("\n", "\r\n")
    return newline + text.encode("utf-8") + newline


def _validate_generated_html(
    *,
    template_parts: _TemplateParts,
    output_bytes: bytes,
    source_data: Mapping[str, Any],
    expected_view_data: Mapping[str, Any],
) -> tuple[HtmlValidationCheck, ...]:
    checks: list[HtmlValidationCheck] = []
    output_parts = _split_template(output_bytes)
    if output_parts.prefix != template_parts.prefix or output_parts.suffix != template_parts.suffix:
        raise ReportTemplateError("生成结果修改了report-data数据区以外的HTML/CSS/JS内容。")
    _check(
        checks,
        "template-locked",
        "固定模板完整性",
        "HTML结构、CSS和JS与模板逐字节一致，仅report-data内容不同。",
    )

    embedded = _decode_json_object(output_parts.data_bytes, label="生成HTML中的report-data数据区")
    if embedded != expected_view_data:
        raise ReportTemplateError("生成HTML内嵌数据与预期模板视图数据不一致。")
    _check(checks, "embedded-json-valid", "内嵌JSON", "report-data数据区可被完整解析。")

    try:
        html_text = output_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ReportTemplateError("生成HTML不是有效的UTF-8文件。") from exc
    if _PLACEHOLDER.search(html_text):
        raise ReportTemplateError("生成HTML仍包含{{...}}占位符。")
    if "【在这里填写】" in html_text:
        raise ReportTemplateError("生成HTML仍包含“【在这里填写】”占位内容。")
    if "\ufffd" in html_text:
        raise ReportTemplateError("生成HTML包含Unicode替换字符，可能存在乱码。")
    _check(checks, "html-text-clean", "文本完整性", "未发现模板占位符或Unicode乱码标记。")

    summary = source_data["callOverview"]["summary"]
    overview = embedded["overview"]
    _assert_equal(
        "HTML总呼入电话量",
        summary["totalInboundCalls"],
        sum((row["switchboard"] or 0) + (row["service400"] or 0) for row in overview["daily"]),
    )
    _assert_equal(
        "HTML平均通话时长",
        summary["averageCallDurationSeconds"],
        embedded["serviceDuration"]["averageDuration"]["current"],
    )
    satisfaction = source_data["satisfaction"]
    embedded_satisfaction = embedded["serviceDuration"]["satisfaction"]
    _assert_equal(
        "HTML本期满意度参评数",
        satisfaction["responseCount"],
        embedded_satisfaction["currentReviews"],
    )
    _assert_equal(
        "HTML本期满意度好评数",
        satisfaction["positiveCount"],
        embedded_satisfaction["currentPositive"],
    )
    if "previousResponseCount" in satisfaction:
        _assert_equal(
            "HTML上期满意度参评数",
            satisfaction["previousResponseCount"],
            embedded_satisfaction["previousReviews"],
        )
    if "previousPositiveCount" in satisfaction:
        _assert_equal(
            "HTML上期满意度好评数",
            satisfaction["previousPositiveCount"],
            embedded_satisfaction["previousPositive"],
        )
    _assert_rate(
        "HTML呼入整体接通率",
        summary["overallInboundAnswerRate"],
        sum((row["connected"] or 0) for row in embedded["serviceInbound"]["daily"]),
        sum((row["total"] or 0) for row in embedded["serviceInbound"]["daily"]),
    )
    _check(checks, "html-call-data", "HTML通话数据", "总呼入、接通率、平均通话时长和满意度与report-data一致。")

    within = source_data["answerWithin20Seconds"]
    embedded_manual = embedded["serviceManual"]["daily"]
    _assert_equal("HTML 20秒接通分子", within["within20SecondsCalls"], sum(row["within20s"] for row in embedded_manual))
    _assert_equal("HTML 20秒接通分母", within["denominatorManualCalls"], sum(row["total"] for row in embedded_manual))
    _assert_rate("HTML 20秒接通率", within["currentRate"], sum(row["within20s"] for row in embedded_manual), sum(row["total"] for row in embedded_manual))
    _check(checks, "html-within-20s", "HTML 20秒接通率", "分子、分母和百分比与report-data一致。")

    ai = source_data["aiAutoResolution"]
    embedded_ai = embedded["aiService"]["daily"]
    _assert_equal("HTML AI接入量", ai["aiSessions"], sum(row["sessions"] for row in embedded_ai))
    _assert_equal("HTML AI解决量", ai["fullyResolvedSessions"], sum(row["resolved"] for row in embedded_ai))
    _assert_rate("HTML AI解决率", ai["currentRate"], sum(row["resolved"] for row in embedded_ai), sum(row["sessions"] for row in embedded_ai))
    _check(checks, "html-ai-resolution", "HTML AI解决率", "AI接入量、解决量和解决率可复算。")

    intents = source_data["hotIntents"]
    embedded_intent = embedded["intent"]
    _assert_equal("HTML Top20数量", len(embedded_intent["top20"]), 20)
    _assert_equal("HTML长尾数量", len(embedded_intent["longTail"]), len(intents["longTail"]["items"]))
    _assert_equal(
        "HTML意图总命中次数",
        embedded_intent["totalHits"],
        sum(row["hits"] for row in embedded_intent["top20"] + embedded_intent["longTail"]),
    )
    _check(checks, "html-hot-intents", "HTML热门意图", "Top20、排名21以后长尾及总命中次数一致。")

    source_kb = source_data["knowledgeBase"]
    embedded_kb = embedded["knowledgeBase"]["rows"]
    if source_kb["totalEntries"] is not None:
        _assert_equal("HTML知识库条数", len(embedded_kb), source_kb["totalEntries"])
    for index, (source_row, target_row) in enumerate(zip(source_kb["items"], embedded_kb), start=1):
        if source_row["originalQuestion"] != target_row["intent"]:
            raise ReportDataConsistencyError(f"知识库第{index}条原始问题在HTML映射中发生变化。")
        if source_row["originalAnswer"] != target_row["answer"]:
            raise ReportDataConsistencyError(f"知识库第{index}条回复答案在HTML映射中发生变化。")
    _check(checks, "html-knowledge-base", "HTML知识库", f"{len(embedded_kb)}条问题和回复答案均保持原文。")
    return tuple(checks)


def generate_report_html(
    report_data_path: str | Path,
    template_path: str | Path,
    output_path: str | Path,
    *,
    schema_path: str | Path = DEFAULT_SCHEMA_PATH,
) -> ReportHtmlGenerationResult:
    """Generate one self-contained HTML report from canonical report-data JSON."""

    source_data = load_report_data(report_data_path, schema_path=schema_path)
    checks = list(validate_report_data_for_html(source_data))
    template = Path(template_path)
    template_bytes = _read_bytes(template, kind="固定HTML模板")
    parts = _split_template(template_bytes)
    template_data = _decode_json_object(parts.data_bytes, label="固定模板report-data数据区")
    view_data = build_template_view_data(
        source_data,
        template_data=template_data,
        template_name=template.name,
    )
    output_bytes = parts.prefix + _serialize_for_script(view_data, parts.newline) + parts.suffix
    checks.extend(
        _validate_generated_html(
            template_parts=parts,
            output_bytes=output_bytes,
            source_data=source_data,
            expected_view_data=view_data,
        )
    )

    destination = Path(output_path)
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(output_bytes)
    except OSError as exc:
        raise ReportHtmlWriteError(f"周报HTML无法写入：{destination}。") from exc

    return ReportHtmlGenerationResult(
        output_path=destination.resolve(),
        template_view_data=view_data,
        checks=tuple(checks),
        template_sha256=hashlib.sha256(template_bytes).hexdigest(),
        output_sha256=hashlib.sha256(output_bytes).hexdigest(),
    )


__all__ = [
    "DEFAULT_TEMPLATE_PATH",
    "HtmlValidationCheck",
    "ReportDataConsistencyError",
    "ReportDataReadError",
    "ReportHtmlGenerationError",
    "ReportHtmlGenerationResult",
    "ReportHtmlWriteError",
    "ReportTemplateError",
    "build_template_view_data",
    "generate_report_html",
    "load_report_data",
    "validate_report_data_for_html",
]
