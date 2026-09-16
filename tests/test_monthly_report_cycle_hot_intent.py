from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.services.monthly_report_cycle_store import MonthlyReportCycleStore
from app.services.report_cycle_store import ReportCycleNotFoundError
from tests.test_hot_intent_api import multipart_body, request
from tests.test_scenic_hot_intent_adapter import create_intent_workbook


class MonthlyReportCycleHotIntentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = MonthlyReportCycleStore(self.root / "monthly-cycles")
        self.current = self.root / "current.xlsx"
        self.previous = self.root / "previous.xlsx"
        create_intent_workbook(
            self.current,
            [["有效场景", f"崆峒意图{index:02d}", 100 - index] for index in range(1, 26)],
        )
        create_intent_workbook(
            self.previous,
            [["有效场景", f"崆峒意图{index:02d}", 90 - index] for index in range(1, 26)],
        )
        self.store_patch = patch("app.api.hot_intent.monthly_cycle_store", self.store)
        self.store_patch.start()

    def tearDown(self) -> None:
        self.store_patch.stop()
        self.temp.cleanup()

    def _analyze(self, customer_id: str = "kongtong", period_key: str = "2026-08"):
        body, content_type = multipart_body(
            {
                "customer_id": customer_id,
                "report_type": "monthly",
                "period_key": period_key,
            },
            {
                "current_file": ("current.xlsx", self.current.read_bytes()),
                "previous_file": ("previous.xlsx", self.previous.read_bytes()),
            },
        )
        return request(
            "POST", "/api/v1/hot-intent/analyze", body=body, content_type=content_type
        )

    def _confirm(self, customer_id: str = "kongtong", period_key: str = "2026-08"):
        body = json.dumps(
            {
                "customer_id": customer_id,
                "report_type": "monthly",
                "period_key": period_key,
            }
        ).encode("utf-8")
        return request(
            "POST", "/api/v1/hot-intent/confirm", body=body,
            content_type="application/json",
        )

    def _get(self, customer_id: str = "kongtong", period_key: str = "2026-08"):
        return request("GET", f"/api/v1/hot-intent/monthly-cycle/{customer_id}/{period_key}")

    def test_kongtong_analysis_is_saved_as_monthly_draft(self) -> None:
        status_code, _, body = self._analyze()
        self.assertEqual(status_code, 200, body.decode("utf-8"))
        payload = json.loads(body)
        self.assertEqual(payload["cycle_binding"]["status"], "draft")
        self.assertEqual(payload["cycle_binding"]["period_key"], "2026-08")
        stored = self.store.load_hot_intent("kongtong", "2026-08", require_confirmed=False)
        self.assertEqual(stored.data["reportType"], "monthly")
        self.assertEqual(stored.data["reportPeriod"]["startDate"], "2026-08-01")
        self.assertEqual(stored.data["reportPeriod"]["endDate"], "2026-08-31")
        self.assertEqual(stored.data["hotIntents"]["displayMode"], "full_list")
        self.assertEqual(len(stored.data["hotIntents"]["allIntents"]), 25)

    def test_confirmed_month_can_be_reloaded_with_full_list(self) -> None:
        self._analyze()
        confirm_status, _, confirm_body = self._confirm()
        self.assertEqual(confirm_status, 200, confirm_body.decode("utf-8"))
        self.assertEqual(json.loads(confirm_body)["cycle_binding"]["status"], "confirmed")
        get_status, _, get_body = self._get()
        restored = json.loads(get_body)
        self.assertEqual(get_status, 200)
        self.assertEqual(restored["status"], "confirmed")
        self.assertEqual(len(restored["top_twenty"]), 25)

    def test_months_are_isolated_and_missing_month_does_not_read_august(self) -> None:
        self._analyze(period_key="2026-08")
        status_code, _, body = self._get(period_key="2026-09")
        self.assertEqual(status_code, 200)
        self.assertEqual(json.loads(body)["status"], "missing")
        with self.assertRaises(ReportCycleNotFoundError):
            self.store.load_hot_intent("kongtong", "2026-09", require_confirmed=False)

    def test_customer_identity_isolated_and_legacy_alias_uses_canonical_directory(self) -> None:
        self._analyze(customer_id="kongtong-scenic-area")
        alias_record = self.store.load_hot_intent(
            "kongtong-scenic-area", "2026-08", require_confirmed=False
        )
        self.assertEqual(alias_record.data["customerId"], "kongtong")
        with self.assertRaises(ReportCycleNotFoundError):
            self.store.load_hot_intent("lingshan", "2026-08", require_confirmed=False)

    def test_reanalysis_returns_confirmed_month_to_draft(self) -> None:
        self._analyze()
        self._confirm()
        status_code, _, body = self._analyze()
        self.assertEqual(status_code, 200)
        self.assertEqual(json.loads(body)["cycle_binding"]["status"], "draft")
        self.assertIsNone(json.loads(body)["cycle_binding"]["confirmed_at"])

    def test_ordinary_scenic_monthly_flow_remains_unbound(self) -> None:
        status_code, _, body = self._analyze(customer_id="lingshan")
        self.assertEqual(status_code, 200)
        self.assertNotIn("cycle_binding", json.loads(body))
        with self.assertRaises(ReportCycleNotFoundError):
            self.store.load_hot_intent("lingshan", "2026-08", require_confirmed=False)


class MonthlyReportCycleFrontendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        project_root = Path(__file__).resolve().parents[1]
        cls.script = (project_root / "app" / "static" / "app.js").read_text("utf-8")

    def test_kongtong_month_selection_reloads_the_bound_cycle(self) -> None:
        self.assertIn('workspaceState.customerId === "kongtong"', self.script)
        self.assertIn(
            "/api/v1/hot-intent/monthly-cycle/${encodeURIComponent(workspaceState.customerId)}/${state.periodKey}",
            self.script,
        )
        period_handler = self.script[self.script.index('hotIntentPeriodKey.addEventListener("change"'):]
        self.assertIn("loadSelectedMonthlyHotIntentResult()", period_handler)

    def test_monthly_confirmation_only_submits_cycle_identity(self) -> None:
        start = self.script.index("async function confirmHotIntentResult()")
        end = self.script.index("\nfunction openRequirements", start)
        confirmation = self.script[start:end]
        self.assertIn("customer_id: workspaceState.customerId", confirmation)
        self.assertIn("report_type: workspaceState.reportType", confirmation)
        self.assertIn("period_key: state.periodKey", confirmation)
        self.assertNotIn("top_twenty", confirmation)


if __name__ == "__main__":
    unittest.main()
