from __future__ import annotations

import hashlib
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from openpyxl import load_workbook

from app.services.kongtong_monthly_report_data import _validate_unknown_issue_input
from app.services.kongtong_monthly_report_generator import load_confirmed_unknown_issue_final
from app.services.kongtong_unknown_issue_stage_b import (
    EXCEL_HEADERS,
    KongtongStageBAIOutputError,
    KongtongStageBInputError,
    build_kongtong_unknown_issue_final,
    build_kongtong_unknown_issue_final_from_store,
    compare_with_historical_reference,
    export_kongtong_unknown_issue_final_excel,
)
from app.services.kongtong_unknown_issue_stage_b_provider import (
    KongtongStageBAIProvider,
    STAGE_B_MERGE_PROMPT,
    STAGE_B_RECHECK_PROMPT,
)
from app.services.unknown_issue_ai_provider import UnknownIssueAISettings
from app.services.monthly_report_cycle_store import (
    MonthlyReportCycleStore,
    MonthlyUnknownIssueFinalConfirmedOverwriteError,
)
from app.services.report_cycle_store import ReportCycleNotConfirmedError


def _candidate(knowledge_id=1, question="老人优待证件"):
    return {"knowledge_id": knowledge_id, "faq_question": question, "retrieval_rank": 1, "retrieval_score": 1.0, "matched_fields": ["faq_answer"]}


def _item(group_id, status, question, order, frequency=1, missing=""):
    matched = [1] if status in {"完整覆盖", "部分覆盖"} else []
    return {
        "group_id": group_id,
        "category": "具体业务意图",
        "standard_question": question,
        "source_orders": [order],
        "representative_questions": [question],
        "merged_question_count": 1,
        "total_frequency": frequency,
        "semantic_reason": "同一答案",
        "retrieval_candidates": [_candidate()],
        "coverage_status": status,
        "matched_knowledge_ids": matched,
        "matched_questions": ["老人优待证件"] if matched else [],
        "answer_summary": "证件要求" if matched else "",
        "covered_part": "证件要求" if matched else "",
        "missing_part": missing,
        "judgment_reason": "答案级判断",
        "suggested_action": {"完整覆盖": "不新增", "部分覆盖": "补充或优化现有FAQ", "未覆盖": "建议新增FAQ", "不适合沉淀为FAQ": "转人工或实时查询"}[status],
        "status": "pending_review",
    }


def _stage_a():
    return {
        "schema_version": "1.0.0", "customer_id": "kongtong", "report_type": "monthly", "period_key": "2026-08",
        "stage": "knowledge_match_review",
        "items": [
            _item("g-partial", "部分覆盖", "老人票多少钱，需要带什么证件？", 1, 3, "老人票具体价格"),
            _item("g-unknown", "未覆盖", "船票什么时候开放预约？", 2, 1),
            _item("g-complete", "完整覆盖", "老人需要什么证件？", 3),
            _item("g-unsuitable", "不适合沉淀为FAQ", "我的订单现在退款了吗？", 4),
        ],
        "statistics": {},
        "source_lineage": {"unknown_source_sha256": "a" * 64, "knowledge_base_sha256": "b" * 64, "semantic_result_sha256": "c" * 64},
        "validation": {"status": "valid", "warnings": [], "errors": []}, "execution_audit": {},
    }


def _knowledge():
    return [
        {"knowledge_id": 1, "faq_question": "老人优惠所需证件", "faq_answer": "老人须携带有效证件核验。", "category_reference": "老人优惠", "similar_questions": ["老人带什么证件"]},
        {"knowledge_id": 2, "faq_question": "购票方式", "faq_answer": "可通过官方渠道购票。", "category_reference": "票务", "similar_questions": []},
    ]


