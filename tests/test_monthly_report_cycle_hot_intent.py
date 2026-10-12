from __future__ import annotations

import hashlib
import json
import shutil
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
        return self._analyze_files(
            self.current, self.previous, customer_id=customer_id, period_key=period_key
        )

    def _analyze_files(self, current: Path, previous: Path, *, path: str = "/api/v1/hot-intent/analyze",
                       customer_id: str = "kongtong", period_key: str = "2026-08",
                       month_asserted: str | None = "true",
                       asserted_period_key: str | None = None,
                       reused_file_acknowledged: str | None = None):
        fields = {
            "customer_id": customer_id,
            "report_type": "monthly",
            "period_key": period_key,
        }
        if month_asserted is not None:
            # 默认携带月份人工确认；传 None 可模拟“未传确认信息”。
            fields["month_asserted"] = month_asserted
            fields["asserted_period_key"] = (
                period_key if asserted_period_key is None else asserted_period_key
            )
        if reused_file_acknowledged is not None:
            fields["reused_file_acknowledged"] = reused_file_acknowledged
        body, content_type = multipart_body(
            fields,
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

    # ---- 来源指纹与跨月份防错（任务02-2 第一阶段）----

    def _same_content_other_name(self) -> Path:
        twin = self.root / "另一名称-内容相同.xlsx"
        shutil.copy2(self.current, twin)
        return twin

    def _artifact_bytes(self, period_key: str = "2026-08") -> dict[str, bytes]:
        directory = self.store.cycle_directory("kongtong", period_key)
        return {
            "data": (directory / "hot-intent.json").read_bytes(),
            "metadata": (directory / "hot-intent-metadata.json").read_bytes(),
        }

    def _post_preview(self, current: Path, previous: Path, *, period_key: str = "2026-08"):
        body, content_type = multipart_body(
            {"customer_id": "kongtong", "report_type": "monthly", "period_key": period_key},
            {
                "current_file": (current.name, current.read_bytes()),
                "previous_file": (previous.name, previous.read_bytes()),
            },
        )
        return request(
            "POST", "/api/v1/hot-intent/preview", body=body, content_type=content_type
        )

    def test_identical_files_are_rejected_even_with_different_names(self) -> None:
        self.confirm_cleaning()
        twin = self._same_content_other_name()

        status_code, _, body = self._analyze_files(self.current, twin)
        detail = json.loads(body)["detail"]

        self.assertEqual(status_code, 400, body.decode("utf-8"))
        self.assertEqual(detail["code"], "SAME_SOURCE_FILE")
        self.assertIn("同一份文件", detail["message"])
        self.assertEqual(detail["current_source"]["name"], self.current.name)
        self.assertEqual(detail["previous_source"]["name"], twin.name)
        prefix = detail["current_source"]["sha256_prefix"]
        self.assertEqual(len(prefix), 12)
        self.assertEqual(prefix, detail["previous_source"]["sha256_prefix"])
        self.assertEqual(prefix, hashlib.sha256(self.current.read_bytes()).hexdigest()[:12])
        # 不运行分析引擎、不创建草稿、不写入任何工件
        with self.assertRaises(ReportCycleNotFoundError):
            self.store.load_hot_intent("kongtong", "2026-08", require_confirmed=False)
        directory = self.store.cycle_directory("kongtong", "2026-08")
        self.assertFalse((directory / "hot-intent.json").exists())
        self.assertFalse((directory / "hot-intent-metadata.json").exists())

    def test_metadata_records_source_provenance_and_checks(self) -> None:
        self.confirm_cleaning()
        status_code, _, body = self._analyze_files(self.current, self.previous)
        self.assertEqual(status_code, 200, body.decode("utf-8"))
        metadata = self.store.load_hot_intent(
            "kongtong", "2026-08", require_confirmed=False
        ).metadata

        sources = {item["roleKey"]: item for item in metadata["sourceFiles"]}
        self.assertEqual(set(sources), {"current", "previous"})
        for role_key, path in (("current", self.current), ("previous", self.previous)):
            item = sources[role_key]
            self.assertEqual(item["fileName"], f"{role_key}.xlsx")   # 原有字段保持不变
            self.assertEqual(item["sizeBytes"], path.stat().st_size)
            self.assertEqual(item["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertEqual(item["originalName"], path.name)        # 新增：真实原始文件名
            self.assertRegex(item["uploadedAt"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        checks = metadata["sourceChecks"]
        self.assertEqual(checks["currentSha256"], sources["current"]["sha256"])
        self.assertEqual(checks["previousSha256"], sources["previous"]["sha256"])
        self.assertIs(checks["sameFile"], False)
        self.assertRegex(checks["checkedAt"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

    def test_identical_files_never_reach_the_analysis_engine(self) -> None:
        self.confirm_cleaning()
        twin = self._same_content_other_name()

        with patch(
            "app.api.hot_intent.analyze_scenic_and_export",
            side_effect=AssertionError("同源文件不得进入分析引擎"),
        ):
            status_code, _, body = self._analyze_files(self.current, twin)

        self.assertEqual(status_code, 400, body.decode("utf-8"))
        self.assertEqual(json.loads(body)["detail"]["code"], "SAME_SOURCE_FILE")

    def test_uploaded_local_paths_are_never_persisted(self) -> None:
        self.confirm_cleaning()
        body, content_type = multipart_body(
            {
                "customer_id": "kongtong",
                "report_type": "monthly",
                "period_key": "2026-08",
                "month_asserted": "true",
                "asserted_period_key": "2026-08",
            },
            {
                "current_file": (r"C:\Users\someone\private\本月意图.xlsx", self.current.read_bytes()),
                "previous_file": (r"D:\客户数据\9月\上月意图.xlsx", self.previous.read_bytes()),
            },
        )
        status_code, _, raw = request(
            "POST", "/api/v1/hot-intent/analyze", body=body, content_type=content_type
        )
        self.assertEqual(status_code, 200, raw.decode("utf-8"))
        metadata = self.store.load_hot_intent(
            "kongtong", "2026-08", require_confirmed=False
        ).metadata
        names = {item["roleKey"]: item["originalName"] for item in metadata["sourceFiles"]}
        self.assertEqual(names["current"], "本月意图.xlsx")
        self.assertEqual(names["previous"], "上月意图.xlsx")
        serialized = json.dumps(metadata, ensure_ascii=False)
        self.assertNotIn("Users", serialized)
        self.assertNotIn("客户数据", serialized)

    def test_confirmed_month_stays_protected_and_artifacts_untouched(self) -> None:
        self.confirm_cleaning()
        self._analyze()
        self._confirm()
        before = self._artifact_bytes()

        status_code, _, body = self._analyze_files(self.current, self._same_content_other_name())

        self.assertEqual(status_code, 409, body.decode("utf-8"))
        self.assertEqual(json.loads(body)["detail"]["code"], "HOT_INTENT_ALREADY_CONFIRMED")
        self.assertEqual(self._artifact_bytes(), before)

    def test_preview_rejects_identical_files_without_touching_the_official_result(self) -> None:
        self.confirm_cleaning()
        self._analyze()
        self._confirm()
        before = self._artifact_bytes()

        status_code, _, body = self._post_preview(self.current, self._same_content_other_name())

        self.assertEqual(status_code, 400, body.decode("utf-8"))
        self.assertEqual(json.loads(body)["detail"]["code"], "SAME_SOURCE_FILE")
        self.assertEqual(self._artifact_bytes(), before)

    def test_historical_metadata_without_new_fields_remains_readable(self) -> None:
        self.confirm_cleaning()
        self._analyze()
        directory = self.store.cycle_directory("kongtong", "2026-08")
        metadata_path = directory / "hot-intent-metadata.json"
        metadata = json.loads(metadata_path.read_text("utf-8"))
        self.assertIn("sourceChecks", metadata)
        self.assertIn("monthAssertion", metadata)
        # 模拟历史工件：移除全部新增字段（不回填、不迁移）
        metadata.pop("sourceChecks")
        metadata.pop("monthAssertion")
        for item in metadata["sourceFiles"]:
            for key in ("roleKey", "originalName", "uploadedAt"):
                item.pop(key, None)
        metadata_path.write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        record = self.store.load_hot_intent("kongtong", "2026-08", require_confirmed=False)

        self.assertNotIn("sourceChecks", record.metadata)
        self.assertNotIn("monthAssertion", record.metadata)
        self.assertNotIn("roleKey", record.metadata["sourceFiles"][0])
        self.assertEqual(record.data["hotIntents"]["totalValidIntentCount"], 25)

    # ---- 月份人工确认（任务02-3）----

    def test_month_assertion_is_required_for_new_monthly_analysis(self) -> None:
        self.confirm_cleaning()

        status_code, _, body = self._analyze_files(
            self.current, self.previous, month_asserted=None
        )

        self.assertEqual(status_code, 400, body.decode("utf-8"))
        detail = json.loads(body)["detail"]
        self.assertEqual(detail["code"], "MONTH_ASSERTION_REQUIRED")
        self.assertEqual(detail["period_key"], "2026-08")
        # 未通过校验：不运行分析、不产生任何工件
        with self.assertRaises(ReportCycleNotFoundError):
            self.store.load_hot_intent("kongtong", "2026-08", require_confirmed=False)

    def test_month_assertion_false_is_rejected(self) -> None:
        self.confirm_cleaning()

        status_code, _, body = self._analyze_files(
            self.current, self.previous, month_asserted="false"
        )

        self.assertEqual(status_code, 400, body.decode("utf-8"))
        self.assertEqual(json.loads(body)["detail"]["code"], "MONTH_ASSERTION_REQUIRED")

    def test_month_assertion_with_another_period_is_rejected(self) -> None:
        self.confirm_cleaning()

        status_code, _, body = self._analyze_files(
            self.current, self.previous, asserted_period_key="2026-09"
        )

        self.assertEqual(status_code, 400, body.decode("utf-8"))
        detail = json.loads(body)["detail"]
        self.assertEqual(detail["code"], "MONTH_ASSERTION_REQUIRED")
        self.assertEqual(detail["asserted_period_key"], "2026-09")

    def test_month_assertion_is_recorded_in_metadata(self) -> None:
        self.confirm_cleaning()

        status_code, _, body = self._analyze_files(self.current, self.previous)
        self.assertEqual(status_code, 200, body.decode("utf-8"))

        metadata = self.store.load_hot_intent(
            "kongtong", "2026-08", require_confirmed=False
        ).metadata
        self.assertEqual(
            metadata["monthAssertion"]["declaredMonth"], "2026-08"
        )
        self.assertEqual(metadata["monthAssertion"]["source"], "operator_checkbox")
        self.assertRegex(
            metadata["monthAssertion"]["assertedAt"],
            r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$",
        )
        # 声明不等于系统验证：不出现任何“已验证实际月份”的字段
        self.assertNotIn("verified", json.dumps(metadata["monthAssertion"], ensure_ascii=False))

    def test_preview_keeps_working_without_month_assertion(self) -> None:
        self.confirm_cleaning()
        self._analyze()
        self._confirm()

        status_code, _, body = self._post_preview(self.current, self.previous)

        self.assertEqual(status_code, 200, body.decode("utf-8"))
        self.assertTrue(json.loads(body)["preview"])

    # ---- 跨月份重复文件检查（任务02-4）----

    ISO_RE = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"

    def _confirm_month(self, period_key: str, current: Path, previous: Path) -> None:
        self.confirm_cleaning(period_key)
        status, _, body = self._analyze_files(current, previous, period_key=period_key)
        self.assertEqual(status, 200, body.decode("utf-8"))
        confirm_status, _, confirm_body = self._confirm(period_key=period_key)
        self.assertEqual(confirm_status, 200, confirm_body.decode("utf-8"))

    def _strip_to_legacy_metadata(self, period_key: str, *, drop_sha256: bool = False,
                                  drop_role: bool = False) -> None:
        path = self.store.cycle_directory("kongtong", period_key) / "hot-intent-metadata.json"
        metadata = json.loads(path.read_text("utf-8"))
        for key in ("sourceChecks", "monthAssertion", "historicalSourceCheck"):
            metadata.pop(key, None)
        for item in metadata["sourceFiles"]:
            for key in ("roleKey", "originalName", "uploadedAt"):
                item.pop(key, None)
            if drop_sha256:
                item.pop("sha256", None)
            if drop_role:
                item.pop("role", None)
        path.write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    def test_historical_current_file_reuse_is_flagged(self) -> None:
        self._confirm_month("2026-07", self.current, self.previous)
        self.confirm_cleaning("2026-08")
        twin = self._same_content_other_name()

        status_code, _, body = self._analyze_files(twin, self.previous, period_key="2026-08")

        self.assertEqual(status_code, 409, body.decode("utf-8"))
        detail = json.loads(body)["detail"]
        self.assertEqual(detail["code"], "HISTORICAL_MONTH_REUSE_SUSPECTED")
        self.assertEqual(detail["matched_months"], ["2026-07"])
        self.assertIn("2026年7月", detail["message"])
        self.assertEqual(
            detail["matched_sha256_prefix"],
            hashlib.sha256(self.current.read_bytes()).hexdigest()[:12],
        )
        # 未二次确认：不生成草稿
        with self.assertRaises(ReportCycleNotFoundError):
            self.store.load_hot_intent("kongtong", "2026-08", require_confirmed=False)

    def test_historical_reuse_acknowledged_is_allowed_and_recorded(self) -> None:
        self._confirm_month("2026-07", self.current, self.previous)
        self.confirm_cleaning("2026-08")
        twin = self._same_content_other_name()

        status_code, _, body = self._analyze_files(
            twin, self.previous, period_key="2026-08", reused_file_acknowledged="true"
        )

        self.assertEqual(status_code, 200, body.decode("utf-8"))
        record = self.store.load_hot_intent("kongtong", "2026-08", require_confirmed=False)
        check = record.metadata["historicalSourceCheck"]
        self.assertEqual(check["matchedMonths"], ["2026-07"])
        self.assertEqual(check["source"], "operator_confirmation")
        self.assertRegex(check["acknowledgedAt"], self.ISO_RE)
        self.assertRegex(check["checkedAt"], self.ISO_RE)
        self.assertEqual(check["currentSha256"], hashlib.sha256(self.current.read_bytes()).hexdigest())
        self.assertEqual(check["matches"][0]["periodKey"], "2026-07")
        self.assertEqual(check["matches"][0]["sha256"], check["currentSha256"])
        # 报告月份保持用户所选，不被自动修改
        self.assertEqual(record.data["reportPeriod"]["periodKey"], "2026-08")

    def test_acknowledgement_cannot_bypass_same_period_same_file_block(self) -> None:
        self.confirm_cleaning()
        twin = self._same_content_other_name()

        status_code, _, body = self._analyze_files(
            self.current, twin, reused_file_acknowledged="true"
        )

        self.assertEqual(status_code, 400, body.decode("utf-8"))
        self.assertEqual(json.loads(body)["detail"]["code"], "SAME_SOURCE_FILE")

    def test_previous_file_equal_to_last_period_current_is_not_flagged(self) -> None:
        # 2026-07 已确认的本月文件 = self.previous
        self._confirm_month("2026-07", self.previous, self.current)
        self.confirm_cleaning("2026-08")

        # 2026-08 的上月文件（self.previous）等于上期本月文件 → 正常环比，不告警
        status_code, _, body = self._analyze_files(self.current, self.previous, period_key="2026-08")

        self.assertEqual(status_code, 200, body.decode("utf-8"))
        metadata = self.store.load_hot_intent(
            "kongtong", "2026-08", require_confirmed=False
        ).metadata
        self.assertEqual(metadata["historicalSourceCheck"]["matchedMonths"], [])
        self.assertNotIn("acknowledgedAt", metadata["historicalSourceCheck"])

    def test_no_historical_repeat_runs_without_extra_steps(self) -> None:
        self._confirm_month("2026-07", self.previous, self.current)
        self.confirm_cleaning("2026-08")

        status_code, _, body = self._analyze_files(self.current, self.previous, period_key="2026-08")

        self.assertEqual(status_code, 200, body.decode("utf-8"))
        metadata = self.store.load_hot_intent(
            "kongtong", "2026-08", require_confirmed=False
        ).metadata
        self.assertEqual(metadata["historicalSourceCheck"]["matchedMonths"], [])

    def test_legacy_metadata_without_rolekey_is_still_matched(self) -> None:
        self._confirm_month("2026-07", self.current, self.previous)
        self._strip_to_legacy_metadata("2026-07")   # 旧工件：只有 role/fileName/sha256
        self.confirm_cleaning("2026-08")
        twin = self._same_content_other_name()

        status_code, _, body = self._analyze_files(twin, self.previous, period_key="2026-08")

        self.assertEqual(status_code, 409, body.decode("utf-8"))
        self.assertEqual(
            json.loads(body)["detail"]["code"], "HISTORICAL_MONTH_REUSE_SUSPECTED"
        )

    def test_metadata_without_role_or_sha256_is_never_guessed(self) -> None:
        self._confirm_month("2026-07", self.current, self.previous)
        self._strip_to_legacy_metadata("2026-07", drop_sha256=True, drop_role=True)
        self.confirm_cleaning("2026-08")
        twin = self._same_content_other_name()

        status_code, _, body = self._analyze_files(twin, self.previous, period_key="2026-08")

        self.assertEqual(status_code, 200, body.decode("utf-8"))
        metadata = self.store.load_hot_intent(
            "kongtong", "2026-08", require_confirmed=False
        ).metadata
        self.assertEqual(metadata["historicalSourceCheck"]["matchedMonths"], [])

    def test_draft_and_other_customer_months_are_not_scanned(self) -> None:
        digest = hashlib.sha256(self.current.read_bytes()).hexdigest()
        # 草稿月份（未确认）不参与比对
        self.confirm_cleaning("2026-07")
        self._analyze_files(self.current, self.previous, period_key="2026-07")
        # 其他客户的已确认月份同样不参与比对
        other = self.store.cycle_directory("lingshan", "2026-06")
        other.mkdir(parents=True, exist_ok=True)
        (other / "hot-intent-metadata.json").write_text(
            json.dumps(
                {
                    "schemaVersion": "1.0.0",
                    "customerId": "lingshan",
                    "reportType": "monthly",
                    "periodKey": "2026-06",
                    "module": "hotIntent",
                    "status": "confirmed",
                    "createdAt": "2026-07-01T00:00:00Z",
                    "updatedAt": "2026-07-01T00:00:00Z",
                    "confirmedAt": "2026-07-01T00:00:00Z",
                    "sourceFiles": [
                        {"role": "本月热门意图源数据", "fileName": "current.xlsx",
                         "sizeBytes": 1, "sha256": digest}
                    ],
                    "dataSha256": digest,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        self.confirm_cleaning("2026-08")
        twin = self._same_content_other_name()

        status_code, _, body = self._analyze_files(twin, self.previous, period_key="2026-08")

        self.assertEqual(status_code, 200, body.decode("utf-8"))
        metadata = self.store.load_hot_intent(
            "kongtong", "2026-08", require_confirmed=False
        ).metadata
        self.assertEqual(metadata["historicalSourceCheck"]["matchedMonths"], [])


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


    def test_month_assertion_ui_is_present_and_gates_the_analysis(self) -> None:
        self.assertIn('id="hot-intent-month-assert"', self.page)
        self.assertIn('id="hot-intent-month-assert-block"', self.page)
        self.assertIn(
            "我已核对：本月上传文件属于所选报告月份，上月上传文件属于上一自然月。", self.page
        )
        self.assertIn(
            "系统无法自动识别当前Excel中的数据月份，请根据实际导出周期确认。", self.page
        )
        self.assertIn("function monthAssertionRequired()", self.script)
        self.assertIn("function monthAssertionSatisfied()", self.script)
        # 未勾选时按钮禁用，且提交前再次拦截
        self.assertIn("monthAssertionRequired() && !monthAssertionSatisfied()", self.script)
        self.assertIn('formData.append("month_asserted", "true")', self.script)
        self.assertIn('formData.append("asserted_period_key", state.periodKey)', self.script)
        # 重新测试不受月份确认约束
        self.assertIn("return isMonthlyCycleMode() && !state.isPreviewMode;", self.script)

    def test_month_assertion_resets_on_month_customer_and_file_change(self) -> None:
        self.assertIn("function resetMonthAssertion()", self.script)
        set_file = self.script[
            self.script.index("function setFile(kind, file)")
            : self.script.index("function clearFile(kind)")
        ]
        self.assertIn("resetMonthAssertion();", set_file)
        clear_file = self.script[
            self.script.index("function clearFile(kind)")
            : self.script.index("function setRequirement(")
        ]
        self.assertIn("resetMonthAssertion();", clear_file)
        period_handler = self.script[self.script.index('hotIntentPeriodKey.addEventListener("change"'):]
        self.assertIn("resetMonthAssertion();", period_handler[:400])
        context_switch = self.script[
            self.script.index("function configureHotIntentMode()")
            : self.script.index("function populateReportTypes(")
        ]
        self.assertIn("resetMonthAssertion();", context_switch)
        self.assertIn("syncMonthAssertionVisibility();", context_switch)


    def test_month_reuse_warning_and_second_confirmation_are_wired(self) -> None:
        self.assertIn('id="hot-intent-reuse-warning"', self.page)
        self.assertIn('id="hot-intent-reuse-continue"', self.page)
        self.assertIn("确认仍使用此文件继续分析", self.page)
        self.assertIn("文件内容一致只说明文件本身相同，不代表数据月份正确", self.page)
        self.assertIn("HISTORICAL_MONTH_REUSE_SUSPECTED", self.script)
        self.assertIn("async function monthReuseRisk(response)", self.script)
        self.assertIn("function showMonthReuseWarning(detail)", self.script)
        self.assertIn('formData.append("reused_file_acknowledged"', self.script)
        self.assertIn("state.reuseAcknowledged = true", self.script)
        self.assertIn("function resetReuseAcknowledgement()", self.script)

    def test_month_reuse_confirmation_is_cleared_on_any_change(self) -> None:
        reset = self.script[
            self.script.index("function resetMonthAssertion()")
            : self.script.index("function syncMonthAssertionVisibility()")
        ]
        self.assertIn("resetReuseAcknowledgement();", reset)


if __name__ == "__main__":
    unittest.main()
