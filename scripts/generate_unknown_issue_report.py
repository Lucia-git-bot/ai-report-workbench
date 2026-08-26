"""命令行运行未知问题分析并生成四工作表 Excel。

示例：
    python scripts/generate_unknown_issue_report.py unknown.xlsx knowledge.xlsx \
        --ai-provider your_package.provider:create_provider \
        --output outputs/unknown-issue/report.xlsx

历史验收也可以使用可审计的 AI JSON 回放：
    python scripts/generate_unknown_issue_report.py unknown.xlsx knowledge.xlsx \
        --ai-replay tests/fixtures/unknown_issue_historical_replay.json
"""

from __future__ import annotations

import argparse
import importlib
import inspect
import json
import os
import sys
from decimal import Decimal
from pathlib import Path
from time import perf_counter
from typing import Sequence

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.services.unknown_issue_processor import (  # noqa: E402
    AIMatchCandidate,
    AINewFAQReview,
    AIClassificationResult,
    AIGroupDecision,
    AIOutputValidationError,
    IssueDisposition,
    MatchClassification,
    UnknownIssueAnalysis,
    UnknownIssueProcessingError,
    analyze_unknown_issues,
)


SHEET_HIGH_FREQUENCY = "高频疑似新增问题"
SHEET_KNOWLEDGE_MATCH = "知识库匹配结果"
# Excel 禁止半角斜杠“/”出现在工作表名中，使用视觉等价的全角斜杠。
SHEET_MANUAL_REVIEW = "部分匹配／人工确认"
SHEET_FINAL_CANDIDATES = "最终新增FAQ候选"
OUTPUT_HEADERS = (
    "原始问题",
    "标准问法",
    "类别",
    "询问次数",
    "原始问题数量",
    "匹配知识库问题",
    "答案摘要",
    "匹配率",
    "判断理由",
    "建议处理",
)


