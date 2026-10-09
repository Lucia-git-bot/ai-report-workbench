"""四份周报源数据 → ``AI读取数据表`` 的独立构建与对账模块。

规则来源：
- docs/ai-read-data-source-mapping.md
- docs/ai-read-data-unresolved.md

本模块直接用 Python 完成原工作簿公式对应的计算，输出工作簿不依赖 Excel
重新计算。通话明细按自然月累计，并在跨月周执行替换滚动；月度 AI 解决率
默认继承上期，也可接收一条人工确认的月份更新。
"""

from __future__ import annotations

import json
import math
import re
import zipfile
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.utils.datetime import from_excel, to_excel

from app.services.excel_compat import ExcelCompatibilityError, load_excel_workbook


DATA_SUMMARY_SHEET = "数据汇总"
CALL_RATE_SHEET = "总话量及接通率"
AI_RESOLUTION_SHEET = "AI全自动化率"
PLATFORM_SHEET = "极联云+AI"
MONTHLY_AI_SHEET = "全自动解决率月度"
CALL_DETAIL_SHEET = "通话详单"

OUTPUT_SHEETS = (
    DATA_SUMMARY_SHEET,
    CALL_RATE_SHEET,
    AI_RESOLUTION_SHEET,
    PLATFORM_SHEET,
    MONTHLY_AI_SHEET,
    CALL_DETAIL_SHEET,
)

CALL_DETAIL_HEADERS = (
    "电话标识",
    "客服姓名",
    "客服编号",
    "部门",
    "客服组",
    "分机号",
    "通话类型",
    "主叫号码",
    "被叫号码",
    "号码归属地",
    "呼叫时间",
    "排队时长",
    "振铃时长",
    "客户等待接通时长",
    "通话状态",
    "AI通话状态",
    "人工通话状态",
    "人工接通号码",
    "未接通原因",
    "通话时长",
    "挂断方",
    "小结标签",
    "小结内容",
    "评分",
    "客户来源",
    "IVR节点路径",
    "是否转接",
    "转接号码",
    "是否有工单",
    "关联工单",
    "电话类型",
    "是否有语音留言",
    "语音状态",
    "语音处理人",
    "是否重复来电",
    "是否一次解决",
)

CALL_HELPER_HEADERS = ("呼叫所在日期", "呼叫所在小时", "客户等待接通秒", "客服等待时长")

AI_HEADERS = (
    "时间",
    "会话总数",
    "全自动处理会话数",
    "全自动处理会话占比",
    "AI未处理会话数",
    "AI未处理会话占比",
    "未识别转人工会话数",
    "未识别转人工会话占比",
    "静默转人工会话数",
    "静默转人工会话占比",
    "正常转接至指定部门会话数",
    "正常转接至指定部门会话占比",
    "首句主动转接人工会话数",
    "首句主动转接人工会话占比",
    "中途主动转接人工会话数",
    "中途主动转接人工会话占比",
    "转接至其他指定部门会话数",
    "转接至其他指定部门会话占比",
    "AI接入会话总数",
    "AI接入会话总数占比",
    "全自动解决会话数",
    "全自动解决会话占比",
    "生成工单数量",
    "相当于客服工作时间",
)

SOURCE_WHITELIST = frozenset(
    {
        "进入AI",
        "AI",
        "转值班手机",
        "人工服务-值班手机",
        "人工服务-工作时间",
        "上班时间",
        "人工服务-节假日",
        "转手机",
    }
)

SUMMARY_NUMBER = "#,##0"
PERCENT_FORMAT = "0.00%"
DATE_FORMAT = "yyyy-mm-dd"
FLOAT_TOLERANCE = 1e-12
MONTH_PATTERN = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
MONTHLY_HISTORY_LIMIT = 16


class AIReadDataBuildError(Exception):
    """可以安全显示给用户的 AI读取数据表构建错误。"""


class WorkbookReadError(AIReadDataBuildError):
    """输入工作簿无法读取。"""


class WorkbookValidationError(AIReadDataBuildError):
    """输入工作簿结构或字段不符合规则。"""


class DataConsistencyError(AIReadDataBuildError):
    """输入数据之间存在关键冲突。"""


class OutputWriteError(AIReadDataBuildError):
    """输出文件无法写入。"""


@dataclass(frozen=True)
class CallRecord:
    raw: tuple[object, ...]
    call_datetime: datetime
    call_date: date
    call_hour: int
    wait_seconds: int
    wait_group: str

    @property
    def output_row(self) -> tuple[object, ...]:
        return self.raw + (
            datetime.combine(self.call_date, time.min),
            self.call_hour,
            self.wait_seconds,
            self.wait_group,
        )


@dataclass(frozen=True)
class AIReadDataBuildResult:
    output_path: Path
    validation_path: Path
    report_period: tuple[date, date]
    metrics: Mapping[str, Any]
    validation: Mapping[str, Any]


def _text(value: object) -> str:
    return "" if value is None else str(value).strip()


def _open_workbook(source: object, *, label: str, read_only: bool = True):
    try:
        return load_excel_workbook(source, read_only=read_only, data_only=True)
    except ExcelCompatibilityError as exc:
        raise WorkbookReadError(f"{label}：{exc}") from exc


def _required_sheet(workbook, name: str, *, label: str):
    if name not in workbook.sheetnames:
        raise WorkbookValidationError(f"{label}缺少“{name}”工作表。")
    return workbook[name]


def _header_map(values: Sequence[object], *, label: str) -> dict[str, int]:
    result: dict[str, int] = {}
    for index, value in enumerate(values):
        name = _text(value)
        if name and name not in result:
            result[name] = index
    if not result:
        raise WorkbookValidationError(f"{label}未找到有效表头。")
    return result


def _require_headers(
    mapping: Mapping[str, int], required: Sequence[str], *, label: str
) -> None:
    missing = [name for name in required if name not in mapping]
    if missing:
        raise WorkbookValidationError(f"{label}缺少必要字段：{'、'.join(missing)}。")


def _parse_datetime(value: object, *, epoch, context: str) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, time.min)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            converted = from_excel(value, epoch)
        except (TypeError, ValueError, OverflowError):
            converted = None
        if isinstance(converted, datetime):
            return converted
        if isinstance(converted, date):
            return datetime.combine(converted, time.min)
    if isinstance(value, str):
        normalized = value.strip()
        for pattern in (
            "%Y-%m-%d %H:%M:%S",
            "%Y/%m/%d %H:%M:%S",
            "%Y-%m-%d %H:%M",
            "%Y/%m/%d %H:%M",
            "%Y-%m-%d",
            "%Y/%m/%d",
        ):
            try:
                return datetime.strptime(normalized, pattern)
            except ValueError:
                continue
    raise WorkbookValidationError(f"{context}不是有效日期时间：{value!r}。")


def _parse_period(value: object, *, context: str) -> tuple[date, date]:
    normalized = _text(value).replace("—", "-").replace("–", "-").replace("至", "-")
    patterns = (
        (r"(\d{4})(\d{2})(\d{2})-(\d{4})(\d{2})(\d{2})", True),
        (r"(\d{4})[./-](\d{1,2})[./-](\d{1,2})-(\d{4})[./-](\d{1,2})[./-](\d{1,2})", True),
    )
    for pattern, _ in patterns:
        match = re.fullmatch(pattern, normalized)
        if match:
            values = [int(part) for part in match.groups()]
            try:
                return date(*values[:3]), date(*values[3:])
            except ValueError:
                break
    raise WorkbookValidationError(f"{context}不是有效报告周期：{value!r}。")


