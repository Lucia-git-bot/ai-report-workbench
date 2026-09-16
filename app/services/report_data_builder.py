"""Excel → report-data.json 的独立解析、计算与校验模块。

业务结构来源：
- docs/report-data.schema.json
- docs/report-data-design.md

本模块不读取历史 HTML，也不依赖任何网页或模板代码。所有周汇总、比率、
环比、TopN 和长尾数据均从输入 Excel 复算，并在返回数据前完成一致性校验。
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from openpyxl.utils.datetime import from_excel

from app.services.excel_compat import ExcelCompatibilityError, load_excel_workbook


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SCHEMA_PATH = PROJECT_ROOT / "docs" / "report-data.schema.json"

MAIN_SUMMARY_SHEET = "数据汇总"
CALL_RATE_SHEET = "总话量及接通率"
AI_RESOLUTION_SHEET = "AI全自动化率"
SERVICE_EXPORT_SHEET = "极联云+AI"
MONTHLY_AI_SHEET_NAMES = ("全自动解决率月度", "月度ai解决率")
HOT_INTENT_SHEET = "Top意图排行"

RATE_TOLERANCE = Decimal("0.00005")
EXACT_TOLERANCE = Decimal("1e-10")


class ReportDataBuildError(Exception):
    """可以安全显示给用户的周报数据构建错误。"""


class WorkbookReadError(ReportDataBuildError):
    """输入 Excel 无法打开或已损坏。"""


class WorkbookValidationError(ReportDataBuildError):
    """输入 Excel 缺少必要工作表、字段或有效数据。"""


class DataConsistencyError(ReportDataBuildError):
    """原始数据、汇总值或计算值之间存在冲突。"""


class ReportSchemaValidationError(ReportDataBuildError):
    """生成结果不符合 report-data Schema。"""


class ReportDataWriteError(ReportDataBuildError):
    """report-data.json 无法写入。"""


@dataclass(frozen=True)
class ValidationCheck:
    """一项已经通过的构建校验。"""

    code: str
    label: str
    detail: str

    def to_dict(self) -> dict[str, str | bool]:
        return {
            "code": self.code,
            "label": self.label,
            "passed": True,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class ReportDataBuildResult:
    """结构化 report-data 与可审计的校验清单。"""

    data: dict[str, Any]
    checks: tuple[ValidationCheck, ...]

    def checks_as_dicts(self) -> list[dict[str, str | bool]]:
        return [check.to_dict() for check in self.checks]


@dataclass(frozen=True)
class _SectionTable:
    header_row: int
    end_row: int
    start_column: int
    end_column: int
    columns: Mapping[str, int]


def _text(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _source_name(source: object) -> str | None:
    if isinstance(source, (str, Path)):
        return Path(source).name
    name = getattr(source, "name", None)
    return Path(str(name)).name if name else None


def _open_workbook(source: object, *, label: str, read_only: bool = True):
    try:
        return load_excel_workbook(source, read_only=read_only, data_only=True)
    except ExcelCompatibilityError as exc:
        raise WorkbookReadError(f"{label}：{exc}") from exc


def _require_sheet(workbook, names: Sequence[str], *, file_label: str):
    by_lower = {name.lower(): name for name in workbook.sheetnames}
    for requested in names:
        actual = by_lower.get(requested.lower())
        if actual is not None:
            return workbook[actual]
    joined = "、".join(f"“{name}”" for name in names)
    raise WorkbookValidationError(f"{file_label}缺少工作表：{joined}。")


def _sheet_matrix(sheet) -> list[list[object]]:
    return [list(row) for row in sheet.iter_rows(values_only=True)]


def _parse_decimal(
    value: object,
    *,
    context: str,
    allow_none: bool = False,
) -> Decimal | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        if allow_none:
            return None
        raise WorkbookValidationError(f"{context}为空。")
    if isinstance(value, bool):
        raise WorkbookValidationError(f"{context}不是有效数字：{value!r}。")

    is_percent = isinstance(value, str) and value.strip().endswith("%")
    normalized = str(value).strip().replace(",", "")
    if is_percent:
        normalized = normalized[:-1].strip()
    try:
        parsed = Decimal(normalized)
    except (InvalidOperation, ValueError):
        raise WorkbookValidationError(f"{context}不是有效数字：{value!r}。") from None
    if not parsed.is_finite():
        raise WorkbookValidationError(f"{context}不是有限数字：{value!r}。")
    return parsed / Decimal("100") if is_percent else parsed


def _parse_nonnegative_int(
    value: object,
    *,
    context: str,
    allow_none: bool = False,
) -> int | None:
    parsed = _parse_decimal(value, context=context, allow_none=allow_none)
    if parsed is None:
        return None
    if parsed < 0 or parsed != parsed.to_integral_value():
        raise WorkbookValidationError(f"{context}必须是非负整数，实际为：{value!r}。")
    return int(parsed)


def _parse_rate(
    value: object,
    *,
    context: str,
    allow_none: bool = False,
) -> Decimal | None:
    parsed = _parse_decimal(value, context=context, allow_none=allow_none)
    if parsed is None:
        return None
    if parsed < 0 or parsed > 1:
        raise WorkbookValidationError(
            f"{context}必须是0到1的小数或百分比文本，实际为：{value!r}。"
        )
    return parsed


def _parse_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    for pattern in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d"):
        try:
            return datetime.strptime(normalized, pattern).date()
        except ValueError:
            continue
    return None


def _parse_period(value: object, *, reference_date: date) -> tuple[date, date] | None:
    if not isinstance(value, str):
        return None
    normalized = (
        value.strip()
        .replace("—", "-")
        .replace("–", "-")
        .replace("至", "-")
    )

    compact = re.fullmatch(r"(\d{4})(\d{2})(\d{2})-(\d{4})(\d{2})(\d{2})", normalized)
    if compact:
        try:
            return (
                date(int(compact.group(1)), int(compact.group(2)), int(compact.group(3))),
                date(int(compact.group(4)), int(compact.group(5)), int(compact.group(6))),
            )
        except ValueError:
            return None

    full = re.fullmatch(
        r"(\d{4})[./-](\d{1,2})[./-](\d{1,2})-(\d{4})[./-](\d{1,2})[./-](\d{1,2})",
        normalized,
    )
    if full:
        try:
            return (
                date(int(full.group(1)), int(full.group(2)), int(full.group(3))),
                date(int(full.group(4)), int(full.group(5)), int(full.group(6))),
            )
        except ValueError:
            return None

    short = re.fullmatch(
        r"(\d{1,2})[./](\d{1,2})-(\d{1,2})[./](\d{1,2})",
        normalized,
    )
    if not short:
        return None
    start_month, start_day, end_month, end_day = map(int, short.groups())
    start_year = reference_date.year
    try:
        start = date(start_year, start_month, start_day)
    except ValueError:
        return None
    if start - reference_date > timedelta(days=180):
        start = date(start_year - 1, start_month, start_day)
    end_year = start.year + (1 if (end_month, end_day) < (start_month, start_day) else 0)
    try:
        end = date(end_year, end_month, end_day)
    except ValueError:
        return None
    return start, end


def _format_period(start: date, end: date) -> str:
    return f"{start.year}.{start.month}.{start.day}—{end.year}.{end.month}.{end.day}"


def _safe_ratio(numerator: int | Decimal, denominator: int | Decimal) -> Decimal | None:
    denominator_decimal = Decimal(str(denominator))
    if denominator_decimal == 0:
        return None
    return Decimal(str(numerator)) / denominator_decimal


def _as_float(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def _assert_equal(actual: object, expected: object, *, label: str) -> None:
    if actual != expected:
        raise DataConsistencyError(f"{label}不一致：复算值为{actual}，Excel汇总值为{expected}。")


def _assert_rate_close(
    actual: Decimal | None,
    expected: Decimal | None,
    *,
    label: str,
    tolerance: Decimal = RATE_TOLERANCE,
) -> None:
    if actual is None or expected is None:
        if actual is expected:
            return
        raise DataConsistencyError(f"{label}不一致：复算值为{actual}，Excel值为{expected}。")
    if abs(actual - expected) > tolerance:
        raise DataConsistencyError(
            f"{label}不一致：复算值为{float(actual):.10f}，Excel值为{float(expected):.10f}。"
        )


def _record_check(
    checks: list[ValidationCheck], code: str, label: str, detail: str
) -> None:
    checks.append(ValidationCheck(code=code, label=label, detail=detail))


def _find_header(
    matrix: Sequence[Sequence[object]],
    required_headers: Sequence[str],
    *,
    context: str,
) -> tuple[int, dict[str, int]]:
    required = tuple(required_headers)
    for row_index, row in enumerate(matrix):
        normalized = [_text(value) for value in row]
        if all(header in normalized for header in required):
            return row_index, {header: normalized.index(header) for header in required}
    raise WorkbookValidationError(f"{context}未找到必要表头：{'、'.join(required)}。")


def _value_after_label(
    matrix: Sequence[Sequence[object]],
    label: str,
    *,
    context: str,
    row_start: int = 0,
    row_end: int | None = None,
    column_start: int = 0,
    column_end: int | None = None,
) -> object:
    last_row = len(matrix) if row_end is None else min(row_end, len(matrix))
    for row in matrix[row_start:last_row]:
        last_col = len(row) if column_end is None else min(column_end, len(row))
        for column in range(column_start, last_col):
            if _text(row[column]) != label:
                continue
            for candidate in row[column + 1 : last_col]:
                if candidate is not None and not (isinstance(candidate, str) and not candidate.strip()):
                    return candidate
            raise WorkbookValidationError(f"{context}中的“{label}”右侧没有数值。")
    raise WorkbookValidationError(f"{context}未找到“{label}”。")


def _find_section_table(
    matrix: Sequence[Sequence[object]],
    section_label: str,
    required_headers: Sequence[str],
    *,
    context: str,
    width: int = 12,
) -> _SectionTable:
    section_labels = {"呼入", "人工接通率", "呼出", "20s接通率"}
    candidates: list[tuple[int, int]] = []
    for row_index, row in enumerate(matrix):
        for column_index, value in enumerate(row):
            if _text(value) == section_label:
                candidates.append((row_index, column_index))

    for section_row, start_column in candidates:
        for header_row in range(section_row + 1, min(section_row + 8, len(matrix))):
            row = matrix[header_row]
            end_column = min(start_column + width, len(row))
            window = [_text(value) for value in row[start_column:end_column]]
            if not all(header in window for header in required_headers):
                continue
            columns = {
                header: start_column + window.index(header) for header in required_headers
            }
            section_end = len(matrix)
            for later_row in range(section_row + 1, len(matrix)):
                row_values = matrix[later_row]
                if start_column >= len(row_values):
                    continue
                later_label = _text(row_values[start_column])
                if later_label in section_labels and later_label != section_label:
                    section_end = later_row
                    break
            return _SectionTable(
                header_row=header_row,
                end_row=section_end,
                start_column=start_column,
                end_column=end_column,
                columns=columns,
            )
    raise WorkbookValidationError(f"{context}未找到“{section_label}”数据区及必要表头。")


def _section_date_rows(
    matrix: Sequence[Sequence[object]], table: _SectionTable
) -> list[tuple[int, date]]:
    date_column = table.columns["呼叫所在日期"]
    rows: list[tuple[int, date]] = []
    for row_index in range(table.header_row + 1, table.end_row):
        row = matrix[row_index]
        value = row[date_column] if date_column < len(row) else None
        parsed = _parse_date(value)
        if parsed is not None:
            rows.append((row_index, parsed))
    return rows


def _section_total_row(
    matrix: Sequence[Sequence[object]], table: _SectionTable, *, context: str
) -> int:
    date_column = table.columns["呼叫所在日期"]
    for row_index in range(table.header_row + 1, table.end_row):
        row = matrix[row_index]
        if date_column < len(row) and _text(row[date_column]) == "总计":
            return row_index
    raise WorkbookValidationError(f"{context}未找到“总计”行。")


def _parse_data_summary(matrix: Sequence[Sequence[object]], checks: list[ValidationCheck]):
    required = (
        "呼叫所在日期",
        "总机",
        "80010003tr",
        "80010005tr",
        "客户听欢迎语后挂机",
        "按2转办公分机",
        "按0转总机",
    )
    header_row, columns = _find_header(matrix, required, context="“数据汇总”工作表")
    daily: dict[date, dict[str, int]] = {}
    for row_index in range(header_row + 1, len(matrix)):
        row = matrix[row_index]
        parsed_date = _parse_date(row[columns["呼叫所在日期"]])
        if parsed_date is None:
            continue
        daily[parsed_date] = {
            "switchboardExternalInboundCalls": _parse_nonnegative_int(
                row[columns["总机"]], context=f"数据汇总第{row_index + 1}行总机"
            ),
            "inbound400Calls": _parse_nonnegative_int(
                row[columns["80010003tr"]], context=f"数据汇总第{row_index + 1}行400呼入"
            ),
            "transferTo400ServiceCenterCalls": _parse_nonnegative_int(
                row[columns["80010005tr"]], context=f"数据汇总第{row_index + 1}行转400服务中心"
            ),
            "hangupAfterWelcomeCalls": _parse_nonnegative_int(
                row[columns["客户听欢迎语后挂机"]],
                context=f"数据汇总第{row_index + 1}行欢迎语后挂机",
            ),
            "transferToOfficeExtensionCalls": _parse_nonnegative_int(
                row[columns["按2转办公分机"]], context=f"数据汇总第{row_index + 1}行转办公分机"
            ),
            "afterHoursTransferToLogisticsCalls": _parse_nonnegative_int(
                row[columns["按0转总机"]], context=f"数据汇总第{row_index + 1}行转后勤总机"
            ),
        }
    if not daily:
        raise WorkbookValidationError("“数据汇总”工作表没有可识别的本期日期数据。")

    totals = {
        key: sum(day[key] for day in daily.values()) for key in next(iter(daily.values()))
    }
    total_inbound = totals["switchboardExternalInboundCalls"] + totals["inbound400Calls"]

    total_label_row = next(
        (
            index
            for index, row in enumerate(matrix)
            if _text(row[columns["呼叫所在日期"]]) == "当周总计"
        ),
        None,
    )
    if total_label_row is None:
        raise WorkbookValidationError("“数据汇总”工作表未找到“当周总计”行。")
    summary_fields = {
        "switchboardExternalInboundCalls": "总机",
        "inbound400Calls": "80010003tr",
        "transferTo400ServiceCenterCalls": "80010005tr",
        "hangupAfterWelcomeCalls": "客户听欢迎语后挂机",
        "transferToOfficeExtensionCalls": "按2转办公分机",
        "afterHoursTransferToLogisticsCalls": "按0转总机",
    }
    for output_key, header in summary_fields.items():
        provided = _parse_nonnegative_int(
            matrix[total_label_row][columns[header]],
            context=f"数据汇总“当周总计”中的{header}",
        )
        _assert_equal(totals[output_key], provided, label=f"{header}按日合计")

    provided_total_inbound = _parse_nonnegative_int(
        _value_after_label(
            matrix,
            "当周总呼入电话量",
            context="“数据汇总”工作表",
        ),
        context="数据汇总中的当周总呼入电话量",
    )
    _assert_equal(total_inbound, provided_total_inbound, label="总呼入电话量")
    previous_total = _parse_nonnegative_int(
        _value_after_label(matrix, "上期话量（输入）", context="“数据汇总”工作表"),
        context="数据汇总中的上期话量",
    )

    _record_check(
        checks,
        "call-summary-reconciled",
        "通话总览按日合计与周汇总一致",
        f"总呼入{total_inbound}次，总机{totals['switchboardExternalInboundCalls']}次，400呼入{totals['inbound400Calls']}次。",
    )
    return daily, totals, total_inbound, previous_total


def _parse_volume_rate_section(
    matrix: Sequence[Sequence[object]],
    *,
    section_label: str,
    total_header: str,
    answered_header: str,
    rate_header: str,
    context: str,
    checks: list[ValidationCheck],
) -> dict[str, Any]:
    table = _find_section_table(
        matrix,
        section_label,
        ("呼叫所在日期", answered_header, total_header, rate_header),
        context=context,
    )
    rows = _section_date_rows(matrix, table)
    if not rows:
        raise WorkbookValidationError(f"{context}没有按日数据。")
    daily: dict[date, dict[str, int | Decimal]] = {}
    for row_index, current_date in rows:
        row = matrix[row_index]
        total = _parse_nonnegative_int(
            row[table.columns[total_header]], context=f"{context}第{row_index + 1}行{total_header}"
        )
        answered = _parse_nonnegative_int(
            row[table.columns[answered_header]],
            context=f"{context}第{row_index + 1}行{answered_header}",
        )
        provided_rate = _parse_rate(
            row[table.columns[rate_header]], context=f"{context}第{row_index + 1}行{rate_header}"
        )
        computed_rate = _safe_ratio(answered, total)
        _assert_rate_close(computed_rate, provided_rate, label=f"{context}{current_date}接通率")
        daily[current_date] = {
            "total": total,
            "answered": answered,
            "rate": computed_rate,
        }

    total = sum(int(item["total"]) for item in daily.values())
    answered = sum(int(item["answered"]) for item in daily.values())
    rate = _safe_ratio(answered, total)
    total_row = _section_total_row(matrix, table, context=context)
    provided_total = _parse_nonnegative_int(
        matrix[total_row][table.columns[total_header]], context=f"{context}总计{total_header}"
    )
    provided_answered = _parse_nonnegative_int(
        matrix[total_row][table.columns[answered_header]],
        context=f"{context}总计{answered_header}",
    )
    provided_rate = _parse_rate(
        matrix[total_row][table.columns[rate_header]], context=f"{context}总计{rate_header}"
    )
    _assert_equal(total, provided_total, label=f"{context}{total_header}总计")
    _assert_equal(answered, provided_answered, label=f"{context}{answered_header}总计")
    _assert_rate_close(rate, provided_rate, label=f"{context}{rate_header}总计")

    previous_rate = _parse_rate(
        _value_after_label(
            matrix,
            "上期（输入）",
            context=context,
            row_start=total_row + 1,
            row_end=table.end_row,
            column_start=table.start_column,
            column_end=table.end_column,
        ),
        context=f"{context}上期接通率",
        allow_none=True,
    )
    try:
        previous_total_value = _value_after_label(
            matrix,
            "上期电话量（输入）",
            context=context,
            row_start=total_row + 1,
            row_end=table.end_row,
            column_start=table.start_column,
            column_end=table.end_column,
        )
    except WorkbookValidationError:
        previous_total = None
    else:
        previous_total = _parse_nonnegative_int(
            previous_total_value, context=f"{context}上期电话量", allow_none=True
        )

    _record_check(
        checks,
        "service-inbound-daily-summary"
        if section_label == "呼入"
        else "outbound-daily-summary",
        f"{context}按日合计与周汇总一致",
        f"总量{total}次，接通{answered}次，复算率{float(rate):.6%}。",
    )
    return {
        "daily": daily,
        "total": total,
        "answered": answered,
        "rate": rate,
        "previousRate": previous_rate,
        "previousTotal": previous_total,
    }


def _parse_manual_section(
    matrix: Sequence[Sequence[object]], checks: list[ValidationCheck]
) -> dict[str, Any]:
    context = "“总话量及接通率”人工接通率数据区"
    table = _find_section_table(
        matrix,
        "人工接通率",
        ("呼叫所在日期", "电话呼入总量", "人工接通电话量", "人工接入电话总数", "人工接通率"),
        context=context,
    )
    rows = _section_date_rows(matrix, table)
    if not rows:
        raise WorkbookValidationError(f"{context}没有按日数据。")
    daily: dict[date, dict[str, int | Decimal]] = {}
    for row_index, current_date in rows:
        row = matrix[row_index]
        service_inbound = _parse_nonnegative_int(
            row[table.columns["电话呼入总量"]], context=f"{context}第{row_index + 1}行电话呼入总量"
        )
        answered = _parse_nonnegative_int(
            row[table.columns["人工接通电话量"]], context=f"{context}第{row_index + 1}行人工接通电话量"
        )
        total = _parse_nonnegative_int(
            row[table.columns["人工接入电话总数"]], context=f"{context}第{row_index + 1}行人工接入电话总数"
        )
        provided_rate = _parse_rate(
            row[table.columns["人工接通率"]], context=f"{context}第{row_index + 1}行人工接通率"
        )
        computed_rate = _safe_ratio(answered, total)
        _assert_rate_close(computed_rate, provided_rate, label=f"{context}{current_date}人工接通率")
        daily[current_date] = {
            "serviceInbound": service_inbound,
            "total": total,
            "answered": answered,
            "rate": computed_rate,
        }

    total = sum(int(item["total"]) for item in daily.values())
    answered = sum(int(item["answered"]) for item in daily.values())
    service_inbound = sum(int(item["serviceInbound"]) for item in daily.values())
    rate = _safe_ratio(answered, total)
    total_row = _section_total_row(matrix, table, context=context)
    provided_total = _parse_nonnegative_int(
        matrix[total_row][table.columns["人工接入电话总数"]], context=f"{context}总计人工接入电话总数"
    )
    provided_answered = _parse_nonnegative_int(
        matrix[total_row][table.columns["人工接通电话量"]], context=f"{context}总计人工接通电话量"
    )
    provided_service_inbound = _parse_nonnegative_int(
        matrix[total_row][table.columns["电话呼入总量"]], context=f"{context}总计电话呼入总量"
    )
    provided_rate = _parse_rate(
        matrix[total_row][table.columns["人工接通率"]], context=f"{context}总计人工接通率"
    )
    _assert_equal(total, provided_total, label="人工接入电话量总计")
    _assert_equal(answered, provided_answered, label="人工接通电话量总计")
    _assert_equal(service_inbound, provided_service_inbound, label="人工区电话呼入总量")
    _assert_rate_close(rate, provided_rate, label="人工接通率总计")
    previous_rate = _parse_rate(
        _value_after_label(
            matrix,
            "上期（输入）",
            context=context,
            row_start=total_row + 1,
            row_end=table.end_row,
            column_start=table.start_column,
            column_end=table.end_column,
        ),
        context=f"{context}上期接通率",
        allow_none=True,
    )
    _record_check(
        checks,
        "manual-daily-summary",
        "人工接通按日合计与周汇总一致",
        f"人工接入{total}次，人工接通{answered}次，复算率{float(rate):.6%}。",
    )
    return {
        "daily": daily,
        "total": total,
        "answered": answered,
        "serviceInbound": service_inbound,
        "rate": rate,
        "previousRate": previous_rate,
    }


def _parse_20_second_section(
    matrix: Sequence[Sequence[object]], checks: list[ValidationCheck]
) -> dict[str, Any]:
    context = "“总话量及接通率”20s接通率数据区"
    table = _find_section_table(
        matrix,
        "20s接通率",
        ("呼叫所在日期", "20秒内", "人工接通总数", "20s接通率"),
        context=context,
    )
    rows = _section_date_rows(matrix, table)
    if not rows:
        raise WorkbookValidationError(f"{context}没有按日数据。")
    daily: dict[date, dict[str, int | Decimal]] = {}
    for row_index, current_date in rows:
        row = matrix[row_index]
        within = _parse_nonnegative_int(
            row[table.columns["20秒内"]], context=f"{context}第{row_index + 1}行20秒内"
        )
        denominator = _parse_nonnegative_int(
            row[table.columns["人工接通总数"]], context=f"{context}第{row_index + 1}行人工接通总数"
        )
        provided_rate = _parse_rate(
            row[table.columns["20s接通率"]], context=f"{context}第{row_index + 1}行20s接通率"
        )
        computed_rate = _safe_ratio(within, denominator)
        _assert_rate_close(computed_rate, provided_rate, label=f"{context}{current_date}20秒接通率")
        daily[current_date] = {
            "within": within,
            "denominator": denominator,
            "rate": computed_rate,
        }

    within = sum(int(item["within"]) for item in daily.values())
    denominator = sum(int(item["denominator"]) for item in daily.values())
    rate = _safe_ratio(within, denominator)
    total_row = _section_total_row(matrix, table, context=context)
    provided_within = _parse_nonnegative_int(
        matrix[total_row][table.columns["20秒内"]], context=f"{context}总计20秒内"
    )
    provided_denominator = _parse_nonnegative_int(
        matrix[total_row][table.columns["人工接通总数"]], context=f"{context}总计人工接通总数"
    )
    provided_rate = _parse_rate(
        matrix[total_row][table.columns["20s接通率"]], context=f"{context}总计20s接通率"
    )
    _assert_equal(within, provided_within, label="20秒内接通量总计")
    _assert_equal(denominator, provided_denominator, label="20秒接通率分母总计")
    _assert_rate_close(rate, provided_rate, label="20秒接通率总计")
    previous_rate = _parse_rate(
        _value_after_label(
            matrix,
            "上期（输入）",
            context=context,
            row_start=total_row + 1,
            row_end=table.end_row,
            column_start=table.start_column,
            column_end=table.end_column,
        ),
        context=f"{context}上期接通率",
        allow_none=True,
    )
    _record_check(
        checks,
        "within-20s-recalculated",
        "20秒接通率可由分子和分母复算",
        f"{within} ÷ {denominator} = {float(rate):.6%}，分母为人工接入电话总量。",
    )
    return {
        "daily": daily,
        "within": within,
        "denominator": denominator,
        "rate": rate,
        "previousRate": previous_rate,
    }


def _parse_ai_resolution(
    matrix: Sequence[Sequence[object]],
    *,
    start_date: date,
    end_date: date,
    checks: list[ValidationCheck],
) -> dict[str, Any]:
    required = ("时间", "AI接入会话总数", "全自动解决会话数", "全自动解决会话占比")
    header_row, columns = _find_header(matrix, required, context="“AI全自动化率”工作表")
    daily: dict[date, dict[str, int | Decimal]] = {}
    for row_index in range(header_row + 1, len(matrix)):
        row = matrix[row_index]
        current_date = _parse_date(row[columns["时间"]])
        if current_date is None:
            continue
        sessions = _parse_nonnegative_int(
            row[columns["AI接入会话总数"]], context=f"AI全自动化率第{row_index + 1}行AI接入会话总数"
        )
        resolved = _parse_nonnegative_int(
            row[columns["全自动解决会话数"]], context=f"AI全自动化率第{row_index + 1}行全自动解决会话数"
        )
        provided_rate = _parse_rate(
            row[columns["全自动解决会话占比"]], context=f"AI全自动化率第{row_index + 1}行解决率"
        )
        computed_rate = _safe_ratio(resolved, sessions)
        _assert_rate_close(computed_rate, provided_rate, label=f"{current_date} AI全自动解决率")
        daily[current_date] = {
            "sessions": sessions,
            "resolved": resolved,
            "rate": computed_rate,
        }
    if not daily:
        raise WorkbookValidationError("“AI全自动化率”工作表没有可识别的按日数据。")

    sessions = sum(int(item["sessions"]) for item in daily.values())
    resolved = sum(int(item["resolved"]) for item in daily.values())
    rate = _safe_ratio(resolved, sessions)

    period_rows: list[tuple[date, date, int, int]] = []
    for row_index, row in enumerate(matrix):
        for column_index, value in enumerate(row):
            parsed_period = _parse_period(value, reference_date=end_date)
            if parsed_period is not None:
                period_rows.append((*parsed_period, row_index, column_index))

    current_period = next(
        (item for item in period_rows if item[0] == start_date and item[1] == end_date),
        None,
    )
    if current_period is None:
        raise WorkbookValidationError(
            "“AI全自动化率”工作表未找到与按日数据周期一致的本期汇总行。"
        )
    _, _, current_row, current_column = current_period
    row = matrix[current_row]
    if current_column + 3 >= len(row):
        raise WorkbookValidationError("“AI全自动化率”本期汇总行缺少会话量或解决率。")
    provided_sessions = _parse_nonnegative_int(
        row[current_column + 1], context="AI全自动化率本期汇总AI接入会话总数"
    )
    provided_resolved = _parse_nonnegative_int(
        row[current_column + 2], context="AI全自动化率本期汇总全自动解决会话数"
    )
    provided_rate = _parse_rate(
        row[current_column + 3], context="AI全自动化率本期汇总解决率"
    )
    _assert_equal(sessions, provided_sessions, label="AI接入会话总数")
    _assert_equal(resolved, provided_resolved, label="AI全自动解决会话数")
    _assert_rate_close(rate, provided_rate, label="AI全自动解决率", tolerance=EXACT_TOLERANCE)

    previous_candidates = [item for item in period_rows if item[1] < start_date]
    previous_rate: Decimal | None = None
    if previous_candidates:
        previous_period = max(previous_candidates, key=lambda item: item[1])
        _, _, previous_row, previous_column = previous_period
        previous_row_values = matrix[previous_row]
        if previous_column + 3 < len(previous_row_values):
            previous_rate = _parse_rate(
                previous_row_values[previous_column + 3],
                context="AI全自动化率上期解决率",
                allow_none=True,
            )

    _record_check(
        checks,
        "ai-resolution-recalculated",
        "AI全自动解决率可由会话量复算",
        f"{resolved} ÷ {sessions} = {float(rate):.6%}。",
    )
    return {
        "daily": daily,
        "sessions": sessions,
        "resolved": resolved,
        "rate": rate,
        "previousRate": previous_rate,
    }


def _parse_month(value: object, *, epoch) -> str | None:
    parsed_date: date | None = None
    if isinstance(value, datetime):
        parsed_date = value.date()
    elif isinstance(value, date):
        parsed_date = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            converted = from_excel(value, epoch)
        except (TypeError, ValueError, OverflowError):
            return None
        parsed_date = converted.date() if isinstance(converted, datetime) else converted
    elif isinstance(value, str):
        normalized = value.strip()
        for pattern in ("%Y-%m", "%Y/%m", "%Y.%m", "%Y-%m-%d", "%Y/%m/%d"):
            try:
                parsed_date = datetime.strptime(normalized, pattern).date()
                break
            except ValueError:
                continue
    return None if parsed_date is None else f"{parsed_date.year:04d}-{parsed_date.month:02d}"


def _parse_monthly_ai(matrix: Sequence[Sequence[object]], *, epoch) -> list[dict[str, Any]]:
    points: dict[str, float | None] = {}
    for row_index, row in enumerate(matrix):
        if len(row) < 2:
            continue
        month = _parse_month(row[0], epoch=epoch)
        if month is None:
            continue
        rate = _parse_rate(
            row[1], context=f"AI月度解决率第{row_index + 1}行", allow_none=True
        )
        if month in points:
            raise WorkbookValidationError(f"AI月度解决率存在重复月份：{month}。")
        points[month] = _as_float(rate)
    if not points:
        raise WorkbookValidationError("AI月度解决率工作表没有可识别的月份与解决率。")
    return [{"month": month, "rate": points[month]} for month in sorted(points)]


def _parse_service_export(
    matrix: Sequence[Sequence[object]], *, start_date: date, end_date: date
) -> dict[str, Any]:
    required_headers = ("时间段", "酒店名称", "平均通话时长", "参评数", "好评数")
    header_rows: list[tuple[int, dict[str, int]]] = []
    for row_index, row in enumerate(matrix):
        normalized = [_text(value) for value in row]
        if not all(header in normalized for header in required_headers):
            continue
        columns: dict[str, int] = {}
        for header in required_headers:
            columns[header] = normalized.index(header)
        header_rows.append((row_index, columns))
    if not header_rows:
        raise WorkbookValidationError("“极联云+AI”工作表未找到必要表头。")

    records: list[dict[str, Any]] = []
    for index, (header_row, columns) in enumerate(header_rows):
        end_row = header_rows[index + 1][0] if index + 1 < len(header_rows) else len(matrix)
        for row_index in range(header_row + 1, end_row):
            row = matrix[row_index]
            period = _parse_period(row[columns["时间段"]], reference_date=end_date)
            if period is None:
                continue
            records.append(
                {
                    "start": period[0],
                    "end": period[1],
                    "clientName": _text(row[columns["酒店名称"]]),
                    "averageDuration": _parse_nonnegative_int(
                        row[columns["平均通话时长"]],
                        context=f"极联云+AI第{row_index + 1}行平均通话时长",
                        allow_none=True,
                    ),
                    "responseCount": _parse_nonnegative_int(
                        row[columns["参评数"]],
                        context=f"极联云+AI第{row_index + 1}行参评数",
                        allow_none=True,
                    ),
                    "positiveCount": _parse_nonnegative_int(
                        row[columns["好评数"]],
                        context=f"极联云+AI第{row_index + 1}行好评数",
                        allow_none=True,
                    ),
                }
            )

    current = next(
        (record for record in records if record["start"] == start_date and record["end"] == end_date),
        None,
    )
    if current is None:
        raise WorkbookValidationError("“极联云+AI”工作表未找到与本期日期一致的数据行。")
    if not current["clientName"]:
        raise WorkbookValidationError("“极联云+AI”本期数据中的客户名称为空。")

    previous_candidates = [record for record in records if record["end"] < start_date]
    previous = max(previous_candidates, key=lambda record: record["end"]) if previous_candidates else None
    return {
        **current,
        "previousAverageDuration": None if previous is None else previous["averageDuration"],
        "previousResponseCount": None if previous is None else previous["responseCount"],
        "previousPositiveCount": None if previous is None else previous["positiveCount"],
    }


def _comparison(
    *,
    metric_key: str,
    label: str,
    unit: str,
    current: int | Decimal | None,
    previous: int | Decimal | None,
) -> dict[str, Any]:
    if current is None or previous is None:
        absolute_change = None
        change_rate = None
        direction = "notAvailable"
        display_text = None
    else:
        current_decimal = Decimal(str(current))
        previous_decimal = Decimal(str(previous))
        absolute_change = current_decimal - previous_decimal
        change_rate = None if previous_decimal == 0 else absolute_change / previous_decimal
        if change_rate is None:
            direction = "notAvailable"
            display_text = None
        elif change_rate > 0:
            direction = "up"
            display_text = f"↑{abs(float(change_rate)):.2%}"
        elif change_rate < 0:
            direction = "down"
            display_text = f"↓{abs(float(change_rate)):.2%}"
        else:
            direction = "same"
            display_text = "—"

    def output_value(value: int | Decimal | None) -> int | float | None:
        if value is None:
            return None
        if isinstance(value, int):
            return value
        return float(value)

    return {
        "metricKey": metric_key,
        "label": label,
        "unit": unit,
        "currentValue": output_value(current),
        "previousValue": output_value(previous),
        "absoluteChange": output_value(absolute_change),
        "changeRate": output_value(change_rate),
        "direction": direction,
        "displayText": display_text,
    }


def _rate_change_payload(current: Decimal | None, previous: Decimal | None) -> dict[str, Any]:
    comparison = _comparison(
        metric_key="rate", label="比率", unit="rate", current=current, previous=previous
    )
    return {
        "absoluteChange": comparison["absoluteChange"],
        "changeRate": comparison["changeRate"],
        "direction": comparison["direction"],
        "displayText": comparison["displayText"],
    }


def _require_same_dates(
    expected: Iterable[date],
    actual: Iterable[date],
    *,
    label: str,
) -> None:
    expected_set = set(expected)
    actual_set = set(actual)
    if expected_set != actual_set:
        missing = sorted(expected_set - actual_set)
        extra = sorted(actual_set - expected_set)
        raise DataConsistencyError(
            f"{label}日期范围与“数据汇总”不一致；缺少{[d.isoformat() for d in missing]}，"
            f"多出{[d.isoformat() for d in extra]}。"
        )


def _parse_call_ai_workbook(source: object, checks: list[ValidationCheck]) -> dict[str, Any]:
    workbook = _open_workbook(source, label="AI读取数据表", read_only=True)
    try:
        summary_sheet = _require_sheet(workbook, (MAIN_SUMMARY_SHEET,), file_label="AI读取数据表")
        rate_sheet = _require_sheet(workbook, (CALL_RATE_SHEET,), file_label="AI读取数据表")
        ai_sheet = _require_sheet(workbook, (AI_RESOLUTION_SHEET,), file_label="AI读取数据表")
        service_sheet = _require_sheet(workbook, (SERVICE_EXPORT_SHEET,), file_label="AI读取数据表")
        monthly_sheet = _require_sheet(
            workbook, MONTHLY_AI_SHEET_NAMES, file_label="AI读取数据表"
        )

        summary_matrix = _sheet_matrix(summary_sheet)
        rate_matrix = _sheet_matrix(rate_sheet)
        ai_matrix = _sheet_matrix(ai_sheet)
        service_matrix = _sheet_matrix(service_sheet)
        monthly_matrix = _sheet_matrix(monthly_sheet)

        overview_daily, overview_totals, total_inbound, previous_total_inbound = (
            _parse_data_summary(summary_matrix, checks)
        )
        start_date = min(overview_daily)
        end_date = max(overview_daily)
        expected_days = (end_date - start_date).days + 1
        if len(overview_daily) != expected_days:
            raise DataConsistencyError(
                f"本期日期范围{start_date.isoformat()}至{end_date.isoformat()}存在缺失日期。"
            )

        inbound = _parse_volume_rate_section(
            rate_matrix,
            section_label="呼入",
            total_header="总话量",
            answered_header="接通",
            rate_header="接通率",
            context="“总话量及接通率”呼入数据区",
            checks=checks,
        )
        manual = _parse_manual_section(rate_matrix, checks)
        outbound = _parse_volume_rate_section(
            rate_matrix,
            section_label="呼出",
            total_header="总话量",
            answered_header="接通",
            rate_header="接通率",
            context="“总话量及接通率”呼出数据区",
            checks=checks,
        )
        within20 = _parse_20_second_section(rate_matrix, checks)
        ai = _parse_ai_resolution(
            ai_matrix, start_date=start_date, end_date=end_date, checks=checks
        )

        for label, dates in (
            ("400服务中心呼入数据", inbound["daily"].keys()),
            ("人工接通数据", manual["daily"].keys()),
            ("呼出数据", outbound["daily"].keys()),
            ("20秒接通率数据", within20["daily"].keys()),
            ("AI全自动解决率数据", ai["daily"].keys()),
        ):
            _require_same_dates(overview_daily.keys(), dates, label=label)

        _assert_equal(inbound["total"], manual["serviceInbound"], label="服务中心呼入量跨数据区")
        _assert_equal(manual["total"], within20["denominator"], label="20秒接通率人工分母")
        for current_date in sorted(overview_daily):
            _assert_equal(
                inbound["daily"][current_date]["total"],
                manual["daily"][current_date]["serviceInbound"],
                label=f"{current_date}服务中心呼入量跨数据区",
            )
            _assert_equal(
                manual["daily"][current_date]["total"],
                within20["daily"][current_date]["denominator"],
                label=f"{current_date}20秒接通率人工分母",
            )

        _record_check(
            checks,
            "date-range-aligned",
            "所有按日数据日期范围一致",
            f"{start_date.isoformat()}至{end_date.isoformat()}，共{len(overview_daily)}天。",
        )
        _record_check(
            checks,
            "cross-section-denominators",
            "跨数据区呼入量与20秒分母一致",
            f"服务中心呼入{inbound['total']}次，20秒接通率人工分母{within20['denominator']}次。",
        )

        service_export = _parse_service_export(
            service_matrix, start_date=start_date, end_date=end_date
        )
        monthly_trend = _parse_monthly_ai(monthly_matrix, epoch=workbook.epoch)

        daily_trend: list[dict[str, Any]] = []
        for current_date in sorted(overview_daily):
            overview = overview_daily[current_date]
            inbound_day = inbound["daily"][current_date]
            manual_day = manual["daily"][current_date]
            outbound_day = outbound["daily"][current_date]
            daily_trend.append(
                {
                    "date": current_date.isoformat(),
                    "totalInboundCalls": overview["switchboardExternalInboundCalls"]
                    + overview["inbound400Calls"],
                    "switchboardExternalInboundCalls": overview["switchboardExternalInboundCalls"],
                    "inbound400Calls": overview["inbound400Calls"],
                    "serviceCenterInboundCalls": inbound_day["total"],
                    "serviceCenterAnsweredCalls": inbound_day["answered"],
                    "overallInboundAnswerRate": _as_float(inbound_day["rate"]),
                    "manualInboundCalls": manual_day["total"],
                    "manualAnsweredCalls": manual_day["answered"],
                    "manualAnswerRate": _as_float(manual_day["rate"]),
                    "outboundCalls": outbound_day["total"],
                    "outboundAnsweredCalls": outbound_day["answered"],
                    "outboundAnswerRate": _as_float(outbound_day["rate"]),
                }
            )

        summary = {
            "totalInboundCalls": total_inbound,
            "switchboardExternalInboundCalls": overview_totals["switchboardExternalInboundCalls"],
            "inbound400Calls": overview_totals["inbound400Calls"],
            "transferTo400ServiceCenterCalls": overview_totals[
                "transferTo400ServiceCenterCalls"
            ],
            "transferToOfficeExtensionCalls": overview_totals[
                "transferToOfficeExtensionCalls"
            ],
            "afterHoursTransferToLogisticsCalls": overview_totals[
                "afterHoursTransferToLogisticsCalls"
            ],
            "hangupAfterWelcomeCalls": overview_totals["hangupAfterWelcomeCalls"],
            "serviceCenterInboundCalls": inbound["total"],
            "serviceCenterAnsweredCalls": inbound["answered"],
            "overallInboundAnswerRate": _as_float(inbound["rate"]),
            "manualInboundCalls": manual["total"],
            "manualAnsweredCalls": manual["answered"],
            "manualAnswerRate": _as_float(manual["rate"]),
            "outboundCalls": outbound["total"],
            "outboundAnsweredCalls": outbound["answered"],
            "outboundAnswerRate": _as_float(outbound["rate"]),
            "averageCallDurationSeconds": service_export["averageDuration"],
        }

        comparisons = [
            _comparison(
                metric_key="totalInboundCalls",
                label="总呼入电话量",
                unit="count",
                current=total_inbound,
                previous=previous_total_inbound,
            ),
            _comparison(
                metric_key="serviceCenterInboundCalls",
                label="400服务中心呼入量",
                unit="count",
                current=inbound["total"],
                previous=inbound["previousTotal"],
            ),
            _comparison(
                metric_key="overallInboundAnswerRate",
                label="400服务中心整体接通率",
                unit="rate",
                current=inbound["rate"],
                previous=inbound["previousRate"],
            ),
            _comparison(
                metric_key="manualAnswerRate",
                label="人工接通率",
                unit="rate",
                current=manual["rate"],
                previous=manual["previousRate"],
            ),
            _comparison(
                metric_key="averageCallDurationSeconds",
                label="平均通话时长",
                unit="seconds",
                current=service_export["averageDuration"],
                previous=service_export["previousAverageDuration"],
            ),
            _comparison(
                metric_key="outboundCalls",
                label="呼出电话量",
                unit="count",
                current=outbound["total"],
                previous=outbound["previousTotal"],
            ),
            _comparison(
                metric_key="outboundAnswerRate",
                label="呼出接通率",
                unit="rate",
                current=outbound["rate"],
                previous=outbound["previousRate"],
            ),
        ]

        within20_change = _rate_change_payload(within20["rate"], within20["previousRate"])
        answer_within_20_seconds = {
            "within20SecondsCalls": within20["within"],
            "denominatorManualCalls": within20["denominator"],
            "currentRate": _as_float(within20["rate"]),
            "previousRate": _as_float(within20["previousRate"]),
            **within20_change,
            "dailyTrend": [
                {
                    "date": current_date.isoformat(),
                    "within20SecondsCalls": within20["daily"][current_date]["within"],
                    "denominatorManualCalls": within20["daily"][current_date]["denominator"],
                    "rate": _as_float(within20["daily"][current_date]["rate"]),
                }
                for current_date in sorted(within20["daily"])
            ],
        }

        ai_change = _rate_change_payload(ai["rate"], ai["previousRate"])
        ai_auto_resolution = {
            "aiSessions": ai["sessions"],
            "fullyResolvedSessions": ai["resolved"],
            "currentRate": _as_float(ai["rate"]),
            "previousRate": _as_float(ai["previousRate"]),
            **ai_change,
            "dailyTrend": [
                {
                    "date": current_date.isoformat(),
                    "aiSessions": ai["daily"][current_date]["sessions"],
                    "fullyResolvedSessions": ai["daily"][current_date]["resolved"],
                    "rate": _as_float(ai["daily"][current_date]["rate"]),
                }
                for current_date in sorted(ai["daily"])
            ],
            "monthlyTrend": monthly_trend,
        }

        return {
            "clientName": service_export["clientName"],
            "startDate": start_date,
            "endDate": end_date,
            "callOverview": {
                "summary": summary,
                "dailyTrend": daily_trend,
                "weekOverWeek": comparisons,
            },
            "answerWithin20Seconds": answer_within_20_seconds,
            "satisfaction": {
                "responseCount": service_export["responseCount"],
                "positiveCount": service_export["positiveCount"],
                "positiveRate": _as_float(_safe_ratio(
                    service_export["positiveCount"],
                    service_export["responseCount"],
                )),
                "previousResponseCount": service_export["previousResponseCount"],
                "previousPositiveCount": service_export["previousPositiveCount"],
                "previousPositiveRate": _as_float(_safe_ratio(
                    service_export["previousPositiveCount"],
                    service_export["previousResponseCount"],
                )) if (
                    service_export["previousPositiveCount"] is not None
                    and service_export["previousResponseCount"] is not None
                ) else None,
            },
            "aiAutoResolution": ai_auto_resolution,
        }
    finally:
        workbook.close()


def _parse_rank_change(value: object, *, rank: int, row_number: int) -> dict[str, Any]:
    raw = None if value is None else str(value)
    normalized = "" if raw is None else raw.strip()
    if rank > 20:
        if normalized not in ("", "—", "-"):
            raise DataConsistencyError(
                f"Top意图排行第{row_number}行排名为{rank}，排名变化必须为空或“—”，实际为{raw!r}。"
            )
        return {
            "type": "notApplicable",
            "value": None,
            "displayText": "—" if normalized in ("—", "-") else None,
        }

    if normalized in ("—", "-"):
        return {"type": "same", "value": 0, "displayText": "—"}
    if normalized == "新上榜":
        return {"type": "new", "value": None, "displayText": normalized}
    match = re.fullmatch(r"([↑↓])(\d+)", normalized)
    if match:
        return {
            "type": "up" if match.group(1) == "↑" else "down",
            "value": int(match.group(2)),
            "displayText": normalized,
        }
    raise WorkbookValidationError(
        f"Top意图排行第{row_number}行排名变化格式无效：{value!r}。"
    )


def parse_hot_intent_workbook(
    source: object, *, checks: list[ValidationCheck] | None = None
) -> dict[str, Any]:
    """读取并严格校验热门意图成品Excel。"""

    local_checks = checks if checks is not None else []
    workbook = _open_workbook(source, label="热门意图Excel", read_only=True)
    try:
        sheet = _require_sheet(workbook, (HOT_INTENT_SHEET,), file_label="热门意图Excel")
        matrix = _sheet_matrix(sheet)
        required = ("本周排名", "意图名称", "命中次数", "占比", "排名变化")
        header_row, columns = _find_header(matrix, required, context="“Top意图排行”工作表")

        summary_total: int | None = None
        summary_count: int | None = None
        summary_pattern = re.compile(
            r"清洗后总命中次数\s*[：:]\s*([\d,]+).*有效意图数\s*[：:]\s*([\d,]+)"
        )
        for row in matrix:
            for value in row:
                if not isinstance(value, str):
                    continue
                match = summary_pattern.search(value)
                if match:
                    summary_total = int(match.group(1).replace(",", ""))
                    summary_count = int(match.group(2).replace(",", ""))
                    break
            if summary_total is not None:
                break
        if summary_total is None or summary_count is None:
            raise WorkbookValidationError(
                "“Top意图排行”工作表未找到清洗后总命中次数和有效意图数。"
            )

        items: list[dict[str, Any]] = []
        for row_index in range(header_row + 1, len(matrix)):
            row = matrix[row_index]
            rank_value = row[columns["本周排名"]]
            if rank_value is None or (isinstance(rank_value, str) and not rank_value.strip()):
                continue
            rank = _parse_nonnegative_int(
                rank_value, context=f"Top意图排行第{row_index + 1}行本周排名"
            )
            if rank is None or rank < 1:
                raise WorkbookValidationError(
                    f"Top意图排行第{row_index + 1}行本周排名必须从1开始。"
                )
            intent_value = row[columns["意图名称"]]
            if intent_value is None or not str(intent_value).strip():
                raise WorkbookValidationError(f"Top意图排行第{row_index + 1}行意图名称为空。")
            hit_count = _parse_nonnegative_int(
                row[columns["命中次数"]], context=f"Top意图排行第{row_index + 1}行命中次数"
            )
            share = _parse_rate(
                row[columns["占比"]], context=f"Top意图排行第{row_index + 1}行占比"
            )
            items.append(
                {
                    "rank": rank,
                    "intentName": str(intent_value),
                    "hitCount": hit_count,
                    "share": _as_float(share),
                    "_shareDecimal": share,
                    "rankChange": _parse_rank_change(
                        row[columns["排名变化"]], rank=rank, row_number=row_index + 1
                    ),
                }
            )

        ranks = [item["rank"] for item in items]
        expected_ranks = list(range(1, len(items) + 1))
        if ranks != expected_ranks:
            raise DataConsistencyError(
                "Top意图排行必须按本周排名从1开始连续排列，不能缺号、重复或乱序。"
            )
        if len(items) < 20 or ranks[:20] != list(range(1, 21)):
            raise DataConsistencyError("Top20必须正好包含本周排名1至20的20条记录。")

        calculated_total = sum(item["hitCount"] for item in items)
        _assert_equal(calculated_total, summary_total, label="热门意图命中次数合计")
        _assert_equal(len(items), summary_count, label="热门意图有效意图数")
        for item in items:
            computed_share = _safe_ratio(item["hitCount"], calculated_total)
            _assert_rate_close(
                computed_share,
                item["_shareDecimal"],
                label=f"意图“{item['intentName']}”占比",
            )

        top20 = items[:20]
        top3 = items[:3]
        tail = items[20:]
        top20_hits = sum(item["hitCount"] for item in top20)
        tail_hits = sum(item["hitCount"] for item in tail)
        _assert_equal(top20_hits + tail_hits, calculated_total, label="Top20与长尾命中次数")

        for item in items:
            item.pop("_shareDecimal", None)
        _record_check(
            local_checks,
            "hot-intent-top20",
            "Top20排名完整",
            "已确认排名1至20连续且正好20条。",
        )
        _record_check(
            local_checks,
            "hot-intent-total-reconciled",
            "热门意图命中合计与Excel汇总一致",
            f"Top20命中{top20_hits}次，长尾命中{tail_hits}次，合计{calculated_total}次。",
        )
        _record_check(
            local_checks,
            "hot-intent-count-reconciled",
            "有效意图数与明细一致",
            f"有效意图共{len(items)}条，长尾{len(tail)}条。",
        )
        return {
            "totalValidIntentCount": len(items),
            "totalHitCount": calculated_total,
            "top20": top20,
            "top3": top3,
            "longTail": {
                "startRank": 21,
                "intentCount": len(tail),
                "hitCount": tail_hits,
                "share": _as_float(_safe_ratio(tail_hits, calculated_total)),
                "items": tail,
            },
        }
    finally:
        workbook.close()


def _merged_cell_value(sheet, row: int, column: int) -> object:
    value = sheet.cell(row=row, column=column).value
    if value is not None:
        return value
    for merged_range in sheet.merged_cells.ranges:
        if (
            merged_range.min_row <= row <= merged_range.max_row
            and merged_range.min_col <= column <= merged_range.max_col
        ):
            return sheet.cell(
                row=merged_range.min_row, column=merged_range.min_col
            ).value
    return None


def _optional_header(normalized: Sequence[str], keyword: str) -> int | None:
    return next((index for index, value in enumerate(normalized) if keyword in value), None)


def _knowledge_marker_columns(normalized: Sequence[str]) -> tuple[int, ...]:
    """Return every existing status/remark column that can carry change markers."""

    keywords = ("状态", "备注", "变更标记")
    return tuple(
        index
        for index, value in enumerate(normalized)
        if any(keyword in value for keyword in keywords)
    )


def parse_knowledge_base_workbook(
    source: object, *, checks: list[ValidationCheck] | None = None
) -> dict[str, Any]:
    """读取知识库全集，保留原始问题、原始答案和源文件顺序。"""

    local_checks = checks if checks is not None else []
    workbook = _open_workbook(source, label="AI知识库Excel", read_only=False)
    try:
        selected_sheet = None
        header_row = None
        columns: dict[str, Any] | None = None
        for sheet in workbook.worksheets:
            matrix = _sheet_matrix(sheet)
            try:
                candidate_row, candidate_columns = _find_header(
                    matrix, ("意图名称", "回复答案"), context=f"工作表“{sheet.title}”"
                )
            except WorkbookValidationError:
                continue
            selected_sheet = sheet
            header_row = candidate_row
            normalized = [_text(value) for value in matrix[candidate_row]]
            marker_columns = _knowledge_marker_columns(normalized)
            status_column = _optional_header(normalized, "状态")
            change_marker_column = _optional_header(normalized, "变更标记")
            columns = {
                **candidate_columns,
                "序号": normalized.index("序号") if "序号" in normalized else -1,
                "状态": (
                    status_column
                    if status_column is not None
                    else change_marker_column
                ),
                "备注": _optional_header(normalized, "备注"),
                "标记列": marker_columns,
            }
            break
        if selected_sheet is None or header_row is None or columns is None:
            raise WorkbookValidationError(
                "AI知识库Excel未找到同时包含“意图名称”和“回复答案”的工作表。"
            )

        items: list[dict[str, Any]] = []
        for row_number in range(header_row + 2, selected_sheet.max_row + 1):
            question_value = selected_sheet.cell(
                row=row_number, column=columns["意图名称"] + 1
            ).value
            if question_value is None or (isinstance(question_value, str) and not question_value.strip()):
                continue

            sequence_column = columns["序号"]
            sequence_value = (
                None
                if sequence_column is None or sequence_column < 0
                else selected_sheet.cell(row=row_number, column=sequence_column + 1).value
            )
            sequence_number = _parse_nonnegative_int(
                sequence_value,
                context=f"知识库第{row_number}行序号",
                allow_none=True,
            )
            if sequence_number == 0:
                raise WorkbookValidationError(f"知识库第{row_number}行序号必须大于0。")

            answer_value = _merged_cell_value(
                selected_sheet, row_number, columns["回复答案"] + 1
            )
            status_column = columns["状态"]
            remark_column = columns["备注"]
            status_value = (
                None
                if status_column is None
                else selected_sheet.cell(row=row_number, column=status_column + 1).value
            )
            remark_value = (
                None
                if remark_column is None
                else selected_sheet.cell(row=row_number, column=remark_column + 1).value
            )
            status = None if status_value is None else str(status_value)
            remark = None if remark_value is None else str(remark_value)
            marker_text = "\n".join(
                str(value)
                for column in columns["标记列"]
                if (
                    value := _merged_cell_value(
                        selected_sheet, row_number, int(column) + 1
                    )
                )
                is not None
            )
            items.append(
                {
                    "sequenceNumber": sequence_number,
                    "originalQuestion": str(question_value),
                    "originalAnswer": None if answer_value is None else str(answer_value),
                    "status": status,
                    "remark": remark,
                    "isNew": "新增" in marker_text,
                    "isAdjusted": "调整" in marker_text,
                }
            )

        if not items:
            raise WorkbookValidationError("AI知识库Excel没有有效的“意图名称”数据行。")
        new_count = sum(1 for item in items if item["isNew"])
        adjusted_count = sum(1 for item in items if item["isAdjusted"])
        effective_rows = sum(
            1
            for row_number in range(header_row + 2, selected_sheet.max_row + 1)
            if (
                selected_sheet.cell(row=row_number, column=columns["意图名称"] + 1).value
                is not None
                and _text(
                    selected_sheet.cell(
                        row=row_number, column=columns["意图名称"] + 1
                    ).value
                )
            )
        )
        _assert_equal(len(items), effective_rows, label="知识库有效条目数")
        _record_check(
            local_checks,
            "knowledge-base-count",
            "知识库条数与有效数据行一致",
            f"有效知识库条目{len(items)}条，新增{new_count}条，调整{adjusted_count}条。",
        )
        return {
            "totalEntries": len(items),
            "newEntryCount": new_count,
            "adjustedEntryCount": adjusted_count,
            "items": items,
        }
    finally:
        workbook.close()


def normalize_new_questions(new_questions: Sequence[str] | str | None) -> list[str]:
    """把外部输入规范为按原顺序排列的非空问题列表。"""

    if new_questions is None:
        return []
    if isinstance(new_questions, str):
        candidates = new_questions.splitlines()
    else:
        candidates = list(new_questions)
    normalized: list[str] = []
    for index, value in enumerate(candidates, start=1):
        if not isinstance(value, str):
            raise WorkbookValidationError(f"本期新增问题第{index}项必须是文本。")
        stripped = value.strip()
        if stripped:
            normalized.append(stripped)
    return normalized


def _load_schema(schema_path: str | Path) -> dict[str, Any]:
    path = Path(schema_path)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ReportSchemaValidationError(f"report-data Schema无法读取：{path}。") from exc
    if not isinstance(payload, dict):
        raise ReportSchemaValidationError("report-data Schema顶层必须是JSON对象。")
    return payload


def _schema_types_match(value: object, expected: str | Sequence[str]) -> bool:
    expected_types = [expected] if isinstance(expected, str) else list(expected)
    for type_name in expected_types:
        if type_name == "null" and value is None:
            return True
        if type_name == "object" and isinstance(value, dict):
            return True
        if type_name == "array" and isinstance(value, list):
            return True
        if type_name == "string" and isinstance(value, str):
            return True
        if type_name == "boolean" and isinstance(value, bool):
            return True
        if type_name == "integer" and isinstance(value, int) and not isinstance(value, bool):
            return True
        if type_name == "number" and isinstance(value, (int, float)) and not isinstance(value, bool):
            return math.isfinite(float(value))
    return False


def _validate_schema_subset(
    value: object,
    schema: Mapping[str, Any],
    *,
    root_schema: Mapping[str, Any],
    path: str = "$",
) -> None:
    """校验当前Schema使用的Draft 2020-12关键字，无第三方依赖也可运行。"""

    if "$ref" in schema:
        reference = schema["$ref"]
        if not isinstance(reference, str) or not reference.startswith("#/"):
            raise ReportSchemaValidationError(f"Schema包含不支持的引用：{reference!r}。")
        target: object = root_schema
        for token in reference[2:].split("/"):
            token = token.replace("~1", "/").replace("~0", "~")
            if not isinstance(target, Mapping) or token not in target:
                raise ReportSchemaValidationError(f"Schema引用不存在：{reference}。")
            target = target[token]
        if not isinstance(target, Mapping):
            raise ReportSchemaValidationError(f"Schema引用不是对象：{reference}。")
        _validate_schema_subset(value, target, root_schema=root_schema, path=path)

    expected_type = schema.get("type")
    if expected_type is not None and not _schema_types_match(value, expected_type):
        raise ReportSchemaValidationError(
            f"{path}类型不符合Schema，期望{expected_type}，实际为{type(value).__name__}。"
        )
    if value is None:
        return
    if "const" in schema and value != schema["const"]:
        raise ReportSchemaValidationError(f"{path}必须等于{schema['const']!r}。")
    if "enum" in schema and value not in schema["enum"]:
        raise ReportSchemaValidationError(f"{path}不在允许值{schema['enum']}中。")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < int(schema["minLength"]):
            raise ReportSchemaValidationError(f"{path}长度小于Schema要求。")
        if "pattern" in schema and re.fullmatch(str(schema["pattern"]), value) is None:
            raise ReportSchemaValidationError(f"{path}不符合格式{schema['pattern']}。")
        if schema.get("format") == "date":
            try:
                date.fromisoformat(value)
            except ValueError:
                raise ReportSchemaValidationError(f"{path}不是有效的ISO日期。") from None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        numeric = float(value)
        if "minimum" in schema and numeric < float(schema["minimum"]):
            raise ReportSchemaValidationError(f"{path}小于最小值{schema['minimum']}。")
        if "maximum" in schema and numeric > float(schema["maximum"]):
            raise ReportSchemaValidationError(f"{path}大于最大值{schema['maximum']}。")
    if isinstance(value, list):
        if "maxItems" in schema and len(value) > int(schema["maxItems"]):
            raise ReportSchemaValidationError(f"{path}元素数量超过{schema['maxItems']}。")
        item_schema = schema.get("items")
        if isinstance(item_schema, Mapping):
            for index, item in enumerate(value):
                _validate_schema_subset(
                    item,
                    item_schema,
                    root_schema=root_schema,
                    path=f"{path}[{index}]",
                )
    if isinstance(value, dict):
        required = schema.get("required", [])
        for key in required:
            if key not in value:
                raise ReportSchemaValidationError(f"{path}缺少必需字段“{key}”。")
        properties = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            extras = set(value) - set(properties)
            if extras:
                raise ReportSchemaValidationError(
                    f"{path}包含Schema未定义字段：{sorted(extras)}。"
                )
        for key, child_schema in properties.items():
            if key in value and isinstance(child_schema, Mapping):
                _validate_schema_subset(
                    value[key],
                    child_schema,
                    root_schema=root_schema,
                    path=f"{path}.{key}",
                )


def validate_report_data(
    report_data: Mapping[str, Any], *, schema_path: str | Path = DEFAULT_SCHEMA_PATH
) -> None:
    """使用JSON Schema校验report-data；环境无jsonschema包时使用等价内置校验器。"""

    schema = _load_schema(schema_path)
    try:
        from jsonschema import Draft202012Validator, FormatChecker  # type: ignore[import-not-found]
    except ImportError:
        _validate_schema_subset(report_data, schema, root_schema=schema)
        return

    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    errors = sorted(validator.iter_errors(report_data), key=lambda item: list(item.path))
    if errors:
        error = errors[0]
        location = "$" + "".join(
            f"[{part}]" if isinstance(part, int) else f".{part}" for part in error.path
        )
        raise ReportSchemaValidationError(f"{location}不符合Schema：{error.message}")


def build_report_data_with_checks(
    call_ai_excel: object,
    hot_intent_excel: object,
    knowledge_base_excel: object,
    new_questions: Sequence[str] | str | None = None,
    *,
    schema_path: str | Path = DEFAULT_SCHEMA_PATH,
) -> ReportDataBuildResult:
    """构建并校验report-data，同时返回通过的校验清单。"""

    checks: list[ValidationCheck] = []
    call_data = _parse_call_ai_workbook(call_ai_excel, checks)
    hot_intents = parse_hot_intent_workbook(hot_intent_excel, checks=checks)
    knowledge_base = parse_knowledge_base_workbook(knowledge_base_excel, checks=checks)
    normalized_questions = normalize_new_questions(new_questions)

    start_date: date = call_data["startDate"]
    end_date: date = call_data["endDate"]
    report_data: dict[str, Any] = {
        "schemaVersion": "1.1.0",
        "basicInfo": {
            "clientName": call_data["clientName"],
            "reportPeriod": {
                "startDate": start_date.isoformat(),
                "endDate": end_date.isoformat(),
                "displayText": _format_period(start_date, end_date),
            },
            "sourceFiles": {
                "mainDataWorkbook": _source_name(call_ai_excel),
                "hotIntentWorkbook": _source_name(hot_intent_excel),
                "knowledgeBaseWorkbook": _source_name(knowledge_base_excel),
            },
        },
        "callOverview": call_data["callOverview"],
        "answerWithin20Seconds": call_data["answerWithin20Seconds"],
        "satisfaction": call_data["satisfaction"],
        "aiAutoResolution": call_data["aiAutoResolution"],
        "hotIntents": hot_intents,
        "knowledgeBase": knowledge_base,
        "newQuestions": normalized_questions,
    }

    _record_check(
        checks,
        "new-questions-external-only",
        "本期新增问题仅使用外部输入",
        f"收到{len(normalized_questions)}条外部新增问题；未从Excel或历史HTML提取。",
    )
    _record_check(
        checks,
        "html-not-used",
        "未使用历史HTML补充业务数据",
        "构建入口只接收三个Excel和本期新增问题，不接受HTML输入。",
    )
    validate_report_data(report_data, schema_path=schema_path)
    _record_check(
        checks,
        "schema-valid",
        "report-data Schema验证通过",
        f"已通过{Path(schema_path).name}校验。",
    )
    return ReportDataBuildResult(data=report_data, checks=tuple(checks))


def build_report_data(
    call_ai_excel: object,
    hot_intent_excel: object,
    knowledge_base_excel: object,
    new_questions: Sequence[str] | str | None = None,
    *,
    schema_path: str | Path = DEFAULT_SCHEMA_PATH,
) -> dict[str, Any]:
    """统一入口：返回符合Schema的结构化report-data。"""

    return build_report_data_with_checks(
        call_ai_excel,
        hot_intent_excel,
        knowledge_base_excel,
        new_questions,
        schema_path=schema_path,
    ).data


def write_report_data(
    call_ai_excel: object,
    hot_intent_excel: object,
    knowledge_base_excel: object,
    output_path: str | Path,
    new_questions: Sequence[str] | str | None = None,
    *,
    schema_path: str | Path = DEFAULT_SCHEMA_PATH,
) -> ReportDataBuildResult:
    """构建、校验并以UTF-8 JSON写入指定路径。"""

    result = build_report_data_with_checks(
        call_ai_excel,
        hot_intent_excel,
        knowledge_base_excel,
        new_questions,
        schema_path=schema_path,
    )
    destination = Path(output_path)
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            json.dumps(result.data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except (OSError, UnicodeError) as exc:
        raise ReportDataWriteError(f"report-data.json无法写入：{destination}。") from exc
    return result


__all__ = [
    "DEFAULT_SCHEMA_PATH",
    "DataConsistencyError",
    "ReportDataBuildError",
    "ReportDataBuildResult",
    "ReportDataWriteError",
    "ReportSchemaValidationError",
    "ValidationCheck",
    "WorkbookReadError",
    "WorkbookValidationError",
    "build_report_data",
    "build_report_data_with_checks",
    "normalize_new_questions",
    "parse_hot_intent_workbook",
    "parse_knowledge_base_workbook",
    "validate_report_data",
    "write_report_data",
]
