from __future__ import annotations

import json
import tempfile
import unittest
from calendar import monthrange
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook

from app.services.kongtong_monthly_data_cleaner import clean_kongtong_monthly_data
from app.services.monthly_report_cycle_store import MonthlyReportCycleStore
from app.services.report_cycle_store import ReportCycleNotFoundError
from tests.test_hot_intent_api import multipart_body, request
from tests.test_scenic_hot_intent_adapter import create_intent_workbook


def _save_rows(path: Path, sheet_name: str, rows: list[list[object]]) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = sheet_name
    for row in rows:
        sheet.append(row)
    workbook.save(path)
    workbook.close()


def build_cleaning_sources(root: Path, period_key: str) -> tuple[Path, Path, Path, Path]:
    """Build the four Kongtong cleaning workbooks for one calendar month."""

    year, month = (int(part) for part in period_key.split("-"))
    days = monthrange(year, month)[1]
    inbound = root / f"inbound-{period_key}.xlsx"
    outbound = root / f"outbound-{period_key}.xlsx"
    ai = root / f"ai-{period_key}.xlsx"
    im = root / f"im-{period_key}.xlsx"

    inbound_rows: list[list[object]] = [["时间", "呼入总量", "接通总量", "30秒内接通"]]
    outbound_rows: list[list[object]] = [["时间", "外呼总量", "外呼成功数", "外呼失败数"]]
    ai_rows: list[list[object]] = [["时间", "AI接入会话总数", "全自动解决会话数"]]
    for day in range(1, days + 1):
        current = datetime(year, month, day).date().isoformat()
        inbound_rows.append([current, 10, 4, 2])
        outbound_rows.append([current, 5, 3, 2])
        ai_rows.append([current, 8, 6])
    _save_rows(inbound, "呼入统计报表", inbound_rows)
    _save_rows(outbound, "呼出统计报表", outbound_rows)
    _save_rows(ai, "统计详情", ai_rows)
    _save_rows(
        im,
        "会话详单报表",
        [
            ["会话标识", "会话类型", "会话创建时间", "备注"],
            ["r1", "机器人", datetime(year, month, 1, 9, 0), "a"],
            ["r2", "机器人", f"{year:04d}-{month:02d}-01 10:00:00", "b"],
            ["h1", "人工", datetime(year, month, 1, 11, 0), "c"],
            ["h2", "人工", datetime(year, month, 2, 12, 0), "d"],
        ],
    )
    return inbound, outbound, ai, im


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

    def confirm_cleaning(self, period_key: str = "2026-08") -> None:
        sources = build_cleaning_sources(self.root, period_key)
        payload = clean_kongtong_monthly_data(*sources, period_key=period_key)
        self.store.save_data_cleaning_draft("kongtong", period_key, payload)
        self.store.confirm_data_cleaning("kongtong", period_key)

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

    def _analyze_files(self, current: Path, previous: Path, *, path: str = "/api/v1/hot-intent/analyze",
                       customer_id: str = "kongtong", period_key: str = "2026-08"):
        body, content_type = multipart_body(
            {
                "customer_id": customer_id,
                "report_type": "monthly",
                "period_key": period_key,
            },
            {
                "current_file": (current.name, current.read_bytes()),
                "previous_file": (previous.name, previous.read_bytes()),
            },
        )
        return request("POST", path, body=body, content_type=content_type)

    def _preview(self, customer_id: str = "kongtong", period_key: str = "2026-08"):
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
            "POST", "/api/v1/hot-intent/preview", body=body, content_type=content_type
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
        self.confirm_cleaning()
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
        self.confirm_cleaning()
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
        self.confirm_cleaning()
        self._analyze(period_key="2026-08")
        status_code, _, body = self._get(period_key="2026-09")
        self.assertEqual(status_code, 200)
        self.assertEqual(json.loads(body)["status"], "missing")
        with self.assertRaises(ReportCycleNotFoundError):
            self.store.load_hot_intent("kongtong", "2026-09", require_confirmed=False)

    def test_customer_identity_isolated_and_legacy_alias_uses_canonical_directory(self) -> None:
        self.confirm_cleaning()
        self._analyze(customer_id="kongtong-scenic-area")
        alias_record = self.store.load_hot_intent(
            "kongtong-scenic-area", "2026-08", require_confirmed=False
        )
        self.assertEqual(alias_record.data["customerId"], "kongtong")
        with self.assertRaises(ReportCycleNotFoundError):
            self.store.load_hot_intent("lingshan", "2026-08", require_confirmed=False)

    def test_analysis_requires_confirmed_monthly_cleaning(self) -> None:
        status_code, _, body = self._analyze()
        detail = json.loads(body)["detail"]

        self.assertEqual(status_code, 409)
        self.assertEqual(detail["code"], "CLEANED_DATA_NOT_CONFIRMED")
        with self.assertRaises(ReportCycleNotFoundError):
            self.store.load_hot_intent("kongtong", "2026-08", require_confirmed=False)

    def test_cleaning_draft_is_not_enough_for_formal_analysis(self) -> None:
        sources = build_cleaning_sources(self.root, "2026-08")
        payload = clean_kongtong_monthly_data(*sources, period_key="2026-08")
        self.store.save_data_cleaning_draft("kongtong", "2026-08", payload)

        status_code, _, body = self._analyze()

        self.assertEqual(status_code, 409)
        self.assertEqual(json.loads(body)["detail"]["code"], "CLEANED_DATA_NOT_CONFIRMED")

    def test_formal_analysis_cannot_overwrite_confirmed_month(self) -> None:
        self.confirm_cleaning()
        self._analyze()
        self._confirm()
        cycle_directory = self.store.cycle_directory("kongtong", "2026-08")
        data_path = cycle_directory / "hot-intent.json"
        metadata_path = cycle_directory / "hot-intent-metadata.json"
        before_data = data_path.read_bytes()
        before_metadata = metadata_path.read_bytes()

        status_code, _, body = self._analyze()

        self.assertEqual(status_code, 409)
        self.assertEqual(json.loads(body)["detail"]["code"], "HOT_INTENT_ALREADY_CONFIRMED")
        self.assertEqual(data_path.read_bytes(), before_data)
        self.assertEqual(metadata_path.read_bytes(), before_metadata)

    def test_confirmed_month_can_run_isolated_preview_without_artifact_writes(self) -> None:
        self.confirm_cleaning()
        self._analyze()
        self._confirm()
        cycle_directory = self.store.cycle_directory("kongtong", "2026-08")
        data_path = cycle_directory / "hot-intent.json"
        metadata_path = cycle_directory / "hot-intent-metadata.json"
        before_data = data_path.read_bytes()
        before_metadata = metadata_path.read_bytes()

        status_code, _, body = self._preview()
        response = json.loads(body)

        self.assertEqual(status_code, 200, body.decode("utf-8"))
        self.assertEqual(response["status"], "preview")
        self.assertTrue(response["preview"])
        self.assertFalse(response["persisted"])
        self.assertEqual(response["official_artifact"]["status"], "confirmed")
        self.assertEqual(len(response["top_twenty"]), 25)
        self.assertEqual(data_path.read_bytes(), before_data)
        self.assertEqual(metadata_path.read_bytes(), before_metadata)
        self.assertEqual(
            self.store.load_hot_intent("kongtong", "2026-08").status, "confirmed"
        )

    def test_preview_uses_new_files_without_touching_official_result(self) -> None:
        self.confirm_cleaning()
        self._analyze()
        self._confirm()
        cycle_directory = self.store.cycle_directory("kongtong", "2026-08")
        data_path = cycle_directory / "hot-intent.json"
        metadata_path = cycle_directory / "hot-intent-metadata.json"
        before_data = data_path.read_bytes()
        before_metadata = metadata_path.read_bytes()

        alternate_current = self.root / "alternate-current.xlsx"
        create_intent_workbook(
            alternate_current,
            [["有效场景", f"测试意图{index:02d}", 500 - index] for index in range(1, 26)],
        )
        status_code, _, body = self._analyze_files(
            alternate_current, self.previous, path="/api/v1/hot-intent/preview"
        )
        response = json.loads(body)

        self.assertEqual(status_code, 200, body.decode("utf-8"))
        self.assertEqual(response["status"], "preview")
        self.assertEqual(response["top_twenty"][0]["intent_name"], "测试意图01")
        self.assertEqual(data_path.read_bytes(), before_data)
        self.assertEqual(metadata_path.read_bytes(), before_metadata)
        official = json.loads(self._get()[2])
        self.assertEqual(official["top_twenty"][0]["intent_name"], "崆峒意图01")

    def test_preview_is_rejected_until_month_is_confirmed(self) -> None:
        self.confirm_cleaning()
        self._analyze()

        status_code, _, body = self._preview()

        self.assertEqual(status_code, 409)
        self.assertEqual(
            json.loads(body)["detail"]["code"], "HOT_INTENT_PREVIEW_REQUIRES_CONFIRMED"
        )

    def test_preview_requires_confirmed_cleaning(self) -> None:
        status_code, _, body = self._preview()

        self.assertEqual(status_code, 409)
        self.assertEqual(json.loads(body)["detail"]["code"], "CLEANED_DATA_NOT_CONFIRMED")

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
        cls.page = (project_root / "app" / "static" / "index.html").read_text("utf-8")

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

    def test_confirmed_month_is_read_only_and_offers_isolated_retest(self) -> None:
        self.assertIn('id="hot-intent-confirmed-readonly"', self.page)
        self.assertIn('id="hot-intent-retest-button"', self.page)
        self.assertIn("该月份热门意图已有正式结果，当前为只读状态", self.page)
        self.assertIn("function hotIntentUploadBlocked()", self.script)
        self.assertIn('"/api/v1/hot-intent/preview"', self.script)
        self.assertIn("测试分析完成；正式热门意图结果未修改。", self.script)

    def test_preview_can_return_to_unchanged_official_result(self) -> None:
        self.assertIn('id="hot-intent-exit-preview-button"', self.page)
        self.assertIn("officialPayload", self.script)
        self.assertIn("function exitHotIntentPreviewMode()", self.script)
        self.assertIn("renderHotIntentReview(official.cycle_binding)", self.script)

    def test_blocked_drop_resets_the_matching_dropzone_input(self) -> None:
        start = self.script.index("function setFile(kind, file)")
        end = self.script.index("\nfunction ", start + 1)
        blocked_branch = self.script[start:end]
        self.assertIn("[data-dropzone=\"${kind}\"] input", blocked_branch)
        self.assertNotIn('document.querySelector([data-dropzone=""]);', blocked_branch)


if __name__ == "__main__":
    unittest.main()
