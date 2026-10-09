from __future__ import annotations

import calendar
import json
import re
import tempfile
import unittest
from copy import deepcopy
from datetime import date
from pathlib import Path

from app.services.kongtong_monthly_html_writer import (
    _mask_daily_svgs,
    audit_kongtong_daily_svgs,
    render_kongtong_monthly_html,
    render_kongtong_monthly_html_with_daily_svg,
    write_kongtong_monthly_html_with_daily_svg,
)
from tests.test_kongtong_monthly_html_writer import _report_data, _template


PROJECT_ROOT = Path(__file__).resolve().parents[1]
REAL_JULY_HTML = Path(r"D:\B月报&周报\崆峒胜境\9月\HTML\崆峒胜境数据月报_2026年7月.html")
REAL_CLEANING = PROJECT_ROOT / "data" / "monthly_report_cycles" / "kongtong" / "2026-08" / "data-cleaning.json"


def _svg() -> str:
    parts = ['<svg class="pptx-svg wide-chart" role="img" viewbox="0 0 1581 510">']
    parts.append('<rect fill="#fbfdff" height="510" width="1581"></rect>')
    for index, y in enumerate((64.0, 139.2, 214.4, 289.6, 364.8, 440.0)):
        parts.append(f'<line stroke="#e4ebf4" x1="72" x2="1545" y1="{y}" y2="{y}"></line>')
        parts.append(f'<text class="pptx-axis" text-anchor="end" x="62" y="{y + 4}">{5-index}</text>')
    parts.extend(
        [
            '<rect fill="#1f66d1" height="12" rx="2" width="12" x="72" y="22"></rect>',
            '<text class="pptx-legend" x="90" y="33">系列一</text>',
            '<rect fill="#9dbbe9" height="12" rx="2" width="12" x="227" y="22"></rect>',
            '<text class="pptx-legend" x="245" y="33">系列二</text>',
            '<line stroke="#70c8b5" stroke-width="3" x1="382" x2="406" y1="28" y2="28"></line>',
            '<text class="pptx-legend" x="413" y="33">比率</text>',
        ]
    )
    centers = [72 + (index + 0.5) * (1545 - 72) / 31 for index in range(31)]
    for index, center in enumerate(centers, start=1):
        parts.append(f'<rect fill="#1f66d1" height="1.0" rx="2" width="13.3" x="{center-14.8:.1f}" y="439.0"></rect>')
        parts.append(f'<rect fill="#9dbbe9" height="2.0" rx="2" width="13.3" x="{center+1.5:.1f}" y="438.0"></rect>')
        if index % 2:
            parts.append(f'<text class="pptx-axis month-label" text-anchor="middle" x="{center:.1f}" y="465">7/{index}</text>')
    parts.append('<polyline fill="none" points="' + " ".join(f"{x:.1f},252.0" for x in centers) + '" stroke="#70c8b5" stroke-linecap="round" stroke-linejoin="round" stroke-width="3.2"></polyline>')
    for index, center in enumerate(centers, start=1):
        parts.append(f'<circle cx="{center:.1f}" cy="252.0" fill="#70c8b5" r="3.1"></circle>')
        if index % 2:
            parts.append(f'<text class="pptx-line-label month-value" text-anchor="middle" x="{center:.1f}" y="243.0">50.0%</text>')
    parts.append('<line stroke="#cbd7e5" x1="72" x2="1545" y1="440" y2="440"></line></svg>')
    return "".join(parts)


def _daily_template() -> str:
    template = _template()
    return re.sub(
        r'<svg\b[^>]*class="[^"]*wide-chart[^"]*"[^>]*>[\s\S]*?</svg>',
        lambda _: _svg(),
        template,
    )


def _report_for_month(year: int, month: int, *, null_im_days: set[int] | None = None) -> dict[str, object]:
    result = _report_data()
    day_count = calendar.monthrange(year, month)[1]
    period_key = f"{year}-{month:02d}"
    result["period_key"] = period_key
    result["period"] = {
        "start_date": date(year, month, 1).isoformat(),
        "end_date": date(year, month, day_count).isoformat(),
        "month_label": f"{year}年{month}月",
    }
    nulls = null_im_days or set()
    module_fields = {
        "inbound": ("human_answered_calls", "total_calls", "human_answer_rate"),
        "outbound": ("successful_calls", "total_calls", "success_rate"),
        "ai": ("connected_sessions", "fully_resolved_sessions", "self_service_resolution_rate"),
        "im": ("robot_sessions", "total_sessions", "auto_resolution_rate"),
    }
    for module, (first, second, rate) in module_fields.items():
        daily = []
        for day in range(1, day_count + 1):
            row = {
                "date": date(year, month, day).isoformat(),
                first: day,
                second: day * 2,
                rate: None if module == "im" and day in nulls else day / day_count,
                "source_record_present": not (module == "im" and day in nulls),
            }
            daily.append(row)
        result[module]["daily"] = daily
    return result


