from __future__ import annotations

import inspect
import json
import tempfile
import unittest
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path

from openpyxl import Workbook

from app.services.ai_read_data_builder import (
    AI_HEADERS,
    CALL_DETAIL_HEADERS,
    DataConsistencyError,
    _outbound_answer_rate,
)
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
from app.services.report_data_builder import _parse_call_ai_workbook, validate_report_data
from app.services.report_html_generator import DEFAULT_TEMPLATE_PATH, generate_report_html
from tests.test_ai_read_data_builder import (
    HISTORICAL_AI,
    HISTORICAL_AVAILABLE,
    HISTORICAL_CALL_DETAIL,
    HISTORICAL_PLATFORM,
    HISTORICAL_REFERENCE,
    _call_row,
    _create_ai_statistics,
    _create_call_detail,
    _create_platform,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPORT_DATA_SAMPLE = PROJECT_ROOT / "docs" / "report-data.json"
FULL_REPORT_DATA_SAMPLE = PROJECT_ROOT / "outputs" / "report-data-v0.1" / "report-data.json"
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


def _create_call_detail_with_outbound(
    path: Path,
    start: date,
    outbound_per_day: "dict[date, tuple[int, int]]",
) -> None:
    """7天通话详单：呼入行与既有fixture一致，呼出按(呼出量, 接通量)定制。"""

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "通话详单"
    sheet.append(CALL_DETAIL_HEADERS)
    for offset in range(7):
        current = start + timedelta(days=offset)
        for row in (
            _call_row(
                f"{current}-transfer",
                current,
                call_type="呼入",
                called="80010005tr",
                source="AI",
                manual_status="接通",
                wait="10s",
            ),
            _call_row(
                f"{current}-400", current, call_type="呼入", called="80010003tr", source="进入AI"
            ),
            _call_row(f"{current}-hangup", current, call_type="呼入", called="80010005tr", source="--"),
            _call_row(
                f"{current}-office", current, call_type="呼入", called="80010005tr", source="直拨分机"
            ),
            _call_row(
                f"{current}-logistics", current, call_type="呼入", called="80010005tr", source="按0-总机"
            ),
        ):
            sheet.append(row)
        total, answered = outbound_per_day.get(current, (1, 1))
        if answered > total:
            raise AssertionError("接通量不能大于呼出量")
        for index in range(total):
            sheet.append(
                _call_row(
                    f"{current}-out-{index}",
                    current,
                    call_type="呼出",
                    called="13900000000",
                    source="--",
                    status="接通" if index < answered else "未接通",
                )
            )
    workbook.save(path)
    workbook.close()


def _create_ai_statistics_with_resolved(path: Path, start: date, *, resolved: int) -> None:
    """统计详情工作表：每日会话数与全自动解决数均为resolved。"""

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "统计详情"
    sheet.append(AI_HEADERS)
    for offset in range(7):
        row = [None] * len(AI_HEADERS)
        row[0] = (start + timedelta(days=offset)).isoformat()
        row[18] = resolved
        row[20] = resolved
        row[21] = "100%"
        sheet.append(row)
    workbook.save(path)
    workbook.close()


def _clean_with_outbound(folder: Path, start: date, outbound_per_day):
    """用定制的本期源数据执行一次数据清洗，返回store与结果。"""

    store = ReportCycleStore(folder / "cycles")
    initialize_history_cycle(_previous_report_data(), store=store)
    call = folder / "call.xlsx"
    platform = folder / "platform.xlsx"
    ai = folder / "ai.xlsx"
    _create_call_detail_with_outbound(call, start, outbound_per_day)
    _create_platform(platform, start)
    _create_ai_statistics(ai, start)
    return store, clean_report_cycle(call, platform, ai, store=store)


def _daily_rows(result):
    return {
        row["date"]: row
        for row in result.cycle.cleaned_data["businessData"]["callOverview"]["dailyTrend"]
    }


def _report_data_with_business(cleaned, sample_path: Path):
    """把本期清洗结果套进完整report-data样例，用于周报生成回归。"""

    business = cleaned["businessData"]
    payload = json.loads(sample_path.read_text(encoding="utf-8"))
    payload["basicInfo"]["clientName"] = cleaned["client"]
    payload["basicInfo"]["reportPeriod"] = deepcopy(cleaned["reportPeriod"])
    for section in (
        "callOverview",
        "answerWithin20Seconds",
        "satisfaction",
        "aiAutoResolution",
    ):
        payload[section] = deepcopy(business[section])
    return payload


class ReportCycleCleanerTests(unittest.TestCase):
    def test_outbound_answer_rate_keeps_formula_when_outbound_exists(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            start = date(2026, 8, 24)
            _store, result = _clean_with_outbound(root, start, {start: (100, 40)})

            day = _daily_rows(result)[start.isoformat()]
            self.assertEqual(day["outboundCalls"], 100)
            self.assertEqual(day["outboundAnsweredCalls"], 40)
            self.assertEqual(day["outboundAnswerRate"], 0.4)
            other = _daily_rows(result)[(start + timedelta(days=6)).isoformat()]
            self.assertEqual(other["outboundAnswerRate"], 1.0)

    def test_day_without_outbound_records_blank_rate_without_error(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            start = date(2026, 8, 24)
            empty_day = start + timedelta(days=3)
            _store, result = _clean_with_outbound(root, start, {empty_day: (0, 0)})

            day = _daily_rows(result)[empty_day.isoformat()]
            self.assertEqual(day["outboundCalls"], 0)
            self.assertEqual(day["outboundAnsweredCalls"], 0)
            self.assertIsNone(day["outboundAnswerRate"])
            summary = result.cycle.cleaned_data["businessData"]["callOverview"]["summary"]
            self.assertEqual(summary["outboundCalls"], 6)
            self.assertEqual(summary["outboundAnsweredCalls"], 6)
            self.assertEqual(summary["outboundAnswerRate"], 1.0)

    def test_outbound_answer_rate_still_rejects_answered_without_outbound(self) -> None:
        with self.assertRaises(DataConsistencyError) as context:
            _outbound_answer_rate(3, 0, context="2026-09-25呼出接通率")
        self.assertEqual(
            str(context.exception), "2026-09-25呼出接通率分母必须大于0，实际为0。"
        )
        self.assertIsNone(_outbound_answer_rate(0, 0, context="2026-09-25呼出接通率"))
        self.assertEqual(_outbound_answer_rate(40, 100, context="2026-09-25呼出接通率"), 0.4)

    def test_other_rate_metrics_keep_strict_zero_denominator_rule(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            store = ReportCycleStore(root / "cycles")
            initialize_history_cycle(_previous_report_data(), store=store)
            start = date(2026, 8, 24)
            call = root / "call.xlsx"
            platform = root / "platform.xlsx"
            ai = root / "ai.xlsx"
            _create_call_detail_with_outbound(call, start, {start: (0, 0)})
            _create_platform(platform, start)
            _create_ai_statistics_with_resolved(ai, start, resolved=2)

            with self.assertRaises(DataConsistencyError) as context:
                clean_report_cycle(call, platform, ai, store=store)
            self.assertIn("人工接通率分母必须大于0，实际为0。", str(context.exception))

    def test_no_outbound_day_completes_cleaning_and_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            start = date(2026, 8, 24)
            end = start + timedelta(days=6)
            empty_day = start + timedelta(days=4)
            store, result = _clean_with_outbound(root, start, {empty_day: (0, 0)})

            self.assertEqual(result.cycle.status, "draft")
            self.assertEqual(result.review_summary["totalInboundCalls"], 35)
            self.assertEqual(result.review_summary["within20SecondsRate"], 1.0)
            self.assertEqual(result.review_summary["aiResolutionRate"], 1.0)

            confirmed = store.confirm("测试医院", start, end)
            self.assertEqual(confirmed.status, "confirmed")
            reloaded = store.load_cycle("测试医院", start, end)
            self.assertEqual(reloaded.status, "confirmed")

            loaded_daily = {
                row["date"]: row
                for row in reloaded.cleaned_data["businessData"]["callOverview"]["dailyTrend"]
            }
            self.assertIsNone(loaded_daily[empty_day.isoformat()]["outboundAnswerRate"])
            self.assertEqual(loaded_daily[empty_day.isoformat()]["outboundCalls"], 0)
            self.assertEqual(loaded_daily[empty_day.isoformat()]["overallInboundAnswerRate"], 1.0)

    @unittest.skipUnless(
        FULL_REPORT_DATA_SAMPLE.is_file(), "完整report-data样例不可用"
    )
    def test_no_outbound_day_keeps_blank_rate_in_weekly_report_data(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            start = date(2026, 8, 24)
            empty_day = start + timedelta(days=4)
            store, result = _clean_with_outbound(root, start, {empty_day: (0, 0)})
            store.confirm("测试医院", start, start + timedelta(days=6))
            cleaned = result.cycle.cleaned_data

            report_data = _report_data_with_business(cleaned, FULL_REPORT_DATA_SAMPLE)
            validate_report_data(report_data)
            with tempfile.TemporaryDirectory() as output_dir:
                report_data_path = Path(output_dir) / "report-data.json"
                report_data_path.write_text(
                    json.dumps(report_data, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                html_result = generate_report_html(
                    report_data_path=report_data_path,
                    template_path=DEFAULT_TEMPLATE_PATH,
                    output_path=Path(output_dir) / "report.html",
                )

            outbound_rows = [
                row
                for row in report_data["callOverview"]["dailyTrend"]
                if row["date"] == empty_day.isoformat()
            ]
            self.assertEqual(len(outbound_rows), 1)
            self.assertIsNone(outbound_rows[0]["outboundAnswerRate"])
            self.assertEqual(report_data["callOverview"]["summary"]["outboundAnswerRate"], 1.0)

            view = html_result.template_view_data
            empty_view_rows = [
                item
                for item in view["serviceOutbound"]["daily"]
                if item["date"] == empty_day.isoformat()
            ]
            self.assertEqual(len(empty_view_rows), 1)
            self.assertIsNone(empty_view_rows[0]["rate"])
            self.assertEqual(empty_view_rows[0]["total"], 0)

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
