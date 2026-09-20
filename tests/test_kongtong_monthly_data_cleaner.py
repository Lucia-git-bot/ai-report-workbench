from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from openpyxl import Workbook, load_workbook

from app.services.kongtong_monthly_data_cleaner import (
    KongtongMonthlyDataValidationError,
    clean_kongtong_monthly_data,
)


PERIOD_START = date(2026, 1, 1)
PERIOD_DAYS = 31


def _save_rows(path: Path, sheet_name: str, rows: list[list[object]]) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = sheet_name
    for row in rows:
        sheet.append(row)
    workbook.save(path)
    workbook.close()


def _build_sources(root: Path) -> tuple[Path, Path, Path, Path]:
    inbound = root / "inbound.xlsx"
    outbound = root / "outbound.xlsx"
    ai = root / "ai.xlsx"
    im = root / "im.xlsx"

    inbound_rows: list[list[object]] = [["时间", "呼入总量", "接通总量", "30秒内接通"]]
    outbound_rows: list[list[object]] = [["时间", "外呼总量", "外呼成功数", "外呼失败数"]]
    ai_rows: list[list[object]] = [["时间", "AI接入会话总数", "全自动解决会话数"]]
    for offset in range(PERIOD_DAYS):
        current = PERIOD_START + timedelta(days=offset)
        inbound_rows.append([current.isoformat(), 10, 4, 2])
        outbound_rows.append([current.isoformat(), 5, 3, 2])
        ai_rows.append([current.isoformat(), 8, 6])
    _save_rows(inbound, "呼入统计报表", inbound_rows)
    _save_rows(outbound, "呼出统计报表", outbound_rows)
    _save_rows(ai, "统计详情", ai_rows)

    _save_rows(
        im,
        "会话详单报表",
        [
            ["会话标识", "会话类型", "会话创建时间", "备注"],
            ["r1", "机器人", datetime(2026, 1, 1, 9, 0), "a"],
            ["r2", "机器人", "2026-01-01 10:00:00", "b"],
            ["h1", "人工", datetime(2026, 1, 1, 11, 0), "c"],
            ["h2", "人工", datetime(2026, 1, 2, 12, 0), "d"],
        ],
    )
    return inbound, outbound, ai, im


def _append_row(path: Path, values: list[object], *, sheet_name: str) -> None:
    workbook = load_workbook(path)
    workbook[sheet_name].append(values)
    workbook.save(path)
    workbook.close()


def _remove_last_row(path: Path, *, sheet_name: str) -> None:
    workbook = load_workbook(path)
    sheet = workbook[sheet_name]
    sheet.delete_rows(sheet.max_row)
    workbook.save(path)
    workbook.close()


class KongtongMonthlyDataCleanerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.sources = _build_sources(self.root)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def clean(self) -> dict:
        return clean_kongtong_monthly_data(*self.sources, period_key="2026-01")

    def test_builds_canonical_monthly_schema_and_recomputes_rates(self) -> None:
        result = self.clean()

        self.assertEqual(result["schema_version"], "1.0.0")
        self.assertEqual(result["customer_id"], "kongtong")
        self.assertEqual(result["report_type"], "monthly")
        self.assertEqual(result["period_key"], "2026-01")
        self.assertEqual(result["period"]["day_count"], 31)
        self.assertEqual(result["validation"]["status"], "valid")

        inbound = result["data"]["inbound"]["monthly"]
        self.assertEqual(inbound["total_calls"], 310)
        self.assertEqual(inbound["human_answered_calls"], 124)
        self.assertEqual(inbound["human_answer_rate"], 0.4)
        self.assertEqual(inbound["answered_within_30_seconds"], 62)
        self.assertEqual(inbound["answered_within_30_seconds_rate"], 0.5)

        outbound = result["data"]["outbound"]["monthly"]
        self.assertEqual(outbound["total_calls"], 155)
        self.assertEqual(outbound["successful_calls"], 93)
        self.assertEqual(outbound["failed_calls"], 62)
        self.assertEqual(outbound["success_rate"], 0.6)

        ai = result["data"]["ai"]["monthly"]
        self.assertEqual(ai["connected_sessions"], 248)
        self.assertEqual(ai["fully_resolved_sessions"], 186)
        self.assertEqual(ai["self_service_resolution_rate"], 0.75)

    def test_im_is_aggregated_from_detail_and_missing_dates_are_zero_filled(self) -> None:
        result = self.clean()
        im = result["data"]["im"]

        self.assertEqual(
            im["monthly"],
            {
                "total_sessions": 4,
                "robot_sessions": 2,
                "human_sessions": 2,
                "auto_resolution_rate": 0.5,
            },
        )
        self.assertEqual(len(im["daily"]), 31)
        self.assertEqual(
            im["daily"][0],
            {
                "date": "2026-01-01",
                "source_record_present": True,
                "total_sessions": 3,
                "robot_sessions": 2,
                "human_sessions": 1,
                "auto_resolution_rate": 2 / 3,
            },
        )
        self.assertEqual(im["daily"][2]["total_sessions"], 0)
        self.assertFalse(im["daily"][2]["source_record_present"])
        missing_warnings = [
            warning
            for warning in result["validation"]["warnings"]
            if warning["code"] == "IM_SOURCE_DATE_MISSING"
        ]
        self.assertEqual(len(missing_warnings), 29)

    def test_im_does_not_require_derived_session_date_column(self) -> None:
        workbook = load_workbook(self.sources[3], read_only=True, data_only=True)
        try:
            headers = [cell.value for cell in workbook["会话详单报表"][1]]
        finally:
            workbook.close()

        self.assertNotIn("会话所在日期", headers)
        result = self.clean()
        self.assertEqual(result["data"]["im"]["daily"][0]["date"], "2026-01-01")
        self.assertEqual(result["data"]["im"]["daily"][0]["total_sessions"], 3)

    def test_exact_duplicate_im_session_is_deduplicated_with_warning(self) -> None:
        _append_row(
            self.sources[3],
            ["r1", "机器人", datetime(2026, 1, 1, 9, 0), "a"],
            sheet_name="会话详单报表",
        )

        result = self.clean()

        self.assertEqual(result["data"]["im"]["monthly"]["total_sessions"], 4)
        duplicate_warnings = [
            warning
            for warning in result["validation"]["warnings"]
            if warning["code"] == "IM_EXACT_DUPLICATES_DEDUPED"
        ]
        self.assertEqual(duplicate_warnings[0]["count"], 1)

    def test_conflicting_im_session_id_is_rejected(self) -> None:
        _append_row(
            self.sources[3],
            ["r1", "人工", datetime(2026, 1, 2, 9, 0), "changed"],
            sheet_name="会话详单报表",
        )

        with self.assertRaises(KongtongMonthlyDataValidationError) as raised:
            self.clean()

        self.assertEqual(raised.exception.errors[0]["code"], "CONFLICTING_SESSION_ID")

    def test_unknown_im_session_type_is_rejected(self) -> None:
        _append_row(
            self.sources[3],
            ["x1", "未知", datetime(2026, 1, 3, 9, 0), ""],
            sheet_name="会话详单报表",
        )

        with self.assertRaises(KongtongMonthlyDataValidationError) as raised:
            self.clean()

        self.assertEqual(raised.exception.errors[0]["code"], "INVALID_SESSION_TYPE")

    def test_cross_month_im_creation_time_is_rejected(self) -> None:
        _append_row(
            self.sources[3],
            ["x1", "人工", datetime(2026, 2, 1, 0, 0), ""],
            sheet_name="会话详单报表",
        )

        with self.assertRaises(KongtongMonthlyDataValidationError) as raised:
            self.clean()

        self.assertEqual(raised.exception.errors[0]["code"], "DATE_OUTSIDE_PERIOD")
        self.assertEqual(raised.exception.errors[0]["date"], "2026-02-01")

    def test_invalid_im_creation_time_is_rejected(self) -> None:
        _append_row(
            self.sources[3],
            ["x1", "人工", "无法解析的时间", ""],
            sheet_name="会话详单报表",
        )

        with self.assertRaises(KongtongMonthlyDataValidationError) as raised:
            self.clean()

        self.assertEqual(raised.exception.errors[0]["code"], "INVALID_DATE")
        self.assertEqual(raised.exception.errors[0]["field"], "会话创建时间")

    def test_cross_month_source_row_is_rejected(self) -> None:
        _append_row(
            self.sources[0],
            ["2026-02-01", 1, 1, 1],
            sheet_name="呼入统计报表",
        )

        with self.assertRaises(KongtongMonthlyDataValidationError) as raised:
            self.clean()

        self.assertEqual(raised.exception.errors[0]["code"], "DATE_OUTSIDE_PERIOD")

    def test_missing_daily_aggregate_row_is_rejected(self) -> None:
        _remove_last_row(self.sources[1], sheet_name="呼出统计报表")

        with self.assertRaises(KongtongMonthlyDataValidationError) as raised:
            self.clean()

        self.assertEqual(raised.exception.errors[0]["code"], "MISSING_DAILY_ROWS")

    def test_outbound_count_relation_is_validated(self) -> None:
        workbook = load_workbook(self.sources[1])
        workbook["呼出统计报表"]["D2"] = 1
        workbook.save(self.sources[1])
        workbook.close()

        with self.assertRaises(KongtongMonthlyDataValidationError) as raised:
            self.clean()

        self.assertEqual(raised.exception.errors[0]["code"], "OUTBOUND_TOTAL_MISMATCH")

    def test_ai_resolved_count_cannot_exceed_connected_count(self) -> None:
        workbook = load_workbook(self.sources[2])
        workbook["统计详情"]["C2"] = 9
        workbook.save(self.sources[2])
        workbook.close()

        with self.assertRaises(KongtongMonthlyDataValidationError) as raised:
            self.clean()

        self.assertEqual(raised.exception.errors[0]["code"], "AI_RESOLVED_EXCEEDS_CONNECTED")

    def test_source_metadata_contains_hash_but_not_absolute_path(self) -> None:
        result = self.clean()

        self.assertEqual([item["role"] for item in result["source_files"]], ["inbound", "outbound", "ai", "im"])
        self.assertEqual(result["source_files"][0]["file_name"], "inbound.xlsx")
        self.assertEqual(len(result["source_files"][0]["sha256"]), 64)
        self.assertNotIn(str(self.root), str(result["source_files"]))

    def test_invalid_period_key_is_rejected_before_reading_sources(self) -> None:
        with self.assertRaises(KongtongMonthlyDataValidationError) as raised:
            clean_kongtong_monthly_data(*self.sources, period_key="2026-1")

        self.assertEqual(raised.exception.errors[0]["code"], "INVALID_PERIOD_KEY")


if __name__ == "__main__":
    unittest.main()
