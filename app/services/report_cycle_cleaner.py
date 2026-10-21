"""Three-source report-cycle cleaning independent from weekly HTML generation."""

from __future__ import annotations

import hashlib
import json
import math
import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence

from app.services.ai_read_data_builder import (
    CALL_DETAIL_HEADERS,
    MONTHLY_HISTORY_LIMIT,
    CallRecord,
    DataConsistencyError,
    WorkbookValidationError,
    _calculate_metrics,
    _parse_monthly_update,
    _read_ai_statistics,
    _read_call_records,
    _read_platform,
    _text,
    is_rolling_history_date,
)
from app.services.report_cycle_store import (
    CLEANED_DATA_SCHEMA_VERSION,
    ReportCycleIntegrityError,
    ReportCycleRecord,
    ReportCycleStore,
)
from app.services.report_data_builder import (
    _comparison,
    _rate_change_payload,
    validate_report_data,
)
from app.services.knowledge_base_snapshot_store import KnowledgeBaseSnapshotStore


class ReportCycleCleaningError(Exception):
    """The independent cleaning flow cannot produce a reviewable cycle."""


class HistoricalInitializationError(ReportCycleCleaningError):
    """A legacy report-data or HTML file cannot initialize cycle history."""


@dataclass(frozen=True)
class ReportCycleCleaningResult:
    cycle: ReportCycleRecord
    review_summary: Mapping[str, Any]


def _ratio(numerator: int, denominator: int) -> float | None:
    return None if denominator == 0 else numerator / denominator


def _json_value(value: object) -> object:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    return str(value)


def _serialize_call_record(record: CallRecord) -> dict[str, Any]:
    return {
        "raw": [_json_value(value) for value in record.raw],
        "callDateTime": record.call_datetime.isoformat(sep=" "),
        "callDate": record.call_date.isoformat(),
        "callHour": record.call_hour,
        "waitSeconds": record.wait_seconds,
        "waitGroup": record.wait_group,
    }


