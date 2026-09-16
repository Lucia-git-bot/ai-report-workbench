from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from app.config.clients import CLIENT_CONFIGS, canonical_customer_id, get_client_config
from app.services.hot_intent_engine_adapter import (
    SUPPORTED_ROUTES,
    UnsupportedIntentRouteError,
    analyze_and_export,
    to_workbench_response,
)
from app.services.intent_engine import analyze
from tests.test_hot_intent_api import multipart_body, request


HISTORICAL_CASES = (
    {
        "client": "haichang",
        "period": "2026-06",
        "current": Path(r"D:\B月报&周报\海昌\7月\本月热门意图（6月）.xlsx"),
        "previous": Path(r"D:\B月报&周报\海昌\7月\上个月的热门意图（5月）.xlsx"),
        "reference": Path(r"D:\B月报&周报\海昌\7月\海昌乐园AI数据-6月.xlsx"),
        "total": 3557,
        "tail": 750,
    },
    {
        "client": "lingshan",
        "period": "2026-07",
        "current": Path(r"D:\B月报&周报\灵山\7月意图\本月热门意图（7月）.xlsx"),
        "previous": Path(r"D:\B月报&周报\灵山\7月意图\上个月的热门意图（6月）.xlsx"),
        "reference": Path(r"D:\B月报&周报\灵山\7月意图\灵山AI数据-2026.7.xlsx"),
        "total": 2092,
        "tail": 116,
    },
    {
        "client": "nianhuawan",
        "period": "2026-07",
        "current": Path(r"D:\B月报&周报\拈花湾\8月\本月热门意图（7月）.xlsx"),
        "previous": Path(r"D:\B月报&周报\拈花湾\8月\上个月的热门意图(6月）.xlsx"),
        "reference": Path(r"D:\B月报&周报\拈花湾\8月\拈花湾AI数据-7月.xlsx"),
        "total": 1163,
        "tail": 188,
    },
)
KONGTONG_CURRENT = Path(r"D:\B月报&周报\崆峒胜境\8月\崆峒胜境本月热门意图.xlsx")
KONGTONG_PREVIOUS = Path(r"D:\B月报&周报\崆峒胜境\8月\崆峒胜境上月热门意图.xlsx")
KONGTONG_REFERENCE = Path(r"D:\工作文件\崆峒胜境本期热门意图--新 (4).xlsx")


def create_intent_workbook(path: Path, rows: list[list[object]]) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "问题"
    sheet.append(["场景名称", "意图名称", "命中次数"])
    for row in rows:
        sheet.append(row)
    workbook.save(path)
    workbook.close()


def read_historical_rows(path: Path) -> tuple[list[tuple[str, float, float, str]], tuple[float, float, str]]:
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = workbook["TOP20意图"]
        header_row = None
        columns: dict[str, int] = {}
        for row_index in range(1, 10):
            values = [sheet.cell(row_index, column).value for column in range(1, 12)]
            if "序号" in values and "意图名称" in values:
                header_row = row_index
                columns = {
                    str(value).strip(): index + 1
                    for index, value in enumerate(values)
                    if value is not None
                }
                break
        if header_row is None:
            raise AssertionError(f"未找到历史排行表头：{path}")
        rows = []
        tail = None
        for row_index in range(header_row + 1, sheet.max_row + 1):
            name = sheet.cell(row_index, columns["意图名称"]).value
            if not name:
                continue
            record = (
                str(name).strip(),
                float(sheet.cell(row_index, columns["咨询次数"]).value),
                float(sheet.cell(row_index, columns["咨询占比"]).value),
                str(sheet.cell(row_index, columns["排名环比变化"]).value or "").strip(),
            )
            if record[0] == "其他长尾部分":
                tail = (record[1], record[2], record[3])
                break
            rows.append(record)
        if tail is None:
            raise AssertionError(f"未找到历史长尾：{path}")
        return rows[:20], tail
    finally:
        workbook.close()


