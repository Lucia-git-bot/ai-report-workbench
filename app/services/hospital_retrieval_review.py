"""Offline annotation dataset and recall evaluation for Tongren local retrieval.

Stage 2A scope: make it possible to answer "does the local retriever find the
*correct* FAQ?" from human labels instead of from the previous AI result.

This module is offline tooling.  No production route imports it, it never calls
an AI provider and it never writes into ``data/report_cycles``.

Traceability
------------
``source_order`` is only unique inside one knowledge-base snapshot, so every row
carries a snapshot id ``tongren-<period>-<sha256(content)[:12]>``.  The same id is
written to the workbook, to ``snapshots.json`` and to the evaluation output.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from app.services.hospital_knowledge_candidate_retriever import (
    HospitalCandidateRetrievalResult,
    HospitalKnowledgeIndex,
    HospitalRetrievalSettings,
    channel_label,
)
from app.services.unknown_issue_processor import (
    GroupedIssue,
    IssueDisposition,
    KnowledgeBaseItem,
    SourceUnknownIssue,
)


SCHEMA_VERSION = "1.0.0"

STATUS_COMPLETE = "完全覆盖"
STATUS_PARTIAL = "部分覆盖"
STATUS_NONE = "未覆盖"
STATUS_UNKNOWN = "无法判断"
COVERAGE_STATUSES: tuple[str, ...] = (
    STATUS_COMPLETE,
    STATUS_PARTIAL,
    STATUS_NONE,
    STATUS_UNKNOWN,
)
RECALL_STATUSES: tuple[str, ...] = (STATUS_COMPLETE, STATUS_PARTIAL)

DEFAULT_RANK_SIZES: tuple[int, ...] = (16, 30, 50)
DEFAULT_MATCHED_TOTAL = 40
DEFAULT_EXTRA_PER_CATEGORY = 6
DEFAULT_RECALL_RANK = 50

INCLUSION_MATCHED = "进入匹配环节"
INCLUSION_EXTRA = "阶段二A补样"

#: 补样类别：需人工确认、低价值问题、直接删除，每类目标条数相同。
EXTRA_CATEGORIES: tuple[tuple[IssueDisposition, str], ...] = (
    (IssueDisposition.MANUAL_REVIEW, "需人工确认"),
    (IssueDisposition.LOW_VALUE, "低价值问题"),
    (IssueDisposition.DELETE, "直接删除"),
)

SHEET_INSTRUCTIONS = "填写说明"
SHEET_REVIEW = "待人工确认"
SHEET_CANDIDATES = "候选明细"
SHEET_KNOWLEDGE = "知识库快照"
SHEET_SNAPSHOTS = "快照映射"

COLUMN_STATUS = "【人工填写】确认覆盖状态"
COLUMN_ORDERS = "【人工填写】正确FAQ编号"
COLUMN_NOTE = "【人工填写】备注"
COLUMN_REVIEWER = "【人工填写】复核人"
COLUMN_DATE = "【人工填写】复核日期"

REVIEW_HEADERS: tuple[str, ...] = (
    "周期",
    "快照ID",
    "问题ID",
    "入选原因",
    "标准问法",
    "原始问题（| 分隔）",
    "询问次数",
    "旧AI结论",
    "旧AI参考FAQ编号",
    "旧AI参考FAQ问题",
    "本地Top16编号",
    "本地Top16问题",
    "本地Top30编号",
    "本地Top30问题",
    "本地Top50编号",
    "本地Top50问题",
    COLUMN_STATUS,
    COLUMN_ORDERS,
    COLUMN_NOTE,
    COLUMN_REVIEWER,
    COLUMN_DATE,
)

MANUAL_COLUMNS: tuple[str, ...] = (
    COLUMN_STATUS,
    COLUMN_ORDERS,
    COLUMN_NOTE,
    COLUMN_REVIEWER,
    COLUMN_DATE,
)

CANDIDATE_HEADERS: tuple[str, ...] = (
    "周期",
    "快照ID",
    "问题ID",
    "排名",
    "FAQ编号",
    "FAQ问题",
    "FAQ原始答案",
    "本地得分",
    "问题通道名次",
    "答案通道名次",
    "关键词通道名次",
    "分类通道名次",
    "别名通道名次",
    "命中词",
    "匹配依据",
)

KNOWLEDGE_HEADERS: tuple[str, ...] = (
    "快照ID",
    "周期",
    "FAQ编号",
    "Excel行",
    "FAQ问题",
    "FAQ原始答案",
    "关键词",
    "分类",
)

SNAPSHOT_HEADERS: tuple[str, ...] = (
    "快照ID",
    "周期",
    "客户",
    "报告周期开始",
    "报告周期结束",
    "周期状态",
    "确认时间",
    "知识库条数",
    "知识库内容sha256",
    "AI知识库来源文件sha256",
    "未知问题来源文件sha256",
)


class ReviewDatasetError(Exception):
    """The review dataset or the filled annotation file cannot be used."""


def _json_bytes(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def knowledge_item_payload(items: Sequence[KnowledgeBaseItem]) -> list[dict[str, Any]]:
    return [
        {
            "sourceOrder": item.source_order,
            "excelRow": item.excel_row,
            "question": item.question,
            "answer": item.answer,
            "keywords": item.keywords,
            "category": item.category,
        }
        for item in items
    ]


def content_sha256(items: Sequence[KnowledgeBaseItem]) -> str:
    return hashlib.sha256(_json_bytes(knowledge_item_payload(items))).hexdigest()


def snapshot_id(period: str, items: Sequence[KnowledgeBaseItem]) -> str:
    return f"tongren-{period}-{content_sha256(items)[:12]}"


def _order_of(candidate: object) -> int | None:
    if not isinstance(candidate, Mapping):
        return None
    item = candidate.get("knowledgeItem")
    if not isinstance(item, Mapping):
        return None
    order = item.get("sourceOrder")
    return int(order) if order is not None else None


@dataclass(frozen=True)
class CycleSnapshot:
    period: str
    snapshot_id: str
    client: str
    start_date: str | None
    end_date: str | None
    cycle_status: str | None
    confirmed_at: str | None
    content_sha256: str
    items: tuple[KnowledgeBaseItem, ...]
    groups: Mapping[str, GroupedIssue]
    old_ai_reference: Mapping[str, Mapping[str, tuple[int, ...]]]
    matched_issue_ids: frozenset[str]
    source_files: tuple[Mapping[str, Any], ...]

    @property
    def items_by_order(self) -> dict[int, KnowledgeBaseItem]:
        return {item.source_order: item for item in self.items}


@dataclass(frozen=True)
class ReviewIssue:
    period: str
    snapshot_id: str
    issue_id: str
    inclusion: str
    standard_question: str
    category: str
    original_questions: tuple[str, ...]
    inquiry_count: str
    disposition: str
    old_ai_status: str
    old_ai_reference_orders: tuple[int, ...]
    selection_note: str = ""


@dataclass(frozen=True)
class MatchedCandidate:
    """A matched issue plus the facts used to sample it deterministically."""

    issue_id: str
    standard_question: str
    category: str
    original_questions: tuple[str, ...]
    inquiry_count: str
    merged_inquiry_count: Decimal
    first_seen_order: int
    disposition: str
    old_ai_status: str
    old_ai_reference_orders: tuple[int, ...]
    has_partial_reference: bool


def allocate_by_cycle(counts: Mapping[str, int], total: int) -> dict[str, int]:
    """Split ``total`` across cycles proportionally (largest remainder method)."""

    available_total = sum(counts.values())
    if total <= 0 or available_total <= 0:
        return {period: 0 for period in counts}
    if available_total <= total:
        return {period: value for period, value in counts.items()}
    quotas = {period: value * total / available_total for period, value in counts.items()}
    allocation = {period: int(quota) for period, quota in quotas.items()}
    remainder = total - sum(allocation.values())
    order = sorted(
        counts,
        key=lambda period: (-(quotas[period] - allocation[period]), period),
    )
    for period in order:
        if remainder <= 0:
            break
        if allocation[period] < counts[period]:
            allocation[period] += 1
            remainder -= 1
    while remainder > 0:
        progressed = False
        for period in order:
            if remainder <= 0:
                break
            if allocation[period] < counts[period]:
                allocation[period] += 1
                remainder -= 1
                progressed = True
        if not progressed:
            break
    return allocation


def select_cycle_matched(
    candidates: Sequence[MatchedCandidate], count: int
) -> list[MatchedCandidate]:
    """Pick ``count`` representative matched issues inside one cycle.

    Order: up to two issues whose previous run stored a partial-match reference
    (the ambiguous cases), then the rest by inquiry volume and first appearance.
    """

    if count <= 0:
        return []
    chosen: list[MatchedCandidate] = []
    chosen_ids: set[str] = set()
    partials = sorted(
        (candidate for candidate in candidates if candidate.has_partial_reference),
        key=lambda candidate: (-candidate.merged_inquiry_count, candidate.first_seen_order),
    )
    for candidate in partials[:2]:
        if len(chosen) >= count:
            break
        chosen.append(candidate)
        chosen_ids.add(candidate.issue_id)
    ordered = sorted(
        (candidate for candidate in candidates if candidate.issue_id not in chosen_ids),
        key=lambda candidate: (-candidate.merged_inquiry_count, candidate.first_seen_order),
    )
    for candidate in ordered:
        if len(chosen) >= count:
            break
        chosen.append(candidate)
        chosen_ids.add(candidate.issue_id)
    return chosen[:count]


@dataclass(frozen=True)
class ReviewPlan:
    snapshots: tuple[CycleSnapshot, ...]
    issues: tuple[ReviewIssue, ...]
    rank_sizes: tuple[int, ...]
    selection_notes: tuple[str, ...] = ()

    def snapshot_for(self, period: str) -> CycleSnapshot:
        for snapshot in self.snapshots:
            if snapshot.period == period:
                return snapshot
        raise ReviewDatasetError(f"缺少周期快照：{period}")


def _knowledge_items_from_payload(
    raw_items: Iterable[Mapping[str, Any]]
) -> tuple[KnowledgeBaseItem, ...]:
    items: list[KnowledgeBaseItem] = []
    for raw in raw_items:
        items.append(
            KnowledgeBaseItem(
                excel_row=int(raw.get("excelRow") or 0),
                source_order=int(raw.get("sourceOrder") or 0),
                question=str(raw.get("question") or ""),
                answer=str(raw.get("answer") or ""),
                category=(raw.get("category") or None),
                keywords=(raw.get("keywords") or None),
            )
        )
    return tuple(items)


def _groups_from_payload(
    raw_groups: Iterable[Mapping[str, Any]]
) -> dict[str, GroupedIssue]:
    groups: dict[str, GroupedIssue] = {}
    for raw in raw_groups:
        rows = tuple(
            SourceUnknownIssue(
                excel_row=int(row.get("excelRow") or 0),
                source_order=int(row.get("sourceOrder") or 0),
                question=str(row.get("question") or ""),
                inquiry_count=Decimal(str(row.get("inquiryCount") or 0)),
                inquiry_time=row.get("inquiryTime"),
                session_id=row.get("sessionId"),
            )
            for row in (raw.get("sourceRows") or [])
        )
        groups[str(raw["issueId"])] = GroupedIssue(
            issue_id=str(raw["issueId"]),
            source_rows=rows,
            disposition=IssueDisposition(raw["disposition"]),
            standard_question=str(raw.get("standardQuestion") or ""),
            category=str(raw.get("category") or ""),
            reason=str(raw.get("reason") or ""),
            manual_confirmation_point=str(raw.get("manualConfirmationPoint") or ""),
            merged_inquiry_count=Decimal(str(raw.get("mergedInquiryCount") or 0)),
            original_question_count=int(raw.get("originalQuestionCount") or len(rows)),
            first_seen_order=int(raw.get("firstSeenOrder") or 0),
            frequency_rank=raw.get("frequencyRank"),
        )
    return groups


def _old_ai_reference(
    unknown: Mapping[str, Any]
) -> dict[str, dict[str, tuple[int, ...]]]:
    labels: dict[str, dict[str, tuple[int, ...]]] = {}
    for match in unknown.get("knowledgeMatches") or []:
        issue_id = str(match.get("issueId") or "")
        candidates = tuple(
            order
            for order in (
                _order_of(candidate) for candidate in (match.get("candidates") or [])
            )
            if order is not None
        )
        if candidates:
            labels.setdefault(issue_id, {})["ai_candidates"] = candidates
    for item in unknown.get("manualReview") or []:
        issue_id = str(item.get("issueId") or "")
        order = _order_of(item.get("possibleMatch"))
        if order is not None:
            labels.setdefault(issue_id, {})["manual_partial"] = (order,)
    return labels


def load_snapshot(
    cycle_dir: Path,
    *,
    payload_file: str = "unknown-issue.json",
    metadata_file: str = "unknown-issue-metadata.json",
) -> CycleSnapshot:
    payload_path = cycle_dir / payload_file
    if not payload_path.is_file():
        raise ReviewDatasetError(f"缺少未知问题产物：{payload_path}")
    payload = json.loads(payload_path.read_text(encoding="utf-8"))
    unknown = payload["unknownIssues"]
    period = cycle_dir.name
    items = _knowledge_items_from_payload(unknown["knowledgeBase"]["items"])
    metadata: Mapping[str, Any] = {}
    metadata_path = cycle_dir / metadata_file
    if metadata_path.is_file():
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    period_range = metadata.get("reportPeriod") or payload.get("reportPeriod") or {}
    matched = {
        str(match.get("issueId") or "")
        for match in (unknown.get("knowledgeMatches") or [])
        if (match.get("candidates") or [])
    }
    return CycleSnapshot(
        period=period,
        snapshot_id=snapshot_id(period, items),
        client=str(metadata.get("client") or payload.get("client") or ""),
        start_date=period_range.get("startDate"),
        end_date=period_range.get("endDate"),
        cycle_status=metadata.get("status"),
        confirmed_at=metadata.get("confirmedAt"),
        content_sha256=content_sha256(items),
        items=items,
        groups=_groups_from_payload(unknown["classification"]["allGroups"]),
        old_ai_reference=_old_ai_reference(unknown),
        matched_issue_ids=frozenset(matched),
        source_files=tuple(metadata.get("sourceFiles") or ()),
    )


def _old_ai_status(snapshot: CycleSnapshot, issue_id: str) -> str:
    labels = snapshot.old_ai_reference.get(issue_id)
    if not labels:
        return "未进入匹配"
    if "manual_partial" in labels:
        return "旧AI判为部分匹配"
    return "旧AI已给出候选"


def select_extra_issues(
    snapshots: Sequence[CycleSnapshot], per_category: int
) -> tuple[list[ReviewIssue], list[str]]:
    """Pick supplemental issues: equal split per category, one per cycle first.

    Round 1 takes at most one issue per cycle for each category.  If a category
    still needs more, later rounds take the next issue of the same category from
    the remaining cycles, and the note records that reason.  A category that runs
    out of candidates altogether is reported as a shortfall.
    """

    issues: list[ReviewIssue] = []
    notes: list[str] = []
    for disposition, label in EXTRA_CATEGORIES:
        pools: dict[str, list[GroupedIssue]] = {}
        for snapshot in snapshots:
            pool = [
                issue
                for issue in snapshot.groups.values()
                if issue.issue_id not in snapshot.matched_issue_ids
                and issue.disposition is disposition
            ]
            pool.sort(
                key=lambda issue: (-issue.merged_inquiry_count, issue.first_seen_order)
            )
            pools[snapshot.period] = pool
        taken = {period: 0 for period in pools}
        picked: list[tuple[CycleSnapshot, GroupedIssue, int]] = []
        round_index = 0
        while len(picked) < per_category:
            round_index += 1
            progressed = False
            for snapshot in snapshots:
                if len(picked) >= per_category:
                    break
                period = snapshot.period
                pool = pools[period]
                if taken[period] >= len(pool):
                    continue
                picked.append((snapshot, pool[taken[period]], round_index))
                taken[period] += 1
                progressed = True
            if not progressed:
                break
        for snapshot, issue, round_index in picked:
            if round_index == 1:
                note = f"{label}：第1轮，每周期每类1条"
            else:
                note = (
                    f"{label}：第{round_index}轮补充"
                    "（首轮每周期1条后仍未满，从其余周期同类问题继续补充）"
                )
            issues.append(
                ReviewIssue(
                    period=snapshot.period,
                    snapshot_id=snapshot.snapshot_id,
                    issue_id=issue.issue_id,
                    inclusion=f"{INCLUSION_EXTRA}：{label}",
                    standard_question=issue.standard_question,
                    category=issue.category,
                    original_questions=issue.original_questions,
                    inquiry_count=str(issue.merged_inquiry_count),
                    disposition=issue.disposition.value,
                    old_ai_status="未进入匹配",
                    old_ai_reference_orders=(),
                    selection_note=note,
                )
            )
        if len(picked) < per_category:
            notes.append(
                f"{label}样本不足：全周期可用 {len(picked)} 条，目标 {per_category} 条。"
            )
    return issues, notes


def build_plan(
    root: Path,
    client_dir: str,
    *,
    rank_sizes: Sequence[int] = DEFAULT_RANK_SIZES,
    matched_total: int = DEFAULT_MATCHED_TOTAL,
    extra_per_category: int = DEFAULT_EXTRA_PER_CATEGORY,
) -> ReviewPlan:
    base = root / client_dir
    if not base.is_dir():
        raise ReviewDatasetError(f"未找到客户目录：{base}")
    snapshots: list[CycleSnapshot] = []
    cycle_candidates: dict[str, list[MatchedCandidate]] = {}
    for directory in sorted(base.iterdir()):
        if not directory.is_dir() or not (directory / "unknown-issue.json").is_file():
            continue
        snapshot = load_snapshot(directory)
        snapshots.append(snapshot)
        candidates: list[MatchedCandidate] = []
        for issue_id in sorted(snapshot.matched_issue_ids):
            issue = snapshot.groups.get(issue_id)
            if issue is None:
                continue
            labels = snapshot.old_ai_reference.get(issue_id, {})
            orders: list[int] = []
            for key in ("ai_candidates", "manual_partial"):
                for order in labels.get(key, ()):
                    if order not in orders:
                        orders.append(order)
            candidates.append(
                MatchedCandidate(
                    issue_id=issue_id,
                    standard_question=issue.standard_question,
                    category=issue.category,
                    original_questions=issue.original_questions,
                    inquiry_count=str(issue.merged_inquiry_count),
                    merged_inquiry_count=issue.merged_inquiry_count,
                    first_seen_order=issue.first_seen_order,
                    disposition=issue.disposition.value,
                    old_ai_status=_old_ai_status(snapshot, issue_id),
                    old_ai_reference_orders=tuple(orders),
                    has_partial_reference="manual_partial" in labels,
                )
            )
        cycle_candidates[snapshot.period] = candidates
    if not snapshots:
        raise ReviewDatasetError(f"{base} 下没有可用的未知问题周期产物。")

    allocation = allocate_by_cycle(
        {period: len(candidates) for period, candidates in cycle_candidates.items()},
        matched_total,
    )
    matched_issues: list[ReviewIssue] = []
    for snapshot in snapshots:
        allocation_for_cycle = allocation.get(snapshot.period, 0)
        picked = select_cycle_matched(
            cycle_candidates[snapshot.period], allocation_for_cycle
        )
        for candidate in picked:
            basis = "部分匹配优先" if candidate.has_partial_reference else "按询问量排序"
            matched_issues.append(
                ReviewIssue(
                    period=snapshot.period,
                    snapshot_id=snapshot.snapshot_id,
                    issue_id=candidate.issue_id,
                    inclusion=INCLUSION_MATCHED,
                    standard_question=candidate.standard_question,
                    category=candidate.category,
                    original_questions=candidate.original_questions,
                    inquiry_count=candidate.inquiry_count,
                    disposition=candidate.disposition,
                    old_ai_status=candidate.old_ai_status,
                    old_ai_reference_orders=candidate.old_ai_reference_orders,
                    selection_note=(
                        f"代表样本：全周期按匹配问题数分层（本周期名额 {allocation_for_cycle}）；{basis}"
                    ),
                )
            )

    extra_issues, extra_notes = select_extra_issues(snapshots, extra_per_category)
    notes = list(extra_notes)
    if len(matched_issues) < matched_total:
        notes.append(
            f"匹配环节样本不足：可用 {len(matched_issues)} 条，目标 {matched_total} 条。"
        )
    if len(extra_issues) < extra_per_category * len(EXTRA_CATEGORIES):
        notes.append(
            f"补样不足：实际 {len(extra_issues)} 条，目标 "
            f"{extra_per_category * len(EXTRA_CATEGORIES)} 条。"
        )
    return ReviewPlan(
        snapshots=tuple(snapshots),
        issues=tuple(matched_issues) + tuple(extra_issues),
        rank_sizes=tuple(rank_sizes),
        selection_notes=tuple(notes),
    )


def build_indexes(
    plan: ReviewPlan, *, settings: HospitalRetrievalSettings | None = None
) -> dict[str, HospitalKnowledgeIndex]:
    settings = settings or HospitalRetrievalSettings(rank_sizes=plan.rank_sizes)
    return {
        snapshot.snapshot_id: HospitalKnowledgeIndex(snapshot.items, settings=settings)
        for snapshot in plan.snapshots
    }


def retrieve_for_issue(
    plan: ReviewPlan,
    issue: ReviewIssue,
    indexes: Mapping[str, HospitalKnowledgeIndex],
) -> HospitalCandidateRetrievalResult:
    snapshot = plan.snapshot_for(issue.period)
    group = snapshot.groups.get(issue.issue_id)
    if group is None:
        raise ReviewDatasetError(f"快照中找不到问题：{issue.period}/{issue.issue_id}")
    return indexes[issue.snapshot_id].retrieve(group)


def format_orders(orders: Sequence[int]) -> str:
    return ", ".join(str(order) for order in orders)


def _candidate_profile(
    result: HospitalCandidateRetrievalResult, size: int
) -> tuple[list[int], list[str]]:
    orders: list[int] = []
    questions: list[str] = []
    for candidate in result.top(size):
        orders.append(candidate.source_order)
        questions.append(f"#{candidate.rank} {candidate.item.question}")
    return orders, questions


def write_snapshot_manifest(path: Path, plan: ReviewPlan) -> Path:
    payload = {
        "schemaVersion": SCHEMA_VERSION,
        "generatedAt": utc_now(),
        "rankSizes": list(plan.rank_sizes),
        "snapshots": [
            {
                "snapshotId": snapshot.snapshot_id,
                "period": snapshot.period,
                "client": snapshot.client,
                "startDate": snapshot.start_date,
                "endDate": snapshot.end_date,
                "cycleStatus": snapshot.cycle_status,
                "confirmedAt": snapshot.confirmed_at,
                "knowledgeItemCount": len(snapshot.items),
                "contentSha256": snapshot.content_sha256,
                "sourceFiles": [dict(item) for item in snapshot.source_files],
                "items": knowledge_item_payload(snapshot.items),
            }
            for snapshot in plan.snapshots
        ],
        "issues": [
            {
                "period": issue.period,
                "snapshotId": issue.snapshot_id,
                "issueId": issue.issue_id,
                "inclusion": issue.inclusion,
                "standardQuestion": issue.standard_question,
                "category": issue.category,
                "originalQuestions": list(issue.original_questions),
                "inquiryCount": issue.inquiry_count,
                "disposition": issue.disposition,
                "oldAiStatus": issue.old_ai_status,
                "oldAiReferenceOrders": list(issue.old_ai_reference_orders),
                "selectionNote": issue.selection_note,
            }
            for issue in plan.issues
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _issue_group(issue: ReviewIssue) -> GroupedIssue:
    """Rehydrate a GroupedIssue so retrieval works from the manifest alone."""

    questions = issue.original_questions or (issue.standard_question,)
    rows = tuple(
        SourceUnknownIssue(
            excel_row=index + 2,
            source_order=index,
            question=question,
            inquiry_count=Decimal(str(issue.inquiry_count or 0))
            if index == 0
            else Decimal("0"),
            inquiry_time=None,
            session_id=None,
        )
        for index, question in enumerate(questions)
    )
    disposition = (
        IssueDisposition(issue.disposition)
        if issue.disposition in {item.value for item in IssueDisposition}
        else IssueDisposition.HIGH_FREQUENCY
    )
    return GroupedIssue(
        issue_id=issue.issue_id,
        source_rows=rows,
        disposition=disposition,
        standard_question=issue.standard_question,
        category=issue.category,
        reason="",
        manual_confirmation_point="",
        merged_inquiry_count=Decimal(str(issue.inquiry_count or 0)),
        original_question_count=len(rows),
        first_seen_order=0,
    )


def load_snapshot_manifest(path: Path) -> ReviewPlan:
    payload = json.loads(path.read_text(encoding="utf-8"))
    issues = tuple(
        ReviewIssue(
            period=item["period"],
            snapshot_id=item["snapshotId"],
            issue_id=item["issueId"],
            inclusion=item.get("inclusion") or "",
            standard_question=item.get("standardQuestion") or "",
            category=item.get("category") or "",
            original_questions=tuple(item.get("originalQuestions") or ()),
            inquiry_count=str(item.get("inquiryCount") or ""),
            disposition=item.get("disposition") or "",
            old_ai_status=item.get("oldAiStatus") or "",
            old_ai_reference_orders=tuple(item.get("oldAiReferenceOrders") or ()),
            selection_note=item.get("selectionNote") or "",
        )
        for item in payload.get("issues") or []
    )
    snapshots = []
    for item in payload.get("snapshots") or []:
        period = item["period"]
        period_issues = [issue for issue in issues if issue.period == period]
        snapshots.append(
            CycleSnapshot(
                period=period,
                snapshot_id=item["snapshotId"],
                client=item.get("client") or "",
                start_date=item.get("startDate"),
                end_date=item.get("endDate"),
                cycle_status=item.get("cycleStatus"),
                confirmed_at=item.get("confirmedAt"),
                content_sha256=item.get("contentSha256") or "",
                items=_knowledge_items_from_payload(item.get("items") or []),
                groups={issue.issue_id: _issue_group(issue) for issue in period_issues},
                old_ai_reference={},
                matched_issue_ids=frozenset(issue.issue_id for issue in period_issues),
                source_files=tuple(item.get("sourceFiles") or ()),
            )
        )
    return ReviewPlan(
        snapshots=snapshots,
        issues=issues,
        rank_sizes=tuple(payload.get("rankSizes") or DEFAULT_RANK_SIZES),
    )


def _write_instructions_sheet(worksheet, plan: ReviewPlan) -> None:
    matched = sum(1 for issue in plan.issues if issue.inclusion == INCLUSION_MATCHED)
    extra = len(plan.issues) - matched
    rows = [
        ("阶段二A：同仁医院本地检索人工验收表", ""),
        ("", ""),
        ("填写位置", f"工作表「{SHEET_REVIEW}」最后 5 列（列名以【人工填写】开头）"),
        ("允许的覆盖状态", "、".join(COVERAGE_STATUSES)),
        (
            "正确FAQ编号",
            "填「知识库快照」工作中同周期、同快照ID下的 FAQ编号；多个用英文逗号分隔；"
            "未覆盖或无法判断时留空",
        ),
        (
            "为什么不能照抄旧AI结果",
            "旧AI结论不是人工确认的正确答案，只能参考；人工列初始为空，脚本不会用旧AI结果代替标注",
        ),
        (
            "如何检查 Top50 之外的 FAQ",
            f"打开「{SHEET_KNOWLEDGE}」工作表，按快照ID+周期筛选即可看到该周期全部 FAQ；"
            f"「{SHEET_CANDIDATES}」工作表给出每个问题 Top{max(plan.rank_sizes)} 候选的排名、"
            "各通道名次、得分与命中词",
        ),
        (
            "快照ID含义",
            "tongren-<周期>-<知识库内容sha256前12位>；不同周期的相同 source_order 不是同一条FAQ，"
            "必须用快照ID+编号定位",
        ),
        ("无法判断", "单独统计，不计入正确或错误；请在备注里写明缺少什么信息"),
        (
            "部分覆盖",
            "该问题仍有知识点没有 FAQ 能完整回答时填“部分覆盖”，正确FAQ编号填能回答已覆盖部分的那条（可多条）",
        ),
        (
            "多个正确FAQ的统计口径",
            "评估脚本按“任一正确FAQ进入TopN”计算问题级召回，并另外输出每条确认FAQ的命中明细",
        ),
        ("问题ID", "沿用历史产物里的 issueId，便于回溯原始周期数据"),
        (
            "样本构成",
            f"进入匹配环节的代表样本 {matched} 条（从阶段一 58 条中按周期分层抽取）"
            f" + 补样 {extra} 条（需人工确认/低价值问题/直接删除，每类目标相同）",
        ),
        (
            "补样规则",
            "每类先按“每周期 1 条”取；某类不足时从其他周期同类问题继续补充，"
            "原因记录在“入选原因”列与 build-summary.json",
        ),
        ("", ""),
        ("填写完成后运行", "python scripts/evaluate_hospital_local_retrieval_recall.py"),
        ("输出", "work/local-retrieval-recall/evaluation.json 与 evaluation.md"),
    ]
    worksheet.column_dimensions["A"].width = 26
    worksheet.column_dimensions["B"].width = 110
    for row_index, (label, text) in enumerate(rows, start=1):
        label_cell = worksheet.cell(row=row_index, column=1, value=label)
        label_cell.font = Font(bold=bool(label))
        label_cell.alignment = Alignment(vertical="top")
        text_cell = worksheet.cell(row=row_index, column=2, value=text)
        text_cell.alignment = Alignment(wrap_text=True, vertical="top")


def _style_sheet(worksheet, *, widths: Sequence[int]) -> None:
    header_fill = PatternFill("solid", fgColor="5B9BD5")
    for cell in worksheet[1]:
        cell.fill = header_fill
        cell.font = Font(bold=True, color="FFFFFF")
        cell.alignment = Alignment(
            horizontal="center", vertical="center", wrap_text=True
        )
    for index, width in enumerate(widths, start=1):
        worksheet.column_dimensions[get_column_letter(index)].width = width
    worksheet.freeze_panes = "A2"


def write_review_workbook(path: Path, plan: ReviewPlan) -> Path:
    workbook = Workbook()
    instructions = workbook.active
    instructions.title = SHEET_INSTRUCTIONS
    _write_instructions_sheet(instructions, plan)

    review = workbook.create_sheet(SHEET_REVIEW)
    review.append(list(REVIEW_HEADERS))
    candidates_sheet = workbook.create_sheet(SHEET_CANDIDATES)
    candidates_sheet.append(list(CANDIDATE_HEADERS))
    knowledge_sheet = workbook.create_sheet(SHEET_KNOWLEDGE)
    knowledge_sheet.append(list(KNOWLEDGE_HEADERS))
    snapshots_sheet = workbook.create_sheet(SHEET_SNAPSHOTS)
    snapshots_sheet.append(list(SNAPSHOT_HEADERS))

    indexes = build_indexes(plan)
    for snapshot in plan.snapshots:
        for item in snapshot.items:
            knowledge_sheet.append(
                [
                    snapshot.snapshot_id,
                    snapshot.period,
                    item.source_order,
                    item.excel_row,
                    item.question,
                    item.answer,
                    item.keywords or "",
                    item.category or "",
                ]
            )
        source_by_role = {
            str(entry.get("role") or ""): entry for entry in snapshot.source_files
        }
        snapshots_sheet.append(
            [
                snapshot.snapshot_id,
                snapshot.period,
                snapshot.client,
                snapshot.start_date,
                snapshot.end_date,
                snapshot.cycle_status,
                snapshot.confirmed_at,
                len(snapshot.items),
                snapshot.content_sha256,
                (source_by_role.get("AI知识库源数据") or {}).get("sha256", ""),
                (source_by_role.get("本期未知问题源数据") or {}).get("sha256", ""),
            ]
        )

    top_size = max(plan.rank_sizes)
    for issue in plan.issues:
        result = retrieve_for_issue(plan, issue, indexes)
        snapshot = plan.snapshot_for(issue.period)
        items_by_order = snapshot.items_by_order
        reference_questions = [
            f"#{order} {items_by_order[order].question}"
            for order in issue.old_ai_reference_orders
            if order in items_by_order
        ]
        top16_orders, top16_questions = _candidate_profile(result, 16)
        top30_orders, top30_questions = _candidate_profile(result, 30)
        top50_orders, top50_questions = _candidate_profile(result, 50)
        review.append(
            [
                issue.period,
                issue.snapshot_id,
                issue.issue_id,
                issue.inclusion
                if not issue.selection_note
                else f"{issue.inclusion}；{issue.selection_note}",
                issue.standard_question,
                " | ".join(issue.original_questions),
                issue.inquiry_count,
                issue.old_ai_status,
                format_orders(issue.old_ai_reference_orders),
                " | ".join(reference_questions),
                format_orders(top16_orders),
                " | ".join(top16_questions),
                format_orders(top30_orders),
                " | ".join(top30_questions),
                format_orders(top50_orders),
                " | ".join(top50_questions),
                "",
                "",
                "",
                "",
                "",
            ]
        )
        for candidate in result.top(top_size):
            ranks = candidate.channel_ranks
            candidates_sheet.append(
                [
                    issue.period,
                    issue.snapshot_id,
                    issue.issue_id,
                    candidate.rank,
                    candidate.source_order,
                    candidate.item.question,
                    candidate.item.answer,
                    round(candidate.score, 6),
                    ranks.get("question", ""),
                    ranks.get("answer", ""),
                    ranks.get("keywords", ""),
                    ranks.get("category", ""),
                    ranks.get("alias_1", ""),
                    "、".join(candidate.matched_terms),
                    candidate.evidence_text(),
                ]
            )

    _style_sheet(
        review,
        widths=(
            16, 30, 12, 24, 40, 46, 10, 20, 20, 40,
            24, 60, 24, 60, 24, 70, 18, 22, 30, 12, 12,
        ),
    )
    _style_sheet(
        candidates_sheet, widths=(16, 30, 12, 8, 10, 40, 50, 12, 12, 12, 12, 12, 12, 28, 60)
    )
    _style_sheet(knowledge_sheet, widths=(30, 16, 10, 8, 40, 60, 20, 16))
    _style_sheet(snapshots_sheet, widths=(30, 16, 12, 14, 14, 12, 24, 12, 66, 66, 66))

    if review.max_row >= 2:
        validation = DataValidation(
            type="list",
            formula1='"' + ",".join(COVERAGE_STATUSES) + '"',
            allow_blank=True,
            showDropDown=False,
        )
        validation.errorTitle = "覆盖状态取值无效"
        validation.error = "只能填写：完全覆盖 / 部分覆盖 / 未覆盖 / 无法判断"
        review.add_data_validation(validation)
        validation.add(f"Q2:Q{review.max_row}")

    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)
    return path


def read_annotations(
    path: Path,
) -> tuple[dict[tuple[str, str], dict[str, Any]], list[str]]:
    """Read the manual columns; returns {(period, issue_id): row} and warnings."""

    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        if SHEET_REVIEW not in workbook.sheetnames:
            raise ReviewDatasetError(f"标注文件缺少工作表：{SHEET_REVIEW}")
        rows = list(workbook[SHEET_REVIEW].iter_rows(values_only=True))
    finally:
        workbook.close()
    if not rows:
        raise ReviewDatasetError("标注工作表为空。")
    header = [str(value or "").strip() for value in rows[0]]
    indexes = {name: position for position, name in enumerate(header)}
    missing = [name for name in REVIEW_HEADERS if name not in indexes]
    if missing:
        raise ReviewDatasetError(f"标注工作表缺少列：{'、'.join(missing)}")
    annotations: dict[tuple[str, str], dict[str, Any]] = {}
    warnings: list[str] = []
    for row_number, values in enumerate(rows[1:], start=2):
        period = str(values[indexes["周期"]] or "").strip()
        issue_id = str(values[indexes["问题ID"]] or "").strip()
        if not period or not issue_id:
            continue
        status = str(values[indexes[COLUMN_STATUS]] or "").strip()
        raw_orders = str(values[indexes[COLUMN_ORDERS]] or "").strip()
        if status and status not in COVERAGE_STATUSES:
            warnings.append(f"第{row_number}行覆盖状态“{status}”不在允许取值内。")
        orders: list[int] = []
        if raw_orders:
            normalized = raw_orders.replace("，", ",").replace("、", ",").replace(";", ",")
            for token in normalized.split(","):
                token = token.strip()
                if not token:
                    continue
                try:
                    orders.append(int(token))
                except ValueError:
                    warnings.append(f"第{row_number}行正确FAQ编号“{token}”不是整数。")
                    orders = []
                    break
        annotations[(period, issue_id)] = {
            "row_number": row_number,
            "snapshot_id": str(values[indexes["快照ID"]] or "").strip(),
            "status": status,
            "orders": tuple(orders),
            "note": str(values[indexes[COLUMN_NOTE]] or "").strip(),
            "reviewer": str(values[indexes[COLUMN_REVIEWER]] or "").strip(),
            "review_date": str(values[indexes[COLUMN_DATE]] or "").strip(),
        }
    return annotations, warnings


def _has_manual_input(entry: Mapping[str, Any]) -> bool:
    if str(entry.get("status") or "").strip():
        return True
    if tuple(entry.get("orders") or ()):
        return True
    for key in ("note", "reviewer", "review_date"):
        if str(entry.get(key) or "").strip():
            return True
    return False


def count_manual_annotations(path: Path) -> int:
    """Rows that already carry human input; 0 when absent or unreadable."""

    if not Path(path).is_file():
        return 0
    try:
        annotations, _ = read_annotations(Path(path))
    except ReviewDatasetError:
        return 0
    return sum(1 for entry in annotations.values() if _has_manual_input(entry))


def overwrite_guard(path: Path, *, force: bool = False) -> tuple[bool, str]:
    """Decide whether the builder may write over an existing annotation file.

    Human input is never overwritten silently: when the manual columns already
    carry values the caller must pass ``force=True`` (the CLI then makes a
    timestamped backup before writing).
    """

    target = Path(path)
    if not target.is_file():
        return True, "目标文件不存在，直接生成。"
    annotated = count_manual_annotations(target)
    if annotated == 0:
        return True, "已存在的标注文件没有人工填写内容，可安全覆盖。"
    if force:
        return (
            True,
            f"已存在 {annotated} 行人工填写内容；按 --force-overwrite 覆盖（会先备份）。",
        )
    return (
        False,
        f"已存在 {annotated} 行人工填写内容，已停止生成以免覆盖人工标注。"
        "请用 --output-dir 生成到新目录，或确认后加 --force-overwrite（脚本会先备份）。",
    )


def _miss_reason(
    rank: int | None, score: float, channel_ranks: Mapping[str, int]
) -> tuple[str, str]:
    if rank is None or score <= 0:
        return (
            "ZERO_HIT",
            "本地零命中：查询与确认FAQ之间没有任何字符 n-gram 重叠"
            "（得分为 0，名次只是零分条目的稳定排序位置）。",
        )
    channels = "、".join(
        f"{channel_label(channel)}第{position}名"
        for channel, position in sorted(channel_ranks.items(), key=lambda pair: pair[1])
    )
    return (
        "RANKED_OUTSIDE_50",
        f"命中但排名第 {rank} 位（{channels or '无通道进入前160'}）：被更高重叠的 FAQ 挤出 Top50。",
    )


def evaluate(
    plan: ReviewPlan,
    annotations: Mapping[tuple[str, str], Mapping[str, Any]],
    *,
    warnings: Sequence[str] = (),
    rank_sizes: Sequence[int] | None = None,
) -> dict[str, Any]:
    sizes = tuple(sorted(rank_sizes or plan.rank_sizes))
    largest = sizes[-1]
    indexes = build_indexes(plan)
    by_status: dict[str, int] = {status: 0 for status in COVERAGE_STATUSES}
    labeled = 0
    issue_hits: dict[int, int] = {size: 0 for size in sizes}
    status_hits: dict[str, dict[int, int]] = {
        status: {size: 0 for size in sizes} for status in RECALL_STATUSES
    }
    status_denominator: dict[str, int] = {status: 0 for status in RECALL_STATUSES}
    faq_confirmed = 0
    faq_hits: dict[int, int] = {size: 0 for size in sizes}
    channel_contribution: dict[str, int] = {}
    misses: list[dict[str, Any]] = []
    uncovered_with_old_reference = 0
    validation = list(warnings)

    for issue in plan.issues:
        annotation = annotations.get((issue.period, issue.issue_id))
        if not annotation or not annotation.get("status"):
            continue
        status = str(annotation.get("status") or "")
        if status not in COVERAGE_STATUSES:
            validation.append(
                f"{issue.period}/{issue.issue_id} 覆盖状态“{status}”无效，已跳过。"
            )
            continue
        labeled += 1
        by_status[status] += 1
        snapshot = plan.snapshot_for(issue.period)
        items_by_order = snapshot.items_by_order
        raw_orders = tuple(annotation.get("orders") or ())
        orders = [order for order in raw_orders if order in items_by_order]
        missing = [order for order in raw_orders if order not in items_by_order]
        if missing:
            validation.append(
                f"{issue.period}/{issue.issue_id} 的FAQ编号{missing}不在快照 "
                f"{issue.snapshot_id} 中。"
            )
        result = retrieve_for_issue(plan, issue, indexes)

        if status == STATUS_NONE and issue.old_ai_reference_orders:
            if any(result.contains(order, largest) for order in issue.old_ai_reference_orders):
                uncovered_with_old_reference += 1

        if status not in RECALL_STATUSES:
            continue
        if not orders:
            validation.append(
                f"{issue.period}/{issue.issue_id} 标记为“{status}”但没有可用的正确FAQ编号。"
            )
            continue

        status_denominator[status] += 1
        faq_confirmed += len(orders)
        for size in sizes:
            if any(result.contains(order, size) for order in orders):
                issue_hits[size] += 1
                status_hits[status][size] += 1
            for order in orders:
                rank = result.rank_of(order)
                if rank is not None and rank <= size:
                    faq_hits[size] += 1

        for order in orders:
            rank = result.rank_of(order)
            if rank is None or rank > largest:
                continue
            entry = result.candidate_for(order)
            if entry is None:
                continue
            if entry.channel_ranks:
                for channel in entry.channel_ranks:
                    key = "alias" if channel.startswith("alias_") else channel
                    channel_contribution[key] = channel_contribution.get(key, 0) + 1
            else:
                channel_contribution["weak_only"] = (
                    channel_contribution.get("weak_only", 0) + 1
                )

        ranked_orders = [
            (result.rank_of(order), order) for order in orders if result.rank_of(order) is not None
        ]
        if ranked_orders:
            best_rank, best_order = min(ranked_orders)
            entry = result.candidate_for(best_order)
            best_score = entry.score if entry is not None else 0.0
            best_channels = entry.channel_ranks if entry is not None else {}
        else:
            best_rank, best_score, best_channels = None, 0.0, {}
        if best_rank is None or best_rank > largest:
            reason_code, reason_text = _miss_reason(best_rank, best_score, best_channels)
            top1 = result.candidates[0] if result.candidates else None
            misses.append(
                {
                    "period": issue.period,
                    "snapshotId": issue.snapshot_id,
                    "issueId": issue.issue_id,
                    "standardQuestion": issue.standard_question,
                    "coverageStatus": status,
                    "confirmedOrders": list(orders),
                    "confirmedQuestions": [
                        items_by_order[order].question for order in orders
                    ],
                    "bestConfirmedRank": best_rank,
                    "bestConfirmedScore": round(best_score, 6),
                    "reasonCode": reason_code,
                    "reason": reason_text,
                    "top1Order": top1.source_order if top1 else None,
                    "top1Question": top1.item.question if top1 else "",
                    "note": annotation.get("note") or "",
                }
            )

    denominator_total = status_denominator[STATUS_COMPLETE] + status_denominator[STATUS_PARTIAL]
    issue_recall = {
        str(size): {
            "denominator": denominator_total,
            "hits": issue_hits[size],
            "recall": round(issue_hits[size] / denominator_total, 4)
            if denominator_total
            else None,
        }
        for size in sizes
    }
    status_recall = {
        status: {
            "denominator": status_denominator[status],
            "hits": {str(size): status_hits[status][size] for size in sizes},
            "recall": {
                str(size): round(status_hits[status][size] / status_denominator[status], 4)
                if status_denominator[status]
                else None
                for size in sizes
            },
        }
        for status in RECALL_STATUSES
    }
    faq_recall = {
        str(size): {
            "confirmedFaqTotal": faq_confirmed,
            "hits": faq_hits[size],
            "recall": round(faq_hits[size] / faq_confirmed, 4) if faq_confirmed else None,
        }
        for size in sizes
    }

    rows_total = len(plan.issues)
    if labeled == 0:
        dataset_status = "待标注"
    elif labeled < rows_total:
        dataset_status = "部分标注"
    else:
        dataset_status = "已完成标注"
    return {
        "schemaVersion": SCHEMA_VERSION,
        "generatedAt": utc_now(),
        "status": dataset_status,
        "rankSizes": list(sizes),
        "counts": {
            "rows": rows_total,
            "labeled": labeled,
            "unlabeled": rows_total - labeled,
            "byStatus": by_status,
            "recallDenominator": denominator_total,
            "uncoveredWithOldReferenceInTop50": uncovered_with_old_reference,
        },
        "note": "全部指标以人工确认数据为准；未标注时只报告“待标注”，不使用旧AI结果代替正确率。",
        "issueRecall": issue_recall if labeled else {str(size): None for size in sizes},
        "statusRecall": status_recall if labeled else {},
        "faqRecall": faq_recall if labeled else {},
        "channelContribution": channel_contribution,
        "misses": misses,
        "validation": validation,
    }


def evaluation_markdown(report: Mapping[str, Any]) -> str:
    lines: list[str] = ["# 同仁医院本地检索正确召回率（人工确认口径）", ""]
    counts = report["counts"]
    lines.append(f"- 状态：{report['status']}")
    lines.append(
        f"- 样本：共 {counts['rows']} 条，已标注 {counts['labeled']} 条，未标注 {counts['unlabeled']} 条"
    )
    lines.append(
        "- 覆盖状态分布："
        + "、".join(f"{status} {value}" for status, value in counts["byStatus"].items())
    )
    lines.append(f"- {report['note']}")
    lines.append("")
    if report["status"] == "待标注":
        lines.append("人工确认字段尚未填写，本轮不产出任何召回率（不得用旧AI结果代替）。")
        return "\n".join(lines) + "\n"
    lines.append("## 问题级召回率（任一正确FAQ进入TopN）")
    lines.append("")
    lines.append("| TopN | 分母 | 命中 | 召回率 |")
    lines.append("| --- | --- | --- | --- |")
    for size, stats in report["issueRecall"].items():
        recall = stats["recall"]
        lines.append(
            f"| Top{size} | {stats['denominator']} | {stats['hits']} | "
            + ("n/a |" if recall is None else f"{recall:.2%} |")
        )
    lines.append("")
    lines.append("## 分覆盖状态召回率")
    lines.append("")
    sizes = list(report["rankSizes"])
    lines.append("| 状态 | 分母 | " + " | ".join(f"Top{size}" for size in sizes) + " |")
    lines.append("| --- | --- | " + " | ".join("---" for _ in sizes) + " |")
    for status, stats in report["statusRecall"].items():
        cells = " | ".join(
            "n/a" if stats["recall"][str(size)] is None else f"{stats['recall'][str(size)]:.2%}"
            for size in sizes
        )
        lines.append(f"| {status} | {stats['denominator']} | {cells} |")
    lines.append("")
    lines.append("## 确认FAQ级命中")
    lines.append("")
    lines.append("| TopN | 确认FAQ总数 | 命中 | 命中率 |")
    lines.append("| --- | --- | --- | --- |")
    for size, stats in report["faqRecall"].items():
        recall = stats["recall"]
        lines.append(
            f"| Top{size} | {stats['confirmedFaqTotal']} | {stats['hits']} | "
            + ("n/a |" if recall is None else f"{recall:.2%} |")
        )
    lines.append("")
    lines.append("## 检索通道作用（命中确认FAQ时参与排名的通道）")
    lines.append("")
    if not report["channelContribution"]:
        lines.append("无命中记录。")
    else:
        for channel, count in sorted(
            report["channelContribution"].items(), key=lambda pair: -pair[1]
        ):
            label = "仅弱重叠" if channel == "weak_only" else channel_label(channel)
            lines.append(f"- {label}：{count} 次")
    lines.append("")
    lines.append("## 真正漏召回（Top50 之内没有确认FAQ）")
    lines.append("")
    if not report["misses"]:
        lines.append("无。")
    else:
        lines.append("| 周期 | 标准问法 | 状态 | 确认FAQ | 最好排名 | 原因 |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for miss in report["misses"]:
            questions = " / ".join(question[:24] for question in miss["confirmedQuestions"])
            lines.append(
                f"| {miss['period']} | {miss['standardQuestion'][:32]} | {miss['coverageStatus']} | "
                f"{questions} | {miss['bestConfirmedRank']} | {miss['reason']} |"
            )
    lines.append("")
    lines.append(
        f"- “旧AI判为未覆盖但参考FAQ在Top50内”的问题数："
        f"{counts['uncoveredWithOldReferenceInTop50']}（用于人工复核是否存在漏判）"
    )
    if report["validation"]:
        lines.append("")
        lines.append("## 校验提示")
        lines.append("")
        for item in report["validation"]:
            lines.append(f"- {item}")
    lines.append("")
    return "\n".join(lines)


__all__ = [
    "CANDIDATE_HEADERS",
    "COVERAGE_STATUSES",
    "CycleSnapshot",
    "DEFAULT_EXTRA_PER_CATEGORY",
    "DEFAULT_MATCHED_TOTAL",
    "DEFAULT_RANK_SIZES",
    "DEFAULT_RECALL_RANK",
    "EXTRA_CATEGORIES",
    "KNOWLEDGE_HEADERS",
    "MANUAL_COLUMNS",
    "RECALL_STATUSES",
    "REVIEW_HEADERS",
    "ReviewDatasetError",
    "ReviewIssue",
    "ReviewPlan",
    "MatchedCandidate",
    "SHEET_CANDIDATES",
    "SHEET_INSTRUCTIONS",
    "SHEET_KNOWLEDGE",
    "SHEET_REVIEW",
    "SHEET_SNAPSHOTS",
    "SNAPSHOT_HEADERS",
    "STATUS_COMPLETE",
    "STATUS_NONE",
    "STATUS_PARTIAL",
    "STATUS_UNKNOWN",
    "allocate_by_cycle",
    "build_indexes",
    "build_plan",
    "content_sha256",
    "count_manual_annotations",
    "evaluate",
    "evaluation_markdown",
    "format_orders",
    "load_snapshot",
    "load_snapshot_manifest",
    "overwrite_guard",
    "read_annotations",
    "retrieve_for_issue",
    "select_cycle_matched",
    "select_extra_issues",
    "snapshot_id",
    "utc_now",
    "write_review_workbook",
    "write_snapshot_manifest",
]
