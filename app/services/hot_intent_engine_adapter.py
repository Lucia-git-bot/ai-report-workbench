"""Adapter from the AI report workbench contract to the scenic monthly engine."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from app.config.clients import CLIENT_CONFIGS, canonical_customer_id
from app.services.excel_exporter import export_analysis
from app.services.intent_engine import analyze
from app.services.models import AnalysisResult


SUPPORTED_ROUTES = frozenset(
    (client_id, "monthly")
    for client_id in CLIENT_CONFIGS
)


class UnsupportedIntentRouteError(ValueError):
    """Raised when a customer/report-type pair is not enabled in this phase."""


def _number(value: Decimal) -> int | float:
    integral = value.to_integral_value()
    return int(integral) if value == integral else float(value)


def analyze_and_export(
    current_path: str | Path,
    previous_path: str | Path,
    *,
    customer_id: str,
    report_type: str,
    period_key: str,
    output_directory: str | Path,
    current_filename: str | None = None,
) -> tuple[AnalysisResult, Path]:
    canonical_id = canonical_customer_id(customer_id)
    normalized_report_type = report_type.strip().lower()
    if (canonical_id, normalized_report_type) not in SUPPORTED_ROUTES:
        raise UnsupportedIntentRouteError("当前客户与报告类型尚未接入热门意图分析。")

    result = analyze(
        current_path,
        previous_path,
        canonical_id,
        period_key,
        current_filename=current_filename,
    )
    output_path = Path(output_directory) / result.output_filename
    export_analysis(result, output_path)
    return result, output_path


def to_workbench_response(result: AnalysisResult) -> dict[str, object]:
    top_intent = result.top20[0] if result.top20 else None
    return {
        "engine": "scenic_monthly",
        "client_id": result.client_id,
        "client_name": result.client_name,
        "report_type": "monthly",
        "report_period": result.report_period,
        "file_name": result.output_filename,
        "summary": {
            "total_hit_count": _number(result.current.total_hit_count),
            "intent_count": result.current.intent_count,
            "top_intent": (
                {
                    "intent_name": top_intent.intent_name,
                    "hit_count": _number(top_intent.hit_count),
                }
                if top_intent
                else None
            ),
        },
        "top_twenty": [
            {
                "rank": item.rank,
                "intent_name": item.intent_name,
                "hit_count": _number(item.hit_count),
                "share": float(item.share),
                "share_display": f"{item.share:.2%}",
                "rank_change": item.rank_change,
            }
            for item in result.top20
        ],
        "long_tail": (
            {
                "rank": result.long_tail.sequence,
                "intent_name": result.long_tail.intent_name,
                "hit_count": _number(result.long_tail.hit_count),
                "share": float(result.long_tail.share),
                "share_display": f"{result.long_tail.share:.2%}",
                "rank_change": "",
            }
            if result.long_tail is not None
            else None
        ),
        "summary_lines": list(result.summary_lines),
        "previous_rank_source": result.previous.rank_source,
        "display_mode": result.display_mode,
    }