class ScenicClientConfigTests(unittest.TestCase):
    def test_all_original_client_profiles_are_migrated(self) -> None:
        self.assertEqual(set(CLIENT_CONFIGS), {"haichang", "lingshan", "nianhuawan", "nishan", "kongtong"})
        lingshan = get_client_config("lingshan")
        self.assertEqual(lingshan.excluded_intents_extra, frozenset({"表明官方客服身份"}))
        self.assertEqual(lingshan.tie_break_rule, "standard")
        self.assertEqual(lingshan.display_mode, "top20_with_long_tail")
        self.assertTrue(lingshan.show_statistics_row)
        nianhuawan = get_client_config("nianhuawan")
        self.assertEqual(
            nianhuawan.excluded_intents_extra,
            frozenset({"其他-呼叫转移", "表明官方客服身份"}),
        )
        haichang = get_client_config("haichang")
        self.assertEqual(haichang.tie_break_rule, "original_order")
        self.assertEqual(haichang.intent_aliases, {"咨询门票票价": ("咨询票价",)})
        self.assertTrue(get_client_config("haichang", "2026-06").knowledge_base_change_note)
        self.assertEqual(get_client_config("nishan").excluded_intents_extra, frozenset())

    def test_legacy_customer_ids_resolve_to_one_canonical_id(self) -> None:
        self.assertEqual(canonical_customer_id("haichang-group"), "haichang")
        self.assertEqual(canonical_customer_id("kongtong-scenic-area"), "kongtong")
        self.assertEqual(canonical_customer_id("tongren"), "tongren-hospital")
        self.assertEqual(get_client_config("haichang-group").client_id, "haichang")

    def test_all_migrated_scenic_monthly_routes_are_enabled(self) -> None:
        self.assertEqual(
            SUPPORTED_ROUTES,
            frozenset({
                ("lingshan", "monthly"),
                ("nianhuawan", "monthly"),
                ("haichang", "monthly"),
                ("nishan", "monthly"),
                ("kongtong", "monthly"),
            }),
        )


class ScenicAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_directory.name)
        self.current = self.root / "current.xlsx"
        self.previous = self.root / "previous.xlsx"
        create_intent_workbook(
            self.current,
            [
                ["有效场景", "景区开放时间", 10],
                ["有效场景", "表明官方客服身份", 99],
                ["有效场景", "交通路线", 5],
            ],
        )
        create_intent_workbook(
            self.previous,
            [["有效场景", "交通路线", 8], ["有效场景", "景区开放时间", 7]],
        )

    def tearDown(self) -> None:
        self.temp_directory.cleanup()

    def test_adapter_delegates_to_original_engine_and_exporter(self) -> None:
        with patch("app.services.hot_intent_engine_adapter.analyze", wraps=analyze) as engine:
            with patch("app.services.hot_intent_engine_adapter.export_analysis") as exporter:
                result, output = analyze_and_export(
                    self.current,
                    self.previous,
                    customer_id="lingshan",
                    report_type="monthly",
                    period_key="2026-07",
                    output_directory=self.root,
                    current_filename="本月热门意图（7月）.xlsx",
                )
        engine.assert_called_once()
        exporter.assert_called_once_with(result, output)
        self.assertEqual(result.client_id, "lingshan")
        self.assertEqual(output.name, "灵山--意图分析结果--7月.xlsx")

    def test_all_ordinary_scenic_clients_share_the_same_adapter_route(self) -> None:
        for customer_id in ("lingshan", "nianhuawan", "haichang", "nishan", "haichang-group"):
            with self.subTest(customer_id=customer_id):
                result, output = analyze_and_export(
                    self.current,
                    self.previous,
                    customer_id=customer_id,
                    report_type="monthly",
                    period_key="2026-07",
                    output_directory=self.root,
                )
                self.assertTrue(output.is_file())
                self.assertEqual(result.client_id, canonical_customer_id(customer_id))

    def test_adapter_rejects_non_monthly_or_non_configured_routes(self) -> None:
        with self.assertRaises(UnsupportedIntentRouteError):
            analyze_and_export(
                self.current,
                self.previous,
                customer_id="lingshan",
                report_type="weekly",
                period_key="2026-07",
                output_directory=self.root,
            )

    def test_lingshan_rules_and_workbench_response_are_preserved(self) -> None:
        result = analyze(self.current, self.previous, "lingshan", "2026-07")
        payload = to_workbench_response(result)
        self.assertEqual(payload["engine"], "scenic_monthly")
        self.assertEqual(payload["summary"]["total_hit_count"], 15)
        self.assertEqual(payload["summary"]["intent_count"], 2)
        self.assertNotIn("表明官方客服身份", [row["intent_name"] for row in payload["top_twenty"]])
        self.assertIsNotNone(payload["long_tail"])

    def test_original_excel_export_format_is_used(self) -> None:
        result, output = analyze_and_export(
            self.current,
            self.previous,
            customer_id="lingshan",
            report_type="monthly",
            period_key="2026-07",
            output_directory=self.root,
        )
        workbook = load_workbook(output, data_only=False)
        try:
            self.assertEqual(workbook.sheetnames, ["Top 意图排行"])
            sheet = workbook["Top 意图排行"]
            self.assertEqual(sheet["A1"].value, result.title)
            self.assertEqual(sheet["A2"].value, "清洗后总命中次数：15    有效意图数：2")
            self.assertEqual(tuple(sheet.cell(3, column).value for column in range(1, 6)),
                             ("序号", "意图名称", "咨询次数", "咨询占比", "排名环比变化"))
        finally:
            workbook.close()

    def test_api_routes_lingshan_monthly_without_report_cycle(self) -> None:
        body, content_type = multipart_body(
            {"customer_id": "lingshan", "report_type": "monthly", "period_key": "2026-07"},
            {
                "current_file": ("current.xlsx", self.current.read_bytes()),
                "previous_file": ("previous.xlsx", self.previous.read_bytes()),
            },
        )
        status_code, _, response_body = request(
            "POST", "/api/v1/hot-intent/analyze", body=body, content_type=content_type
        )
        self.assertEqual(status_code, 200)
        payload = json.loads(response_body)
        self.assertEqual(payload["engine"], "scenic_monthly")
        self.assertEqual(payload["client_id"], "lingshan")
        self.assertEqual(payload["report_type"], "monthly")
        self.assertNotIn("cycle_binding", payload)
        download_status, headers, _ = request("GET", payload["download_url"])
        self.assertEqual(download_status, 200)
        self.assertIn("7%E6%9C%88.xlsx", headers["content-disposition"])

    def test_api_routes_all_ordinary_scenic_clients_without_customer_branches(self) -> None:
        for requested_id, expected_id in (
            ("nianhuawan", "nianhuawan"),
            ("haichang", "haichang"),
            ("haichang-group", "haichang"),
            ("nishan", "nishan"),
        ):
            with self.subTest(customer_id=requested_id):
                body, content_type = multipart_body(
                    {"customer_id": requested_id, "report_type": "monthly", "period_key": "2026-08"},
                    {
                        "current_file": ("current.xlsx", self.current.read_bytes()),
                        "previous_file": ("previous.xlsx", self.previous.read_bytes()),
                    },
                )
                status_code, _, response_body = request(
                    "POST", "/api/v1/hot-intent/analyze", body=body, content_type=content_type
                )
                self.assertEqual(status_code, 200)
                payload = json.loads(response_body)
                self.assertEqual(payload["client_id"], expected_id)
                self.assertEqual(payload["engine"], "scenic_monthly")

    def test_api_routes_kongtong_through_the_same_monthly_adapter(self) -> None:
        body, content_type = multipart_body(
            {"customer_id": "kongtong", "report_type": "monthly", "period_key": "2026-08"},
            {
                "current_file": ("current.xlsx", self.current.read_bytes()),
                "previous_file": ("previous.xlsx", self.previous.read_bytes()),
            },
        )
        status_code, _, response_body = request(
            "POST", "/api/v1/hot-intent/analyze", body=body, content_type=content_type
        )
        self.assertEqual(status_code, 200)
        payload = json.loads(response_body)
        self.assertEqual(payload["client_id"], "kongtong")
        self.assertEqual(payload["display_mode"], "full_list")
        self.assertIsNone(payload["long_tail"])

    def test_nishan_technical_flow_uses_only_its_own_config(self) -> None:
        result, output = analyze_and_export(
            self.current,
            self.previous,
            customer_id="nishan",
            report_type="monthly",
            period_key="2026-08",
            output_directory=self.root,
        )
        self.assertEqual(result.current.total_hit_count, 114)
        self.assertIn("表明官方客服身份", [item.intent_name for item in result.top20])
        self.assertEqual(result.output_filename, "尼山--意图分析结果--8月.xlsx")
        self.assertTrue(output.is_file())

    def test_three_verified_clients_match_historical_results(self) -> None:
        for case in HISTORICAL_CASES:
            required = [case[key] for key in ("current", "previous", "reference")]
            if not all(path.is_file() for path in required):
                self.skipTest(f"历史回归文件不可用：{required}")
            with self.subTest(client=case["client"]):
                result = analyze(case["current"], case["previous"], case["client"], case["period"])
                expected_rows, expected_tail = read_historical_rows(case["reference"])
                self.assertEqual(result.current.total_hit_count, case["total"])
                self.assertEqual(result.long_tail.hit_count, case["tail"])
                self.assertEqual(
                    [(item.intent_name, float(item.hit_count), item.rank_change) for item in result.top20],
                    [(name, count, change) for name, count, _, change in expected_rows],
                )
                for item, expected in zip(result.top20, expected_rows):
                    self.assertAlmostEqual(float(item.share), expected[2], places=12)
                self.assertAlmostEqual(float(result.long_tail.share), expected_tail[1], places=12)

    @unittest.skipUnless(
        KONGTONG_CURRENT.is_file() and KONGTONG_PREVIOUS.is_file() and KONGTONG_REFERENCE.is_file(),
        "崆峒历史回归文件在当前环境中不可用",
    )
    def test_kongtong_full_list_matches_historical_baseline(self) -> None:
        result = analyze(KONGTONG_CURRENT, KONGTONG_PREVIOUS, "kongtong", "2026-08")
        workbook = load_workbook(KONGTONG_REFERENCE, read_only=True, data_only=True)
        try:
            sheet = workbook[workbook.sheetnames[0]]
            expected = [
                (sheet.cell(row, 2).value, sheet.cell(row, 3).value)
                for row in range(4, 44)
                if sheet.cell(row, 2).value not in {"其他-量词", "OTA平台客服来电"}
            ]
        finally:
            workbook.close()

        self.assertEqual(result.current.total_hit_count, 6263)
        self.assertEqual(result.current.intent_count, 38)
        self.assertEqual(result.display_mode, "full_list")
        self.assertEqual(len(result.top20), 38)
        self.assertIsNone(result.long_tail)
        self.assertEqual(
            [(item.intent_name, float(item.hit_count)) for item in result.top20],
            [(name, float(count)) for name, count in expected],
        )
        for item in result.top20:
            self.assertAlmostEqual(float(item.share), float(item.hit_count / 6263), places=12)
        self.assertTrue(all(item.rank_change == "" for item in result.top20[20:]))
        self.assertNotIn("其他-量词", [item.intent_name for item in result.top20])
        self.assertNotIn("OTA平台客服来电", [item.intent_name for item in result.top20])

        with tempfile.TemporaryDirectory() as temp_dir:
            _, output = analyze_and_export(
                KONGTONG_CURRENT,
                KONGTONG_PREVIOUS,
                customer_id="kongtong",
                report_type="monthly",
                period_key="2026-08",
                output_directory=temp_dir,
            )
            exported = load_workbook(output, read_only=True, data_only=True)
            try:
                output_sheet = exported["Top 意图排行"]
                output_names = [
                    output_sheet.cell(row, 2).value
                    for row in range(4, 4 + len(result.top20))
                ]
                self.assertEqual(output_names, [item.intent_name for item in result.top20])
                self.assertNotIn("其他长尾部分", output_names)
            finally:
                exported.close()