def _deserialize_call_record(payload: Mapping[str, Any]) -> CallRecord:
    raw = payload.get("raw")
    if not isinstance(raw, list) or len(raw) != len(CALL_DETAIL_HEADERS):
        raise ReportCycleIntegrityError("上一周期通话明细滚动记录字段数量不正确。")
    try:
        call_datetime = datetime.fromisoformat(str(payload["callDateTime"]))
        call_date = date.fromisoformat(str(payload["callDate"]))
        call_hour = int(payload["callHour"])
        wait_seconds = int(payload["waitSeconds"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ReportCycleIntegrityError("上一周期通话明细滚动记录格式不正确。") from exc
    return CallRecord(
        raw=tuple(raw),
        call_datetime=call_datetime,
        call_date=call_date,
        call_hour=call_hour,
        wait_seconds=wait_seconds,
        wait_group=str(payload.get("waitGroup") or ""),
    )


def _monthly_history(
    previous: Sequence[Mapping[str, Any]],
    *,
    month: str | None,
    resolution_rate: object | None,
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    previous_key: tuple[int, int] | None = None
    seen: set[tuple[int, int]] = set()
    for index, row in enumerate(previous, start=1):
        match = re.fullmatch(r"(\d{4})-(0[1-9]|1[0-2])", str(row.get("month") or ""))
        if not match:
            raise ReportCycleIntegrityError(f"上一周期月度AI解决率第{index}项月份格式错误。")
        key = (int(match.group(1)), int(match.group(2)))
        if key in seen:
            raise ReportCycleIntegrityError(f"上一周期月度AI解决率存在重复月份：{key[0]:04d}-{key[1]:02d}。")
        if previous_key is not None and key <= previous_key:
            raise ReportCycleIntegrityError("上一周期月度AI解决率必须按月份升序排列。")
        try:
            rate = float(row.get("rate"))
        except (TypeError, ValueError) as exc:
            raise ReportCycleIntegrityError(f"上一周期月度AI解决率第{index}项解决率无效。") from exc
        if not math.isfinite(rate) or not 0 <= rate <= 1:
            raise ReportCycleIntegrityError(f"上一周期月度AI解决率第{index}项必须在0到1之间。")
        normalized.append({"month": f"{key[0]:04d}-{key[1]:02d}", "rate": rate})
        seen.add(key)
        previous_key = key

    update = _parse_monthly_update(month, resolution_rate)
    if update is None:
        return normalized
    update_key, update_rate = update
    update_month = f"{update_key[0]:04d}-{update_key[1]:02d}"
    for row in normalized:
        if row["month"] == update_month:
            row["rate"] = update_rate
            return normalized
    normalized.append({"month": update_month, "rate": update_rate})
    normalized.sort(key=lambda row: row["month"])
    return normalized[-MONTHLY_HISTORY_LIMIT:]


def _previous_business(cycle: ReportCycleRecord) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    cleaned = cycle.cleaned_data
    business = cleaned.get("businessData")
    rolling = cleaned.get("rollingState")
    if not isinstance(business, Mapping) or not isinstance(rolling, Mapping):
        raise ReportCycleIntegrityError("上一周期cleaned-data缺少业务数据或滚动状态。")
    return business, rolling


def _build_business_data(
    *,
    period_dates: Sequence[date],
    metrics: Mapping[str, Any],
    platform_values: Mapping[str, object],
    previous_business: Mapping[str, Any],
    monthly_trend: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    previous_summary = previous_business["callOverview"]["summary"]
    previous_20 = previous_business["answerWithin20Seconds"]
    previous_satisfaction = previous_business["satisfaction"]
    previous_ai = previous_business["aiAutoResolution"]
    daily_trend: list[dict[str, Any]] = []
    for current_date in period_dates:
        day = metrics["daily"][current_date]
        daily_trend.append(
            {
                "date": current_date.isoformat(),
                "totalInboundCalls": day["switchboardExternal"] + day["inbound400"],
                "switchboardExternalInboundCalls": day["switchboardExternal"],
                "inbound400Calls": day["inbound400"],
                "serviceCenterInboundCalls": day["serviceInbound"],
                "serviceCenterAnsweredCalls": day["inboundAnswered"],
                "overallInboundAnswerRate": day["inboundRate"],
                "manualInboundCalls": day["manualTotal"],
                "manualAnsweredCalls": day["manualAnswered"],
                "manualAnswerRate": day["manualRate"],
                "outboundCalls": day["outboundTotal"],
                "outboundAnsweredCalls": day["outboundAnswered"],
                "outboundAnswerRate": day["outboundRate"],
            }
        )
    total = metrics["totals"]
    summary = {
        "totalInboundCalls": total["totalInbound"],
        "switchboardExternalInboundCalls": total["switchboardExternal"],
        "inbound400Calls": total["inbound400"],
        "transferTo400ServiceCenterCalls": total["transfer400"],
        "transferToOfficeExtensionCalls": total["officeExtension"],
        "afterHoursTransferToLogisticsCalls": total["logistics"],
        "hangupAfterWelcomeCalls": total["welcomeHangup"],
        "serviceCenterInboundCalls": total["serviceInbound"],
        "serviceCenterAnsweredCalls": total["inboundAnswered"],
        "overallInboundAnswerRate": total["inboundRate"],
        "manualInboundCalls": total["manualTotal"],
        "manualAnsweredCalls": total["manualAnswered"],
        "manualAnswerRate": total["manualRate"],
        "outboundCalls": total["outboundTotal"],
        "outboundAnsweredCalls": total["outboundAnswered"],
        "outboundAnswerRate": total["outboundRate"],
        "averageCallDurationSeconds": int(platform_values["averageDuration"]),
    }
    comparisons = [
        _comparison(metric_key="totalInboundCalls", label="总呼入电话量", unit="count", current=summary["totalInboundCalls"], previous=previous_summary["totalInboundCalls"]),
        _comparison(metric_key="serviceCenterInboundCalls", label="400服务中心呼入量", unit="count", current=summary["serviceCenterInboundCalls"], previous=previous_summary["serviceCenterInboundCalls"]),
        _comparison(metric_key="overallInboundAnswerRate", label="400服务中心整体接通率", unit="rate", current=summary["overallInboundAnswerRate"], previous=previous_summary["overallInboundAnswerRate"]),
        _comparison(metric_key="manualAnswerRate", label="人工接通率", unit="rate", current=summary["manualAnswerRate"], previous=previous_summary["manualAnswerRate"]),
        _comparison(metric_key="averageCallDurationSeconds", label="平均通话时长", unit="seconds", current=summary["averageCallDurationSeconds"], previous=previous_summary["averageCallDurationSeconds"]),
        _comparison(metric_key="outboundCalls", label="呼出电话量", unit="count", current=summary["outboundCalls"], previous=previous_summary["outboundCalls"]),
        _comparison(metric_key="outboundAnswerRate", label="呼出接通率", unit="rate", current=summary["outboundAnswerRate"], previous=previous_summary["outboundAnswerRate"]),
    ]
    within_change = _rate_change_payload(total["within20Rate"], previous_20["currentRate"])
    ai_change = _rate_change_payload(total["aiRate"], previous_ai["currentRate"])
    return {
        "callOverview": {
            "summary": summary,
            "dailyTrend": daily_trend,
            "weekOverWeek": comparisons,
        },
        "answerWithin20Seconds": {
            "within20SecondsCalls": total["within20"],
            "denominatorManualCalls": total["manualTotal"],
            "currentRate": total["within20Rate"],
            "previousRate": previous_20["currentRate"],
            **within_change,
            "dailyTrend": [
                {
                    "date": current_date.isoformat(),
                    "within20SecondsCalls": metrics["daily"][current_date]["within20"],
                    "denominatorManualCalls": metrics["daily"][current_date]["manualTotal"],
                    "rate": metrics["daily"][current_date]["within20Rate"],
                }
                for current_date in period_dates
            ],
        },
        "satisfaction": {
            "responseCount": int(platform_values["responseCount"]),
            "positiveCount": int(platform_values["positiveCount"]),
            "positiveRate": _ratio(
                int(platform_values["positiveCount"]),
                int(platform_values["responseCount"]),
            ),
            "previousResponseCount": previous_satisfaction.get("responseCount"),
            "previousPositiveCount": previous_satisfaction.get("positiveCount"),
            "previousPositiveRate": _ratio(
                previous_satisfaction.get("positiveCount"),
                previous_satisfaction.get("responseCount"),
            ) if (
                previous_satisfaction.get("positiveCount") is not None
                and previous_satisfaction.get("responseCount") is not None
            ) else None,
        },
        "aiAutoResolution": {
            "aiSessions": total["aiSessions"],
            "fullyResolvedSessions": total["aiResolved"],
            "currentRate": total["aiRate"],
            "previousRate": previous_ai["currentRate"],
            **ai_change,
            "dailyTrend": [
                {
                    "date": current_date.isoformat(),
                    "aiSessions": metrics["daily"][current_date]["aiSessions"],
                    "fullyResolvedSessions": metrics["daily"][current_date]["aiResolved"],
                    "rate": _ratio(
                        metrics["daily"][current_date]["aiResolved"],
                        metrics["daily"][current_date]["aiSessions"],
                    ),
                }
                for current_date in period_dates
            ],
            "monthlyTrend": [dict(row) for row in monthly_trend],
        },
    }


def clean_report_cycle(
    call_detail_excel: str | Path,
    service_ai_excel: str | Path,
    ai_statistics_excel: str | Path,
    *,
    store: ReportCycleStore | None = None,
    monthly_ai_month: str | None = None,
    monthly_ai_resolution_rate: object | None = None,
) -> ReportCycleCleaningResult:
    """Create a reviewable draft from only the three current-period source files."""

    cycle_store = store or ReportCycleStore()
    try:
        current_records, _ = _read_call_records(call_detail_excel, label="本期通话详单")
        start = min(record.call_date for record in current_records)
        end = max(record.call_date for record in current_records)
        if (end - start).days != 6:
            raise WorkbookValidationError(
                f"本期通话详单应覆盖连续7天，实际日期范围为{start.isoformat()}至{end.isoformat()}。"
            )
        period_dates = tuple(start + timedelta(days=offset) for offset in range(7))
        actual_dates = {record.call_date for record in current_records}
        if actual_dates != set(period_dates):
            missing = sorted(item.isoformat() for item in set(period_dates) - actual_dates)
            raise DataConsistencyError(f"本期通话详单缺少日期：{missing}。")
        _, ai_daily = _read_ai_statistics(ai_statistics_excel, expected_dates=period_dates)
        _, _, platform_values = _read_platform(service_ai_excel, expected_period=(start, end))
        client = str(platform_values["client"]).strip()
        previous_cycle = cycle_store.find_previous_confirmed(client, start)
        previous_business, previous_rolling = _previous_business(previous_cycle)
        previous_records = [
            _deserialize_call_record(row)
            for row in previous_rolling.get("callRecords", [])
            if isinstance(row, Mapping)
        ]
        historical_records = [
            record
            for record in previous_records
            if is_rolling_history_date(
                record.call_date,
                current_start=start,
                current_end=end,
            )
        ]
        historical_ids = {_text(record.raw[0]) for record in historical_records if _text(record.raw[0])}
        current_ids = {_text(record.raw[0]) for record in current_records if _text(record.raw[0])}
        overlap = sorted(historical_ids & current_ids)
        if overlap:
            raise DataConsistencyError(
                f"上一周期月内明细与本期通话详单存在重复电话标识，共{len(overlap)}条，例如{overlap[:5]}。"
            )
        monthly_trend = _monthly_history(
            previous_business["aiAutoResolution"]["monthlyTrend"],
            month=monthly_ai_month,
            resolution_rate=monthly_ai_resolution_rate,
        )
        metrics = _calculate_metrics(current_records, ai_daily, period_dates)
        business_data = _build_business_data(
            period_dates=period_dates,
            metrics=metrics,
            platform_values=platform_values,
            previous_business=previous_business,
            monthly_trend=monthly_trend,
        )
        previous_complete = bool(previous_rolling.get("complete"))
        same_month = start.year == end.year and start.month == end.month
        rolling_complete = previous_complete if same_month else True
        cleaned_data = {
            "schemaVersion": CLEANED_DATA_SCHEMA_VERSION,
            "client": client,
            "reportPeriod": {
                "startDate": start.isoformat(),
                "endDate": end.isoformat(),
                "displayText": f"{start.year}.{start.month}.{start.day}—{end.year}.{end.month}.{end.day}",
            },
            "businessData": business_data,
            "rollingState": {
                "complete": rolling_complete,
                "missingFields": [] if rolling_complete else ["rollingState.callRecordsBeforeInitialization"],
                "callRecords": [
                    _serialize_call_record(record)
                    for record in (*historical_records, *current_records)
                ],
            },
        }
        sources = [
            cycle_store.source_file_metadata(call_detail_excel, role="本期通话详单"),
            cycle_store.source_file_metadata(service_ai_excel, role="本期极联云+AI数据"),
            cycle_store.source_file_metadata(ai_statistics_excel, role="本期AI统计详情"),
        ]
        cycle = cycle_store.save_draft(cleaned_data, source_files=sources)
        review_summary = {
            "client": client,
            "reportPeriod": dict(cleaned_data["reportPeriod"]),
            "status": cycle.status,
            "totalInboundCalls": business_data["callOverview"]["summary"]["totalInboundCalls"],
            "within20SecondsRate": business_data["answerWithin20Seconds"]["currentRate"],
            "aiResolutionRate": business_data["aiAutoResolution"]["currentRate"],
            "rollingStateComplete": rolling_complete,
        }
        return ReportCycleCleaningResult(cycle=cycle, review_summary=review_summary)
    except (WorkbookValidationError, DataConsistencyError, ReportCycleIntegrityError):
        raise
    except OSError as exc:
        raise ReportCycleCleaningError(f"数据清洗失败：{exc}") from exc


def _source_metadata_for_payload(source: object, *, role: str) -> dict[str, Any]:
    if isinstance(source, (str, Path)) and Path(source).is_file():
        return ReportCycleStore.source_file_metadata(source, role=role)
    encoded = (json.dumps(source, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    return {
        "role": role,
        "fileName": "provided-report-data.json",
        "sizeBytes": len(encoded),
        "sha256": hashlib.sha256(encoded).hexdigest(),
    }


def _canonical_history_payload(report_data: Mapping[str, Any]) -> dict[str, Any]:
    validate_report_data(report_data)
    basic = report_data["basicInfo"]
    return {
        "client": basic["clientName"],
        "reportPeriod": deepcopy(basic["reportPeriod"]),
        "businessData": {
            "callOverview": deepcopy(report_data["callOverview"]),
            "answerWithin20Seconds": deepcopy(report_data["answerWithin20Seconds"]),
            "satisfaction": deepcopy(report_data["satisfaction"]),
            "aiAutoResolution": deepcopy(report_data["aiAutoResolution"]),
        },
    }


def _persist_history_knowledge_snapshot(
    report_data: Mapping[str, Any], *, store: ReportCycleStore
) -> None:
    """Migrate an embedded historical knowledge base into an immutable snapshot."""

    knowledge = report_data.get("knowledgeBase")
    if not isinstance(knowledge, Mapping) or not knowledge.get("items"):
        return
    basic = report_data["basicInfo"]
    start = date.fromisoformat(basic["reportPeriod"]["startDate"])
    end = date.fromisoformat(basic["reportPeriod"]["endDate"])
    source_files = basic.get("sourceFiles") or {}
    snapshot_store = KnowledgeBaseSnapshotStore(store)
    snapshot = snapshot_store._persist(
        basic["clientName"],
        knowledge,
        source_file_name=str(source_files.get("knowledgeBaseWorkbook") or "historical report-data"),
        source_sha256=hashlib.sha256(
            json.dumps(
                list(knowledge.get("items") or []),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest(),
        source_size=0,
        created_at=f"{end.isoformat()}T23:59:59Z",
    )
    snapshot_store.bind(basic["clientName"], start, end, snapshot.snapshot_id)


def _validate_restored_history(restored: Mapping[str, Any]) -> None:
    business = restored.get("businessData")
    missing: list[str] = []
    try:
        summary = business["callOverview"]["summary"]
        required_summary = (
            "totalInboundCalls",
            "serviceCenterInboundCalls",
            "overallInboundAnswerRate",
            "manualAnswerRate",
            "averageCallDurationSeconds",
            "outboundCalls",
            "outboundAnswerRate",
        )
        missing.extend(
            f"businessData.callOverview.summary.{name}"
            for name in required_summary
            if summary.get(name) is None
        )
        if business["answerWithin20Seconds"].get("currentRate") is None:
            missing.append("businessData.answerWithin20Seconds.currentRate")
        ai = business["aiAutoResolution"]
        if ai.get("currentRate") is None:
            missing.append("businessData.aiAutoResolution.currentRate")
        monthly = ai.get("monthlyTrend")
        if not isinstance(monthly, list) or not monthly:
            missing.append("businessData.aiAutoResolution.monthlyTrend")
        elif any(row.get("month") is None or row.get("rate") is None for row in monthly):
            missing.append("businessData.aiAutoResolution.monthlyTrend.month/rate")
    except (KeyError, TypeError):
        raise HistoricalInitializationError("历史结构化数据缺少基础业务数据。") from None
    if missing:
        raise HistoricalInitializationError(
            f"历史结构化数据缺少后续周期所需字段：{'、'.join(missing)}；系统不会猜测补齐。"
        )


def _percent_rate(value: object, *, label: str) -> float | None:
    if value is None:
        return None
    try:
        number = float(value) / 100
    except (TypeError, ValueError) as exc:
        raise HistoricalInitializationError(f"HTML结构化数据中的{label}不是有效比率。") from exc
    if not 0 <= number <= 1:
        raise HistoricalInitializationError(f"HTML结构化数据中的{label}必须在0%到100%之间。")
    return number


def _history_from_template_view(view: Mapping[str, Any]) -> dict[str, Any]:
    try:
        client = str(view["meta"]["customerName"]).strip()
        overview_rows = view["overview"]["daily"]
        inbound_rows = {row["date"]: row for row in view["serviceInbound"]["daily"]}
        manual_rows = {row["date"]: row for row in view["serviceManual"]["daily"]}
        outbound_rows = {row["date"]: row for row in view["serviceOutbound"]["daily"]}
        ai_rows = {row["date"]: row for row in view["aiService"]["daily"]}
        dates = sorted(date.fromisoformat(row["date"]) for row in overview_rows)
        if not dates or (dates[-1] - dates[0]).days != 6 or len(dates) != 7:
            raise HistoricalInitializationError("HTML结构化数据的报告周期不是连续7天。")
        overview_by_date = {row["date"]: row for row in overview_rows}
        daily: list[dict[str, Any]] = []
        within_daily: list[dict[str, Any]] = []
        ai_daily: list[dict[str, Any]] = []
        for current_date in dates:
            key = current_date.isoformat()
            overview = overview_by_date[key]
            inbound = inbound_rows[key]
            manual = manual_rows[key]
            outbound = outbound_rows[key]
            ai = ai_rows[key]
            daily.append(
                {
                    "date": key,
                    "totalInboundCalls": int(overview["switchboard"]) + int(overview["service400"]),
                    "switchboardExternalInboundCalls": int(overview["switchboard"]),
                    "inbound400Calls": int(overview["service400"]),
                    "serviceCenterInboundCalls": int(inbound["total"]),
                    "serviceCenterAnsweredCalls": int(inbound["connected"]),
                    "overallInboundAnswerRate": _percent_rate(inbound["rate"], label="呼入接通率"),
                    "manualInboundCalls": int(manual["total"]),
                    "manualAnsweredCalls": int(manual["connected"]),
                    "manualAnswerRate": _percent_rate(manual["answerRate"], label="人工接通率"),
                    "outboundCalls": int(outbound["total"]),
                    "outboundAnsweredCalls": int(outbound["connected"]),
                    "outboundAnswerRate": _percent_rate(outbound["rate"], label="呼出接通率"),
                }
            )
            within_daily.append(
                {
                    "date": key,
                    "within20SecondsCalls": int(manual["within20s"]),
                    "denominatorManualCalls": int(manual["total"]),
                    "rate": _percent_rate(manual["rate20s"], label="20秒接通率"),
                }
            )
            ai_daily.append(
                {
                    "date": key,
                    "aiSessions": int(ai["sessions"]),
                    "fullyResolvedSessions": int(ai["resolved"]),
                    "rate": _percent_rate(ai["resolutionRate"], label="AI解决率"),
                }
            )
        summary = {
            "totalInboundCalls": sum(row["totalInboundCalls"] for row in daily),
            "switchboardExternalInboundCalls": sum(row["switchboardExternalInboundCalls"] for row in daily),
            "inbound400Calls": sum(row["inbound400Calls"] for row in daily),
            "transferTo400ServiceCenterCalls": int(view["overview"]["switchboardBreakdown"]["toServiceCenter"]),
            "transferToOfficeExtensionCalls": int(view["overview"]["switchboardBreakdown"]["toExtension"]),
            "afterHoursTransferToLogisticsCalls": int(view["overview"]["switchboardBreakdown"]["toLogistics"]),
            "hangupAfterWelcomeCalls": int(view["overview"]["switchboardBreakdown"]["hangupAfterGreeting"]),
            "serviceCenterInboundCalls": sum(row["serviceCenterInboundCalls"] for row in daily),
            "serviceCenterAnsweredCalls": sum(row["serviceCenterAnsweredCalls"] for row in daily),
            "manualInboundCalls": sum(row["manualInboundCalls"] for row in daily),
            "manualAnsweredCalls": sum(row["manualAnsweredCalls"] for row in daily),
            "outboundCalls": sum(row["outboundCalls"] for row in daily),
            "outboundAnsweredCalls": sum(row["outboundAnsweredCalls"] for row in daily),
            "averageCallDurationSeconds": int(view["serviceDuration"]["averageDuration"]["current"]),
        }
        summary["overallInboundAnswerRate"] = _ratio(summary["serviceCenterAnsweredCalls"], summary["serviceCenterInboundCalls"])
        summary["manualAnswerRate"] = _ratio(summary["manualAnsweredCalls"], summary["manualInboundCalls"])
        summary["outboundAnswerRate"] = _ratio(summary["outboundAnsweredCalls"], summary["outboundCalls"])
        previous_values = {
            "totalInboundCalls": view["overview"].get("previousTotal"),
            "serviceCenterInboundCalls": view["serviceInbound"].get("previousTotal"),
            "overallInboundAnswerRate": _percent_rate(view["serviceInbound"].get("previousRate"), label="上期呼入接通率"),
            "manualAnswerRate": _percent_rate(view["serviceManual"].get("previousAnswerRate"), label="上期人工接通率"),
            "averageCallDurationSeconds": view["serviceDuration"]["averageDuration"].get("previous"),
            "outboundCalls": view["serviceOutbound"].get("previousTotal"),
            "outboundAnswerRate": _percent_rate(view["serviceOutbound"].get("previousRate"), label="上期呼出接通率"),
        }
        labels = {
            "totalInboundCalls": ("总呼入电话量", "count"),
            "serviceCenterInboundCalls": ("400服务中心呼入量", "count"),
            "overallInboundAnswerRate": ("400服务中心整体接通率", "rate"),
            "manualAnswerRate": ("人工接通率", "rate"),
            "averageCallDurationSeconds": ("平均通话时长", "seconds"),
            "outboundCalls": ("呼出电话量", "count"),
            "outboundAnswerRate": ("呼出接通率", "rate"),
        }
        comparisons = [
            _comparison(metric_key=key, label=labels[key][0], unit=labels[key][1], current=summary[key], previous=previous_values[key])
            for key in labels
        ]
        within_count = sum(row["within20SecondsCalls"] for row in within_daily)
        within_denominator = sum(row["denominatorManualCalls"] for row in within_daily)
        within_rate = _ratio(within_count, within_denominator)
        previous_within = _percent_rate(view["serviceManual"].get("previous20sRate"), label="上期20秒接通率")
        ai_sessions = sum(row["aiSessions"] for row in ai_daily)
        ai_resolved = sum(row["fullyResolvedSessions"] for row in ai_daily)
        ai_rate = _ratio(ai_resolved, ai_sessions)
        previous_ai = _percent_rate(view["aiService"].get("previousResolutionRate"), label="上期AI解决率")
        monthly = [
            {"month": str(row["month"]).replace(".", "-"), "rate": _percent_rate(row["rate"], label="月度AI解决率")}
            for row in view["aiService"]["monthly"]
        ]
        business = {
            "callOverview": {"summary": summary, "dailyTrend": daily, "weekOverWeek": comparisons},
            "answerWithin20Seconds": {
                "within20SecondsCalls": within_count,
                "denominatorManualCalls": within_denominator,
                "currentRate": within_rate,
                "previousRate": previous_within,
                **_rate_change_payload(within_rate, previous_within),
                "dailyTrend": within_daily,
            },
            "satisfaction": {
                "responseCount": int(view["serviceDuration"]["satisfaction"]["currentReviews"]),
                "positiveCount": int(view["serviceDuration"]["satisfaction"]["currentPositive"]),
            },
            "aiAutoResolution": {
                "aiSessions": ai_sessions,
                "fullyResolvedSessions": ai_resolved,
                "currentRate": ai_rate,
                "previousRate": previous_ai,
                **_rate_change_payload(ai_rate, previous_ai),
                "dailyTrend": ai_daily,
                "monthlyTrend": monthly,
            },
        }
        return {
            "client": client,
            "reportPeriod": {
                "startDate": dates[0].isoformat(),
                "endDate": dates[-1].isoformat(),
                "displayText": f"{dates[0].year}.{dates[0].month}.{dates[0].day}—{dates[-1].year}.{dates[-1].month}.{dates[-1].day}",
            },
            "businessData": business,
        }
    except HistoricalInitializationError:
        raise
    except (KeyError, TypeError, ValueError) as exc:
        raise HistoricalInitializationError("HTML中的结构化report-data缺少初始化所需字段。") from exc


def _read_embedded_json(path: Path) -> Mapping[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise HistoricalInitializationError("历史HTML无法读取或不是UTF-8文件。") from exc
    matches = re.findall(
        r'<script\b(?=[^>]*\bid\s*=\s*["\']report-data["\'])(?=[^>]*\btype\s*=\s*["\']application/json["\'])[^>]*>(.*?)</script\s*>',
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if len(matches) != 1:
        raise HistoricalInitializationError("历史HTML必须且只能包含一个结构化report-data JSON区域。")
    try:
        payload = json.loads(matches[0])
    except json.JSONDecodeError as exc:
        raise HistoricalInitializationError("历史HTML中的结构化report-data不是有效JSON。") from exc
    if not isinstance(payload, Mapping):
        raise HistoricalInitializationError("历史HTML中的结构化report-data顶层必须是对象。")
    return payload


def initialize_history_cycle(
    source: str | Path | Mapping[str, Any],
    *,
    store: ReportCycleStore | None = None,
) -> ReportCycleRecord:
    """One-time initialization from canonical report-data or structured HTML JSON."""

    cycle_store = store or ReportCycleStore()
    payload: Mapping[str, Any]
    source_role: str
    if isinstance(source, Mapping):
        payload = source
        source_role = "历史report-data"
    else:
        path = Path(source)
        if not path.is_file():
            raise HistoricalInitializationError("历史初始化文件不存在。")
        if path.suffix.lower() == ".html":
            payload = _read_embedded_json(path)
            source_role = "历史HTML结构化report-data"
        elif path.suffix.lower() == ".json":
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise HistoricalInitializationError("历史report-data.json无法读取。") from exc
            if not isinstance(loaded, Mapping):
                raise HistoricalInitializationError("历史report-data.json顶层必须是对象。")
            payload = loaded
            source_role = "历史report-data"
        else:
            raise HistoricalInitializationError("历史初始化仅支持report-data.json或含结构化数据的HTML。")

    if payload.get("schemaVersion") == "1.1.0" and isinstance(payload.get("basicInfo"), Mapping):
        restored = _canonical_history_payload(payload)
    elif all(name in payload for name in ("meta", "overview", "serviceInbound", "aiService")):
        restored = _history_from_template_view(payload)
    else:
        raise HistoricalInitializationError("文件中没有可识别的canonical或HTML结构化report-data。")
    _validate_restored_history(restored)

    cleaned_data = {
        "schemaVersion": CLEANED_DATA_SCHEMA_VERSION,
        **restored,
        "rollingState": {
            "complete": False,
            "missingFields": ["rollingState.callRecordsBeforeInitialization"],
            "callRecords": [],
        },
    }
    source_metadata = [_source_metadata_for_payload(source, role=source_role)]
    draft = cycle_store.save_draft(cleaned_data, source_files=source_metadata)
    try:
        _persist_history_knowledge_snapshot(payload, store=cycle_store)
    except (OSError, ValueError):
        # Historical initialization must not fail because its source report did
        # not embed a canonical knowledge-base section.
        pass
    period = draft.cleaned_data["reportPeriod"]
    return cycle_store.confirm(
        str(draft.cleaned_data["client"]),
        date.fromisoformat(period["startDate"]),
        date.fromisoformat(period["endDate"]),
    )


__all__ = [
    "HistoricalInitializationError",
    "ReportCycleCleaningError",
    "ReportCycleCleaningResult",
    "clean_report_cycle",
    "initialize_history_cycle",
]
