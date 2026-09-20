"""Two-pass scenic semantic processing for Kongtong unknown questions.

The input is the deterministic Stage A payload.  AI performs only semantic
normalization and grouping; Python owns source-order integrity and every count.
"""

from __future__ import annotations

import logging
import math
import re
import time
from collections import Counter, OrderedDict
from dataclasses import dataclass
from typing import Any, Mapping, Protocol, Sequence


SCHEMA_VERSION = "1.0.0"
DEFAULT_FIRST_PASS_BATCH_SIZE = 60
DEFAULT_SECOND_PASS_BATCH_SIZE = 80
MAX_REPAIR_ATTEMPTS = 2
DELETED_REASON_CODES = frozenset(
    {
        "GREETING",
        "NO_CLEAR_INTENT",
        "ASR_NOISE",
        "OFF_TOPIC",
        "EMOTIONAL_ONLY",
        "ROBOT_COMMENT",
        "OTHER_INVALID",
    }
)
logger = logging.getLogger(__name__)


class KongtongSemanticProcessingError(Exception):
    """Base error for scenic semantic processing."""


class KongtongSemanticInputError(KongtongSemanticProcessingError):
    """The deterministic Stage A payload is invalid."""


class KongtongSemanticAIOutputError(KongtongSemanticProcessingError):
    """AI output cannot be safely mapped back to all source questions."""

    def __init__(self, message: str, *, repairable: bool = True):
        self.repairable = repairable
        super().__init__(message)


class ScenicSemanticAIProvider(Protocol):
    def normalize_questions(self, items: Sequence[Mapping[str, object]]) -> dict: ...

    def repair_normalization(
        self,
        items: Sequence[Mapping[str, object]],
        previous_output: Mapping[str, object],
        validation_error: str,
    ) -> dict: ...

    def merge_questions(self, items: Sequence[Mapping[str, object]]) -> dict: ...

    def repair_merge(
        self,
        items: Sequence[Mapping[str, object]],
        previous_output: Mapping[str, object],
        validation_error: str,
    ) -> dict: ...


@dataclass(frozen=True)
class _SourceQuestion:
    source_order: int
    question_text: str
    effective_frequency: int


@dataclass(frozen=True)
class _PreliminaryItem:
    source_order: int
    is_valid: bool
    extracted_question: str
    preliminary_standard_question: str
    preliminary_category: str
    reason_code: str
    reason: str


@dataclass(frozen=True)
class _MergeGroup:
    source_orders: tuple[int, ...]
    standard_question: str
    category: str
    merge_reason: str


def _nonempty_text(value: object, label: str) -> str:
    text = "" if value is None else str(value).strip()
    if not text:
        raise KongtongSemanticAIOutputError(f"AI返回字段“{label}”不能为空。")
    return text


def _integer(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise KongtongSemanticAIOutputError(f"AI返回字段“{label}”必须是整数。")
    return value


def _required_list(payload: Mapping[str, object], key: str) -> list[object]:
    value = payload.get(key)
    if not isinstance(value, list):
        raise KongtongSemanticAIOutputError(f"AI返回字段“{key}”必须是列表。")
    return value


def _source_questions(payload: Mapping[str, object]) -> tuple[_SourceQuestion, ...]:
    if payload.get("customer_id") != "kongtong" or payload.get("report_type") != "monthly":
        raise KongtongSemanticInputError("仅支持kongtong/monthly的阶段A输入。")
    rows = payload.get("unknown_questions")
    if not isinstance(rows, list) or not rows:
        raise KongtongSemanticInputError("阶段A输入缺少unknown_questions。")
    parsed: list[_SourceQuestion] = []
    seen: set[int] = set()
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, Mapping):
            raise KongtongSemanticInputError(f"unknown_questions第{index}项必须是对象。")
        source_order = row.get("source_order")
        frequency = row.get("effective_frequency")
        if isinstance(source_order, bool) or not isinstance(source_order, int):
            raise KongtongSemanticInputError(
                f"unknown_questions第{index}项source_order必须是整数。"
            )
        if source_order in seen:
            raise KongtongSemanticInputError(f"阶段A输入存在重复source_order：{source_order}。")
        if (
            isinstance(frequency, bool)
            or not isinstance(frequency, int)
            or frequency < 0
        ):
            raise KongtongSemanticInputError(
                f"source_order={source_order}的effective_frequency必须是非负整数。"
            )
        question = str(row.get("question_text") or "").strip()
        if not question:
            raise KongtongSemanticInputError(
                f"source_order={source_order}的question_text不能为空。"
            )
        seen.add(source_order)
        parsed.append(_SourceQuestion(source_order, question, frequency))
    return tuple(parsed)