class ScenicFrontendContractTests(unittest.TestCase):
    def test_monthly_mode_uses_workspace_context_and_month_copy(self) -> None:
        root = Path(__file__).resolve().parents[1]
        page = (root / "app" / "static" / "index.html").read_text(encoding="utf-8")
        script = (root / "app" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="hot-intent-period-key"', page)
        self.assertIn("function isMultiClientMonthlyMode()", script)
        self.assertIn('workspaceState.reportType === "monthly"', script)
        self.assertIn('workspaceState.features.has("hot_intent")', script)
        self.assertNotIn('workspaceState.customerId === "lingshan"', script)
        self.assertNotIn("workspaceState.features.size === 1", script)
        self.assertIn('const contextKey = `${workspaceState.customerId}:${workspaceState.reportType}`', script)
        self.assertIn("state.current = null", script)
        self.assertIn("state.previous = null", script)
        self.assertIn('formData.append("customer_id", workspaceState.customerId)', script)
        self.assertIn('formData.append("report_type", workspaceState.reportType)', script)
        self.assertIn('formData.append("period_key", state.periodKey)', script)
        self.assertIn('monthly ? "本月热门意图"', script)
        self.assertIn('monthly ? "上月热门意图"', script)

    def test_home_scope_visual_hierarchy_matches_requested_sizes(self) -> None:
        styles = (Path(__file__).resolve().parents[1] / "app" / "static" / "styles.css").read_text(encoding="utf-8")
        self.assertIn("font-size: 25px", styles)
        self.assertIn("font-size: 16px; line-height: 1.55", styles)
        self.assertIn("height: 62px", styles)
        self.assertIn("font-size: 19px", styles)


if __name__ == "__main__":
    unittest.main()
