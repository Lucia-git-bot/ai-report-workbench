from __future__ import annotations

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook, load_workbook

from app.services.unknown_issue_processor import (
    AIMatchCandidate,
    AINewFAQReview,
    AIClassificationResult,
    AIGroupDecision,
    AIOutputValidationError,
    GroupedIssue,
    IssueDisposition,
    KnowledgeBaseItem,
    MatchClassification,
    SourceUnknownIssue,
    WorkbookReadError,
    WorkbookValidationError,
    analyze_unknown_issues,
    build_classification_output,
    build_knowledge_match,
    read_knowledge_base_excel,
    read_unknown_issue_excel,
)


HISTORICAL_UNKNOWN_FILE = Path(r"D:\AI产品自动化\export-unknown-issue (15).xlsx")
HISTORICAL_KNOWLEDGE_FILE = Path(
    r"D:\B月报&周报\同仁医院\2026.08.17-08.23\html\同仁医院AI知识库全集.xlsx"
)
HISTORICAL_FILES_AVAILABLE = (
    HISTORICAL_UNKNOWN_FILE.exists() and HISTORICAL_KNOWLEDGE_FILE.exists()
)


def add_unknown_sheet(workbook: Workbook, title: str, rows=None, headers=None) -> None:
    sheet = workbook.create_sheet(title)
    sheet.append(headers or ["问题名称", "询问次数", "询问时间", "sessionid"])
    for row in rows or []:
        sheet.append(row)


def create_unknown_workbook(path: Path, rows=None, headers=None) -> None:
    workbook = Workbook()
    workbook.remove(workbook.active)
    add_unknown_sheet(workbook, "未知问题", rows=rows, headers=headers)
    workbook.save(path)
    workbook.close()


def create_knowledge_workbook(path: Path, rows=None, headers=None) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "知识库"
    sheet.append(headers or ["意图名称", "回复答案"])
    for row in rows or []:
        sheet.append(row)
    workbook.save(path)
    workbook.close()


def source_row(order: int, question: str, count: int | str = 1) -> SourceUnknownIssue:
    return SourceUnknownIssue(
        excel_row=order + 2,
        source_order=order,
        question=question,
        inquiry_count=Decimal(str(count)),
        inquiry_time=None,
        session_id=f"session-{order}",
    )


def grouped_issue(question: str = "测试标准问法") -> GroupedIssue:
    row = source_row(0, "测试原始问题")
    return GroupedIssue(
        issue_id="issue-1",
        source_rows=(row,),
        disposition=IssueDisposition.HIGH_FREQUENCY,
        standard_question=question,
        category="测试类别",
        reason="",
        manual_confirmation_point="",
        merged_inquiry_count=Decimal("1"),
        original_question_count=1,
        first_seen_order=0,
        frequency_rank=1,
    )


