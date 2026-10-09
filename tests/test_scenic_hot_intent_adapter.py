from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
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
from app.services.intent_engine import aggregate_and_rank, analyze, read_problem_rows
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
CHANGSHA_CURRENT = Path(r"D:\B月报&周报\湘江集团\冰雪世界\9月\本月热门意图.xlsx")
CHANGSHA_PREVIOUS = Path(r"D:\B月报&周报\湘江集团\冰雪世界\9月\上月热门意图.xlsx")
CHANGSHA_MONTH = "2026-09"
OCEAN_KINGDOM_CURRENT = Path(r"D:\B月报&周报\湘江集团\海洋王国\9月\本月热门意图.xlsx")
OCEAN_KINGDOM_PREVIOUS = Path(r"D:\B月报&周报\湘江集团\海洋王国\9月\上月热门意图.xlsx")
OCEAN_KINGDOM_MONTH = "2026-09"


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
        self.assertEqual(
            set(CLIENT_CONFIGS),
            {
                "haichang",
                "lingshan",
                "nianhuawan",
                "nishan",
                "kongtong",
                "changsha-ice-world",
                "ocean-kingdom",
            },
        )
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
                ("changsha-ice-world", "monthly"),
                ("ocean-kingdom", "monthly"),
            }),
        )


class ChangshaIceWorldConfigTests(unittest.TestCase):
    """长沙冰雪世界专属配置：继承公共规则，仅追加本客户排除项。"""

    def setUp(self) -> None:
        self.temp_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_directory.name)

    def tearDown(self) -> None:
        self.temp_directory.cleanup()

    def test_config_inherits_shared_rules_and_only_adds_own_exclusions(self) -> None:
        config = get_client_config("changsha-ice-world")
        self.assertEqual(config.client_id, "changsha-ice-world")
        self.assertEqual(config.client_name, "长沙冰雪世界")
        self.assertIsNone(config.excluded_intents_override)
        self.assertEqual(
            config.excluded_intents_extra,
            frozenset(
                {
                    "意图-第三方平台",
                    "意图-官方平台",
                    "OTA平台进线优化（勿动）",
                    "意图-肯定答复",
                    "聊天-问候",
                }
            ),
        )
        self.assertEqual(
            config.protected_intents,
            frozenset({"请求投诉", "取消/更改/退款订单", "冰雪世界营业时间"}),
        )
        self.assertEqual(config.tie_break_rule, "standard")
        self.assertEqual(config.display_mode, "top20_with_long_tail")
        self.assertEqual(config.ranking_change_limit, 20)

    def test_customer_id_and_monthly_route_are_registered(self) -> None:
        self.assertEqual(canonical_customer_id("changsha-ice-world"), "changsha-ice-world")
        self.assertEqual(get_client_config("changsha-ice-world").client_id, "changsha-ice-world")
        self.assertIn(("changsha-ice-world", "monthly"), SUPPORTED_ROUTES)

    def test_confirmed_exclusions_and_kept_intents(self) -> None:
        current = self.root / "current.xlsx"
        previous = self.root / "previous.xlsx"
        create_intent_workbook(
            current,
            [
                ["有效场景", "转接人工", 50],
                ["有效场景", "聊天-问候", 40],
                ["有效场景", "OTA平台客服来电", 30],
                ["有效场景", "意图-第三方平台", 20],
                ["有效场景", "意图-官方平台", 10],
                ["有效场景", "OTA平台进线优化（勿动）", 5],
                ["有效场景", "意图-肯定答复", 4],
                ["有效场景", "请求投诉", 7],
                ["有效场景", "取消/更改/退款订单", 3],
                ["有效场景", "冰雪世界营业时间", 2],
            ],
        )
        create_intent_workbook(previous, [["有效场景", "请求投诉", 7]])
        result = analyze(current, previous, "changsha-ice-world", "2026-08")

        self.assertEqual(
            [item.intent_name for item in result.top20],
            ["请求投诉", "取消/更改/退款订单", "冰雪世界营业时间"],
        )
        self.assertEqual(result.current.total_hit_count, 12)
        for excluded in ("转接人工", "聊天-问候", "OTA平台客服来电", "意图-第三方平台", "意图-官方平台"):
            with self.subTest(excluded=excluded):
                self.assertNotIn(excluded, [item.intent_name for item in result.top20])
        self.assertNotIn("意图-肯定答复", [item.intent_name for item in result.top20])

    def test_extra_exclusion_applies_to_both_periods_and_all_aggregates(self) -> None:
        current = self.root / "current.xlsx"
        previous = self.root / "previous.xlsx"
        create_intent_workbook(
            current,
            [
                ["有效场景", "意图-肯定答复", 100],
                ["有效场景", "请求投诉", 7],
                ["有效场景", "冰雪世界营业时间", 2],
            ],
        )
        create_intent_workbook(
            previous,
            [
                ["有效场景", "意图-肯定答复", 60],
                ["有效场景", "请求投诉", 7],
            ],
        )
        result = analyze(current, previous, "changsha-ice-world", "2026-08")

        # 不参与有效意图数、总命中次数、占比与排名
        self.assertEqual(
            [item.intent_name for item in result.top20],
            ["请求投诉", "冰雪世界营业时间"],
        )
        self.assertEqual(result.current.total_hit_count, 9)
        self.assertEqual(result.current.intent_count, 2)
        self.assertAlmostEqual(float(result.top20[0].share), 7 / 9, places=12)
        self.assertEqual(result.long_tail.hit_count, 0)
        self.assertEqual(
            [(item.rank, item.rank_change) for item in result.top20],
            [(1, "—"), (2, "新上榜")],
        )
        # 上月同样执行该排除规则：被排除意图不进入上期排名基准
        self.assertEqual(
            [item.intent_name for item in result.previous.intents],
            ["请求投诉"],
        )

    def test_equal_hit_counts_prefer_non_empty_scene_then_original_order(self) -> None:
        current = self.root / "current.xlsx"
        previous = self.root / "previous.xlsx"
        create_intent_workbook(
            current,
            [
                ["", "请求投诉", 5],
                ["有效场景", "冰雪世界营业时间", 5],
                ["", "取消/更改/退款订单", 5],
            ],
        )
        create_intent_workbook(previous, [["有效场景", "请求投诉", 5]])
        result = analyze(current, previous, "changsha-ice-world", "2026-08")
        self.assertEqual(
            [item.intent_name for item in result.top20],
            ["冰雪世界营业时间", "请求投诉", "取消/更改/退款订单"],
        )

    def test_display_is_top20_plus_long_tail_and_title_uses_client_name(self) -> None:
        current = self.root / "current.xlsx"
        previous = self.root / "previous.xlsx"
        rows = [["有效场景", f"冰雪世界场景意图{index:02d}", 100 - index] for index in range(1, 23)]
        create_intent_workbook(current, rows)
        create_intent_workbook(previous, rows)
        result = analyze(current, previous, "changsha-ice-world", "2026-08")

        self.assertEqual(len(result.top20), 20)
        self.assertEqual([item.rank for item in result.top20], list(range(1, 21)))
        self.assertTrue(all(item.rank_change for item in result.top20))
        self.assertIsNotNone(result.long_tail)
        self.assertEqual(result.long_tail.intent_name, "其他长尾部分")
        self.assertEqual(result.long_tail.hit_count, (100 - 21) + (100 - 22))
        self.assertEqual(result.title, "2026年8月长沙冰雪世界来电问题意图分析 TOP20")

    def test_own_exclusions_do_not_change_other_clients(self) -> None:
        current = self.root / "current.xlsx"
        create_intent_workbook(
            current,
            [
                ["有效场景", "聊天-问候", 4],
                ["有效场景", "意图-肯定答复", 3],
                ["有效场景", "意图-官方平台", 2],
            ],
        )
        haichang = analyze(current, current, "haichang", "2026-08")
        self.assertEqual(
            [item.intent_name for item in haichang.top20],
            ["聊天-问候", "意图-肯定答复", "意图-官方平台"],
        )

    def test_api_routes_changsha_monthly_through_the_shared_adapter(self) -> None:
        current = self.root / "current.xlsx"
        previous = self.root / "previous.xlsx"
        create_intent_workbook(current, [["有效场景", "冰雪世界营业时间", 9]])
        create_intent_workbook(previous, [["有效场景", "冰雪世界营业时间", 9]])
        body, content_type = multipart_body(
            {
                "customer_id": "changsha-ice-world",
                "report_type": "monthly",
                "period_key": "2026-08",
            },
            {
                "current_file": ("current.xlsx", current.read_bytes()),
                "previous_file": ("previous.xlsx", previous.read_bytes()),
            },
        )
        status_code, _, response_body = request(
            "POST", "/api/v1/hot-intent/analyze", body=body, content_type=content_type
        )
        self.assertEqual(status_code, 200)
        payload = json.loads(response_body)
        self.assertEqual(payload["engine"], "scenic_monthly")
        self.assertEqual(payload["client_id"], "changsha-ice-world")
        self.assertEqual(payload["client_name"], "长沙冰雪世界")
        self.assertEqual(payload["display_mode"], "top20_with_long_tail")
        self.assertIsNone(payload.get("cycle_binding"))


