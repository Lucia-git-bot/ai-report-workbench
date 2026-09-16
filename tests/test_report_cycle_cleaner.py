from __future__ import annotations

import inspect
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app.services.report_cycle_cleaner import (
    HistoricalInitializationError,
    clean_report_cycle,
    initialize_history_cycle,
)
from app.services.report_cycle_store import (
    PreviousCycleNotFoundError,
    ReportCycleNotConfirmedError,
    ReportCycleStore,
)
from app.services.report_data_builder import _parse_call_ai_workbook
from tests.test_ai_read_data_builder import (
    HISTORICAL_AI,
    HISTORICAL_AVAILABLE,
    HISTORICAL_CALL_DETAIL,
    HISTORICAL_PLATFORM,
    HISTORICAL_REFERENCE,
    _create_ai_statistics,
    _create_call_detail,
    _create_platform,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPORT_DATA_SAMPLE = PROJECT_ROOT / "docs" / "report-data.json"
HTML_TEMPLATE = PROJECT_ROOT / "app" / "templates" / "weekly_report_template.html"


def _fixtures(folder: Path, start: date) -> tuple[Path, Path, Path]:
    call = folder / "call.xlsx"
    platform = folder / "platform.xlsx"
    ai = folder / "ai.xlsx"
    _create_call_detail(call, start)
    _create_platform(platform, start)
    _create_ai_statistics(ai, start)
    return call, platform, ai


def _previous_report_data(*, client: str = "测试医院") -> dict:
    payload = json.loads(REPORT_DATA_SAMPLE.read_text(encoding="utf-8"))
    payload["basicInfo"]["clientName"] = client
    return payload


def _rounded_numbers(value):
    if isinstance(value, float):
        return round(value, 12)
    if isinstance(value, dict):
        return {key: _rounded_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_rounded_numbers(item) for item in value]
    return value


class ReportCycleCleanerTests(unittest.TestCase):
    def test_cleaning_accepts_only_three_current_source_files_and_creates_draft(self) -> None:
        parameters = inspect.signature(clean_report_cycle).parameters
        self.assertEqual(
            list(parameters)[:3],
            ["call_detail_excel", "service_ai_excel", "ai_statistics_excel"],
        )
        self.assertNotIn("previous_ai_read_excel", parameters)

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            store = ReportCycleStore(root / "cycles")
            initialize_history_cycle(_previous_report_data(), store=store)
            call, platform, ai = _fixtures(root, date(2026, 8, 24))
            result = clean_report_cycle(call, platform, ai, store=store)

            self.assertEqual(result.cycle.status, "draft")
            self.assertEqual(result.review_summary["totalInboundCalls"], 35)
            self.assertEqual(result.review_summary["within20SecondsRate"], 1.0)
            self.assertEqual(result.review_summary["aiResolutionRate"], 1.0)
            cycle_dir = store.cycle_directory(
                "测试医院", date(2026, 8, 24), date(2026, 8, 30)
            )
            self.assertTrue((cycle_dir / "cleaned-data.json").is_file())
            self.assertTrue((cycle_dir / "metadata.json").is_file())
            metadata_text = (cycle_dir / "metadata.json").read_text(encoding="utf-8")
            self.assertNotIn(str(root), metadata_text)
            self.assertIn('"fileName": "call.xlsx"', metadata_text)

    def test_draft_can_be_confirmed_and_reloaded_by_client_and_period(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            store = ReportCycleStore(root / "cycles")
            initialize_history_cycle(_previous_report_data(), store=store)
            call, platform, ai = _fixtures(root, date(2026, 8, 24))
            clean_report_cycle(call, platform, ai, store=store)
            with self.assertRaises(ReportCycleNotConfirmedError):
                store.load_cycle("测试医院", date(2026, 8, 24), date(2026, 8, 30))

            confirmed = store.confirm("测试医院", date(2026, 8, 24), date(2026, 8, 30))
            reloaded = store.load_cycle("测试医院", date(2026, 8, 24), date(2026, 8, 30))
            self.assertEqual(confirmed.status, "confirmed")
            self.assertIsNotNone(confirmed.metadata["confirmedAt"])
            self.assertEqual(reloaded.cleaned_data, confirmed.cleaned_data)

    def test_previous_confirmed_cycle_supplies_comparisons_and_monthly_history(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            store = ReportCycleStore(root / "cycles")
            previous = initialize_history_cycle(_previous_report_data(), store=store)
            call, platform, ai = _fixtures(root, date(2026, 8, 24))
            result = clean_report_cycle(call, platform, ai, store=store)
            business = result.cycle.cleaned_data["businessData"]
            comparisons = {
                row["metricKey"]: row for row in business["callOverview"]["weekOverWeek"]
            }
            self.assertEqual(
                comparisons["totalInboundCalls"]["previousValue"],
                previous.cleaned_data["businessData"]["callOverview"]["summary"]["totalInboundCalls"],
            )
            self.assertEqual(
                business["aiAutoResolution"]["monthlyTrend"],
                previous.cleaned_data["businessData"]["aiAutoResolution"]["monthlyTrend"],
            )

    def test_previous_confirmed_satisfaction_is_persisted_with_current_cycle(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            store = ReportCycleStore(root / "cycles")
            previous = initialize_history_cycle(_previous_report_data(), store=store)
            call, platform, ai = _fixtures(root, date(2026, 8, 24))

            result = clean_report_cycle(call, platform, ai, store=store)

            satisfaction = result.cycle.cleaned_data["businessData"]["satisfaction"]
            previous_satisfaction = previous.cleaned_data["businessData"]["satisfaction"]
            self.assertEqual(satisfaction["responseCount"], 1)
            self.assertEqual(satisfaction["positiveCount"], 1)
            self.assertEqual(satisfaction["positiveRate"], 1.0)
            self.assertEqual(
                satisfaction["previousResponseCount"], previous_satisfaction["responseCount"]
            )
            self.assertEqual(
                satisfaction["previousPositiveCount"], previous_satisfaction["positiveCount"]
            )
            self.assertEqual(satisfaction["previousPositiveRate"], 1.0)

    def test_missing_previous_satisfaction_remains_missing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            store = ReportCycleStore(root / "cycles")
            history = _previous_report_data()
            history["satisfaction"] = {"responseCount": None, "positiveCount": None}
            initialize_history_cycle(history, store=store)
            call, platform, ai = _fixtures(root, date(2026, 8, 24))

            result = clean_report_cycle(call, platform, ai, store=store)

            satisfaction = result.cycle.cleaned_data["businessData"]["satisfaction"]
            self.assertIsNone(satisfaction["previousResponseCount"])
            self.assertIsNone(satisfaction["previousPositiveCount"])
            self.assertIsNone(satisfaction["previousPositiveRate"])

    def test_cross_month_and_next_month_use_saved_rolling_state(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            store = ReportCycleStore(root / "cycles")
            initialize_history_cycle(_previous_report_data(), store=store)

            first_dir = root / "first"
            first_dir.mkdir()
            first = _fixtures(first_dir, date(2026, 8, 24))
            clean_report_cycle(*first, store=store)
            store.confirm("测试医院", date(2026, 8, 24), date(2026, 8, 30))

            cross_dir = root / "cross"
            cross_dir.mkdir()
            cross = _fixtures(cross_dir, date(2026, 8, 31))
            cross_result = clean_report_cycle(*cross, store=store)
            cross_dates = {
                row["callDate"] for row in cross_result.cycle.cleaned_data["rollingState"]["callRecords"]
            }
            self.assertEqual(
                cross_dates,
                {(date(2026, 8, 31) + timedelta(days=offset)).isoformat() for offset in range(7)},
            )
            self.assertEqual(
                cross_result.cycle.cleaned_data["businessData"]["callOverview"]["summary"]["totalInboundCalls"],
                35,
            )
            store.confirm("测试医院", date(2026, 8, 31), date(2026, 9, 6))

            next_dir = root / "next"
            next_dir.mkdir()
            next_files = _fixtures(next_dir, date(2026, 9, 7))
            next_result = clean_report_cycle(*next_files, store=store)
            next_dates = {
                row["callDate"] for row in next_result.cycle.cleaned_data["rollingState"]["callRecords"]
            }
            self.assertNotIn("2026-08-31", next_dates)
            self.assertEqual(min(next_dates), "2026-09-01")
            self.assertEqual(max(next_dates), "2026-09-13")

    def test_monthly_manual_update_uses_existing_rule(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            store = ReportCycleStore(root / "cycles")
            initialize_history_cycle(_previous_report_data(), store=store)
            call, platform, ai = _fixtures(root, date(2026, 8, 24))
            result = clean_report_cycle(
                call,
                platform,
                ai,
                store=store,
                monthly_ai_month="2026-08",
                monthly_ai_resolution_rate="75.3%",
            )
            monthly = result.cycle.cleaned_data["businessData"]["aiAutoResolution"]["monthlyTrend"]
            self.assertEqual(len(monthly), 16)
            self.assertEqual(monthly[0]["month"], "2025-05")
            self.assertEqual(monthly[-1], {"month": "2026-08", "rate": 0.753})
            self.assertEqual(
                result.cycle.cleaned_data["businessData"]["aiAutoResolution"]["currentRate"],
                1.0,
            )

    def test_report_data_and_structured_html_can_initialize_confirmed_history(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            json_store = ReportCycleStore(root / "json-cycles")
            json_cycle = initialize_history_cycle(REPORT_DATA_SAMPLE, store=json_store)
            self.assertEqual(json_cycle.status, "confirmed")
            self.assertFalse(json_cycle.cleaned_data["rollingState"]["complete"])
            self.assertEqual(
                json_cycle.cleaned_data["rollingState"]["missingFields"],
                ["rollingState.callRecordsBeforeInitialization"],
            )

            html_store = ReportCycleStore(root / "html-cycles")
            html_cycle = initialize_history_cycle(HTML_TEMPLATE, store=html_store)
            self.assertEqual(html_cycle.status, "confirmed")
            self.assertEqual(html_cycle.cleaned_data["client"], "同仁医院")
            self.assertEqual(
                html_cycle.cleaned_data["businessData"]["callOverview"]["summary"]["totalInboundCalls"],
                8407,
            )
            self.assertEqual(
                len(html_cycle.cleaned_data["businessData"]["aiAutoResolution"]["monthlyTrend"]),
                16,
            )

    def test_missing_previous_cycle_fails_clearly_without_guessing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            store = ReportCycleStore(root / "cycles")
            call, platform, ai = _fixtures(root, date(2026, 8, 24))
            with self.assertRaisesRegex(
                PreviousCycleNotFoundError,
                "report-data.json/含结构化report-data的HTML完成一次性历史初始化",
            ):
                clean_report_cycle(call, platform, ai, store=store)

    def test_history_initialization_rejects_missing_required_values(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            payload = _previous_report_data()
            payload["aiAutoResolution"]["currentRate"] = None
            with self.assertRaisesRegex(
                HistoricalInitializationError,
                "缺少后续周期所需字段.*aiAutoResolution.currentRate.*不会猜测补齐",
            ):
                initialize_history_cycle(
                    payload,
                    store=ReportCycleStore(Path(temp_dir) / "cycles"),
                )

    def test_same_period_can_be_reanalyzed_as_a_new_draft(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            store = ReportCycleStore(root / "cycles")
            initialize_history_cycle(_previous_report_data(), store=store)
            call, platform, ai = _fixtures(root, date(2026, 8, 24))
            first = clean_report_cycle(call, platform, ai, store=store)
            store.confirm("测试医院", date(2026, 8, 24), date(2026, 8, 30))
            second = clean_report_cycle(call, platform, ai, store=store)
            self.assertEqual(first.cycle.cleaned_data, second.cycle.cleaned_data)
            self.assertEqual(second.cycle.status, "draft")
            self.assertIsNone(second.cycle.metadata["confirmedAt"])

    @unittest.skipUnless(HISTORICAL_AVAILABLE, "08.24-08.30历史验收文件不可用")
    def test_historical_cleaned_business_data_matches_verified_ai_read_workbook(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = ReportCycleStore(Path(temp_dir) / "cycles")
            initialize_history_cycle(REPORT_DATA_SAMPLE, store=store)
            result = clean_report_cycle(
                HISTORICAL_CALL_DETAIL,
                HISTORICAL_PLATFORM,
                HISTORICAL_AI,
                store=store,
            )
            checks = []
            expected = _parse_call_ai_workbook(HISTORICAL_REFERENCE, checks)
            expected_business = {
                "callOverview": expected["callOverview"],
                "answerWithin20Seconds": expected["answerWithin20Seconds"],
                "satisfaction": expected["satisfaction"],
                "aiAutoResolution": expected["aiAutoResolution"],
            }
            self.assertEqual(
                _rounded_numbers(result.cycle.cleaned_data["businessData"]),
                _rounded_numbers(expected_business),
            )


if __name__ == "__main__":
    unittest.main()