class ReplayAIProvider:
    """从JSON回放AI语义判断，用于离线验收和可重复测试。"""

    def __init__(self, payload: dict) -> None:
        self.payload = payload

    @classmethod
    def from_path(cls, path: str | Path) -> "ReplayAIProvider":
        file_path = Path(path)
        try:
            payload = json.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise AIOutputValidationError(
                f"无法读取AI回放文件“{file_path.name}”：{exc}"
            ) from exc
        if not isinstance(payload, dict):
            raise AIOutputValidationError("AI回放文件顶层必须是JSON对象。")
        return cls(payload)

    def classify_and_group(self, rows):
        group_specs = self.payload.get("groups")
        if not isinstance(group_specs, list) or not group_specs:
            raise AIOutputValidationError("AI回放文件缺少非空的groups列表。")

        rows_by_excel_row = {row.excel_row: row for row in rows}
        unassigned = {row.source_order for row in rows}
        decisions: list[AIGroupDecision] = []
        for index, spec in enumerate(group_specs, start=1):
            if not isinstance(spec, dict):
                raise AIOutputValidationError(f"AI回放groups第{index}项必须是对象。")
            if spec.get("remaining") is True:
                orders = tuple(sorted(unassigned))
            elif "source_excel_rows" in spec:
                excel_rows = spec.get("source_excel_rows")
                if not isinstance(excel_rows, list):
                    raise AIOutputValidationError(
                        f"AI回放groups第{index}项的source_excel_rows必须是列表。"
                    )
                try:
                    orders = tuple(
                        rows_by_excel_row[int(excel_row)].source_order
                        for excel_row in excel_rows
                    )
                except (KeyError, TypeError, ValueError):
                    raise AIOutputValidationError(
                        f"AI回放groups第{index}项引用了不存在的Excel行。"
                    ) from None
            else:
                keywords = spec.get("question_contains_any")
                if not isinstance(keywords, list) or not all(
                    isinstance(item, str) and item for item in keywords
                ):
                    raise AIOutputValidationError(
                        f"AI回放groups第{index}项必须提供question_contains_any列表、"
                        "source_excel_rows列表或remaining=true。"
                    )
                orders = tuple(
                    row.source_order
                    for row in rows
                    if row.source_order in unassigned
                    and any(
                        keyword.casefold() in row.question.casefold()
                        for keyword in keywords
                    )
                )
            if not orders:
                raise AIOutputValidationError(
                    f"AI回放groups第{index}项没有匹配到任何未分配的原始问题。"
                )
            unassigned.difference_update(orders)
            try:
                disposition = IssueDisposition(spec.get("disposition"))
            except ValueError:
                raise AIOutputValidationError(
                    f"AI回放groups第{index}项的disposition无效。"
                ) from None
            decisions.append(
                AIGroupDecision(
                    source_orders=orders,
                    disposition=disposition,
                    standard_question=str(spec.get("standard_question", "")),
                    category=str(spec.get("category", "")),
                    reason=str(spec.get("reason", "")),
                    manual_confirmation_point=str(
                        spec.get("manual_confirmation_point", "")
                    ),
                )
            )

        if unassigned:
            raise AIOutputValidationError(
                f"AI回放文件仍有{len(unassigned)}条原始问题未分组；"
                "请在groups末尾增加remaining=true的直接删除分组。"
            )
        return AIClassificationResult(groups=tuple(decisions))

    @staticmethod
    def _resolve_knowledge_order(spec: dict, knowledge_items) -> int | None:
        if spec.get("knowledge_source_order") is None and not any(
            key in spec
            for key in ("knowledge_source_order", "knowledge_excel_row", "knowledge_contains")
        ):
            return None
        if "knowledge_source_order" in spec:
            value = spec.get("knowledge_source_order")
            return None if value is None else int(value)
        if "knowledge_excel_row" in spec:
            excel_row = int(spec["knowledge_excel_row"])
            for item in knowledge_items:
                if item.excel_row == excel_row:
                    return item.source_order
            raise AIOutputValidationError(
                f"AI回放引用的知识库Excel第{excel_row}行不存在。"
            )
        keyword = str(spec.get("knowledge_contains", ""))
        for item in knowledge_items:
            if keyword.casefold() in item.question.casefold():
                return item.source_order
        for item in knowledge_items:
            if keyword.casefold() in item.answer.casefold():
                return item.source_order
        raise AIOutputValidationError(f"知识库中未找到包含“{keyword}”的候选。")

    def score_knowledge_matches(self, issue, knowledge_items):
        all_matches = self.payload.get("matches")
        specs = all_matches.get(issue.standard_question) if isinstance(all_matches, dict) else None
        if not isinstance(specs, list) or not specs:
            raise AIOutputValidationError(
                f"AI回放文件没有“{issue.standard_question}”的知识库匹配结果。"
            )
        candidates = []
        for spec in specs:
            if not isinstance(spec, dict):
                raise AIOutputValidationError("AI回放matches中的候选必须是对象。")
            candidates.append(
                AIMatchCandidate(
                    knowledge_source_order=self._resolve_knowledge_order(
                        spec, knowledge_items
                    ),
                    intent_score=spec.get("intent_score"),
                    answer_score=spec.get("answer_score"),
                    condition_score=spec.get("condition_score"),
                    category_score=spec.get("category_score"),
                    answer_summary=str(spec.get("answer_summary", "")),
                    reason=str(spec.get("reason", "")),
                    suggested_action=str(spec.get("suggested_action", "")),
                    confirmation_point=str(spec.get("confirmation_point", "")),
                )
            )
        return tuple(candidates)

    def review_new_faq_candidate(self, issue, match):
        all_reviews = self.payload.get("new_faq_reviews")
        spec = all_reviews.get(issue.standard_question) if isinstance(all_reviews, dict) else None
        if not isinstance(spec, dict):
            raise AIOutputValidationError(
                f"AI回放文件没有“{issue.standard_question}”的新增FAQ复核结果。"
            )
        return AINewFAQReview(
            is_universal=spec.get("is_universal"),
            is_repeatable=spec.get("is_repeatable"),
            has_stable_answer=spec.get("has_stable_answer"),
            is_suitable_for_faq=spec.get("is_suitable_for_faq"),
            reason=str(spec.get("reason", "")),
        )


def load_ai_provider(spec: str):
    """从module:attribute加载真实AI provider实例或无参数工厂。"""

    if ":" not in spec:
        raise AIOutputValidationError("AI provider格式应为module:attribute。")
    module_name, attribute_name = spec.split(":", 1)
    try:
        target = getattr(importlib.import_module(module_name), attribute_name)
    except (ImportError, AttributeError) as exc:
        raise AIOutputValidationError(f"无法加载AI provider“{spec}”：{exc}") from exc

    required_methods = (
        "classify_and_group",
        "score_knowledge_matches",
        "review_new_faq_candidate",
    )
    if inspect.isclass(target):
        provider = target()
    elif all(callable(getattr(target, name, None)) for name in required_methods):
        provider = target
    elif callable(target):
        provider = target()
    else:
        provider = target
    missing = [name for name in required_methods if not callable(getattr(provider, name, None))]
    if missing:
        raise AIOutputValidationError(
            f"AI provider“{spec}”缺少方法：{'、'.join(missing)}。"
        )
    return provider


