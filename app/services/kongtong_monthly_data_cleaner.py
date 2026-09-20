"""Read and normalize Kongtong's four monthly operational workbooks.

This module is intentionally independent from the Tongren weekly call-detail
pipeline.  Kongtong's call inputs are already daily aggregates, while its IM
input is a conversation-level export that must be aggregated locally.
"""

from __future__ import annotations

import hashlib
import math
import re
from calendar import monthrange
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from openpyxl.utils.datetime import from_excel

from app.services.excel_compat import load_excel_workbook


SCHEMA_VERSION = "1.0.0"
CUSTOMER_ID = "kongtong"
REPORT_TYPE = "monthly"

INBOUND_SHEET = "呼入统计报表"
OUTBOUND_SHEET = "呼出统计报表"
AI_SHEET = "统计详情"
IM_SHEET = "会话详单报表"

INBOUND_FIELDS = ("时间", "呼入总量", "接通总量", "30秒内接通")
OUTBOUND_FIELDS = ("时间", "外呼总量", "外呼成功数", "外呼失败数")
AI_FIELDS = ("时间", "AI接入会话总数", "全自动解决会话数")
IM_FIELDS = ("会话标识", "会话类型", "会话创建时间")


class KongtongMonthlyDataError(Exception):
    """Base error for Kongtong monthly data cleaning."""


class KongtongMonthlyDataValidationError(KongtongMonthlyDataError):
    """The source workbooks cannot produce a trustworthy monthly dataset."""

    def __init__(self, errors: Sequence[Mapping[str, Any]]):
        self.errors = tuple(dict(item) for item in errors)
        message = "；".join(str(item.get("message") or "数据校验失败") for item in self.errors)
        super().__init__(message)


def _error(code: str, message: str, *, source: str, **details: Any) -> dict[str, Any]:
    return {"code": code, "message": message, "source": source, **details}


def _warning(code: str, message: str, *, source: str, **details: Any) -> dict[str, Any]:
    return {"code": code, "message": message, "source": source, **details}


def _period_dates(period_key: object) -> tuple[str, list[date]]:
    normalized = str(period_key or "").strip()
    match = re.fullmatch(r"(20\d{2})-(0[1-9]|1[0-2])", normalized)
    if not match:
        raise KongtongMonthlyDataValidationError(
            [_error("INVALID_PERIOD_KEY", "period_key必须使用YYYY-MM格式。", source="period")]
        )
    year, month = int(match.group(1)), int(match.group(2))
    dates = [date(year, month, day) for day in range(1, monthrange(year, month)[1] + 1)]
    return normalized, dates


def _text(value: object) -> str:
    return "" if value is None else str(value).strip()


