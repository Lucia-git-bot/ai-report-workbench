"""Prepare Kongtong monthly unknown-issue inputs for Stage A semantic processing.

This module deliberately stops before any AI work.  It only reads the two
source workbooks, applies deterministic validation/exact-text deduplication,
and returns a JSON-serializable canonical payload for a later Stage A step.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import re
from collections import OrderedDict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping, Sequence

from openpyxl.utils.datetime import from_excel

from app.services.excel_compat import ExcelCompatibilityError, load_excel_workbook


SCHEMA_VERSION = "1.0.0"
CUSTOMER_ID = "kongtong"
REPORT_TYPE = "monthly"

UNKNOWN_SHEET_PRIORITIES = ("export-unknown-issue", "未知问题")
UNKNOWN_REQUIRED_FIELDS = ("问题名称", "询问次数", "询问时间", "sessionid")

KNOWLEDGE_SHEET_NAME = "【349】崆峒胜境景区"
KNOWLEDGE_REQUIRED_FIELDS = ("序号", "意图名称(必填)", "分支名称（必填）", "问题示例", "回复答案")


class KongtongUnknownIssueInputError(Exception):
    """Base error for deterministic Kongtong Stage A input preparation."""


class KongtongUnknownIssueInputValidationError(KongtongUnknownIssueInputError):
    """One or more source values prevent trustworthy normalization."""

    def __init__(self, errors: Sequence[Mapping[str, Any]]):
        self.errors = tuple(dict(item) for item in errors)
        message = "；".join(str(item.get("message") or "数据校验失败") for item in self.errors)
        super().__init__(message)


class _NamedBytesIO(io.BytesIO):
    def __init__(self, content: bytes, name: str):
        super().__init__(content)
        self.name = name


def _error(code: str, message: str, *, source: str, **details: Any) -> dict[str, Any]:
    return {"code": code, "message": message, "source": source, **details}


def _warning(code: str, message: str, *, source: str, **details: Any) -> dict[str, Any]:
    return {"code": code, "message": message, "source": source, **details}


def _text(value: object) -> str:
    return "" if value is None else str(value).strip()


def _period_key(value: object) -> str:
    normalized = _text(value)
    if not re.fullmatch(r"20\d{2}-(?:0[1-9]|1[0-2])", normalized):
        raise KongtongUnknownIssueInputValidationError(
            [_error("INVALID_PERIOD_KEY", "period_key必须使用YYYY-MM格式。", source="period")]
        )
    return normalized


def _source_bytes(source: object) -> tuple[str, bytes]:
    name = Path(str(getattr(source, "name", source))).name
    if isinstance(source, (str, Path)):
        content = Path(source).read_bytes()
    else:
        position = source.tell() if hasattr(source, "tell") else None
        content = source.read()
        if position is not None and hasattr(source, "seek"):
            source.seek(position)
    if not isinstance(content, bytes):
        raise KongtongUnknownIssueInputError("Excel源文件必须以二进制方式读取。")
    return name, content


def _open_source(source: object, *, role: str) -> tuple[Any, str, bytes]:
    name, content = _source_bytes(source)
    try:
        workbook = load_excel_workbook(
            _NamedBytesIO(content, name), read_only=True, data_only=True
        )
    except ExcelCompatibilityError as exc:
        raise KongtongUnknownIssueInputValidationError(
            [_error("UNREADABLE_EXCEL", str(exc), source=role, file_name=name)]
        ) from exc
    return workbook, name, content


def _headers(sheet: Any) -> list[str]:
    row = next(sheet.iter_rows(min_row=1, max_row=1, values_only=True), ())
    return [_text(value) for value in row]


def _header_map(sheet: Any, *, source: str) -> dict[str, int]:
    mapping: dict[str, int] = {}
    duplicates: list[str] = []
    for index, header in enumerate(_headers(sheet)):
        if not header:
            continue
        if header in mapping:
            duplicates.append(header)
        else:
            mapping[header] = index
    if duplicates:
        raise KongtongUnknownIssueInputValidationError(
            [
                _error(
                    "DUPLICATE_HEADER",
                    f"{source}存在重复表头：{'、'.join(sorted(set(duplicates)))}。",
                    source=source,
                )
            ]
        )
    return mapping


def _require_fields(mapping: Mapping[str, int], fields: Sequence[str], *, source: str) -> None:
    missing = [field for field in fields if field not in mapping]
    if missing:
        raise KongtongUnknownIssueInputValidationError(
            [
                _error(
                    "MISSING_REQUIRED_FIELDS",
                    f"{source}缺少核心字段：{'、'.join(missing)}。",
                    source=source,
                    fields=missing,
                )
            ]
        )


def _select_unknown_sheet(workbook: Any) -> Any:
    normalized_titles = {_text(sheet.title).casefold(): sheet for sheet in workbook.worksheets}
    for preferred in UNKNOWN_SHEET_PRIORITIES:
        selected = normalized_titles.get(preferred.casefold())
        if selected is not None:
            return selected
    for sheet in workbook.worksheets:
        if "问题名称" in _headers(sheet):
            return sheet
    raise KongtongUnknownIssueInputValidationError(
        [
            _error(
                "UNKNOWN_ISSUE_SHEET_NOT_FOUND",
                "未知问题文件中未找到工作表“export-unknown-issue”或“未知问题”，"
                "也未找到包含“问题名称”字段的工作表。",
                source="unknown_questions",
            )
        ]
    )


def _row_value(values: Sequence[object], mapping: Mapping[str, int], field: str) -> object:
    index = mapping[field]
    return values[index] if index < len(values) else None


def _parse_nonnegative_int(value: object, *, source: str, row: int, field: str) -> int:
    if value is None or isinstance(value, bool):
        parsed = None
    else:
        normalized = _text(value)
        if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.0+)?", normalized):
            normalized = normalized.replace(",", "")
        try:
            number = Decimal(normalized)
        except (InvalidOperation, ValueError):
            parsed = None
        else:
            parsed = int(number) if number.is_finite() and number >= 0 and number == number.to_integral_value() else None
    if parsed is None:
        raise KongtongUnknownIssueInputValidationError(
            [
                _error(
                    "INVALID_NONNEGATIVE_INTEGER",
                    f"{source}第{row}行字段“{field}”必须是非负整数。",
                    source=source,
                    row=row,
                    field=field,
                )
            ]
        )
    return parsed


def _parse_datetime(value: object, *, source: str, row: int, field: str) -> datetime:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    if isinstance(value, date):
        return datetime.combine(value, datetime.min.time())
    if isinstance(value, bool):
        value = None
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        try:
            converted = from_excel(value)
        except (TypeError, ValueError, OverflowError):
            converted = None
        if isinstance(converted, datetime):
            return converted.replace(tzinfo=None)
        if isinstance(converted, date):
            return datetime.combine(converted, datetime.min.time())
    normalized = _text(value)
    for pattern in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y/%m/%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
        "%Y-%m-%d",
        "%Y/%m/%d",
    ):
        try:
            return datetime.strptime(normalized, pattern)
        except ValueError:
            continue
    raise KongtongUnknownIssueInputValidationError(
        [
            _error(
                "INVALID_INQUIRY_TIME",
                f"{source}第{row}行字段“{field}”不是有效日期时间。",
                source=source,
                row=row,
                field=field,
            )
        ]
    )


def _validate_month(value: datetime, *, period_key: str, source: str, row: int) -> None:
    actual_period = value.strftime("%Y-%m")
    if actual_period != period_key:
        raise KongtongUnknownIssueInputValidationError(
            [
                _error(
                    "DATE_OUTSIDE_PERIOD",
                    f"{source}第{row}行询问时间{value.isoformat(sep=' ')}不属于目标月份{period_key}。",
                    source=source,
                    row=row,
                    date_time=value.isoformat(timespec="seconds"),
                    period_key=period_key,
                )
            ]
        )


def _parse_unknown_questions(
    source: object, *, period_key: str
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    workbook, file_name, content = _open_source(source, role="unknown_questions")
    try:
        sheet = _select_unknown_sheet(workbook)
        mapping = _header_map(sheet, source="unknown_questions")
        _require_fields(mapping, UNKNOWN_REQUIRED_FIELDS, source="unknown_questions")

        grouped: OrderedDict[str, dict[str, Any]] = OrderedDict()
        source_row_count = 0
        source_frequency_total = 0
        earliest: datetime | None = None
        latest: datetime | None = None
        for excel_row, values in enumerate(
            sheet.iter_rows(min_row=2, values_only=True), start=2
        ):
            source_row_count += 1
            question = _text(_row_value(values, mapping, "问题名称"))
            if not question:
                raise KongtongUnknownIssueInputValidationError(
                    [
                        _error(
                            "EMPTY_QUESTION",
                            f"unknown_questions第{excel_row}行字段“问题名称”不能为空。",
                            source="unknown_questions",
                            row=excel_row,
                            field="问题名称",
                        )
                    ]
                )
            frequency = _parse_nonnegative_int(
                _row_value(values, mapping, "询问次数"),
                source="unknown_questions",
                row=excel_row,
                field="询问次数",
            )
            asked_at = _parse_datetime(
                _row_value(values, mapping, "询问时间"),
                source="unknown_questions",
                row=excel_row,
                field="询问时间",
            )
            _validate_month(
                asked_at, period_key=period_key, source="unknown_questions", row=excel_row
            )
            source_frequency_total += frequency
            earliest = asked_at if earliest is None or asked_at < earliest else earliest
            latest = asked_at if latest is None or asked_at > latest else latest

            session_value = _row_value(values, mapping, "sessionid")
            session_id = None if session_value is None else str(session_value).strip()
            entry = grouped.get(question)
            if entry is None:
                entry = {
                    "question_text": question,
                    "effective_frequency": frequency,
                    "duplicate_row_count": 0,
                    "session_ids": [],
                    "asked_times": [],
                    "source_excel_rows": [],
                }
                grouped[question] = entry
            entry["effective_frequency"] = max(entry["effective_frequency"], frequency)
            entry["duplicate_row_count"] += 1
            entry["session_ids"].append(session_id)
            entry["asked_times"].append(asked_at.isoformat(timespec="seconds"))
            entry["source_excel_rows"].append(excel_row)

        if source_row_count == 0:
            raise KongtongUnknownIssueInputValidationError(
                [_error("NO_UNKNOWN_QUESTIONS", "未知问题文件没有数据记录。", source="unknown_questions")]
            )

        unknown_questions = []
        for source_order, entry in enumerate(grouped.values(), start=1):
            unknown_questions.append({"source_order": source_order, **entry})
        duplicate_groups = sum(
            1 for entry in unknown_questions if entry["duplicate_row_count"] > 1
        )
        removed_rows = source_row_count - len(unknown_questions)
        statistics = {
            "source_row_count": source_row_count,
            "source_frequency_total": source_frequency_total,
            "unique_exact_question_count": len(unknown_questions),
            "exact_duplicate_group_count": duplicate_groups,
            "removed_duplicate_row_count": removed_rows,
            "effective_frequency_total": sum(
                entry["effective_frequency"] for entry in unknown_questions
            ),
            "maximum_duplicate_row_count": max(
                entry["duplicate_row_count"] for entry in unknown_questions
            ),
            "asked_time_min": earliest.isoformat(timespec="seconds") if earliest else None,
            "asked_time_max": latest.isoformat(timespec="seconds") if latest else None,
        }
        metadata = {
            "role": "unknown_questions",
            "file_name": file_name,
            "sheet_name": sheet.title,
            "size_bytes": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }
        return unknown_questions, statistics, metadata
    finally:
        workbook.close()


def _looks_like_damaged_json(text: str) -> bool:
    stripped = text.strip()
    return stripped.startswith(("[", "{")) or stripped.endswith(("]", "}"))


def _similar_questions(
    value: object, *, row: int, warnings: list[dict[str, Any]]
) -> list[str]:
    text = _text(value)
    if not text:
        return []
    try:
        decoded = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        if _looks_like_damaged_json(text):
            warnings.append(
                _warning(
                    "DAMAGED_SIMILAR_QUESTIONS_JSON",
                    f"knowledge_base第{row}行“问题示例”疑似损坏的JSON，已保留为单条文本。",
                    source="knowledge_base",
                    row=row,
                    field="问题示例",
                )
            )
        return [text]
    if not isinstance(decoded, list):
        warnings.append(
            _warning(
                "INVALID_SIMILAR_QUESTIONS_JSON_TYPE",
                f"knowledge_base第{row}行“问题示例”JSON不是数组，已保留为单条文本。",
                source="knowledge_base",
                row=row,
                field="问题示例",
            )
        )
        return [text]
    parsed: list[str] = []
    invalid_item = False
    for item in decoded:
        normalized = _text(item) if isinstance(item, str) else ""
        if normalized:
            parsed.append(normalized)
        elif item is not None:
            invalid_item = True
    if invalid_item:
        warnings.append(
            _warning(
                "INVALID_SIMILAR_QUESTION_ITEM",
                f"knowledge_base第{row}行“问题示例”数组包含非文本项，已忽略该项。",
                source="knowledge_base",
                row=row,
                field="问题示例",
            )
        )
    return parsed


def _parse_knowledge_base(
    source: object,
) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    workbook, file_name, content = _open_source(source, role="knowledge_base")
    warnings: list[dict[str, Any]] = []
    try:
        if KNOWLEDGE_SHEET_NAME not in workbook.sheetnames:
            raise KongtongUnknownIssueInputValidationError(
                [
                    _error(
                        "KNOWLEDGE_SHEET_NOT_FOUND",
                        f"景区知识库缺少工作表“{KNOWLEDGE_SHEET_NAME}”。",
                        source="knowledge_base",
                        sheet_name=KNOWLEDGE_SHEET_NAME,
                    )
                ]
            )
        sheet = workbook[KNOWLEDGE_SHEET_NAME]
        mapping = _header_map(sheet, source="knowledge_base")
        _require_fields(mapping, KNOWLEDGE_REQUIRED_FIELDS, source="knowledge_base")
        items: list[dict[str, Any]] = []
        for excel_row, values in enumerate(
            sheet.iter_rows(min_row=2, values_only=True), start=2
        ):
            faq_question = _text(_row_value(values, mapping, "分支名称（必填）"))
            faq_answer = _text(_row_value(values, mapping, "回复答案"))
            if not faq_question:
                raise KongtongUnknownIssueInputValidationError(
                    [
                        _error(
                            "EMPTY_FAQ_QUESTION",
                            f"knowledge_base第{excel_row}行字段“分支名称（必填）”不能为空。",
                            source="knowledge_base",
                            row=excel_row,
                            field="分支名称（必填）",
                        )
                    ]
                )
            if not faq_answer:
                raise KongtongUnknownIssueInputValidationError(
                    [
                        _error(
                            "EMPTY_FAQ_ANSWER",
                            f"knowledge_base第{excel_row}行字段“回复答案”不能为空。",
                            source="knowledge_base",
                            row=excel_row,
                            field="回复答案",
                        )
                    ]
                )
            source_id = _row_value(values, mapping, "序号")
            items.append(
                {
                    # The source workbook's 序号 repeats across sections.  Use the
                    # stable workbook row order as the internal unique identifier,
                    # while retaining the displayed source number for audit.
                    "knowledge_id": len(items) + 1,
                    "source_knowledge_id": source_id,
                    "source_order": len(items) + 1,
                    "source_excel_row": excel_row,
                    "faq_question": faq_question,
                    "faq_answer": faq_answer,
                    "category_reference": _text(
                        _row_value(values, mapping, "意图名称(必填)")
                    )
                    or None,
                    "similar_questions": _similar_questions(
                        _row_value(values, mapping, "问题示例"),
                        row=excel_row,
                        warnings=warnings,
                    ),
                }
            )
        if not items:
            raise KongtongUnknownIssueInputValidationError(
                [_error("NO_KNOWLEDGE_ITEMS", "景区知识库没有数据记录。", source="knowledge_base")]
            )
        statistics = {
            "knowledge_base_count": len(items),
            "similar_question_count": sum(
                len(item["similar_questions"]) for item in items
            ),
            "empty_category_reference_count": sum(
                1 for item in items if item["category_reference"] is None
            ),
        }
        metadata = {
            "role": "knowledge_base",
            "file_name": file_name,
            "sheet_name": sheet.title,
            "size_bytes": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }
        return items, statistics, warnings, metadata
    finally:
        workbook.close()


def prepare_kongtong_unknown_issue_stage_a(
    unknown_issue_excel: object,
    knowledge_base_excel: object,
    *,
    period_key: str,
) -> dict[str, Any]:
    """Return validated, exact-deduplicated inputs for Kongtong Stage A."""

    normalized_period = _period_key(period_key)
    unknown_questions, unknown_stats, unknown_metadata = _parse_unknown_questions(
        unknown_issue_excel, period_key=normalized_period
    )
    knowledge_base, knowledge_stats, warnings, knowledge_metadata = _parse_knowledge_base(
        knowledge_base_excel
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "customer_id": CUSTOMER_ID,
        "report_type": REPORT_TYPE,
        "period_key": normalized_period,
        "unknown_questions": unknown_questions,
        "knowledge_base": knowledge_base,
        "statistics": {**unknown_stats, **knowledge_stats},
        "validation": {"status": "valid", "warnings": warnings, "errors": []},
        "source_files": [unknown_metadata, knowledge_metadata],
    }


__all__ = [
    "CUSTOMER_ID",
    "KNOWLEDGE_REQUIRED_FIELDS",
    "KNOWLEDGE_SHEET_NAME",
    "KongtongUnknownIssueInputError",
    "KongtongUnknownIssueInputValidationError",
    "REPORT_TYPE",
    "SCHEMA_VERSION",
    "UNKNOWN_REQUIRED_FIELDS",
    "UNKNOWN_SHEET_PRIORITIES",
    "prepare_kongtong_unknown_issue_stage_a",
]