class WorkbookReadingTests(unittest.TestCase):
    def test_unknown_sheet_selection_priority(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "multi-sheet.xlsx"
            workbook = Workbook()
            workbook.remove(workbook.active)
            add_unknown_sheet(workbook, "普通数据", [["fallback", 1, None, "f"]])
            add_unknown_sheet(
                workbook,
                "export-unknown-issue-2026",
                [["export", 1, None, "e"]],
            )
            add_unknown_sheet(workbook, "本周未知问题", [["unknown", 2, None, "u"]])
            workbook.save(path)
            workbook.close()

            result = read_unknown_issue_excel(path)
            self.assertEqual(result.sheet_name, "本周未知问题")
            self.assertEqual(result.rows[0].question, "unknown")

    def test_unknown_fallback_sheet_and_empty_question(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "fallback.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "数据"
            sheet.append(["问题名称", "询问次数", "询问时间", "sessionid"])
            sheet.append([None, 9, None, "empty"])
            sheet.append(["有效问题", "1,200", None, "ok"])
            workbook.save(path)
            workbook.close()

            result = read_unknown_issue_excel(path)
            self.assertEqual(result.sheet_name, "数据")
            self.assertEqual(result.empty_question_rows, (2,))
            self.assertEqual(result.inquiry_count_total, Decimal("1200"))

    def test_unknown_file_validation_errors_are_clear(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            missing_field = temp / "missing.xlsx"
            create_unknown_workbook(
                missing_field,
                headers=["问题名称", "询问次数", "询问时间"],
            )
            with self.assertRaisesRegex(WorkbookValidationError, "缺少必需字段：sessionid"):
                read_unknown_issue_excel(missing_field)

            invalid_count = temp / "invalid.xlsx"
            create_unknown_workbook(
                invalid_count,
                rows=[["测试问题", "不是数字", None, "s1"]],
            )
            with self.assertRaisesRegex(WorkbookValidationError, "第2行.*无法转换"):
                read_unknown_issue_excel(invalid_count)

            corrupt = temp / "corrupt.xlsx"
            corrupt.write_bytes(b"not an excel file")
            with self.assertRaisesRegex(WorkbookReadError, "无法读取Excel文件"):
                read_unknown_issue_excel(corrupt)

    def test_knowledge_field_priority_and_optional_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "knowledge.xlsx"
            create_knowledge_workbook(
                path,
                headers=["意图名称", "回复答案", "标准问法", "答案", "分类", "关键词"],
                rows=[
                    ["低优先问题", "低优先答案", "高优先问题", "高优先答案", "挂号", "预约"]
                ],
            )
            result = read_knowledge_base_excel(path)
            self.assertEqual(result.question_field, "标准问法")
            self.assertEqual(result.answer_field, "答案")
            self.assertEqual(result.items[0].question, "高优先问题")
            self.assertEqual(result.items[0].answer, "高优先答案")
            self.assertEqual(result.items[0].category, "挂号")
            self.assertEqual(result.items[0].keywords, "预约")

    def test_knowledge_missing_recognized_fields_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "knowledge.xlsx"
            create_knowledge_workbook(path, headers=["名称", "内容"])
            with self.assertRaisesRegex(WorkbookValidationError, "可识别问题字段和答案字段"):
                read_knowledge_base_excel(path)


class ClassificationTests(unittest.TestCase):
    def test_frequency_aggregation_tie_break_and_top20(self) -> None:
        rows = [source_row(index, f"问题{index}", 1) for index in range(23)]
        rows[0] = source_row(0, "A-1", 3)
        rows[1] = source_row(1, "B", 5)
        rows[2] = source_row(2, "A-2", 2)
        decisions = [
            AIGroupDecision(
                source_orders=(0, 2),
                disposition=IssueDisposition.HIGH_FREQUENCY,
                standard_question="标准A",
                category="分类",
            ),
            AIGroupDecision(
                source_orders=(1,),
                disposition=IssueDisposition.HIGH_FREQUENCY,
                standard_question="标准B",
                category="分类",
            ),
        ]
        decisions.extend(
            AIGroupDecision(
                source_orders=(index,),
                disposition=IssueDisposition.HIGH_FREQUENCY,
                standard_question=f"标准{index}",
                category="分类",
            )
            for index in range(3, 23)
        )

        result = build_classification_output(
            rows, AIClassificationResult(groups=tuple(decisions))
        )
        self.assertEqual(len(result.high_frequency_issues), 20)
        self.assertEqual(len(result.overflow_high_frequency_issues), 2)
        self.assertEqual(result.high_frequency_issues[0].standard_question, "标准A")
        self.assertEqual(result.high_frequency_issues[0].merged_inquiry_count, Decimal("5"))
        self.assertEqual(result.high_frequency_issues[0].original_question_count, 2)
        self.assertEqual(result.high_frequency_issues[1].standard_question, "标准B")

    def test_ai_grouping_must_cover_every_source_row_once(self) -> None:
        rows = [source_row(0, "A"), source_row(1, "B")]
        missing = AIClassificationResult(
            groups=(
                AIGroupDecision(
                    source_orders=(0,),
                    disposition=IssueDisposition.DELETE,
                ),
            )
        )
        with self.assertRaisesRegex(AIOutputValidationError, "遗漏了1条"):
            build_classification_output(rows, missing)

        duplicate = AIClassificationResult(
            groups=(
                AIGroupDecision((0,), IssueDisposition.DELETE),
                AIGroupDecision((0, 1), IssueDisposition.DELETE),
            )
        )
        with self.assertRaisesRegex(AIOutputValidationError, "重复分配"):
            build_classification_output(rows, duplicate)

        combined = AIClassificationResult(
            groups=(
                AIGroupDecision((0, 0, 999), IssueDisposition.DELETE),
            )
        )
        with self.assertRaises(AIOutputValidationError) as captured:
            build_classification_output(rows, combined)
        message = str(captured.exception)
        self.assertIn("遗漏了1条", message)
        self.assertIn("重复分配", message)
        self.assertIn("不存在的原始问题序号", message)


class MatchScoringTests(unittest.TestCase):
    def setUp(self) -> None:
        self.issue = grouped_issue()
        self.knowledge = tuple(
            KnowledgeBaseItem(
                excel_row=index + 2,
                source_order=index,
                question=f"FAQ{index}",
                answer=f"答案{index}",
            )
            for index in range(4)
        )

    def test_top3_sort_uses_rate_answer_score_then_source_order(self) -> None:
        candidates = (
            AIMatchCandidate(2, 20, 30, 10, 10, suggested_action="建议优化已有FAQ"),
            AIMatchCandidate(1, 30, 20, 10, 10, suggested_action="建议优化已有FAQ"),
            AIMatchCandidate(0, 20, 30, 10, 10, suggested_action="建议合并到已有FAQ"),
            AIMatchCandidate(3, 30, 40, 20, 10),
        )
        result = build_knowledge_match(self.issue, self.knowledge, candidates)
        self.assertEqual(result.match_rate, 100)
        self.assertEqual(
            [item.knowledge_item.source_order for item in result.candidates],
            [3, 0, 2],
        )

    def test_invalid_score_anchor_is_rejected(self) -> None:
        candidate = AIMatchCandidate(0, 25, 40, 20, 10)
        with self.assertRaisesRegex(AIOutputValidationError, "不符合评分锚点"):
            build_knowledge_match(self.issue, self.knowledge, (candidate,))

    def test_70_to_89_requires_merge_or_optimize_action(self) -> None:
        candidate = AIMatchCandidate(0, 20, 30, 10, 10)
        with self.assertRaisesRegex(AIOutputValidationError, "必须在"):
            build_knowledge_match(self.issue, self.knowledge, (candidate,))

    def test_match_threshold_boundaries(self) -> None:
        cases = (
            ((30, 30, 20, 10), MatchClassification.MATCHED, "已有FAQ覆盖"),
            ((20, 30, 10, 10), MatchClassification.MATCHED, "建议优化已有FAQ"),
            ((20, 20, 10, 0), MatchClassification.PARTIAL, "需人工确认"),
            ((10, 20, 10, 5), MatchClassification.UNMATCHED, "疑似新增FAQ"),
        )
        for scores, expected_classification, expected_action in cases:
            with self.subTest(scores=scores):
                candidate = AIMatchCandidate(
                    0,
                    *scores,
                    suggested_action=(
                        "建议优化已有FAQ" if sum(scores) in range(70, 90) else ""
                    ),
                )
                result = build_knowledge_match(self.issue, self.knowledge, (candidate,))
                self.assertEqual(result.classification, expected_classification)
                self.assertEqual(result.recommended_action, expected_action)


class FakeAIProvider:
    def __init__(self) -> None:
        self.score_calls: list[str] = []

    def classify_and_group(self, rows):
        dispositions = (
            IssueDisposition.HIGH_FREQUENCY,
            IssueDisposition.HIGH_FREQUENCY,
            IssueDisposition.HIGH_FREQUENCY,
            IssueDisposition.HIGH_FREQUENCY,
            IssueDisposition.MANUAL_REVIEW,
            IssueDisposition.LOW_VALUE,
            IssueDisposition.DELETE,
        )
        return AIClassificationResult(
            groups=tuple(
                AIGroupDecision(
                    source_orders=(row.source_order,),
                    disposition=disposition,
                    standard_question=("" if disposition is IssueDisposition.DELETE else f"标准{index}"),
                    category=("" if disposition is IssueDisposition.DELETE else "测试类别"),
                    reason="需要确认" if disposition is IssueDisposition.MANUAL_REVIEW else "",
                    manual_confirmation_point=(
                        "确认术语" if disposition is IssueDisposition.MANUAL_REVIEW else ""
                    ),
                )
                for index, (row, disposition) in enumerate(zip(rows, dispositions), start=1)
            )
        )

    def score_knowledge_matches(self, issue, knowledge_items):
        self.score_calls.append(issue.standard_question)
        score_by_question = {
            "标准1": (30, 30, 20, 10, ""),
            "标准2": (20, 30, 10, 10, "建议优化已有FAQ"),
            "标准3": (20, 20, 10, 0, ""),
            "标准4": (10, 20, 10, 5, ""),
        }
        intent, answer, condition, category, action = score_by_question[
            issue.standard_question
        ]
        return (
            AIMatchCandidate(
                knowledge_source_order=0,
                intent_score=intent,
                answer_score=answer,
                condition_score=condition,
                category_score=category,
                reason="测试理由",
                suggested_action=action,
                confirmation_point="测试确认点",
            ),
        )

    def review_new_faq_candidate(self, issue, match):
        return AINewFAQReview(True, True, True, True, "满足四项条件")


class EndToEndTests(unittest.TestCase):
    def test_pipeline_outputs_four_required_result_sets(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            unknown = temp / "unknown.xlsx"
            knowledge = temp / "knowledge.xlsx"
            create_unknown_workbook(
                unknown,
                rows=[[f"问题{i}", 8 - i, None, f"s{i}"] for i in range(1, 8)],
            )
            create_knowledge_workbook(knowledge, rows=[["FAQ", "答案"]])
            provider = FakeAIProvider()

            result = analyze_unknown_issues(unknown, knowledge, provider)

            self.assertEqual(len(result.classification.high_frequency_issues), 4)
            self.assertEqual(len(result.knowledge_matches), 4)
            self.assertEqual(
                [item.classification for item in result.knowledge_matches],
                [
                    MatchClassification.MATCHED,
                    MatchClassification.MATCHED,
                    MatchClassification.PARTIAL,
                    MatchClassification.UNMATCHED,
                ],
            )
            self.assertEqual(len(result.manual_review), 2)
            self.assertEqual(len(result.classification.low_value_issues), 1)
            self.assertEqual(len(result.classification.deleted_issues), 1)
            self.assertEqual(len(result.new_faq_reviews), 1)
            self.assertEqual(len(result.final_new_faq_candidates), 1)
            self.assertEqual(len(provider.score_calls), 4)


class HistoricalReplayAIProvider:
    """回放已确认历史语义结论，验证真实Excel上的确定性编排。"""

    GROUPS = (
        ("线上预约挂号失败怎么办？", ("爽约",)),
        ("影像检查片子如何打印或领取？", ("片子",)),
        ("医院门诊是否可以输液或打针？", ("头孢", "挂盐水", "吊瓶")),
        ("医院是否支持互联网医院线上问诊？", ("线上会诊", "互联网门诊", "线上问诊")),
        ("如何修改医院预留手机号？", ("预留手机号",)),
        ("医院是否可以处理外伤伤口缝合？", ("缝合", "手割")),
        ("肺部肿瘤应该挂什么科？", ("肺部肿瘤",)),
        ("办理住院登记时间是什么时候？", ("住院部",)),
        ("医院是否支持电话预约挂号？", ("电话挂号",)),
        ("同仁医院可以做基因检测吗？", ("基因",)),
        ("医院可以做孕期小排畸检查吗？", ("小排畸",)),
        ("新生儿没有身份证如何挂号就诊？", ("新生儿挂号",)),
    )

    MATCHED = {
        "影像检查片子如何打印或领取？",
        "医院门诊是否可以输液或打针？",
        "医院是否支持互联网医院线上问诊？",
        "如何修改医院预留手机号？",
        "办理住院登记时间是什么时候？",
    }
    PARTIAL = {"线上预约挂号失败怎么办？", "肺部肿瘤应该挂什么科？"}
    FINAL = {
        "医院是否可以处理外伤伤口缝合？",
        "同仁医院可以做基因检测吗？",
        "医院可以做孕期小排畸检查吗？",
        "新生儿没有身份证如何挂号就诊？",
    }

    def classify_and_group(self, rows):
        unassigned = {row.source_order for row in rows}
        decisions = []
        for standard_question, keywords in self.GROUPS:
            orders = tuple(
                row.source_order
                for row in rows
                if row.source_order in unassigned
                and any(keyword.casefold() in row.question.casefold() for keyword in keywords)
            )
            if not orders:
                raise AssertionError(f"历史原始Excel中未定位到验收问题：{standard_question}")
            unassigned.difference_update(orders)
            decisions.append(
                AIGroupDecision(
                    source_orders=orders,
                    disposition=IssueDisposition.HIGH_FREQUENCY,
                    standard_question=standard_question,
                    category="历史验收类别",
                )
            )
        decisions.append(
            AIGroupDecision(
                source_orders=tuple(sorted(unassigned)),
                disposition=IssueDisposition.DELETE,
                reason="历史回放中未列入清洗结果的其余记录",
            )
        )
        return AIClassificationResult(groups=tuple(decisions))

    def score_knowledge_matches(self, issue, knowledge_items):
        if issue.standard_question in self.MATCHED:
            scores = (30, 30, 10, 10)
            action = "建议优化已有FAQ"
        elif issue.standard_question in self.PARTIAL:
            scores = (20, 20, 10, 10)
            action = ""
        else:
            scores = (10, 20, 10, 0)
            action = ""
        return (
            AIMatchCandidate(
                knowledge_source_order=knowledge_items[0].source_order,
                intent_score=scores[0],
                answer_score=scores[1],
                condition_score=scores[2],
                category_score=scores[3],
                reason="历史人工结果回放",
                suggested_action=action,
                confirmation_point="由业务人员复核",
            ),
        )

    def review_new_faq_candidate(self, issue, match):
        accepted = issue.standard_question in self.FINAL
        return AINewFAQReview(
            is_universal=True,
            is_repeatable=True,
            has_stable_answer=accepted,
            is_suitable_for_faq=True,
            reason="历史人工最终筛选结果回放",
        )


@unittest.skipUnless(HISTORICAL_FILES_AVAILABLE, "历史测试文件在当前环境中不可用")
class HistoricalInputTests(unittest.TestCase):
    def test_historical_unknown_input_count_and_total(self) -> None:
        result = read_unknown_issue_excel(HISTORICAL_UNKNOWN_FILE)
        self.assertEqual(result.sheet_name, "未知问题")
        self.assertEqual(len(result.rows), 441)
        self.assertEqual(result.inquiry_count_total, Decimal("449"))

    def test_historical_knowledge_input_fields_and_actual_rows(self) -> None:
        result = read_knowledge_base_excel(HISTORICAL_KNOWLEDGE_FILE)
        self.assertEqual(result.question_field, "意图名称")
        self.assertEqual(result.answer_field, "回复答案")
        self.assertEqual(len(result.items), 482)

        workbook = load_workbook(
            HISTORICAL_KNOWLEDGE_FILE, read_only=True, data_only=True
        )
        try:
            sheet = workbook["Sheet1"]
            serial_values = [
                row[0]
                for row in sheet.iter_rows(min_row=2, max_col=1, values_only=True)
                if row[0] is not None
            ]
        finally:
            workbook.close()
        self.assertEqual(len(serial_values), 481)

    def test_historical_replay_follows_current_matching_scope(self) -> None:
        result = analyze_unknown_issues(
            HISTORICAL_UNKNOWN_FILE,
            HISTORICAL_KNOWLEDGE_FILE,
            HistoricalReplayAIProvider(),
        )
        match_counts = {
            classification: sum(
                1
                for item in result.knowledge_matches
                if item.classification is classification
            )
            for classification in MatchClassification
        }
        self.assertEqual(len(result.classification.high_frequency_issues), 12)
        self.assertEqual(match_counts[MatchClassification.MATCHED], 5)
        self.assertEqual(match_counts[MatchClassification.PARTIAL], 2)
        self.assertEqual(match_counts[MatchClassification.UNMATCHED], 5)
        self.assertEqual(len(result.final_new_faq_candidates), 4)
        self.assertEqual(
            {
                item.match.issue.standard_question
                for item in result.final_new_faq_candidates
            },
            HistoricalReplayAIProvider.FINAL,
        )


if __name__ == "__main__":
    unittest.main()