def _integrity_message(expected: set[int], returned: Sequence[int], stage: str) -> str | None:
    counts = Counter(returned)
    returned_set = set(counts)
    missing = sorted(expected - returned_set)
    duplicate = sorted(order for order, count in counts.items() if count != 1 and order in expected)
    unknown = sorted(returned_set - expected)
    if not (missing or duplicate or unknown):
        return None
    details: list[str] = []
    if missing:
        details.append(f"遗漏source_order={missing[:20]}")
    if duplicate:
        details.append(f"重复source_order={duplicate[:20]}")
    if unknown:
        details.append(f"未知source_order={unknown[:20]}")
    return f"{stage}完整性校验失败：" + "；".join(details) + "。"


def _parse_preliminary(
    payload: Mapping[str, object], expected_orders: set[int]
) -> tuple[_PreliminaryItem, ...]:
    parsed: list[_PreliminaryItem] = []
    returned: list[int] = []
    for index, raw in enumerate(_required_list(payload, "items"), start=1):
        if not isinstance(raw, Mapping):
            raise KongtongSemanticAIOutputError(f"AI返回items第{index}项必须是对象。")
        source_order = _integer(raw.get("source_order"), f"items[{index}].source_order")
        returned.append(source_order)
        is_valid = raw.get("is_valid")
        if not isinstance(is_valid, bool):
            raise KongtongSemanticAIOutputError(
                f"AI返回items[{index}].is_valid必须是布尔值。"
            )
        reason = _nonempty_text(raw.get("reason"), f"items[{index}].reason")
        if is_valid:
            parsed.append(
                _PreliminaryItem(
                    source_order=source_order,
                    is_valid=True,
                    extracted_question=_nonempty_text(
                        raw.get("extracted_question"),
                        f"items[{index}].extracted_question",
                    ),
                    preliminary_standard_question=_nonempty_text(
                        raw.get("preliminary_standard_question"),
                        f"items[{index}].preliminary_standard_question",
                    ),
                    preliminary_category=_nonempty_text(
                        raw.get("preliminary_category"),
                        f"items[{index}].preliminary_category",
                    ),
                    reason_code="",
                    reason=reason,
                )
            )
        else:
            reason_code = str(raw.get("reason_code") or "").strip().upper()
            if reason_code not in DELETED_REASON_CODES:
                raise KongtongSemanticAIOutputError(
                    f"AI返回items[{index}].reason_code无效：{reason_code or '空'}。"
                )
            parsed.append(
                _PreliminaryItem(
                    source_order=source_order,
                    is_valid=False,
                    extracted_question="",
                    preliminary_standard_question="",
                    preliminary_category="",
                    reason_code=reason_code,
                    reason=reason,
                )
            )
    integrity = _integrity_message(expected_orders, returned, "第一遍")
    if integrity:
        unknown = set(returned) - expected_orders
        raise KongtongSemanticAIOutputError(integrity, repairable=not bool(unknown))
    return tuple(parsed)


def _parse_merge_groups(
    payload: Mapping[str, object], expected_orders: set[int]
) -> tuple[_MergeGroup, ...]:
    parsed: list[_MergeGroup] = []
    returned: list[int] = []
    for index, raw in enumerate(_required_list(payload, "groups"), start=1):
        if not isinstance(raw, Mapping):
            raise KongtongSemanticAIOutputError(f"AI返回groups第{index}项必须是对象。")
        source_orders = tuple(
            _integer(value, f"groups[{index}].source_orders")
            for value in _required_list(raw, "source_orders")
        )
        if not source_orders:
            raise KongtongSemanticAIOutputError(
                f"AI返回groups第{index}项source_orders不能为空。"
            )
        returned.extend(source_orders)
        parsed.append(
            _MergeGroup(
                source_orders=source_orders,
                standard_question=_nonempty_text(
                    raw.get("standard_question"), f"groups[{index}].standard_question"
                ),
                category=_nonempty_text(raw.get("category"), f"groups[{index}].category"),
                merge_reason=_nonempty_text(
                    raw.get("merge_reason"), f"groups[{index}].merge_reason"
                ),
            )
        )
    integrity = _integrity_message(expected_orders, returned, "第二遍")
    if integrity:
        unknown = set(returned) - expected_orders
        raise KongtongSemanticAIOutputError(integrity, repairable=not bool(unknown))
    return tuple(parsed)