class ChangshaIceWorldRealDataRegressionTests(unittest.TestCase):
    """真实月度文件回归：意图-肯定答复必须被排除到所有统计口径之外。"""

    @unittest.skipUnless(
        CHANGSHA_CURRENT.is_file() and CHANGSHA_PREVIOUS.is_file(),
        "长沙冰雪世界真实源文件在当前环境中不可用",
    )
    def test_positive_reply_intent_is_excluded_in_both_periods_and_export(self) -> None:
        config = get_client_config("changsha-ice-world")
        current_rows = read_problem_rows(CHANGSHA_CURRENT)
        previous_rows = read_problem_rows(CHANGSHA_PREVIOUS)

        matched = [row for row in current_rows if row.intent_name == "意图-肯定答复"]
        self.assertEqual(len(matched), 1)
        self.assertEqual(float(sum(row.hit_count for row in matched)), 3)
        self.assertEqual(
            [row for row in previous_rows if row.intent_name == "意图-肯定答复"], []
        )

        # 去掉这一条排除项时，该意图会以 3 次命中原样进入榜单（即用户看到的旧结果）。
        without_rule = replace(
            config, excluded_intents_extra=config.excluded_intents_extra - {"意图-肯定答复"}
        )
        baseline = aggregate_and_rank(current_rows, without_rule)
        excluded_hits = sum(row.hit_count for row in matched)
        baseline_entry = next(
            item for item in baseline.intents if item.intent_name == "意图-肯定答复"
        )
        self.assertEqual(baseline_entry.hit_count, excluded_hits)
        self.assertLessEqual(baseline_entry.rank, 20)
        baseline_tail_hits = baseline.total_hit_count - sum(
            item.hit_count for item in baseline.intents[:20]
        )

        result = analyze(CHANGSHA_CURRENT, CHANGSHA_PREVIOUS, "changsha-ice-world", CHANGSHA_MONTH)
        names = [item.intent_name for item in result.current.intents]
        self.assertNotIn("意图-肯定答复", names)
        self.assertNotIn("意图-肯定答复", [item.intent_name for item in result.top20])
        self.assertEqual(
            baseline.total_hit_count - result.current.total_hit_count,
            excluded_hits,
        )
        self.assertEqual(baseline_tail_hits - result.long_tail.hit_count, excluded_hits)

        with tempfile.TemporaryDirectory() as temp_dir:
            _, output = analyze_and_export(
                CHANGSHA_CURRENT,
                CHANGSHA_PREVIOUS,
                customer_id="changsha-ice-world",
                report_type="monthly",
                period_key=CHANGSHA_MONTH,
                output_directory=temp_dir,
            )
            workbook = load_workbook(output, read_only=True, data_only=True)
            try:
                sheet = workbook[workbook.sheetnames[0]]
                exported = [
                    sheet.cell(row, 2).value for row in range(1, sheet.max_row + 1)
                ]
            finally:
                workbook.close()
        self.assertNotIn("意图-肯定答复", exported)
        self.assertIn("其他长尾部分", exported)

    def test_shipped_config_keeps_the_rule_for_this_client_only(self) -> None:
        self.assertIn("意图-肯定答复", get_client_config("changsha-ice-world").excluded_intents_extra)
        for other_client in ("haichang", "lingshan", "nianhuawan", "nishan", "kongtong"):
            with self.subTest(client=other_client):
                other = get_client_config(other_client)
                self.assertNotIn("意图-肯定答复", other.excluded_intents_extra)
                self.assertNotIn("意图-肯定答复", other.protected_intents)


