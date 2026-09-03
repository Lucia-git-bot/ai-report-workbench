from __future__ import annotations

import copy
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from app.services.report_cycle_cleaner import initialize_history_cycle
from app.services.report_cycle_store import ReportCycleStore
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

    def _save_unknown(self, *, confirm: bool = True, questions=None) -> None:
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
                "knowledgeBaseReportData": copy.deepcopy(self.expected["knowledgeBase"]),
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

    def test_empty_final_questions_generate_normally(self) -> None:
        self._ready(questions=[])
        actual = build_report_data_from_cycle(self.client, self.start, self.end, store=self.store)
        self.assertEqual(actual["newQuestions"], [])

    def test_final_questions_come_only_from_confirmed_unknown_issue(self) -> None:
        self._ready(questions=["人工确认问题A", "人工确认问题B"])
        actual = build_report_data_from_cycle(self.client, self.start, self.end, store=self.store)
        self.assertEqual(actual["newQuestions"], ["人工确认问题A", "人工确认问题B"])

    def test_history_and_monthly_data_come_from_cleaned_data(self) -> None:
        self._ready()
        actual = build_report_data_from_cycle(self.client, self.start, self.end, store=self.store)
        business = self.store.load_cycle(self.client, self.start, self.end).cleaned_data["businessData"]
        self.assertEqual(actual["callOverview"]["weekOverWeek"], business["callOverview"]["weekOverWeek"])
        self.assertEqual(actual["aiAutoResolution"]["monthlyTrend"], business["aiAutoResolution"]["monthlyTrend"])

    def test_knowledge_base_comes_from_unknown_issue_cycle_artifact(self) -> None:
        self._ready()
        actual = build_report_data_from_cycle(self.client, self.start, self.end, store=self.store)
        self.assertEqual(actual["knowledgeBase"], self.expected["knowledgeBase"])


if __name__ == "__main__":
    unittest.main()