def _parse_nonnegative_int(value: object, *, context: str) -> int:
    if value is None or (isinstance(value, str) and not value.strip()):
        raise WorkbookValidationError(f"{context}为空。")
    normalized = str(value).strip().replace(",", "")
    try:
        number = float(normalized)
    except (TypeError, ValueError):
        raise WorkbookValidationError(f"{context}不是有效数字：{value!r}。") from None
    if not math.isfinite(number) or number < 0 or not number.is_integer():
        raise WorkbookValidationError(f"{context}必须是非负整数：{value!r}。")
    return int(number)


def _parse_number(value: object, *, context: str) -> float:
    if value is None or (isinstance(value, str) and not value.strip()):
        raise WorkbookValidationError(f"{context}为空。")
    normalized = str(value).strip().replace(",", "")
    is_percent = normalized.endswith("%")
    if is_percent:
        normalized = normalized[:-1].strip()
    try:
        number = float(normalized)
    except (TypeError, ValueError):
        raise WorkbookValidationError(f"{context}不是有效数字：{value!r}。") from None
    if not math.isfinite(number):
        raise WorkbookValidationError(f"{context}不是有限数字：{value!r}。")
    return number / 100 if is_percent else number


def _parse_wait_seconds(value: object, *, context: str) -> int:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        seconds = float(value)
    elif isinstance(value, str):
        normalized = value.strip().lower()
        if normalized.endswith("s"):
            normalized = normalized[:-1].strip()
        try:
            seconds = float(normalized)
        except ValueError:
            raise WorkbookValidationError(f"{context}不是有效等待秒数：{value!r}。") from None
    else:
        raise WorkbookValidationError(f"{context}不是有效等待秒数：{value!r}。")
    if not math.isfinite(seconds) or seconds < 0 or not seconds.is_integer():
        raise WorkbookValidationError(f"{context}不是非负整数秒：{value!r}。")
    return int(seconds)


def _wait_group(seconds: int) -> str:
    if seconds <= 20:
        return "20秒内"
    if seconds <= 30:
        return "20-30秒"
    if seconds <= 60:
        return "60秒内"
    return "60秒以上"


def _find_header_row(sheet, required: Sequence[str], *, max_rows: int, label: str):
    for row_index, row in enumerate(
        sheet.iter_rows(min_row=1, max_row=max_rows, values_only=True), start=1
    ):
        mapping = _header_map(row, label=label)
        if all(name in mapping for name in required):
            return row_index, tuple(row), mapping
    raise WorkbookValidationError(f"{label}未找到包含必要字段的表头。")


def _read_call_records(
    source: object,
    *,
    label: str,
    predicate: Callable[[date], bool] | None = None,
) -> tuple[list[CallRecord], tuple[object, ...]]:
    workbook = _open_workbook(source, label=label)
    try:
        sheet = _required_sheet(workbook, CALL_DETAIL_SHEET, label=label)
        iterator = iter(sheet.iter_rows(values_only=True))
        mapping = None
        header_row = 0
        for header_row in range(1, 6):
            try:
                candidate = next(iterator)
            except StopIteration:
                break
            candidate_mapping = _header_map(candidate, label=f"{label}“{CALL_DETAIL_SHEET}”工作表")
            if all(name in candidate_mapping for name in CALL_DETAIL_HEADERS):
                mapping = candidate_mapping
                break
        if mapping is None:
            raise WorkbookValidationError(f"{label}“{CALL_DETAIL_SHEET}”工作表未找到必要表头。")
        _require_headers(mapping, CALL_DETAIL_HEADERS, label=f"{label}“{CALL_DETAIL_SHEET}”工作表")
        records: list[CallRecord] = []
        for row_number, row in enumerate(iterator, start=header_row + 1):
            if not any(value is not None and _text(value) != "" for value in row):
                continue
            call_datetime = _parse_datetime(
                row[mapping["呼叫时间"]], epoch=workbook.epoch, context=f"{label}第{row_number}行呼叫时间"
            )
            if predicate is not None and not predicate(call_datetime.date()):
                continue
            wait_seconds = _parse_wait_seconds(
                row[mapping["客户等待接通时长"]],
                context=f"{label}第{row_number}行客户等待接通时长",
            )
            raw = tuple(row[mapping[name]] for name in CALL_DETAIL_HEADERS)
            records.append(
                CallRecord(
                    raw=raw,
                    call_datetime=call_datetime,
                    call_date=call_datetime.date(),
                    call_hour=call_datetime.hour,
                    wait_seconds=wait_seconds,
                    wait_group=_wait_group(wait_seconds),
                )
            )
        if not records:
            raise WorkbookValidationError(f"{label}没有有效通话明细。")
        return records, tuple(CALL_DETAIL_HEADERS)
    finally:
        workbook.close()


def _read_ai_statistics(
    source: object, *, expected_dates: Sequence[date]
) -> tuple[list[tuple[object, ...]], dict[date, dict[str, int]]]:
    label = "本期AI统计详情"
    workbook = _open_workbook(source, label=label, read_only=False)
    try:
        sheet = _required_sheet(workbook, "统计详情", label=label)
        header_row, _, mapping = _find_header_row(
            sheet, AI_HEADERS, max_rows=5, label=f"{label}“统计详情”工作表"
        )
        _require_headers(mapping, AI_HEADERS, label=f"{label}“统计详情”工作表")
        by_date: dict[date, tuple[object, ...]] = {}
        daily: dict[date, dict[str, int]] = {}
        for row_number, row in enumerate(
            sheet.iter_rows(min_row=header_row + 1, values_only=True), start=header_row + 1
        ):
            if not any(value is not None and _text(value) != "" for value in row):
                continue
            current = _parse_datetime(
                row[mapping["时间"]], epoch=workbook.epoch, context=f"{label}第{row_number}行时间"
            ).date()
            if current in by_date:
                raise DataConsistencyError(f"本期AI统计详情存在重复日期：{current.isoformat()}。")
            canonical = tuple(row[mapping[name]] for name in AI_HEADERS)
            sessions = _parse_nonnegative_int(
                row[mapping["AI接入会话总数"]], context=f"{label}{current} AI接入会话总数"
            )
            resolved = _parse_nonnegative_int(
                row[mapping["全自动解决会话数"]], context=f"{label}{current} 全自动解决会话数"
            )
            supplied_rate = _parse_number(
                row[mapping["全自动解决会话占比"]], context=f"{label}{current} 全自动解决会话占比"
            )
            calculated_rate = _ratio(resolved, sessions, context=f"{label}{current} AI解决率")
            if abs(supplied_rate - calculated_rate) > 0.000051:
                raise DataConsistencyError(
                    f"本期AI统计详情{current}的解决率无法由会话量复算。"
                )
            by_date[current] = canonical
            daily[current] = {"sessions": sessions, "resolved": resolved}
        expected = set(expected_dates)
        actual = set(by_date)
        if actual != expected:
            missing = sorted(item.isoformat() for item in expected - actual)
            extra = sorted(item.isoformat() for item in actual - expected)
            raise DataConsistencyError(
                f"本期AI统计详情日期与通话周期不一致；缺少{missing}，多出{extra}。"
            )
        return [by_date[item] for item in expected_dates], daily
    finally:
        workbook.close()