def _excel_number(value: Decimal) -> int | float:
    integral = value.to_integral_value()
    return int(integral) if value == integral else float(value)


def _original_questions(issue) -> str:
    return "\n".join(issue.original_questions)


def _combined_reason(*parts: str) -> str:
    return "；".join(part.strip("； ") for part in parts if part and part.strip("； "))


def _match_row(match) -> tuple:
    primary = match.primary_candidate
    knowledge_question = (
        primary.knowledge_item.question if primary.knowledge_item is not None else ""
    )
    return (
        _original_questions(match.issue),
        match.issue.standard_question,
        match.issue.category,
        _excel_number(match.issue.merged_inquiry_count),
        match.issue.original_question_count,
        knowledge_question,
        primary.answer_summary,
        primary.match_rate / 100,
        primary.reason,
        match.recommended_action,
    )


def analysis_rows(analysis: UnknownIssueAnalysis) -> dict[str, list[tuple]]:
    matches_by_id = {item.issue.issue_id: item for item in analysis.knowledge_matches}
    high_rows = [
        _match_row(matches_by_id[issue.issue_id])
        for issue in analysis.classification.high_frequency_issues
    ]
    match_rows = [_match_row(item) for item in analysis.knowledge_matches]

    manual_rows = []
    for item in analysis.manual_review:
        knowledge_question = (
            item.possible_match.knowledge_item.question
            if item.possible_match is not None
            and item.possible_match.knowledge_item is not None
            else ""
        )
        answer_summary = (
            item.possible_match.answer_summary if item.possible_match is not None else ""
        )
        manual_rows.append(
            (
                _original_questions(item.issue),
                item.issue.standard_question,
                item.issue.category,
                _excel_number(item.issue.merged_inquiry_count),
                item.issue.original_question_count,
                knowledge_question,
                answer_summary,
                None if item.match_rate is None else item.match_rate / 100,
                _combined_reason(item.uncertain_reason, item.confirmation_point),
                "人工确认",
            )
        )

    final_rows = []
    for item in analysis.final_new_faq_candidates:
        match = item.match
        primary = match.primary_candidate
        knowledge_question = (
            primary.knowledge_item.question if primary.knowledge_item is not None else ""
        )
        final_rows.append(
            (
                _original_questions(match.issue),
                match.issue.standard_question,
                match.issue.category,
                _excel_number(match.issue.merged_inquiry_count),
                match.issue.original_question_count,
                knowledge_question,
                primary.answer_summary,
                primary.match_rate / 100,
                _combined_reason(primary.reason, item.review.reason),
                "建议新增FAQ",
            )
        )
    return {
        SHEET_HIGH_FREQUENCY: high_rows,
        SHEET_KNOWLEDGE_MATCH: match_rows,
        SHEET_MANUAL_REVIEW: manual_rows,
        SHEET_FINAL_CANDIDATES: final_rows,
    }


def _style_sheet(sheet, rows: Sequence[tuple]) -> None:
    header_fill = PatternFill("solid", fgColor="1F4E78")
    alternate_fill = PatternFill("solid", fgColor="F4F8FC")
    thin = Side(style="thin", color="D9E2F3")
    bottom_border = Border(bottom=thin)
    widths = (48, 40, 22, 14, 14, 40, 48, 12, 52, 22)

    sheet.sheet_view.showGridLines = False
    sheet.freeze_panes = "A2"
    sheet.append(OUTPUT_HEADERS)
    for row in rows:
        sheet.append(row)

    for cell in sheet[1]:
        cell.fill = header_fill
        cell.font = Font(name="Microsoft YaHei", size=11, bold=True, color="FFFFFF")
        cell.alignment = Alignment(horizontal="center", vertical="center")
    sheet.row_dimensions[1].height = 28

    for row_index in range(2, sheet.max_row + 1):
        if row_index % 2 == 0:
            for cell in sheet[row_index]:
                cell.fill = alternate_fill
        for column_index, cell in enumerate(sheet[row_index], start=1):
            cell.font = Font(name="Microsoft YaHei", size=10, color="0F172A")
            cell.alignment = Alignment(
                horizontal="center" if column_index in (4, 5, 8, 10) else "left",
                vertical="center",
                wrap_text=True,
            )
            cell.border = bottom_border
            if isinstance(cell.value, str):
                cell.data_type = "s"
        sheet.cell(row=row_index, column=4).number_format = "#,##0"
        sheet.cell(row=row_index, column=5).number_format = "#,##0"
        sheet.cell(row=row_index, column=8).number_format = "0%"
        sheet.row_dimensions[row_index].height = 42

    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.auto_filter.ref = f"A1:J{max(sheet.max_row, 1)}"