OCEAN_KINGDOM_EXCLUDED = (
    "意图-肯定答复",
    "意图-否定答复",
    "其他-量词",
    "意图-第三方平台",
    "身份质疑",
    "转接总机",
    "其他-时间",
)


class OceanKingdomConfigTests(unittest.TestCase):
    """海洋王国专属配置：公共规则不变，仅追加本客户已确认的七项排除。"""

    def setUp(self) -> None:
        self.temp_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_directory.name)

    def tearDown(self) -> None:
        self.temp_directory.cleanup()

    def _write_inputs(self) -> tuple[Path, Path]:
        current = self.root / "本月热门意图.xlsx"
        previous = self.root / "上月热门意图.xlsx"
        create_intent_workbook(
            current,
            [
                ["", "意图-肯定答复", 74],
                ["", "意图-否定答复", 7],
                ["更多问题", "其他-量词", 5],
                ["", "意图-第三方平台", 3],
                ["", "身份质疑", 4],
                ["转接问题", "转接总机", 1],
                ["更多问题", "其他-时间", 2],
                ["转接问题", "转接人工", 2194],
                ["聊天互动", "聊天-是否为机器人", 99],
                ["", "", 12],
                ["有效场景", "空命中意图", None],
                ["有效场景", "零命中意图", 0],
                ["服务相关", "请求投诉", 25],
                ["咨询相关", "咨询物品遗失", 29],
                ["", "海洋王国营业时间", 29],
                ["", "请求维修设备", 17],
                ["", "请求人工协助", 6],
            ],
        )
        create_intent_workbook(
            previous,
            [
                ["", "意图-肯定答复", 34],
                ["", "意图-否定答复", 3],
                ["更多问题", "其他-量词", 1],
                ["", "意图-第三方平台", 3],
                ["", "身份质疑", 1],
                ["转接问题", "转接总机", 1],
                ["更多问题", "其他-时间", 1],
                ["转接问题", "转接人工", 668],
                ["聊天互动", "聊天-问候", 212],
                ["服务相关", "请求投诉", 25],
                ["咨询相关", "咨询物品遗失", 20],
            ],
        )
        return current, previous

    def test_config_adds_only_its_own_exclusions(self) -> None:
        config = get_client_config("ocean-kingdom")
        self.assertEqual(config.client_id, "ocean-kingdom")
        self.assertEqual(config.client_name, "海洋王国")
        self.assertIsNone(config.excluded_intents_override)
        self.assertEqual(config.excluded_intents_extra, frozenset(OCEAN_KINGDOM_EXCLUDED))
        self.assertEqual(config.tie_break_rule, "standard")
        self.assertEqual(config.display_mode, "top20_with_long_tail")
        self.assertEqual(config.ranking_change_limit, 20)
        self.assertFalse(config.show_statistics_row)
        self.assertEqual(canonical_customer_id("ocean-kingdom"), "ocean-kingdom")
        self.assertIn(("ocean-kingdom", "monthly"), SUPPORTED_ROUTES)

    def test_exclusions_leave_totals_ranks_shares_and_long_tail(self) -> None:
        current, previous = self._write_inputs()
        result = analyze(current, previous, "ocean-kingdom", "2026-09")

        # 74+7+5+3+4+1+2 全部排除；场景聊天互动、公共排除、空值与零命中按基础规则删除
        self.assertEqual(result.current.intent_count, 5)
        self.assertEqual(result.current.total_hit_count, 106)
        self.assertEqual(
            [item.intent_name for item in result.top20],
            ["咨询物品遗失", "海洋王国营业时间", "请求投诉", "请求维修设备", "请求人工协助"],
        )
        # 同为29次命中时，场景非空的“咨询物品遗失”排在前面
        self.assertEqual(
            [float(item.share) for item in result.top20],
            [29 / 106, 29 / 106, 25 / 106, 17 / 106, 6 / 106],
        )
        self.assertEqual(result.long_tail.hit_count, 0)
        # 已排除意图不进入长尾汇总
        self.assertEqual(
            sum(item.hit_count for item in result.top20) + result.long_tail.hit_count,
            result.current.total_hit_count,
        )
        for name in OCEAN_KINGDOM_EXCLUDED:
            with self.subTest(excluded=name):
                self.assertNotIn(name, [item.intent_name for item in result.current.intents])
                self.assertNotIn(name, [item.intent_name for item in result.previous.intents])
        # 上月仅提供原始文件：按同一规则重新清洗后作为排名基准
        self.assertEqual(
            [item.intent_name for item in result.previous.intents],
            ["请求投诉", "咨询物品遗失"],
        )

    def test_kept_business_intents_and_summary_text(self) -> None:
        current, previous = self._write_inputs()
        result = analyze(current, previous, "ocean-kingdom", "2026-09")

        for kept in ("请求投诉", "请求维修设备", "咨询物品遗失", "海洋王国营业时间"):
            with self.subTest(kept=kept):
                self.assertIn(kept, [item.intent_name for item in result.top20])
        changes = {item.intent_name: item.rank_change for item in result.top20}
        self.assertEqual(changes["咨询物品遗失"], "↑1")
        self.assertEqual(changes["请求投诉"], "↓2")
        self.assertEqual(changes["海洋王国营业时间"], "新上榜")
        self.assertEqual(
            result.summary_lines,
            (
                "数据汇总：",
                "本月排名 Top3 的咨询意图为“咨询物品遗失”、“海洋王国营业时间”、“请求投诉”",
                "1）其中“咨询物品遗失”等咨询意图，环比上月排名有所上升",
                "2）“请求投诉”等咨询意图，环比上月排名有所下降",
                "PS：详细信息请见左侧表格",
            ),
        )

    def test_export_uses_confirmed_filename_and_excludes_nothing_else(self) -> None:
        current, previous = self._write_inputs()
        with tempfile.TemporaryDirectory() as output_dir:
            result, output = analyze_and_export(
                current,
                previous,
                customer_id="ocean-kingdom",
                report_type="monthly",
                period_key="2026-09",
                output_directory=output_dir,
            )
            self.assertEqual(output.name, "海洋王国--意图分析结果--9月.xlsx")
            workbook = load_workbook(output, read_only=True, data_only=True)
            try:
                self.assertEqual(workbook.sheetnames, ["Top 意图排行"])
                sheet = workbook["Top 意图排行"]
                title = sheet["A1"].value
                exported = [
                    sheet.cell(row, 2).value
                    for row in range(1, sheet.max_row + 1)
                ]
            finally:
                workbook.close()
        self.assertEqual(title, "2026年9月海洋王国来电问题意图分析 TOP20")
        self.assertEqual(exported[1], "意图名称")
        self.assertEqual(exported[2:7], [item.intent_name for item in result.top20])
        self.assertIn("其他长尾部分", exported)
        for name in OCEAN_KINGDOM_EXCLUDED:
            with self.subTest(excluded=name):
                self.assertNotIn(name, exported)

    def test_own_exclusions_do_not_change_other_clients(self) -> None:
        current, _ = self._write_inputs()
        haichang = analyze(current, current, "haichang", "2026-09")
        names = [item.intent_name for item in haichang.top20]
        for name in OCEAN_KINGDOM_EXCLUDED:
            with self.subTest(intent=name):
                self.assertIn(name, names)
        self.assertNotIn("零命中意图", names)