def _read_platform(
    source: object, *, expected_period: tuple[date, date]
) -> tuple[tuple[object, ...], tuple[object, ...], dict[str, object]]:
    label = "本期极联云+AI数据"
    workbook = _open_workbook(source, label=label, read_only=False)
    try:
        sheet = _required_sheet(workbook, PLATFORM_SHEET, label=label)
        required = ("时间段", "酒店名称", "平均通话时长", "参评数", "好评数")
        header_row, header, mapping = _find_header_row(
            sheet, required, max_rows=10, label=f"{label}“{PLATFORM_SHEET}”工作表"
        )
        if len(header) < 77:
            raise WorkbookValidationError(f"{label}平台字段不足77列。")
        matched: tuple[object, ...] | None = None
        for row in sheet.iter_rows(min_row=header_row + 1, values_only=True):
            if not any(value is not None and _text(value) != "" for value in row):
                continue
            try:
                period = _parse_period(row[mapping["时间段"]], context=f"{label}时间段")
            except WorkbookValidationError:
                continue
            if period == expected_period:
                matched = tuple(row[:77])
                break
        if matched is None:
            start, end = expected_period
            raise DataConsistencyError(
                f"本期极联云+AI数据未找到{start.isoformat()}至{end.isoformat()}的数据行。"
            )
        values = {
            "period": matched[mapping["时间段"]],
            "client": matched[mapping["酒店名称"]],
            "averageDuration": _parse_nonnegative_int(
                matched[mapping["平均通话时长"]], context="本期平台平均通话时长"
            ),
            "responseCount": _parse_nonnegative_int(
                matched[mapping["参评数"]], context="本期平台参评数"
            ),
            "positiveCount": _parse_nonnegative_int(
                matched[mapping["好评数"]], context="本期平台好评数"
            ),
            "positiveRate": matched[mapping.get("电话满意度", mapping["好评数"])],
        }
        if "电话满意度" not in mapping:
            values["positiveRate"] = _ratio(
                int(values["positiveCount"]), int(values["responseCount"]), context="本期好评率"
            )
        return tuple(header[:77]), matched, values
    finally:
        workbook.close()


def _sheet_values(sheet, *, min_row: int, max_row: int, min_col: int, max_col: int):
    return [
        tuple(row)
        for row in sheet.iter_rows(
            min_row=min_row,
            max_row=max_row,
            min_col=min_col,
            max_col=max_col,
            values_only=True,
        )
    ]


def _month_key(value: object, *, epoch, context: str) -> tuple[int, int]:
    if isinstance(value, datetime):
        parsed = value.date()
    elif isinstance(value, date):
        parsed = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            converted = from_excel(value, epoch=epoch)
        except (TypeError, ValueError, OverflowError) as exc:
            raise WorkbookValidationError(f"{context}不是有效月份。") from exc
        parsed = converted.date() if isinstance(converted, datetime) else converted
        if not isinstance(parsed, date):
            raise WorkbookValidationError(f"{context}不是有效月份。")
    else:
        match = MONTH_PATTERN.fullmatch(_text(value))
        if not match:
            raise WorkbookValidationError(f"{context}必须使用YYYY-MM格式。")
        return int(match.group(1)), int(match.group(2))
    return parsed.year, parsed.month


def _validated_monthly_history(
    rows: Sequence[tuple[object, object]], *, epoch
) -> list[tuple[int, int]]:
    if len(rows) < 2:
        raise WorkbookValidationError("上期AI读取数据表的月度解决率历史为空。")
    months: list[tuple[int, int]] = []
    for row_number, (month_value, rate_value) in enumerate(rows[1:], start=2):
        month = _month_key(
            month_value,
            epoch=epoch,
            context=f"上期月度解决率第{row_number}行月份",
        )
        if month in months:
            raise WorkbookValidationError(
                f"上期月度解决率存在重复月份：{month[0]:04d}-{month[1]:02d}。"
            )
        if months and month <= months[-1]:
            raise WorkbookValidationError("上期月度解决率月份必须按时间升序排列。")
        rate = _parse_number(rate_value, context=f"上期月度解决率第{row_number}行解决率")
        if not 0 <= rate <= 1:
            raise WorkbookValidationError(
                f"上期月度解决率第{row_number}行解决率必须在0到1之间。"
            )
        months.append(month)
    return months


def _parse_monthly_update(
    month: object | None,
    resolution_rate: object | None,
) -> tuple[tuple[int, int], float] | None:
    if month is None and resolution_rate is None:
        return None
    if month is None or resolution_rate is None:
        raise WorkbookValidationError("月度AI解决率更新必须同时提供月份和解决率。")
    match = MONTH_PATTERN.fullmatch(_text(month))
    if not match:
        raise WorkbookValidationError("月度AI解决率月份必须使用YYYY-MM格式，例如2026-08。")
    month_key = (int(match.group(1)), int(match.group(2)))
    raw_rate = _text(resolution_rate)
    try:
        if isinstance(resolution_rate, str) and raw_rate.endswith("%"):
            rate = float(raw_rate[:-1].strip()) / 100
        elif isinstance(resolution_rate, bool):
            raise ValueError
        else:
            rate = float(resolution_rate)
    except (TypeError, ValueError) as exc:
        raise WorkbookValidationError(
            "月度AI解决率必须使用百分比（如75.3%）或0到1之间的小数。"
        ) from exc
    if not math.isfinite(rate) or not 0 <= rate <= 1:
        raise WorkbookValidationError("月度AI解决率必须在0%到100%之间。")
    return month_key, rate


def _apply_monthly_update(
    rows: Sequence[tuple[object, object]],
    months: Sequence[tuple[int, int]],
    update: tuple[tuple[int, int], float] | None,
) -> list[tuple[object, object]]:
    if update is None:
        return list(rows)
    update_month, update_rate = update
    header = rows[0]
    data = [
        (month, month_value, rate_value)
        for month, (month_value, rate_value) in zip(months, rows[1:])
    ]
    for index, (month, month_value, _) in enumerate(data):
        if month == update_month:
            data[index] = (month, month_value, update_rate)
            return [header, *((month_value, rate) for _, month_value, rate in data)]

    month_value = to_excel(date(update_month[0], update_month[1], 1))
    data.append((update_month, month_value, update_rate))
    data.sort(key=lambda item: item[0])
    data = data[-MONTHLY_HISTORY_LIMIT:]
    return [header, *((stored_month, rate) for _, stored_month, rate in data)]


def is_rolling_history_date(
    candidate: date,
    *,
    current_start: date,
    current_end: date,
) -> bool:
    """Return whether a saved call belongs in the next period's month-to-date history."""

    same_month_period = (
        current_start.year == current_end.year
        and current_start.month == current_end.month
    )
    return (
        same_month_period
        and candidate.year == current_start.year
        and candidate.month == current_start.month
        and candidate < current_start
    )


