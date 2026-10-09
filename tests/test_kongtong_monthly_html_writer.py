from __future__ import annotations

import hashlib
import json
import re
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from app.services.kongtong_monthly_html_writer import (
    KongtongMonthlyHtmlWriterError,
    render_kongtong_monthly_html,
    write_kongtong_monthly_html,
)
from app.services.kongtong_monthly_report_data import parse_previous_month_html


REAL_JULY_HTML = Path(r"D:\B月报&周报\崆峒胜境\9月\HTML\崆峒胜境数据月报_2026年7月.html")
METRICS = [
    ("inbound.total", "number", "通", 13869),
    ("inbound.answerRate", "percent", "%", 63.1),
    ("outbound.total", "number", "通", 1170),
    ("outbound.successRate", "percent", "%", 63.2),
    ("ai.solveRate", "percent", "%", 70.7),
    ("im.totalConversations", "number", "次", 4429),
    ("im.autoResolutionRate", "percent", "%", 84.9),
]


def _template() -> str:
    components = {
        key: (
            f'<div aria-label="旧数据" class="month-compare-chart" data-change-mode="relative" '
            f'data-format="{fmt}" data-metric-key="{key}" data-months=\'["2026年7月"]\' '
            f'data-scale-max="{value}" data-unit="{unit}" data-values="[{value}]"></div>'
        )
        for key, fmt, unit, value in METRICS
    }
    return (
        '<!doctype html><html><head><title>崆峒胜境数据月报</title>'
        '<style>.fixed{color:red}.rank-up{}.rank-down{}.rank-new{}.rank-flat{}</style></head><body>'
        '<main class="report" id="report-root"><section class="cover"><p class="period">2026年7月1日—7月31日</p></section>'
        '<section class="section" id="call-data"><h2>通话数据</h2></section>'
        '<section class="section" id="inbound-data"><ul class="pptx-bullets"><li>旧呼入</li></ul><svg class="pptx-svg wide-chart"><text>7/1</text></svg>'
        + components["inbound.total"] + components["inbound.answerRate"] + '</section>'
        '<section class="section" id="outbound-data"><ul class="pptx-bullets"><li>旧呼出</li></ul><svg class="pptx-svg wide-chart"><text>7/1</text></svg>'
        + components["outbound.total"] + components["outbound.successRate"] + '</section>'
        '<section class="section" id="ai-service"><ul class="pptx-bullets"><li>旧AI</li></ul><svg class="pptx-svg wide-chart"><text>7/1</text></svg>'
        + components["ai.solveRate"] + '</section>'
        '<section class="section" id="im-service"><ul class="pptx-bullets"><li>旧IM</li></ul><svg class="pptx-svg wide-chart"><text>7/1</text></svg>'
        + components["im.totalConversations"] + components["im.autoResolutionRate"] + '</section>'
        '<section class="section" id="intent"><div><h2>本月热门意图TOP20</h2></div><table class="ppt-table intent-table"><thead><tr><th>本月排名</th></tr></thead><tbody><tr><td>旧TOP</td></tr></tbody></table>'
        '<div><h2>长尾意图明细</h2></div><p class="long-tail-summary">旧长尾</p><table class="ppt-table intent-table"><thead><tr><th>本月排名</th></tr></thead><tbody><tr><td>旧长尾</td></tr></tbody></table></section>'
        '<section class="section" id="observation"><div class="weekly-overview"><h3>旧概览</h3><ol><li>旧数据</li></ol></div></section>'
        '<section class="section" id="uncovered"><span class="kb-badge">1项</span><table class="kb-table"><thead><tr><th>序号</th></tr></thead><tbody><tr><td>旧问题</td></tr></tbody></table></section>'
        '</main><script id="month-compare-component-script">window.fixed=true;</script></body></html>'
    )


def _items(count: int) -> list[dict[str, object]]:
    return [
        {
            "rank": index,
            "intentName": "上升意图" if index == 1 else "不变意图" if index == 2 else f"意图{index}",
            "hitCount": 2100 - index,
            "share": (2100 - index) / 50000,
        }
        for index in range(1, count + 1)
    ]


