"""Build canonical report-data and HTML from confirmed report-cycle modules."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Mapping

from app.services.report_cycle_store import (
    PreviousCycleNotFoundError,
    ReportCycleNotConfirmedError,
    ReportCycleNotFoundError,
    ReportCycleStore,
)
from app.services.report_data_builder import validate_report_data
from app.services.report_html_generator import (
    DEFAULT_TEMPLATE_PATH,
    ReportHtmlGenerationResult,
    generate_report_html,
)
from app.services.knowledge_base_snapshot_store import KnowledgeBaseSnapshotStore


class CycleWeeklyReportError(Exception):
    """A cycle cannot yet produce a formal weekly report."""


@dataclass(frozen=True)
class CycleWeeklyReportResult:
    report_data: Mapping[str, Any]
    report_data_path: Path
    html_result: ReportHtmlGenerationResult


def _confirmed_module(loader, client: str, start: date, end: date, label: str):
    try:
        return loader(client, start, end, require_confirmed=True)
    except ReportCycleNotFoundError:
        raise CycleWeeklyReportError(f"当前周期尚未完成{label}。") from None
    except ReportCycleNotConfirmedError:
        raise CycleWeeklyReportError(f"当前周期{label}仍待人工审核。") from None


def _source_name(metadata: Mapping[str, Any], fallback: str) -> str:
    files = metadata.get("sourceFiles")
    if isinstance(files, list):
        names = [str(item.get("fileName")) for item in files if isinstance(item, Mapping) and item.get("fileName")]
        if names:
            return " + ".join(names)
    return fallback


def _report_intent_item(item: Mapping[str, Any]) -> dict[str, Any]:
    rank_change = item.get("rankChange")
    if rank_change is None:
        normalized_change = {"type": "notApplicable", "value": None, "displayText": None}
    else:
        normalized_change = deepcopy(dict(rank_change))
        if normalized_change.get("type") == "stable":
            normalized_change["type"] = "same"
    return {
        "rank": item["rank"],
        "intentName": item["intentName"],
        "hitCount": item["hitCount"],
        "share": item["share"],
        "rankChange": normalized_change,
    }


def _satisfaction_rate(positive: object, responses: object) -> float | None:
    if positive is None or responses is None:
        return None
    denominator = int(responses)
    return None if denominator == 0 else int(positive) / denominator


def _satisfaction_for_report(
    business: Mapping[str, Any],
    *,
    store: ReportCycleStore,
    client: str,
    start_date: date,
) -> dict[str, Any]:
    """Return persisted satisfaction comparison, backfilling old cycles read-only."""

    satisfaction = deepcopy(dict(business["satisfaction"]))
    if "previousResponseCount" in satisfaction and "previousPositiveCount" in satisfaction:
        return satisfaction
    try:
        previous = store.find_previous_confirmed(client, start_date)
    except PreviousCycleNotFoundError:
        return satisfaction
    previous_satisfaction = previous.cleaned_data["businessData"].get("satisfaction")
    if not isinstance(previous_satisfaction, Mapping):
        return satisfaction
    previous_responses = previous_satisfaction.get("responseCount")
    previous_positive = previous_satisfaction.get("positiveCount")
    satisfaction.setdefault(
        "positiveRate",
        _satisfaction_rate(satisfaction.get("positiveCount"), satisfaction.get("responseCount")),
    )
    satisfaction["previousResponseCount"] = previous_responses
    satisfaction["previousPositiveCount"] = previous_positive
    satisfaction["previousPositiveRate"] = _satisfaction_rate(
        previous_positive, previous_responses
    )
    return satisfaction


def _load_unknown_issue_for_report(
    cycle_store: ReportCycleStore, client: str, start_date: date, end_date: date
):
    """Load confirmed AI data, or allow confirmed manual questions alone.

    A cycle without an AI unknown-issue artifact can still produce its weekly
    report when manually added questions were confirmed.  In that case only
    the persisted manual questions are used; no AI analysis, knowledge-base
    match or classification data is synthesized.
    """

    try:
        unknown = _confirmed_module(
            cycle_store.load_unknown_issue, client, start_date, end_date, "未知问题确认"
        )
    except CycleWeeklyReportError as not_confirmed:
        confirmation_error = not_confirmed
    else:
        from app.services.manual_new_questions_store import ManualNewQuestionsStore

        return unknown, ManualNewQuestionsStore(cycle_store)

    from app.services.manual_new_questions_store import (
        ManualNewQuestionsStore,
        is_confirmed,
    )

    manual_store = ManualNewQuestionsStore(cycle_store)
    try:
        manual_payload = manual_store.load(client, start_date, end_date)
    except Exception:
        raise confirmation_error
    if not is_confirmed(manual_payload):
        raise confirmation_error

    try:
        return cycle_store.load_unknown_issue(
            client, start_date, end_date, require_confirmed=False
        )
    except ReportCycleNotFoundError:
        # There is no AI artifact to merge.  This sentinel is internal to report
        # construction and is never persisted as an unknown-issue result.
        return None, manual_store


def build_report_data_from_cycle(
    client: str,
    start_date: date,
    end_date: date,
    *,
    store: ReportCycleStore | None = None,
) -> dict[str, Any]:
    cycle_store = store or ReportCycleStore()
    knowledge_store = KnowledgeBaseSnapshotStore(cycle_store)
    try:
        cleaned = cycle_store.load_cycle(client, start_date, end_date, require_confirmed=True)
    except ReportCycleNotFoundError:
        raise CycleWeeklyReportError("当前周期尚未完成数据清洗。") from None
    except ReportCycleNotConfirmedError:
        raise CycleWeeklyReportError("当前周期数据清洗仍待人工审核。") from None
    hot = _confirmed_module(cycle_store.load_hot_intent, client, start_date, end_date, "热门意图确认")
    unknown, manual_store = _load_unknown_issue_for_report(
        cycle_store, client, start_date, end_date
    )

    business = cleaned.cleaned_data["businessData"]
    stored_hot = hot.data["hotIntents"]
    items = [_report_intent_item(item) for item in stored_hot["allIntents"]]
    tail = items[20:]
    if unknown is None:
        ai_new_questions = []
    else:
        ai_new_questions = unknown.data["unknownIssues"].get("finalNewQuestions")
    try:
        knowledge_snapshot = knowledge_store.resolve_for_cycle(
            client, start_date, end_date
        )
    except Exception as exc:
        raise CycleWeeklyReportError(f"当前周期知识库快照无法读取：{exc}") from exc
    if knowledge_snapshot is None:
        raise CycleWeeklyReportError("当前周期尚未绑定可用的AI知识库快照。")
    knowledge = knowledge_snapshot.knowledge
    if not isinstance(knowledge, Mapping) or not knowledge.get("items"):
        raise CycleWeeklyReportError("当前周期知识库快照缺少完整问答数据。")
    knowledge_source = knowledge_snapshot.source_file_name
    knowledge = deepcopy(dict(knowledge))
    # 合并「新增问题管理」中已人工确认的手动问题（独立文件，不写回 AI 产物）。
    from app.services.manual_new_questions_store import (
        confirmed_report_entries,
        merge_with_ai_new_questions,
    )

    final_questions = merge_with_ai_new_questions(
        ai_new_questions,
        confirmed_report_entries(
            client,
            start_date,
            end_date,
            store=manual_store,
        ),
    )
    report_data = {
        "schemaVersion": "1.1.0",
        "basicInfo": {
            "clientName": cleaned.cleaned_data["client"],
            "reportPeriod": deepcopy(cleaned.cleaned_data["reportPeriod"]),
            "sourceFiles": {
                "mainDataWorkbook": _source_name(cleaned.metadata, "confirmed cleaned-data"),
                "hotIntentWorkbook": _source_name(hot.metadata, "confirmed hot-intent"),
                "knowledgeBaseWorkbook": knowledge_source,
                "knowledgeBaseSnapshotId": knowledge_snapshot.snapshot_id,
            },
        },
        "callOverview": deepcopy(business["callOverview"]),
        "answerWithin20Seconds": deepcopy(business["answerWithin20Seconds"]),
        "satisfaction": _satisfaction_for_report(
            business,
            store=cycle_store,
            client=client,
            start_date=start_date,
        ),
        "aiAutoResolution": deepcopy(business["aiAutoResolution"]),
        "hotIntents": {
            "totalValidIntentCount": stored_hot["totalValidIntentCount"],
            "totalHitCount": stored_hot["totalHitCount"],
            "top20": items[:20],
            "top3": items[:3],
            "longTail": {
                "startRank": 21,
                "intentCount": len(tail),
                "hitCount": sum(item["hitCount"] for item in tail),
                "share": stored_hot["longTail"]["share"],
                "items": tail,
            },
        },
        "knowledgeBase": knowledge,
        "newQuestions": [
            item["questionText"] for item in final_questions if item.get("retained")
        ],
    }
    validate_report_data(report_data)
    return report_data


def generate_weekly_report_from_cycle(
    client: str,
    start_date: date,
    end_date: date,
    output_html: str | Path,
    *,
    output_report_data: str | Path | None = None,
    template_path: str | Path = DEFAULT_TEMPLATE_PATH,
    store: ReportCycleStore | None = None,
) -> CycleWeeklyReportResult:
    report_data = build_report_data_from_cycle(
        client, start_date, end_date, store=store
    )
    html_path = Path(output_html)
    report_data_path = Path(output_report_data) if output_report_data else html_path.with_suffix(".report-data.json")
    try:
        report_data_path.parent.mkdir(parents=True, exist_ok=True)
        report_data_path.write_text(
            json.dumps(report_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    except (OSError, UnicodeError) as exc:
        raise CycleWeeklyReportError(f"周期report-data无法写入：{report_data_path.name}。") from exc
    html_result = generate_report_html(
        report_data_path=report_data_path,
        template_path=template_path,
        output_path=html_path,
    )
    return CycleWeeklyReportResult(report_data, report_data_path.resolve(), html_result)


__all__ = [
    "CycleWeeklyReportError",
    "CycleWeeklyReportResult",
    "build_report_data_from_cycle",
    "generate_weekly_report_from_cycle",
]