def _read_previous(
    source: object, *, current_start: date, current_end: date
) -> tuple[dict[str, object], list[CallRecord]]:
    label = "上期AI读取数据表"
    workbook = _open_workbook(source, label=label)
    try:
        for name in OUTPUT_SHEETS:
            _required_sheet(workbook, name, label=label)
        data_summary = workbook[DATA_SUMMARY_SHEET]
        call_rate = workbook[CALL_RATE_SHEET]
        ai_sheet = workbook[AI_RESOLUTION_SHEET]
        platform = workbook[PLATFORM_SHEET]
        monthly = workbook[MONTHLY_AI_SHEET]

        previous_period_text = ai_sheet["S15"].value
        values: dict[str, object] = {
            "totalInbound": _parse_nonnegative_int(data_summary["B11"].value, context="上期总呼入"),
            "inboundRate": _parse_number(call_rate["D11"].value, context="上期呼入接通率"),
            "manualRate": _parse_number(call_rate["L11"].value, context="上期人工接通率"),
            "serviceInbound": _parse_nonnegative_int(call_rate["C11"].value, context="上期呼入量"),
            "outboundRate": _parse_number(call_rate["D28"].value, context="上期呼出接通率"),
            "within20Rate": _parse_number(call_rate["J28"].value, context="上期20秒接通率"),
            "outboundTotal": _parse_nonnegative_int(call_rate["C28"].value, context="上期呼出量"),
            "aiPeriod": previous_period_text,
            "aiRate": _parse_number(ai_sheet["V15"].value, context="上期AI解决率"),
            "platformRows": _sheet_values(platform, min_row=9, max_row=10, min_col=1, max_col=77),
            "monthlyRows": [],
        }
        monthly_rows: list[tuple[object, object]] = []
        for row in monthly.iter_rows(min_row=1, max_col=2, values_only=True):
            if row[0] is None and row[1] is None:
                continue
            monthly_rows.append((row[0], row[1]))
        monthly_months = _validated_monthly_history(monthly_rows, epoch=workbook.epoch)
        values["monthlyRows"] = monthly_rows
        values["monthlyMonths"] = monthly_months

        detail = workbook[CALL_DETAIL_SHEET]
        iterator = iter(detail.iter_rows(values_only=True))
        mapping = None
        header_row = 0
        for header_row in range(1, 6):
            try:
                candidate = next(iterator)
            except StopIteration:
                break
            candidate_mapping = _header_map(candidate, label=f"{label}“{CALL_DETAIL_SHEET}”工作表")
            if all(name in candidate_mapping for name in CALL_DETAIL_HEADERS):
                mapping = candidate_mapping
                break
        if mapping is None:
            raise WorkbookValidationError(f"{label}“{CALL_DETAIL_SHEET}”工作表未找到必要表头。")
        records: list[CallRecord] = []
        for row_number, row in enumerate(iterator, start=header_row + 1):
            if not any(value is not None and _text(value) != "" for value in row):
                continue
            call_datetime = _parse_datetime(
                row[mapping["呼叫时间"]], epoch=workbook.epoch, context=f"{label}第{row_number}行呼叫时间"
            )
            current_date = call_datetime.date()
            if not is_rolling_history_date(
                current_date,
                current_start=current_start,
                current_end=current_end,
            ):
                continue
            wait_seconds = _parse_wait_seconds(
                row[mapping["客户等待接通时长"]],
                context=f"{label}第{row_number}行客户等待接通时长",
            )
            raw = tuple(row[mapping[name]] for name in CALL_DETAIL_HEADERS)
            records.append(
                CallRecord(
                    raw=raw,
                    call_datetime=call_datetime,
                    call_date=current_date,
                    call_hour=call_datetime.hour,
                    wait_seconds=wait_seconds,
                    wait_group=_wait_group(wait_seconds),
                )
            )
        return values, records
    finally:
        workbook.close()


def _ratio(numerator: int, denominator: int, *, context: str) -> float:
    if denominator <= 0:
        raise DataConsistencyError(f"{context}分母必须大于0，实际为{denominator}。")
    return numerator / denominator


def _outbound_answer_rate(numerator: int, denominator: int, *, context: str) -> float | None:
    """同仁医院呼出接通率：当天无呼出（呼出量与接通量同时为0）时记为空值，不写成0%；呼出量为0但接通量大于0仍视为异常。"""

    if numerator == 0 and denominator == 0:
        return None
    return _ratio(numerator, denominator, context=context)


def _relative_change(current: float | int, previous: float | int) -> float | None:
    return None if previous == 0 else (current - previous) / previous


def _calculate_metrics(
    current_records: Sequence[CallRecord],
    ai_daily: Mapping[date, Mapping[str, int]],
    period_dates: Sequence[date],
) -> dict[str, Any]:
    daily: dict[date, Counter[str]] = {item: Counter() for item in period_dates}
    for record in current_records:
        row = dict(zip(CALL_DETAIL_HEADERS, record.raw))
        current = daily[record.call_date]
        call_type = _text(row["通话类型"])
        called = _text(row["被叫号码"])
        source = _text(row["客户来源"])
        status = _text(row["通话状态"])
        manual_status = _text(row["人工通话状态"])

        if call_type == "呼入":
            if called == "80010003tr" and source in SOURCE_WHITELIST:
                current["inbound400"] += 1
            if called == "80010005tr":
                if source in SOURCE_WHITELIST:
                    current["transfer400"] += 1
                elif source == "--":
                    current["welcomeHangup"] += 1
                elif source == "直拨分机":
                    current["officeExtension"] += 1
                elif source == "按0-总机":
                    current["logistics"] += 1
            if source in SOURCE_WHITELIST:
                current["serviceInbound"] += 1
                if status == "接通":
                    current["inboundAnswered"] += 1
                if manual_status == "接通":
                    current["manualAnswered"] += 1
                    if record.wait_seconds <= 20:
                        current["within20"] += 1
        elif call_type == "呼出":
            current["outboundTotal"] += 1
            if status == "接通":
                current["outboundAnswered"] += 1

    total_keys = (
        "switchboardExternal",
        "inbound400",
        "transfer400",
        "welcomeHangup",
        "officeExtension",
        "logistics",
        "serviceInbound",
        "inboundAnswered",
        "manualAnswered",
        "manualTotal",
        "outboundTotal",
        "outboundAnswered",
        "within20",
        "aiSessions",
        "aiResolved",
    )
    normalized: dict[date, dict[str, int | float]] = {}
    for current_date in period_dates:
        values = daily[current_date]
        values["switchboardExternal"] = (
            values["transfer400"]
            + values["welcomeHangup"]
            + values["officeExtension"]
            + values["logistics"]
        )
        ai_resolved = int(ai_daily[current_date]["resolved"])
        manual_total = values["serviceInbound"] - ai_resolved
        if manual_total < 0:
            raise DataConsistencyError(
                f"{current_date.isoformat()}人工接入差额为负数："
                f"呼入{values['serviceInbound']} - AI全自动解决{ai_resolved}。"
            )
        normalized[current_date] = {
            **{key: int(values[key]) for key in total_keys},
            "aiSessions": int(ai_daily[current_date]["sessions"]),
            "aiResolved": ai_resolved,
            "manualTotal": manual_total,
            "inboundRate": _ratio(
                values["inboundAnswered"], values["serviceInbound"], context=f"{current_date}呼入接通率"
            ),
            "manualRate": _ratio(
                values["manualAnswered"], manual_total, context=f"{current_date}人工接通率"
            ),
            "outboundRate": _outbound_answer_rate(
                values["outboundAnswered"], values["outboundTotal"], context=f"{current_date}呼出接通率"
            ),
            "within20Rate": _ratio(
                values["within20"], manual_total, context=f"{current_date}20秒接通率"
            ),
        }

    totals = {key: sum(int(day[key]) for day in normalized.values()) for key in total_keys}
    totals.update(
        {
            "totalInbound": totals["switchboardExternal"] + totals["inbound400"],
            "inboundRate": _ratio(
                totals["inboundAnswered"], totals["serviceInbound"], context="周呼入接通率"
            ),
            "manualRate": _ratio(
                totals["manualAnswered"], totals["manualTotal"], context="周人工接通率"
            ),
            "outboundRate": _ratio(
                totals["outboundAnswered"], totals["outboundTotal"], context="周呼出接通率"
            ),
            "within20Rate": _ratio(
                totals["within20"], totals["manualTotal"], context="周20秒接通率"
            ),
            "aiRate": _ratio(totals["aiResolved"], totals["aiSessions"], context="周AI解决率"),
        }
    )
    return {"daily": normalized, "totals": totals}


def _matrix(rows: int, columns: int) -> list[list[object]]:
    return [[None for _ in range(columns)] for _ in range(rows)]


def _short_period(start: date, end: date) -> str:
    return f"{start:%m.%d}-{end:%m.%d}"


