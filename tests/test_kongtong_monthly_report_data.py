from __future__ import annotations

import json
import tempfile
import unittest
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path

from openpyxl import Workbook

from app.services.kongtong_monthly_report_data import (
    KongtongMonthlyReportDataError,
    _rate_comparison,
    _relative_comparison,
    build_kongtong_monthly_report_data,
    build_kongtong_monthly_report_data_from_historical_fixture,
    parse_previous_month_html,
    parse_uncovered_questions_excel,
)
from app.services.intent_engine import analyze
from app.services.monthly_report_cycle_hot_intent import save_monthly_hot_intent_draft
from app.services.monthly_report_cycle_store import MonthlyReportCycleStore
from app.services.report_cycle_store import ReportCycleNotConfirmedError


PROJECT_ROOT = Path(__file__).resolve().parents[1]
REAL_CYCLE = PROJECT_ROOT / "data" / "monthly_report_cycles" / "kongtong" / "2026-08"
REAL_UNKNOWN = Path(r"D:\B月报&周报\崆峒胜境\9月\HTML\崆峒胜境_知识库未覆盖问题_2026年8月.xlsx")
REAL_PREVIOUS_HTML = Path(r"D:\B月报&周报\崆峒胜境\9月\HTML\崆峒胜境数据月报_2026年7月.html")
REAL_AUGUST_HTML = Path(r"D:\B月报&周报\崆峒胜境\9月\HTML\崆峒胜境数据月报_2026年8月.html")
REAL_CURRENT_INTENT = Path(r"D:\B月报&周报\崆峒胜境\9月\崆峒胜境本月热门意图.xlsx")
REAL_PREVIOUS_INTENT = Path(r"D:\B月报&周报\崆峒胜境\9月\崆峒胜境上月热门意图.xlsx")


def _source_files() -> list[dict[str, object]]:
    return [
        {"role": role, "file_name": f"{role}.xlsx", "sheet_name": role, "size_bytes": 1, "sha256": "a" * 64}
        for role in ("inbound", "outbound", "ai", "im")
    ]


def _cleaning_payload(period_key: str = "2026-08") -> dict[str, object]:
    start = date.fromisoformat(f"{period_key}-01")
    next_month = date(start.year + (start.month == 12), 1 if start.month == 12 else start.month + 1, 1)
    days = (next_month - start).days
    def daily(values: dict[str, object]) -> list[dict[str, object]]:
        return [
            {"date": (start + timedelta(days=index)).isoformat(), "source_record_present": True, **values}
            for index in range(days)
        ]
    return {
        "schema_version": "1.0.0", "customer_id": "kongtong", "report_type": "monthly",
        "period_key": period_key,
        "period": {"start_date": start.isoformat(), "end_date": (next_month - timedelta(days=1)).isoformat(), "day_count": days},
        "data": {
            "inbound": {"monthly": {"total_calls": 33417, "human_answered_calls": 9599, "human_answer_rate": 0.28724900499745637, "answered_within_30_seconds": 4090, "answered_within_30_seconds_rate": 0.426086050630274}, "daily": daily({"total_calls": 0})},
            "outbound": {"monthly": {"total_calls": 1222, "successful_calls": 782, "failed_calls": 440, "success_rate": 0.6399345335515548}, "daily": daily({"total_calls": 0})},
            "ai": {"monthly": {"connected_sessions": 4635, "fully_resolved_sessions": 3355, "self_service_resolution_rate": 0.7238403451995685}, "daily": daily({"connected_sessions": 0})},
            "im": {"monthly": {"total_sessions": 2109, "robot_sessions": 1505, "human_sessions": 604, "auto_resolution_rate": 0.7136083451872925}, "daily": daily({"total_sessions": 0})},
        },
        "validation": {"status": "valid", "warnings": [], "errors": []},
        "source_files": _source_files(),
    }


