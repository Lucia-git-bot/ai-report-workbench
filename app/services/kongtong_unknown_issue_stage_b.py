"""Kongtong unknown-question Stage B final-gap pipeline and four-column export."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections import Counter
from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping, Sequence
from uuid import uuid4

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.services.knowledge_candidate_retriever import (
    KongtongKnowledgeCandidateRetriever,
    character_ngrams,
    normalize_text,
)
from app.services.kongtong_unknown_issue_coverage import validate_kongtong_stage_a_review
from app.services.kongtong_unknown_issue_stage_b_provider import ScenicStageBAIProvider


SCHEMA_VERSION = "1.0.0"
EXCEL_HEADERS = ("序号", "分类", "游客自然问法", "回复答案")
RECHECK_STATUSES = frozenset({"完整覆盖", "部分覆盖", "未覆盖", "不适合沉淀为FAQ"})
RETAINED_STATUSES = frozenset({"部分覆盖", "未覆盖"})
FAQ_SUITABILITY = frozenset({"适合沉淀", "不适合沉淀"})
MAX_REPAIR_ATTEMPTS = 2


class KongtongStageBError(Exception):
    pass


class KongtongStageBInputError(KongtongStageBError):
    pass


class KongtongStageBAIOutputError(KongtongStageBError):
    pass


def _json_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def sha256_json(value: object) -> str:
    return hashlib.sha256(_json_bytes(value)).hexdigest()


def _text(value: object, field: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise KongtongStageBAIOutputError(f"AI返回字段“{field}”不能为空。")
    return text


def _validate_knowledge(knowledge_base: Sequence[Mapping[str, object]]) -> list[dict[str, Any]]:
    if not knowledge_base:
        raise KongtongStageBInputError("阶段B必须重新读取完整景区知识库。")
    result: list[dict[str, Any]] = []
    ids: set[str] = set()
    for raw in knowledge_base:
        if not isinstance(raw, Mapping):
            raise KongtongStageBInputError("知识库条目必须是对象。")
        key = str(raw.get("knowledge_id") or "").strip()
        if not key or key in ids:
            raise KongtongStageBInputError("知识库存在空或重复knowledge_id。")
        if not str(raw.get("faq_question") or "").strip() or not str(raw.get("faq_answer") or "").strip():
            raise KongtongStageBInputError(f"knowledge_id={key}缺少问题或答案。")
        ids.add(key)
        result.append(deepcopy(dict(raw)))
    return result


def _parse_rechecks(
    output: Mapping[str, object], batch: Sequence[Mapping[str, object]]
) -> dict[str, dict[str, Any]]:
    rows = output.get("reviews")
    if not isinstance(rows, list):
        raise KongtongStageBAIOutputError("AI返回reviews必须是列表。")
    expected = {str(item["group_id"]): item for item in batch}
    parsed: dict[str, dict[str, Any]] = {}
    for raw in rows:
        if not isinstance(raw, Mapping):
            raise KongtongStageBAIOutputError("reviews项目必须是对象。")
        group_id = str(raw.get("group_id") or "").strip()
        if group_id not in expected:
            raise KongtongStageBAIOutputError(f"AI返回未知group_id：{group_id or '空'}。")
        if group_id in parsed:
            raise KongtongStageBAIOutputError(f"AI重复返回group_id：{group_id}。")
        status = str(raw.get("review_status") or "").strip()
        if status not in RECHECK_STATUSES:
            raise KongtongStageBAIOutputError(f"{group_id}的review_status无效。")
        matched = raw.get("matched_knowledge_ids")
        if not isinstance(matched, list) or len({str(v) for v in matched}) != len(matched):
            raise KongtongStageBAIOutputError(f"{group_id}的matched_knowledge_ids无效。")
        candidates = {str(v["knowledge_id"]): v["knowledge_id"] for v in expected[group_id]["candidates"]}
        if any(str(value) not in candidates for value in matched):
            raise KongtongStageBAIOutputError(f"{group_id}返回了候选之外的知识ID。")
        if status in {"完整覆盖", "部分覆盖"} and not matched:
            raise KongtongStageBAIOutputError(f"{group_id}的覆盖结论必须提供匹配知识ID。")
        if status == "未覆盖" and matched:
            raise KongtongStageBAIOutputError(f"{group_id}判为未覆盖时不能包含匹配知识ID。")
        suitability = str(raw.get("faq_suitability") or "").strip()
        if suitability not in FAQ_SUITABILITY:
            raise KongtongStageBAIOutputError(f"{group_id}的faq_suitability无效。")
        if status == "不适合沉淀为FAQ" and suitability != "不适合沉淀":
            raise KongtongStageBAIOutputError(f"{group_id}的结论与FAQ适用性冲突。")
        if status in RETAINED_STATUSES and suitability != "适合沉淀":
            raise KongtongStageBAIOutputError(f"{group_id}保留时必须适合沉淀。")
        gap = str(raw.get("gap_question") or "").strip()
        if status in RETAINED_STATUSES and not gap:
            raise KongtongStageBAIOutputError(f"{group_id}保留时gap_question不能为空。")
        if status not in RETAINED_STATUSES and gap:
            raise KongtongStageBAIOutputError(f"{group_id}被过滤时gap_question必须为空。")
        parsed[group_id] = {
            "review_status": status,
            "matched_knowledge_ids": [candidates[str(v)] for v in matched],
            "gap_question": gap,
            "faq_suitability": suitability,
            "review_reason": _text(raw.get("review_reason"), "review_reason"),
        }
    missing = sorted(set(expected) - set(parsed))
    if missing:
        raise KongtongStageBAIOutputError(f"AI遗漏group_id：{missing[:20]}。")
    return parsed


def _factual_tokens(text: str) -> set[str]:
    return set(re.findall(r"\d+(?:\.\d+)?%?|\d+月\d*日?|\d+元", text))


def _parse_merges(
    output: Mapping[str, object], retained: Sequence[Mapping[str, object]]
) -> list[dict[str, Any]]:
    groups = output.get("final_groups")
    if not isinstance(groups, list):
        raise KongtongStageBAIOutputError("AI返回final_groups必须是列表。")
    expected = {str(item["group_id"]): item for item in retained}
    assigned: set[str] = set()
    parsed: list[dict[str, Any]] = []
    for raw in groups:
        if not isinstance(raw, Mapping):
            raise KongtongStageBAIOutputError("final_groups项目必须是对象。")
        ids = raw.get("source_stage_a_group_ids")
        if not isinstance(ids, list) or not ids:
            raise KongtongStageBAIOutputError("final group缺少来源group_id。")
        normalized = [str(value) for value in ids]
        if len(set(normalized)) != len(normalized):
            raise KongtongStageBAIOutputError("final group内来源group_id重复。")
        unknown = set(normalized) - set(expected)
        duplicate = set(normalized) & assigned
        if unknown or duplicate:
            raise KongtongStageBAIOutputError(f"final group包含未知或重复归属group_id：{sorted(unknown | duplicate)}。")
        category = _text(raw.get("category"), "category")
        if re.fullmatch(r"(?:门票|交通|游玩|服务|其他)(?:类?问题|类)?", category):
            raise KongtongStageBAIOutputError("最终分类过于宽泛。")
        natural = _text(raw.get("natural_question"), "natural_question")
        if any(token in natural for token in ("缺少知识", "需补充", "知识缺口")):
            raise KongtongStageBAIOutputError("游客自然问法包含内部分析术语。")
        source_text = " ".join(str(expected[group_id].get("gap_question") or "") for group_id in normalized)
        if _factual_tokens(natural) - _factual_tokens(source_text):
            raise KongtongStageBAIOutputError("游客自然问法引入了来源中不存在的数字事实。")
        assigned.update(normalized)
        parsed.append(
            {
                "source_stage_a_group_ids": normalized,
                "category": category,
                "natural_question": natural,
                "merge_reason": _text(raw.get("merge_reason"), "merge_reason"),
            }
        )
    missing = sorted(set(expected) - assigned)
    if missing:
        raise KongtongStageBAIOutputError(f"最终归并遗漏group_id：{missing[:20]}。")
    return parsed


def _with_repair(call, repair, parser, items, audit):
    audit["call_count"] += 1
    output = call(items)
    for attempt in range(MAX_REPAIR_ATTEMPTS + 1):
        try:
            return parser(output, items)
        except KongtongStageBAIOutputError as exc:
            if attempt >= MAX_REPAIR_ATTEMPTS:
                raise
            audit["call_count"] += 1
            audit["repair_call_count"] += 1
            output = repair(items, output, str(exc))
    raise AssertionError("unreachable")


def build_kongtong_unknown_issue_final(
    stage_a: Mapping[str, object],
    knowledge_base: Sequence[Mapping[str, object]],
    provider: ScenicStageBAIProvider,
    *,
    display_name: str = "崆峒胜境",
    stage_a_status: str = "confirmed",
    stage_a_result_sha256: str | None = None,
    stage_b_knowledge_sha256: str | None = None,
    retriever: KongtongKnowledgeCandidateRetriever | None = None,
) -> dict[str, Any]:
    """Recheck Stage A candidates and build a traceable Stage B final result."""

    if stage_a_status != "confirmed":
        raise KongtongStageBInputError("生产阶段B只接受已确认的阶段A结果。")
    validate_kongtong_stage_a_review(stage_a)
    if not display_name.strip():
        raise KongtongStageBInputError("客户显示名称不能为空。")
    knowledge = _validate_knowledge(knowledge_base)
    engine = retriever or KongtongKnowledgeCandidateRetriever()
    stage_a_items = [deepcopy(dict(item)) for item in stage_a["items"]]
    candidates = [item for item in stage_a_items if item["coverage_status"] in RETAINED_STATUSES]
    initially_filtered = [item for item in stage_a_items if item["coverage_status"] not in RETAINED_STATUSES]
    prepared: list[dict[str, Any]] = []
    for item in candidates:
        query = dict(item)
        if item["coverage_status"] == "部分覆盖":
            query["standard_question"] = item["missing_part"]
        retrieval = engine.retrieve(query, knowledge)
        prepared.append(
            {
                "group_id": item["group_id"],
                "stage_a_coverage_status": item["coverage_status"],
                "standard_question": query["standard_question"],
                "source_standard_question": item["standard_question"],
                "missing_part": item.get("missing_part", ""),
                "representative_questions": item["representative_questions"],
                "candidates": [dict(value) for value in retrieval.candidates],
            }
        )
    started = time.perf_counter()
    audit = {"call_count": 0, "repair_call_count": 0}
    rechecks = _with_repair(
        provider.recheck_candidates, provider.repair_recheck, _parse_rechecks, prepared, audit
    ) if prepared else {}
    by_id = {str(item["group_id"]): item for item in candidates}
    retained: list[dict[str, Any]] = []
    filtered: list[dict[str, Any]] = [
        {
            "group_id": item["group_id"],
            "filter_stage": "stage_a",
            "reason": item["judgment_reason"],
            "final_disposition": item["coverage_status"],
        }
        for item in initially_filtered
    ]
    for group_id, review in rechecks.items():
        source = by_id[group_id]
        if review["review_status"] not in RETAINED_STATUSES:
            filtered.append(
                {"group_id": group_id, "filter_stage": "stage_b_recheck", "reason": review["review_reason"], "final_disposition": review["review_status"]}
            )
            continue
        # For a partial Stage A item, Stage B can only operate on the missing knowledge.
        gap = review["gap_question"]
        retained.append(
            {
                "group_id": group_id,
                "gap_question": gap,
                "standard_question": source["standard_question"],
                "representative_text": " ".join(source["representative_questions"]),
                "source_orders": list(source["source_orders"]),
                "total_frequency": source["total_frequency"],
                "source_missing_part": source.get("missing_part", ""),
                "review": review,
            }
        )
    # The merge pass receives only the remaining knowledge gaps.  Original full
    # questions stay in Python lineage and cannot leak covered parts back into output.
    merge_inputs = [
        {
            "group_id": item["group_id"],
            "gap_question": item["gap_question"],
            "total_frequency": item["total_frequency"],
        }
        for item in retained
    ]
    merges = _with_repair(
        provider.merge_final_gaps, provider.repair_merge, _parse_merges, merge_inputs, audit
    ) if merge_inputs else []
    retained_by_id = {item["group_id"]: item for item in retained}
    final_items: list[dict[str, Any]] = []
    for merged in merges:
        sources = [retained_by_id[group_id] for group_id in merged["source_stage_a_group_ids"]]
        source_orders = sorted({order for source in sources for order in source["source_orders"]})
        matched_ids: list[Any] = []
        for source in sources:
            for value in source["review"]["matched_knowledge_ids"]:
                if str(value) not in {str(existing) for existing in matched_ids}:
                    matched_ids.append(value)
        final_items.append(
            {
                "item_id": "",
                "category": merged["category"],
                "natural_question": merged["natural_question"],
                "source_stage_a_group_ids": merged["source_stage_a_group_ids"],
                "source_orders": source_orders,
                "source_standard_questions": [source["standard_question"] for source in sources],
                "source_missing_parts": [source["source_missing_part"] for source in sources if source["source_missing_part"]],
                "source_frequencies": {source["group_id"]: source["total_frequency"] for source in sources},
                "total_frequency": sum(source["total_frequency"] for source in sources),
                "stage_b_review": {
                    "knowledge_rechecked": True,
                    "matched_knowledge_ids": matched_ids,
                    "review_reason": "；".join(source["review"]["review_reason"] for source in sources),
                    "faq_suitability": "适合沉淀",
                    "merge_reason": merged["merge_reason"],
                },
                "reply_answer": None,
            }
        )
    final_items.sort(key=lambda item: (-item["total_frequency"], min(item["source_orders"])))
    for index, item in enumerate(final_items, start=1):
        item["item_id"] = f"final-{index:04d}"
    lineage = stage_a.get("source_lineage") or {}
    stage_a_kb_sha = str(lineage.get("knowledge_base_sha256") or "")
    current_kb_sha = stage_b_knowledge_sha256 or sha256_json(knowledge)
    result = {
        "schema_version": SCHEMA_VERSION,
        "customer_id": "kongtong",
        "display_name": display_name.strip(),
        "report_type": "monthly",
        "period_key": stage_a.get("period_key"),
        "stage": "final_uncovered_questions",
        "status": "draft",
        "items": final_items,
        "filtered_items": filtered,
        "statistics": {
            "stage_a_item_count": len(stage_a_items),
            "candidate_count": len(candidates),
            "final_item_count": len(final_items),
            "filtered_count": len(filtered),
            "filtered_by_disposition": dict(Counter(item["final_disposition"] for item in filtered)),
        },
        "source_lineage": {
            "stage_a_result_sha256": stage_a_result_sha256 or sha256_json(stage_a),
            "stage_a_knowledge_sha256": stage_a_kb_sha,
            "stage_b_knowledge_sha256": current_kb_sha,
            "knowledge_version_changed": stage_a_kb_sha != current_kb_sha,
        },
        "validation": {"status": "valid", "warnings": [], "errors": []},
        "execution_audit": {**audit, "elapsed_seconds": time.perf_counter() - started},
    }
    validate_kongtong_unknown_issue_final(result)
    return result


def build_kongtong_unknown_issue_final_from_store(
    store: object,
    customer_id: str,
    period_key: str,
    knowledge_base: Sequence[Mapping[str, object]],
    provider: ScenicStageBAIProvider,
    *,
    display_name: str = "崆峒胜境",
    stage_b_knowledge_sha256: str | None = None,
    retriever: KongtongKnowledgeCandidateRetriever | None = None,
) -> dict[str, Any]:
    """Production entry: it always asks the cycle store for confirmed Stage A."""

    if str(customer_id).strip().lower() != "kongtong":
        raise KongtongStageBInputError("阶段B当前仅支持kongtong。")
    record = store.load_unknown_issue_stage_a(customer_id, period_key, require_confirmed=True)
    return build_kongtong_unknown_issue_final(
        record.data,
        knowledge_base,
        provider,
        display_name=display_name,
        stage_a_status=record.status,
        stage_a_result_sha256=str(record.metadata.get("resultSha256") or ""),
        stage_b_knowledge_sha256=stage_b_knowledge_sha256,
        retriever=retriever,
    )


def validate_kongtong_unknown_issue_final(payload: Mapping[str, object]) -> None:
    if payload.get("schema_version") != SCHEMA_VERSION or payload.get("customer_id") != "kongtong" or payload.get("report_type") != "monthly":
        raise KongtongStageBInputError("阶段B结果身份或schema无效。")
    if payload.get("status") not in {"draft", "confirmed"}:
        raise KongtongStageBInputError("阶段B状态无效。")
    if not str(payload.get("display_name") or "").strip() or re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", str(payload.get("period_key") or "")) is None:
        raise KongtongStageBInputError("阶段B客户显示名称或月份无效。")
    items = payload.get("items")
    filtered = payload.get("filtered_items")
    if not isinstance(items, list) or not isinstance(filtered, list):
        raise KongtongStageBInputError("阶段B结果缺少items或filtered_items。")
    assigned: set[str] = set()
    item_ids: set[str] = set()
    source_orders: set[Any] = set()
    for item in items:
        if not isinstance(item, Mapping) or not str(item.get("category") or "").strip() or not str(item.get("natural_question") or "").strip():
            raise KongtongStageBInputError("最终问题缺少分类或游客自然问法。")
        item_id = str(item.get("item_id") or "")
        if not item_id or item_id in item_ids:
            raise KongtongStageBInputError("最终问题item_id为空或重复。")
        item_ids.add(item_id)
        if item.get("reply_answer") is not None:
            raise KongtongStageBInputError("回复答案必须为真正空值。")
        ids = item.get("source_stage_a_group_ids")
        orders = item.get("source_orders")
        if not isinstance(ids, list) or not ids or set(map(str, ids)) & assigned:
            raise KongtongStageBInputError("最终问题来源group_id为空或重复归属。")
        if not isinstance(orders, list) or not orders or set(orders) & source_orders:
            raise KongtongStageBInputError("最终问题source_order为空或重复归属。")
        assigned.update(map(str, ids))
        source_orders.update(orders)
        if isinstance(item.get("total_frequency"), bool) or not isinstance(item.get("total_frequency"), int):
            raise KongtongStageBInputError("最终问题频次无效。")
        source_frequencies = item.get("source_frequencies")
        if (
            not isinstance(source_frequencies, Mapping)
            or set(map(str, ids)) != set(map(str, source_frequencies))
            or any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in source_frequencies.values())
            or sum(source_frequencies.values()) != item.get("total_frequency")
        ):
            raise KongtongStageBInputError("最终问题频次无法从阶段A来源完整复算。")
    filtered_ids: set[str] = set()
    for item in filtered:
        if not isinstance(item, Mapping) or not str(item.get("group_id") or "").strip():
            raise KongtongStageBInputError("过滤审计项无效。")
        group_id = str(item["group_id"])
        if group_id in assigned or group_id in filtered_ids:
            raise KongtongStageBInputError("阶段A group_id存在重复去向。")
        filtered_ids.add(group_id)
    statistics = payload.get("statistics")
    stage_b_filtered = sum(1 for item in filtered if item.get("filter_stage") == "stage_b_recheck")
    if (
        not isinstance(statistics, Mapping)
        or statistics.get("stage_a_item_count") != len(assigned | filtered_ids)
        or statistics.get("candidate_count") != len(assigned) + stage_b_filtered
        or statistics.get("final_item_count") != len(items)
        or statistics.get("filtered_count") != len(filtered)
    ):
        raise KongtongStageBInputError("阶段B去向完整性统计与实际结果不一致。")
    lineage = payload.get("source_lineage")
    if not isinstance(lineage, Mapping):
        raise KongtongStageBInputError("阶段B缺少来源追溯。")
    for key in ("stage_a_result_sha256", "stage_a_knowledge_sha256", "stage_b_knowledge_sha256"):
        if re.fullmatch(r"[0-9a-f]{64}", str(lineage.get(key) or "")) is None:
            raise KongtongStageBInputError(f"阶段B来源{key}无效。")
    if not isinstance(lineage.get("knowledge_version_changed"), bool):
        raise KongtongStageBInputError("knowledge_version_changed必须为布尔值。")


def export_kongtong_unknown_issue_final_excel(payload: Mapping[str, object], output_directory: str | Path) -> Path:
    validate_kongtong_unknown_issue_final(payload)
    year, month = (int(part) for part in str(payload["period_key"]).split("-"))
    filename = f"{payload['display_name']}_知识库未覆盖问题_{year}年{month}月.xlsx"
    directory = Path(output_directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / filename
    temporary = directory / f".{filename}.{uuid4().hex}.tmp.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "知识库未覆盖问题"
    sheet.append(EXCEL_HEADERS)
    for index, item in enumerate(payload["items"], start=1):
        sheet.append([index, item["category"], item["natural_question"], None])
    header_fill = PatternFill("solid", fgColor="5B9BD5")
    stripe_fill = PatternFill("solid", fgColor="DDEBF7")
    for cell in sheet[1]:
        cell.fill = header_fill
        cell.font = Font(name="Arial", size=10, bold=True, color="FFFFFF")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for row_index, row in enumerate(sheet.iter_rows(min_row=2), start=2):
        for cell in row:
            cell.font = Font(name="Arial", size=10)
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            if row_index % 2 == 0:
                cell.fill = stripe_fill
        row[0].alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        sheet.row_dimensions[row_index].height = 42
    for index, width in enumerate((9, 30, 72, 28), start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.row_dimensions[1].height = 28
    sheet.auto_filter.ref = f"A1:D{sheet.max_row}"
    sheet.freeze_panes = "A2"
    try:
        workbook.save(temporary)
        os.replace(temporary, path)
    finally:
        workbook.close()
        temporary.unlink(missing_ok=True)
    # Re-open to make the hard blank-cell guarantee executable rather than cosmetic.
    check = load_workbook(path, data_only=False)
    try:
        sheet = check["知识库未覆盖问题"]
        if any(sheet.cell(row=row, column=4).value is not None for row in range(2, sheet.max_row + 1)):
            path.unlink(missing_ok=True)
            raise KongtongStageBInputError("回复答案列不是空单元格。")
    finally:
        check.close()
    return path


def load_historical_reference(path: str | Path) -> list[dict[str, str]]:
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        if workbook.sheetnames != ["知识库未覆盖问题"]:
            raise KongtongStageBInputError("历史参考文件工作表结构无效。")
        sheet = workbook["知识库未覆盖问题"]
        if tuple(cell.value for cell in next(sheet.iter_rows(min_row=1, max_row=1))) != EXCEL_HEADERS:
            raise KongtongStageBInputError("历史参考文件列结构无效。")
        return [
            {"category": str(row[1].value or "").strip(), "natural_question": str(row[2].value or "").strip()}
            for row in sheet.iter_rows(min_row=2)
            if row[1].value or row[2].value
        ]
    finally:
        workbook.close()


def compare_with_historical_reference(payload: Mapping[str, object], reference_path: str | Path) -> dict[str, Any]:
    """Post-generation regression aid. Reference rows are never returned to an AI provider."""
    validate_kongtong_unknown_issue_final(payload)
    historical = load_historical_reference(reference_path)
    automatic = [{"category": item["category"], "natural_question": item["natural_question"]} for item in payload["items"]]
    def tokens(value: Mapping[str, str]) -> set[str]:
        text = normalize_text(value["category"] + value["natural_question"])
        return set(character_ngrams(text)) | set(re.findall(r"[a-z]+|\d+", text))
    pairs: list[dict[str, Any]] = []
    relations: list[tuple[int, int, float]] = []
    used_auto: set[int] = set()
    used_history: set[int] = set()
    for hi, history in enumerate(historical):
        best: tuple[float, int] | None = None
        for ai, auto in enumerate(automatic):
            overlap = tokens(history) & tokens(auto)
            union = tokens(history) | tokens(auto)
            score = len(overlap) / len(union) if union else 0.0
            if score >= 0.18:
                relations.append((hi, ai, score))
            if best is None or score > best[0]:
                best = (score, ai)
        if best and best[0] >= 0.18:
            used_history.add(hi); used_auto.add(best[1])
            auto = automatic[best[1]]
            exact = normalize_text(history["category"] + history["natural_question"]) == normalize_text(auto["category"] + auto["natural_question"])
            pairs.append({"historical": history, "automatic": auto, "match_type": "exact" if exact else "semantic", "similarity": round(best[0], 4), "reason": "分类和问法存在可解释的语义词重合，供人工复核。"})
    by_auto = Counter(ai for _, ai, _ in relations)
    by_history = Counter(hi for hi, _, _ in relations)
    return {
        "semantic_match": pairs,
        "historical_only": [{**row, "reason": "未找到达到阈值的自动结果，需检查是否遗漏或已被知识库覆盖。"} for index, row in enumerate(historical) if index not in used_history],
        "automatic_only": [{**row, "reason": "历史基线没有近似项，需人工判断是否为合理新增。"} for index, row in enumerate(automatic) if index not in used_auto],
        "merged": [{"automatic_question": automatic[index]["natural_question"], "historical_match_count": count, "reason": "多个历史项指向同一自动问法，可能发生归并。"} for index, count in by_auto.items() if count > 1],
        "split": [{"historical_question": historical[index]["natural_question"], "automatic_match_count": count, "reason": "一个历史项对应多个自动问法，可能发生拆分。"} for index, count in by_history.items() if count > 1],
        "note": "该结果仅用于回归提示，不将历史15条作为推理输入或正确答案。",
    }


__all__ = [
    "EXCEL_HEADERS", "KongtongStageBAIOutputError", "KongtongStageBError", "KongtongStageBInputError",
    "SCHEMA_VERSION", "build_kongtong_unknown_issue_final", "build_kongtong_unknown_issue_final_from_store", "compare_with_historical_reference",
    "export_kongtong_unknown_issue_final_excel", "load_historical_reference", "sha256_json",
    "validate_kongtong_unknown_issue_final",
]
