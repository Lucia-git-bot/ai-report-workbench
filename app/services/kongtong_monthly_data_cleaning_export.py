"""Full-fidelity Excel export of the stored Kongtong monthly cleaning result.

The export reads the already-persisted artifact and never re-runs the cleaning
rules, so the workbook can be round-tripped and compared against the stored
values.  Monthly aggregates, every per-day record, the source-file metadata and
the metric formulas are all included.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.services.report_cycle_store import ReportCycleIntegrityError


SUMMARY_SHEET = "清洗结果汇总"
SOURCE_SHEET = "源文件信息"
STATUS_SHEET = "周期与状态"

# Sheet name, module key, Chinese label, per-day columns, monthly metric formulae.
MODULES: tuple[tuple[str, str, str, dict[str, str], dict[str, str]], ...] = (
    (
        "呼入明细",
        "inbound",
        "呼入统计",
        {
            "date": "日期",
            "total_calls": "呼入总量",
            "human_answered_calls": "人工接起量",
            "human_answer_rate": "人工接起率",
            "answered_within_30_seconds": "30秒内接起量",
            "answered_within_30_seconds_rate": "30秒内接起率",
            "source_record_present": "源记录存在",
        },
        {
            "total_calls": "呼入总量",
            "human_answered_calls": "人工接起量",
            "human_answer_rate": "人工接起率＝人工接起量÷呼入总量",
            "answered_within_30_seconds": "30秒内接起量",
            "answered_within_30_seconds_rate": "30秒内接起率＝30秒内接起量÷呼入总量",
        },
    ),
    (
        "呼出明细",
        "outbound",
        "呼出统计",
        {
            "date": "日期",
            "total_calls": "呼出总量",
            "successful_calls": "呼出成功量",
            "failed_calls": "呼出失败量",
            "success_rate": "呼出成功率",
            "source_record_present": "源记录存在",
        },
        {
            "total_calls": "呼出总量",
            "successful_calls": "呼出成功量",
            "failed_calls": "呼出失败量",
            "success_rate": "呼出成功率＝呼出成功量÷呼出总量",
        },
    ),
    (
        "AI客服明细",
        "ai",
        "AI智能客服",
        {
            "date": "日期",
            "connected_sessions": "接通会话量",
            "fully_resolved_sessions": "完全解决量",
            "self_service_resolution_rate": "自助解决率",
            "source_record_present": "源记录存在",
        },
        {
            "connected_sessions": "接通会话量",
            "fully_resolved_sessions": "完全解决量",
            "self_service_resolution_rate": "自助解决率＝完全解决量÷接通会话量",
        },
    ),
    (
        "IM服务明细",
        "im",
        "IM在线服务",
        {
            "date": "日期",
            "total_sessions": "会话总量",
            "robot_sessions": "机器人会话量",
            "human_sessions": "人工会话量",
            "auto_resolution_rate": "自动解决率",
            "source_record_present": "源记录存在",
        },
        {
            "total_sessions": "会话总量",
            "robot_sessions": "机器人会话量",
            "human_sessions": "人工会话量",
            "auto_resolution_rate": "自动解决率＝机器人会话量÷会话总量",
        },
    ),
)


def export_kongtong_monthly_cleaning_excel(
    payload: Mapping[str, Any],
    path: str | Path,
    *,
    metadata: Mapping[str, Any] | None = None,
) -> Path:
    """Write the complete cleaning result to ``path`` and return it."""

    data = payload.get("data")
    if not isinstance(data, Mapping):
        raise ReportCycleIntegrityError("数据清洗结果缺少标准业务数据。")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    header_fill = PatternFill("solid", fgColor="5B9BD5")
    stripe_fill = PatternFill("solid", fgColor="DDEBF7")

    workbook = Workbook()
    summary = workbook.active
    summary.title = SUMMARY_SHEET
    summary.append(["模块", "指标", "数值", "口径说明"])
    for _, module_key, label, _, monthly_labels in MODULES:
        module = data.get(module_key)
        if not isinstance(module, Mapping):
            raise ReportCycleIntegrityError(f"数据清洗结果缺少{label}月度汇总。")
        monthly = module.get("monthly")
        if not isinstance(monthly, Mapping):
            raise ReportCycleIntegrityError(f"数据清洗结果缺少{label}月度汇总。")
        for key, key_label in monthly_labels.items():
            summary.append([label, key_label, monthly.get(key), key_label])

    status = workbook.create_sheet(STATUS_SHEET)
    status.append(["项目", "值"])
    period = payload.get("period") or {}
    status.append(["客户ID", payload.get("customer_id")])
    status.append(["报告类型", payload.get("report_type")])
    status.append(["报告月份", payload.get("period_key")])
    status.append(["周期开始", period.get("start_date")])
    status.append(["周期结束", period.get("end_date")])
    status.append(["天数", period.get("day_count")])
    status.append(["数据schema版本", payload.get("schema_version")])
    validation = payload.get("validation") or {}
    status.append(["校验状态", validation.get("status")])
    if metadata:
        status.append(["审核状态", metadata.get("status")])
        status.append(["确认时间", metadata.get("confirmedAt")])
        status.append(["更新时间", metadata.get("updatedAt")])
        status.append(["数据校验值(sha256)", metadata.get("dataSha256")])

    for sheet_name, module_key, label, daily_labels, _ in MODULES:
        module = data[module_key]
        daily = module.get("daily")
        if not isinstance(daily, Sequence):
            raise ReportCycleIntegrityError(f"数据清洗结果的{label}每日数据不完整。")
        sheet = workbook.create_sheet(sheet_name)
        columns = list(daily_labels)
        sheet.append([daily_labels[key] for key in columns])
        for record in daily:
            if not isinstance(record, Mapping):
                raise ReportCycleIntegrityError(f"数据清洗结果的{label}每日数据格式错误。")
            sheet.append([_cell_value(record.get(key)) for key in columns])
        _style_sheet(sheet, header_fill, stripe_fill, widths=(14, 14, 14, 14, 14, 14, 14))

    source = workbook.create_sheet(SOURCE_SHEET)
    source.append(["角色", "文件名", "工作表", "字节数", "sha256"])
    for item in payload.get("source_files") or []:
        source.append(
            [
                item.get("role"),
                item.get("file_name"),
                item.get("sheet_name"),
                item.get("size_bytes"),
                item.get("sha256"),
            ]
        )
    _style_sheet(source, header_fill, stripe_fill, widths=(14, 44, 22, 12, 66))

    _style_sheet(summary, header_fill, stripe_fill, widths=(16, 34, 18, 46))
    _style_sheet(status, header_fill, stripe_fill, widths=(22, 44))
    workbook.save(target)
    workbook.close()
    return target


def _cell_value(value: Any) -> Any:
    if isinstance(value, bool):
        return "是" if value else "否"
    return value


def _style_sheet(
    sheet: Any,
    header_fill: PatternFill,
    stripe_fill: PatternFill,
    *,
    widths: Sequence[int],
) -> None:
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
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.row_dimensions[1].height = 24
    sheet.freeze_panes = "A2"


def cleaning_export_filename(payload: Mapping[str, Any]) -> str:
    period_key = str(payload.get("period_key") or "")
    year, _, month = period_key.partition("-")
    label = f"{year}年{int(month)}月" if year and month.isdigit() else period_key
    return f"崆峒胜境数据清洗结果_{label}.xlsx"


__all__ = [
    "MODULES",
    "SUMMARY_SHEET",
    "cleaning_export_filename",
    "export_kongtong_monthly_cleaning_excel",
]
