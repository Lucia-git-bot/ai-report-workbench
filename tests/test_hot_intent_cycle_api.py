from __future__ import annotations

import copy
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from app.services.report_cycle_cleaner import initialize_history_cycle
from app.services.report_cycle_store import ReportCycleStore
from tests.test_hot_intent_api import create_workbook, multipart_body, request


PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPORT_DATA = PROJECT_ROOT / "docs" / "report-data.json"
CLIENT = "同仁医院"
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class HotIntentCycleApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = ReportCycleStore(self.root / "cycles")
        historical = initialize_history_cycle(REPORT_DATA, store=self.store)
        self.template_cleaned = copy.deepcopy(historical.cleaned_data)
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
        self.patch = patch("app.api.hot_intent.cycle_store", self.store)
        self.patch.start()

    def tearDown(self) -> None:
        self.patch.stop()
        self.temp.cleanup()

    def _create_cycle(self, start: date, end: date, *, confirmed: bool = True) -> None:
        cleaned = copy.deepcopy(self.template_cleaned)
        cleaned["reportPeriod"] = {
            "startDate": start.isoformat(),
            "endDate": end.isoformat(),
            "displayText": f"{start.year}.{start.month}.{start.day}—{end.year}.{end.month}.{end.day}",
        }
        self.store.save_draft(cleaned, source_files=[])
        if confirmed:
            self.store.confirm(CLIENT, start, end)

    def _analyze(self, start: date, end: date, *, current: Path | None = None):
        body, content_type = multipart_body(
            {
                "client": CLIENT,
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
            },
            {
                "current_file": ("current.xlsx", (current or self.current).read_bytes()),
                "previous_file": ("previous.xlsx", self.previous.read_bytes()),
            },
        )
        return request(
            "POST", "/api/v1/hot-intent/analyze", body=body, content_type=content_type
        )

    def _cycle_result(self, start: date, end: date):
        return request(
            "GET",
            f"/api/v1/hot-intent/cycle/{CLIENT}/{start.isoformat()}/{end.isoformat()}",
        )

    def _confirm(self, start: date, end: date):
        payload = json.dumps({
            "client": CLIENT,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
        }, ensure_ascii=False).encode("utf-8")
        return request(
            "POST",
            "/api/v1/hot-intent/confirm",
            body=payload,
            content_type="application/json; charset=utf-8",
        )

    def test_cycle_list_only_returns_confirmed_cleaned_cycles_newest_first(self) -> None:
        self._create_cycle(date(2026, 8, 24), date(2026, 8, 30), confirmed=True)
        self._create_cycle(date(2026, 8, 31), date(2026, 9, 6), confirmed=False)
        status_code, _, body = request("GET", "/api/v1/hot-intent/report-cycles")
        self.assertEqual(status_code, 200)
        cycles = json.loads(body)["cycles"]
        self.assertEqual(
            [(item["start_date"], item["cleaned_data_status"]) for item in cycles],
            [("2026-08-24", "confirmed"), ("2026-08-17", "confirmed")],
        )

    def test_newly_confirmed_cleaned_cycle_is_immediately_listed(self) -> None:
        start, end = date(2026, 8, 31), date(2026, 9, 6)
        self._create_cycle(start, end, confirmed=False)
        _, _, draft_body = request("GET", "/api/v1/hot-intent/report-cycles")
        self.assertNotIn(start.isoformat(), [item["start_date"] for item in json.loads(draft_body)["cycles"]])

        self.store.confirm(CLIENT, start, end)
        status_code, _, confirmed_body = request("GET", "/api/v1/hot-intent/report-cycles")
        cycles = json.loads(confirmed_body)["cycles"]
        self.assertEqual(status_code, 200)
        self.assertEqual(cycles[0]["start_date"], start.isoformat())
        self.assertEqual(cycles[0]["end_date"], end.isoformat())
        self.assertEqual(cycles[0]["cleaned_data_status"], "confirmed")

    def test_bound_analysis_saves_complete_result_as_draft(self) -> None:
        start, end = date(2026, 8, 17), date(2026, 8, 23)
        status_code, _, body = self._analyze(start, end)
        self.assertEqual(status_code, 200, body.decode("utf-8"))
        payload = json.loads(body)
        self.assertEqual(payload["cycle_binding"]["status"], "draft")
        stored = self.store.load_hot_intent(CLIENT, start, end, require_confirmed=False)
        self.assertEqual(len(stored.data["hotIntents"]["allIntents"]), 25)
        self.assertEqual(len(payload["top_twenty"]), 20)

    def test_confirmed_result_can_be_reloaded_without_downloading_excel(self) -> None:
        start, end = date(2026, 8, 17), date(2026, 8, 23)
        self._analyze(start, end)
        confirm_status, _, confirm_body = self._confirm(start, end)
        self.assertEqual(confirm_status, 200, confirm_body.decode("utf-8"))
        self.assertEqual(json.loads(confirm_body)["cycle_binding"]["status"], "confirmed")
        get_status, _, get_body = self._cycle_result(start, end)
        self.assertEqual(get_status, 200)
        self.assertEqual(json.loads(get_body)["status"], "confirmed")

    def test_reanalysis_of_confirmed_cycle_returns_to_draft(self) -> None:
        start, end = date(2026, 8, 17), date(2026, 8, 23)
        self._analyze(start, end)
        self._confirm(start, end)
        status_code, _, body = self._analyze(start, end)
        self.assertEqual(status_code, 200)
        self.assertEqual(json.loads(body)["cycle_binding"]["status"], "draft")
        self.assertIsNone(json.loads(body)["cycle_binding"]["confirmed_at"])

    def test_different_cycles_keep_independent_results(self) -> None:
        first_start, first_end = date(2026, 8, 17), date(2026, 8, 23)
        second_start, second_end = date(2026, 8, 24), date(2026, 8, 30)
        self._create_cycle(second_start, second_end)
        second_current = self.root / "second.xlsx"
        create_workbook(second_current, rows=[["有效场景", "第二周期意图", 20]])
        self._analyze(first_start, first_end)
        self._analyze(second_start, second_end, current=second_current)
        _, _, first_body = self._cycle_result(first_start, first_end)
        _, _, second_body = self._cycle_result(second_start, second_end)
        self.assertEqual(json.loads(first_body)["top_twenty"][0]["intent_name"], "意图01")
        self.assertEqual(json.loads(second_body)["top_twenty"][0]["intent_name"], "第二周期意图")

    def test_nonexistent_cycle_cannot_receive_analysis(self) -> None:
        status_code, _, body = self._analyze(date(2026, 9, 7), date(2026, 9, 13))
        self.assertEqual(status_code, 404)
        self.assertIn("未找到指定的报告周期", json.loads(body)["detail"]["message"])

    def test_unconfirmed_cleaned_cycle_cannot_analyze_or_confirm_hot_intent(self) -> None:
        start, end = date(2026, 8, 24), date(2026, 8, 30)
        self._create_cycle(start, end, confirmed=False)
        status_code, _, body = self._analyze(start, end)
        self.assertEqual(status_code, 409)
        self.assertIn("请先完成并确认本周期的数据清洗", json.loads(body)["detail"]["message"])
        confirm_status, _, confirm_body = self._confirm(start, end)
        self.assertEqual(confirm_status, 409)
        self.assertIn("请先完成并确认本周期的数据清洗", json.loads(confirm_body)["detail"]["message"])


if __name__ == "__main__":
    unittest.main()