def _section(html: str, section_id: str) -> str:
    return re.search(rf'<section\b(?=[^>]*id="{section_id}")[^>]*>[\s\S]*?</section>', html).group(0)


def _svg_from(html: str, section_id: str) -> str:
    return re.search(r'<svg\b[^>]*class="[^"]*wide-chart[^"]*"[^>]*>[\s\S]*?</svg>', _section(html, section_id)).group(0)


class KongtongMonthlySvgWriterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.template = _daily_template()
        self.data = _report_for_month(2026, 8, null_im_days={7, 8, 9})
        self.base = render_kongtong_monthly_html(self.template, self.data)
        self.rendered = render_kongtong_monthly_html_with_daily_svg(self.template, self.data)
        self.audit = audit_kongtong_daily_svgs(self.rendered, self.data)

    def test_inbound_two_bar_coordinates_match_values(self) -> None:
        svg = _svg_from(self.rendered, "inbound-data")
        bars = re.findall(r'<rect\b(?=[^>]*width="13\.3")[^>]*>', svg)
        heights = [float(re.search(r'height="([^"]+)"', tag).group(1)) for tag in bars[:2]]
        self.assertAlmostEqual(heights[1], heights[0] * 2, delta=0.11)

    def test_inbound_rate_line_uses_zero_to_one_scale(self) -> None:
        svg = _svg_from(self.rendered, "inbound-data")
        first_circle = re.search(r'<circle\b[^>]*>', svg).group(0)
        actual = float(re.search(r'cy="([^"]+)"', first_circle).group(1))
        self.assertAlmostEqual(actual, 440 - (1 / 31) * 376, delta=0.11)

    def test_outbound_chart_is_updated(self) -> None:
        self.assertEqual(self.audit["outbound-data"]["bar_count"], 62)
        self.assertEqual(self.audit["outbound-data"]["visible_rate_point_count"], 31)

    def test_ai_chart_is_updated(self) -> None:
        self.assertEqual(self.audit["ai-service"]["left_axis_max"], 80)
        self.assertEqual(self.audit["ai-service"]["visible_rate_point_count"], 31)

    def test_im_chart_is_updated(self) -> None:
        self.assertEqual(self.audit["im-service"]["bar_count"], 62)
        self.assertEqual(self.audit["im-service"]["visible_rate_point_count"], 28)

    def test_left_axis_is_rescaled_to_nice_maximum(self) -> None:
        self.assertEqual(self.audit["inbound-data"]["left_axis_max"], 80)
        axis = re.findall(r'<text\b(?=[^>]*class="pptx-axis")[^>]*>([^<]*)</text>', _svg_from(self.rendered, "inbound-data"))
        self.assertEqual(axis, ["80", "64", "48", "32", "16", "0"])

    def test_percentage_axis_is_always_zero_to_one(self) -> None:
        for item in self.audit.values():
            self.assertEqual((item["rate_axis_min"], item["rate_axis_max"]), (0, 1))

    def test_zero_quantity_has_zero_height(self) -> None:
        data = _report_for_month(2026, 8)
        data["inbound"]["daily"][0]["human_answered_calls"] = 0
        rendered = render_kongtong_monthly_html_with_daily_svg(self.template, data)
        first_bar = re.search(r'<rect\b(?=[^>]*width="13\.3")[^>]*>', _svg_from(rendered, "inbound-data")).group(0)
        self.assertIn('height="0.0"', first_bar)
        self.assertIn('y="440.0"', first_bar)

    def test_null_rate_hides_points_labels_and_breaks_line(self) -> None:
        svg = _svg_from(self.rendered, "im-service")
        circles = re.findall(r'<circle\b[^>]*>', svg)
        self.assertTrue(all('visibility="hidden"' in circles[index] for index in (6, 7, 8)))
        self.assertEqual(len(re.findall(r'<polyline\b', svg)), 2)

    def test_28_day_month_hides_unused_slots(self) -> None:
        data = _report_for_month(2027, 2)
        rendered = render_kongtong_monthly_html_with_daily_svg(self.template, data)
        audit = audit_kongtong_daily_svgs(rendered, data)
        self.assertEqual(audit["inbound-data"]["day_count"], 28)
        self.assertGreaterEqual(_svg_from(rendered, "inbound-data").count('visibility="hidden"'), 6)

    def test_29_day_month_is_supported(self) -> None:
        data = _report_for_month(2028, 2)
        rendered = render_kongtong_monthly_html_with_daily_svg(self.template, data)
        self.assertEqual(audit_kongtong_daily_svgs(rendered, data)["inbound-data"]["day_count"], 29)

    def test_30_day_month_is_supported(self) -> None:
        data = _report_for_month(2026, 4)
        rendered = render_kongtong_monthly_html_with_daily_svg(self.template, data)
        self.assertEqual(audit_kongtong_daily_svgs(rendered, data)["inbound-data"]["day_count"], 30)

    def test_31_day_month_is_supported(self) -> None:
        self.assertEqual(self.audit["inbound-data"]["day_count"], 31)

    def test_dates_come_from_period_and_remain_ordered(self) -> None:
        labels = re.findall(r'<text\b(?=[^>]*month-label)[^>]*>([^<]*)</text>', _svg_from(self.rendered, "inbound-data"))
        self.assertEqual(labels, [f"8/{day}" for day in range(1, 32, 2)])

    def test_all_generated_coordinates_remain_in_plot_bounds(self) -> None:
        self.assertTrue(all(item["within_plot_bounds"] for item in self.audit.values()))

    def test_css_is_unchanged_from_v1_output(self) -> None:
        pattern = r'<style\b[^>]*>[\s\S]*?</style>'
        self.assertEqual(re.findall(pattern, self.base), re.findall(pattern, self.rendered))

    def test_javascript_is_unchanged_from_v1_output(self) -> None:
        pattern = r'<script\b[^>]*>[\s\S]*?</script>'
        self.assertEqual(re.findall(pattern, self.base), re.findall(pattern, self.rendered))

    def test_non_svg_html_is_byte_identical_to_v1_output(self) -> None:
        self.assertEqual(_mask_daily_svgs(self.base), _mask_daily_svgs(self.rendered))

    def test_seven_comparison_components_are_not_changed(self) -> None:
        pattern = r'<div\b(?=[^>]*data-metric-key="[^"]+")[^>]*></div>'
        self.assertEqual(re.findall(pattern, self.base), re.findall(pattern, self.rendered))
        self.assertEqual(len(re.findall(pattern, self.rendered)), 7)

    def test_viewbox_and_legend_are_preserved(self) -> None:
        for section_id in ("inbound-data", "outbound-data", "ai-service", "im-service"):
            before, after = _svg_from(self.base, section_id), _svg_from(self.rendered, section_id)
            self.assertEqual(re.match(r'<svg\b[^>]*>', before).group(0), re.match(r'<svg\b[^>]*>', after).group(0))
            self.assertEqual(re.findall(r'<text class="pptx-legend"[^>]*>[^<]*</text>', before), re.findall(r'<text class="pptx-legend"[^>]*>[^<]*</text>', after))

    def test_source_master_is_not_overwritten(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "july.html"
            target = Path(directory) / "august-test.html"
            source.write_text(self.template, encoding="utf-8")
            before = source.read_bytes()
            result = write_kongtong_monthly_html_with_daily_svg(source, self.data, target)
            self.assertEqual(source.read_bytes(), before)
            self.assertTrue(result["daily_svg_updated"])

    @unittest.skipUnless(REAL_JULY_HTML.is_file() and REAL_CLEANING.is_file(), "真实8月每日数据或7月母版不可用")
    def test_real_august_daily_data_produces_verified_axes_and_im_gap(self) -> None:
        report = _report_data()
        cleaning = json.loads(REAL_CLEANING.read_text(encoding="utf-8"))
        for module in ("inbound", "outbound", "ai", "im"):
            report[module] = deepcopy(cleaning["data"][module])
        rendered = render_kongtong_monthly_html_with_daily_svg(
            REAL_JULY_HTML.read_text(encoding="utf-8"), report
        )
        audit = audit_kongtong_daily_svgs(rendered, report)
        self.assertEqual(
            [audit[key]["left_axis_max"] for key in ("inbound-data", "outbound-data", "ai-service", "im-service")],
            [2500, 120, 300, 300],
        )
        self.assertEqual(audit["im-service"]["null_rate_count"], 3)
        self.assertEqual(audit["im-service"]["line_segment_count"], 2)


if __name__ == "__main__":
    unittest.main()
