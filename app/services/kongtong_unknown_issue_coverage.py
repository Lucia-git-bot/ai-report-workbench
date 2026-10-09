"""Kongtong Stage A knowledge recall, answer-level coverage review, and Excel export."""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections import Counter
from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence
from uuid import uuid4

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.services.knowledge_candidate_retriever import (
    KongtongKnowledgeCandidateRetriever,
    ScenicRetrievalSettings,
)


SCHEMA_VERSION = "1.0.0"
DEFAULT_COVERAGE_BATCH_SIZE = 20
MAX_REPAIR_ATTEMPTS = 2
COVERAGE_ACTIONS = {
    "完整覆盖": "不新增",
    "部分覆盖": "补充或优化现有FAQ",
    "未覆盖": "建议新增FAQ",
    "不适合沉淀为FAQ": "转人工或实时查询",
}
REVIEW_EDITABLE_FIELDS = frozenset(
    {
        "category",
        "standard_question",
        "coverage_status",
        "matched_knowledge_ids",
        "matched_questions",
        "answer_summary",
        "covered_part",
        "missing_part",
        "judgment_reason",
        "suggested_action",
    }
)
EXCEL_HEADERS = (
    "序号",
    "分类",
    "AI归纳后的标准问题",
    "代表性原始未知问题",
    "合并总频次",
    "合并问法数",
    "知识库匹配结果",
    "匹配到的知识库问题",
    "知识库答案摘要",
    "已覆盖部分",
    "仍缺失部分",
    "判断理由",
    "建议处理方式",
)


class KongtongCoverageError(Exception):
    """Base error for Stage A coverage processing."""


class KongtongCoverageInputError(KongtongCoverageError):
    """Input schema or lineage is invalid."""


class KongtongCoverageAIOutputError(KongtongCoverageError):
    """AI output cannot be safely reconciled with the supplied groups."""


class ScenicCoverageAIProvider(Protocol):
    def judge_coverage(self, items: Sequence[Mapping[str, object]]) -> dict: ...

    def repair_coverage(
        self,
        items: Sequence[Mapping[str, object]],
        previous_output: Mapping[str, object],
        validation_error: str,
    ) -> dict: ...


def _json_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def _sha256_json(value: object) -> str:
    return hashlib.sha256(_json_bytes(value)).hexdigest()


def _text(value: object, field: str) -> str:
    result = str(value or "").strip()
    if not result:
        raise KongtongCoverageAIOutputError(f"AI返回字段“{field}”不能为空。")
    return result


def _source_sha(input_payload: Mapping[str, object], role: str) -> str:
    files = input_payload.get("source_files")
    if not isinstance(files, list):
        raise KongtongCoverageInputError("第一轮输入缺少source_files。")
    for item in files:
        if isinstance(item, Mapping) and item.get("role") == role:
            digest = str(item.get("sha256") or "")
            if len(digest) == 64:
                return digest
    raise KongtongCoverageInputError(f"第一轮输入缺少{role} SHA256。")


