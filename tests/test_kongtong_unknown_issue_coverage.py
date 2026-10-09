from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from openpyxl import load_workbook

from app.services.knowledge_candidate_retriever import (
    DEFAULT_CONCEPT_ALIASES,
    SCENIC_CONCEPT_ALIASES,
    KongtongKnowledgeCandidateRetriever,
    ScenicRetrievalSettings,
)
from app.services.kongtong_unknown_issue_coverage import (
    COVERAGE_ACTIONS,
    EXCEL_HEADERS,
    KongtongCoverageAIOutputError,
    build_kongtong_stage_a_review,
    export_kongtong_stage_a_review_excel,
)
from app.services.kongtong_unknown_issue_coverage_provider import (
    COVERAGE_PROMPT,
    KongtongCoverageAIProvider,
    _AI_EXCLUDED_CANDIDATE_FIELDS,
    _AI_EXCLUDED_GROUP_FIELDS,
    _coverage_prompt_payload,
)
from app.services.unknown_issue_ai_provider import UnknownIssueAISettings
from app.services.monthly_report_cycle_store import (
    MonthlyReportCycleStore,
    MonthlyUnknownIssueStageAConfirmedOverwriteError,
)
from app.services.report_cycle_store import ReportCycleIntegrityError


def _knowledge() -> list[dict]:
    return [
        {"knowledge_id": 1, "faq_question": "景区开放时间", "faq_answer": "景区每天上午开放，闭园时间以公告为准。", "category_reference": "开放时间", "similar_questions": ["几点开门", "几点关门"]},
        {"knowledge_id": 2, "faq_question": "老人票价格", "faq_answer": "老人票价格按适用年龄执行。", "category_reference": "门票优惠", "similar_questions": []},
        {"knowledge_id": 3, "faq_question": "老人优待证件", "faq_answer": "符合条件的老人需携带身份证件核验。", "category_reference": "门票优惠", "similar_questions": ["老人需要带什么证件"]},
        {"knowledge_id": 4, "faq_question": "游客中心位置", "faq_answer": "停车场位于游客中心东侧。", "category_reference": "交通停车", "similar_questions": []},
        {"knowledge_id": 5, "faq_question": "线上票务渠道", "faq_answer": "游客可在官方渠道预订门票。", "category_reference": "门票", "similar_questions": ["票在哪里买"]},
    ]


def _group(group_id: str, question: str, *, category: str = "景区服务", frequency: int = 1) -> dict:
    order = int(group_id.split("-")[-1])
    return {
        "group_id": group_id,
        "category": category,
        "standard_question": question,
        "source_orders": [order],
        "representative_questions": [question],
        "merged_question_count": 1,
        "total_frequency": frequency,
        "merge_reason": "同一完整答案可回答",
        "status": "active",
    }


def _inputs(groups: list[dict] | None = None) -> tuple[dict, dict]:
    groups = groups or [
        _group("group-0001", "景区几点开放？", category="开放时间"),
        _group("group-0002", "老人票多少钱，需要带什么证件？", category="门票优惠"),
        _group("group-0003", "景区可以露营吗？"),
        _group("group-0004", "我的订单还有没有余票？"),
    ]
    normalized = {
        "schema_version": "1.0.0",
        "customer_id": "kongtong",
        "report_type": "monthly",
        "period_key": "2026-08",
        "knowledge_base": _knowledge(),
        "source_files": [
            {"role": "unknown_questions", "sha256": "a" * 64},
            {"role": "knowledge_base", "sha256": "b" * 64},
        ],
    }
    semantic = {
        "schema_version": "1.0.0",
        "customer_id": "kongtong",
        "report_type": "monthly",
        "period_key": "2026-08",
        "semantic_groups": groups,
    }
    return normalized, semantic


@dataclass(frozen=True)
class FakeUsage:
    input_tokens: int = 20
    output_tokens: int = 10
    total_tokens: int = 30
    cost: float | None = None


