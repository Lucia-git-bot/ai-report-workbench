from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable, Sequence

from app.config.clients import ClientConfig, get_client_config
from app.services.excel_compat import ExcelCompatibilityError, load_excel_workbook
from app.services.models import AnalysisResult, LongTail, PeriodResult, RankedIntent, SourceIntentRow


PROBLEM_SHEET = "问题"
OUTPUT_SHEET = "Top 意图排行"
REQUIRED_COLUMNS = ("场景名称", "意图名称", "命中次数")
COMMON_EXCLUDED_INTENTS = frozenset(
    {
        "转接-人工",
        "转接人工",
        "转接人工1",
        "转接人工 1",
        "服务-请求转住宿",
        "英文转人工",
        "携程机器人订单确认",
        "转接预订部",
        "转接前台",
        "OTA 平台客服来电",
        "OTA平台客服来电",
        "聊天-反问",
        "意图-重听(勿动)",
    }
)
FINAL_RANK_SHEET_NAMES = ("Top 意图排行", "Top意图排行", "TOP20意图")


class IntentAnalysisError(Exception):
    """可安全展示给网页用户的业务错误。"""


class WorkbookReadError(IntentAnalysisError):
    pass


class WorkbookValidationError(IntentAnalysisError):
    pass


def _text(value: object) -> str:
    return "" if value is None else str(value).strip()


def _parse_hit_count(value: object) -> Decimal | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        raise WorkbookValidationError("检测到无法识别的“命中次数”数据，请检查源文件。")
    normalized = str(value).strip()
    if "," in normalized:
        if not re.fullmatch(r"[+]?(?:\d{1,3}(?:,\d{3})+)(?:\.\d+)?", normalized):
            raise WorkbookValidationError("检测到无法识别的“命中次数”数据，请检查源文件。")
        normalized = normalized.replace(",", "")
    try:
        result = Decimal(normalized)
    except (InvalidOperation, ValueError):
        raise WorkbookValidationError("检测到无法识别的“命中次数”数据，请检查源文件。") from None
    if not result.is_finite() or result < 0:
        raise WorkbookValidationError("检测到无法识别的“命中次数”数据，请检查源文件。")
    return result


def _open_workbook(path: str | Path):
    try:
        return load_excel_workbook(path, read_only=True, data_only=True)
    except ExcelCompatibilityError as exc:
        raise WorkbookReadError(str(exc)) from exc


def read_problem_rows(path: str | Path) -> list[SourceIntentRow]:
    workbook = _open_workbook(path)
    try:
        if PROBLEM_SHEET not in workbook.sheetnames:
            raise WorkbookValidationError("未找到“问题”工作表，请检查上传文件。")
        sheet = workbook[PROBLEM_SHEET]
        first_row = next(sheet.iter_rows(min_row=1, max_row=1, values_only=True), ())
        headers = [_text(value) for value in first_row]
        indexes = {value: index for index, value in enumerate(headers) if value}
        missing = [name for name in REQUIRED_COLUMNS if name not in indexes]
        if missing:
            raise WorkbookValidationError(f"“问题”工作表缺少字段：{'、'.join(missing)}。")

        rows: list[SourceIntentRow] = []
        for source_order, values in enumerate(sheet.iter_rows(min_row=2, values_only=True)):
            excel_row = source_order + 2
            scene = _text(values[indexes["场景名称"]])
            intent = _text(values[indexes["意图名称"]])
            hit_count = _parse_hit_count(values[indexes["命中次数"]])
            rows.append(SourceIntentRow(excel_row, source_order, scene, intent, hit_count))
        return rows
    finally:
        workbook.close()


def clean_rows(rows: Iterable[SourceIntentRow], config: ClientConfig) -> list[SourceIntentRow]:
    base_excluded = COMMON_EXCLUDED_INTENTS if config.excluded_intents_override is None else config.excluded_intents_override
    excluded = (base_excluded | config.excluded_intents_extra) - config.protected_intents
    cleaned: list[SourceIntentRow] = []
    for row in rows:
        if not row.intent_name or row.hit_count is None or row.hit_count == 0:
            continue
        if row.scene_name == "聊天互动":
            continue
        if row.intent_name in excluded:
            continue
        cleaned.append(row)
    return cleaned


