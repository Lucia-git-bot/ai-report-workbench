from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.services.report_cycle_weekly_report import CycleWeeklyReportError
from app.services.report_cycle_weekly_report import generate_weekly_report_from_cycle as real_generate
from tests import test_report_cycle_weekly_report as cycle_report_fixtures
from tests.test_weekly_report_api import request


class WeeklyReportCycleApiTests(unittest.TestCase):
    def _payload(self) -> bytes:
        return json.dumps({
            "client": "同仁医院",
            "start_date": "2026-08-24",
            "end_date": "2026-08-30",
        }, ensure_ascii=False).encode("utf-8")

    def test_generate_from_cycle_needs_no_uploaded_workbooks_and_keeps_result_actions(self) -> None:
        def fake_generate(client, start, end, output_path, **kwargs):
            Path(output_path).write_text("<html>周期周报</html>", encoding="utf-8")
            report_data_path = Path(kwargs["output_report_data"])
            report_data_path.write_text("{}", encoding="utf-8")
            return SimpleNamespace(
                report_data={"basicInfo": {"reportPeriod": {
                    "startDate": start.isoformat(), "endDate": end.isoformat(),
                    "displayText": "2026.8.24—2026.8.30",
                }}},
                report_data_path=report_data_path,
                html_result=SimpleNamespace(checks=(1, 2)),
            )

        with patch("app.api.weekly_report.generate_weekly_report_from_cycle", side_effect=fake_generate):
            status_code, _, body = request(
                "POST", "/api/v1/weekly-report/generate-from-cycle",
                body=self._payload(), content_type="application/json; charset=utf-8",
            )
        self.assertEqual(status_code, 200)
        payload = json.loads(body)
        self.assertEqual(payload["source_mode"], "confirmed-cycle")
        self.assertEqual(payload["client"], "同仁医院")
        self.assertEqual(request("GET", payload["open_url"])[0], 200)
        self.assertEqual(request("GET", payload["download_url"])[0], 200)

    def test_report_cycle_list_returns_real_module_states_newest_first(self) -> None:
        record = SimpleNamespace(cleaned_data={
            "client": "同仁医院",
            "reportPeriod": {
                "startDate": "2026-08-24",
                "endDate": "2026-08-30",
                "displayText": "2026.08.24—2026.08.30",
            },
        })
        with (
            patch("app.api.weekly_report.cycle_store.list_cycles", return_value=[record]) as list_cycles,
            patch("app.api.weekly_report.cycle_store.module_statuses", return_value={
                "cleanedData": "confirmed",
                "hotIntent": "draft",
                "unknownIssue": "missing",
            }),
        ):
            status_code, _, body = request("GET", "/api/v1/weekly-report/report-cycles")
        self.assertEqual(status_code, 200)
        list_cycles.assert_called_once_with(require_confirmed=False)
        cycle = json.loads(body)["cycles"][0]
        self.assertEqual(cycle["client"], "同仁医院")
        self.assertEqual(cycle["cleaned_data_status"], "confirmed")
        self.assertEqual(cycle["hot_intent_status"], "draft")
        self.assertEqual(cycle["unknown_issue_status"], "missing")
        self.assertFalse(cycle["ready"])

    def test_report_cycle_list_marks_all_confirmed_cycle_ready(self) -> None:
        record = SimpleNamespace(cleaned_data={
            "client": "同仁医院",
            "reportPeriod": {
                "startDate": "2026-08-24", "endDate": "2026-08-30",
                "displayText": "2026.08.24—2026.08.30",
            },
        })
        with (
            patch("app.api.weekly_report.cycle_store.list_cycles", return_value=[record]),
            patch("app.api.weekly_report.cycle_store.module_statuses", return_value={
                "cleanedData": "confirmed", "hotIntent": "confirmed", "unknownIssue": "confirmed",
            }),
        ):
            status_code, _, body = request("GET", "/api/v1/weekly-report/report-cycles")
        self.assertEqual(status_code, 200)
        self.assertTrue(json.loads(body)["cycles"][0]["ready"])

    def test_confirmed_historical_cycle_generates_opens_and_downloads_real_html(self) -> None:
        fixture = cycle_report_fixtures.ReportCycleWeeklyReportTests(
            methodName="test_three_confirmed_modules_build_canonical_report_data"
        )
        fixture.setUp()
        try:
            fixture._ready()
            captured = {}

            def generate_with_isolated_store(client, start, end, output_path, **kwargs):
                result = real_generate(
                    client, start, end, output_path, store=fixture.store, **kwargs
                )
                captured["report_data"] = result.report_data
                return result

            payload = json.dumps({
                "client": fixture.client,
                "start_date": fixture.start.isoformat(),
                "end_date": fixture.end.isoformat(),
            }, ensure_ascii=False).encode("utf-8")
            with (
                patch("app.api.weekly_report.cycle_store", fixture.store),
                patch("app.api.weekly_report.generate_weekly_report_from_cycle", side_effect=generate_with_isolated_store),
            ):
                list_status, _, list_body = request("GET", "/api/v1/weekly-report/report-cycles")
                status_code, _, body = request(
                    "POST", "/api/v1/weekly-report/generate-from-cycle",
                    body=payload, content_type="application/json; charset=utf-8",
                )
            self.assertEqual(list_status, 200)
            self.assertTrue(json.loads(list_body)["cycles"][0]["ready"])
            self.assertEqual(status_code, 200)
            response = json.loads(body)
            self.assertEqual(request("GET", response["open_url"])[0], 200)
            self.assertEqual(request("GET", response["download_url"])[0], 200)
            actual = captured["report_data"]
            for field in (
                "callOverview", "answerWithin20Seconds", "aiAutoResolution",
                "hotIntents", "newQuestions", "knowledgeBase",
            ):
                self.assertEqual(actual[field], fixture.expected[field])
        finally:
            fixture.tearDown()

    def test_module_readiness_error_is_returned_verbatim(self) -> None:
        with patch(
            "app.api.weekly_report.generate_weekly_report_from_cycle",
            side_effect=CycleWeeklyReportError("当前周期未知问题仍待人工审核。"),
        ):
            status_code, _, body = request(
                "POST", "/api/v1/weekly-report/generate-from-cycle",
                body=self._payload(), content_type="application/json; charset=utf-8",
            )
        self.assertEqual(status_code, 409)
        self.assertEqual(
            json.loads(body)["detail"]["message"], "当前周期未知问题仍待人工审核。"
        )


if __name__ == "__main__":
    unittest.main()
