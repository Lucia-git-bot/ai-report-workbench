"""Persist verified hot-intent analysis inside an existing report cycle."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.services.hot_intent_processor import HotIntentAnalysis, RankedIntent
from app.services.report_cycle_store import (
    HOT_INTENT_SCHEMA_VERSION,
    ReportCycleArtifactRecord,
    ReportCycleIntegrityError,
    ReportCycleStore,
)


class HotIntentCycleBindingError(ReportCycleIntegrityError):
    """A hot-intent result cannot be safely bound to the requested cycle."""


def _number(value: Decimal) -> int | float:
    integral = value.to_integral_value()
    return int(integral) if value == integral else float(value)


def _rank_change(value: str | None) -> dict[str, Any] | None:
    if value is None:
        return None
    if value == "—":
        return {"type": "stable", "value": 0, "displayText": value}
    if value == "新上榜":
        return {"type": "new", "value": None, "displayText": value}
    match = re.fullmatch(r"([↑↓])(\d+)", value)
    if not match:
        raise HotIntentCycleBindingError(f"热门意图排名变化格式无效：{value!r}。")
    return {
        "type": "up" if match.group(1) == "↑" else "down",
        "value": int(match.group(2)),
        "displayText": value,
    }


def _intent_payload(item: RankedIntent) -> dict[str, Any]:
    return {
        "rank": item.rank,
        "intentName": item.intent_name,
        "hitCount": _number(item.hit_count),
        "share": float(item.share),
        "previousRank": item.previous_rank,
        "rankChange": _rank_change(item.rank_change),
    }


def _period_text(start_date: date, end_date: date) -> str:
    return (
        f"{start_date.year}.{start_date.month}.{start_date.day}"
        f"—{end_date.year}.{end_date.month}.{end_date.day}"
    )


def save_hot_intent_draft(
    analysis: HotIntentAnalysis,
    *,
    client: str,
    start_date: date,
    end_date: date,
    store: ReportCycleStore | None = None,
    current_source: str | Path | None = None,
    previous_source: str | Path | None = None,
) -> ReportCycleArtifactRecord:
    """Bind an existing processor result to an existing cycle and save it as draft."""

    cycle_store = store or ReportCycleStore()
    if end_date < start_date:
        raise HotIntentCycleBindingError("热门意图报告周期结束日期不能早于开始日期。")
    cycle = cycle_store.load_cycle(
        client, start_date, end_date, require_confirmed=False
    )
    expected_period = _period_text(start_date, end_date)
    if analysis.report_period != expected_period:
        raise HotIntentCycleBindingError(
            f"热门意图分析周期{analysis.report_period}与目标周期{expected_period}不一致。"
        )

    items = [_intent_payload(item) for item in analysis.current.intents]
    total_hits = _number(analysis.current.total_hit_count)
    tail = items[20:]
    tail_hits = sum(item["hitCount"] for item in tail)
    payload = {
        "schemaVersion": HOT_INTENT_SCHEMA_VERSION,
        "client": cycle.cleaned_data["client"],
        "reportPeriod": dict(cycle.cleaned_data["reportPeriod"]),
        "hotIntents": {
            "totalValidIntentCount": len(items),
            "totalHitCount": total_hits,
            "allIntents": items,
            "top20": items[:20],
            "top3": items[:3],
            "longTail": {
                "startRank": 21,
                "intentCount": len(tail),
                "hitCount": tail_hits,
                "share": float(
                    sum((item.share for item in analysis.current.intents[20:]), Decimal("0"))
                ),
                "items": tail,
            },
        },
    }
    sources = []
    if current_source is not None:
        sources.append(cycle_store.source_file_metadata(current_source, role="本期热门意图源数据"))
    if previous_source is not None:
        sources.append(cycle_store.source_file_metadata(previous_source, role="上期热门意图源数据"))
    return cycle_store.save_hot_intent_draft(
        client,
        start_date,
        end_date,
        payload,
        source_files=sources,
    )


def confirm_hot_intent(
    client: str,
    start_date: date,
    end_date: date,
    *,
    store: ReportCycleStore | None = None,
) -> ReportCycleArtifactRecord:
    return (store or ReportCycleStore()).confirm_hot_intent(client, start_date, end_date)


def load_hot_intent(
    client: str,
    start_date: date,
    end_date: date,
    *,
    store: ReportCycleStore | None = None,
    require_confirmed: bool = True,
) -> ReportCycleArtifactRecord:
    return (store or ReportCycleStore()).load_hot_intent(
        client,
        start_date,
        end_date,
        require_confirmed=require_confirmed,
    )


__all__ = [
    "HotIntentCycleBindingError",
    "confirm_hot_intent",
    "load_hot_intent",
    "save_hot_intent_draft",
]