def _chunks(items: Sequence[Any], size: int) -> list[Sequence[Any]]:
    return [items[index : index + size] for index in range(0, len(items), size)]


def _normalized_semantic_text(value: str) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", value.casefold())


def _features(value: str) -> set[str]:
    normalized = _normalized_semantic_text(value)
    result = {f"u:{character}" for character in normalized}
    for width in (2, 3):
        result.update(
            f"{width}:{normalized[index:index + width]}"
            for index in range(max(0, len(normalized) - width + 1))
        )
    return result


def _similarity(left: _PreliminaryItem, right: _PreliminaryItem) -> float:
    left_text = _normalized_semantic_text(left.preliminary_standard_question)
    right_text = _normalized_semantic_text(right.preliminary_standard_question)
    if left_text and left_text == right_text:
        return 2.0
    left_features = _features(left.preliminary_standard_question)
    right_features = _features(right.preliminary_standard_question)
    union = left_features | right_features
    score = len(left_features & right_features) / len(union) if union else 0.0
    if left.preliminary_category == right.preliminary_category:
        score += 0.15
    return score


def _build_global_merge_batches(
    items: Sequence[_PreliminaryItem], max_batch_size: int
) -> list[list[_PreliminaryItem]]:
    """Globally regroup first-pass output so raw input batch boundaries disappear."""

    exact_atoms: OrderedDict[str, list[_PreliminaryItem]] = OrderedDict()
    for item in sorted(items, key=lambda value: value.source_order):
        key = _normalized_semantic_text(item.preliminary_standard_question)
        exact_atoms.setdefault(key, []).append(item)
    atoms = list(exact_atoms.values())
    oversized = [atom for atom in atoms if len(atom) > max_batch_size]
    if oversized:
        raise KongtongSemanticProcessingError(
            "同一初步标准问法的候选数量超过第二遍批次上限，不能安全拆分。"
        )

    unassigned = set(range(len(atoms)))
    batches: list[list[_PreliminaryItem]] = []
    while unassigned:
        seed_index = min(unassigned, key=lambda index: atoms[index][0].source_order)
        unassigned.remove(seed_index)
        selected = [seed_index]
        used = len(atoms[seed_index])
        candidates = sorted(
            unassigned,
            key=lambda index: (
                -max(
                    _similarity(left, right)
                    for left in atoms[seed_index]
                    for right in atoms[index]
                ),
                atoms[index][0].source_order,
            ),
        )
        for index in candidates:
            atom_size = len(atoms[index])
            if used + atom_size > max_batch_size:
                continue
            selected.append(index)
            unassigned.remove(index)
            used += atom_size
        batch = [item for index in selected for item in atoms[index]]
        batches.append(sorted(batch, key=lambda value: value.source_order))
    return batches


def _normalization_payload(batch: Sequence[_SourceQuestion]) -> list[dict[str, object]]:
    return [
        {"source_order": item.source_order, "question_text": item.question_text}
        for item in batch
    ]


def _merge_payload(batch: Sequence[_PreliminaryItem]) -> list[dict[str, object]]:
    return [
        {
            "source_order": item.source_order,
            "extracted_question": item.extracted_question,
            "preliminary_standard_question": item.preliminary_standard_question,
            "preliminary_category": item.preliminary_category,
        }
        for item in batch
    ]


def _normalize_batch_with_repair(
    provider: ScenicSemanticAIProvider,
    batch: Sequence[_SourceQuestion],
    audit: dict[str, Any],
) -> tuple[_PreliminaryItem, ...]:
    items = _normalization_payload(batch)
    expected = {item.source_order for item in batch}
    audit["batch_sizes"].append(len(items))
    audit["call_count"] += 1
    output = provider.normalize_questions(items)
    for attempt in range(MAX_REPAIR_ATTEMPTS + 1):
        try:
            return _parse_preliminary(output, expected)
        except KongtongSemanticAIOutputError as exc:
            if not exc.repairable or attempt >= MAX_REPAIR_ATTEMPTS:
                raise
            audit["repair_call_count"] += 1
            audit["call_count"] += 1
            audit["repair_batch_sizes"].append(len(items))
            output = provider.repair_normalization(items, output, str(exc))
    raise AssertionError("unreachable")


