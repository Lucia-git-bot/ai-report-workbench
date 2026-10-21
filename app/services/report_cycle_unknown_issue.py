"""Persist reviewed unknown-issue analysis inside an existing report cycle."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping, Sequence

from app.services.unknown_issue_processor import (
    GroupedIssue,
    KnowledgeMatchCandidate,
    NewFAQCandidateReview,
    UnknownIssueAnalysis,
)
from app.services.report_data_builder import parse_knowledge_base_workbook
from app.services.report_cycle_store import (
    UNKNOWN_ISSUE_SCHEMA_VERSION,
    ReportCycleArtifactRecord,
    ReportCycleIntegrityError,
    ReportCycleStore,
)
from app.services.knowledge_base_snapshot_store import KnowledgeBaseSnapshotStore


class UnknownIssueCycleBindingError(ReportCycleIntegrityError):
    """An unknown-issue result cannot be safely bound to the requested cycle."""


def _json_value(value: object) -> object:
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, Decimal):
        integral = value.to_integral_value()
        return int(integral) if value == integral else float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return str(value)


def _source_row(row) -> dict[str, Any]:
    return {
        "excelRow": row.excel_row,
        "sourceOrder": row.source_order,
        "question": row.question,
        "inquiryCount": _json_value(row.inquiry_count),
        "inquiryTime": _json_value(row.inquiry_time),
        "sessionId": _json_value(row.session_id),
    }


def _group(issue: GroupedIssue) -> dict[str, Any]:
    return {
        "issueId": issue.issue_id,
        "sourceOrders": [row.source_order for row in issue.source_rows],
        "sourceRows": [_source_row(row) for row in issue.source_rows],
        "disposition": issue.disposition.value,
        "standardQuestion": issue.standard_question,
        "category": issue.category,
        "reason": issue.reason,
        "manualConfirmationPoint": issue.manual_confirmation_point,
        "mergedInquiryCount": _json_value(issue.merged_inquiry_count),
        "originalQuestionCount": issue.original_question_count,
        "firstSeenOrder": issue.first_seen_order,
        "frequencyRank": issue.frequency_rank,
    }


def _knowledge_item(item) -> dict[str, Any] | None:
    if item is None:
        return None
    return {
        "excelRow": item.excel_row,
        "sourceOrder": item.source_order,
        "question": item.question,
        "answer": item.answer,
        "category": item.category,
        "keywords": item.keywords,
    }


def _match_candidate(candidate: KnowledgeMatchCandidate | None) -> dict[str, Any] | None:
    if candidate is None:
        return None
    return {
        "knowledgeItem": _knowledge_item(candidate.knowledge_item),
        "intentScore": candidate.intent_score,
        "answerScore": candidate.answer_score,
        "conditionScore": candidate.condition_score,
        "categoryScore": candidate.category_score,
        "matchRate": candidate.match_rate,
        "answerSummary": candidate.answer_summary,
        "reason": candidate.reason,
        "suggestedAction": candidate.suggested_action,
        "confirmationPoint": candidate.confirmation_point,
    }


def _new_faq_review(item: NewFAQCandidateReview) -> dict[str, Any]:
    review = item.review
    return {
        "issueId": item.match.issue.issue_id,
        "standardQuestion": item.match.issue.standard_question,
        "category": item.match.issue.category,
        "accepted": review.accepted,
        "isUniversal": review.is_universal,
        "isRepeatable": review.is_repeatable,
        "hasStableAnswer": review.has_stable_answer,
        "isSuitableForFaq": review.is_suitable_for_faq,
        "reason": review.reason,
    }


def save_unknown_issue_draft(
    analysis: UnknownIssueAnalysis,
    *,
    client: str,
    start_date: date,
    end_date: date,
    store: ReportCycleStore | None = None,
    unknown_source: str | Path | None = None,
    knowledge_source: str | Path | None = None,
) -> ReportCycleArtifactRecord:
    """Save the complete processor result as a draft in an existing cycle."""

    cycle_store = store or ReportCycleStore()
    if end_date < start_date:
        raise UnknownIssueCycleBindingError("未知问题报告周期结束日期不能早于开始日期。")
    cycle = cycle_store.load_cycle(client, start_date, end_date, require_confirmed=True)
    if knowledge_source is None:
        raise UnknownIssueCycleBindingError(
            "保存周期未知问题结果时必须提供本次实际使用的AI知识库文件。"
        )
    knowledge_report_data = parse_knowledge_base_workbook(knowledge_source)
    groups = [_group(item) for item in analysis.classification.all_groups]
    matches = [
        {
            "issueId": item.issue.issue_id,
            "classification": item.classification.value,
            "recommendedAction": item.recommended_action,
            "matchRate": item.match_rate,
            "candidates": [_match_candidate(candidate) for candidate in item.candidates],
        }
        for item in analysis.knowledge_matches
    ]
    payload = {
        "schemaVersion": UNKNOWN_ISSUE_SCHEMA_VERSION,
        "client": cycle.cleaned_data["client"],
        "reportPeriod": dict(cycle.cleaned_data["reportPeriod"]),
        "unknownIssues": {
            "source": {
                "sheetName": analysis.source.sheet_name,
                "inquiryCountTotal": _json_value(analysis.source.inquiry_count_total),
                "emptyQuestionRows": list(analysis.source.empty_question_rows),
                "rows": [_source_row(row) for row in analysis.source.rows],
            },
            "knowledgeBase": {
                "sheetName": analysis.knowledge_base.sheet_name,
                "questionField": analysis.knowledge_base.question_field,
                "answerField": analysis.knowledge_base.answer_field,
                "items": [_knowledge_item(item) for item in analysis.knowledge_base.items],
            },
            "knowledgeBaseReportData": knowledge_report_data,
            "classification": {
                "allGroups": groups,
                "highFrequencyIssueIds": [
                    item.issue_id for item in analysis.classification.high_frequency_issues
                ],
                "overflowHighFrequencyIssueIds": [
                    item.issue_id
                    for item in analysis.classification.overflow_high_frequency_issues
                ],
                "manualReviewIssueIds": [
                    item.issue_id for item in analysis.classification.manual_review_issues
                ],
                "lowValueIssueIds": [
                    item.issue_id for item in analysis.classification.low_value_issues
                ],
                "deletedIssueIds": [
                    item.issue_id for item in analysis.classification.deleted_issues
                ],
            },
            "knowledgeMatches": matches,
            "manualReview": [
                {
                    "issueId": item.issue.issue_id,
                    "source": item.source,
                    "possibleMatch": _match_candidate(item.possible_match),
                    "matchRate": item.match_rate,
                    "uncertainReason": item.uncertain_reason,
                    "confirmationPoint": item.confirmation_point,
                }
                for item in analysis.manual_review
            ],
            "newFaqReviews": [_new_faq_review(item) for item in analysis.new_faq_reviews],
            "finalNewFaqCandidates": [
                _new_faq_review(item) for item in analysis.final_new_faq_candidates
            ],
            "candidateReviews": None,
            "finalNewQuestions": None,
        },
    }
    sources = []
    if unknown_source is not None:
        sources.append(
            cycle_store.source_file_metadata(unknown_source, role="本期未知问题源数据")
        )
    if knowledge_source is not None:
        sources.append(
            cycle_store.source_file_metadata(knowledge_source, role="AI知识库源数据")
        )
    record = cycle_store.save_unknown_issue_draft(
        client, start_date, end_date, payload, source_files=sources
    )
    KnowledgeBaseSnapshotStore(cycle_store).bind_from_unknown_issue(
        client, start_date, end_date
    )
    return record


def update_final_new_questions(
    client: str,
    start_date: date,
    end_date: date,
    decisions: Sequence[Mapping[str, Any]],
    *,
    store: ReportCycleStore | None = None,
) -> ReportCycleArtifactRecord:
    return (store or ReportCycleStore()).update_final_new_questions(
        client, start_date, end_date, decisions
    )


def confirm_unknown_issue(
    client: str,
    start_date: date,
    end_date: date,
    *,
    store: ReportCycleStore | None = None,
) -> ReportCycleArtifactRecord:
    return (store or ReportCycleStore()).confirm_unknown_issue(client, start_date, end_date)


def reopen_unknown_issue_for_edit(
    client: str,
    start_date: date,
    end_date: date,
    *,
    store: ReportCycleStore | None = None,
) -> ReportCycleArtifactRecord:
    return (store or ReportCycleStore()).reopen_unknown_issue_for_edit(
        client, start_date, end_date
    )


def load_unknown_issue(
    client: str,
    start_date: date,
    end_date: date,
    *,
    store: ReportCycleStore | None = None,
    require_confirmed: bool = True,
) -> ReportCycleArtifactRecord:
    return (store or ReportCycleStore()).load_unknown_issue(
        client, start_date, end_date, require_confirmed=require_confirmed
    )


__all__ = [
    "UnknownIssueCycleBindingError",
    "confirm_unknown_issue",
    "load_unknown_issue",
    "reopen_unknown_issue_for_edit",
    "save_unknown_issue_draft",
    "update_final_new_questions",
]