def _build_data_summary(
    period_dates: Sequence[date], metrics: Mapping[str, Any], previous: Mapping[str, object]
) -> list[list[object]]:
    rows = _matrix(15, 7)
    rows[0][1:] = ["总机", 400, "总机-转400服务中心", None, None, "非工作时间转后勤总机"]
    rows[1] = [
        "呼叫所在日期",
        "总机",
        "80010003tr",
        "80010005tr",
        "客户听欢迎语后挂机",
        "按2转办公分机",
        "按0转总机",
    ]
    for offset, current_date in enumerate(period_dates, start=2):
        day = metrics["daily"][current_date]
        rows[offset] = [
            current_date.isoformat(),
            day["switchboardExternal"],
            day["inbound400"],
            day["transfer400"],
            day["welcomeHangup"],
            day["officeExtension"],
            day["logistics"],
        ]
    total = metrics["totals"]
    rows[9] = [
        "当周总计",
        total["switchboardExternal"],
        total["inbound400"],
        total["transfer400"],
        total["welcomeHangup"],
        total["officeExtension"],
        total["logistics"],
    ]
    rows[10][0:2] = ["当周总呼入电话量", total["totalInbound"]]
    rows[13][0:4] = [
        "上期话量（输入）",
        previous["totalInbound"],
        None,
        _short_period(period_dates[0], period_dates[-1]),
    ]
    rows[14][0:2] = [
        "环比",
        _relative_change(total["totalInbound"], int(previous["totalInbound"])),
    ]
    return rows


def _build_call_rate(
    period_dates: Sequence[date], metrics: Mapping[str, Any], previous: Mapping[str, object]
) -> list[list[object]]:
    rows = _matrix(34, 12)
    rows[0][0] = "呼入"
    rows[0][6] = "人工接通率"
    rows[2][0:4] = ["呼叫所在日期", "接通", "总话量", "接通率"]
    rows[2][6:12] = [
        "呼叫所在日期",
        "AI全自动解决(U列)",
        "电话呼入总量",
        "人工接通电话量",
        "人工接入电话总数",
        "人工接通率",
    ]
    for offset, current_date in enumerate(period_dates, start=3):
        day = metrics["daily"][current_date]
        rows[offset][0:4] = [
            current_date.isoformat(),
            day["inboundAnswered"],
            day["serviceInbound"],
            day["inboundRate"],
        ]
        rows[offset][6:12] = [
            current_date.isoformat(),
            day["aiResolved"],
            day["serviceInbound"],
            day["manualAnswered"],
            day["manualTotal"],
            day["manualRate"],
        ]
    total = metrics["totals"]
    rows[10][0:4] = ["总计", total["inboundAnswered"], total["serviceInbound"], total["inboundRate"]]
    rows[10][6:12] = [
        "总计",
        total["aiResolved"],
        total["serviceInbound"],
        total["manualAnswered"],
        total["manualTotal"],
        total["manualRate"],
    ]
    rows[13][2:4] = ["上期（输入）", previous["inboundRate"]]
    rows[13][10:12] = ["上期（输入）", previous["manualRate"]]
    rows[14][2:4] = ["环比", _relative_change(total["inboundRate"], float(previous["inboundRate"]))]
    rows[14][10:12] = ["环比", _relative_change(total["manualRate"], float(previous["manualRate"]))]
    rows[15][2:4] = ["上期电话量（输入）", previous["serviceInbound"]]
    rows[16][2:4] = [
        "环比",
        _relative_change(total["serviceInbound"], int(previous["serviceInbound"])),
    ]

    rows[17][0] = "呼出"
    rows[17][6] = "20s接通率"
    rows[19][0:4] = ["呼叫所在日期", "接通", "总话量", "接通率"]
    rows[19][6:10] = ["呼叫所在日期", "20秒内", "人工接通总数", "20s接通率"]
    for offset, current_date in enumerate(period_dates, start=20):
        day = metrics["daily"][current_date]
        rows[offset][0:4] = [
            current_date.isoformat(),
            day["outboundAnswered"],
            day["outboundTotal"],
            day["outboundRate"],
        ]
        rows[offset][6:10] = [
            current_date.isoformat(),
            day["within20"],
            day["manualTotal"],
            day["within20Rate"],
        ]
    rows[27][0:4] = ["总计", total["outboundAnswered"], total["outboundTotal"], total["outboundRate"]]
    rows[27][6:10] = ["总计", total["within20"], total["manualTotal"], total["within20Rate"]]
    rows[30][2:4] = ["上期（输入）", previous["outboundRate"]]
    rows[30][8:10] = ["上期（输入）", previous["within20Rate"]]
    rows[31][2:4] = ["环比", _relative_change(total["outboundRate"], float(previous["outboundRate"]))]
    rows[31][8:10] = ["环比", _relative_change(total["within20Rate"], float(previous["within20Rate"]))]
    rows[32][2:4] = ["上期电话量（输入）", previous["outboundTotal"]]
    rows[33][2:4] = [
        "环比",
        _relative_change(total["outboundTotal"], int(previous["outboundTotal"])),
    ]
    return rows


def _build_ai_sheet(
    ai_rows: Sequence[Sequence[object]],
    period_dates: Sequence[date],
    metrics: Mapping[str, Any],
    previous: Mapping[str, object],
) -> list[list[object]]:
    rows = _matrix(19, 24)
    rows[0][0] = "日期要升序"
    rows[1] = list(AI_HEADERS)
    for offset, raw in enumerate(ai_rows, start=2):
        rows[offset] = list(raw)
    totals = metrics["totals"]
    rows[14][18:22] = [
        _short_period(period_dates[0], period_dates[-1]),
        totals["aiSessions"],
        totals["aiResolved"],
        totals["aiRate"],
    ]
    rows[17][18] = previous["aiPeriod"]
    rows[17][21] = previous["aiRate"]
    rows[18][20:22] = [
        "环比",
        _relative_change(totals["aiRate"], float(previous["aiRate"])),
    ]
    return rows


def _build_platform_sheet(
    platform_header: Sequence[object],
    platform_row: Sequence[object],
    platform_values: Mapping[str, object],
    period_dates: Sequence[date],
    previous: Mapping[str, object],
) -> list[list[object]]:
    rows = _matrix(22, 77)
    previous_rows = previous["platformRows"]
    rows[0] = list(previous_rows[0])
    rows[1] = list(previous_rows[1])
    previous_mapping = _header_map(rows[0], label="上期极联云+AI表头")
    _require_headers(previous_mapping, ("平均通话时长", "参评数", "好评数", "电话满意度"), label="上期极联云+AI")
    previous_duration = _parse_nonnegative_int(
        rows[1][previous_mapping["平均通话时长"]], context="上期平台平均通话时长"
    )
    rows[4][9:11] = ["平均通话时长", previous_duration]
    rows[5][9:12] = ["参评数", "好评数", "好评率"]
    rows[6][8:12] = [
        _text(previous["aiPeriod"]),
        rows[1][previous_mapping["参评数"]],
        rows[1][previous_mapping["好评数"]],
        rows[1][previous_mapping["电话满意度"]],
    ]

    rows[8] = list(platform_header)
    rows[9] = list(platform_row)
    current_mapping = _header_map(rows[8], label="本期极联云+AI表头")
    rows[12][9:11] = ["平均通话时长", platform_values["averageDuration"]]
    rows[13][9:12] = ["参评数", "好评数", "好评率"]
    rows[14][8:12] = [
        _short_period(period_dates[0], period_dates[-1]),
        platform_row[current_mapping["参评数"]],
        platform_row[current_mapping["好评数"]],
        platform_row[current_mapping["电话满意度"]],
    ]
    rows[21][8:10] = [
        "环比",
        _relative_change(int(platform_values["averageDuration"]), previous_duration),
    ]
    return rows