def aggregate_and_rank(rows: Sequence[SourceIntentRow], config: ClientConfig) -> PeriodResult:
    cleaned = clean_rows(rows, config)
    totals: dict[str, Decimal] = defaultdict(Decimal)
    first_seen: dict[str, int] = {}
    has_scene: dict[str, bool] = {}
    for row in cleaned:
        totals[row.intent_name] += row.hit_count or Decimal(0)
        first_seen.setdefault(row.intent_name, row.source_order)
        has_scene[row.intent_name] = has_scene.get(row.intent_name, False) or bool(row.scene_name)

    if config.tie_break_rule == "standard":
        sort_key = lambda item: (-item[1], -int(has_scene[item[0]]), first_seen[item[0]])
    else:
        sort_key = lambda item: (-item[1], first_seen[item[0]])
    ordered = sorted(totals.items(), key=sort_key)
    total = sum((count for _, count in ordered), Decimal(0))
    if total == 0:
        raise WorkbookValidationError("清洗后没有可用于统计的有效意图数据，请检查源文件或客户规则。")
    intents = tuple(
        RankedIntent(
            rank=rank,
            intent_name=name,
            hit_count=count,
            share=count / total,
            first_seen_order=first_seen[name],
            has_scene=has_scene[name],
        )
        for rank, (name, count) in enumerate(ordered, start=1)
    )
    return PeriodResult(intents=intents, total_hit_count=total, rank_source="automatic_recalculation")


def process_raw_period(path: str | Path, config: ClientConfig) -> PeriodResult:
    return aggregate_and_rank(read_problem_rows(path), config)


def _find_published_ranking(workbook) -> PeriodResult | None:
    candidates = [name for name in FINAL_RANK_SHEET_NAMES if name in workbook.sheetnames]
    for sheet_name in candidates:
        sheet = workbook[sheet_name]
        for row_index in range(1, min(sheet.max_row, 20) + 1):
            values = [_text(sheet.cell(row_index, col).value) for col in range(1, min(sheet.max_column, 20) + 1)]
            if "序号" not in values or "意图名称" not in values:
                continue
            rank_col = values.index("序号") + 1
            intent_col = values.index("意图名称") + 1
            intents: list[RankedIntent] = []
            for data_row in range(row_index + 1, sheet.max_row + 1):
                rank_value = sheet.cell(data_row, rank_col).value
                intent_name = _text(sheet.cell(data_row, intent_col).value)
                if intent_name == "其他长尾部分":
                    break
                if not intent_name and rank_value is None:
                    break
                try:
                    rank = int(rank_value)
                except (TypeError, ValueError):
                    continue
                intents.append(
                    RankedIntent(
                        rank=rank,
                        intent_name=intent_name,
                        hit_count=Decimal(0),
                        share=Decimal(0),
                        first_seen_order=rank - 1,
                        has_scene=True,
                    )
                )
            if intents:
                return PeriodResult(tuple(intents), Decimal(0), "published_ranking")
    return None


def process_previous_period(path: str | Path, config: ClientConfig) -> PeriodResult:
    workbook = _open_workbook(path)
    try:
        if PROBLEM_SHEET in workbook.sheetnames:
            workbook.close()
            return process_raw_period(path, config)
        published = _find_published_ranking(workbook)
        if published:
            return published
    finally:
        try:
            workbook.close()
        except Exception:
            pass
    raise WorkbookValidationError("未找到“问题”工作表，请检查上传文件。")


def _alias_lookup(config: ClientConfig) -> dict[str, str]:
    lookup: dict[str, str] = {}
    for canonical, aliases in config.intent_aliases.items():
        lookup[canonical] = canonical
        for alias in aliases:
            lookup[alias] = canonical
    return lookup


def _format_rank_change(current_rank: int, previous_rank: int | None) -> str:
    if previous_rank is None:
        return "新上榜"
    delta = previous_rank - current_rank
    if delta > 0:
        return f"↑{delta}"
    if delta < 0:
        return f"↓{abs(delta)}"
    return "—"


def compare_periods(current: PeriodResult, previous: PeriodResult, config: ClientConfig) -> PeriodResult:
    aliases = _alias_lookup(config)
    previous_ranks: dict[str, int] = {}
    for item in previous.intents:
        key = aliases.get(item.intent_name, item.intent_name)
        previous_ranks.setdefault(key, item.rank)
    for name, rank in config.manual_previous_ranks.items():
        previous_ranks[aliases.get(name, name)] = rank

    compared = []
    for item in current.intents:
        key = aliases.get(item.intent_name, item.intent_name)
        previous_rank = previous_ranks.get(key)
        change = _format_rank_change(item.rank, previous_rank) if item.rank <= config.ranking_change_limit else ""
        change = config.manual_rank_changes.get(item.intent_name, config.manual_rank_changes.get(key, change))
        compared.append(replace(item, previous_rank=previous_rank, rank_change=change))
    return PeriodResult(tuple(compared), current.total_hit_count, current.rank_source)


def _quoted(names: Sequence[str]) -> str:
    return "、".join(f"“{name}”" for name in names)


