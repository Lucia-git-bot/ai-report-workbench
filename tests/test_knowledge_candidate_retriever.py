from __future__ import annotations

import unittest
from decimal import Decimal

from app.services.knowledge_candidate_retriever import (
    KnowledgeCandidateRetriever,
    LocalRetrievalSettings,
    character_ngrams,
    normalize_text,
)
from app.services.unknown_issue_processor import (
    GroupedIssue,
    IssueDisposition,
    KnowledgeBaseItem,
    SourceUnknownIssue,
)


def issue(
    standard_question: str,
    *,
    original_question: str = "",
    category: str = "",
) -> GroupedIssue:
    row = SourceUnknownIssue(
        excel_row=2,
        source_order=0,
        question=original_question,
        inquiry_count=Decimal("1"),
        inquiry_time=None,
        session_id="s1",
    )
    return GroupedIssue(
        issue_id="issue-1",
        source_rows=(row,),
        disposition=IssueDisposition.HIGH_FREQUENCY,
        standard_question=standard_question,
        category=category,
        reason="",
        manual_confirmation_point="",
        merged_inquiry_count=Decimal("1"),
        original_question_count=1,
        first_seen_order=0,
        frequency_rank=1,
    )


def item(
    order: int,
    question: str,
    answer: str = "",
    *,
    keywords: str | None = None,
    category: str | None = None,
) -> KnowledgeBaseItem:
    return KnowledgeBaseItem(
        excel_row=order + 2,
        source_order=order,
        question=question,
        answer=answer,
        keywords=keywords,
        category=category,
    )


class KnowledgeCandidateRetrieverTests(unittest.TestCase):
    def test_normalization_and_chinese_bigrams_trigrams(self) -> None:
        self.assertEqual(normalize_text(" ＡＢＣ，挂 号！"), "abc挂号")
        self.assertIn("挂号", character_ngrams("预约挂号"))
        self.assertIn("预约挂", character_ngrams("预约挂号"))

    def test_faq_question_participates_in_retrieval(self) -> None:
        result = KnowledgeCandidateRetriever().retrieve(
            issue("如何预约挂号？"),
            (item(0, "停车收费"), item(1, "预约挂号")),
        )
        self.assertEqual(result.candidates[0].source_order, 1)

    def test_faq_answer_participates_in_retrieval(self) -> None:
        result = KnowledgeCandidateRetriever().retrieve(
            issue("核磁共振检查在哪里做？"),
            (
                item(0, "检查须知", "请到门诊楼完成核磁共振检查"),
                item(1, "检查须知", "请携带身份证"),
            ),
        )
        self.assertEqual(result.candidates[0].source_order, 0)

    def test_original_question_participates_in_retrieval(self) -> None:
        result = KnowledgeCandidateRetriever().retrieve(
            issue("如何办理？", original_question="我想做染色体检查"),
            (item(0, "停车办理"), item(1, "染色体检查")),
        )
        self.assertEqual(result.candidates[0].source_order, 1)

    def test_keywords_participate_in_retrieval(self) -> None:
        result = KnowledgeCandidateRetriever().retrieve(
            issue("如何办理特殊门诊？"),
            (
                item(0, "办理说明", keywords="停车缴费"),
                item(1, "办理说明", keywords="特殊门诊"),
            ),
        )
        self.assertEqual(result.candidates[0].source_order, 1)

    def test_category_is_a_soft_boost_not_a_filter(self) -> None:
        result = KnowledgeCandidateRetriever().retrieve(
            issue("如何预约挂号？", category="门诊服务"),
            (
                item(0, "预约挂号", category="其他分类"),
                item(1, "停车收费", category="门诊服务"),
            ),
        )
        self.assertIn(0, [candidate.source_order for candidate in result.candidates])
        self.assertEqual(result.candidates[0].source_order, 0)

    def test_results_are_stable_and_have_no_duplicates(self) -> None:
        knowledge = tuple(item(index, f"预约问题{index}") for index in range(40))
        retriever = KnowledgeCandidateRetriever(LocalRetrievalSettings(limit=30))
        first = retriever.retrieve(issue("预约问题"), knowledge)
        second = retriever.retrieve(issue("预约问题"), knowledge)
        first_orders = [candidate.source_order for candidate in first.candidates]
        second_orders = [candidate.source_order for candidate in second.candidates]
        self.assertEqual(first_orders, second_orders)
        self.assertEqual(len(first_orders), 30)
        self.assertEqual(len(set(first_orders)), 30)

    def test_retrieval_does_not_require_or_call_an_ai_client(self) -> None:
        retriever = KnowledgeCandidateRetriever()
        result = retriever.retrieve(issue("伤口如何处理？"), (item(0, "受伤"),))
        self.assertEqual(result.candidates[0].source_order, 0)

    def test_candidate_limit_is_respected(self) -> None:
        knowledge = tuple(item(index, f"检查项目{index}") for index in range(12))
        result = KnowledgeCandidateRetriever(
            LocalRetrievalSettings(limit=5)
        ).retrieve(issue("检查项目"), knowledge)
        self.assertEqual(len(result.candidates), 5)

    def test_empty_knowledge_base_returns_empty_result(self) -> None:
        result = KnowledgeCandidateRetriever().retrieve(issue("预约挂号"), ())
        self.assertEqual(result.candidates, ())
        self.assertEqual(result.scores, ())


if __name__ == "__main__":
    unittest.main()