def _merge_batch_with_repair(
    provider: ScenicSemanticAIProvider,
    batch: Sequence[_PreliminaryItem],
    audit: dict[str, Any],
) -> tuple[_MergeGroup, ...]:
    items = _merge_payload(batch)
    expected = {item.source_order for item in batch}
    audit["batch_sizes"].append(len(items))
    audit["call_count"] += 1
    output = provider.merge_questions(items)
    for attempt in range(MAX_REPAIR_ATTEMPTS + 1):
        try:
            return _parse_merge_groups(output, expected)
        except KongtongSemanticAIOutputError as exc:
            if not exc.repairable or attempt >= MAX_REPAIR_ATTEMPTS:
                raise
            audit["repair_call_count"] += 1
            audit["call_count"] += 1
            audit["repair_batch_sizes"].append(len(items))
            output = provider.repair_merge(items, output, str(exc))
    raise AssertionError("unreachable")


def _usage_records(provider: object) -> tuple[object, ...]:
    try:
        records = getattr(provider, "usage_records")
    except (AttributeError, TypeError):
        return ()
    return tuple(records)


def _usage_summary(records: Sequence[object], audit: Mapping[str, Any]) -> dict[str, Any]:
    def sum_optional(field: str) -> int | None:
        values = [getattr(record, field, None) for record in records]
        numeric = [value for value in values if isinstance(value, int) and not isinstance(value, bool)]
        return sum(numeric) if numeric else None

    costs = [getattr(record, "cost", None) for record in records]
    numeric_costs = [float(value) for value in costs if isinstance(value, (int, float)) and not isinstance(value, bool)]
    return {
        **dict(audit),
        "input_tokens": sum_optional("input_tokens"),
        "output_tokens": sum_optional("output_tokens"),
        "total_tokens": sum_optional("total_tokens"),
        "cost": sum(numeric_costs) if numeric_costs else None,
        "http_attempt_count": (
            sum(int(getattr(record, "attempt_count", 1)) for record in records)
            if records
            else None
        ),
    }