def _parse_date(value: object, *, source: str, row: int, field: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, bool):
        value = None
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        try:
            parsed = from_excel(value)
        except (TypeError, ValueError, OverflowError):
            parsed = None
        if isinstance(parsed, datetime):
            return parsed.date()
        if isinstance(parsed, date):
            return parsed
    text = _text(value)
    for pattern in ("%Y-%m-%d", "%Y/%m/%d", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    raise KongtongMonthlyDataValidationError(
        [
            _error(
                "INVALID_DATE",
                f"{source}第{row}行字段“{field}”不是有效日期。",
                source=source,
                row=row,
                field=field,
            )
        ]
    )


def _nonnegative_int(value: object, *, source: str, row: int, field: str) -> int:
    if value is None or isinstance(value, bool):
        valid = False
        number = 0.0
    else:
        try:
            number = float(str(value).strip())
            valid = math.isfinite(number) and number >= 0 and number.is_integer()
        except (TypeError, ValueError):
            valid = False
            number = 0.0
    if not valid:
        raise KongtongMonthlyDataValidationError(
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
    return int(number)


def _ratio(numerator: int, denominator: int) -> float | None:
    return None if denominator == 0 else numerator / denominator


def _header_map(sheet: Any, *, source: str) -> dict[str, int]:
    headers = [_text(cell.value) for cell in sheet[1]]
    mapping: dict[str, int] = {}
    duplicates: list[str] = []
    for index, header in enumerate(headers):
        if not header:
            continue
        if header in mapping:
            duplicates.append(header)
        else:
            mapping[header] = index
    if duplicates:
        duplicate_text = "、".join(sorted(set(duplicates)))
        raise KongtongMonthlyDataValidationError(
            [_error("DUPLICATE_HEADER", f"{source}存在重复表头：{duplicate_text}。", source=source)]
        )
    return mapping


def _require_fields(mapping: Mapping[str, int], fields: Iterable[str], *, source: str) -> None:
    missing = [field for field in fields if field not in mapping]
    if missing:
        raise KongtongMonthlyDataValidationError(
            [
                _error(
                    "MISSING_REQUIRED_FIELDS",
                    f"{source}缺少核心字段：{'、'.join(missing)}。",
                    source=source,
                    fields=missing,
                )
            ]
        )


def _require_sheet(workbook: Any, sheet_name: str, *, source: str) -> Any:
    if sheet_name not in workbook.sheetnames:
        raise KongtongMonthlyDataValidationError(
            [
                _error(
                    "MISSING_REQUIRED_SHEET",
                    f"{source}缺少工作表“{sheet_name}”。",
                    source=source,
                    sheet_name=sheet_name,
                )
            ]
        )
    return workbook[sheet_name]


def _row_value(row: Sequence[Any], mapping: Mapping[str, int], field: str) -> object:
    index = mapping[field]
    return row[index].value if index < len(row) else None


def _validate_month(current: date, *, period_key: str, source: str, row: int) -> None:
    if current.strftime("%Y-%m") != period_key:
        raise KongtongMonthlyDataValidationError(
            [
                _error(
                    "DATE_OUTSIDE_PERIOD",
                    f"{source}第{row}行日期{current.isoformat()}不属于目标月份{period_key}。",
                    source=source,
                    row=row,
                    date=current.isoformat(),
                    period_key=period_key,
                )
            ]
        )


def _read_daily_aggregate(
    source_file: object,
    *,
    source: str,
    sheet_name: str,
    required_fields: Sequence[str],
    period_key: str,
    period_dates: Sequence[date],
    count_fields: Sequence[str],
) -> dict[date, dict[str, int]]:
    workbook = load_excel_workbook(source_file, read_only=True, data_only=True)
    try:
        sheet = _require_sheet(workbook, sheet_name, source=source)
        mapping = _header_map(sheet, source=source)
        _require_fields(mapping, required_fields, source=source)
        records: dict[date, dict[str, int]] = {}
        for row_number, row in enumerate(sheet.iter_rows(min_row=2), start=2):
            if all(_text(cell.value) == "" for cell in row):
                continue
            current = _parse_date(
                _row_value(row, mapping, "时间"), source=source, row=row_number, field="时间"
            )
            _validate_month(current, period_key=period_key, source=source, row=row_number)
            if current in records:
                raise KongtongMonthlyDataValidationError(
                    [
                        _error(
                            "DUPLICATE_DATE",
                            f"{source}存在重复日期：{current.isoformat()}。",
                            source=source,
                            row=row_number,
                            date=current.isoformat(),
                        )
                    ]
                )
            records[current] = {
                field: _nonnegative_int(
                    _row_value(row, mapping, field), source=source, row=row_number, field=field
                )
                for field in count_fields
            }
    finally:
        workbook.close()

    missing = [current.isoformat() for current in period_dates if current not in records]
    if missing:
        raise KongtongMonthlyDataValidationError(
            [
                _error(
                    "MISSING_DAILY_ROWS",
                    f"{source}缺少目标月份日期：{'、'.join(missing)}。",
                    source=source,
                    dates=missing,
                )
            ]
        )
    return records


def _parse_inbound(source_file: object, period_key: str, period_dates: Sequence[date]) -> dict[str, Any]:
    records = _read_daily_aggregate(
        source_file,
        source="inbound",
        sheet_name=INBOUND_SHEET,
        required_fields=INBOUND_FIELDS,
        period_key=period_key,
        period_dates=period_dates,
        count_fields=("呼入总量", "接通总量", "30秒内接通"),
    )
    daily = []
    for current in period_dates:
        row = records[current]
        if row["接通总量"] > row["呼入总量"] or row["30秒内接通"] > row["接通总量"]:
            raise KongtongMonthlyDataValidationError(
                [
                    _error(
                        "INBOUND_COUNT_RELATION_INVALID",
                        f"inbound日期{current.isoformat()}的接通数量关系不成立。",
                        source="inbound",
                        date=current.isoformat(),
                    )
                ]
            )
        daily.append(
            {
                "date": current.isoformat(),
                "source_record_present": True,
                "total_calls": row["呼入总量"],
                "human_answered_calls": row["接通总量"],
                "human_answer_rate": _ratio(row["接通总量"], row["呼入总量"]),
                "answered_within_30_seconds": row["30秒内接通"],
                "answered_within_30_seconds_rate": _ratio(
                    row["30秒内接通"], row["接通总量"]
                ),
            }
        )
    total = sum(row["total_calls"] for row in daily)
    answered = sum(row["human_answered_calls"] for row in daily)
    within_30 = sum(row["answered_within_30_seconds"] for row in daily)
    return {
        "monthly": {
            "total_calls": total,
            "human_answered_calls": answered,
            "human_answer_rate": _ratio(answered, total),
            "answered_within_30_seconds": within_30,
            "answered_within_30_seconds_rate": _ratio(within_30, answered),
        },
        "daily": daily,
    }


def _parse_outbound(source_file: object, period_key: str, period_dates: Sequence[date]) -> dict[str, Any]:
    records = _read_daily_aggregate(
        source_file,
        source="outbound",
        sheet_name=OUTBOUND_SHEET,
        required_fields=OUTBOUND_FIELDS,
        period_key=period_key,
        period_dates=period_dates,
        count_fields=("外呼总量", "外呼成功数", "外呼失败数"),
    )
    daily = []
    for current in period_dates:
        row = records[current]
        if row["外呼成功数"] + row["外呼失败数"] != row["外呼总量"]:
            raise KongtongMonthlyDataValidationError(
                [
                    _error(
                        "OUTBOUND_TOTAL_MISMATCH",
                        f"outbound日期{current.isoformat()}的成功数与失败数之和不等于外呼总量。",
                        source="outbound",
                        date=current.isoformat(),
                    )
                ]
            )
        daily.append(
            {
                "date": current.isoformat(),
                "source_record_present": True,
                "total_calls": row["外呼总量"],
                "successful_calls": row["外呼成功数"],
                "failed_calls": row["外呼失败数"],
                "success_rate": _ratio(row["外呼成功数"], row["外呼总量"]),
            }
        )
    total = sum(row["total_calls"] for row in daily)
    successful = sum(row["successful_calls"] for row in daily)
    failed = sum(row["failed_calls"] for row in daily)
    return {
        "monthly": {
            "total_calls": total,
            "successful_calls": successful,
            "failed_calls": failed,
            "success_rate": _ratio(successful, total),
        },
        "daily": daily,
    }


def _parse_ai(source_file: object, period_key: str, period_dates: Sequence[date]) -> dict[str, Any]:
    records = _read_daily_aggregate(
        source_file,
        source="ai",
        sheet_name=AI_SHEET,
        required_fields=AI_FIELDS,
        period_key=period_key,
        period_dates=period_dates,
        count_fields=("AI接入会话总数", "全自动解决会话数"),
    )
    daily = []
    for current in period_dates:
        row = records[current]
        if row["全自动解决会话数"] > row["AI接入会话总数"]:
            raise KongtongMonthlyDataValidationError(
                [
                    _error(
                        "AI_RESOLVED_EXCEEDS_CONNECTED",
                        f"ai日期{current.isoformat()}的全自动解决数大于AI接入数。",
                        source="ai",
                        date=current.isoformat(),
                    )
                ]
            )
        daily.append(
            {
                "date": current.isoformat(),
                "source_record_present": True,
                "connected_sessions": row["AI接入会话总数"],
                "fully_resolved_sessions": row["全自动解决会话数"],
                "self_service_resolution_rate": _ratio(
                    row["全自动解决会话数"], row["AI接入会话总数"]
                ),
            }
        )
    connected = sum(row["connected_sessions"] for row in daily)
    resolved = sum(row["fully_resolved_sessions"] for row in daily)
    return {
        "monthly": {
            "connected_sessions": connected,
            "fully_resolved_sessions": resolved,
            "self_service_resolution_rate": _ratio(resolved, connected),
        },
        "daily": daily,
    }


def _parse_im(
    source_file: object,
    period_key: str,
    period_dates: Sequence[date],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    workbook = load_excel_workbook(source_file, read_only=True, data_only=True)
    warnings: list[dict[str, Any]] = []
    try:
        sheet = _require_sheet(workbook, IM_SHEET, source="im")
        mapping = _header_map(sheet, source="im")
        _require_fields(mapping, IM_FIELDS, source="im")
        sessions: dict[str, dict[str, Any]] = {}
        exact_duplicate_count = 0
        noncritical_duplicate_count = 0
        for row_number, row in enumerate(sheet.iter_rows(min_row=2), start=2):
            if all(_text(cell.value) == "" for cell in row):
                continue
            session_id = _text(_row_value(row, mapping, "会话标识"))
            session_type = _text(_row_value(row, mapping, "会话类型"))
            if not session_id:
                raise KongtongMonthlyDataValidationError(
                    [_error("MISSING_SESSION_ID", f"im第{row_number}行会话标识为空。", source="im", row=row_number)]
                )
            if session_type not in {"机器人", "人工"}:
                raise KongtongMonthlyDataValidationError(
                    [
                        _error(
                            "INVALID_SESSION_TYPE",
                            f"im第{row_number}行会话类型“{session_type}”无效。",
                            source="im",
                            row=row_number,
                            session_id=session_id,
                        )
                    ]
                )
            session_date = _parse_date(
                _row_value(row, mapping, "会话创建时间"),
                source="im",
                row=row_number,
                field="会话创建时间",
            )
            _validate_month(session_date, period_key=period_key, source="im", row=row_number)
            raw_signature = tuple(_text(cell.value) for cell in row)
            candidate = {
                "session_type": session_type,
                "session_date": session_date,
                "raw_signature": raw_signature,
                "row": row_number,
            }
            previous = sessions.get(session_id)
            if previous is None:
                sessions[session_id] = candidate
                continue
            if previous["raw_signature"] == raw_signature:
                exact_duplicate_count += 1
                continue
            if (
                previous["session_type"] != session_type
                or previous["session_date"] != session_date
            ):
                raise KongtongMonthlyDataValidationError(
                    [
                        _error(
                            "CONFLICTING_SESSION_ID",
                            f"im会话标识{session_id}存在日期或会话类型冲突。",
                            source="im",
                            session_id=session_id,
                            rows=[previous["row"], row_number],
                        )
                    ]
                )
            noncritical_duplicate_count += 1
    finally:
        workbook.close()

    if exact_duplicate_count:
        warnings.append(
            _warning(
                "IM_EXACT_DUPLICATES_DEDUPED",
                f"IM源文件发现{exact_duplicate_count}条完全重复会话记录，已按会话标识去重。",
                source="im",
                count=exact_duplicate_count,
            )
        )
    if noncritical_duplicate_count:
        warnings.append(
            _warning(
                "IM_NONCRITICAL_DUPLICATES_DEDUPED",
                f"IM源文件发现{noncritical_duplicate_count}条相同ID但非关键字段不同的记录，已按会话标识去重。",
                source="im",
                count=noncritical_duplicate_count,
            )
        )

    counts = {current: {"机器人": 0, "人工": 0} for current in period_dates}
    for session in sessions.values():
        counts[session["session_date"]][session["session_type"]] += 1

    daily: list[dict[str, Any]] = []
    for current in period_dates:
        robot = counts[current]["机器人"]
        human = counts[current]["人工"]
        total = robot + human
        present = total > 0
        if not present:
            warnings.append(
                _warning(
                    "IM_SOURCE_DATE_MISSING",
                    f"IM源文件在{current.isoformat()}无记录，标准每日数据已补0。",
                    source="im",
                    date=current.isoformat(),
                )
            )
        daily.append(
            {
                "date": current.isoformat(),
                "source_record_present": present,
                "total_sessions": total,
                "robot_sessions": robot,
                "human_sessions": human,
                "auto_resolution_rate": _ratio(robot, total),
            }
        )
    robot = sum(row["robot_sessions"] for row in daily)
    human = sum(row["human_sessions"] for row in daily)
    total = robot + human
    return (
        {
            "monthly": {
                "total_sessions": total,
                "robot_sessions": robot,
                "human_sessions": human,
                "auto_resolution_rate": _ratio(robot, total),
            },
            "daily": daily,
        },
        warnings,
    )


def _source_bytes(source: object) -> tuple[str, bytes]:
    name = Path(str(getattr(source, "name", source))).name
    if isinstance(source, (str, Path)):
        return name, Path(source).read_bytes()
    position = source.tell() if hasattr(source, "tell") else None
    content = source.read()
    if position is not None and hasattr(source, "seek"):
        source.seek(position)
    if not isinstance(content, bytes):
        raise KongtongMonthlyDataError("Excel源文件必须以二进制方式读取。")
    return name, content


def _source_metadata(source: object, *, role: str, sheet_name: str) -> dict[str, Any]:
    name, content = _source_bytes(source)
    return {
        "role": role,
        "file_name": name,
        "sheet_name": sheet_name,
        "size_bytes": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
    }


def clean_kongtong_monthly_data(
    inbound_excel: object,
    outbound_excel: object,
    ai_excel: object,
    im_excel: object,
    *,
    period_key: str,
) -> dict[str, Any]:
    """Convert four Kongtong source workbooks into one canonical monthly payload."""

    normalized_period, period_dates = _period_dates(period_key)
    inbound = _parse_inbound(inbound_excel, normalized_period, period_dates)
    outbound = _parse_outbound(outbound_excel, normalized_period, period_dates)
    ai = _parse_ai(ai_excel, normalized_period, period_dates)
    im, warnings = _parse_im(im_excel, normalized_period, period_dates)
    source_files = [
        _source_metadata(inbound_excel, role="inbound", sheet_name=INBOUND_SHEET),
        _source_metadata(outbound_excel, role="outbound", sheet_name=OUTBOUND_SHEET),
        _source_metadata(ai_excel, role="ai", sheet_name=AI_SHEET),
        _source_metadata(im_excel, role="im", sheet_name=IM_SHEET),
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "customer_id": CUSTOMER_ID,
        "report_type": REPORT_TYPE,
        "period_key": normalized_period,
        "period": {
            "start_date": period_dates[0].isoformat(),
            "end_date": period_dates[-1].isoformat(),
            "day_count": len(period_dates),
        },
        "data": {
            "inbound": inbound,
            "outbound": outbound,
            "ai": ai,
            "im": im,
        },
        "validation": {"status": "valid", "warnings": warnings, "errors": []},
        "source_files": source_files,
    }


__all__ = [
    "AI_FIELDS",
    "CUSTOMER_ID",
    "IM_FIELDS",
    "INBOUND_FIELDS",
    "KongtongMonthlyDataError",
    "KongtongMonthlyDataValidationError",
    "OUTBOUND_FIELDS",
    "REPORT_TYPE",
    "SCHEMA_VERSION",
    "clean_kongtong_monthly_data",
]
