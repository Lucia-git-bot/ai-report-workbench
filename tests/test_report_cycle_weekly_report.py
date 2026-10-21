from __future__ import annotations

import copy
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app.services.report_cycle_cleaner import initialize_history_cycle
from app.services.report_cycle_store import ReportCycleStore
from app.services.knowledge_base_snapshot_store import KnowledgeBaseSnapshotStore
from app.services.report_cycle_weekly_report import (
    CycleWeeklyReportError,
    build_report_data_from_cycle,
    generate_weekly_report_from_cycle,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
HISTORICAL_REPORT_DATA = (
    PROJECT_ROOT / "outputs" / "weekly-report-raw-v0.2" / "intermediates" / "report-data.json"
)


class ReportCycleWeeklyReportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = ReportCycleStore(self.root / "cycles")
        self.expected = json.loads(HISTORICAL_REPORT_DATA.read_text(encoding="utf-8"))
        initialized = initialize_history_cycle(self.expected, store=self.store)
        period = self.expected["basicInfo"]["reportPeriod"]
        self.client = self.expected["basicInfo"]["clientName"]
        self.start = date.fromisoformat(period["startDate"])
        self.end = date.fromisoformat(period["endDate"])
        self.assertEqual(initialized.status, "confirmed")
        self.knowledge_store = KnowledgeBaseSnapshotStore(self.store)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _save_hot(self, *, confirm: bool = True) -> None:
        source = copy.deepcopy(self.expected["hotIntents"])
        all_items = [*source["top20"], *source["longTail"]["items"]]
        payload = {
            "schemaVersion": "1.0.0",
            "client": self.client,
            "reportPeriod": copy.deepcopy(self.expected["basicInfo"]["reportPeriod"]),
            "hotIntents": {**source, "allIntents": all_items},
        }
        self.store.save_hot_intent_draft(self.client, self.start, self.end, payload)
        if confirm:
            self.store.confirm_hot_intent(self.client, self.start, self.end)

    def _save_unknown(self, *, confirm: bool = True, questions=None, knowledge=None) -> None:
        final = list(self.expected["newQuestions"] if questions is None else questions)
        candidates = [
            {
                "issueId": f"issue-{index}",
                "standardQuestion": question,
                "category": "",
                "accepted": True,
                "isUniversal": True,
                "isRepeatable": True,
                "hasStableAnswer": True,
                "isSuitableForFaq": True,
                "reason": "历史人工确认",
            }
            for index, question in enumerate(final, start=1)
        ]
        reviews = [
            {
                "issueId": item["issueId"],
                "sourceType": "ai_candidate",
                "sourceId": item["issueId"],
                "questionText": item["standardQuestion"],
                "retained": True,
                "category": "",
                "sourceStandardQuestion": item["standardQuestion"],
            }
            for item in candidates
        ]
        payload = {
            "schemaVersion": "1.0.0",
            "client": self.client,
            "reportPeriod": copy.deepcopy(self.expected["basicInfo"]["reportPeriod"]),
            "unknownIssues": {
                "source": {"sheetName": "历史", "inquiryCountTotal": 0, "emptyQuestionRows": [], "rows": []},
                "knowledgeBase": {"sheetName": "历史", "questionField": "意图名称", "answerField": "回复答案", "items": []},
                "knowledgeBaseReportData": copy.deepcopy(
                    self.expected["knowledgeBase"] if knowledge is None else knowledge
                ),
                "classification": {
                    "allGroups": [
                        {"issueId": item["issueId"]} for item in candidates
                    ],
                    "highFrequencyIssueIds": [], "overflowHighFrequencyIssueIds": [],
                    "manualReviewIssueIds": [], "lowValueIssueIds": [], "deletedIssueIds": [],
                },
                "knowledgeMatches": [], "manualReview": [], "newFaqReviews": candidates,
                "finalNewFaqCandidates": candidates,
                "candidateReviews": reviews,
                "finalNewQuestions": reviews,
            },
        }
        self.store.save_unknown_issue_draft(self.client, self.start, self.end, payload)
        if confirm:
            self.store.confirm_unknown_issue(self.client, self.start, self.end)

    def _ready(self, *, questions=None) -> None:
        self._save_hot()
        self._save_unknown(questions=questions)

    def test_three_confirmed_modules_build_canonical_report_data(self) -> None:
        self._ready()
        actual = build_report_data_from_cycle(self.client, self.start, self.end, store=self.store)
        expected = copy.deepcopy(self.expected)
        expected["basicInfo"]["sourceFiles"] = actual["basicInfo"]["sourceFiles"]
        self.assertEqual(actual, expected)

    def test_three_confirmed_modules_generate_html_and_audit_json(self) -> None:
        self._ready()
        result = generate_weekly_report_from_cycle(
            self.client, self.start, self.end, self.root / "report.html", store=self.store
        )
        self.assertTrue(result.html_result.output_path.is_file())
        self.assertTrue(result.report_data_path.is_file())
        self.assertIn("同仁医院", result.html_result.output_path.read_text(encoding="utf-8"))

    def test_cleaned_data_must_be_confirmed(self) -> None:
        cleaned = copy.deepcopy(self.expected)
        other_start, other_end = date(2026, 8, 31), date(2026, 9, 6)
        cleaned["basicInfo"]["reportPeriod"] = {
            "startDate": other_start.isoformat(), "endDate": other_end.isoformat(),
            "displayText": "2026.8.31—2026.9.6",
        }
        from app.services.report_cycle_cleaner import _canonical_history_payload
        payload = _canonical_history_payload(cleaned)
        payload.update({"schemaVersion": "1.0.0", "rollingState": {"complete": False, "missingFields": [], "callRecords": []}})
        self.store.save_draft(payload, source_files=[])
        with self.assertRaisesRegex(CycleWeeklyReportError, "数据清洗仍待人工审核"):
            build_report_data_from_cycle(self.client, other_start, other_end, store=self.store)

    def test_hot_intent_missing_or_draft_is_rejected(self) -> None:
        with self.assertRaisesRegex(CycleWeeklyReportError, "尚未完成热门意图确认"):
            build_report_data_from_cycle(self.client, self.start, self.end, store=self.store)
        self._save_hot(confirm=False)
        with self.assertRaisesRegex(CycleWeeklyReportError, "热门意图确认仍待人工审核"):
            build_report_data_from_cycle(self.client, self.start, self.end, store=self.store)

    def test_unknown_issue_missing_or_draft_is_rejected(self) -> None:
        self._save_hot()
        with self.assertRaisesRegex(CycleWeeklyReportError, "尚未完成未知问题确认"):
            build_report_data_from_cycle(self.client, self.start, self.end, store=self.store)
        self._save_unknown(confirm=False)
        with self.assertRaisesRegex(CycleWeeklyReportError, "未知问题确认仍待人工审核"):
            build_report_data_from_cycle(self.client, self.start, self.end, store=self.store)

    def test_confirmed_manual_questions_generate_without_ai_unknown_issue(self) -> None:
        from app.services.manual_new_questions_store import ManualNewQuestionsStore

        self._save_hot()
        manual = ManualNewQuestionsStore(self.store)
        manual.add(
            self.client,
            self.start,
            self.end,
            [
                "陪诊服务有没有？怎么申请？",
                "您好，想问下同仁医院能不能校准血压计？",
                "请问如果安排住院，会提前多久通知我？",
            ],
        )
        knowledge_source = self.root / "knowledge-base.xlsx"
        from tests.test_unknown_issue_processor import create_knowledge_workbook

        create_knowledge_workbook(
            knowledge_source,
            rows=[["陪诊服务如何申请？", "请通过院内服务台咨询。"], ["血压计能否校准？", "请咨询门诊服务台。"]],
        )
        snapshot = self.knowledge_store.save_workbook(
            self.client, knowledge_source, created_at="2026-10-18T00:00:00Z"
        )
        self.knowledge_store.bind(self.client, self.start, self.end, snapshot.snapshot_id)

        result = generate_weekly_report_from_cycle(
            self.client,
            self.start,
            self.end,
            self.root / "manual-only.html",
            store=self.store,
        )

        self.assertEqual(
            result.report_data["newQuestions"],
            [
                "陪诊服务有没有？怎么申请？",
                "您好，想问下同仁医院能不能校准血压计？",
                "请问如果安排住院，会提前多久通知我？",
            ],
        )
        self.assertEqual(
            result.report_data["knowledgeBase"],
            {
                key: value
                for key, value in snapshot.knowledge.items()
                if key != "changeCountsKnown"
            },
        )
        self.assertEqual(
            result.report_data["basicInfo"]["sourceFiles"]["knowledgeBaseWorkbook"],
            "knowledge-base.xlsx",
        )
        self.assertEqual(
            result.report_data["basicInfo"]["sourceFiles"]["knowledgeBaseSnapshotId"],
            snapshot.snapshot_id,
        )
        self.assertTrue(result.html_result.output_path.is_file())
        html = result.html_result.output_path.read_text(encoding="utf-8")
        for question in result.report_data["newQuestions"]:
            self.assertIn(question, html)
        self.assertFalse(
            (self.store.cycle_directory(self.client, self.start, self.end) / "unknown-issue.json").exists()
        )

    def test_ai_and_manual_new_questions_remain_merged_and_deduplicated(self) -> None:
        from app.services.manual_new_questions_store import ManualNewQuestionsStore

        self._ready(questions=["AI确认问题", "共同问题"])
        manual = ManualNewQuestionsStore(self.store)
        manual.add(
            self.client,
            self.start,
            self.end,
            ["共同问题", "手动确认问题"],
        )

        actual = build_report_data_from_cycle(
            self.client, self.start, self.end, store=self.store
        )

        self.assertEqual(actual["newQuestions"], ["AI确认问题", "共同问题", "手动确认问题"])

    def test_reopened_unknown_issue_blocks_weekly_report_until_reconfirmed(self) -> None:
        self._ready(questions=["如何办理转院？"])
        self.store.reopen_unknown_issue_for_edit(self.client, self.start, self.end)
        with self.assertRaisesRegex(CycleWeeklyReportError, "未知问题确认仍待人工审核"):
            build_report_data_from_cycle(self.client, self.start, self.end, store=self.store)

    def test_reconfirmed_unknown_issue_supplies_edited_text_to_weekly_report(self) -> None:
        self._ready(questions=["如何办理转院？"])
        self.store.reopen_unknown_issue_for_edit(self.client, self.start, self.end)
        self.store.update_final_new_questions(
            self.client, self.start, self.end,
            [{"issueId": "issue-1", "sourceType": "ai_candidate", "sourceId": "issue-1",
              "questionText": "转院怎么办理？", "retained": True}],
        )
        self.store.confirm_unknown_issue(self.client, self.start, self.end)
        report_data = build_report_data_from_cycle(
            self.client, self.start, self.end, store=self.store
        )
        self.assertEqual(report_data["newQuestions"], ["转院怎么办理？"])

    def test_empty_final_questions_generate_normally(self) -> None:
        self._ready(questions=[])
        actual = build_report_data_from_cycle(self.client, self.start, self.end, store=self.store)
        self.assertEqual(actual["newQuestions"], [])

    def test_final_questions_come_only_from_confirmed_unknown_issue(self) -> None:
        self._ready(questions=["人工确认问题A", "人工确认问题B"])
        actual = build_report_data_from_cycle(self.client, self.start, self.end, store=self.store)
        self.assertEqual(actual["newQuestions"], ["人工确认问题A", "人工确认问题B"])
        stored = self.store.load_unknown_issue(self.client, self.start, self.end)
        self.assertTrue(all("sourceType" in item for item in stored.data["unknownIssues"]["finalNewQuestions"]))

    def test_history_and_monthly_data_come_from_cleaned_data(self) -> None:
        self._ready()
        actual = build_report_data_from_cycle(self.client, self.start, self.end, store=self.store)
        business = self.store.load_cycle(self.client, self.start, self.end).cleaned_data["businessData"]
        self.assertEqual(actual["callOverview"]["weekOverWeek"], business["callOverview"]["weekOverWeek"])
        self.assertEqual(actual["aiAutoResolution"]["monthlyTrend"], business["aiAutoResolution"]["monthlyTrend"])

    def test_old_confirmed_cycle_backfills_previous_satisfaction_without_recleaning(self) -> None:
        previous_report = copy.deepcopy(self.expected)
        previous_start = self.start - timedelta(days=7)
        previous_end = self.end - timedelta(days=7)
        previous_report["basicInfo"]["reportPeriod"] = {
            "startDate": previous_start.isoformat(),
            "endDate": previous_end.isoformat(),
            "displayText": f"{previous_start:%Y.%m.%d}—{previous_end:%Y.%m.%d}",
        }
        previous_report["satisfaction"] = {"responseCount": 1, "positiveCount": 1}
        initialize_history_cycle(previous_report, store=self.store)
        self._ready()

        result = generate_weekly_report_from_cycle(
            self.client, self.start, self.end, self.root / "satisfaction.html", store=self.store
        )

        satisfaction = result.report_data["satisfaction"]
        self.assertEqual(satisfaction["responseCount"], self.expected["satisfaction"]["responseCount"])
        self.assertEqual(satisfaction["positiveCount"], self.expected["satisfaction"]["positiveCount"])
        self.assertEqual(satisfaction["previousResponseCount"], 1)
        self.assertEqual(satisfaction["previousPositiveCount"], 1)
        self.assertEqual(satisfaction["previousPositiveRate"], 1.0)
        html_satisfaction = result.html_result.template_view_data["serviceDuration"]["satisfaction"]
        self.assertEqual(html_satisfaction["previousReviews"], 1)
        self.assertEqual(html_satisfaction["previousPositive"], 1)

    def test_knowledge_base_comes_from_independent_cycle_snapshot(self) -> None:
        self._ready()
        actual = build_report_data_from_cycle(self.client, self.start, self.end, store=self.store)
        self.assertEqual(actual["knowledgeBase"], self.expected["knowledgeBase"])
        snapshot = self.knowledge_store.resolve_for_cycle(
            self.client, self.start, self.end
        )
        self.assertIsNotNone(snapshot)
        self.assertEqual(
            actual["basicInfo"]["sourceFiles"]["knowledgeBaseSnapshotId"],
            snapshot.snapshot_id,
        )

    def test_bound_snapshot_is_stable_after_newer_version_is_uploaded(self) -> None:
        from tests.test_unknown_issue_processor import create_knowledge_workbook

        self._save_hot()
        self._save_unknown()
        first_source = self.root / "knowledge-v1.xlsx"
        second_source = self.root / "knowledge-v2.xlsx"
        create_knowledge_workbook(first_source, rows=[["问题V1", "答案V1"]])
        create_knowledge_workbook(second_source, rows=[["问题V2", "答案V2"]])
        first = self.knowledge_store.save_workbook(
            self.client, first_source, created_at="2026-10-18T00:00:00Z"
        )
        self.knowledge_store.bind(
            self.client, self.start, self.end, first.snapshot_id
        )
        before = build_report_data_from_cycle(
            self.client, self.start, self.end, store=self.store
        )
        before_copy = copy.deepcopy(before)
        second = self.knowledge_store.save_workbook(
            self.client, second_source, created_at="2026-11-01T00:00:00Z"
        )
        self.knowledge_store.bind(
            self.client, self.start, self.end, second.snapshot_id
        )
        after = build_report_data_from_cycle(
            self.client, self.start, self.end, store=self.store
        )

        self.assertEqual(before_copy["knowledgeBase"]["items"][0]["originalQuestion"], "问题V1")
        self.assertEqual(after["knowledgeBase"]["items"][0]["originalQuestion"], "问题V2")
        self.assertEqual(
            before_copy["basicInfo"]["sourceFiles"]["knowledgeBaseSnapshotId"],
            first.snapshot_id,
        )
        self.assertEqual(
            after["basicInfo"]["sourceFiles"]["knowledgeBaseSnapshotId"],
            second.snapshot_id,
        )

    def test_canonical_report_data_preserves_knowledge_change_flags(self) -> None:
        knowledge = copy.deepcopy(self.expected["knowledgeBase"])
        knowledge["items"][0]["isNew"] = True
        knowledge["items"][0]["isAdjusted"] = True
        knowledge["newEntryCount"] = 1
        knowledge["adjustedEntryCount"] = 1
        self._save_hot()
        self._save_unknown(knowledge=knowledge)
        self.knowledge_store.bind(
            self.client,
            self.start,
            self.end,
            self.knowledge_store.import_from_unknown_issue(
                self.client, self.start, self.end
            ).snapshot_id,
        )

        actual = build_report_data_from_cycle(
            self.client, self.start, self.end, store=self.store
        )

        self.assertTrue(actual["knowledgeBase"]["items"][0]["isNew"])
        self.assertTrue(actual["knowledgeBase"]["items"][0]["isAdjusted"])
        self.assertEqual(actual["knowledgeBase"]["newEntryCount"], 1)
        self.assertEqual(actual["knowledgeBase"]["adjustedEntryCount"], 1)


if __name__ == "__main__":
    unittest.main()
