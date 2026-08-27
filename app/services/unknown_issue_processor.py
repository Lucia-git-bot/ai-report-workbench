"""未知问题分析 V0.1 的独立数据处理模块。

业务规则来源：docs/unknown_issue_processing_spec.md

本模块只负责 Excel 读取校验、AI 结果校验、频次聚合、排序、匹配率计算、
阈值分类和结果编排。需要语义理解的清洗、归并、匹配评分和新增 FAQ 价值
判断由 ``UnknownIssueAIProvider`` 注入，避免在 Python 中伪造业务语义规则。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from enum import Enum
from pathlib import Path
from typing import Protocol, Sequence

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.worksheet.worksheet import Worksheet


UNKNOWN_SHEET_KEYWORDS = ("未知问题", "export-unknown-issue")
UNKNOWN_REQUIRED_COLUMNS = ("问题名称", "询问次数", "询问时间", "sessionid")
KNOWLEDGE_QUESTION_FIELDS = ("标准问法", "FAQ问题", "问题", "标题", "意图名称")
KNOWLEDGE_ANSWER_FIELDS = ("答案", "回复答案", "FAQ答案", "回复内容")
KNOWLEDGE_CATEGORY_FIELD = "分类"
KNOWLEDGE_KEYWORDS_FIELD = "关键词"
HIGH_FREQUENCY_LIMIT = 20
KNOWLEDGE_CANDIDATE_LIMIT = 3

INTENT_SCORE_ANCHORS = frozenset({0, 10, 20, 30})
ANSWER_SCORE_ANCHORS = frozenset({0, 10, 20, 30, 40})
CONDITION_SCORE_ANCHORS = frozenset({0, 10, 20})
CATEGORY_SCORE_ANCHORS = frozenset({0, 5, 10})


class UnknownIssueProcessingError(Exception):
    """可安全转换为用户提示的未知问题处理异常。"""


class WorkbookReadError(UnknownIssueProcessingError):
    """Excel 文件无法读取。"""


class WorkbookValidationError(UnknownIssueProcessingError):
    """Excel 工作表、字段或字段值不符合规则。"""


class AIOutputValidationError(UnknownIssueProcessingError):
    """AI 返回内容缺失、冲突或不符合正式评分锚点。"""


class AIProcessingError(UnknownIssueProcessingError):
    """AI 分析器执行失败。"""


class IssueDisposition(str, Enum):
    HIGH_FREQUENCY = "高频疑似新增问题"
    MANUAL_REVIEW = "需人工确认"
    LOW_VALUE = "低价值问题"
    DELETE = "直接删除"


class MatchClassification(str, Enum):
    MATCHED = "匹配成功"
    PARTIAL = "部分匹配"
    UNMATCHED = "不匹配"


@dataclass(frozen=True)
class SourceUnknownIssue:
    """未知问题 Excel 中的一条非空问题记录。"""

    excel_row: int
    source_order: int
    question: str
    inquiry_count: Decimal
    inquiry_time: object
    session_id: object


@dataclass(frozen=True)
class UnknownIssueInput:
    """未知问题 Excel 的读取结果。"""

    sheet_name: str
    rows: tuple[SourceUnknownIssue, ...]
    empty_question_rows: tuple[int, ...]

    @property
    def inquiry_count_total(self) -> Decimal:
        return sum((row.inquiry_count for row in self.rows), Decimal("0"))


@dataclass(frozen=True)
class KnowledgeBaseItem:
    """知识库中的一条 FAQ，保留原始顺序供同分排序。"""

    excel_row: int
    source_order: int
    question: str
    answer: str
    category: str | None = None
    keywords: str | None = None


@dataclass(frozen=True)
class KnowledgeBaseInput:
    """知识库 Excel 的字段识别和读取结果。"""

    sheet_name: str
    question_field: str
    answer_field: str
    items: tuple[KnowledgeBaseItem, ...]


@dataclass(frozen=True)
class AIGroupDecision:
    """AI 对一组原始问题给出的清洗、归并和标准化判断。"""

    source_orders: tuple[int, ...]
    disposition: IssueDisposition
    standard_question: str = ""
    category: str = ""
    reason: str = ""
    manual_confirmation_point: str = ""


@dataclass(frozen=True)
class AIClassificationResult:
    """AI 清洗归并结果；每条非空原始记录必须且只能出现一次。"""

    groups: tuple[AIGroupDecision, ...]


@dataclass(frozen=True)
class GroupedIssue:
    """由 Python 根据 AI 分组重新计算频次和来源追溯关系。"""

    issue_id: str
    source_rows: tuple[SourceUnknownIssue, ...]
    disposition: IssueDisposition
    standard_question: str
    category: str
    reason: str
    manual_confirmation_point: str
    merged_inquiry_count: Decimal
    original_question_count: int
    first_seen_order: int
    frequency_rank: int | None = None

    @property
    def original_questions(self) -> tuple[str, ...]:
        return tuple(row.question for row in self.source_rows)


@dataclass(frozen=True)
class ClassificationOutput:
    all_groups: tuple[GroupedIssue, ...]
    high_frequency_issues: tuple[GroupedIssue, ...]
    overflow_high_frequency_issues: tuple[GroupedIssue, ...]
    manual_review_issues: tuple[GroupedIssue, ...]
    low_value_issues: tuple[GroupedIssue, ...]
    deleted_issues: tuple[GroupedIssue, ...]


@dataclass(frozen=True)
class AIMatchCandidate:
    """AI 针对一个知识库候选给出的四维离散评分。"""

    knowledge_source_order: int | None
    intent_score: int
    answer_score: int
    condition_score: int
    category_score: int
    answer_summary: str = ""
    reason: str = ""
    suggested_action: str = ""
    confirmation_point: str = ""


@dataclass(frozen=True)
class KnowledgeMatchCandidate:
    knowledge_item: KnowledgeBaseItem | None
    intent_score: int
    answer_score: int
    condition_score: int
    category_score: int
    answer_summary: str
    reason: str
    suggested_action: str
    confirmation_point: str

    @property
    def match_rate(self) -> int:
        return (
            self.intent_score
            + self.answer_score
            + self.condition_score
            + self.category_score
        )


@dataclass(frozen=True)
class IssueKnowledgeMatch:
    issue: GroupedIssue
    candidates: tuple[KnowledgeMatchCandidate, ...]
    classification: MatchClassification
    recommended_action: str

    @property
    def primary_candidate(self) -> KnowledgeMatchCandidate:
        return self.candidates[0]

    @property
    def match_rate(self) -> int:
        return self.primary_candidate.match_rate


@dataclass(frozen=True)
class AINewFAQReview:
    """AI 对不匹配问题执行四项新增 FAQ 适用性检查。"""

    is_universal: bool
    is_repeatable: bool
    has_stable_answer: bool
    is_suitable_for_faq: bool
    reason: str

    @property
    def accepted(self) -> bool:
        return all(
            (
                self.is_universal,
                self.is_repeatable,
                self.has_stable_answer,
                self.is_suitable_for_faq,
            )
        )


@dataclass(frozen=True)
class NewFAQCandidateReview:
    match: IssueKnowledgeMatch
    review: AINewFAQReview


@dataclass(frozen=True)
class ManualReviewEntry:
    issue: GroupedIssue
    source: str
    possible_match: KnowledgeMatchCandidate | None
    match_rate: int | None
    uncertain_reason: str
    confirmation_point: str


@dataclass(frozen=True)
class UnknownIssueAnalysis:
    source: UnknownIssueInput
    knowledge_base: KnowledgeBaseInput
    classification: ClassificationOutput
    knowledge_matches: tuple[IssueKnowledgeMatch, ...]
    manual_review: tuple[ManualReviewEntry, ...]
    new_faq_reviews: tuple[NewFAQCandidateReview, ...]
    final_new_faq_candidates: tuple[NewFAQCandidateReview, ...]


class UnknownIssueAIProvider(Protocol):
    """语义步骤的可替换 AI 接口；实现可以调用任意模型或回放测试结果。"""

    def classify_and_group(
        self, rows: Sequence[SourceUnknownIssue]
    ) -> AIClassificationResult:
        """判断删除/低价值/人工确认/高频候选并归并为标准问法。"""

    def score_knowledge_matches(
        self,
        issue: GroupedIssue,
        knowledge_items: Sequence[KnowledgeBaseItem],
    ) -> Sequence[AIMatchCandidate]:
        """对一个高频候选返回知识库候选及四维锚点评分。"""

    def review_new_faq_candidate(
        self,
        issue: GroupedIssue,
        match: IssueKnowledgeMatch,
    ) -> AINewFAQReview:
        """检查不匹配问题是否同时满足四项新增 FAQ 条件。"""


def _is_blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _as_text(value: object) -> str:
    return "" if value is None else str(value)


def _parse_inquiry_count(value: object, *, file_label: str, excel_row: int) -> Decimal:
    if _is_blank(value) or isinstance(value, bool):
        raise WorkbookValidationError(
            f"{file_label}第{excel_row}行的“询问次数”无法转换为有效数字：{value!r}。"
        )

    normalized = str(value).strip()
    if "," in normalized:
        if not re.fullmatch(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?", normalized):
            raise WorkbookValidationError(
                f"{file_label}第{excel_row}行的“询问次数”无法转换为有效数字：{value!r}。"
            )
        normalized = normalized.replace(",", "")
    try:
        parsed = Decimal(normalized)
    except (InvalidOperation, ValueError):
        raise WorkbookValidationError(
            f"{file_label}第{excel_row}行的“询问次数”无法转换为有效数字：{value!r}。"
        ) from None
    if not parsed.is_finite():
        raise WorkbookValidationError(
            f"{file_label}第{excel_row}行的“询问次数”不是有限数字：{value!r}。"
        )
    return parsed


def _open_workbook(path: str | Path):
    file_path = Path(path)
    try:
        return load_workbook(file_path, read_only=True, data_only=True)
    except (InvalidFileException, OSError, ValueError, KeyError) as exc:
        raise WorkbookReadError(
            f"无法读取Excel文件“{file_path.name}”，请确认文件存在、未损坏且为有效的.xlsx文件。"
        ) from exc
    except Exception as exc:
        raise WorkbookReadError(
            f"无法读取Excel文件“{file_path.name}”，请确认文件存在、未损坏且为有效的.xlsx文件。"
        ) from exc


def _headers(sheet: Worksheet) -> list[object]:
    first_row = next(sheet.iter_rows(min_row=1, max_row=1, values_only=True), None)
    return list(first_row or ())


def _column_indexes(headers: Sequence[object]) -> dict[object, int]:
    indexes: dict[object, int] = {}
    for index, header in enumerate(headers):
        indexes.setdefault(header, index)
    return indexes


def _select_unknown_issue_sheet(workbook) -> Worksheet:
    sheets = list(workbook.worksheets)
    for keyword in UNKNOWN_SHEET_KEYWORDS:
        normalized_keyword = keyword.casefold()
        for sheet in sheets:
            if normalized_keyword in sheet.title.casefold():
                return sheet
    for sheet in sheets:
        if "问题名称" in _headers(sheet):
            return sheet
    raise WorkbookValidationError(
        "未知问题Excel中未找到名称包含“未知问题”或“export-unknown-issue”的工作表，"
        "也未找到包含“问题名称”字段的工作表。"
    )


def read_unknown_issue_excel(path: str | Path) -> UnknownIssueInput:
    """读取未知问题 Excel，删除空问题并校验询问次数。"""

    workbook = _open_workbook(path)
    file_label = f"未知问题文件“{Path(path).name}”"
    try:
        sheet = _select_unknown_issue_sheet(workbook)
        indexes = _column_indexes(_headers(sheet))
        missing = [name for name in UNKNOWN_REQUIRED_COLUMNS if name not in indexes]
        if missing:
            raise WorkbookValidationError(
                f"{file_label}的工作表“{sheet.title}”缺少必需字段：{'、'.join(missing)}。"
            )

        rows: list[SourceUnknownIssue] = []
        empty_question_rows: list[int] = []
        for source_order, values in enumerate(
            sheet.iter_rows(min_row=2, values_only=True), start=0
        ):
            excel_row = source_order + 2
            question_value = values[indexes["问题名称"]]
            if _is_blank(question_value):
                empty_question_rows.append(excel_row)
                continue
            rows.append(
                SourceUnknownIssue(
                    excel_row=excel_row,
                    source_order=source_order,
                    question=_as_text(question_value),
                    inquiry_count=_parse_inquiry_count(
                        values[indexes["询问次数"]],
                        file_label=file_label,
                        excel_row=excel_row,
                    ),
                    inquiry_time=values[indexes["询问时间"]],
                    session_id=values[indexes["sessionid"]],
                )
            )
        return UnknownIssueInput(
            sheet_name=sheet.title,
            rows=tuple(rows),
            empty_question_rows=tuple(empty_question_rows),
        )
    finally:
        workbook.close()


def _find_priority_field(
    indexes: dict[object, int], priorities: Sequence[str]
) -> str | None:
    return next((field for field in priorities if field in indexes), None)


def read_knowledge_base_excel(path: str | Path) -> KnowledgeBaseInput:
    """按字段优先级读取第一张同时包含问题字段和答案字段的工作表。"""

    workbook = _open_workbook(path)
    file_label = f"知识库文件“{Path(path).name}”"
    try:
        selected: tuple[Worksheet, dict[object, int], str, str] | None = None
        for sheet in workbook.worksheets:
            indexes = _column_indexes(_headers(sheet))
            question_field = _find_priority_field(indexes, KNOWLEDGE_QUESTION_FIELDS)
            answer_field = _find_priority_field(indexes, KNOWLEDGE_ANSWER_FIELDS)
            if question_field and answer_field:
                selected = (sheet, indexes, question_field, answer_field)
                break
        if selected is None:
            raise WorkbookValidationError(
                f"{file_label}中未找到同时包含可识别问题字段和答案字段的工作表。"
                f"问题字段支持：{'、'.join(KNOWLEDGE_QUESTION_FIELDS)}；"
                f"答案字段支持：{'、'.join(KNOWLEDGE_ANSWER_FIELDS)}。"
            )

        sheet, indexes, question_field, answer_field = selected
        category_index = indexes.get(KNOWLEDGE_CATEGORY_FIELD)
        keywords_index = indexes.get(KNOWLEDGE_KEYWORDS_FIELD)
        items: list[KnowledgeBaseItem] = []
        for source_order, values in enumerate(
            sheet.iter_rows(min_row=2, values_only=True), start=0
        ):
            question_value = values[indexes[question_field]]
            if _is_blank(question_value):
                continue
            answer_value = values[indexes[answer_field]]
            category_value = values[category_index] if category_index is not None else None
            keywords_value = values[keywords_index] if keywords_index is not None else None
            items.append(
                KnowledgeBaseItem(
                    excel_row=source_order + 2,
                    source_order=source_order,
                    question=_as_text(question_value),
                    answer=_as_text(answer_value),
                    category=None if _is_blank(category_value) else _as_text(category_value),
                    keywords=None if _is_blank(keywords_value) else _as_text(keywords_value),
                )
            )
        if not items:
            raise WorkbookValidationError(
                f"{file_label}的工作表“{sheet.title}”没有可用的知识库问题。"
            )
        return KnowledgeBaseInput(
            sheet_name=sheet.title,
            question_field=question_field,
            answer_field=answer_field,
            items=tuple(items),
        )
    finally:
        workbook.close()


def build_classification_output(
    rows: Sequence[SourceUnknownIssue],
    ai_result: AIClassificationResult,
) -> ClassificationOutput:
    """校验 AI 分组，并由 Python 计算频次、条数、排序和 Top20。"""

    rows_by_order = {row.source_order: row for row in rows}
    expected_orders = set(rows_by_order)
    returned_counts: dict[int, int] = {}
    for decision in ai_result.groups:
        for order in decision.source_orders:
            returned_counts[order] = returned_counts.get(order, 0) + 1
    returned_orders = set(returned_counts)
    missing_orders = sorted(expected_orders - returned_orders)
    duplicate_orders = sorted(
        order
        for order, count in returned_counts.items()
        if count != 1 and order in expected_orders
    )
    unknown_orders = sorted(returned_orders - expected_orders)
    if missing_orders or duplicate_orders or unknown_orders:
        details: list[str] = []
        if missing_orders:
            details.append(
                f"遗漏了{len(missing_orders)}条原始问题，序号示例：{missing_orders[:10]}"
            )
        if duplicate_orders:
            details.append(
                f"原始问题序号{duplicate_orders[:10]}被AI重复分配到多个分组"
            )
        if unknown_orders:
            details.append(
                f"引用了不存在的原始问题序号：{unknown_orders[:10]}"
            )
        raise AIOutputValidationError(
            "AI清洗结果完整性校验失败：" + "；".join(details) + "。"
        )

    assigned: set[int] = set()
    grouped: list[GroupedIssue] = []
    for decision_index, decision in enumerate(ai_result.groups, start=1):
        if not isinstance(decision.disposition, IssueDisposition):
            raise AIOutputValidationError(
                f"AI第{decision_index}个分组的处理类型无效：{decision.disposition!r}。"
            )
        if not decision.source_orders:
            raise AIOutputValidationError(f"AI第{decision_index}个分组没有关联任何原始问题。")
        group_orders = tuple(sorted(decision.source_orders))
        if len(set(group_orders)) != len(group_orders):
            raise AIOutputValidationError(f"AI第{decision_index}个分组包含重复的原始问题序号。")
        unknown_orders = [order for order in group_orders if order not in rows_by_order]
        if unknown_orders:
            raise AIOutputValidationError(
                f"AI第{decision_index}个分组引用了不存在的原始问题序号：{unknown_orders}。"
            )
        overlap = [order for order in group_orders if order in assigned]
        if overlap:
            raise AIOutputValidationError(
                f"原始问题序号{overlap}被AI重复分配到多个分组。"
            )
        assigned.update(group_orders)

        if decision.disposition is not IssueDisposition.DELETE:
            if not decision.standard_question.strip():
                raise AIOutputValidationError(
                    f"AI第{decision_index}个非删除分组缺少“标准问法”。"
                )
            if not decision.category.strip():
                raise AIOutputValidationError(f"AI第{decision_index}个非删除分组缺少“类别”。")

        source_rows = tuple(rows_by_order[order] for order in group_orders)
        first_seen_order = group_orders[0]
        grouped.append(
            GroupedIssue(
                issue_id=f"issue-{first_seen_order + 1}",
                source_rows=source_rows,
                disposition=decision.disposition,
                standard_question=decision.standard_question,
                category=decision.category,
                reason=decision.reason,
                manual_confirmation_point=decision.manual_confirmation_point,
                merged_inquiry_count=sum(
                    (row.inquiry_count for row in source_rows), Decimal("0")
                ),
                original_question_count=len(source_rows),
                first_seen_order=first_seen_order,
            )
        )

    all_groups = tuple(sorted(grouped, key=lambda item: item.first_seen_order))
    high_all = sorted(
        (item for item in all_groups if item.disposition is IssueDisposition.HIGH_FREQUENCY),
        key=lambda item: (-item.merged_inquiry_count, item.first_seen_order),
    )
    ranked_high = tuple(
        replace(item, frequency_rank=index)
        for index, item in enumerate(high_all, start=1)
    )
    return ClassificationOutput(
        all_groups=all_groups,
        high_frequency_issues=ranked_high[:HIGH_FREQUENCY_LIMIT],
        overflow_high_frequency_issues=ranked_high[HIGH_FREQUENCY_LIMIT:],
        manual_review_issues=tuple(
            item for item in all_groups if item.disposition is IssueDisposition.MANUAL_REVIEW
        ),
        low_value_issues=tuple(
            item for item in all_groups if item.disposition is IssueDisposition.LOW_VALUE
        ),
        deleted_issues=tuple(
            item for item in all_groups if item.disposition is IssueDisposition.DELETE
        ),
    )


def _validate_anchor(name: str, value: object, allowed: frozenset[int]) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value not in allowed:
        raise AIOutputValidationError(
            f"AI返回的{name}={value!r}不符合评分锚点，允许值为{sorted(allowed)}。"
        )
    return value


def build_knowledge_match(
    issue: GroupedIssue,
    knowledge_items: Sequence[KnowledgeBaseItem],
    ai_candidates: Sequence[AIMatchCandidate],
) -> IssueKnowledgeMatch:
    """校验四维分数，计算总分，排序并最多保留 Top3。"""

    if not ai_candidates:
        raise AIOutputValidationError(
            f"AI没有为“{issue.standard_question}”返回任何知识库匹配判断。"
        )
    items_by_order = {item.source_order: item for item in knowledge_items}
    seen_orders: set[int | None] = set()
    candidates: list[KnowledgeMatchCandidate] = []
    for candidate_index, candidate in enumerate(ai_candidates, start=1):
        if isinstance(candidate.knowledge_source_order, bool):
            raise AIOutputValidationError(
                f"AI第{candidate_index}个候选的知识库原始序号无效。"
            )
        if candidate.knowledge_source_order in seen_orders:
            raise AIOutputValidationError(
                f"AI为“{issue.standard_question}”重复返回了同一个知识库候选。"
            )
        seen_orders.add(candidate.knowledge_source_order)
        if (
            candidate.knowledge_source_order is not None
            and candidate.knowledge_source_order not in items_by_order
        ):
            raise AIOutputValidationError(
                f"AI第{candidate_index}个候选引用了不存在的知识库原始序号"
                f"{candidate.knowledge_source_order}。"
            )
        knowledge_item = (
            None
            if candidate.knowledge_source_order is None
            else items_by_order[candidate.knowledge_source_order]
        )
        candidates.append(
            KnowledgeMatchCandidate(
                knowledge_item=knowledge_item,
                intent_score=_validate_anchor(
                    "用户核心意图一致度", candidate.intent_score, INTENT_SCORE_ANCHORS
                ),
                answer_score=_validate_anchor(
                    "答案覆盖度", candidate.answer_score, ANSWER_SCORE_ANCHORS
                ),
                condition_score=_validate_anchor(
                    "关键条件覆盖度", candidate.condition_score, CONDITION_SCORE_ANCHORS
                ),
                category_score=_validate_anchor(
                    "类别一致度", candidate.category_score, CATEGORY_SCORE_ANCHORS
                ),
                answer_summary=candidate.answer_summary,
                reason=candidate.reason,
                suggested_action=candidate.suggested_action,
                confirmation_point=candidate.confirmation_point,
            )
        )

    ordered = sorted(
        candidates,
        key=lambda item: (
            -item.match_rate,
            -item.answer_score,
            item.knowledge_item.source_order if item.knowledge_item is not None else 10**12,
        ),
    )[:KNOWLEDGE_CANDIDATE_LIMIT]
    primary = ordered[0]
    if primary.match_rate >= 90:
        classification = MatchClassification.MATCHED
        action = "已有FAQ覆盖"
    elif primary.match_rate >= 70:
        classification = MatchClassification.MATCHED
        allowed_actions = {"建议合并到已有FAQ", "建议优化已有FAQ"}
        if primary.suggested_action not in allowed_actions:
            raise AIOutputValidationError(
                f"“{issue.standard_question}”匹配率为{primary.match_rate}%，"
                "AI必须在“建议合并到已有FAQ”或“建议优化已有FAQ”中选择处理建议。"
            )
        action = primary.suggested_action
    elif primary.match_rate >= 50:
        classification = MatchClassification.PARTIAL
        action = "需人工确认"
    else:
        classification = MatchClassification.UNMATCHED
        action = "疑似新增FAQ"
    return IssueKnowledgeMatch(
        issue=issue,
        candidates=tuple(ordered),
        classification=classification,
        recommended_action=action,
    )


def _call_ai(method_name: str, callable_, *args):
    try:
        return callable_(*args)
    except UnknownIssueProcessingError:
        raise
    except Exception as exc:
        raise AIProcessingError(f"AI分析步骤“{method_name}”执行失败：{exc}") from exc


def analyze_unknown_issues(
    unknown_issue_path: str | Path,
    knowledge_base_path: str | Path,
    ai_provider: UnknownIssueAIProvider,
) -> UnknownIssueAnalysis:
    """执行未知问题 V0.1 全流程；不包含网页、FastAPI或具体模型配置。"""

    if ai_provider is None:
        raise AIProcessingError("未知问题分析必须提供AI分析器。")

    source = read_unknown_issue_excel(unknown_issue_path)
    knowledge_base = read_knowledge_base_excel(knowledge_base_path)
    ai_classification = _call_ai(
        "未知问题清洗与归并", ai_provider.classify_and_group, source.rows
    )
    if not isinstance(ai_classification, AIClassificationResult):
        raise AIOutputValidationError("AI清洗与归并结果类型无效。")
    classification = build_classification_output(source.rows, ai_classification)

    matches: list[IssueKnowledgeMatch] = []
    for issue in classification.high_frequency_issues:
        raw_candidates = _call_ai(
            "知识库匹配评分",
            ai_provider.score_knowledge_matches,
            issue,
            knowledge_base.items,
        )
        try:
            candidate_tuple = tuple(raw_candidates)
        except TypeError:
            raise AIOutputValidationError(
                f"AI为“{issue.standard_question}”返回的知识库候选列表类型无效。"
            ) from None
        matches.append(
            build_knowledge_match(issue, knowledge_base.items, candidate_tuple)
        )

    manual_review: list[ManualReviewEntry] = [
        ManualReviewEntry(
            issue=issue,
            source="清洗阶段",
            possible_match=None,
            match_rate=None,
            uncertain_reason=issue.reason,
            confirmation_point=issue.manual_confirmation_point,
        )
        for issue in classification.manual_review_issues
    ]
    for match in matches:
        if match.classification is MatchClassification.PARTIAL:
            primary = match.primary_candidate
            manual_review.append(
                ManualReviewEntry(
                    issue=match.issue,
                    source="知识库部分匹配",
                    possible_match=primary,
                    match_rate=primary.match_rate,
                    uncertain_reason=primary.reason,
                    confirmation_point=primary.confirmation_point,
                )
            )

    new_faq_reviews: list[NewFAQCandidateReview] = []
    for match in matches:
        if match.classification is not MatchClassification.UNMATCHED:
            continue
        review = _call_ai(
            "新增FAQ适用性复核",
            ai_provider.review_new_faq_candidate,
            match.issue,
            match,
        )
        if not isinstance(review, AINewFAQReview):
            raise AIOutputValidationError("AI新增FAQ适用性复核结果类型无效。")
        review_flags = (
            review.is_universal,
            review.is_repeatable,
            review.has_stable_answer,
            review.is_suitable_for_faq,
        )
        if not all(isinstance(flag, bool) for flag in review_flags):
            raise AIOutputValidationError("AI新增FAQ适用性复核的四项判断必须为布尔值。")
        new_faq_reviews.append(NewFAQCandidateReview(match=match, review=review))

    return UnknownIssueAnalysis(
        source=source,
        knowledge_base=knowledge_base,
        classification=classification,
        knowledge_matches=tuple(matches),
        manual_review=tuple(manual_review),
        new_faq_reviews=tuple(new_faq_reviews),
        final_new_faq_candidates=tuple(
            item for item in new_faq_reviews if item.review.accepted
        ),
    )


__all__ = [
    "AIMatchCandidate",
    "AINewFAQReview",
    "AIClassificationResult",
    "AIGroupDecision",
    "AIOutputValidationError",
    "AIProcessingError",
    "ClassificationOutput",
    "GroupedIssue",
    "IssueDisposition",
    "IssueKnowledgeMatch",
    "KnowledgeBaseInput",
    "KnowledgeBaseItem",
    "MatchClassification",
    "NewFAQCandidateReview",
    "SourceUnknownIssue",
    "UnknownIssueAIProvider",
    "UnknownIssueAnalysis",
    "UnknownIssueInput",
    "UnknownIssueProcessingError",
    "WorkbookReadError",
    "WorkbookValidationError",
    "analyze_unknown_issues",
    "build_classification_output",
    "build_knowledge_match",
    "read_knowledge_base_excel",
    "read_unknown_issue_excel",
]