def build_summary(top20: Sequence[RankedIntent], config: ClientConfig) -> tuple[str, ...]:
    top3 = [item.intent_name for item in top20[:3]]
    rising = [item.intent_name for item in top20 if item.rank_change.startswith("↑")][:3]
    falling = [item.intent_name for item in top20 if item.rank_change.startswith("↓")][:3]
    new_entries = [item.intent_name for item in top20 if item.rank_change == "新上榜"][:3]

    lines = ["数据汇总：", f"本月排名 Top3 的咨询意图为{_quoted(top3)}"]
    number = 1
    if config.knowledge_base_change_note:
        if new_entries:
            lines.append(
                f"{number}）受本次知识库全面优化及意图识别口径调整影响，"
                f"{_quoted(new_entries)}等多项咨询意图为本月新上榜"
            )
        else:
            lines.append(f"{number}）本月 Top20 咨询意图中，暂无新上榜意图")
        number += 1
    if rising:
        lines.append(f"{number}）其中{_quoted(rising)}等咨询意图，环比上月排名有所上升")
    else:
        lines.append(f"{number}）本月 Top20 咨询意图中，暂无环比上月排名上升的意图")
    number += 1
    if falling:
        lines.append(f"{number}）{_quoted(falling)}等咨询意图，环比上月排名有所下降")
    else:
        lines.append(f"{number}）本月 Top20 咨询意图中，暂无环比上月排名下降的意图")
    if config.knowledge_base_change_note:
        lines.append(
            "说明：本月新上榜意图较多，排名环比受知识库优化影响，可比性弱于常规月份，"
            "建议以人工确认口径为准，重点关注咨询主题结构变化"
        )
    lines.append("PS：详细信息请见左侧表格")
    return tuple(lines)


def parse_report_period(report_month: str | None, current_filename: str) -> tuple[str, str | None]:
    value = (report_month or "").strip()
    if value:
        match = re.fullmatch(r"(20\d{2})-(0?[1-9]|1[0-2])", value)
        if not match:
            raise WorkbookValidationError("报告月份格式不正确，请使用 YYYY-MM。")
        year, month = int(match.group(1)), int(match.group(2))
        return f"{year}年{month}月", f"{year:04d}-{month:02d}"

    stem = Path(current_filename).stem
    match = re.search(r"(20\d{2})\s*[年./_-]\s*(0?[1-9]|1[0-2])\s*月?", stem)
    if match:
        year, month = int(match.group(1)), int(match.group(2))
        return f"{year}年{month}月", f"{year:04d}-{month:02d}"
    month_only = re.search(r"(?<!\d)(0?[1-9]|1[0-2])\s*月", stem)
    if month_only:
        return f"{int(month_only.group(1))}月", None
    raise WorkbookValidationError("无法从本月文件名识别报告月份，请填写报告月份。")


def build_output_filename(client_name: str, report_period: str) -> str:
    match = re.search(r"(\d{1,2})月", report_period)
    if not match:
        raise WorkbookValidationError("无法确定导出文件月份，请填写报告月份。")
    month = int(match.group(1))
    return f"{client_name}--意图分析结果--{month}月.xlsx"


def analyze(
    current_path: str | Path,
    previous_path: str | Path,
    client_id: str,
    report_month: str | None,
    current_filename: str | None = None,
) -> AnalysisResult:
    filename = current_filename or Path(current_path).name
    report_period, period_key = parse_report_period(report_month, filename)
    try:
        config = get_client_config(client_id, period_key)
    except KeyError as exc:
        raise WorkbookValidationError(str(exc.args[0])) from None
    current = process_raw_period(current_path, config)
    previous = process_previous_period(previous_path, config)
    if config.manual_previous_ranks:
        previous = replace(previous, rank_source="manual_confirmation")
    compared = compare_periods(current, previous, config)
    displayed_intents = compared.intents if config.display_mode == "full_list" else compared.intents[:20]
    tail = None
    if config.display_mode == "top20_with_long_tail":
        top_total = sum((item.hit_count for item in displayed_intents), Decimal(0))
        tail_count = compared.total_hit_count - top_total
        tail = LongTail(
            sequence=21,
            intent_name="其他长尾部分",
            hit_count=tail_count,
            share=tail_count / compared.total_hit_count,
            rank_change="",
        )
    return AnalysisResult(
        client_id=config.client_id,
        client_name=config.client_name,
        report_period=report_period,
        period_key=period_key,
        current=compared,
        previous=previous,
        top20=displayed_intents,
        long_tail=tail,
        summary_lines=build_summary(displayed_intents[: config.ranking_change_limit], config),
        output_filename=build_output_filename(config.client_name, report_period),
        title=config.title_template.format(period=report_period),
        show_statistics_row=config.show_statistics_row,
        display_mode=config.display_mode,
    )