class FakeProvider:
    def __init__(self, *, merge=True, filter_unknown=False):
        self.merge = merge
        self.filter_unknown = filter_unknown
        self.recheck_inputs = []
        self.merge_inputs = []

    def recheck_candidates(self, items):
        self.recheck_inputs = deepcopy(list(items))
        rows = []
        for item in items:
            if item["group_id"] == "g-partial":
                rows.append({"group_id": "g-partial", "review_status": "部分覆盖", "matched_knowledge_ids": [item["candidates"][0]["knowledge_id"]], "gap_question": "老人票多少钱？", "faq_suitability": "适合沉淀", "review_reason": "证件已覆盖，仅价格缺失"})
            elif self.filter_unknown:
                rows.append({"group_id": item["group_id"], "review_status": "完整覆盖", "matched_knowledge_ids": [item["candidates"][0]["knowledge_id"]], "gap_question": "", "faq_suitability": "适合沉淀", "review_reason": "更新后的知识已覆盖"})
            else:
                rows.append({"group_id": item["group_id"], "review_status": "未覆盖", "matched_knowledge_ids": [], "gap_question": item["standard_question"], "faq_suitability": "适合沉淀", "review_reason": "知识库没有预约开放时间"})
        return {"reviews": rows}

    def repair_recheck(self, items, previous_output, validation_error):
        return self.recheck_candidates(items)

    def merge_final_gaps(self, items):
        self.merge_inputs = deepcopy(list(items))
        if self.merge and len(items) > 1:
            return {"final_groups": [{"source_stage_a_group_ids": [item["group_id"] for item in items], "category": "票务价格及预约开放", "natural_question": "老人票多少钱？船票什么时候开放预约？", "merge_reason": "测试同一票务场景"}]}
        return {"final_groups": [{"source_stage_a_group_ids": [item["group_id"]], "category": "老人票具体价格" if item["group_id"] == "g-partial" else "船票预约开放时间", "natural_question": item["gap_question"], "merge_reason": "不同业务规则分别保留"} for item in items]}

    def repair_merge(self, items, previous_output, validation_error):
        return self.merge_final_gaps(items)