class CoverageProvider:
    def __init__(self) -> None:
        self.calls: list[list[dict]] = []
        self.usage_records: list[FakeUsage] = []

    def judge_coverage(self, items):
        self.calls.append(deepcopy(list(items)))
        self.usage_records.append(FakeUsage())
        judgments = []
        for entry in items:
            group_id = entry["group"]["group_id"]
            candidates = entry["candidates"]
            ids = {str(item["knowledge_id"]): item["knowledge_id"] for item in candidates}
            if group_id == "group-0001":
                judgments.append(self._result(group_id, "完整覆盖", [ids["1"]], "开放时间已覆盖", "开放时间", ""))
            elif group_id == "group-0002":
                judgments.append(self._result(group_id, "完整覆盖", [ids["2"], ids["3"]], "两条知识联合回答", "价格和证件", ""))
            elif group_id == "group-0003":
                judgments.append(self._result(group_id, "未覆盖", [], "", "", "露营规则缺失"))
            else:
                judgments.append(self._result(group_id, "不适合沉淀为FAQ", [], "", "", "需要查询个人订单实时余票"))
        return {"judgments": judgments}

    @staticmethod
    def _result(group_id, status, ids, summary, covered, missing):
        return {
            "group_id": group_id,
            "coverage_status": status,
            "matched_knowledge_ids": ids,
            "answer_summary": summary,
            "covered_part": covered,
            "missing_part": missing,
            "judgment_reason": "按候选答案内容判断",
            "suggested_action": COVERAGE_ACTIONS[status],
        }

    def repair_coverage(self, items, previous_output, validation_error):
        return self.judge_coverage(items)


class MutatingProvider(CoverageProvider):
    def __init__(self, mutation):
        super().__init__()
        self.mutation = mutation

    def judge_coverage(self, items):
        output = super().judge_coverage(items)
        self.mutation(output["judgments"][0])
        return output

    def repair_coverage(self, items, previous_output, validation_error):
        return self.judge_coverage(items)


class MissingThenRepairProvider(CoverageProvider):
    def __init__(self):
        super().__init__()
        self.first = True

    def judge_coverage(self, items):
        result = super().judge_coverage(items)
        if self.first:
            self.first = False
            result["judgments"] = result["judgments"][:-1]
        return result


class RecordingClient:
    def __init__(self):
        self.calls = []
        self.usage_records = []

    def complete_json(self, **kwargs):
        self.calls.append(kwargs)
        return {"judgments": []}


