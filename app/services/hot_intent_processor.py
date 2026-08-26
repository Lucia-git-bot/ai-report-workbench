"""V0.1热门意图分析的唯一数据处理实现。

业务规则来源：docs/hot-intent-processing-spec.md
本模块不依赖网页或FastAPI，可被命令行、自动化测试和未来API共同调用。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable, Sequence

from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import Cell
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.worksheet.worksheet import Worksheet


SHEET_NAME = "问题"
OUTPUT_SHEET_NAME = "Top意图排行"
REQUIRED_COLUMNS = ("场景名称", "意图名称", "命中次数")
EXCLUDED_INTENTS = frozenset({"转接人工", "英文转人工", "其他-对方电话忙音"})
EXCLUDED_SCENE = "聊天互动"
OUTPUT_HEADERS = ("本周排名", "意图名称", "命中次数", "占比", "排名变化")
TOP_RANK_CHANGE_LIMIT = 20


class HotIntentProcessingError(Exception):
    """可安全展示给最终用户的热门意图处理错误。"""


class WorkbookReadError(HotIntentProcessingError):
    """Excel无法打开或格式损坏。"""


class WorkbookValidationError(HotIntentProcessingError):
    """Excel结构或字段内容不符合处理要求。"""


class WorkbookExportError(HotIntentProcessingError):
    """最终Excel无法生成或保存。"""


@dataclass(frozen=True)
class SourceIntentRow:
    """从“问题”工作表读取的一条原始记录。"""

    excel_row: int
    source_order: int
    scene_name: object
    intent_name: object
    hit_count: Decimal | None


@dataclass(frozen=True)
class RankedIntent:
    """清洗、汇总和排名后的一条意图记录。"""

    rank: int
    intent_name: str
    hit_count: Decimal
    first_seen_order: int
    share: Decimal = Decimal("0")
    previous_rank: int | None = None
    rank_change: str | None = None


@dataclass(frozen=True)
class PeriodResult:
    """单个周期清洗汇总后的结果。"""

    intents: tuple[RankedIntent, ...]
    total_hit_count: Decimal

    @property
    def intent_count(self) -> int:
        return len(self.intents)


@dataclass(frozen=True)
class HotIntentAnalysis:
    """本期、上期及最终跨期比较结果。"""

    report_period: str
    current: PeriodResult
    previous: PeriodResult


def _is_empty(value: object) -> bool:
    """只识别真实空值；不擅自清理仅含空格的意图名称。"""

    return value is None or value == ""


def _to_exact_text(value: object) -> str:
    """保留字符串原貌；非字符串值只做必要的文本化。"""

    if isinstance(value, str):
        return value
    return str(value)


def _parse_hit_count(value: object, *, file_label: str, excel_row: int) -> Decimal | None:
    if _is_empty(value):
        return None
    if isinstance(value, bool):
        raise WorkbookValidationError(
            f"{file_label}第{excel_row}行的“命中次数”不是有效数字：{value!r}。"
        )

    normalized = str(value)
    if "," in normalized:
        normalized = normalized.strip()
        if not re.fullmatch(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?", normalized):
            raise WorkbookValidationError(
                f"{file_label}第{excel_row}行的“命中次数”无法转换为有效数字：{value!r}。"
            )
        normalized = normalized.replace(",", "")
    try:
        result = Decimal(normalized)
    except (InvalidOperation, ValueError):
        raise WorkbookValidationError(
            f"{file_label}第{excel_row}行的“命中次数”无法转换为有效数字：{value!r}。"
        ) from None

    if not result.is_finite():
        raise WorkbookValidationError(
            f"{file_label}第{excel_row}行的“命中次数”不是有限数字：{value!r}。"
        )
    return result


def _open_workbook(path: str | Path):
    file_path = Path(path)
    try:
        return load_workbook(file_path, read_only=True, data_only=True)
    except (InvalidFileException, OSError, ValueError, KeyError) as exc:
        raise WorkbookReadError(
            f"无法读取Excel文件“{file_path.name}”，请确认文件存在、未损坏且为有效的.xlsx文件。"
        ) from exc
    except Exception as exc:  # openpyxl may surface malformed ZIP/XML errors.
        raise WorkbookReadError(
            f"无法读取Excel文件“{file_path.name}”，请确认文件存在、未损坏且为有效的.xlsx文件。"
        ) from exc


def read_problem_rows(path: str | Path, *, period_label: str) -> list[SourceIntentRow]:
    """读取并校验一个周期的“问题”工作表。"""

    workbook = _open_workbook(path)
    file_label = f"{period_label}文件“{Path(path).name}”"
    try:
        if SHEET_NAME not in workbook.sheetnames:
            raise WorkbookValidationError(
                f"{file_label}缺少工作表“{SHEET_NAME}”。"
            )

        sheet = workbook[SHEET_NAME]
        header_values = [cell.value for cell in next(sheet.iter_rows(min_row=1, max_row=1))]
        column_indexes = {value: index for index, value in enumerate(header_values)}
        missing = [column for column in REQUIRED_COLUMNS if column not in column_indexes]
        if missing:
            raise WorkbookValidationError(
                f"{file_label}的工作表“{SHEET_NAME}”缺少必需字段：{'、'.join(missing)}。"
            )

        rows: list[SourceIntentRow] = []
        for source_order, values in enumerate(
            sheet.iter_rows(min_row=2, values_only=True), start=0
        ):
            excel_row = source_order + 2
            scene_value = values[column_indexes["场景名称"]]
            intent_value = values[column_indexes["意图名称"]]
            hit_value = values[column_indexes["命中次数"]]
            rows.append(
                SourceIntentRow(
                    excel_row=excel_row,
                    source_order=source_order,
                    scene_name=scene_value,
                    intent_name=intent_value,
                    hit_count=_parse_hit_count(
                        hit_value,
                        file_label=file_label,
                        excel_row=excel_row,
                    ),
                )
            )
        return rows
    finally:
        workbook.close()


def clean_rows(rows: Iterable[SourceIntentRow]) -> list[SourceIntentRow]:
    """按正式业务规则逐行删除无效记录。"""

    cleaned: list[SourceIntentRow] = []
    for row in rows:
        if _is_empty(row.intent_name):
            continue
        intent_name = _to_exact_text(row.intent_name)
        scene_name = None if row.scene_name is None else _to_exact_text(row.scene_name)
        if intent_name in EXCLUDED_INTENTS:
            continue
        if scene_name == EXCLUDED_SCENE:
            continue
        if row.hit_count is None or row.hit_count == 0:
            continue
        cleaned.append(row)
    return cleaned


def aggregate_and_rank(
    original_rows: Sequence[SourceIntentRow],
    cleaned_rows: Iterable[SourceIntentRow],
) -> PeriodResult:
    """按精确意图名称汇总，并按命中次数和首次出现顺序排名。"""

    first_seen: dict[str, int] = {}
    for row in original_rows:
        if not _is_empty(row.intent_name):
            intent_name = _to_exact_text(row.intent_name)
            first_seen.setdefault(intent_name, row.source_order)

    totals: dict[str, Decimal] = {}
    for row in cleaned_rows:
        intent_name = _to_exact_text(row.intent_name)
        totals[intent_name] = totals.get(intent_name, Decimal("0")) + (row.hit_count or Decimal("0"))

    sorted_items = sorted(
        totals.items(),
        key=lambda item: (-item[1], first_seen[item[0]]),
    )
    total_hit_count = sum((hit_count for _, hit_count in sorted_items), Decimal("0"))
    intents = tuple(
        RankedIntent(
            rank=index,
            intent_name=intent_name,
            hit_count=hit_count,
            first_seen_order=first_seen[intent_name],
        )
        for index, (intent_name, hit_count) in enumerate(sorted_items, start=1)
    )
    return PeriodResult(intents=intents, total_hit_count=total_hit_count)


def process_period(path: str | Path, *, period_label: str) -> PeriodResult:
    original_rows = read_problem_rows(path, period_label=period_label)
    return aggregate_and_rank(original_rows, clean_rows(original_rows))


def _format_rank_change(current_rank: int, previous_rank: int | None) -> str:
    if previous_rank is None:
        return "新上榜"
    difference = previous_rank - current_rank
    if difference > 0:
        return f"↑{difference}"
    if difference < 0:
        return f"↓{abs(difference)}"
    return "—"


def add_comparison(
    current: PeriodResult,
    previous: PeriodResult,
) -> PeriodResult:
    previous_ranks = {item.intent_name: item.rank for item in previous.intents}
    compared = tuple(
        replace(
            item,
            previous_rank=previous_ranks.get(item.intent_name),
            rank_change=(
                _format_rank_change(item.rank, previous_ranks.get(item.intent_name))
                if item.rank <= TOP_RANK_CHANGE_LIMIT
                else None
            ),
            share=(item.hit_count / current.total_hit_count if current.total_hit_count else Decimal("0")),
        )
        for item in current.intents
    )
    return PeriodResult(intents=compared, total_hit_count=current.total_hit_count)


def analyze_hot_intents(
    current_path: str | Path,
    previous_path: str | Path,
    report_period: str,
) -> HotIntentAnalysis:
    """执行本期、上期的完整处理并返回结构化结果。"""

    if not isinstance(report_period, str) or not report_period.strip():
        raise WorkbookValidationError("报告周期不能为空，请提供例如“2026.8.17—2026.8.23”的周期文本。")

    current = process_period(current_path, period_label="本期")
    previous = process_period(previous_path, period_label="上期")
    compared_current = add_comparison(current, previous)
    return HotIntentAnalysis(
        report_period=report_period,
        current=compared_current,
        previous=previous,
    )


def _excel_number(value: Decimal) -> int | float:
    integral = value.to_integral_value()
    return int(integral) if value == integral else float(value)


def _visual_width(value: object) -> int:
    text = "" if value is None else str(value)
    return sum(2 if ord(char) > 255 else 1 for char in text)


def _auto_fit_columns(sheet: Worksheet, min_width: int = 11, max_width: int = 52) -> None:
    for column_index in range(1, sheet.max_column + 1):
        width = max(
            (_visual_width(sheet.cell(row=row_index, column=column_index).value) for row_index in range(1, sheet.max_row + 1)),
            default=min_width,
        )
        sheet.column_dimensions[get_column_letter(column_index)].width = min(
            max(width + 3, min_width), max_width
        )


def _style_rank_change(cell: Cell, rank_change: str | None) -> None:
    if not rank_change or rank_change == "—":
        cell.font = Font(name="Microsoft YaHei", size=11, color="000000")
    elif rank_change.startswith("↑"):
        cell.font = Font(name="Microsoft YaHei", size=11, color="FF0000")
    elif rank_change.startswith("↓"):
        cell.font = Font(name="Microsoft YaHei", size=11, color="00B050")
    elif rank_change == "新上榜":
        cell.font = Font(name="Microsoft YaHei", size=11, color="FFC000")


def export_hot_intent_excel(
    analysis: HotIntentAnalysis,
    output_path: str | Path,
) -> Path:
    """按照V0.1格式要求生成最终Excel。"""

    output = Path(output_path)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = OUTPUT_SHEET_NAME
    sheet.sheet_view.showGridLines = False

    last_row = 3 + analysis.current.intent_count
    sheet.merge_cells("A1:E1")
    sheet.merge_cells("A2:E2")
    sheet["A1"] = f"本周Top意图排行榜（{analysis.report_period}）"
    sheet["A2"] = (
        f"清洗后总命中次数：{_excel_number(analysis.current.total_hit_count)}"
        f"    有效意图数：{analysis.current.intent_count}"
    )

    for column_index, header in enumerate(OUTPUT_HEADERS, start=1):
        sheet.cell(row=3, column=column_index, value=header)

    for excel_row, item in enumerate(analysis.current.intents, start=4):
        values = (
            item.rank,
            item.intent_name,
            _excel_number(item.hit_count),
            float(item.share),
            item.rank_change,
        )
        for column_index, value in enumerate(values, start=1):
            cell = sheet.cell(row=excel_row, column=column_index, value=value)
            if column_index == 2:
                # Intent names are business text. Force text storage so a name
                # beginning with "=" cannot be interpreted as an Excel formula.
                cell.data_type = "s"

    title_fill = PatternFill("solid", fgColor="1F4E78")
    summary_fill = PatternFill("solid", fgColor="D9EAF7")
    header_fill = PatternFill("solid", fgColor="4472C4")
    band_fill = PatternFill("solid", fgColor="DDEBF7")
    thin_side = Side(style="thin", color="9FBAD0")
    border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    sheet["A1"].fill = title_fill
    sheet["A1"].font = Font(name="Microsoft YaHei", size=18, bold=True, color="FFFFFF")
    sheet["A1"].alignment = Alignment(horizontal="center", vertical="center")
    sheet["A2"].fill = summary_fill
    sheet["A2"].font = Font(name="Microsoft YaHei", size=12, bold=True, color="1F4E78")
    sheet["A2"].alignment = Alignment(horizontal="center", vertical="center")

    for cell in sheet[3]:
        cell.fill = header_fill
        cell.font = Font(name="Microsoft YaHei", size=11, bold=True, color="FFFFFF")
        cell.alignment = Alignment(horizontal="center", vertical="center")

    for row_index in range(4, last_row + 1):
        if row_index % 2 == 0:
            for cell in sheet[row_index]:
                cell.fill = band_fill
        for column_index in range(1, 6):
            cell = sheet.cell(row=row_index, column=column_index)
            cell.font = Font(name="Microsoft YaHei", size=11, color="000000")
            cell.alignment = Alignment(
                horizontal="left" if column_index == 2 else "center",
                vertical="center",
            )
        sheet.cell(row=row_index, column=4).number_format = "0.00%"
        _style_rank_change(
            sheet.cell(row=row_index, column=5),
            sheet.cell(row=row_index, column=5).value,
        )

    for row in sheet.iter_rows(min_row=1, max_row=last_row, min_col=1, max_col=5):
        for cell in row:
            cell.border = border
            if cell.row <= 3:
                cell.alignment = Alignment(horizontal="center", vertical="center")

    sheet.row_dimensions[1].height = 34
    sheet.row_dimensions[2].height = 27
    sheet.row_dimensions[3].height = 26
    for row_index in range(4, last_row + 1):
        sheet.row_dimensions[row_index].height = 22

    _auto_fit_columns(sheet)
    sheet.column_dimensions["B"].width = max(sheet.column_dimensions["B"].width, 36)
    sheet.freeze_panes = "A4"
    sheet.auto_filter.ref = f"A3:E{last_row}"

    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        workbook.save(output)
    except (OSError, PermissionError, ValueError) as exc:
        raise WorkbookExportError(f"无法保存最终Excel“{output}”：{exc}") from exc
    finally:
        workbook.close()
    return output


def process_and_export(
    current_path: str | Path,
    previous_path: str | Path,
    report_period: str,
    output_path: str | Path,
) -> HotIntentAnalysis:
    """供命令行及未来FastAPI复用的唯一编排入口。"""

    analysis = analyze_hot_intents(current_path, previous_path, report_period)
    export_hot_intent_excel(analysis, output_path)
    return analysis