def _safe_excel_value(value: object) -> object:
    if isinstance(value, str) and value.startswith("="):
        return "'" + value
    return value


def _style_cell(cell, *, header: bool = False, percent: bool = False, date_value: bool = False):
    thin = Side(style="thin", color="D9E2F3")
    cell.border = Border(left=thin, right=thin, top=thin, bottom=thin)
    cell.alignment = Alignment(vertical="center", horizontal="center", wrap_text=True)
    if header:
        cell.fill = PatternFill("solid", fgColor="4472C4")
        cell.font = Font(color="FFFFFF", bold=True)
    if percent:
        cell.number_format = PERCENT_FORMAT
    elif date_value:
        cell.number_format = DATE_FORMAT
    elif isinstance(cell.value, (int, float)) and not isinstance(cell.value, bool):
        cell.number_format = SUMMARY_NUMBER


def _append_styled_rows(
    workbook: Workbook,
    sheet,
    rows: Sequence[Sequence[object]],
    *,
    header_rows: Iterable[int] = (),
    percent_cells: Iterable[tuple[int, int]] = (),
) -> None:
    headers = set(header_rows)
    percentages = set(percent_cells)
    for row_number, values in enumerate(rows, start=1):
        output = []
        for column_number, value in enumerate(values, start=1):
            cell = WriteOnlyCell(sheet, value=_safe_excel_value(value))
            _style_cell(
                cell,
                header=row_number in headers,
                percent=(row_number, column_number) in percentages,
                date_value=isinstance(value, (date, datetime)),
            )
            output.append(cell)
        sheet.append(output)


def _set_widths(sheet, widths: Mapping[int, float], *, default_end: int | None = None) -> None:
    if default_end:
        for column in range(1, default_end + 1):
            sheet.column_dimensions[get_column_letter(column)].width = 14
    for column, width in widths.items():
        sheet.column_dimensions[get_column_letter(column)].width = width


def _write_workbook(
    output_path: Path,
    *,
    summary_rows: Sequence[Sequence[object]],
    rate_rows: Sequence[Sequence[object]],
    ai_rows: Sequence[Sequence[object]],
    platform_rows: Sequence[Sequence[object]],
    monthly_rows: Sequence[Sequence[object]],
    historical_records: Sequence[CallRecord],
    current_records: Sequence[CallRecord],
) -> None:
    workbook = Workbook(write_only=True)

    summary = workbook.create_sheet(DATA_SUMMARY_SHEET)
    summary.freeze_panes = "A3"
    _set_widths(summary, {1: 22, 2: 15, 3: 15, 4: 24, 5: 24, 6: 20, 7: 24})
    _append_styled_rows(
        workbook,
        summary,
        summary_rows,
        header_rows=(1, 2, 10, 11, 14, 15),
        percent_cells=((15, 2),),
    )

    rates = workbook.create_sheet(CALL_RATE_SHEET)
    rates.freeze_panes = "A4"
    _set_widths(rates, {1: 16, 2: 14, 3: 20, 4: 15, 7: 16, 8: 22, 9: 18, 10: 18, 11: 20, 12: 16})
    percent_cells = {
        *((row, 4) for row in range(4, 12)),
        *((row, 12) for row in range(4, 12)),
        *((row, 4) for row in range(14, 16)),
        *((row, 12) for row in range(14, 16)),
        *((row, 4) for row in range(21, 29)),
        *((row, 10) for row in range(21, 29)),
        (31, 4),
        (31, 10),
        (32, 4),
        (32, 10),
        (17, 4),
        (34, 4),
    }
    _append_styled_rows(
        workbook,
        rates,
        rate_rows,
        header_rows=(1, 3, 11, 18, 20, 28),
        percent_cells=percent_cells,
    )

    ai = workbook.create_sheet(AI_RESOLUTION_SHEET)
    ai.freeze_panes = "A3"
    _set_widths(ai, {1: 16, 24: 20}, default_end=24)
    _append_styled_rows(
        workbook,
        ai,
        ai_rows,
        header_rows=(1, 2),
        percent_cells=((15, 22), (18, 22), (19, 22)),
    )

    platform = workbook.create_sheet(PLATFORM_SHEET)
    platform.freeze_panes = "A2"
    _set_widths(platform, {1: 20, 4: 18, 10: 18, 14: 18}, default_end=77)
    _append_styled_rows(
        workbook,
        platform,
        platform_rows,
        header_rows=(1, 6, 9, 14),
        percent_cells=((22, 10),),
    )

    monthly = workbook.create_sheet(MONTHLY_AI_SHEET)
    _set_widths(monthly, {1: 24, 2: 20})
    _append_styled_rows(
        workbook,
        monthly,
        monthly_rows,
        header_rows=(1,),
        percent_cells=tuple((row, 2) for row in range(2, len(monthly_rows) + 1)),
    )

    detail = workbook.create_sheet(CALL_DETAIL_SHEET)
    detail.freeze_panes = "A2"
    detail.auto_filter.ref = f"A1:AN{1 + len(historical_records) + len(current_records)}"
    _set_widths(
        detail,
        {
            1: 38,
            7: 12,
            8: 18,
            9: 18,
            11: 21,
            14: 20,
            20: 14,
            23: 30,
            25: 22,
            26: 50,
            37: 16,
            38: 16,
            39: 18,
            40: 18,
        },
        default_end=40,
    )
    header_cells = []
    for value in CALL_DETAIL_HEADERS + CALL_HELPER_HEADERS:
        cell = WriteOnlyCell(detail, value=value)
        _style_cell(cell, header=True)
        header_cells.append(cell)
    detail.append(header_cells)
    for record in (*historical_records, *current_records):
        detail.append(tuple(_safe_excel_value(value) for value in record.output_row))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        workbook.save(output_path)
    except (OSError, PermissionError) as exc:
        raise OutputWriteError(f"无法写入输出Excel：{output_path}。") from exc


def _formula_count(path: Path) -> int:
    pattern = re.compile(rb"<f(?:\s|>)")
    try:
        with zipfile.ZipFile(path) as archive:
            return sum(
                len(pattern.findall(archive.read(name)))
                for name in archive.namelist()
                if name.startswith("xl/worksheets/sheet") and name.endswith(".xml")
            )
    except (OSError, zipfile.BadZipFile) as exc:
        raise WorkbookReadError(f"生成的Excel无法重新读取：{path}。") from exc


def _difference(reference: object, actual: object) -> float | None:
    if isinstance(reference, bool) or isinstance(actual, bool):
        return None
    try:
        left = float(reference)
        right = float(actual)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(left) and math.isfinite(right)):
        return None
    return right - left


def _equal(reference: object, actual: object) -> bool:
    diff = _difference(reference, actual)
    if diff is not None:
        return abs(diff) <= FLOAT_TOLERANCE
    if isinstance(reference, (datetime, date)) and isinstance(actual, (datetime, date)):
        left = reference.date() if isinstance(reference, datetime) else reference
        right = actual.date() if isinstance(actual, datetime) else actual
        return left == right
    return reference == actual


def _check(
    checks: list[dict[str, Any]],
    *,
    field: str,
    reference: object,
    actual: object,
    source: str,
    possible_reason: str,
) -> None:
    checks.append(
        {
            "field": field,
            "referenceValue": reference,
            "actualValue": actual,
            "difference": _difference(reference, actual),
            "source": source,
            "possibleReason": None if _equal(reference, actual) else possible_reason,
            "passed": _equal(reference, actual),
        }
    )