def export_unknown_issue_excel(
    analysis: UnknownIssueAnalysis,
    output_path: str | Path,
    *,
    provider_label: str,
) -> Path:
    """将processor结构化结果导出为四工作表Excel。"""

    output = Path(output_path)
    workbook = Workbook()
    workbook.remove(workbook.active)
    workbook.properties.title = "未知问题分析V0.1"
    workbook.properties.subject = "未知问题清洗、知识库匹配与新增FAQ候选"
    workbook.properties.description = f"AI provider: {provider_label}"
    rows_by_sheet = analysis_rows(analysis)
    for title in (
        SHEET_HIGH_FREQUENCY,
        SHEET_KNOWLEDGE_MATCH,
        SHEET_MANUAL_REVIEW,
        SHEET_FINAL_CANDIDATES,
    ):
        sheet = workbook.create_sheet(title)
        _style_sheet(sheet, rows_by_sheet[title])
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        workbook.save(output)
    except (OSError, PermissionError, ValueError) as exc:
        raise UnknownIssueProcessingError(f"无法保存输出Excel“{output}”：{exc}") from exc
    finally:
        workbook.close()
    return output


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="运行未知问题分析V0.1并生成四工作表Excel。"
    )
    parser.add_argument("unknown_issue_excel", type=Path, help="未知问题Excel路径")
    parser.add_argument("knowledge_base_excel", type=Path, help="AI知识库Excel路径")
    parser.add_argument(
        "--output",
        type=Path,
        default=PROJECT_ROOT / "outputs" / "unknown-issue-v0.1" / "未知问题分析结果.xlsx",
        help="输出Excel路径",
    )
    ai_group = parser.add_mutually_exclusive_group()
    ai_group.add_argument(
        "--ai-provider",
        help="真实AI provider，格式为module:attribute；也可由UNKNOWN_ISSUE_AI_PROVIDER提供",
    )
    ai_group.add_argument("--ai-replay", type=Path, help="离线AI结果回放JSON路径")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    provider_spec = args.ai_provider or os.environ.get("UNKNOWN_ISSUE_AI_PROVIDER")
    if args.ai_replay is not None:
        provider = ReplayAIProvider.from_path(args.ai_replay)
        provider_label = f"replay:{args.ai_replay.name}"
    elif provider_spec:
        provider = load_ai_provider(provider_spec)
        provider_label = provider_spec
    else:
        parser.error(
            "未配置AI分析器。请提供--ai-provider module:attribute、"
            "--ai-replay 文件，或设置UNKNOWN_ISSUE_AI_PROVIDER。"
        )

    started = perf_counter()
    try:
        analysis = analyze_unknown_issues(
            args.unknown_issue_excel,
            args.knowledge_base_excel,
            provider,
        )
        output = export_unknown_issue_excel(
            analysis,
            args.output,
            provider_label=provider_label,
        )
    except UnknownIssueProcessingError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    elapsed = perf_counter() - started
    match_counts = {
        classification: sum(
            item.classification is classification
            for item in analysis.knowledge_matches
        )
        for classification in MatchClassification
    }
    print(f"Output: {output.resolve()}")
    print(f"ElapsedSeconds: {elapsed:.3f}")
    print(
        "Summary: "
        f"high_frequency={len(analysis.classification.high_frequency_issues)}, "
        f"matched={match_counts[MatchClassification.MATCHED]}, "
        f"partial={match_counts[MatchClassification.PARTIAL]}, "
        f"unmatched={match_counts[MatchClassification.UNMATCHED]}, "
        f"manual_review={len(analysis.manual_review)}, "
        f"final_new_faq={len(analysis.final_new_faq_candidates)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
