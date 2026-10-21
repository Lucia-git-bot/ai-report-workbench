from __future__ import annotations

import copy
import json
import re
import tempfile
import unittest
from pathlib import Path

from app.services.report_html_generator import (
    ReportDataConsistencyError,
    ReportDataReadError,
    ReportTemplateError,
    generate_report_html,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPORT_DATA_FILE = PROJECT_ROOT / "outputs" / "report-data-v0.1" / "report-data.json"
FIXED_TEMPLATE = PROJECT_ROOT / "app" / "templates" / "weekly_report_template.html"
PROVIDED_TEMPLATE = Path(
    r"D:\B月报&周报\同仁医院\2026.08.17-08.23\html\同仁医院周报（08.17-08.23）.html"
)
HISTORICAL_FILES_AVAILABLE = REPORT_DATA_FILE.is_file() and FIXED_TEMPLATE.is_file()
OPEN_TAG = '<script id="report-data" type="application/json">'


def _minimal_template(data: dict[str, object] | None = None) -> str:
    payload = data or {
        "baseline": {"sourceFile": "old.html", "dataSources": ["historical.xlsx"], "sections": []},
        "meta": {
            "kicker": "华客呼叫中心话务系统",
            "title": "历史标题",
            "customerName": "历史客户",
            "period": "历史周期",
            "toc": [{"href": "overview", "label": "通话数据总览"}],
            "footer": "固定说明",
            "previousWeekLabel": "历史上期",
            "currentWeekLabel": "历史本期",
        },
        "metricConfig": {"totalInbound": {"businessDirection": "neutral", "changeMode": "relative"}},
        "overview": {"daily": [{"date": "1900-01-01", "switchboard": 999999, "service400": 999999}]},
    }
    return (
        "<!doctype html>\n<html><head><style>.locked{color:#123}</style></head>\n"
        f"<body><main id=\"report-root\"></main>\n{OPEN_TAG}\n"
        f"{json.dumps(payload, ensure_ascii=False, indent=2)}\n</script>\n"
        "<script>window.templateLocked=true;</script></body></html>\n"
    )


def _extract_embedded(html: str) -> dict[str, object]:
    match = re.search(
        r'<script id="report-data" type="application/json">\s*(.*?)\s*</script>',
        html,
        re.DOTALL,
    )
    if match is None:
        raise AssertionError("report-data not found")
    return json.loads(match.group(1))


@unittest.skipUnless(REPORT_DATA_FILE.is_file(), "历史report-data样例不可用")
class ReportHtmlGeneratorUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.source = json.loads(REPORT_DATA_FILE.read_text(encoding="utf-8"))

    def _generate(self, template_text: str | None = None):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        template = root / "template.html"
        report_data = root / "report-data.json"
        output = root / "output.html"
        template.write_text(template_text or _minimal_template(), encoding="utf-8")
        report_data.write_text(json.dumps(self.source, ensure_ascii=False), encoding="utf-8")
        result = generate_report_html(report_data, template, output)
        return temp, template, output, result

    def test_only_report_data_region_changes(self) -> None:
        temp, template, output, result = self._generate()
        self.addCleanup(temp.cleanup)
        before = template.read_text(encoding="utf-8")
        after = output.read_text(encoding="utf-8")
        before_prefix, before_tail = before.split(OPEN_TAG, 1)
        after_prefix, after_tail = after.split(OPEN_TAG, 1)
        before_suffix = before_tail.split("</script>", 1)[1]
        after_suffix = after_tail.split("</script>", 1)[1]
        self.assertEqual(before_prefix, after_prefix)
        self.assertEqual(before_suffix, after_suffix)
        self.assertIn("template-locked", {item.code for item in result.checks})

    def test_maps_all_required_business_sections(self) -> None:
        temp, _template, output, _result = self._generate()
        self.addCleanup(temp.cleanup)
        view = _extract_embedded(output.read_text(encoding="utf-8"))
        self.assertEqual(sum(row["switchboard"] + row["service400"] for row in view["overview"]["daily"]), 8407)
        self.assertEqual(sum(row["within20s"] for row in view["serviceManual"]["daily"]), 1607)
        self.assertEqual(sum(row["total"] for row in view["serviceManual"]["daily"]), 2703)
        self.assertEqual(sum(row["sessions"] for row in view["aiService"]["daily"]), 2076)
        self.assertEqual(sum(row["resolved"] for row in view["aiService"]["daily"]), 1567)
        self.assertEqual(len(view["intent"]["top20"]), 20)
        self.assertEqual(len(view["intent"]["longTail"]), 84)
        self.assertEqual(view["intent"]["totalHits"], 886)
        self.assertEqual(len(view["knowledgeBase"]["rows"]), 482)

    def test_knowledge_base_answers_are_preserved_and_script_close_is_escaped(self) -> None:
        source = copy.deepcopy(self.source)
        source["knowledgeBase"]["items"][0]["originalAnswer"] = "原文</script><b>仍是文本</b>"
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            template = root / "template.html"
            report_data = root / "report-data.json"
            output = root / "output.html"
            template.write_text(_minimal_template(), encoding="utf-8")
            report_data.write_text(json.dumps(source, ensure_ascii=False), encoding="utf-8")
            generate_report_html(report_data, template, output)
            raw = output.read_text(encoding="utf-8")
            self.assertNotIn("原文</script>", raw)
            embedded = _extract_embedded(raw)
            self.assertEqual(
                embedded["knowledgeBase"]["rows"][0]["answer"],
                "原文</script><b>仍是文本</b>",
            )

    def test_seventeen_new_knowledge_rows_reach_existing_html_highlight_logic(self) -> None:
        source = copy.deepcopy(self.source)
        for index, item in enumerate(source["knowledgeBase"]["items"]):
            item["isNew"] = index < 17
        source["knowledgeBase"]["newEntryCount"] = 17
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            report_data = root / "report-data.json"
            output = root / "output.html"
            report_data.write_text(
                json.dumps(source, ensure_ascii=False), encoding="utf-8"
            )
            result = generate_report_html(report_data, FIXED_TEMPLATE, output)
            html = output.read_text(encoding="utf-8")

        rows = result.template_view_data["knowledgeBase"]["rows"]
        self.assertEqual(sum(bool(row["isNew"]) for row in rows), 17)
        self.assertEqual(result.template_view_data["knowledgeBase"]["newEntryCount"], 17)
        self.assertIn("const newCount = fmtPlain(kb.newEntryCount)", html)
        self.assertIn("row.isNew ? ' class=\"kb-new-row\"'", html)
        template = FIXED_TEMPLATE.read_text(encoding="utf-8")
        self.assertNotIn("浅红色底纹为本周新增条目", template)
        self.assertNotIn("黄色底纹为本周调整条目", template)
        self.assertIn("Ctrl+F", template)

    def test_knowledge_rows_have_no_hardcoded_cell_merging(self) -> None:
        template = FIXED_TEMPLATE.read_text(encoding="utf-8")
        self.assertNotIn("isMergedStart", template)
        self.assertNotIn("isMergedHidden", template)
        self.assertNotIn('rowspan="8"', template)
        self.assertIn(
            '<tr${rowClass}><td>${esc(row.no)}</td><td>${esc(row.intent)}</td>'
            '<td class="kb-answer">${esc(row.answer)}</td></tr>',
            template,
        )

    def test_conflicting_intent_total_stops_generation(self) -> None:
        invalid = copy.deepcopy(self.source)
        invalid["hotIntents"]["totalHitCount"] += 1
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            template = root / "template.html"
            report_data = root / "report-data.json"
            template.write_text(_minimal_template(), encoding="utf-8")
            report_data.write_text(json.dumps(invalid, ensure_ascii=False), encoding="utf-8")
            with self.assertRaisesRegex(ReportDataConsistencyError, "总命中次数"):
                generate_report_html(report_data, template, root / "output.html")

    def test_invalid_json_has_readable_error(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            report_data = root / "bad.json"
            template = root / "template.html"
            report_data.write_text("{broken", encoding="utf-8")
            template.write_text(_minimal_template(), encoding="utf-8")
            with self.assertRaisesRegex(ReportDataReadError, "格式错误"):
                generate_report_html(report_data, template, root / "output.html")

    def test_missing_or_duplicate_data_region_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            report_data = root / "report-data.json"
            report_data.write_text(json.dumps(self.source, ensure_ascii=False), encoding="utf-8")
            missing = root / "missing.html"
            missing.write_text("<html></html>", encoding="utf-8")
            with self.assertRaisesRegex(ReportTemplateError, "当前找到0个"):
                generate_report_html(report_data, missing, root / "missing-output.html")

            duplicate = root / "duplicate.html"
            duplicate.write_text(_minimal_template() + _minimal_template(), encoding="utf-8")
            with self.assertRaisesRegex(ReportTemplateError, "当前找到2个"):
                generate_report_html(report_data, duplicate, root / "duplicate-output.html")


@unittest.skipUnless(HISTORICAL_FILES_AVAILABLE, "历史固定模板或report-data样例不可用")
class HistoricalReportHtmlGeneratorTests(unittest.TestCase):
    @unittest.skipUnless(PROVIDED_TEMPLATE.is_file(), "用户提供的原始固定模板不可用")
    def test_bundled_template_keeps_provided_report_data_block_contract(self) -> None:
        bundled = FIXED_TEMPLATE.read_text(encoding="utf-8")
        provided = PROVIDED_TEMPLATE.read_text(encoding="utf-8")
        self.assertEqual(
            len(bundled.split('<script id="report-data" type="application/json">')),
            len(provided.split('<script id="report-data" type="application/json">')),
        )
        self.assertEqual(bundled.count("<style>"), provided.count("<style>"))
        self.assertEqual(bundled.count("<section"), provided.count("<section"))

    def test_historical_template_generation(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "同仁医院周报.html"
            result = generate_report_html(REPORT_DATA_FILE, FIXED_TEMPLATE, output)
            self.assertTrue(output.is_file())
            self.assertEqual(len(result.template_view_data["intent"]["top20"]), 20)
            self.assertEqual(len(result.template_view_data["intent"]["longTail"]), 84)
            self.assertEqual(len(result.template_view_data["knowledgeBase"]["rows"]), 482)
            self.assertGreaterEqual(len(result.checks), 10)


if __name__ == "__main__":
    unittest.main()