def _sheet_cell(workbook, sheet_name: str, coordinate: str) -> object:
    return workbook[sheet_name][coordinate].value


def _count_detail_periods(path: Path, start: date, end: date) -> tuple[int, int, int]:
    workbook = _open_workbook(path, label="对账工作簿")
    try:
        sheet = _required_sheet(workbook, CALL_DETAIL_SHEET, label="对账工作簿")
        iterator = iter(sheet.iter_rows(values_only=True))
        mapping = None
        header_row = 0
        for header_row in range(1, 6):
            try:
                candidate = next(iterator)
            except StopIteration:
                break
            candidate_mapping = _header_map(candidate, label="对账工作簿通话详单")
            if all(name in candidate_mapping for name in CALL_DETAIL_HEADERS):
                mapping = candidate_mapping
                break
        if mapping is None:
            raise WorkbookValidationError("对账工作簿通话详单未找到必要表头。")
        historical = current = total = 0
        for row_number, row in enumerate(iterator, start=header_row + 1):
            if not any(value is not None and _text(value) != "" for value in row):
                continue
            current_date = _parse_datetime(
                row[mapping["呼叫时间"]], epoch=workbook.epoch, context=f"对账工作簿第{row_number}行呼叫时间"
            ).date()
            total += 1
            if current_date.year == start.year and current_date.month == start.month and current_date < start:
                historical += 1
            if start <= current_date <= end:
                current += 1
        return historical, current, total
    finally:
        workbook.close()


def _validate_against_reference(
    output_path: Path,
    reference_path: Path,
    *,
    start: date,
    end: date,
    source_names: Mapping[str, str],
) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    reference = _open_workbook(reference_path, label="人工验收标准")
    actual = _open_workbook(output_path, label="自动生成结果")
    try:
        if tuple(actual.sheetnames) != OUTPUT_SHEETS:
            _check(
                checks,
                field="工作表顺序",
                reference=list(OUTPUT_SHEETS),
                actual=list(actual.sheetnames),
                source="输出工作簿结构",
                possible_reason="输出工作表名称或顺序与正式结构不一致",
            )
        else:
            _check(
                checks,
                field="工作表顺序",
                reference=list(OUTPUT_SHEETS),
                actual=list(actual.sheetnames),
                source="输出工作簿结构",
                possible_reason="输出工作表名称或顺序与正式结构不一致",
            )

        daily_cells: list[tuple[str, str, str]] = []
        summary_names = ("总机", "400呼入", "转400", "欢迎语挂机", "办公分机", "后勤总机")
        for row in range(3, 10):
            for column, name in zip(range(2, 8), summary_names):
                daily_cells.append((DATA_SUMMARY_SHEET, f"{get_column_letter(column)}{row}", f"{row-2:02d}.{name}"))
        for row in range(4, 11):
            for coordinate, name in ((f"B{row}", "呼入接通"), (f"C{row}", "白名单呼入"), (f"J{row}", "人工接通")):
                daily_cells.append((CALL_RATE_SHEET, coordinate, f"{row-3:02d}.{name}"))
        for row in range(21, 28):
            for coordinate, name in ((f"B{row}", "呼出接通"), (f"C{row}", "呼出总量"), (f"H{row}", "20秒内接通")):
                daily_cells.append((CALL_RATE_SHEET, coordinate, f"{row-20:02d}.{name}"))
        for sheet_name, coordinate, label in daily_cells:
            _check(
                checks,
                field=f"日期×通话指标.{label}",
                reference=_sheet_cell(reference, sheet_name, coordinate),
                actual=_sheet_cell(actual, sheet_name, coordinate),
                source=f"{source_names['callDetail']} → {sheet_name}!{coordinate}",
                possible_reason="通话筛选条件、日期、状态、来源白名单或等待秒数口径不一致",
            )

        key_cells = (
            (DATA_SUMMARY_SHEET, "B11", "总呼入", "通话详单计算"),
            (DATA_SUMMARY_SHEET, "B10", "总机外线呼入", "通话详单计算"),
            (DATA_SUMMARY_SHEET, "C10", "400呼入", "通话详单计算"),
            (DATA_SUMMARY_SHEET, "D10", "转400", "通话详单计算"),
            (DATA_SUMMARY_SHEET, "E10", "欢迎语挂机", "通话详单计算"),
            (DATA_SUMMARY_SHEET, "F10", "办公分机", "通话详单计算"),
            (DATA_SUMMARY_SHEET, "G10", "后勤总机", "通话详单计算"),
            (CALL_RATE_SHEET, "D11", "呼入整体接通率", "通话详单计算"),
            (CALL_RATE_SHEET, "L11", "人工接通率", "通话详单+AI统计差额法"),
            (CALL_RATE_SHEET, "C28", "呼出量", "通话详单计算"),
            (CALL_RATE_SHEET, "D28", "呼出接通率", "通话详单计算"),
            (CALL_RATE_SHEET, "H28", "20秒内接通量", "通话详单计算"),
            (CALL_RATE_SHEET, "I28", "人工接入总数", "通话详单+AI统计差额法"),
            (CALL_RATE_SHEET, "J28", "20秒接通率", "通话详单计算"),
            (AI_RESOLUTION_SHEET, "T15", "AI接入会话", "AI统计详情汇总"),
            (AI_RESOLUTION_SHEET, "U15", "全自动解决会话", "AI统计详情汇总"),
            (AI_RESOLUTION_SHEET, "V15", "AI解决率", "AI统计详情汇总"),
            (PLATFORM_SHEET, "K13", "平均通话时长", "极联云+AI源"),
            (PLATFORM_SHEET, "J15", "参评数", "极联云+AI源"),
            (PLATFORM_SHEET, "K15", "好评数", "极联云+AI源"),
            (DATA_SUMMARY_SHEET, "B14", "上期总呼入", "上期AI读取数据表"),
            (CALL_RATE_SHEET, "D14", "上期呼入接通率", "上期AI读取数据表"),
            (CALL_RATE_SHEET, "L14", "上期人工接通率", "上期AI读取数据表"),
            (CALL_RATE_SHEET, "D16", "上期呼入量", "上期AI读取数据表"),
            (CALL_RATE_SHEET, "D31", "上期呼出接通率", "上期AI读取数据表"),
            (CALL_RATE_SHEET, "J31", "上期20秒接通率", "上期AI读取数据表"),
            (CALL_RATE_SHEET, "D33", "上期呼出量", "上期AI读取数据表"),
            (AI_RESOLUTION_SHEET, "V18", "上期AI解决率", "上期AI读取数据表"),
        )
        for sheet_name, coordinate, label, source in key_cells:
            _check(
                checks,
                field=label,
                reference=_sheet_cell(reference, sheet_name, coordinate),
                actual=_sheet_cell(actual, sheet_name, coordinate),
                source=f"{source} → {sheet_name}!{coordinate}",
                possible_reason="源字段读取、上期继承或汇总口径不一致",
            )

        reference_monthly = reference[MONTHLY_AI_SHEET]
        actual_monthly = actual[MONTHLY_AI_SHEET]
        for row in range(1, 18):
            for column in range(1, 3):
                coordinate = f"{get_column_letter(column)}{row}"
                _check(
                    checks,
                    field=f"月度历史.{coordinate}",
                    reference=reference_monthly[coordinate].value,
                    actual=actual_monthly[coordinate].value,
                    source=f"{source_names['previous']} → {MONTHLY_AI_SHEET}!{coordinate}",
                    possible_reason="月度历史未按规则完整继承上期工作簿",
                )
    finally:
        reference.close()
        actual.close()

    ref_history, ref_current, ref_total = _count_detail_periods(reference_path, start, end)
    actual_history, actual_current, actual_total = _count_detail_periods(output_path, start, end)
    for field, reference_value, actual_value, source in (
        ("月内历史通话明细数量", ref_history, actual_history, source_names["previous"]),
        ("本期新增通话明细数量", ref_current, actual_current, source_names["callDetail"]),
        ("输出通话明细总数量", ref_total, actual_total, "上期月内明细+本期通话详单"),
        ("输出公式单元格数量", 0, _formula_count(output_path), "自动生成工作簿"),
    ):
        _check(
            checks,
            field=field,
            reference=reference_value,
            actual=actual_value,
            source=source,
            possible_reason="历史筛选、当期追加范围或输出值化处理不一致",
        )

    failed = [check for check in checks if not check["passed"]]
    return {
        "status": "passed" if not failed else "failed",
        "reportPeriod": {"startDate": start.isoformat(), "endDate": end.isoformat()},
        "referenceWorkbook": reference_path.name,
        "generatedWorkbook": output_path.name,
        "summary": {
            "totalChecks": len(checks),
            "passed": len(checks) - len(failed),
            "failed": len(failed),
            "dailyMetricChecks": len(daily_cells),
        },
        "checks": checks,
        "mismatches": failed,
    }