def _report_data() -> dict[str, object]:
    intents = _items(43)
    unknown = [
        {
            "source_order": index,
            "category": f"分类{index}",
            "visitor_question": f"游客问题{index}？",
            "current_status": "待景区补充答案",
        }
        for index in range(1, 16)
    ]
    inbound = {"total_calls": 33417, "human_answered_calls": 9599, "human_answer_rate": 0.287249, "answered_within_30_seconds": 4090, "answered_within_30_seconds_rate": 0.426086}
    outbound = {"total_calls": 1222, "successful_calls": 782, "success_rate": 0.639935}
    ai = {"connected_sessions": 4635, "fully_resolved_sessions": 3355, "self_service_resolution_rate": 0.72384}
    im = {"total_sessions": 2109, "robot_sessions": 1505, "human_sessions": 604, "auto_resolution_rate": 0.713608}
    long_tail = intents[20:]
    return {
        "schema_version": "1.0.0",
        "customer_id": "kongtong",
        "report_type": "monthly",
        "period_key": "2026-08",
        "period": {"start_date": "2026-08-01", "end_date": "2026-08-31", "month_label": "2026年8月"},
        "inbound": {"monthly": inbound, "daily": []},
        "outbound": {"monthly": outbound, "daily": []},
        "ai": {"monthly": ai, "daily": []},
        "im": {"monthly": im, "daily": []},
        "hot_intent": {
            "top20": intents[:20], "long_tail": long_tail, "top3": intents[:3],
            "total_hit_count": 50000, "valid_intent_count": 43,
            "long_tail_count": 23, "long_tail_hit_count": sum(int(x["hitCount"]) for x in long_tail),
            "long_tail_ratio": sum(int(x["hitCount"]) for x in long_tail) / 50000,
        },
        "unknown_issue": {"items": unknown, "count": 15},
        "previous_month": {
            "period_key": "2026-07", "month_label": "2026年7月",
            "metrics": {
                "inbound_total_calls": 13869, "inbound_human_answer_rate": 0.631,
                "outbound_total_calls": 1170, "outbound_success_rate": 0.632,
                "ai_self_service_resolution_rate": 0.707, "im_total_sessions": 4429,
                "im_auto_resolution_rate": 0.849,
            },
            "intent_rank_map": {"上升意图": 2, "不变意图": 2},
        },
        "data_observation": {
            "inbound": deepcopy(inbound), "outbound": deepcopy(outbound),
            "ai": deepcopy(ai), "im": deepcopy(im), "hot_intent_top3": deepcopy(intents[:3]),
            "long_tail_count": 23, "long_tail_hit_count": sum(int(x["hitCount"]) for x in long_tail),
            "unknown_issue_count": 15,
        },
        "validation": {"status": "valid", "warnings": [], "errors": []},
    }


class KongtongMonthlyHtmlWriterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.template = _template()
        self.data = _report_data()
        self.rendered = render_kongtong_monthly_html(self.template, self.data)

    def test_title_month_and_period_are_updated(self) -> None:
        self.assertIn("<title>崆峒胜境数据月报_2026年8月</title>", self.rendered)
        self.assertIn("2026-08-01 至 2026-08-31", self.rendered)

    def test_inbound_copy_is_updated(self) -> None:
        self.assertIn("33,417", self.rendered)
        self.assertIn("9,599", self.rendered)
        self.assertIn("28.7%", self.rendered)
        self.assertIn("4,090", self.rendered)
        self.assertIn("42.6%", self.rendered)

    def test_outbound_copy_uses_outbound_wording(self) -> None:
        self.assertIn("本月呼出总量", self.rendered)
        self.assertIn("1,222", self.rendered)
        self.assertIn("782", self.rendered)
        self.assertIn("64.0%", self.rendered)
        self.assertNotIn("外呼", self.rendered)

    def test_ai_and_im_copy_are_updated(self) -> None:
        for value in ("4,635", "3,355", "72.4%", "2,109", "1,505", "604", "71.4%"):
            self.assertIn(value, self.rendered)

    def test_all_seven_comparison_components_are_updated(self) -> None:
        for key, _, _, _ in METRICS:
            tag = re.search(rf'<div\b(?=[^>]*data-metric-key="{re.escape(key)}")[^>]*>', self.rendered)
            self.assertIsNotNone(tag)
            self.assertIn('data-months=\'["7月","8月"]\'', tag.group(0))
            self.assertRegex(tag.group(0), r'data-values="\[[^]]+,[^]]+\]"')

    def test_all_comparison_components_use_relative_mode(self) -> None:
        """方案 B：比率与数量统一采用母版的 relative 相对变化口径（单一 %）。"""

        for key, _, _, _ in METRICS:
            tag = re.search(rf'<div\b(?=[^>]*data-metric-key="{re.escape(key)}")[^>]*>', self.rendered).group(0)
            self.assertIn('data-change-mode="relative"', tag, key)
            self.assertNotIn("point", tag, key)
        for key in ("inbound.answerRate", "outbound.successRate", "ai.solveRate", "im.autoResolutionRate"):
            tag = re.search(rf'<div\b(?=[^>]*data-metric-key="{re.escape(key)}")[^>]*>', self.rendered).group(0)
            self.assertIn('data-unit="%"', tag)

    def test_top20_and_long_tail_are_both_complete(self) -> None:
        intent = re.search(r'<section\b(?=[^>]*id="intent")[^>]*>[\s\S]*?</section>', self.rendered).group(0)
        top_area, tail_area = intent.split("长尾意图明细", 1)
        self.assertEqual(len(re.findall(r'<tbody><tr>', top_area)), 1)
        self.assertEqual(len(re.findall(r'<tr><td style="text-align:center">', top_area)), 20)
        self.assertEqual(len(re.findall(r'<tr><td style="text-align:center">', tail_area)), 23)
        self.assertIn("长尾意图共23项", tail_area)

    def test_rank_change_includes_up_flat_and_new(self) -> None:
        self.assertIn('<span class="rank-up">↑1</span>', self.rendered)
        self.assertIn('<span class="rank-flat">不变</span>', self.rendered)
        self.assertIn('<span class="rank-new">新增</span>', self.rendered)

    def test_observation_uses_report_data(self) -> None:
        observation = re.search(r'<section\b(?=[^>]*id="observation")[^>]*>[\s\S]*?</section>', self.rendered).group(0)
        for value in ("33,417", "9,599", "4,635", "2,109", "上升意图、不变意图、意图3", "23", "15"):
            self.assertIn(value, observation)

    def test_uncovered_table_contains_all_items_and_status(self) -> None:
        uncovered = re.search(r'<section\b(?=[^>]*id="uncovered")[^>]*>[\s\S]*?</section>', self.rendered).group(0)
        self.assertIn('<span class="kb-badge">15项</span>', uncovered)
        self.assertEqual(uncovered.count("待景区补充答案"), 15)
        self.assertIn("游客问题15？", uncovered)

    def test_css_javascript_sections_and_svg_are_byte_identical(self) -> None:
        for tag in ("style", "script", "svg"):
            pattern = rf'<{tag}\b[^>]*>[\s\S]*?</{tag}>'
            self.assertEqual(re.findall(pattern, self.template), re.findall(pattern, self.rendered))
        self.assertEqual(re.findall(r'<section\b[^>]*>', self.template), re.findall(r'<section\b[^>]*>', self.rendered))

    def test_daily_svg_month_labels_remain_from_master(self) -> None:
        self.assertEqual(self.rendered.count("<text>7/1</text>"), 4)
        self.assertNotIn("<text>8/1</text>", self.rendered)

    def test_source_file_is_not_modified_and_output_is_new(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "july.html"
            target = root / "august_test.html"
            source.write_text(self.template, encoding="utf-8")
            before = hashlib.sha256(source.read_bytes()).hexdigest()
            result = write_kongtong_monthly_html(source, self.data, target)
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), before)
            self.assertTrue(target.is_file())
            self.assertFalse(result["daily_svg_updated"])

    def test_rendered_html_can_be_parsed_as_next_month_master(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "august_test.html"
            target.write_text(self.rendered, encoding="utf-8")
            parsed = parse_previous_month_html(target, expected_period_key="2026-08")
            self.assertEqual(parsed["metrics"]["inbound_total_calls"], 33417)
            self.assertAlmostEqual(parsed["metrics"]["inbound_human_answer_rate"], 0.287)

    def test_source_overwrite_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "same.html"
            source.write_text(self.template, encoding="utf-8")
            with self.assertRaises(KongtongMonthlyHtmlWriterError):
                write_kongtong_monthly_html(source, self.data, source)

    def test_missing_stable_table_heading_is_rejected(self) -> None:
        broken = self.template.replace("长尾意图明细", "其他标题")
        with self.assertRaises(KongtongMonthlyHtmlWriterError):
            render_kongtong_monthly_html(broken, self.data)

    def test_invalid_report_data_is_rejected(self) -> None:
        broken = deepcopy(self.data)
        broken["validation"]["status"] = "invalid"
        with self.assertRaises(KongtongMonthlyHtmlWriterError):
            render_kongtong_monthly_html(self.template, broken)

    def test_missing_previous_month_is_rejected(self) -> None:
        broken = deepcopy(self.data)
        broken["previous_month"] = None
        with self.assertRaises(KongtongMonthlyHtmlWriterError):
            render_kongtong_monthly_html(self.template, broken)

    @unittest.skipUnless(REAL_JULY_HTML.is_file(), "真实7月HTML母版不可用")
    def test_real_july_master_can_be_written_without_css_js_or_svg_changes(self) -> None:
        original = REAL_JULY_HTML.read_text(encoding="utf-8")
        rendered = render_kongtong_monthly_html(original, self.data)
        for tag in ("style", "script", "svg"):
            pattern = rf'<{tag}\b[^>]*>[\s\S]*?</{tag}>'
            self.assertEqual(re.findall(pattern, original), re.findall(pattern, rendered))
        self.assertEqual(len(re.findall(r'<section\b', original)), len(re.findall(r'<section\b', rendered)))
        self.assertEqual(rendered.count("待景区补充答案"), 17)  # panel heading/text plus 15 rows


if __name__ == "__main__":
    unittest.main()