class StageBTests(unittest.TestCase):
    def test_pipeline_rechecks_partial_missing_part_and_tracks_all_destinations(self):
        provider = FakeProvider(merge=False)
        result = build_kongtong_unknown_issue_final(_stage_a(), _knowledge(), provider, stage_b_knowledge_sha256="d" * 64)
        self.assertEqual(provider.recheck_inputs[0]["standard_question"], "老人票具体价格")
        self.assertEqual(result["items"][0]["natural_question"], "老人票多少钱？")
        self.assertNotIn("standard_question", provider.merge_inputs[0])
        self.assertNotIn("representative_text", provider.merge_inputs[0])
        all_ids = {gid for item in result["items"] for gid in item["source_stage_a_group_ids"]} | {item["group_id"] for item in result["filtered_items"]}
        self.assertEqual(all_ids, {"g-partial", "g-unknown", "g-complete", "g-unsuitable"})
        self.assertTrue(result["source_lineage"]["knowledge_version_changed"])

    def test_frequency_one_is_retained_and_merge_frequency_is_python_sum(self):
        result = build_kongtong_unknown_issue_final(_stage_a(), _knowledge(), FakeProvider(), stage_b_knowledge_sha256="b" * 64)
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["items"][0]["total_frequency"], 4)
        self.assertEqual(result["items"][0]["source_orders"], [1, 2])
        self.assertFalse(result["source_lineage"]["knowledge_version_changed"])

    def test_updated_knowledge_can_remove_previously_unknown(self):
        result = build_kongtong_unknown_issue_final(_stage_a(), _knowledge(), FakeProvider(merge=False, filter_unknown=True), stage_b_knowledge_sha256="d" * 64)
        self.assertEqual([i["source_stage_a_group_ids"] for i in result["items"]], [["g-partial"]])
        self.assertIn("g-unknown", {i["group_id"] for i in result["filtered_items"]})

    def test_second_review_can_filter_unsuitable_faq(self):
        class Unsuitable(FakeProvider):
            def recheck_candidates(self, items):
                result = super().recheck_candidates(items)
                for row in result["reviews"]:
                    if row["group_id"] == "g-unknown":
                        row.update(review_status="不适合沉淀为FAQ", matched_knowledge_ids=[], gap_question="", faq_suitability="不适合沉淀", review_reason="实时状态无法形成稳定答案")
                return result
        result = build_kongtong_unknown_issue_final(_stage_a(), _knowledge(), Unsuitable(merge=False), stage_b_knowledge_sha256="d" * 64)
        self.assertEqual([item["source_stage_a_group_ids"] for item in result["items"]], [["g-partial"]])
        audit = {item["group_id"]: item for item in result["filtered_items"]}
        self.assertEqual(audit["g-unknown"]["final_disposition"], "不适合沉淀为FAQ")

    def test_invalid_or_fabricated_ai_output_is_rejected(self):
        class Bad(FakeProvider):
            def merge_final_gaps(self, items):
                return {"final_groups": [{"source_stage_a_group_ids": [item["group_id"] for item in items], "category": "门票问题", "natural_question": "票价是999元吗？", "merge_reason": "强并"}]}
            repair_merge = FakeProvider.repair_merge
        with self.assertRaises(KongtongStageBAIOutputError):
            build_kongtong_unknown_issue_final(_stage_a(), _knowledge(), Bad(), stage_b_knowledge_sha256="d" * 64)

    def test_missing_ai_item_is_repaired_and_unknown_id_is_rejected(self):
        class MissingThenRepair(FakeProvider):
            first = True
            def recheck_candidates(self, items):
                result = super().recheck_candidates(items)
                if self.first:
                    self.first = False
                    result["reviews"].pop()
                return result
        repaired = build_kongtong_unknown_issue_final(_stage_a(), _knowledge(), MissingThenRepair(merge=False), stage_b_knowledge_sha256="d" * 64)
        self.assertEqual(repaired["execution_audit"]["repair_call_count"], 1)

        class Unknown(FakeProvider):
            def recheck_candidates(self, items):
                return {"reviews": [{"group_id": "not-real", "review_status": "未覆盖", "matched_knowledge_ids": [], "gap_question": "问题？", "faq_suitability": "适合沉淀", "review_reason": "测试"}]}
            def repair_recheck(self, items, previous_output, validation_error):
                return self.recheck_candidates(items)
        with self.assertRaisesRegex(KongtongStageBAIOutputError, "未知group_id"):
            build_kongtong_unknown_issue_final(_stage_a(), _knowledge(), Unknown(), stage_b_knowledge_sha256="d" * 64)

    def test_excel_is_single_sheet_four_columns_and_reply_is_true_blank(self):
        result = build_kongtong_unknown_issue_final(_stage_a(), _knowledge(), FakeProvider(merge=False), stage_b_knowledge_sha256="d" * 64)
        with tempfile.TemporaryDirectory() as directory:
            path = export_kongtong_unknown_issue_final_excel(result, directory)
            self.assertEqual(path.name, "崆峒胜境_知识库未覆盖问题_2026年8月.xlsx")
            workbook = load_workbook(path)
            self.assertEqual(workbook.sheetnames, ["知识库未覆盖问题"])
            sheet = workbook.active
            self.assertEqual(tuple(cell.value for cell in sheet[1]), EXCEL_HEADERS)
            self.assertEqual(sheet.max_column, 4)
            self.assertEqual(sheet.auto_filter.ref, f"A1:D{sheet.max_row}")
            self.assertEqual(sheet.freeze_panes, "A2")
            self.assertEqual([sheet.cell(row=i, column=1).value for i in range(2, sheet.max_row + 1)], list(range(1, sheet.max_row)))
            self.assertTrue(all(sheet.cell(row=i, column=4).value is None for i in range(2, sheet.max_row + 1)))
            self.assertEqual(sheet["A1"].fill.fgColor.rgb[-6:], "5B9BD5")
            self.assertEqual(sheet["A1"].font.color.rgb[-6:], "FFFFFF")
            workbook.close()

    def test_store_draft_confirm_sha_and_overwrite_protection(self):
        result = build_kongtong_unknown_issue_final(_stage_a(), _knowledge(), FakeProvider(merge=False), stage_b_knowledge_sha256="d" * 64)
        with tempfile.TemporaryDirectory() as directory:
            store = MonthlyReportCycleStore(directory)
            draft = store.save_unknown_issue_final_draft("kongtong", "2026-08", result)
            self.assertEqual(draft.status, "draft")
            confirmed = store.confirm_unknown_issue_final("kongtong", "2026-08")
            self.assertEqual(confirmed.status, "confirmed")
            self.assertEqual(confirmed.metadata["stageAResultSha256"], result["source_lineage"]["stage_a_result_sha256"])
            data_path = store.cycle_directory("kongtong", "2026-08") / "unknown-issue-final.json"
            self.assertEqual(confirmed.metadata["finalResultSha256"], hashlib.sha256(data_path.read_bytes()).hexdigest())
            loaded, trace = load_confirmed_unknown_issue_final(store, "kongtong", "2026-08")
            self.assertEqual(loaded["items"], confirmed.data["items"])
            self.assertEqual(trace["status"], "confirmed")
            with self.assertRaises(MonthlyUnknownIssueFinalConfirmedOverwriteError):
                store.save_unknown_issue_final_draft("kongtong", "2026-08", result)

    def test_production_entry_rejects_draft_stage_a(self):
        class Store:
            def load_unknown_issue_stage_a(self, customer_id, period_key, require_confirmed=True):
                self.required = require_confirmed
                raise ReportCycleNotConfirmedError("draft")
        with self.assertRaises(ReportCycleNotConfirmedError):
            build_kongtong_unknown_issue_final_from_store(Store(), "kongtong", "2026-08", _knowledge(), FakeProvider())

    def test_production_entry_reads_confirmed_stage_a_artifact(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MonthlyReportCycleStore(directory)
            store.save_unknown_issue_stage_a_draft("kongtong", "2026-08", _stage_a())
            with self.assertRaises(ReportCycleNotConfirmedError):
                build_kongtong_unknown_issue_final_from_store(store, "kongtong", "2026-08", _knowledge(), FakeProvider(merge=False))
            stage_a_record = store.confirm_unknown_issue_stage_a("kongtong", "2026-08")
            result = build_kongtong_unknown_issue_final_from_store(store, "kongtong", "2026-08", _knowledge(), FakeProvider(merge=False), stage_b_knowledge_sha256="d" * 64)
            self.assertEqual(result["source_lineage"]["stage_a_result_sha256"], stage_a_record.metadata["resultSha256"])
            draft = store.save_unknown_issue_final_draft("kongtong", "2026-08", result)
            confirmed = store.confirm_unknown_issue_final("kongtong", "2026-08")
            self.assertEqual(draft.status, "draft")
            self.assertEqual(confirmed.status, "confirmed")

    def test_different_business_rules_remain_separate_and_frequency_is_recalculable(self):
        result = build_kongtong_unknown_issue_final(_stage_a(), _knowledge(), FakeProvider(merge=False), stage_b_knowledge_sha256="d" * 64)
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual({item["category"] for item in result["items"]}, {"老人票具体价格", "船票预约开放时间"})
        for item in result["items"]:
            self.assertEqual(item["total_frequency"], sum(item["source_frequencies"].values()))

    def test_monthly_report_projection_consumes_confirmed_final(self):
        result = build_kongtong_unknown_issue_final(_stage_a(), _knowledge(), FakeProvider(merge=False), stage_b_knowledge_sha256="d" * 64)
        result["status"] = "confirmed"
        items = _validate_unknown_issue_input(result, "kongtong", "2026-08", allow_fixture=False)
        self.assertEqual(items[0]["visitor_question"], result["items"][0]["natural_question"])
        self.assertEqual(items[0]["current_status"], "待景区补充答案")

    def test_difference_analyzer_runs_after_generation(self):
        result = build_kongtong_unknown_issue_final(_stage_a(), _knowledge(), FakeProvider(merge=False), stage_b_knowledge_sha256="d" * 64)
        with tempfile.TemporaryDirectory() as directory:
            reference = Path(directory) / "reference.xlsx"
            wb = __import__("openpyxl").Workbook(); ws = wb.active; ws.title = "知识库未覆盖问题"; ws.append(EXCEL_HEADERS)
            ws.append([1, "老人票具体价格", "老人票多少钱？", None]); wb.save(reference); wb.close()
            diff = compare_with_historical_reference(result, reference)
            self.assertEqual(set(diff), {"semantic_match", "historical_only", "automatic_only", "merged", "split", "note"})
            self.assertTrue(diff["semantic_match"])

    def test_reply_answer_and_natural_question_validation(self):
        result = build_kongtong_unknown_issue_final(_stage_a(), _knowledge(), FakeProvider(merge=False), stage_b_knowledge_sha256="d" * 64)
        bad = deepcopy(result); bad["items"][0]["reply_answer"] = "待补充"
        with self.assertRaises(KongtongStageBInputError):
            export_kongtong_unknown_issue_final_excel(bad, tempfile.gettempdir())

    def test_concrete_provider_keeps_both_real_methods_and_never_receives_history(self):
        class Client:
            usage_records = []
            def __init__(self): self.calls = []
            def complete_json(self, **kwargs):
                self.calls.append(kwargs)
                return {"final_groups": []} if "最终归并" in kwargs["stage"] else {"reviews": []}
        client = Client()
        settings = UnknownIssueAISettings(base_url="https://example.invalid/v1", api_key="test", username="tester", model="gpt-5.6-sol")
        provider = KongtongStageBAIProvider(settings, client=client)
        self.assertEqual(provider.recheck_candidates([]), {"reviews": []})
        self.assertEqual(provider.merge_final_gaps([]), {"final_groups": []})
        self.assertEqual(len(client.calls), 2)
        self.assertNotIn("历史", STAGE_B_RECHECK_PROMPT + STAGE_B_MERGE_PROMPT)


if __name__ == "__main__":
    unittest.main()