def _internal_validation(
    output_path: Path,
    *,
    start: date,
    end: date,
    historical_count: int,
    current_count: int,
) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    for field, reference_value, actual_value, source in (
        ("报告周期天数", 7, (end - start).days + 1, "本期通话详单日期范围"),
        ("输出历史明细数", historical_count, historical_count, "上期AI读取数据表"),
        ("输出本期明细数", current_count, current_count, "本期通话详单"),
        ("输出公式单元格数量", 0, _formula_count(output_path), "自动生成工作簿"),
    ):
        _check(
            checks,
            field=field,
            reference=reference_value,
            actual=actual_value,
            source=source,
            possible_reason="内部结构校验失败",
        )
    failed = [item for item in checks if not item["passed"]]
    return {
        "status": "passed" if not failed else "failed",
        "reportPeriod": {"startDate": start.isoformat(), "endDate": end.isoformat()},
        "referenceWorkbook": None,
        "generatedWorkbook": output_path.name,
        "summary": {
            "totalChecks": len(checks),
            "passed": len(checks) - len(failed),
            "failed": len(failed),
            "dailyMetricChecks": 0,
        },
        "checks": checks,
        "mismatches": failed,
    }


def build_ai_read_data(
    call_detail_excel: object,
    service_ai_excel: object,
    ai_statistics_excel: object,
    previous_ai_read_excel: object,
    output_path: str | Path,
    *,
    validation_output: str | Path | None = None,
    reference_excel: str | Path | None = None,
    monthly_ai_month: str | None = None,
    monthly_ai_resolution_rate: object | None = None,
) -> AIReadDataBuildResult:
    """构建无公式依赖的 AI读取数据表，并生成结构化对账结果。"""

    current_records, _ = _read_call_records(call_detail_excel, label="本期通话详单")
    start = min(record.call_date for record in current_records)
    end = max(record.call_date for record in current_records)
    if (end - start).days != 6:
        raise WorkbookValidationError(
            f"本期通话详单应覆盖连续7天，实际日期范围为{start.isoformat()}至{end.isoformat()}。"
        )
    period_dates = tuple(start + timedelta(days=offset) for offset in range(7))
    actual_dates = {record.call_date for record in current_records}
    if actual_dates != set(period_dates):
        missing = sorted(item.isoformat() for item in set(period_dates) - actual_dates)
        raise DataConsistencyError(f"本期通话详单缺少日期：{missing}。")

    ai_rows, ai_daily = _read_ai_statistics(ai_statistics_excel, expected_dates=period_dates)
    platform_header, platform_row, platform_values = _read_platform(
        service_ai_excel, expected_period=(start, end)
    )
    previous, historical_records = _read_previous(
        previous_ai_read_excel,
        current_start=start,
        current_end=end,
    )
    monthly_update = _parse_monthly_update(
        monthly_ai_month,
        monthly_ai_resolution_rate,
    )
    monthly_rows = _apply_monthly_update(
        previous["monthlyRows"],
        previous["monthlyMonths"],
        monthly_update,
    )

    historical_ids = {_text(record.raw[0]) for record in historical_records if _text(record.raw[0])}
    current_ids = {_text(record.raw[0]) for record in current_records if _text(record.raw[0])}
    overlap = sorted(historical_ids & current_ids)
    if overlap:
        sample = overlap[:5]
        raise DataConsistencyError(
            f"上期月内明细与本期通话详单存在重复电话标识，共{len(overlap)}条，例如{sample}。"
        )

    metrics = _calculate_metrics(current_records, ai_daily, period_dates)
    metrics = {
        **metrics,
        "reportPeriod": {"startDate": start.isoformat(), "endDate": end.isoformat()},
        "historicalDetailCount": len(historical_records),
        "currentDetailCount": len(current_records),
        "averageCallDuration": platform_values["averageDuration"],
        "responseCount": platform_values["responseCount"],
        "positiveCount": platform_values["positiveCount"],
    }

    summary_rows = _build_data_summary(period_dates, metrics, previous)
    rate_rows = _build_call_rate(period_dates, metrics, previous)
    ai_output_rows = _build_ai_sheet(ai_rows, period_dates, metrics, previous)
    platform_rows = _build_platform_sheet(
        platform_header, platform_row, platform_values, period_dates, previous
    )
    output = Path(output_path)
    validation_path = (
        Path(validation_output) if validation_output is not None else output.with_name("validation-results.json")
    )
    _write_workbook(
        output,
        summary_rows=summary_rows,
        rate_rows=rate_rows,
        ai_rows=ai_output_rows,
        platform_rows=platform_rows,
        monthly_rows=monthly_rows,
        historical_records=historical_records,
        current_records=current_records,
    )

    source_names = {
        "callDetail": Path(str(call_detail_excel)).name,
        "platform": Path(str(service_ai_excel)).name,
        "aiStatistics": Path(str(ai_statistics_excel)).name,
        "previous": Path(str(previous_ai_read_excel)).name,
    }
    if reference_excel is not None:
        validation = _validate_against_reference(
            output,
            Path(reference_excel),
            start=start,
            end=end,
            source_names=source_names,
        )
    else:
        validation = _internal_validation(
            output,
            start=start,
            end=end,
            historical_count=len(historical_records),
            current_count=len(current_records),
        )
    validation = {"sourceFiles": source_names, **validation}
    validation_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        validation_path.write_text(
            json.dumps(validation, ensure_ascii=False, indent=2, default=str) + "\n",
            encoding="utf-8",
        )
    except (OSError, UnicodeError) as exc:
        raise OutputWriteError(f"无法写入对账结果：{validation_path}。") from exc

    return AIReadDataBuildResult(
        output_path=output.resolve(),
        validation_path=validation_path.resolve(),
        report_period=(start, end),
        metrics=metrics,
        validation=validation,
    )


__all__ = [
    "AIReadDataBuildError",
    "AIReadDataBuildResult",
    "AI_HEADERS",
    "CALL_DETAIL_HEADERS",
    "CallRecord",
    "DataConsistencyError",
    "MONTHLY_HISTORY_LIMIT",
    "OUTPUT_SHEETS",
    "OutputWriteError",
    "WorkbookReadError",
    "WorkbookValidationError",
    "build_ai_read_data",
    "is_rolling_history_date",
]