def _validate_inputs(
    input_payload: Mapping[str, object], semantic_result: Mapping[str, object]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    for value, name in ((input_payload, "第一轮输入"), (semantic_result, "第二轮语义结果")):
        if value.get("customer_id") != "kongtong" or value.get("report_type") != "monthly":
            raise KongtongCoverageInputError(f"{name}仅支持kongtong/monthly。")
    if input_payload.get("period_key") != semantic_result.get("period_key"):
        raise KongtongCoverageInputError("第一轮输入与第二轮语义结果月份不一致。")
    groups = semantic_result.get("semantic_groups")
    knowledge = input_payload.get("knowledge_base")
    if not isinstance(groups, list) or not isinstance(knowledge, list) or not knowledge:
        raise KongtongCoverageInputError("缺少semantic_groups或knowledge_base。")

    group_ids: set[str] = set()
    normalized_groups: list[dict[str, Any]] = []
    for index, raw in enumerate(groups, start=1):
        if not isinstance(raw, Mapping):
            raise KongtongCoverageInputError(f"semantic_groups第{index}项必须是对象。")
        group_id = str(raw.get("group_id") or "").strip()
        if not group_id or group_id in group_ids:
            raise KongtongCoverageInputError(f"semantic_groups存在空或重复group_id：{group_id or '空'}。")
        required_text = ("category", "standard_question", "merge_reason")
        if any(not str(raw.get(field) or "").strip() for field in required_text):
            raise KongtongCoverageInputError(f"{group_id}缺少语义分组必填字段。")
        source_orders = raw.get("source_orders")
        representatives = raw.get("representative_questions")
        if not isinstance(source_orders, list) or not source_orders or len(set(source_orders)) != len(source_orders):
            raise KongtongCoverageInputError(f"{group_id}的source_orders无效。")
        if not isinstance(representatives, list) or not representatives:
            raise KongtongCoverageInputError(f"{group_id}缺少代表性原始问题。")
        frequency = raw.get("total_frequency")
        count = raw.get("merged_question_count")
        if isinstance(frequency, bool) or not isinstance(frequency, int) or frequency < 0:
            raise KongtongCoverageInputError(f"{group_id}的total_frequency无效。")
        if isinstance(count, bool) or not isinstance(count, int) or count != len(source_orders):
            raise KongtongCoverageInputError(f"{group_id}的merged_question_count无效。")
        group_ids.add(group_id)
        normalized_groups.append(deepcopy(dict(raw)))

    knowledge_ids: set[str] = set()
    normalized_knowledge: list[dict[str, Any]] = []
    for index, raw in enumerate(knowledge, start=1):
        if not isinstance(raw, Mapping):
            raise KongtongCoverageInputError(f"knowledge_base第{index}项必须是对象。")
        knowledge_id = raw.get("knowledge_id")
        key = str(knowledge_id)
        if knowledge_id is None or not key.strip() or key in knowledge_ids:
            raise KongtongCoverageInputError(f"knowledge_base存在空或重复knowledge_id：{key}。")
        if not str(raw.get("faq_question") or "").strip() or not str(raw.get("faq_answer") or "").strip():
            raise KongtongCoverageInputError(f"knowledge_id={key}缺少问题或答案。")
        knowledge_ids.add(key)
        normalized_knowledge.append(deepcopy(dict(raw)))
    return normalized_groups, normalized_knowledge


def retrieve_kongtong_knowledge_candidates(
    semantic_groups: Sequence[Mapping[str, object]],
    knowledge_base: Sequence[Mapping[str, object]],
    *,
    retriever: KongtongKnowledgeCandidateRetriever | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Run local retrieval only. This function never calls AI."""

    engine = retriever or KongtongKnowledgeCandidateRetriever()
    started = time.perf_counter()
    prepared: list[dict[str, Any]] = []
    counts: list[int] = []
    top_scores: list[float] = []
    pool_counts: list[int] = []
    for group in semantic_groups:
        result = engine.retrieve(group, knowledge_base)
        candidates = [dict(item) for item in result.candidates]
        counts.append(len(candidates))
        pool_counts.append(result.pool_count)
        if candidates:
            top_scores.append(float(candidates[0]["retrieval_score"]))
        prepared.append({"group": deepcopy(dict(group)), "candidates": candidates})
    elapsed = time.perf_counter() - started
    stats = {
        "semantic_group_count": len(prepared),
        "candidate_pool_limit": engine.settings.pool_limit,
        "ai_candidate_limit": engine.settings.candidate_limit,
        "average_candidate_count": sum(counts) / len(counts) if counts else 0.0,
        "minimum_candidate_count": min(counts) if counts else 0,
        "maximum_candidate_count": max(counts) if counts else 0,
        "zero_candidate_group_count": sum(1 for count in counts if count == 0),
        "average_pool_count": sum(pool_counts) / len(pool_counts) if pool_counts else 0.0,
        "top_score_min": min(top_scores) if top_scores else None,
        "top_score_median": sorted(top_scores)[len(top_scores) // 2] if top_scores else None,
        "top_score_max": max(top_scores) if top_scores else None,
        "elapsed_seconds": elapsed,
    }
    return prepared, stats


def _provider_usage(provider: object) -> tuple[object, ...]:
    return tuple(getattr(provider, "usage_records", ()))


def _chunks(items: Sequence[Any], size: int) -> list[Sequence[Any]]:
    return [items[index:index + size] for index in range(0, len(items), size)]


def _parse_judgments(
    output: Mapping[str, object],
    batch: Sequence[Mapping[str, object]],
) -> dict[str, dict[str, Any]]:
    raw_judgments = output.get("judgments")
    if not isinstance(raw_judgments, list):
        raise KongtongCoverageAIOutputError("AI返回字段“judgments”必须是列表。")
    expected = {str(item["group"]["group_id"]): item for item in batch}
    returned: list[str] = []
    parsed: dict[str, dict[str, Any]] = {}
    for index, raw in enumerate(raw_judgments, start=1):
        if not isinstance(raw, Mapping):
            raise KongtongCoverageAIOutputError(f"judgments第{index}项必须是对象。")
        group_id = str(raw.get("group_id") or "").strip()
        returned.append(group_id)
        if group_id not in expected:
            raise KongtongCoverageAIOutputError(f"AI返回未知group_id：{group_id or '空'}。")
        if group_id in parsed:
            raise KongtongCoverageAIOutputError(f"AI重复返回group_id：{group_id}。")
        coverage_status = str(raw.get("coverage_status") or "").strip()
        if coverage_status not in COVERAGE_ACTIONS:
            raise KongtongCoverageAIOutputError(f"{group_id}的coverage_status无效：{coverage_status or '空'}。")
        action = str(raw.get("suggested_action") or "").strip()
        if action != COVERAGE_ACTIONS[coverage_status]:
            raise KongtongCoverageAIOutputError(f"{group_id}的coverage_status与suggested_action不匹配。")
        ids = raw.get("matched_knowledge_ids")
        if not isinstance(ids, list) or len({str(value) for value in ids}) != len(ids):
            raise KongtongCoverageAIOutputError(f"{group_id}的matched_knowledge_ids无效。")
        candidate_by_id = {
            str(candidate["knowledge_id"]): candidate
            for candidate in expected[group_id]["candidates"]
        }
        unknown_ids = [value for value in ids if str(value) not in candidate_by_id]
        if unknown_ids:
            raise KongtongCoverageAIOutputError(f"{group_id}返回非候选knowledge_id：{unknown_ids}。")
        if coverage_status in {"完整覆盖", "部分覆盖"} and not ids:
            raise KongtongCoverageAIOutputError(f"{group_id}的覆盖结论必须提供匹配知识。")
        if coverage_status == "未覆盖" and ids:
            raise KongtongCoverageAIOutputError(f"{group_id}判为未覆盖时matched_knowledge_ids必须为空。")
        answer_summary = str(raw.get("answer_summary") or "").strip()
        covered_part = str(raw.get("covered_part") or "").strip()
        missing = str(raw.get("missing_part") or "").strip()
        if coverage_status in {"完整覆盖", "部分覆盖"} and (
            not answer_summary or not covered_part
        ):
            raise KongtongCoverageAIOutputError(
                f"{group_id}的覆盖结论必须包含答案摘要和已覆盖部分。"
            )
        if coverage_status == "完整覆盖" and missing:
            raise KongtongCoverageAIOutputError(f"{group_id}完整覆盖时missing_part必须为空。")
        if coverage_status == "部分覆盖" and not missing:
            raise KongtongCoverageAIOutputError(f"{group_id}部分覆盖时missing_part不能为空。")
        parsed[group_id] = {
            "coverage_status": coverage_status,
            "matched_knowledge_ids": [candidate_by_id[str(value)]["knowledge_id"] for value in ids],
            "answer_summary": answer_summary,
            "covered_part": covered_part,
            "missing_part": missing,
            "judgment_reason": _text(raw.get("judgment_reason"), "judgment_reason"),
            "suggested_action": action,
        }
    missing_groups = sorted(set(expected) - set(returned))
    if missing_groups:
        raise KongtongCoverageAIOutputError(f"AI遗漏group_id：{missing_groups[:20]}。")
    return parsed


def _judge_batch(
    provider: ScenicCoverageAIProvider,
    batch: Sequence[Mapping[str, object]],
    audit: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    audit["call_count"] += 1
    audit["batch_sizes"].append(len(batch))
    output = provider.judge_coverage(batch)
    for attempt in range(MAX_REPAIR_ATTEMPTS + 1):
        try:
            return _parse_judgments(output, batch)
        except KongtongCoverageAIOutputError as exc:
            if attempt >= MAX_REPAIR_ATTEMPTS:
                raise
            audit["call_count"] += 1
            audit["repair_call_count"] += 1
            audit["repair_batch_sizes"].append(len(batch))
            output = provider.repair_coverage(batch, output, str(exc))
    raise AssertionError("unreachable")


def build_kongtong_stage_a_review(
    normalized_input: Mapping[str, object],
    semantic_result: Mapping[str, object],
    provider: ScenicCoverageAIProvider,
    *,
    retriever: KongtongKnowledgeCandidateRetriever | None = None,
    batch_size: int = DEFAULT_COVERAGE_BATCH_SIZE,
) -> dict[str, Any]:
    """Build the complete auditable Stage A result with local recall and AI judgment."""

    if batch_size <= 0:
        raise KongtongCoverageInputError("覆盖判断批次大小必须大于0。")
    groups, knowledge = _validate_inputs(normalized_input, semantic_result)
    prepared, retrieval_stats = retrieve_kongtong_knowledge_candidates(
        groups, knowledge, retriever=retriever
    )
    usage_start = len(_provider_usage(provider))
    started = time.perf_counter()
    audit = {"call_count": 0, "repair_call_count": 0, "batch_sizes": [], "repair_batch_sizes": []}
    judgments: dict[str, dict[str, Any]] = {}
    for batch in _chunks(prepared, batch_size):
        judgments.update(_judge_batch(provider, batch, audit))

    items: list[dict[str, Any]] = []
    for entry in prepared:
        group = entry["group"]
        group_id = str(group["group_id"])
        judgment = judgments[group_id]
        candidate_by_id = {str(item["knowledge_id"]): item for item in entry["candidates"]}
        matched_questions = [
            candidate_by_id[str(knowledge_id)]["faq_question"]
            for knowledge_id in judgment["matched_knowledge_ids"]
        ]
        items.append(
            {
                "group_id": group_id,
                "category": group["category"],
                "standard_question": group["standard_question"],
                "source_orders": list(group["source_orders"]),
                "representative_questions": list(group["representative_questions"])[:5],
                "merged_question_count": group["merged_question_count"],
                "total_frequency": group["total_frequency"],
                "semantic_reason": group["merge_reason"],
                "retrieval_candidates": [
                    {
                        "knowledge_id": candidate["knowledge_id"],
                        "faq_question": candidate["faq_question"],
                        "retrieval_rank": candidate["retrieval_rank"],
                        "retrieval_score": candidate["retrieval_score"],
                        "matched_fields": candidate["matched_fields"],
                    }
                    for candidate in entry["candidates"]
                ],
                **judgment,
                "matched_questions": matched_questions,
                "status": "pending_review",
            }
        )

    statuses = Counter(item["coverage_status"] for item in items)
    usage = _provider_usage(provider)[usage_start:]
    result = {
        "schema_version": SCHEMA_VERSION,
        "customer_id": "kongtong",
        "report_type": "monthly",
        "period_key": normalized_input.get("period_key"),
        "stage": "knowledge_match_review",
        "items": items,
        "statistics": {
            **retrieval_stats,
            "coverage_counts": {status: statuses.get(status, 0) for status in COVERAGE_ACTIONS},
        },
        "source_lineage": {
            "unknown_source_sha256": _source_sha(normalized_input, "unknown_questions"),
            "knowledge_base_sha256": _source_sha(normalized_input, "knowledge_base"),
            "semantic_result_sha256": _sha256_json(semantic_result),
        },
        "validation": {"status": "valid", "warnings": [], "errors": []},
        "execution_audit": {
            **audit,
            "input_tokens": sum(value for value in (getattr(record, "input_tokens", None) for record in usage) if isinstance(value, int)),
            "output_tokens": sum(value for value in (getattr(record, "output_tokens", None) for record in usage) if isinstance(value, int)),
            "total_tokens": sum(value for value in (getattr(record, "total_tokens", None) for record in usage) if isinstance(value, int)),
            "cost": sum(float(value) for value in (getattr(record, "cost", None) for record in usage) if isinstance(value, (int, float))),
            "elapsed_seconds": time.perf_counter() - started,
        },
    }
    validate_kongtong_stage_a_review(result)
    return result


def validate_kongtong_stage_a_review(payload: Mapping[str, object]) -> None:
    if payload.get("schema_version") != SCHEMA_VERSION or payload.get("customer_id") != "kongtong" or payload.get("report_type") != "monthly":
        raise KongtongCoverageInputError("阶段A审核结果身份或版本无效。")
    items = payload.get("items")
    if not isinstance(items, list):
        raise KongtongCoverageInputError("阶段A审核结果缺少items。")
    group_ids: set[str] = set()
    for item in items:
        if not isinstance(item, Mapping):
            raise KongtongCoverageInputError("阶段A审核项必须是对象。")
        group_id = str(item.get("group_id") or "")
        if not group_id or group_id in group_ids:
            raise KongtongCoverageInputError("阶段A审核结果存在空或重复group_id。")
        group_ids.add(group_id)
        status = item.get("coverage_status")
        if status not in COVERAGE_ACTIONS or item.get("suggested_action") != COVERAGE_ACTIONS[status]:
            raise KongtongCoverageInputError(f"{group_id}的覆盖状态和建议处理方式不一致。")
        missing = str(item.get("missing_part") or "").strip()
        if status == "完整覆盖" and missing:
            raise KongtongCoverageInputError(f"{group_id}完整覆盖时仍缺失部分必须为空。")
        if status == "部分覆盖" and not missing:
            raise KongtongCoverageInputError(f"{group_id}部分覆盖时仍缺失部分不能为空。")
        if status == "未覆盖" and item.get("matched_knowledge_ids"):
            raise KongtongCoverageInputError(f"{group_id}未覆盖时不能包含匹配知识。")
        matched_ids = item.get("matched_knowledge_ids")
        matched_questions = item.get("matched_questions")
        if not isinstance(matched_ids, list) or len({str(value) for value in matched_ids}) != len(matched_ids):
            raise KongtongCoverageInputError(f"{group_id}的匹配知识ID无效。")
        if status in {"完整覆盖", "部分覆盖"} and not matched_ids:
            raise KongtongCoverageInputError(f"{group_id}的覆盖结论必须包含匹配知识。")
        if status in {"完整覆盖", "部分覆盖"} and (
            not str(item.get("answer_summary") or "").strip()
            or not str(item.get("covered_part") or "").strip()
        ):
            raise KongtongCoverageInputError(f"{group_id}缺少答案摘要或已覆盖部分。")
        if not isinstance(matched_questions, list) or len(matched_questions) != len(matched_ids):
            raise KongtongCoverageInputError(f"{group_id}的匹配知识问题与ID不一致。")
        candidates = item.get("retrieval_candidates")
        if not isinstance(candidates, list):
            raise KongtongCoverageInputError(f"{group_id}缺少召回候选。")
        candidate_ids = {str(candidate.get("knowledge_id")) for candidate in candidates if isinstance(candidate, Mapping)}
        if any(str(value) not in candidate_ids for value in matched_ids):
            raise KongtongCoverageInputError(f"{group_id}包含召回候选之外的知识ID。")
        ranks = [candidate.get("retrieval_rank") for candidate in candidates if isinstance(candidate, Mapping)]
        if ranks != list(range(1, len(candidates) + 1)):
            raise KongtongCoverageInputError(f"{group_id}的召回排名必须连续。")
        if not str(item.get("standard_question") or "").strip() or not str(item.get("category") or "").strip():
            raise KongtongCoverageInputError(f"{group_id}缺少分类或标准问题。")
        source_orders = item.get("source_orders")
        if not isinstance(source_orders, list) or not source_orders or len(set(source_orders)) != len(source_orders):
            raise KongtongCoverageInputError(f"{group_id}的source_orders无效。")
        if item.get("merged_question_count") != len(source_orders):
            raise KongtongCoverageInputError(f"{group_id}的合并问法数与来源不一致。")
        frequency = item.get("total_frequency")
        if isinstance(frequency, bool) or not isinstance(frequency, int) or frequency < 0:
            raise KongtongCoverageInputError(f"{group_id}的合并总频次无效。")
        representatives = item.get("representative_questions")
        if not isinstance(representatives, list) or not 1 <= len(representatives) <= 5:
            raise KongtongCoverageInputError(f"{group_id}代表性原始问题必须为1至5条。")


def immutable_review_source_sha256(payload: Mapping[str, object]) -> str:
    """Fingerprint fields a future human reviewer is not allowed to edit."""

    items = payload.get("items") if isinstance(payload.get("items"), list) else []
    immutable = [
        {
            "group_id": item.get("group_id"),
            "source_orders": item.get("source_orders"),
            "representative_questions": item.get("representative_questions"),
            "merged_question_count": item.get("merged_question_count"),
            "total_frequency": item.get("total_frequency"),
            "semantic_reason": item.get("semantic_reason"),
            "retrieval_candidates": item.get("retrieval_candidates"),
        }
        for item in items
        if isinstance(item, Mapping)
    ]
    return _sha256_json({"source_lineage": payload.get("source_lineage"), "items": immutable})


def export_kongtong_stage_a_review_excel(
    payload: Mapping[str, object], output_path: str | Path
) -> Path:
    """Write the fixed 13-column human-review workbook."""

    validate_kongtong_stage_a_review(payload)
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp.xlsx")
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "知识库匹配审核"
    sheet.append(EXCEL_HEADERS)
    for index, item in enumerate(payload["items"], start=1):
        sheet.append(
            [
                index,
                item["category"],
                item["standard_question"],
                "\n".join(item["representative_questions"][:5]),
                item["total_frequency"],
                item["merged_question_count"],
                item["coverage_status"],
                "\n".join(item["matched_questions"]),
                item["answer_summary"],
                item["covered_part"],
                item["missing_part"],
                item["judgment_reason"],
                item["suggested_action"],
            ]
        )
    header = sheet[1]
    fill = PatternFill("solid", fgColor="1F4E78")
    for cell in header:
        cell.font = Font(name="Arial", size=10, bold=True, color="FFFFFF")
        cell.fill = fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    widths = (8, 16, 28, 36, 12, 12, 18, 30, 34, 30, 30, 34, 24)
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            cell.font = Font(name="Arial", size=10)
            cell.alignment = Alignment(vertical="top", wrap_text=True)
        row[0].alignment = Alignment(horizontal="center", vertical="top")
        row[4].number_format = "#,##0"
        row[5].number_format = "#,##0"
        sheet.row_dimensions[row[0].row].height = 54
    sheet.auto_filter.ref = f"A1:M{sheet.max_row}"
    sheet.freeze_panes = "A2"
    sheet.row_dimensions[1].height = 30
    try:
        workbook.save(temporary)
        os.replace(temporary, path)
    finally:
        workbook.close()
        temporary.unlink(missing_ok=True)
    return path


__all__ = [
    "COVERAGE_ACTIONS",
    "DEFAULT_COVERAGE_BATCH_SIZE",
    "EXCEL_HEADERS",
    "KongtongCoverageAIOutputError",
    "KongtongCoverageError",
    "KongtongCoverageInputError",
    "REVIEW_EDITABLE_FIELDS",
    "SCHEMA_VERSION",
    "ScenicCoverageAIProvider",
    "build_kongtong_stage_a_review",
    "export_kongtong_stage_a_review_excel",
    "immutable_review_source_sha256",
    "retrieve_kongtong_knowledge_candidates",
    "validate_kongtong_stage_a_review",
]