def _hot_payload(period_key: str = "2026-08", count: int = 25) -> dict[str, object]:
    items = [
        {"rank": index, "intentName": f"意图{index}", "hitCount": 101 - index, "share": 0.01, "previousRank": None, "rankChange": "—"}
        for index in range(1, count + 1)
    ]
    total = sum(item["hitCount"] for item in items)
    return {
        "schemaVersion": "1.0.0", "customerId": "kongtong", "customerName": "崆峒胜境", "reportType": "monthly",
        "reportPeriod": {"periodKey": period_key, "startDate": f"{period_key}-01", "endDate": "2026-08-31", "displayText": "2026年8月"},
        "hotIntents": {"displayMode": "top20", "totalValidIntentCount": count, "totalHitCount": total, "allIntents": items, "top20": items[:20], "top3": items[:3], "displayIntents": items[:20], "longTail": None},
    }


def _unknown(status: str = "confirmed", period_key: str = "2026-08") -> dict[str, object]:
    return {
        "schema_version": "1.0.0", "customer_id": "kongtong", "report_type": "monthly",
        "period_key": period_key, "status": status,
        "items": [{"source_order": 1, "category": "门票", "visitor_question": "门票怎么买？", "current_status": "待景区补充答案"}],
    }


class KongtongMonthlyReportDataTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = MonthlyReportCycleStore(self.root / "cycles")
        self.store.save_data_cleaning_draft("kongtong", "2026-08", _cleaning_payload())
        self.store.confirm_data_cleaning("kongtong", "2026-08")
        self.store.save_hot_intent_draft("kongtong", "2026-08", _hot_payload())
        self.store.confirm_hot_intent("kongtong", "2026-08")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _build(self, previous_html: Path | None = None) -> dict[str, object]:
        return build_kongtong_monthly_report_data(
            customer_id="kongtong", period_key="2026-08", unknown_issue_final=_unknown(),
            previous_month_html=previous_html, store=self.store,
        )

    def test_confirmed_cleaning_maps_without_recalculation(self) -> None:
        result = self._build()
        self.assertEqual(result["inbound"]["monthly"]["total_calls"], 33417)
        self.assertEqual(result["outbound"]["monthly"]["successful_calls"], 782)
        self.assertEqual(result["ai"]["monthly"]["fully_resolved_sessions"], 3355)
        self.assertEqual(result["im"]["monthly"]["robot_sessions"], 1505)
        self.assertEqual(len(result["inbound"]["daily"]), 31)

    def test_draft_cleaning_and_hot_intent_are_blocked(self) -> None:
        draft_clean_store = MonthlyReportCycleStore(self.root / "draft-clean")
        draft_clean_store.save_data_cleaning_draft("kongtong", "2026-08", _cleaning_payload())
        draft_clean_store.save_hot_intent_draft("kongtong", "2026-08", _hot_payload())
        draft_clean_store.confirm_hot_intent("kongtong", "2026-08")
        with self.assertRaises(ReportCycleNotConfirmedError):
            build_kongtong_monthly_report_data(customer_id="kongtong", period_key="2026-08", unknown_issue_final=_unknown(), previous_month_html=None, store=draft_clean_store)
        draft_hot_store = MonthlyReportCycleStore(self.root / "draft-hot")
        draft_hot_store.save_data_cleaning_draft("kongtong", "2026-08", _cleaning_payload())
        draft_hot_store.confirm_data_cleaning("kongtong", "2026-08")
        draft_hot_store.save_hot_intent_draft("kongtong", "2026-08", _hot_payload())
        with self.assertRaises(ReportCycleNotConfirmedError):
            build_kongtong_monthly_report_data(customer_id="kongtong", period_key="2026-08", unknown_issue_final=_unknown(), previous_month_html=None, store=draft_hot_store)

    def test_hot_intent_top20_top3_and_long_tail_are_derived_from_full_list(self) -> None:
        hot = self._build()["hot_intent"]
        self.assertEqual(len(hot["top20"]), 20)
        self.assertEqual([row["rank"] for row in hot["top3"]], [1, 2, 3])
        self.assertEqual([row["rank"] for row in hot["long_tail"]], [21, 22, 23, 24, 25])
        self.assertEqual(hot["long_tail_count"], 5)
        self.assertEqual(hot["long_tail_hit_count"], sum(range(76, 81)))

    def test_unknown_issue_requires_confirmed_in_production(self) -> None:
        with self.assertRaises(KongtongMonthlyReportDataError):
            build_kongtong_monthly_report_data(customer_id="kongtong", period_key="2026-08", unknown_issue_final=_unknown("fixture"), previous_month_html=None, store=self.store)

    def test_period_mismatch_is_rejected(self) -> None:
        with self.assertRaises(KongtongMonthlyReportDataError):
            build_kongtong_monthly_report_data(customer_id="kongtong", period_key="2026-08", unknown_issue_final=_unknown(period_key="2026-07"), previous_month_html=None, store=self.store)

    def test_observation_uses_the_same_primary_values(self) -> None:
        result = self._build()
        self.assertEqual(result["data_observation"]["inbound"], result["inbound"]["monthly"])
        self.assertEqual(result["data_observation"]["hot_intent_top3"], result["hot_intent"]["top3"])
        self.assertEqual(result["data_observation"]["unknown_issue_count"], result["unknown_issue"]["count"])

    def test_first_month_has_no_invented_history(self) -> None:
        result = self._build()
        self.assertIsNone(result["previous_month"])
        self.assertIsNone(result["comparisons"]["inbound_total_calls"]["previous"])
        self.assertIn("无上月数据", result["comparisons"]["inbound_total_calls"]["note"])

    def test_relative_and_percentage_point_comparisons(self) -> None:
        self.assertEqual(_relative_comparison(120, 100)["relative_change"], 0.2)
        self.assertAlmostEqual(_rate_comparison(0.287, 0.631)["percentage_point_change"], -34.4)
        zero = _relative_comparison(10, 0)
        self.assertIsNone(zero["relative_change"])
        self.assertEqual(zero["note"], "上月为0，暂不计算环比")

    def test_uncovered_workbook_filters_answered_rows(self) -> None:
        path = self.root / "崆峒胜境_知识库未覆盖问题_2026年8月.xlsx"
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "知识库未覆盖问题"
        sheet.append(list(("序号", "分类", "游客自然问法", "回复答案")))
        sheet.append([1, "门票", "门票怎么买？", None])
        sheet.append([2, "交通", "怎么去？", "已有答案"])
        workbook.save(path)
        parsed = parse_uncovered_questions_excel(path, period_key="2026-08")
        self.assertEqual(parsed["statistics"], {"unanswered_count": 1, "answered_excluded_count": 1})
        self.assertEqual(parsed["items"][0]["current_status"], "待景区补充答案")
        self.assertNotIn("reply_answer", parsed["items"][0])

    @unittest.skipUnless(REAL_PREVIOUS_HTML.is_file(), "崆峒上月HTML样本不可用")
    def test_real_previous_html_reads_all_metrics_and_intent_ranks(self) -> None:
        previous = parse_previous_month_html(REAL_PREVIOUS_HTML, expected_period_key="2026-07")
        expected = {
            "inbound_total_calls": 13869,
            "inbound_human_answer_rate": 0.631,
            "outbound_total_calls": 1170,
            "outbound_success_rate": 0.632,
            "ai_self_service_resolution_rate": 0.707,
            "im_total_sessions": 4429,
            "im_auto_resolution_rate": 0.849,
        }
        self.assertEqual(set(previous["metrics"]), set(expected))
        for key, value in expected.items():
            self.assertAlmostEqual(previous["metrics"][key], value)
        self.assertEqual(previous["intent_rank_map"]["购票渠道"], 1)
        self.assertEqual(previous["intent_rank_map"]["景区导览/景区地图"], 29)

    @unittest.skipUnless(REAL_AUGUST_HTML.is_file(), "崆峒8月HTML样本不可用")
    def test_latest_html_short_month_labels_use_cover_year(self) -> None:
        previous = parse_previous_month_html(REAL_AUGUST_HTML, expected_period_key="2026-08")
        self.assertEqual(previous["month_label"], "2026年8月")
        self.assertEqual(previous["metrics"]["inbound_total_calls"], 33417)
        self.assertAlmostEqual(previous["metrics"]["im_auto_resolution_rate"], 0.714)

    @unittest.skipUnless(REAL_UNKNOWN.is_file(), "崆峒8月未知问题样本不可用")
    def test_real_unknown_issue_workbook_is_read_without_hardcoded_items(self) -> None:
        parsed = parse_uncovered_questions_excel(REAL_UNKNOWN, period_key="2026-08")
        self.assertEqual(parsed["statistics"]["unanswered_count"], len(parsed["items"]))
        self.assertGreater(len(parsed["items"]), 0)
        self.assertTrue(all(item["current_status"] == "待景区补充答案" for item in parsed["items"]))

    @unittest.skipUnless(
        REAL_CYCLE.is_dir() and REAL_UNKNOWN.is_file() and REAL_PREVIOUS_HTML.is_file()
        and REAL_CURRENT_INTENT.is_file() and REAL_PREVIOUS_INTENT.is_file(),
        "崆峒真实8月样本不可用",
    )
    def test_real_august_report_data_builds_from_isolated_confirmed_copy(self) -> None:
        real_clean = json.loads((REAL_CYCLE / "data-cleaning.json").read_text("utf-8"))
        isolated = MonthlyReportCycleStore(self.root / "real-cycle-copy")
        isolated.save_data_cleaning_draft("kongtong", "2026-08", real_clean)
        isolated.confirm_data_cleaning("kongtong", "2026-08")
        real_hot = analyze(
            REAL_CURRENT_INTENT, REAL_PREVIOUS_INTENT, "kongtong", "2026-08",
            current_filename=REAL_CURRENT_INTENT.name,
        )
        save_monthly_hot_intent_draft(
            real_hot, customer_id="kongtong", period_key="2026-08", store=isolated,
            current_source=REAL_CURRENT_INTENT, previous_source=REAL_PREVIOUS_INTENT,
        )
        isolated.confirm_hot_intent("kongtong", "2026-08")
        result = build_kongtong_monthly_report_data_from_historical_fixture(
            customer_id="kongtong", period_key="2026-08", unknown_issue_excel=REAL_UNKNOWN,
            previous_month_html=REAL_PREVIOUS_HTML, store=isolated,
        )
        self.assertEqual(result["inbound"]["monthly"]["total_calls"], 33417)
        self.assertEqual(result["inbound"]["monthly"]["human_answered_calls"], 9599)
        self.assertEqual(result["outbound"]["monthly"]["total_calls"], 1222)
        self.assertEqual(result["outbound"]["monthly"]["successful_calls"], 782)
        self.assertEqual(result["ai"]["monthly"]["connected_sessions"], 4635)
        self.assertEqual(result["ai"]["monthly"]["fully_resolved_sessions"], 3355)
        self.assertEqual(result["im"]["monthly"]["total_sessions"], 2109)
        self.assertEqual(result["im"]["monthly"]["robot_sessions"], 1505)
        self.assertEqual(result["im"]["monthly"]["human_sessions"], 604)
        self.assertEqual(result["unknown_issue"]["count"], 15)
        self.assertEqual(len(result["previous_month"]["metrics"]), 7)
        self.assertGreater(len(result["previous_month"]["intent_rank_map"]), 20)
        hot = result["hot_intent"]
        # 报告口径：分析 43 项 / 6,192 次 → 报告 42 项 / 6,187 次（剔除“请求人工协助”5 次）
        self.assertEqual(hot["valid_intent_count"], 42)
        self.assertEqual(hot["total_hit_count"], 6187)
        self.assertEqual(hot["long_tail_count"], 22)
        self.assertEqual(hot["analysis_valid_intent_count"], 43)
        self.assertEqual(hot["analysis_total_hit_count"], 6192)
        self.assertEqual(hot["report_excluded_hit_count"], 5)
        self.assertEqual(
            hot["excluded_intents"],
            [{"intent_name": "请求人工协助", "hit_count": 5, "analysis_rank": 26}],
        )
        report_items = hot["top20"] + hot["long_tail"]
        self.assertNotIn("请求人工协助", [item["intentName"] for item in report_items])
        self.assertEqual([item["rank"] for item in report_items], list(range(1, 43)))
        self.assertEqual(hot["total_hit_count"], sum(item["hitCount"] for item in report_items))
        # 占比按剔除后的分母重算：2,070 / 6,187
        self.assertAlmostEqual(float(hot["top20"][0]["share"]), 2070 / 6187, places=12)


if __name__ == "__main__":
    unittest.main()
