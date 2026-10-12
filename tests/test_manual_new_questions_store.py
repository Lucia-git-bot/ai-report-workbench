from __future__ import annotations

import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from app.services.manual_new_questions_store import (
    MANUAL_QUESTIONS_FILENAME,
    ManualNewQuestionsStore,
    ManualQuestionError,
    confirmed_report_entries,
    is_confirmed,
    is_manual_confirmation,
    merge_manual_into_final_new_questions,
    merge_with_ai_new_questions,
    report_entries,
    resolve_unknown_issue_status,
    split_pasted_questions,
)
from app.services.report_cycle_store import ReportCycleStore


PERIOD = (date(2026, 9, 21), date(2026, 9, 27))
OTHER_PERIOD = (date(2026, 9, 14), date(2026, 9, 20))
CLIENT = "同仁医院"


class _TempStore(ManualNewQuestionsStore):
    """Skips the cycle existence check so tests never touch real report data."""

    def _require_cycle(self, client, start_date, end_date) -> None:  # noqa: D102
        return None


class ManualStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.store = _TempStore(ReportCycleStore(self.root))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_add_read_update_delete_and_refresh_persistence(self) -> None:
        result = self.store.add(
            CLIENT, *PERIOD, ["问题一", "问题二", "问题三"]
        )
        self.assertEqual(len(result["added"]), 3)
        self.assertEqual(result["duplicates"], [])

        # a fresh store instance reads the same file -> refresh keeps the data
        fresh = _TempStore(ReportCycleStore(self.root))
        items = fresh.items(CLIENT, *PERIOD)
        self.assertEqual([item["questionText"] for item in items], ["问题一", "问题二", "问题三"])
        self.assertTrue(all(item["source"] == "manual" for item in items))

        target = items[1]
        self.store.update(CLIENT, *PERIOD, target["itemId"], "问题二（改）")
        items = self.store.items(CLIENT, *PERIOD)
        self.assertEqual(items[1]["questionText"], "问题二（改）")

        self.store.delete(CLIENT, *PERIOD, items[0]["itemId"])
        items = self.store.items(CLIENT, *PERIOD)
        self.assertEqual([item["questionText"] for item in items], ["问题二（改）", "问题三"])

    def test_duplicate_questions_are_skipped_in_the_same_period(self) -> None:
        self.store.add(CLIENT, *PERIOD, ["重复问题"])
        second = self.store.add(CLIENT, *PERIOD, ["重复问题", " 重复问题 ", "新问题"])
        self.assertEqual([item["questionText"] for item in second["added"]], ["新问题"])
        self.assertEqual(len(second["duplicates"]), 2)
        self.assertEqual(len(self.store.items(CLIENT, *PERIOD)), 2)

    def test_periods_are_isolated(self) -> None:
        self.store.add(CLIENT, *PERIOD, ["本期问题"])
        self.store.add(CLIENT, *OTHER_PERIOD, ["上期问题"])
        self.assertEqual(
            [item["questionText"] for item in self.store.items(CLIENT, *PERIOD)],
            ["本期问题"],
        )
        self.assertEqual(
            [item["questionText"] for item in self.store.items(CLIENT, *OTHER_PERIOD)],
            ["上期问题"],
        )

    def test_update_rejects_empty_or_duplicate_text(self) -> None:
        result = self.store.add(CLIENT, *PERIOD, ["甲", "乙"])
        first, second = result["added"]
        with self.assertRaises(ManualQuestionError):
            self.store.update(CLIENT, *PERIOD, first["itemId"], "   ")
        with self.assertRaises(ManualQuestionError):
            self.store.update(CLIENT, *PERIOD, first["itemId"], "乙")
        with self.assertRaises(ManualQuestionError):
            self.store.delete(CLIENT, *PERIOD, "manual-missing")

    def test_file_name_and_payload_shape(self) -> None:
        self.store.add(CLIENT, *PERIOD, ["问题"])
        path = self.store.path_for(CLIENT, *PERIOD)
        self.assertEqual(path.name, MANUAL_QUESTIONS_FILENAME)
        self.assertTrue(path.is_file())
        payload = self.store.load(CLIENT, *PERIOD)
        self.assertEqual(payload["client"], CLIENT)
        self.assertEqual(payload["reportPeriod"]["startDate"], "2026-09-21")
        self.assertNotIn("finalNewQuestions", payload)

    def test_report_entries_match_final_new_questions_shape(self) -> None:
        self.store.add(CLIENT, *PERIOD, ["手动问题一", "手动问题二"])
        entries = report_entries(CLIENT, *PERIOD, store=self.store)
        self.assertEqual(len(entries), 2)
        for entry in entries:
            self.assertEqual(
                sorted(entry.keys()),
                [
                    "category",
                    "issueId",
                    "questionText",
                    "retained",
                    "sourceId",
                    "sourceStandardQuestion",
                    "sourceType",
                ],
            )
            self.assertEqual(entry["sourceType"], "manual_add")
            self.assertTrue(entry["retained"])

    def test_merge_keeps_ai_first_and_de_duplicates(self) -> None:
        ai_entries = [
            {"issueId": "issue-1", "questionText": "AI新增问题", "retained": True},
        ]
        manual_entries = [
            {"issueId": "manual-1", "questionText": "手动问题", "retained": True},
            {"issueId": "manual-2", "questionText": "AI新增问题", "retained": True},
        ]
        merged = merge_with_ai_new_questions(ai_entries, manual_entries)
        self.assertEqual([entry["issueId"] for entry in merged], ["issue-1", "manual-1"])

    def test_split_pasted_questions_trims_and_skips_blank_or_comment_lines(self) -> None:
        text = "问题一\n\n 问题二 \n# 注释行\n问题三\n   "
        self.assertEqual(split_pasted_questions(text), ["问题一", "问题二", "问题三"])
        self.assertEqual(split_pasted_questions(["甲", "", "乙"]), ["甲", "乙"])

    def test_merge_helper_reads_period_from_artifact_metadata(self) -> None:
        self.store.add(CLIENT, *PERIOD, ["手动问题一", "AI新增问题"])

        class _Record:
            metadata = {
                "client": CLIENT,
                "reportPeriod": {"startDate": "2026-09-21", "endDate": "2026-09-27"},
            }
            data: dict = {}

        ai_entries = [
            {"issueId": "issue-1", "questionText": "AI新增问题", "retained": True},
        ]
        merged = merge_manual_into_final_new_questions(
            _Record(), ai_entries, store=self.store
        )
        self.assertEqual(
            [entry["questionText"] for entry in merged],
            ["AI新增问题", "手动问题一"],
        )

    def test_merge_helper_degrades_gracefully_without_period(self) -> None:
        self.store.add(CLIENT, *PERIOD, ["手动问题一"])

        class _NoPeriodRecord:
            metadata: dict = {}
            data: dict = {}

        ai_entries = [
            {"issueId": "issue-1", "questionText": "AI新增问题", "retained": True},
        ]
        merged = merge_manual_into_final_new_questions(
            _NoPeriodRecord(), ai_entries, store=self.store
        )
        self.assertEqual([entry["questionText"] for entry in merged], ["AI新增问题"])

    def test_merge_helper_allows_manual_only_cycle(self) -> None:
        self.store.add(CLIENT, *PERIOD, ["仅手动问题"])

        class _Record:
            metadata = {
                "client": CLIENT,
                "reportPeriod": {"startDate": "2026-09-21", "endDate": "2026-09-27"},
            }
            data: dict = {}

        merged = merge_manual_into_final_new_questions(_Record(), None, store=self.store)
        self.assertEqual([entry["questionText"] for entry in merged], ["仅手动问题"])
        self.assertTrue(merged[0]["retained"])


    def test_save_is_a_confirmation_and_edits_invalidate_it(self) -> None:
        result = self.store.add(CLIENT, *PERIOD, ["甲", "乙"])
        payload = self.store.load(CLIENT, *PERIOD)
        self.assertTrue(is_confirmed(payload))
        self.assertEqual(payload["confirmedAt"], result["added"][0]["createdAt"])

        items = self.store.items(CLIENT, *PERIOD)
        self.store.update(CLIENT, *PERIOD, items[0]["itemId"], "甲（改）")
        self.assertFalse(is_confirmed(self.store.load(CLIENT, *PERIOD)))
        self.assertEqual(confirmed_report_entries(CLIENT, *PERIOD, store=self.store), [])

        reconfirmed = self.store.confirm(CLIENT, *PERIOD)
        self.assertTrue(is_confirmed(reconfirmed))
        self.assertEqual(len(confirmed_report_entries(CLIENT, *PERIOD, store=self.store)), 2)

        self.store.delete(CLIENT, *PERIOD, items[1]["itemId"])
        self.assertFalse(is_confirmed(self.store.load(CLIENT, *PERIOD)))

    def test_confirm_without_items_is_rejected(self) -> None:
        with self.assertRaises(ManualQuestionError):
            self.store.confirm(CLIENT, *PERIOD)

    def test_confirmed_report_entries_match_saved_items(self) -> None:
        self.store.add(CLIENT, *PERIOD, ["手动甲", "手动乙"])
        entries = confirmed_report_entries(CLIENT, *PERIOD, store=self.store)
        self.assertEqual([entry["questionText"] for entry in entries], ["手动甲", "手动乙"])
        self.assertTrue(all(entry["retained"] for entry in entries))


    def test_unknown_issue_status_prefers_ai_then_manual_confirmation(self) -> None:
        self.store.add(CLIENT, *PERIOD, ["手动问题"])
        confirmed_payload = self.store.load(CLIENT, *PERIOD)
        self.assertTrue(is_confirmed(confirmed_payload))

        # AI 已确认：原样
        self.assertEqual(
            resolve_unknown_issue_status("confirmed", confirmed_payload), "confirmed"
        )
        self.assertFalse(is_manual_confirmation("confirmed", confirmed_payload))

        # AI 未确认（draft / missing）+ 手动已确认 → 视为已确认，且标记为手动
        for ai_status in ("draft", "missing"):
            self.assertEqual(
                resolve_unknown_issue_status(ai_status, confirmed_payload), "confirmed"
            )
            self.assertTrue(is_manual_confirmation(ai_status, confirmed_payload))

        # AI 未确认且手动也未确认 → 保持原状态
        items = self.store.items(CLIENT, *PERIOD)
        self.store.update(CLIENT, *PERIOD, items[0]["itemId"], "手动问题（改）")
        unconfirmed = self.store.load(CLIENT, *PERIOD)
        self.assertFalse(is_confirmed(unconfirmed))
        self.assertEqual(resolve_unknown_issue_status("draft", unconfirmed), "draft")
        self.assertFalse(is_manual_confirmation("draft", unconfirmed))
        self.assertEqual(resolve_unknown_issue_status("missing", None), "missing")


if __name__ == "__main__":
    unittest.main()
