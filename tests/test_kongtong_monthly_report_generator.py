from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook

from app.services.kongtong_monthly_report_generator import (
    UNKNOWN_ISSUE_FINAL_DATA_FILENAME,
    UNKNOWN_ISSUE_FINAL_METADATA_FILENAME,
    KongtongMonthlyReportGenerationError,
    generate_kongtong_monthly_report,
    generate_kongtong_monthly_report_from_historical_fixture,
    locate_previous_month_html,
)
from app.services.monthly_report_cycle_store import MonthlyReportCycleStore
from tests.test_kongtong_monthly_report_data import _cleaning_payload, _hot_payload, _unknown
from tests.test_kongtong_monthly_svg_writer import _daily_template, _report_for_month


def _json_bytes(value: dict[str, object]) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _master_template() -> str:
    html = _daily_template()
    html = html.replace(
        "<tbody><tr><td>旧TOP</td></tr></tbody>",
        '<tbody><tr><td>01</td><td>上月意图1</td><td>10</td><td>10.00%</td><td>—</td></tr></tbody>',
    )
    return html.replace(
        "<tbody><tr><td>旧长尾</td></tr></tbody>",
        '<tbody><tr><td>21</td><td>上月意图21</td><td>1</td><td>1.00%</td></tr></tbody>',
    )


class KongtongMonthlyReportGeneratorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.reports = self.root / "reports"
        self.reports.mkdir()
        self.master = self.reports / "崆峒胜境数据月报_2026年7月.html"
        self.master.write_text(_master_template(), encoding="utf-8")
        self.store = self._make_store()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _make_store(self, *, confirm_cleaning: bool = True, confirm_hot: bool = True) -> MonthlyReportCycleStore:
        store = MonthlyReportCycleStore(self.root / f"cycles-{len(list(self.root.glob('cycles-*')))}")
        cleaning = _cleaning_payload()
        daily = _report_for_month(2026, 8, null_im_days={7, 8, 9})
        for module in ("inbound", "outbound", "ai", "im"):
            cleaning["data"][module]["daily"] = daily[module]["daily"]
        store.save_data_cleaning_draft("kongtong", "2026-08", cleaning)
        if confirm_cleaning:
            store.confirm_data_cleaning("kongtong", "2026-08")
        hot = _hot_payload(count=43)
        hot["hotIntents"]["allIntents"][20]["intentName"] = "请求人工协助"
        hot["hotIntents"]["top20"] = hot["hotIntents"]["allIntents"][:20]
        store.save_hot_intent_draft("kongtong", "2026-08", hot)
        if confirm_hot:
            store.confirm_hot_intent("kongtong", "2026-08")
        self._write_unknown(store)
        return store

    def _write_unknown(self, store: MonthlyReportCycleStore, *, status: str = "confirmed", corrupt_hash: bool = False) -> None:
        directory = store.cycle_directory("kongtong", "2026-08")
        directory.mkdir(parents=True, exist_ok=True)
        data = _unknown(status=status)
        content = _json_bytes(data)
        (directory / UNKNOWN_ISSUE_FINAL_DATA_FILENAME).write_bytes(content)
        metadata = {
            "schemaVersion": "1.0.0",
            "customerId": "kongtong",
            "reportType": "monthly",
            "periodKey": "2026-08",
            "module": "unknownIssueFinal",
            "status": status,
            "confirmedAt": "2026-09-01T00:00:00Z" if status == "confirmed" else None,
            "dataSha256": "0" * 64 if corrupt_hash else hashlib.sha256(content).hexdigest(),
        }
        (directory / UNKNOWN_ISSUE_FINAL_METADATA_FILENAME).write_bytes(_json_bytes(metadata))

    def _generate(self, *, output: Path | None = None) -> dict[str, object]:
        return generate_kongtong_monthly_report(
            customer_id="kongtong",
            period_key="2026-08",
            reports_directory=self.reports,
            output_path=output,
            store=self.store,
        )

    def test_complete_generation_flow(self) -> None:
        result = self._generate(output=self.root / "complete.html")
        self.assertEqual(result["validation"]["status"], "passed")
        self.assertTrue(Path(result["output_path"]).is_file())

    def test_draft_data_cleaning_is_blocked(self) -> None:
        store = self._make_store(confirm_cleaning=False)
        with self.assertRaisesRegex(KongtongMonthlyReportGenerationError, "data_cleaning结果尚未确认"):
            generate_kongtong_monthly_report(customer_id="kongtong", period_key="2026-08", reports_directory=self.reports, output_path=self.root / "x.html", store=store)

    def test_draft_hot_intent_is_blocked(self) -> None:
        store = self._make_store(confirm_hot=False)
        with self.assertRaisesRegex(KongtongMonthlyReportGenerationError, "hot_intent结果尚未确认"):
            generate_kongtong_monthly_report(customer_id="kongtong", period_key="2026-08", reports_directory=self.reports, output_path=self.root / "x.html", store=store)

    def test_draft_unknown_issue_is_blocked(self) -> None:
        self._write_unknown(self.store, status="draft")
        with self.assertRaisesRegex(KongtongMonthlyReportGenerationError, "未知问题最终结果尚未确认"):
            self._generate(output=self.root / "x.html")

    def test_missing_unknown_issue_does_not_fall_back_to_fixture(self) -> None:
        directory = self.store.cycle_directory("kongtong", "2026-08")
        (directory / UNKNOWN_ISSUE_FINAL_DATA_FILENAME).unlink()
        with self.assertRaisesRegex(KongtongMonthlyReportGenerationError, "未知问题最终结果不存在"):
            self._generate(output=self.root / "x.html")

    def test_corrupt_unknown_issue_sha_is_blocked(self) -> None:
        self._write_unknown(self.store, corrupt_hash=True)
        with self.assertRaisesRegex(KongtongMonthlyReportGenerationError, "SHA256"):
            self._generate(output=self.root / "x.html")

    def test_missing_previous_master_is_blocked(self) -> None:
        self.master.unlink()
        with self.assertRaisesRegex(KongtongMonthlyReportGenerationError, "未找到上月最终HTML母版"):
            self._generate(output=self.root / "x.html")

    def test_previous_natural_month_is_selected_including_year_rollover(self) -> None:
        december = self.reports / "崆峒胜境数据月报_2026年12月.html"
        december.write_text("x", encoding="utf-8")
        self.assertEqual(locate_previous_month_html(self.reports, "2027-01"), december)

    def test_default_output_filename_is_formal_month_name(self) -> None:
        result = self._generate()
        self.assertEqual(Path(result["output_path"]).name, "崆峒胜境数据月报_2026年8月.html")

    def test_report_data_is_returned_without_recalculation(self) -> None:
        result = self._generate(output=self.root / "data.html")
        self.assertEqual(result["report_data"]["inbound"]["monthly"]["total_calls"], 33417)
        self.assertEqual(result["report_data"]["im"]["monthly"]["robot_sessions"], 1505)

    def test_html_and_svg_writers_both_execute(self) -> None:
        result = self._generate(output=self.root / "writers.html")
        html = Path(result["output_path"]).read_text(encoding="utf-8")
        self.assertIn("33,417", html)
        self.assertEqual(result["validation"]["daily_svg"]["inbound-data"]["bar_count"], 62)

    def test_validation_must_pass_before_output_exists(self) -> None:
        self.master.write_text(_master_template().replace("weekly-overview", "missing-overview"), encoding="utf-8")
        output = self.root / "invalid.html"
        with self.assertRaises(KongtongMonthlyReportGenerationError):
            self._generate(output=output)
        self.assertFalse(output.exists())

    def test_generation_failure_does_not_overwrite_existing_file(self) -> None:
        output = self.root / "existing.html"
        output.write_text("keep-me", encoding="utf-8")
        with self.assertRaisesRegex(KongtongMonthlyReportGenerationError, "禁止覆盖"):
            self._generate(output=output)
        self.assertEqual(output.read_text(encoding="utf-8"), "keep-me")

    def test_source_artifact_trace_contains_versions_and_sha256(self) -> None:
        traces = self._generate(output=self.root / "trace.html")["source_artifacts"]
        self.assertEqual(set(traces), {"data_cleaning", "hot_intent", "unknown_issue", "previous_html"})
        for name in traces:
            self.assertRegex(str(traces[name]["data_sha256"] if name != "previous_html" else traces[name]["sha256"]), r"^[0-9a-f]{64}$")

    def test_excluded_intent_leaves_the_report_but_stays_in_the_analysis_scope(self) -> None:
        result = self._generate(output=self.root / "intents.html")
        hot = result["report_data"]["hot_intent"]
        # 分析口径保留全部 43 项；报告口径剔除“请求人工协助”（rank21，命中 80）
        self.assertEqual(hot["analysis_valid_intent_count"], 43)
        self.assertEqual(hot["valid_intent_count"], 42)
        self.assertEqual(hot["report_excluded_hit_count"], 80)
        self.assertEqual(
            hot["total_hit_count"] + hot["report_excluded_hit_count"],
            hot["analysis_total_hit_count"],
        )
        self.assertEqual(hot["long_tail_count"], 22)
        html = Path(result["output_path"]).read_text(encoding="utf-8")
        self.assertNotIn("请求人工协助", html)

    def test_tongren_is_not_routed_through_kongtong_generator(self) -> None:
        with self.assertRaisesRegex(KongtongMonthlyReportGenerationError, "仅支持崆峒胜境"):
            generate_kongtong_monthly_report(customer_id="tongren", period_key="2026-08", reports_directory=self.reports, output_path=self.root / "tongren.html", store=self.store)

    def test_historical_fixture_requires_explicit_validation_entry(self) -> None:
        fixture = self.root / "崆峒胜境_知识库未覆盖问题_2026年8月.xlsx"
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "知识库未覆盖问题"
        sheet.append(["序号", "分类", "游客自然问法", "回复答案"])
        sheet.append([1, "门票", "怎么买票？", None])
        workbook.save(fixture)
        directory = self.store.cycle_directory("kongtong", "2026-08")
        (directory / UNKNOWN_ISSUE_FINAL_DATA_FILENAME).unlink()
        result = generate_kongtong_monthly_report_from_historical_fixture(
            customer_id="kongtong", period_key="2026-08", reports_directory=self.reports,
            unknown_issue_excel=fixture, output_path=self.root / "fixture.html", store=self.store,
        )
        self.assertEqual(result["source_artifacts"]["unknown_issue"]["status"], "fixture")
        self.assertEqual(result["report_data"]["unknown_issue"]["count"], 1)

    def test_result_object_contains_identity_template_validation_and_sources(self) -> None:
        result = self._generate(output=self.root / "result.html")
        self.assertEqual(result["customer_id"], "kongtong")
        self.assertEqual(result["period_key"], "2026-08")
        self.assertEqual(result["template_month"], "2026-07")
        self.assertTrue(result["validation"]["checks"])
        self.assertEqual(result["validation"]["errors"], [])


if __name__ == "__main__":
    unittest.main()