class OceanKingdomRealDataRegressionTests(unittest.TestCase):
    """真实月度文件回归：七项专属意图必须落在所有统计口径之外。"""

    @unittest.skipUnless(
        OCEAN_KINGDOM_CURRENT.is_file() and OCEAN_KINGDOM_PREVIOUS.is_file(),
        "海洋王国真实源文件在当前环境中不可用",
    )
    def test_seven_intents_are_removed_from_totals_long_tail_and_export(self) -> None:
        config = get_client_config("ocean-kingdom")
        current_rows = read_problem_rows(OCEAN_KINGDOM_CURRENT)
        previous_rows = read_problem_rows(OCEAN_KINGDOM_PREVIOUS)

        expected = {
            "意图-肯定答复": (74, 34),
            "意图-否定答复": (7, 3),
            "其他-量词": (5, 1),
            "意图-第三方平台": (3, 3),
            "身份质疑": (4, 1),
            "转接总机": (1, 1),
            "其他-时间": (0, 1),
        }
        for name, (current_hits, previous_hits) in expected.items():
            with self.subTest(intent=name):
                matched = [row for row in current_rows if row.intent_name == name]
                self.assertEqual(len(matched), 1)
                self.assertEqual(float(sum(row.hit_count for row in matched)), current_hits)
                matched_previous = [row for row in previous_rows if row.intent_name == name]
                self.assertEqual(len(matched_previous), 1)
                self.assertEqual(
                    float(sum(row.hit_count for row in matched_previous)), previous_hits
                )

        # 去掉这些排除项时，它们会原样进入榜单（即历史人工结果的来源）。
        # “其他-时间”本月命中次数为0，因此未加规则时也已被基础规则删除。
        without_rules = replace(
            config,
            excluded_intents_extra=config.excluded_intents_extra - set(OCEAN_KINGDOM_EXCLUDED),
        )
        baseline = aggregate_and_rank(current_rows, without_rules)
        baseline_names = [item.intent_name for item in baseline.intents]
        for name in set(OCEAN_KINGDOM_EXCLUDED) - {"其他-时间"}:
            self.assertIn(name, baseline_names)

        result = analyze(
            OCEAN_KINGDOM_CURRENT,
            OCEAN_KINGDOM_PREVIOUS,
            "ocean-kingdom",
            OCEAN_KINGDOM_MONTH,
        )
        self.assertEqual(result.current.intent_count, 60)
        self.assertEqual(result.current.total_hit_count, 614)
        self.assertEqual(result.long_tail.hit_count, 128)
        self.assertEqual(
            baseline.total_hit_count - result.current.total_hit_count,
            94,
        )
        names = [item.intent_name for item in result.top20]
        for name in OCEAN_KINGDOM_EXCLUDED:
            with self.subTest(excluded=name):
                self.assertNotIn(name, names)
                self.assertNotIn(
                    name, [item.intent_name for item in result.previous.intents]
                )
        self.assertEqual(
            sum(item.hit_count for item in result.top20) + result.long_tail.hit_count,
            result.current.total_hit_count,
        )

        with tempfile.TemporaryDirectory() as output_dir:
            _, output = analyze_and_export(
                OCEAN_KINGDOM_CURRENT,
                OCEAN_KINGDOM_PREVIOUS,
                customer_id="ocean-kingdom",
                report_type="monthly",
                period_key=OCEAN_KINGDOM_MONTH,
                output_directory=output_dir,
            )
            self.assertEqual(output.name, "海洋王国--意图分析结果--9月.xlsx")
            workbook = load_workbook(output, read_only=True, data_only=True)
            try:
                sheet = workbook[workbook.sheetnames[0]]
                exported = [
                    sheet.cell(row, 2).value for row in range(1, sheet.max_row + 1)
                ]
            finally:
                workbook.close()
        self.assertIn("其他长尾部分", exported)
        for name in OCEAN_KINGDOM_EXCLUDED:
            with self.subTest(excluded=name):
                self.assertNotIn(name, exported)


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
