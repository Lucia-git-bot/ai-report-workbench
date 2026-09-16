from __future__ import annotations

import copy
import tempfile
import unittest
from datetime import date
from pathlib import Path

from app.services.report_cycle_cleaner import initialize_history_cycle
from app.services.report_cycle_store import (
    UNKNOWN_ISSUE_DATA_FILENAME,
    ReportCycleIntegrityError,
    ReportCycleNotConfirmedError,
    ReportCycleNotFoundError,
    ReportCycleStore,
)
from app.services.report_cycle_unknown_issue import (
    confirm_unknown_issue,
    load_unknown_issue,
    reopen_unknown_issue_for_edit,
    save_unknown_issue_draft,
    update_final_new_questions,
)
from app.services.unknown_issue_processor import analyze_unknown_issues
from tests.test_unknown_issue_processor import (
    FakeAIProvider,
    create_knowledge_workbook,
    create_unknown_workbook,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPORT_DATA = PROJECT_ROOT / "docs" / "report-data.json"
CLIENT = "同仁医院"
START = date(2026, 8, 17)
END = date(2026, 8, 23)


class ReportCycleUnknownIssueTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = ReportCycleStore(self.root / "cycles")
        initialize_history_cycle(REPORT_DATA, store=self.store)
        self.unknown = self.root / "unknown.xlsx"
        self.knowledge = self.root / "knowledge.xlsx"
        create_unknown_workbook(
            self.unknown,
            rows=[[f"问题{i}", 8 - i, None, f"session-{i}"] for i in range(1, 8)],
        )
        create_knowledge_workbook(self.knowledge, rows=[["FAQ", "答案"]])
        self.analysis = analyze_unknown_issues(
            self.unknown, self.knowledge, FakeAIProvider()
        )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _save(self):
        return save_unknown_issue_draft(
            self.analysis,
            client=CLIENT,
            start_date=START,
            end_date=END,
            store=self.store,
            unknown_source=self.unknown,
            knowledge_source=self.knowledge,
        )

    def _review(self, *, retained: bool = True, question: str = "人工确认后的新增问题"):
        candidate = self.analysis.final_new_faq_candidates[0]
        return update_final_new_questions(
            CLIENT,
            START,
            END,
            [{
                "issueId": candidate.match.issue.issue_id,
                "questionText": question,
                "retained": retained,
            }],
            store=self.store,
        )

    def test_complete_analysis_is_saved_in_existing_cycle_as_draft(self) -> None:
        result = self._save()
        self.assertEqual(result.status, "draft")
        unknown = result.data["unknownIssues"]
        self.assertEqual(len(unknown["source"]["rows"]), 7)
        self.assertEqual(len(unknown["classification"]["allGroups"]), 7)
        self.assertEqual(len(unknown["knowledgeMatches"]), 4)
        self.assertEqual(len(unknown["manualReview"]), 2)
        self.assertEqual(len(unknown["newFaqReviews"]), 1)
        self.assertEqual(len(unknown["finalNewFaqCandidates"]), 1)
        self.assertIsNone(unknown["candidateReviews"])
        self.assertIsNone(unknown["finalNewQuestions"])
        self.assertTrue(
            (self.store.cycle_directory(CLIENT, START, END) / UNKNOWN_ISSUE_DATA_FILENAME).is_file()
        )

    def test_change_marker_flags_are_saved_in_unknown_issue_artifact(self) -> None:
        create_knowledge_workbook(
            self.knowledge,
            headers=["意图名称", "回复答案", "变更标记"],
            rows=[["FAQ", "答案", "9.14新增、答案调整"]],
        )

        knowledge = self._save().data["unknownIssues"]["knowledgeBaseReportData"]

        self.assertEqual(knowledge["newEntryCount"], 1)
        self.assertEqual(knowledge["adjustedEntryCount"], 1)
        self.assertTrue(knowledge["items"][0]["isNew"])
        self.assertTrue(knowledge["items"][0]["isAdjusted"])

    def test_complete_evidence_and_match_details_are_preserved(self) -> None:
        unknown = self._save().data["unknownIssues"]
        source = unknown["source"]["rows"][0]
        self.assertEqual(source["question"], "问题1")
        self.assertEqual(source["sessionId"], "session-1")
        group = unknown["classification"]["allGroups"][0]
        self.assertIn("sourceRows", group)
        self.assertIn("standardQuestion", group)
        self.assertIn("category", group)
        candidate = unknown["knowledgeMatches"][0]["candidates"][0]
        self.assertEqual(candidate["knowledgeItem"]["question"], "FAQ")
        self.assertIn("matchRate", candidate)
        self.assertIn("reason", candidate)

    def test_human_final_new_questions_are_saved_separately(self) -> None:
        self._save()
        reviewed = self._review(retained=True, question="最终采用的问题表述")
        decisions = reviewed.data["unknownIssues"]["finalNewQuestions"]
        self.assertEqual(len(decisions), 1)
        self.assertEqual(decisions[0]["questionText"], "最终采用的问题表述")
        self.assertTrue(decisions[0]["retained"])
        self.assertEqual(decisions[0]["category"], "测试类别")
        self.assertIn("sourceStandardQuestion", decisions[0])

    def test_rejecting_all_candidates_saves_an_empty_final_question_list(self) -> None:
        self._save()
        reviewed = self._review(retained=False)
        self.assertEqual(reviewed.data["unknownIssues"]["finalNewQuestions"], [])
        self.assertFalse(reviewed.data["unknownIssues"]["candidateReviews"][0]["retained"])

    def test_three_sources_are_saved_in_one_final_question_list(self) -> None:
        self._save()
        candidate = self.analysis.final_new_faq_candidates[0].match.issue
        manual = self.analysis.manual_review[0].issue
        reviewed = update_final_new_questions(
            CLIENT, START, END,
            [
                {"issueId": candidate.issue_id, "sourceType": "ai_candidate", "sourceId": candidate.issue_id,
                 "questionText": "AI候选问题", "retained": True},
                {"issueId": manual.issue_id, "sourceType": "manual_confirm", "sourceId": manual.issue_id,
                 "questionText": "部分匹配人工加入问题", "retained": True},
                {"issueId": "manual-add-1", "sourceType": "manual_add", "sourceId": "manual-add-1",
                 "questionText": "人工自定义问题", "retained": True},
            ],
            store=self.store,
        )
        final = reviewed.data["unknownIssues"]["finalNewQuestions"]
        self.assertEqual([item["sourceType"] for item in final], [
            "ai_candidate", "manual_confirm", "manual_add",
        ])
        self.assertEqual([item["questionText"] for item in final], [
            "AI候选问题", "部分匹配人工加入问题", "人工自定义问题",
        ])
        self.assertEqual(final[1]["sourceId"], manual.issue_id)

    def test_duplicate_final_question_text_is_rejected(self) -> None:
        self._save()
        candidate = self.analysis.final_new_faq_candidates[0].match.issue
        manual = self.analysis.manual_review[0].issue
        with self.assertRaisesRegex(ReportCycleIntegrityError, "完全相同"):
            update_final_new_questions(
                CLIENT, START, END,
                [
                    {"issueId": candidate.issue_id, "questionText": "重复问题", "retained": True},
                    {"issueId": manual.issue_id, "sourceType": "manual_confirm", "sourceId": manual.issue_id,
                     "questionText": "重复问题", "retained": True},
                ],
                store=self.store,
            )

    def test_manual_source_must_reference_saved_analysis_item(self) -> None:
        self._save()
        candidate = self.analysis.final_new_faq_candidates[0].match.issue
        with self.assertRaisesRegex(ReportCycleIntegrityError, "无效的部分匹配项"):
            update_final_new_questions(
                CLIENT, START, END,
                [
                    {"issueId": candidate.issue_id, "questionText": "候选", "retained": False},
                    {"issueId": "missing", "sourceType": "manual_confirm", "sourceId": "missing",
                     "questionText": "错误来源", "retained": True},
                ],
                store=self.store,
            )

    def test_draft_requires_human_review_before_confirmation(self) -> None:
        self._save()
        with self.assertRaisesRegex(ReportCycleIntegrityError, "人工筛选"):
            confirm_unknown_issue(CLIENT, START, END, store=self.store)

    def test_reviewed_draft_can_be_confirmed_and_reloaded(self) -> None:
        self._save()
        self._review()
        confirmed = confirm_unknown_issue(CLIENT, START, END, store=self.store)
        reloaded = load_unknown_issue(CLIENT, START, END, store=self.store)
        self.assertEqual(confirmed.status, "confirmed")
        self.assertEqual(reloaded.data, confirmed.data)
        self.assertIsNotNone(confirmed.metadata["confirmedAt"])

    def test_confirmed_result_can_return_to_draft_for_editing(self) -> None:
        self._save()
        self._review(question="确认时的问题")
        confirmed = confirm_unknown_issue(CLIENT, START, END, store=self.store)
        reopened = reopen_unknown_issue_for_edit(CLIENT, START, END, store=self.store)
        self.assertEqual(confirmed.status, "confirmed")
        self.assertEqual(reopened.status, "draft")
        self.assertIsNone(reopened.metadata["confirmedAt"])

    def test_reopening_preserves_analysis_and_final_questions(self) -> None:
        self._save()
        self._review(question="已确认的最终问题")
        confirmed = confirm_unknown_issue(CLIENT, START, END, store=self.store)
        before = copy.deepcopy(confirmed.data)
        reopened = reopen_unknown_issue_for_edit(CLIENT, START, END, store=self.store)
        self.assertEqual(reopened.data, before)
        self.assertEqual(
            reopened.data["unknownIssues"]["finalNewQuestions"][0]["questionText"],
            "已确认的最终问题",
        )

    def test_reediting_three_sources_only_changes_final_text_and_decision(self) -> None:
        self._save()
        candidate = self.analysis.final_new_faq_candidates[0].match.issue
        manual = self.analysis.manual_review[0].issue
        initial = [
            {"issueId": candidate.issue_id, "sourceType": "ai_candidate", "sourceId": candidate.issue_id,
             "questionText": "AI原文本", "retained": True},
            {"issueId": manual.issue_id, "sourceType": "manual_confirm", "sourceId": manual.issue_id,
             "questionText": "部分匹配原文本", "retained": True},
            {"issueId": "manual-add-edit", "sourceType": "manual_add", "sourceId": "manual-add-edit",
             "questionText": "自定义原文本", "retained": True},
        ]
        reviewed = update_final_new_questions(CLIENT, START, END, initial, store=self.store)
        audit_before = [
            {key: item[key] for key in ("issueId", "sourceType", "sourceId", "category", "sourceStandardQuestion")}
            for item in reviewed.data["unknownIssues"]["candidateReviews"]
        ]
        confirm_unknown_issue(CLIENT, START, END, store=self.store)
        reopen_unknown_issue_for_edit(CLIENT, START, END, store=self.store)
        edited = update_final_new_questions(
            CLIENT, START, END,
            [{**item, "questionText": f"修改后-{index}"} for index, item in enumerate(initial, start=1)],
            store=self.store,
        )
        reviews = edited.data["unknownIssues"]["candidateReviews"]
        audit_after = [
            {key: item[key] for key in ("issueId", "sourceType", "sourceId", "category", "sourceStandardQuestion")}
            for item in reviews
        ]
        self.assertEqual(audit_after, audit_before)
        self.assertEqual([item["questionText"] for item in reviews], ["修改后-1", "修改后-2", "修改后-3"])

    def test_draft_result_cannot_be_reopened_again(self) -> None:
        self._save()
        with self.assertRaisesRegex(ReportCycleIntegrityError, "只有已确认"):
            reopen_unknown_issue_for_edit(CLIENT, START, END, store=self.store)

    def test_reanalysis_clears_old_human_result_and_confirmation(self) -> None:
        self._save()
        self._review()
        confirm_unknown_issue(CLIENT, START, END, store=self.store)
        replaced = self._save()
        self.assertEqual(replaced.status, "draft")
        self.assertIsNone(replaced.metadata["confirmedAt"])
        self.assertIsNone(replaced.data["unknownIssues"]["candidateReviews"])
        self.assertIsNone(replaced.data["unknownIssues"]["finalNewQuestions"])

    def test_saving_unknown_issue_does_not_change_cleaned_data(self) -> None:
        directory = self.store.cycle_directory(CLIENT, START, END)
        before_data = (directory / "cleaned-data.json").read_bytes()
        before_metadata = (directory / "metadata.json").read_bytes()
        self._save()
        self.assertEqual((directory / "cleaned-data.json").read_bytes(), before_data)
        self.assertEqual((directory / "metadata.json").read_bytes(), before_metadata)

    def test_saving_unknown_issue_does_not_change_hot_intent(self) -> None:
        hot_payload = {
            "schemaVersion": "1.0.0",
            "client": CLIENT,
            "reportPeriod": {
                "startDate": START.isoformat(),
                "endDate": END.isoformat(),
                "displayText": "2026.8.17—2026.8.23",
            },
            "hotIntents": {
                "totalValidIntentCount": 0,
                "totalHitCount": 0,
                "allIntents": [],
                "top20": [],
                "top3": [],
                "longTail": {"startRank": 21, "intentCount": 0, "hitCount": 0, "share": 0, "items": []},
            },
        }
        self.store.save_hot_intent_draft(CLIENT, START, END, hot_payload)
        directory = self.store.cycle_directory(CLIENT, START, END)
        before_data = (directory / "hot-intent.json").read_bytes()
        before_metadata = (directory / "hot-intent-metadata.json").read_bytes()
        self._save()
        self.assertEqual((directory / "hot-intent.json").read_bytes(), before_data)
        self.assertEqual((directory / "hot-intent-metadata.json").read_bytes(), before_metadata)

    def test_missing_or_wrong_cycle_cannot_receive_result(self) -> None:
        for client, start, end in (
            ("不存在医院", START, END),
            (CLIENT, date(2026, 8, 18), date(2026, 8, 24)),
        ):
            with self.subTest(client=client, start=start):
                with self.assertRaises(ReportCycleNotFoundError):
                    save_unknown_issue_draft(
                        self.analysis,
                        client=client,
                        start_date=start,
                        end_date=end,
                        store=self.store,
                    )

    def test_unconfirmed_cleaned_cycle_cannot_receive_unknown_issue(self) -> None:
        cleaned = dict(self.store.load_cycle(CLIENT, START, END).cleaned_data)
        other_start, other_end = date(2026, 8, 24), date(2026, 8, 30)
        cleaned["reportPeriod"] = {
            "startDate": other_start.isoformat(),
            "endDate": other_end.isoformat(),
            "displayText": "2026.8.24—2026.8.30",
        }
        self.store.save_draft(cleaned, source_files=[])
        with self.assertRaises(ReportCycleNotConfirmedError):
            save_unknown_issue_draft(
                self.analysis,
                client=CLIENT,
                start_date=other_start,
                end_date=other_end,
                store=self.store,
            )

    def test_review_must_cover_exactly_the_saved_candidates(self) -> None:
        self._save()
        with self.assertRaises(ReportCycleIntegrityError):
            update_final_new_questions(
                CLIENT,
                START,
                END,
                [{"issueId": "not-saved", "questionText": "错误", "retained": True}],
                store=self.store,
            )
        with self.assertRaises(ReportCycleIntegrityError):
            update_final_new_questions(CLIENT, START, END, [], store=self.store)

    def test_module_statuses_include_all_three_modules(self) -> None:
        self.assertEqual(
            self.store.module_statuses(CLIENT, START, END),
            {
                "cleanedData": "confirmed",
                "hotIntent": "missing",
                "unknownIssue": "missing",
            },
        )
        self._save()
        self.assertEqual(
            self.store.module_statuses(CLIENT, START, END)["unknownIssue"], "draft"
        )
        self._review()
        confirm_unknown_issue(CLIENT, START, END, store=self.store)
        self.assertEqual(
            self.store.module_statuses(CLIENT, START, END)["unknownIssue"], "confirmed"
        )


if __name__ == "__main__":
    unittest.main()
