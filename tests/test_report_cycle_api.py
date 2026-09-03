from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import date
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException, UploadFile

from app.api.report_cycle import (
    ConfirmCycleRequest,
    clean_cycle,
    confirm_cycle,
    initialize_history,
)
from app.services.report_cycle_cleaner import initialize_history_cycle
from app.services.report_cycle_store import ReportCycleStore
from tests.test_ai_read_data_builder import (
    _create_ai_statistics,
    _create_call_detail,
    _create_platform,
)
from tests.test_report_cycle_cleaner import _previous_report_data


class ReportCycleApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = ReportCycleStore(self.root / "cycles")
        initialize_history_cycle(_previous_report_data(), store=self.store)
        self.call = self.root / "call.xlsx"
        self.platform = self.root / "platform.xlsx"
        self.ai = self.root / "ai.xlsx"
        _create_call_detail(self.call, date(2026, 8, 24))
        _create_platform(self.platform, date(2026, 8, 24))
        _create_ai_statistics(self.ai, date(2026, 8, 24))
        self.patch = patch("app.api.report_cycle.cycle_store", self.store)
        self.patch.start()

    def tearDown(self) -> None:
        self.patch.stop()
        self.temp.cleanup()

    def _uploads(self):
        return (
            UploadFile(filename="call.xlsx", file=BytesIO(self.call.read_bytes())),
            UploadFile(filename="platform.xlsx", file=BytesIO(self.platform.read_bytes())),
            UploadFile(filename="ai.xlsx", file=BytesIO(self.ai.read_bytes())),
        )

    def _clean(self, **kwargs):
        call, platform, ai = self._uploads()
        kwargs.setdefault("monthly_ai_month", None)
        kwargs.setdefault("monthly_ai_resolution_rate", None)
        return asyncio.run(clean_cycle(call, platform, ai, **kwargs))

    def _confirm(self, start: str = "2026-08-24", end: str = "2026-08-30"):
        return asyncio.run(confirm_cycle(ConfirmCycleRequest(
            client="测试医院", start_date=date.fromisoformat(start), end_date=date.fromisoformat(end)
        )))

    def test_three_current_files_create_reviewable_draft(self) -> None:
        payload = self._clean()
        self.assertEqual(payload["status"], "draft")
        self.assertEqual(payload["client"], "测试医院")
        self.assertEqual(payload["report_period"]["startDate"], "2026-08-24")
        self.assertEqual(payload["business_data"]["callOverview"]["summary"]["totalInboundCalls"], 35)
        self.assertNotIn("rollingState", payload)

    def test_missing_source_file_returns_clear_input_error(self) -> None:
        call, platform, _ = self._uploads()
        with self.assertRaises(HTTPException) as caught:
            asyncio.run(clean_cycle(call, platform, None, None, None))
        self.assertEqual(caught.exception.status_code, 400)
        self.assertIn("请上传本期AI统计详情", caught.exception.detail["message"])

    def test_draft_can_be_confirmed_only_for_its_exact_period(self) -> None:
        self._clean()
        with self.assertRaises(HTTPException) as wrong:
            self._confirm("2026-08-25")
        self.assertEqual(wrong.exception.status_code, 404)
        confirmed = self._confirm()
        self.assertEqual(confirmed["status"], "confirmed")
        self.assertIsNotNone(confirmed["confirmed_at"])
        with self.assertRaises(HTTPException) as repeated:
            self._confirm()
        self.assertEqual(repeated.exception.status_code, 409)

    def test_reanalysis_of_confirmed_cycle_returns_to_draft(self) -> None:
        self._clean()
        self._confirm()
        response = self._clean()
        self.assertEqual(response["status"], "draft")
        self.assertIsNone(response["confirmed_at"])

    def test_optional_monthly_update_is_forwarded_to_existing_cleaner_rule(self) -> None:
        unchanged = self._clean()
        old_trend = unchanged["business_data"]["aiAutoResolution"]["monthlyTrend"]
        updated = self._clean(monthly_ai_month="2026-08", monthly_ai_resolution_rate="75.3%")
        new_trend = updated["business_data"]["aiAutoResolution"]["monthlyTrend"]
        self.assertEqual(len(old_trend), 16)
        self.assertEqual(len(new_trend), 16)
        self.assertEqual(new_trend[-1], {"month": "2026-08", "rate": 0.753})

    def test_half_monthly_update_is_rejected(self) -> None:
        with self.assertRaises(HTTPException) as caught:
            self._clean(monthly_ai_month="2026-08")
        self.assertEqual(caught.exception.status_code, 400)
        self.assertIn("请同时填写月份和月度AI解决率", caught.exception.detail["message"])

    def test_structured_html_initializes_confirmed_history(self) -> None:
        path = Path(__file__).resolve().parents[1] / "app" / "templates" / "weekly_report_template.html"
        upload = UploadFile(filename="上一期周报.html", file=BytesIO(path.read_bytes()))
        payload = asyncio.run(initialize_history(upload))
        self.assertEqual(payload["status"], "confirmed")
        self.assertEqual(payload["client"], "同仁医院")
        self.assertEqual(payload["start_date"], "2026-08-17")
        self.assertEqual(payload["end_date"], "2026-08-23")
        self.assertFalse(payload["rolling_state_complete"])

    def test_canonical_json_initializes_confirmed_history(self) -> None:
        path = Path(__file__).resolve().parents[1] / "docs" / "report-data.json"
        upload = UploadFile(filename="report-data.json", file=BytesIO(path.read_bytes()))
        payload = asyncio.run(initialize_history(upload))
        self.assertEqual(payload["status"], "confirmed")
        stored = self.store.load_cycle(
            "同仁医院", date(2026, 8, 17), date(2026, 8, 23), require_confirmed=True
        )
        self.assertEqual(stored.status, "confirmed")

    def test_invalid_history_files_return_clear_errors(self) -> None:
        invalid_html = UploadFile(filename="bad.html", file=BytesIO(b"<html>no data</html>"))
        with self.assertRaises(HTTPException) as html_error:
            asyncio.run(initialize_history(invalid_html))
        self.assertEqual(html_error.exception.status_code, 400)
        self.assertIn("结构化report-data JSON区域", html_error.exception.detail["message"])

        invalid_json = UploadFile(filename="bad.json", file=BytesIO(b"not-json"))
        with self.assertRaises(HTTPException) as json_error:
            asyncio.run(initialize_history(invalid_json))
        self.assertEqual(json_error.exception.status_code, 400)
        self.assertIn("report-data.json无法读取", json_error.exception.detail["message"])

        unsupported = UploadFile(filename="old.xlsx", file=BytesIO(b"xlsx"))
        with self.assertRaises(HTTPException) as type_error:
            asyncio.run(initialize_history(unsupported))
        self.assertEqual(type_error.exception.status_code, 400)
        self.assertIn("仅支持", type_error.exception.detail["message"])


if __name__ == "__main__":
    unittest.main()
