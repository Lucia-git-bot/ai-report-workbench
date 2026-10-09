from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook

from app.services.kongtong_monthly_data_cleaner import clean_kongtong_monthly_data
from app.services.monthly_report_cycle_store import MonthlyReportCycleStore
from tests.test_hot_intent_api import multipart_body, request
from tests.test_kongtong_monthly_data_cleaner import _build_sources


class MonthlyDataCleaningApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.sources = _build_sources(self.root)
        self.store = MonthlyReportCycleStore(self.root / "monthly-cycles")
        self.store_patch = patch(
            "app.api.monthly_data_cleaning.monthly_data_cleaning_store", self.store
        )
        self.store_patch.start()

    def tearDown(self) -> None:
        self.store_patch.stop()
        self.directory.cleanup()

    def post_clean(
        self,
        *,
        customer_id: str = "kongtong",
        report_type: str = "monthly",
        period_key: str = "2026-01",
    ):
        body, content_type = multipart_body(
            {
                "customer_id": customer_id,
                "report_type": report_type,
                "period_key": period_key,
            },
            {
                "inbound_file": ("inbound.xlsx", self.sources[0].read_bytes()),
                "outbound_file": ("outbound.xlsx", self.sources[1].read_bytes()),
                "ai_file": ("ai.xlsx", self.sources[2].read_bytes()),
                "im_file": ("im.xlsx", self.sources[3].read_bytes()),
            },
        )
        return request(
            "POST",
            "/api/v1/monthly-data-cleaning/clean",
            body=body,
            content_type=content_type,
        )

    def confirm(self, *, period_key: str = "2026-01"):
        body = json.dumps(
            {
                "customer_id": "kongtong",
                "report_type": "monthly",
                "period_key": period_key,
            }
        ).encode("utf-8")
        return request(
            "POST",
            "/api/v1/monthly-data-cleaning/confirm",
            body=body,
            content_type="application/json",
        )

    def post_preview(self, *, period_key: str = "2026-01"):
        body, content_type = multipart_body(
            {
                "customer_id": "kongtong",
                "report_type": "monthly",
                "period_key": period_key,
            },
            {
                "inbound_file": ("inbound.xlsx", self.sources[0].read_bytes()),
                "outbound_file": ("outbound.xlsx", self.sources[1].read_bytes()),
                "ai_file": ("ai.xlsx", self.sources[2].read_bytes()),
                "im_file": ("im.xlsx", self.sources[3].read_bytes()),
            },
        )
        return request(
            "POST",
            "/api/v1/monthly-data-cleaning/preview",
            body=body,
            content_type=content_type,
        )

    def get(self, *, period_key: str = "2026-01"):
        return request(
            "GET", f"/api/v1/monthly-data-cleaning/kongtong/monthly/{period_key}"
        )

    def test_four_files_are_cleaned_saved_as_draft_and_match_service(self) -> None:
        expected = clean_kongtong_monthly_data(*self.sources, period_key="2026-01")

        status_code, _, body = self.post_clean()
        response = json.loads(body)

        self.assertEqual(status_code, 200, body.decode("utf-8"))
        self.assertEqual(response["status"], "draft")
        self.assertEqual(response["data"], expected["data"])
        self.assertEqual(response["validation"], expected["validation"])
        self.assertEqual(response["source_files"], expected["source_files"])
        stored = self.store.load_data_cleaning(
            "kongtong", "2026-01", require_confirmed=False
        )
        self.assertEqual(stored.data, expected)

    def test_draft_can_be_read_with_status_and_metadata(self) -> None:
        self.post_clean()

        status_code, _, body = self.get()
        response = json.loads(body)

        self.assertEqual(status_code, 200)
        self.assertEqual(response["status"], "draft")
        self.assertIsNone(response["confirmed_at"])
        self.assertTrue(response["created_at"])
        self.assertTrue(response["updated_at"])
        self.assertEqual(len(response["data_sha256"]), 64)

    def test_draft_can_be_confirmed(self) -> None:
        self.post_clean()

        status_code, _, body = self.confirm()
        response = json.loads(body)

        self.assertEqual(status_code, 200)
        self.assertEqual(response["status"], "confirmed")
        self.assertTrue(response["confirmed_at"])

    def test_confirmed_result_can_be_read(self) -> None:
        self.post_clean()
        self.confirm()

        status_code, _, body = self.get()
        response = json.loads(body)

        self.assertEqual(status_code, 200)
        self.assertEqual(response["status"], "confirmed")
        self.assertEqual(response["data"]["inbound"]["monthly"]["total_calls"], 310)

    def test_confirmed_result_cannot_be_confirmed_again(self) -> None:
        self.post_clean()
        self.confirm()

        status_code, _, body = self.confirm()
        detail = json.loads(body)["detail"]

        self.assertEqual(status_code, 409)
        self.assertEqual(detail["code"], "DATA_CLEANING_NOT_DRAFT")
        self.assertIn("不能重复确认", detail["message"])

    def test_confirmed_month_cannot_be_overwritten_by_upload(self) -> None:
        self.post_clean()
        self.confirm()

        status_code, _, body = self.post_clean()
        detail = json.loads(body)["detail"]

        self.assertEqual(status_code, 409)
        self.assertEqual(detail["code"], "DATA_CLEANING_ALREADY_CONFIRMED")
        self.assertEqual(
            detail["message"],
            "该月份数据清洗结果已确认，如需重新处理，需要先进入重新编辑流程。",
        )
        self.assertEqual(
            self.store.load_data_cleaning("kongtong", "2026-01").status,
            "confirmed",
        )

    def test_confirmed_month_can_run_isolated_preview_without_artifact_writes(self) -> None:
        self.post_clean()
        self.confirm()
        cycle_directory = self.store.cycle_directory("kongtong", "2026-01")
        data_path = cycle_directory / "data-cleaning.json"
        metadata_path = cycle_directory / "data-cleaning-metadata.json"
        before_data = data_path.read_bytes()
        before_metadata = metadata_path.read_bytes()

        status_code, _, body = self.post_preview()
        response = json.loads(body)

        self.assertEqual(status_code, 200, body.decode("utf-8"))
        self.assertEqual(response["status"], "preview")
        self.assertTrue(response["preview"])
        self.assertFalse(response["persisted"])
        self.assertEqual(response["official_artifact"]["status"], "confirmed")
        self.assertEqual(response["data"]["inbound"]["monthly"]["total_calls"], 310)
        self.assertEqual(data_path.read_bytes(), before_data)
        self.assertEqual(metadata_path.read_bytes(), before_metadata)

    def test_preview_is_rejected_until_month_is_confirmed(self) -> None:
        self.post_clean()

        status_code, _, body = self.post_preview()
        detail = json.loads(body)["detail"]

        self.assertEqual(status_code, 409)
        self.assertEqual(detail["code"], "DATA_CLEANING_PREVIEW_REQUIRES_CONFIRMED")

    def test_invalid_period_key_returns_structured_business_error(self) -> None:
        status_code, _, body = self.post_clean(period_key="2026-1")
        detail = json.loads(body)["detail"]

        self.assertEqual(status_code, 400)
        self.assertEqual(detail["code"], "INVALID_PERIOD_KEY")
        self.assertEqual(detail["source"], "period")

    def test_missing_source_field_returns_cleaner_error_details(self) -> None:
        workbook = load_workbook(self.sources[0])
        workbook["呼入统计报表"]["B1"] = "错误字段"
        workbook.save(self.sources[0])
        workbook.close()

        status_code, _, body = self.post_clean()
        detail = json.loads(body)["detail"]

        self.assertEqual(status_code, 400)
        self.assertEqual(detail["code"], "MISSING_REQUIRED_FIELDS")
        self.assertEqual(detail["source"], "inbound")
        self.assertEqual(detail["fields"], ["呼入总量"])
        self.assertEqual(detail["errors"][0]["code"], "MISSING_REQUIRED_FIELDS")

    def test_im_missing_date_warnings_are_returned_without_failure(self) -> None:
        status_code, _, body = self.post_clean()
        response = json.loads(body)

        self.assertEqual(status_code, 200)
        missing = [
            warning
            for warning in response["warnings"]
            if warning["code"] == "IM_SOURCE_DATE_MISSING"
        ]
        self.assertEqual(len(missing), 29)
        self.assertEqual(response["validation"]["status"], "valid")
        self.assertEqual(response["validation"]["errors"], [])

    def test_missing_result_returns_explicit_404(self) -> None:
        status_code, _, body = self.get()
        detail = json.loads(body)["detail"]

        self.assertEqual(status_code, 404)
        self.assertEqual(detail["code"], "DATA_CLEANING_NOT_FOUND")
        self.assertEqual(detail["period_key"], "2026-01")

    def test_confirming_missing_result_returns_explicit_404(self) -> None:
        status_code, _, body = self.confirm()
        detail = json.loads(body)["detail"]

        self.assertEqual(status_code, 404)
        self.assertEqual(detail["code"], "DATA_CLEANING_NOT_FOUND")

    def test_only_kongtong_monthly_workflow_is_supported(self) -> None:
        status_code, _, body = self.post_clean(customer_id="lingshan")
        detail = json.loads(body)["detail"]

        self.assertEqual(status_code, 400)
        self.assertEqual(detail["code"], "UNSUPPORTED_DATA_CLEANING_WORKFLOW")


if __name__ == "__main__":
    unittest.main()