class KongtongUnknownIssueCoverageTests(unittest.TestCase):
    def test_four_knowledge_fields_participate_in_recall(self) -> None:
        retriever = KongtongKnowledgeCandidateRetriever(ScenicRetrievalSettings(candidate_limit=5))
        cases = (
            ("景区开放时间", "faq_question", 1),
            ("票在哪里买", "similar_questions", 5),
            ("停车场在什么位置", "faq_answer", 4),
            ("交通停车", "category_reference", 4),
        )
        for query, expected_field, expected_id in cases:
            with self.subTest(field=expected_field):
                result = retriever.retrieve(_group("group-0001", query, category=query), _knowledge())
                candidate = next(item for item in result.candidates if item["knowledge_id"] == expected_id)
                self.assertIn(expected_field, candidate["matched_fields"])

    def test_scenic_aliases_are_isolated_from_medical_aliases(self) -> None:
        scenic_text = " ".join(term for group in SCENIC_CONCEPT_ALIASES for term in group)
        self.assertNotIn("挂号", scenic_text)
        self.assertNotIn("科室", scenic_text)
        self.assertTrue(any("挂号" in group for group in DEFAULT_CONCEPT_ALIASES))
        result = KongtongKnowledgeCandidateRetriever().retrieve(
            _group("group-0001", "门票怎么买"), _knowledge()
        )
        self.assertEqual(result.candidates[0]["knowledge_id"], 5)

    def test_default_candidate_pool_and_ai_limit(self) -> None:
        knowledge = [
            {"knowledge_id": index, "faq_question": f"门票问题{index}", "faq_answer": "门票说明", "category_reference": "门票", "similar_questions": []}
            for index in range(1, 94)
        ]
        result = KongtongKnowledgeCandidateRetriever().retrieve(_group("group-0001", "门票问题"), knowledge)
        self.assertEqual(result.pool_count, 30)
        self.assertEqual(len(result.candidates), 16)
        self.assertEqual([item["retrieval_rank"] for item in result.candidates], list(range(1, 17)))

    def test_single_and_multi_knowledge_complete_coverage(self) -> None:
        normalized, semantic = _inputs()
        result = build_kongtong_stage_a_review(normalized, semantic, CoverageProvider())
        first, second = result["items"][:2]
        self.assertEqual(first["matched_knowledge_ids"], [1])
        self.assertEqual(first["matched_questions"], ["景区开放时间"])
        self.assertEqual(second["matched_knowledge_ids"], [2, 3])
        self.assertEqual(second["matched_questions"], ["老人票价格", "老人优待证件"])

    def test_partial_coverage_keeps_covered_and_missing_parts(self) -> None:
        normalized, semantic = _inputs([_group("group-0002", "老人票多少钱，需要带什么证件？", category="门票优惠")])
        provider = CoverageProvider()
        original = provider.judge_coverage
        provider.judge_coverage = lambda items: {"judgments": [provider._result("group-0002", "部分覆盖", [3], "证件要求", "证件要求", "具体价格")]}
        result = build_kongtong_stage_a_review(normalized, semantic, provider)
        self.assertEqual(result["items"][0]["missing_part"], "具体价格")
        self.assertEqual(result["items"][0]["suggested_action"], "补充或优化现有FAQ")

    def test_uncovered_and_unsuitable_results_are_preserved(self) -> None:
        normalized, semantic = _inputs()
        result = build_kongtong_stage_a_review(normalized, semantic, CoverageProvider())
        self.assertEqual(result["items"][2]["coverage_status"], "未覆盖")
        self.assertEqual(result["items"][2]["matched_knowledge_ids"], [])
        self.assertEqual(result["items"][3]["coverage_status"], "不适合沉淀为FAQ")
        self.assertEqual(result["items"][3]["suggested_action"], "转人工或实时查询")

    def test_frequency_one_is_not_automatically_removed(self) -> None:
        normalized, semantic = _inputs([_group("group-0003", "景区可以露营吗？", frequency=1)])
        result = build_kongtong_stage_a_review(normalized, semantic, CoverageProvider())
        self.assertEqual(result["items"][0]["total_frequency"], 1)
        self.assertEqual(result["items"][0]["coverage_status"], "未覆盖")

    def test_provider_receives_answer_level_fields(self) -> None:
        normalized, semantic = _inputs([_group("group-0001", "景区几点开放？")])
        provider = CoverageProvider()
        build_kongtong_stage_a_review(normalized, semantic, provider)
        candidate = provider.calls[0][0]["candidates"][0]
        self.assertIn("faq_answer", candidate)
        self.assertIn("similar_questions", candidate)
        self.assertIn("category_reference", candidate)

    def test_ai_coverage_payload_drops_retrieval_bookkeeping_fields(self) -> None:
        payload = self._capture_ai_payload(self._real_recall_batch())
        self.assertEqual(payload["task"], "判断景区知识库答案覆盖情况")
        for entry in payload["items"]:
            for field in _AI_EXCLUDED_GROUP_FIELDS:
                self.assertNotIn(field, entry["group"])
            for candidate in entry["candidates"]:
                for field in _AI_EXCLUDED_CANDIDATE_FIELDS:
                    self.assertNotIn(field, candidate)
        # None of the removed names may appear anywhere in the serialized request.
        serialized = json.dumps(payload, ensure_ascii=False)
        for field in _AI_EXCLUDED_CANDIDATE_FIELDS | _AI_EXCLUDED_GROUP_FIELDS:
            self.assertNotIn(f'"{field}"', serialized)

    def test_ai_repair_payload_drops_retrieval_bookkeeping_fields(self) -> None:
        batch = self._real_recall_batch()
        client = RecordingClient()
        provider = KongtongCoverageAIProvider(self._settings(), client=client)
        provider.repair_coverage(batch, {"judgments": []}, "缺少group_id")
        call = client.calls[0]
        self.assertEqual(call["stage"], "景区未知问题阶段A-repair")
        for entry in call["user_payload"]["source_items"]:
            for field in _AI_EXCLUDED_GROUP_FIELDS:
                self.assertNotIn(field, entry["group"])
            for candidate in entry["candidates"]:
                for field in _AI_EXCLUDED_CANDIDATE_FIELDS:
                    self.assertNotIn(field, candidate)

    def test_ai_coverage_payload_keeps_judgement_inputs(self) -> None:
        payload = self._capture_ai_payload(self._real_recall_batch())
        entry = payload["items"][0]
        self.assertIn("knowledge_id", entry["candidates"][0])
        for field in ("faq_question", "faq_answer", "similar_questions", "category_reference"):
            self.assertIn(field, entry["candidates"][0])
        for field in ("group_id", "category", "standard_question", "representative_questions"):
            self.assertIn(field, entry["group"])

    def test_retriever_candidates_keep_full_bookkeeping_for_audit(self) -> None:
        retriever = KongtongKnowledgeCandidateRetriever()
        result = retriever.retrieve(_group("group-0001", "景区几点开放？"), _knowledge())
        candidate = result.candidates[0]
        for field in _AI_EXCLUDED_CANDIDATE_FIELDS:
            self.assertIn(field, candidate)

    def test_coverage_prompt_payload_does_not_mutate_source_items(self) -> None:
        source_batch = self._real_recall_batch()
        self._capture_ai_payload(source_batch)
        lean = _coverage_prompt_payload(source_batch)
        self.assertNotIn("retrieval_rank", lean[0]["candidates"][0])
        self.assertNotIn("merge_reason", lean[0]["group"])
        # The recalled objects must stay complete for draft/Excel/Stage B.
        for field in _AI_EXCLUDED_CANDIDATE_FIELDS:
            self.assertIn(field, source_batch[0]["candidates"][0])
        for field in _AI_EXCLUDED_GROUP_FIELDS:
            self.assertIn(field, source_batch[0]["group"])

    @staticmethod
    def _settings() -> UnknownIssueAISettings:
        return UnknownIssueAISettings(
            api_key="test", username="tester", base_url="https://example.invalid", model="test-model"
        )

    def _real_recall_batch(self) -> list[dict]:
        normalized, semantic = _inputs()
        provider = CoverageProvider()
        build_kongtong_stage_a_review(normalized, semantic, provider)
        return provider.calls[0]

    def _capture_ai_payload(self, batch: list[dict]) -> dict:
        client = RecordingClient()
        provider = KongtongCoverageAIProvider(self._settings(), client=client)
        provider.judge_coverage(batch)
        self.assertEqual(client.calls[0]["stage"], "景区未知问题阶段A-答案覆盖判断")
        return client.calls[0]["user_payload"]

    def test_stage_a_review_structure_is_unchanged(self) -> None:
        normalized, semantic = _inputs()
        result = build_kongtong_stage_a_review(normalized, semantic, CoverageProvider())
        self.assertEqual(
            sorted(result.keys()),
            [
                "customer_id",
                "execution_audit",
                "items",
                "period_key",
                "report_type",
                "schema_version",
                "source_lineage",
                "stage",
                "statistics",
                "validation",
            ],
        )
        item = result["items"][0]
        self.assertEqual(
            sorted(item.keys()),
            [
                "answer_summary",
                "category",
                "coverage_status",
                "covered_part",
                "group_id",
                "judgment_reason",
                "matched_knowledge_ids",
                "matched_questions",
                "merged_question_count",
                "missing_part",
                "representative_questions",
                "retrieval_candidates",
                "semantic_reason",
                "source_orders",
                "standard_question",
                "status",
                "suggested_action",
                "total_frequency",
            ],
        )
        self.assertEqual(
            sorted(item["retrieval_candidates"][0].keys()),
            ["faq_question", "knowledge_id", "matched_fields", "retrieval_rank", "retrieval_score"],
        )

    def test_coverage_prompt_is_scenic_answer_level_and_supports_joint_coverage(self) -> None:
        for term in ("游客", "景区", "FAQ答案", "多条知识联合覆盖", "实时余票"):
            self.assertIn(term, COVERAGE_PROMPT)
        for medical_term in ("患者", "医院", "科室", "医生", "挂号", "就诊", "检查"):
            self.assertNotIn(medical_term, COVERAGE_PROMPT)
        client = RecordingClient()
        settings = UnknownIssueAISettings(
            api_key="test", username="tester", base_url="https://example.invalid", model="test-model"
        )
        provider = KongtongCoverageAIProvider(settings, client=client)
        provider.judge_coverage([{"group": {"group_id": "g"}, "candidates": []}])
        self.assertEqual(client.calls[0]["stage"], "景区未知问题阶段A-答案覆盖判断")

    def test_missing_group_is_repaired(self) -> None:
        normalized, semantic = _inputs()
        provider = MissingThenRepairProvider()
        result = build_kongtong_stage_a_review(normalized, semantic, provider)
        self.assertEqual(len(result["items"]), 4)
        self.assertEqual(result["execution_audit"]["repair_call_count"], 1)

    def test_unknown_knowledge_id_is_rejected_after_repairs(self) -> None:
        normalized, semantic = _inputs([_group("group-0001", "景区几点开放？")])
        provider = MutatingProvider(lambda row: row.update(matched_knowledge_ids=[999]))
        with self.assertRaisesRegex(KongtongCoverageAIOutputError, "非候选knowledge_id"):
            build_kongtong_stage_a_review(normalized, semantic, provider)

    def test_invalid_status_and_action_mapping_are_rejected(self) -> None:
        mutations = (
            lambda row: row.update(coverage_status="大概覆盖"),
            lambda row: row.update(suggested_action="建议新增FAQ"),
        )
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                normalized, semantic = _inputs([_group("group-0001", "景区几点开放？")])
                with self.assertRaises(KongtongCoverageAIOutputError):
                    build_kongtong_stage_a_review(normalized, semantic, MutatingProvider(mutation))

    def test_partial_requires_missing_and_complete_forbids_missing(self) -> None:
        mutations = (
            lambda row: row.update(coverage_status="部分覆盖", suggested_action="补充或优化现有FAQ", missing_part=""),
            lambda row: row.update(missing_part="不应存在"),
        )
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                normalized, semantic = _inputs([_group("group-0001", "景区几点开放？")])
                with self.assertRaises(KongtongCoverageAIOutputError):
                    build_kongtong_stage_a_review(normalized, semantic, MutatingProvider(mutation))

    def test_excel_has_exact_13_columns_and_review_format(self) -> None:
        normalized, semantic = _inputs()
        result = build_kongtong_stage_a_review(normalized, semantic, CoverageProvider())
        with tempfile.TemporaryDirectory() as directory:
            path = export_kongtong_stage_a_review_excel(result, Path(directory) / "审核.xlsx")
            workbook = load_workbook(path)
            sheet = workbook["知识库匹配审核"]
            self.assertEqual(tuple(cell.value for cell in sheet[1]), EXCEL_HEADERS)
            self.assertEqual(sheet.max_column, 13)
            self.assertEqual(sheet.freeze_panes, "A2")
            self.assertEqual(sheet.auto_filter.ref, f"A1:M{sheet.max_row}")
            self.assertTrue(sheet["D2"].alignment.wrap_text)
            workbook.close()

    def test_draft_confirm_sha_and_confirmed_overwrite_protection(self) -> None:
        normalized, semantic = _inputs()
        payload = build_kongtong_stage_a_review(normalized, semantic, CoverageProvider())
        with tempfile.TemporaryDirectory() as directory:
            store = MonthlyReportCycleStore(directory)
            draft = store.save_unknown_issue_stage_a_draft("kongtong", "2026-08", payload)
            self.assertEqual(draft.status, "draft")
            self.assertEqual(draft.metadata["unknownSourceSha256"], "a" * 64)
            self.assertEqual(draft.metadata["knowledgeBaseSha256"], "b" * 64)
            data_path = store.cycle_directory("kongtong", "2026-08") / "unknown-issue-stage-a.json"
            self.assertEqual(draft.metadata["resultSha256"], hashlib.sha256(data_path.read_bytes()).hexdigest())
            confirmed = store.confirm_unknown_issue_stage_a("kongtong", "2026-08")
            self.assertEqual(confirmed.status, "confirmed")
            self.assertTrue(confirmed.metadata["confirmedAt"])
            with self.assertRaises(MonthlyUnknownIssueStageAConfirmedOverwriteError):
                store.save_unknown_issue_stage_a_draft("kongtong", "2026-08", payload)

    def test_draft_review_cannot_change_immutable_source_fields(self) -> None:
        normalized, semantic = _inputs()
        payload = build_kongtong_stage_a_review(normalized, semantic, CoverageProvider())
        with tempfile.TemporaryDirectory() as directory:
            store = MonthlyReportCycleStore(directory)
            store.save_unknown_issue_stage_a_draft("kongtong", "2026-08", payload)
            edited = deepcopy(payload)
            edited["items"][0]["total_frequency"] += 1
            with self.assertRaisesRegex(ReportCycleIntegrityError, "不得修改"):
                store.save_unknown_issue_stage_a_draft("kongtong", "2026-08", edited)

    def test_allowed_review_field_can_change_while_draft(self) -> None:
        normalized, semantic = _inputs()
        payload = build_kongtong_stage_a_review(normalized, semantic, CoverageProvider())
        with tempfile.TemporaryDirectory() as directory:
            store = MonthlyReportCycleStore(directory)
            store.save_unknown_issue_stage_a_draft("kongtong", "2026-08", payload)
            edited = deepcopy(payload)
            edited["items"][0]["category"] = "开放运营"
            saved = store.save_unknown_issue_stage_a_draft("kongtong", "2026-08", edited)
            self.assertEqual(saved.data["items"][0]["category"], "开放运营")

    def test_legacy_retriever_remains_usable(self) -> None:
        from tests.test_knowledge_candidate_retriever import issue, item
        from app.services.knowledge_candidate_retriever import KnowledgeCandidateRetriever

        result = KnowledgeCandidateRetriever().retrieve(issue("如何预约挂号？"), (item(0, "预约挂号"),))
        self.assertEqual(result.candidates[0].source_order, 0)


if __name__ == "__main__":
    unittest.main()
