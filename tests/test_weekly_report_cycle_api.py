from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.services.report_cycle_weekly_report import CycleWeeklyReportError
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
        self.assertEqual(request("GET", payload["open_url"])[0], 200)
        self.assertEqual(request("GET", payload["download_url"])[0], 200)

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
