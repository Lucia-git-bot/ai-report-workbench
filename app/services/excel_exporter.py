from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook
from openpyxl.cell.cell import Cell
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from app.services.intent_engine import OUTPUT_SHEET
from app.services.models import AnalysisResult


HEADERS = ("序号", "意图名称", "咨询次数", "咨询占比", "排名环比变化")


def _number(value: Decimal) -> int | float:
    integral = value.to_integral_value()
    return int(integral) if value == integral else float(value)


def _font(color: str = "000000", *, bold: bool = False, size: int = 11) -> Font:
    return Font(name="Microsoft YaHei", size=size, bold=bold, color=color)


def _rank_color(cell: Cell, change: str) -> None:
    if change.startswith("↑"):
        cell.font = _font("FF0000")
    elif change.startswith("↓"):
        cell.font = _font("00B050")
    elif change == "新上榜":
        cell.font = _font("FFC000")
    else:
        cell.font = _font()


def export_analysis(result: AnalysisResult, output_path: str | Path) -> Path:
    output = Path(output_path)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = OUTPUT_SHEET
    sheet.sheet_view.showGridLines = False

    title_fill = PatternFill("solid", fgColor="FFC000")
    header_fill = PatternFill("solid", fgColor="FFF2CC")
    stats_fill = PatternFill("solid", fgColor="FFF8E1")
    tail_fill = PatternFill("solid", fgColor="F2F2F2")
    summary_fill = PatternFill("solid", fgColor="FFC000")
    ps_fill = PatternFill("solid", fgColor="F7F7F7")
    thin = Side(style="thin", color="000000")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    centered = Alignment(horizontal="center", vertical="center", wrap_text=True)

    sheet.merge_cells("A1:E1")
    sheet["A1"] = result.title
    sheet["A1"].fill = title_fill
    sheet["A1"].font = _font(bold=True, size=14)
    sheet["A1"].alignment = centered

    header_row = 3 if result.show_statistics_row else 2
    if result.show_statistics_row:
        sheet.merge_cells("A2:E2")
        sheet["A2"] = (
            f"清洗后总命中次数：{_number(result.current.total_hit_count)}    "
            f"有效意图数：{result.current.intent_count}"
        )
        sheet["A2"].fill = stats_fill
        sheet["A2"].font = _font(bold=True)
        sheet["A2"].alignment = centered

    for column, header in enumerate(HEADERS, start=1):
        cell = sheet.cell(header_row, column, header)
        cell.fill = header_fill
        cell.font = _font(bold=True)
        cell.alignment = centered

    data_start = header_row + 1
    for offset, item in enumerate(result.top20):
        row = data_start + offset
        values = (item.rank, item.intent_name, _number(item.hit_count), float(item.share), item.rank_change)
        for column, value in enumerate(values, start=1):
            cell = sheet.cell(row, column, value)
            cell.font = _font()
            cell.alignment = Alignment(
                horizontal="left" if column == 2 else "center",
                vertical="center",
                wrap_text=True,
            )
        sheet.cell(row, 2).data_type = "s"
        sheet.cell(row, 4).number_format = "0.00%"
        _rank_color(sheet.cell(row, 5), item.rank_change)

    last_data_row = data_start + len(result.top20) - 1
    if result.long_tail is not None:
        last_data_row += 1
        tail_values = (
            result.long_tail.sequence,
            result.long_tail.intent_name,
            _number(result.long_tail.hit_count),
            float(result.long_tail.share),
            "",
        )
        for column, value in enumerate(tail_values, start=1):
            cell = sheet.cell(last_data_row, column, value)
            cell.fill = tail_fill
            cell.font = _font(bold=True)
            cell.alignment = Alignment(
                horizontal="left" if column == 2 else "center",
                vertical="center",
                wrap_text=True,
            )
        sheet.cell(last_data_row, 4).number_format = "0.00%"

    for row in sheet.iter_rows(min_row=1, max_row=last_data_row, min_col=1, max_col=5):
        for cell in row:
            cell.border = border

    summary_start = 3
    for index, line in enumerate(result.summary_lines):
        row = summary_start + index
        sheet.merge_cells(start_row=row, start_column=7, end_row=row, end_column=13)
        cell = sheet.cell(row, 7, line)
        cell.font = _font(color="7F7F7F" if line.startswith("PS：") else "000000", bold=index == 0)
        cell.fill = summary_fill if index == 0 else ps_fill if line.startswith("PS：") else PatternFill("solid", fgColor="FFFFFF")
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
        for column in range(7, 14):
            sheet.cell(row, column).border = border
        sheet.row_dimensions[row].height = 28 if index == 0 or line.startswith("PS：") else 42

    sheet.row_dimensions[1].height = 31
    if result.show_statistics_row:
        sheet.row_dimensions[2].height = 25
    sheet.row_dimensions[header_row].height = 25
    for row in range(data_start, last_data_row + 1):
        sheet.row_dimensions[row].height = 24

    widths = {"A": 9, "B": 34, "C": 13, "D": 13, "E": 17, "F": 3}
    for column, width in widths.items():
        sheet.column_dimensions[column].width = width
    for column in "GHIJKLM":
        sheet.column_dimensions[column].width = 12

    sheet.freeze_panes = f"A{data_start}"
    sheet.auto_filter.ref = f"A{header_row}:E{last_data_row}"
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.print_area = f"A1:M{max(last_data_row, summary_start + len(result.summary_lines) - 1)}"

    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        workbook.save(output)
    except (OSError, PermissionError, ValueError) as exc:
        raise WorkbookExportError(f"无法保存最终 Excel：{exc}") from exc
    finally:
        workbook.close()
    return output


class WorkbookExportError(Exception):
    pass
