from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

from app.services.hot_intent_processor import analyze_hot_intents
from app.services.report_cycle_cleaner import initialize_history_cycle
from app.services.report_cycle_hot_intent import (
    HotIntentCycleBindingError,
    confirm_hot_intent,
    load_hot_intent,
    save_hot_intent_draft,
)
from app.services.report_cycle_store import (
    HOT_INTENT_DATA_FILENAME,
    ReportCycleNotConfirmedError,
    ReportCycleNotFoundError,
    ReportCycleStore,
)
from tests.test_hot_intent_processor import create_workbook


PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPORT_DATA = PROJECT_ROOT / "docs" / "report-data.json"
CLIENT = "同仁医院"
START = date(2026, 8, 17)
END = date(2026, 8, 23)


class ReportCycleHotIntentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = ReportCycleStore(self.root / "cycles")
        initialize_history_cycle(REPORT_DATA, store=self.store)
        self.current = self.root / "current.xlsx"
        self.previous = self.root / "previous.xlsx"
        create_workbook(
            self.current,
            rows=[["有效场景", f"意图{index:02d}", 101 - index] for index in range(1, 26)],
        )
        create_workbook(
            self.previous,
            rows=[["有效场景", f"意图{index:02d}", 100 - index] for index in range(1, 26)],
        )
        self.analysis = analyze_hot_intents(
            self.current, self.previous, "2026.8.17—2026.8.23"
        )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _save(self):
        return save_hot_intent_draft(
            self.analysis,
            client=CLIENT,
            start_date=START,
            end_date=END,
            store=self.store,
            current_source=self.current,
            previous_source=self.previous,
        )

    def test_result_is_saved_in_existing_cycle_as_draft_with_full_list(self) -> None:
        result = self._save()
        self.assertEqual(result.status, "draft")
        hot = result.data["hotIntents"]
        self.assertEqual(hot["totalValidIntentCount"], 25)
        self.assertEqual(len(hot["allIntents"]), 25)
        self.assertEqual(len(hot["top20"]), 20)
        self.assertEqual(len(hot["top3"]), 3)
        self.assertEqual(len(hot["longTail"]["items"]), 5)
        self.assertEqual(hot["allIntents"][0]["previousRank"], 1)
        path = self.store.cycle_directory(CLIENT, START, END) / HOT_INTENT_DATA_FILENAME
        self.assertTrue(path.is_file())

    def test_draft_can_be_confirmed_and_reloaded(self) -> None:
        self._save()
        with self.assertRaises(ReportCycleNotConfirmedError):
            load_hot_intent(CLIENT, START, END, store=self.store)
        confirmed = confirm_hot_intent(CLIENT, START, END, store=self.store)
        reloaded = load_hot_intent(CLIENT, START, END, store=self.store)
        self.assertEqual(confirmed.status, "confirmed")
        self.assertEqual(reloaded.data, confirmed.data)
        self.assertIsNotNone(confirmed.metadata["confirmedAt"])

    def test_reanalysis_of_confirmed_result_returns_to_draft(self) -> None:
        self._save()
        confirm_hot_intent(CLIENT, START, END, store=self.store)
        replaced = self._save()
        self.assertEqual(replaced.status, "draft")
        self.assertIsNone(replaced.metadata["confirmedAt"])

    def test_saving_hot_intent_does_not_change_cleaned_data(self) -> None:
        cycle_dir = self.store.cycle_directory(CLIENT, START, END)
        cleaned_path = cycle_dir / "cleaned-data.json"
        metadata_path = cycle_dir / "metadata.json"
        before_cleaned = cleaned_path.read_bytes()
        before_metadata = metadata_path.read_bytes()
        self._save()
        self.assertEqual(cleaned_path.read_bytes(), before_cleaned)
        self.assertEqual(metadata_path.read_bytes(), before_metadata)

    def test_missing_cycle_is_rejected(self) -> None:
        with self.assertRaises(ReportCycleNotFoundError):
            save_hot_intent_draft(
                self.analysis,
                client="不存在医院",
                start_date=START,
                end_date=END,
                store=self.store,
            )

    def test_wrong_client_or_period_cannot_receive_result(self) -> None:
        with self.assertRaises(ReportCycleNotFoundError):
            save_hot_intent_draft(
                self.analysis,
                client=CLIENT,
                start_date=date(2026, 8, 18),
                end_date=date(2026, 8, 24),
                store=self.store,
            )
        mismatched = analyze_hot_intents(
            self.current, self.previous, "2026.8.18—2026.8.24"
        )
        with self.assertRaises(HotIntentCycleBindingError):
            save_hot_intent_draft(
                mismatched,
                client=CLIENT,
                start_date=START,
                end_date=END,
                store=self.store,
            )

    def test_module_statuses_report_cleaned_and_hot_intent_independently(self) -> None:
        self.assertEqual(
            self.store.module_statuses(CLIENT, START, END),
            {
                "cleanedData": "confirmed",
                "hotIntent": "missing",
                "unknownIssue": "missing",
            },
        )
        self._save()
        self.assertEqual(self.store.module_statuses(CLIENT, START, END)["hotIntent"], "draft")
        confirm_hot_intent(CLIENT, START, END, store=self.store)
        self.assertEqual(
            self.store.module_statuses(CLIENT, START, END),
            {
                "cleanedData": "confirmed",
                "hotIntent": "confirmed",
                "unknownIssue": "missing",
            },
        )


if __name__ == "__main__":
    unittest.main()
