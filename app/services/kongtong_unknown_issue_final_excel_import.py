"""Excel import channel for the Kongtong monthly unknown-issue final result.

This module deliberately does NOT invent Stage B analysis lineage.  A workbook
can only carry the report-facing projection that the monthly report aggregation
actually consumes (``序号``/``分类``/``游客自然问法``/``回复答案``).  The
AI-generated final artifact keeps its own auditable lineage and is never
overwritten by this channel; both artifacts are stored side by side and only the
confirmed one is read by the monthly report.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.config.clients import canonical_customer_id
from app.services.kongtong_monthly_report_data import (
    UNKNOWN_ISSUE_HEADERS,
    UNKNOWN_ISSUE_INPUT_SCHEMA_VERSION,
    UNKNOWN_ISSUE_SHEET,
    KongtongMonthlyReportDataError,
    parse_uncovered_questions_excel,
)
from app.services.monthly_report_cycle_store import normalize_period_key


FINAL_RESULT_SHEET = UNKNOWN_ISSUE_SHEET
FINAL_RESULT_HEADERS = UNKNOWN_ISSUE_HEADERS
FINAL_RESULT_SOURCE = "excel_import"
PENDING_ANSWER_STATUS = "待景区补充答案"
TEMPLATE_SHEET = "填写说明"


class KongtongFinalExcelImportError(ValueError):
    """The uploaded workbook cannot be trusted as a final result artifact."""


def _text(value: object) -> str:
    return "" if value is None else str(value).strip()


def _display_name(source: str | Path | object) -> str:
    return str(getattr(source, "name", source) or "")


def _reject_other_customer_file(source: str | Path | object, *, display_name: str, known_display_names: Sequence[str]) -> None:
    name = _display_name(source)
    if not name:
        return
    for candidate in known_display_names:
        candidate = _text(candidate)
        if candidate and candidate != display_name and candidate in name:
            raise KongtongFinalExcelImportError(
                f"该文件看起来属于{candidate}，与当前客户{display_name}不一致。"
            )


def parse_final_result_excel(
    source: str | Path | object,
    *,
    customer_id: str,
    period_key: str,
    display_name: str,
    known_display_names: Sequence[str] = (),
) -> dict[str, Any]:
    """Parse and validate an imported final-result workbook.

    The returned payload is the *report-facing* artifact consumed by
    ``build_kongtong_monthly_report_data``.  It carries no Stage B lineage and no
    fabricated analysis conclusion.
    """

    canonical_id = canonical_customer_id(customer_id)
    if canonical_id != "kongtong":
        raise KongtongFinalExcelImportError("未知问题Excel导入当前仅支持崆峒胜境。")
    normalized_period = normalize_period_key(period_key)
    display = _text(display_name)
    if not display:
        raise KongtongFinalExcelImportError("客户显示名称不能为空。")
    _reject_other_customer_file(
        source, display_name=display, known_display_names=known_display_names
    )
    try:
        parsed = parse_uncovered_questions_excel(
            source, customer_id=canonical_id, period_key=normalized_period
        )
    except KongtongMonthlyReportDataError as exc:
        raise KongtongFinalExcelImportError(str(exc)) from exc
    items = []
    for index, item in enumerate(parsed["items"], start=1):
        items.append(
            {
                "source_order": item["source_order"],
                "category": item["category"],
                "visitor_question": item["visitor_question"],
                # Mirrored for the existing review/summary projections; the blank
                # answer is a hard guarantee of the import contract.
                "natural_question": item["visitor_question"],
                "reply_answer": None,
                "current_status": PENDING_ANSWER_STATUS,
            }
        )
    payload: dict[str, Any] = {
        "schema_version": UNKNOWN_ISSUE_INPUT_SCHEMA_VERSION,
        "customer_id": canonical_id,
        "display_name": display,
        "report_type": "monthly",
        "period_key": normalized_period,
        "stage": "final_uncovered_questions",
        "source": FINAL_RESULT_SOURCE,
        "status": "draft",
        "items": items,
        "statistics": {
            "final_item_count": len(items),
            "answered_excluded_count": int(
                parsed.get("statistics", {}).get("answered_excluded_count", 0)
            ),
        },
        "source_files": [dict(parsed["source_file"])] if parsed.get("source_file") else [],
        "validation": {"status": "valid", "warnings": [], "errors": []},
    }
    validate_kongtong_unknown_issue_final_excel(payload)
    return payload


def validate_kongtong_unknown_issue_final_excel(payload: Mapping[str, Any]) -> None:
    """Validate the Excel-import artifact before it is persisted."""

    if payload.get("schema_version") != UNKNOWN_ISSUE_INPUT_SCHEMA_VERSION:
        raise KongtongFinalExcelImportError("Excel导入结果schema版本不受支持。")
    if payload.get("customer_id") != "kongtong" or payload.get("report_type") != "monthly":
        raise KongtongFinalExcelImportError("Excel导入结果客户或报告类型无效。")
    if re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", str(payload.get("period_key") or "")) is None:
        raise KongtongFinalExcelImportError("Excel导入结果报告月份无效。")
    if payload.get("status") not in {"draft", "confirmed"}:
        raise KongtongFinalExcelImportError("Excel导入结果状态无效。")
    if payload.get("source") != FINAL_RESULT_SOURCE:
        raise KongtongFinalExcelImportError("Excel导入结果来源标记无效。")
    if not _text(payload.get("display_name")):
        raise KongtongFinalExcelImportError("Excel导入结果缺少客户显示名称。")
    items = payload.get("items")
    if not isinstance(items, list):
        raise KongtongFinalExcelImportError("Excel导入结果缺少items。")
    seen_orders: set[Any] = set()
    for index, item in enumerate(items, start=1):
        if not isinstance(item, Mapping):
            raise KongtongFinalExcelImportError(f"Excel导入结果第{index}行格式不正确。")
        question = _text(item.get("natural_question") or item.get("visitor_question"))
        if not _text(item.get("category")) or not question:
            raise KongtongFinalExcelImportError(f"Excel导入结果第{index}行缺少分类或游客自然问法。")
        if item.get("reply_answer") is not None:
            raise KongtongFinalExcelImportError(f"Excel导入结果第{index}行回复答案必须为空。")
        if _text(item.get("current_status")) != PENDING_ANSWER_STATUS:
            raise KongtongFinalExcelImportError(f"Excel导入结果第{index}行状态无效。")
        order = item.get("source_order")
        if order in seen_orders:
            raise KongtongFinalExcelImportError("Excel导入结果序号重复。")
        seen_orders.add(order)


def build_final_result_import_template(path: str | Path) -> Path:
    """Write a blank, ready-to-fill import template (no sample data rows)."""

    return _write_workbook(Path(path), [], with_guide=True)


def write_final_result_excel(payload: Mapping[str, Any], path: str | Path) -> Path:
    """Export a report-facing final result back to the canonical import layout.

    Round-tripping is intentional: the exported file can be re-imported and
    compared row by row against the stored artifact.
    """

    validate_kongtong_unknown_issue_final_excel(payload)
    rows = [
        [index, item["category"], item["natural_question"], None]
        for index, item in enumerate(payload["items"], start=1)
    ]
    return _write_workbook(Path(path), rows, with_guide=False)


def _write_workbook(target: Path, rows: Sequence[Sequence[Any]], *, with_guide: bool) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = FINAL_RESULT_SHEET
    sheet.append(list(FINAL_RESULT_HEADERS))
    for row in rows:
        sheet.append(list(row))
    header_fill = PatternFill("solid", fgColor="5B9BD5")
    for cell in sheet[1]:
        cell.fill = header_fill
        cell.font = Font(name="Arial", size=10, bold=True, color="FFFFFF")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for index, width in enumerate((9, 30, 72, 28), start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.row_dimensions[1].height = 28
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = f"A1:D{max(sheet.max_row, 1)}"
    if with_guide:
        guide = workbook.create_sheet(TEMPLATE_SHEET)
        guide.append(["填写说明"])
        for line in (
            f"1. 仅在「{FINAL_RESULT_SHEET}」工作表填写本月知识库未覆盖问题。",
            "2. 序号：问题顺序号，可留空，留空时按行号自动编号。",
            "3. 分类：问题业务分类，必填。",
            "4. 游客自然问法：游客会自然说出的完整问题，必填。",
            "5. 回复答案：必须保持空白，仅填写尚未被知识库覆盖的问题。",
            "6. 请勿修改工作表名称与表头；导入时会按表头名称匹配列。",
        ):
            guide.append([line])
        guide.column_dimensions["A"].width = 90
    workbook.save(target)
    workbook.close()
    return target


__all__ = [
    "FINAL_RESULT_HEADERS",
    "FINAL_RESULT_SHEET",
    "FINAL_RESULT_SOURCE",
    "KongtongFinalExcelImportError",
    "build_final_result_import_template",
    "parse_final_result_excel",
    "validate_kongtong_unknown_issue_final_excel",
    "write_final_result_excel",
]
