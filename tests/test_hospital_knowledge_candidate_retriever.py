from __future__ import annotations

import unittest
from decimal import Decimal

from app.services.hospital_knowledge_candidate_retriever import (
    HospitalKnowledgeIndex,
    HospitalRetrievalSettings,
    build_hospital_knowledge_index,
    hospital_concept_aliases,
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
    issue_id: str = "issue-1",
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
        issue_id=issue_id,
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
        category=category,
        keywords=keywords,
    )


def filler(count: int, start: int = 100) -> list[KnowledgeBaseItem]:
    return [
        item(index, f"无关问题{index}", f"无关答案{index}")
        for index in range(start, start + count)
    ]


class HospitalKnowledgeIndexTests(unittest.TestCase):
    def test_top16_and_top30_are_returned_in_rank_order(self) -> None:
        items = [item(0, "如何预约挂号", "通过公众号预约挂号。")] + filler(40)
        index = build_hospital_knowledge_index(items)
        result = index.retrieve(issue("如何预约挂号"))

        top16 = result.top(16)
        top30 = result.top(30)
        self.assertEqual(len(top16), 16)
        self.assertEqual(len(top30), 30)
        self.assertEqual([candidate.rank for candidate in top30], list(range(1, 31)))
        self.assertEqual(
            [candidate.source_order for candidate in top16],
            [candidate.source_order for candidate in top30[:16]],
        )
        self.assertEqual(len(result.candidates), 30)
        self.assertEqual(len(result.all_candidates), len(items))

    def test_exact_question_hit_is_ranked_first_with_evidence(self) -> None:
        items = [item(0, "门诊开药需要带什么", "请携带就诊卡。")] + filler(20)
        index = build_hospital_knowledge_index(items)
        result = index.retrieve(issue("门诊开药需要带什么"))

        best = result.candidates[0]
        self.assertEqual(best.source_order, 0)
        self.assertEqual(best.rank, 1)
        self.assertEqual(best.channel_ranks.get("question"), 1)
        self.assertIn("问题第1名", best.evidence_text())
        self.assertTrue(best.matched_terms)

    def test_answer_channel_recalls_when_wording_differs(self) -> None:
        items = [
            item(
                0,
                "接种流感疫苗的安排",
                "成人流感疫苗在预防保健科接种，需提前电话确认库存。",
            )
        ] + filler(20)
        index = build_hospital_knowledge_index(items)
        # The FAQ question shares almost nothing with the query; only the answer does.
        result = index.retrieve(issue("预防保健科还有流感疫苗库存吗"))

        self.assertIn(0, result.full_ranks)
        self.assertLessEqual(result.rank_of(0) or 10**9, 30)

    def test_keywords_field_is_indexed(self) -> None:
        items = [
            item(0, "放射科检查须知", "影像报告领取说明。", keywords="磁共振 取片"),
            item(1, "其他问题", "无关答案。", keywords="无关标记"),
        ]
        result = build_hospital_knowledge_index(items).retrieve(issue("磁共振取片"))
        self.assertEqual(result.candidates[0].source_order, 0)
        self.assertEqual(result.candidates[0].channel_ranks.get("keywords"), 1)
        self.assertIn("关键词第1名", result.candidates[0].evidence_text())

    def test_optional_similar_question_aliases_are_indexed(self) -> None:
        items = [
            item(0, "放射科检查须知", "影像报告领取说明。", keywords="无关标记"),
            item(1, "其他问题", "无关答案。", keywords="无关标记"),
        ]
        aliased = build_hospital_knowledge_index(
            items, aliases={1: ("磁共振 取片",)}
        )
        aliased_result = aliased.retrieve(issue("磁共振取片"))
        self.assertEqual(aliased_result.candidates[0].source_order, 1)
        self.assertIn("别名1第1名", aliased_result.candidates[0].evidence_text())
        # Without the alias text the same query cannot reach the FAQ lexically.
        plain_result = build_hospital_knowledge_index(items).retrieve(issue("磁共振取片"))
        self.assertNotEqual(plain_result.candidates[0].source_order, 1)

    def test_record_ids_are_preserved(self) -> None:
        items = [item(7, "检验报告多久能取", "两小时后自助打印。")] + filler(5)
        result = build_hospital_knowledge_index(items).retrieve(issue("检验报告多久能取"))
        best = result.candidates[0]
        self.assertEqual(best.source_order, 7)
        self.assertEqual(best.excel_row, 9)
        self.assertEqual(best.item.question, "检验报告多久能取")

    def test_true_rank_is_available_beyond_the_returned_pool(self) -> None:
        items = [item(0, "完全不相关的问题", "无关答案。")] + filler(50)
        items.append(item(999, "特殊术语咨询", "特殊术语答复内容。"))
        index = build_hospital_knowledge_index(items)
        result = index.retrieve(issue("特殊术语"))

        rank = result.rank_of(999)
        self.assertIsNotNone(rank)
        entry = result.candidate_for(999)
        self.assertIsNotNone(entry)
        assert entry is not None
        self.assertEqual(entry.rank, rank)
        if (rank or 0) > 30:
            self.assertNotIn(999, [candidate.source_order for candidate in result.candidates])

    def test_ranking_is_deterministic_and_ties_follow_source_order(self) -> None:
        items = [item(5, "重复问题"), item(2, "重复问题")] + filler(10)
        index = build_hospital_knowledge_index(items)
        first = index.retrieve(issue("重复问题"))
        second = index.retrieve(issue("重复问题"))
        self.assertEqual(
            [candidate.source_order for candidate in first.candidates],
            [candidate.source_order for candidate in second.candidates],
        )
        self.assertEqual(first.candidates[0].source_order, 2)

    def test_scenic_concepts_are_not_used_for_hospital_queries(self) -> None:
        settings = HospitalRetrievalSettings()
        scenic = issue("景区门票和停车场怎么走")
        medical = issue("预约挂号怎么取消")
        self.assertEqual(hospital_concept_aliases(scenic, settings), [])
        self.assertTrue(hospital_concept_aliases(medical, settings))

    def test_empty_knowledge_base_returns_empty_result(self) -> None:
        result = HospitalKnowledgeIndex(()).retrieve(issue("预约挂号"))
        self.assertEqual(result.candidates, ())
        self.assertEqual(result.full_ranks, {})
        self.assertEqual(result.top(16), ())

    def test_settings_validation(self) -> None:
        with self.assertRaises(ValueError):
            HospitalRetrievalSettings(rank_sizes=()).validate()
        with self.assertRaises(ValueError):
            HospitalRetrievalSettings(rank_sizes=(0, 16)).validate()

    def test_index_builds_once_and_reuses_across_issues(self) -> None:
        items = [item(0, "预约挂号流程")] + filler(30)
        index = build_hospital_knowledge_index(items)
        first = index.retrieve(issue("预约挂号流程"))
        second = index.retrieve(issue("预约挂号流程"))
        self.assertEqual(
            [candidate.source_order for candidate in first.candidates],
            [candidate.source_order for candidate in second.candidates],
        )
        self.assertEqual(index.item_count, len(items))


if __name__ == "__main__":
    unittest.main()
