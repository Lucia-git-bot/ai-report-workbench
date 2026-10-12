"""Bind scenic-engine hot-intent output to a monthly report cycle."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping

from app.config.clients import canonical_customer_id
from app.services.models import AnalysisResult, RankedIntent
from app.services.monthly_report_cycle_store import (
    CURRENT_SOURCE_ROLE,
    MONTHLY_HOT_INTENT_SCHEMA_VERSION,
    MonthlyReportCycleStore,
    PREVIOUS_SOURCE_ROLE,
    monthly_date_range,
    normalize_period_key,
)
from app.services.report_cycle_store import ReportCycleArtifactRecord, ReportCycleIntegrityError


def _number(value: Decimal) -> int | float:
    integral = value.to_integral_value()
    return int(integral) if value == integral else float(value)


def _item(item: RankedIntent) -> dict[str, Any]:
    return {
        "rank": item.rank,
        "intentName": item.intent_name,
        "hitCount": _number(item.hit_count),
        "share": float(item.share),
        "previousRank": item.previous_rank,
        "rankChange": item.rank_change,
    }


def save_monthly_hot_intent_draft(
    result: AnalysisResult,
    *,
    customer_id: str,
    period_key: str,
    store: MonthlyReportCycleStore | None = None,
    current_source: str | Path | None = None,
    previous_source: str | Path | None = None,
    current_original_name: str | None = None,
    previous_original_name: str | None = None,
    current_uploaded_at: str | None = None,
    previous_uploaded_at: str | None = None,
    source_checks: Mapping[str, Any] | None = None,
    month_assertion: Mapping[str, Any] | None = None,
    historical_source_check: Mapping[str, Any] | None = None,
) -> ReportCycleArtifactRecord:
    canonical_id = canonical_customer_id(customer_id)
    normalized_period = normalize_period_key(period_key)
    if result.client_id != canonical_id or result.period_key != normalized_period:
        raise ReportCycleIntegrityError("热门意图分析结果与目标月报周期不一致。")
    start, end = monthly_date_range(normalized_period)
    items = [_item(item) for item in result.current.intents]
    displayed = [_item(item) for item in result.top20]
    payload = {
        "schemaVersion": MONTHLY_HOT_INTENT_SCHEMA_VERSION,
        "customerId": canonical_id,
        "customerName": result.client_name,
        "reportType": "monthly",
        "reportPeriod": {
            "periodKey": normalized_period,
            "startDate": start.isoformat(),
            "endDate": end.isoformat(),
            "displayText": result.report_period,
        },
        "hotIntents": {
            "displayMode": result.display_mode,
            "totalValidIntentCount": len(items),
            "totalHitCount": _number(result.current.total_hit_count),
            "allIntents": items,
            "top20": items[:20],
            "top3": items[:3],
            "displayIntents": displayed,
            "longTail": (
                {
                    "rank": result.long_tail.sequence,
                    "intentName": result.long_tail.intent_name,
                    "hitCount": _number(result.long_tail.hit_count),
                    "share": float(result.long_tail.share),
                }
                if result.long_tail else None
            ),
        },
    }
    cycle_store = store or MonthlyReportCycleStore()
    sources = []
    if current_source is not None:
        sources.append(
            cycle_store.source_file_metadata(
                current_source,
                role=CURRENT_SOURCE_ROLE,
                role_key="current",
                original_name=current_original_name,
                uploaded_at=current_uploaded_at,
            )
        )
    if previous_source is not None:
        sources.append(
            cycle_store.source_file_metadata(
                previous_source,
                role=PREVIOUS_SOURCE_ROLE,
                role_key="previous",
                original_name=previous_original_name,
                uploaded_at=previous_uploaded_at,
            )
        )
    return cycle_store.save_hot_intent_draft(
        canonical_id,
        normalized_period,
        payload,
        source_files=sources,
        source_checks=source_checks,
        month_assertion=month_assertion,
        historical_source_check=historical_source_check,
    )


__all__ = ["save_monthly_hot_intent_draft"]