def analyze_kongtong_question_semantics(
    stage_a_payload: Mapping[str, object],
    provider: ScenicSemanticAIProvider,
    *,
    first_pass_batch_size: int = DEFAULT_FIRST_PASS_BATCH_SIZE,
    second_pass_batch_size: int = DEFAULT_SECOND_PASS_BATCH_SIZE,
) -> dict[str, Any]:
    """Run two semantic passes without consulting or scoring the knowledge base."""

    if first_pass_batch_size <= 0 or second_pass_batch_size <= 0:
        raise KongtongSemanticInputError("AI批次大小必须大于0。")
    source_questions = _source_questions(stage_a_payload)
    sources_by_order = {item.source_order: item for item in source_questions}
    usage_start = len(_usage_records(provider))
    started = time.perf_counter()
    first_audit: dict[str, Any] = {
        "call_count": 0,
        "repair_call_count": 0,
        "batch_sizes": [],
        "repair_batch_sizes": [],
    }
    second_audit: dict[str, Any] = {
        "call_count": 0,
        "repair_call_count": 0,
        "batch_sizes": [],
        "repair_batch_sizes": [],
    }

    preliminary: list[_PreliminaryItem] = []
    for batch in _chunks(source_questions, first_pass_batch_size):
        preliminary.extend(_normalize_batch_with_repair(provider, batch, first_audit))
    preliminary.sort(key=lambda item: item.source_order)
    valid = [item for item in preliminary if item.is_valid]
    deleted = [item for item in preliminary if not item.is_valid]

    merge_groups: list[_MergeGroup] = []
    for batch in _build_global_merge_batches(valid, second_pass_batch_size):
        merge_groups.extend(_merge_batch_with_repair(provider, batch, second_audit))
    merge_groups.sort(key=lambda group: min(group.source_orders))

    final_orders = [order for group in merge_groups for order in group.source_orders]
    deleted_orders = [item.source_order for item in deleted]
    overall_integrity = _integrity_message(
        set(sources_by_order), [*final_orders, *deleted_orders], "最终结果"
    )
    if overall_integrity:
        raise KongtongSemanticAIOutputError(overall_integrity, repairable=False)

    semantic_groups: list[dict[str, Any]] = []
    for index, group in enumerate(merge_groups, start=1):
        ordered_sources = sorted(group.source_orders)
        representative_questions = [
            sources_by_order[order].question_text for order in ordered_sources[:5]
        ]
        semantic_groups.append(
            {
                "group_id": f"group-{index:04d}",
                "category": group.category,
                "standard_question": group.standard_question,
                "source_orders": ordered_sources,
                "representative_questions": representative_questions,
                "merged_question_count": len(ordered_sources),
                "total_frequency": sum(
                    sources_by_order[order].effective_frequency
                    for order in ordered_sources
                ),
                "merge_reason": group.merge_reason,
                "status": "active",
            }
        )

    deleted_items = [
        {
            "source_order": item.source_order,
            "question_text": sources_by_order[item.source_order].question_text,
            "effective_frequency": sources_by_order[item.source_order].effective_frequency,
            "reason_code": item.reason_code,
            "reason": item.reason,
            "status": "deleted",
        }
        for item in deleted
    ]
    preliminary_items = [
        {
            "source_order": item.source_order,
            "is_valid": item.is_valid,
            "extracted_question": item.extracted_question,
            "preliminary_standard_question": item.preliminary_standard_question,
            "preliminary_category": item.preliminary_category,
            "reason_code": item.reason_code or None,
            "reason": item.reason,
        }
        for item in preliminary
    ]

    new_usage = _usage_records(provider)[usage_start:]
    first_records = [record for record in new_usage if "第一遍" in str(getattr(record, "stage", ""))]
    second_records = [record for record in new_usage if "第二遍" in str(getattr(record, "stage", ""))]
    elapsed_seconds = time.perf_counter() - started
    execution_audit = {
        "first_pass": _usage_summary(first_records, first_audit),
        "second_pass": _usage_summary(second_records, second_audit),
        "total": {
            "call_count": first_audit["call_count"] + second_audit["call_count"],
            "input_tokens": _usage_summary(new_usage, {})["input_tokens"],
            "output_tokens": _usage_summary(new_usage, {})["output_tokens"],
            "total_tokens": _usage_summary(new_usage, {})["total_tokens"],
            "cost": _usage_summary(new_usage, {})["cost"],
            "elapsed_seconds": elapsed_seconds,
        },
    }
    logger.info(
        "Kongtong semantic analysis completed source_count=%s valid_count=%s "
        "deleted_count=%s group_count=%s first_calls=%s second_calls=%s "
        "input_tokens=%s output_tokens=%s elapsed_seconds=%.3f",
        len(source_questions),
        len(valid),
        len(deleted),
        len(semantic_groups),
        first_audit["call_count"],
        second_audit["call_count"],
        execution_audit["total"]["input_tokens"],
        execution_audit["total"]["output_tokens"],
        elapsed_seconds,
    )

    return {
        "schema_version": SCHEMA_VERSION,
        "customer_id": "kongtong",
        "report_type": "monthly",
        "period_key": stage_a_payload.get("period_key"),
        "semantic_groups": semantic_groups,
        "deleted_items": deleted_items,
        "preliminary_items": preliminary_items,
        "statistics": {
            "source_question_count": len(source_questions),
            "valid_source_question_count": len(valid),
            "deleted_source_question_count": len(deleted),
            "semantic_group_count": len(semantic_groups),
            "source_effective_frequency_total": sum(
                item.effective_frequency for item in source_questions
            ),
            "valid_effective_frequency_total": sum(
                group["total_frequency"] for group in semantic_groups
            ),
            "deleted_effective_frequency_total": sum(
                item["effective_frequency"] for item in deleted_items
            ),
        },
        "validation": {"status": "valid", "warnings": [], "errors": []},
        "execution_audit": execution_audit,
    }


__all__ = [
    "DEFAULT_FIRST_PASS_BATCH_SIZE",
    "DEFAULT_SECOND_PASS_BATCH_SIZE",
    "DELETED_REASON_CODES",
    "KongtongSemanticAIOutputError",
    "KongtongSemanticInputError",
    "KongtongSemanticProcessingError",
    "SCHEMA_VERSION",
    "ScenicSemanticAIProvider",
    "analyze_kongtong_question_semantics",
]
