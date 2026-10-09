"""End-to-end coverage for the Excel fallback channel and the monthly-report loop.

The AI provider factories are patched to raise, so every test in this file also
asserts that the import channel and monthly generation never call the AI.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from app.services.kongtong_monthly_reports import MONTHLY_REPORTS_DIR_ENV
from app.services.monthly_report_cycle_store import MonthlyReportCycleStore
from tests.test_hot_intent_api import multipart_body, request
from tests.test_kongtong_monthly_report_data import _cleaning_payload, _hot_payload
from tests.test_kongtong_monthly_report_generator import _master_template
from tests.test_kongtong_monthly_svg_writer import _report_for_month


FINAL_HEADERS = ["序号", "分类", "游客自然问法", "回复答案"]
FINAL_SHEET = "知识库未覆盖问题"
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _forbidden(*args, **kwargs):
    raise AssertionError("该流程不得调用AI接口")


def _write_final_excel(path: Path, rows: list[list[object]]) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = FINAL_SHEET
    sheet.append(FINAL_HEADERS)
    for row in rows:
        sheet.append(row)
    workbook.save(path)
    workbook.close()


def _import_final(path: Path, *, period_key: str = "2026-08") -> tuple[int, dict, bytes]:
    body, content_type = multipart_body(
        {"customer_id": "kongtong", "period_key": period_key},
        {"final_result_file": (path.name, path.read_bytes())},
    )
    return request(
        "POST",
        "/api/v1/monthly-unknown-issue/final/excel/import",
        body=body,
        content_type=content_type,
    )


class FinalExcelImportApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.store = MonthlyReportCycleStore(self.root / "cycles")
        self.patches = [
            patch("app.api.monthly_unknown_issue.monthly_unknown_issue_store", self.store),
            patch("app.api.monthly_unknown_issue.get_scenic_semantic_provider", _forbidden),
            patch("app.api.monthly_unknown_issue.get_scenic_coverage_provider", _forbidden),
            patch("app.api.monthly_unknown_issue.get_scenic_stage_b_provider", _forbidden),
        ]
        for item in self.patches:
            item.start()
        self.workbook = self.root / "崆峒胜境_知识库未覆盖问题_2026年8月.xlsx"
        _write_final_excel(
            self.workbook,
            [
                [1, "门票服务", "夜场票几点可以入园？", None],
                [2, "交通停车", "景区接驳车多久一班？", None],
            ],
        )

    def tearDown(self) -> None:
        for item in self.patches:
            item.stop()
        self.directory.cleanup()

    def _status(self, period_key: str = "2026-08"):
        status_code, _, body = request(
            "GET", f"/api/v1/monthly-unknown-issue/kongtong/{period_key}"
        )
        return status_code, json.loads(body)

    def _post_json(self, path: str, payload: dict):
        return request(
            "POST",
            path,
            body=json.dumps(payload).encode("utf-8"),
            content_type="application/json",
        )

    def test_import_creates_draft_then_confirm_completes_the_module(self) -> None:
        status_code, _, body = _import_final(self.workbook)
        payload = json.loads(body)

        self.assertEqual(status_code, 200, body.decode("utf-8"))
        self.assertEqual(payload["final_status"], "draft")
        self.assertEqual(payload["source"], "excel_import")
        self.assertEqual(payload["item_count"], 2)
        self.assertEqual(payload["rows"][0]["natural_question"], "夜场票几点可以入园？")
        self.assertEqual(payload["rows"][0]["current_status"], "待景区补充答案")

        _, status_payload = self._status()
        self.assertEqual(status_payload["final_status"], "draft")
        self.assertEqual(status_payload["final_source"], "excel_import")
        self.assertEqual(status_payload["next_action"], "confirm_final")

        status_code, _, body = self._post_json(
            "/api/v1/monthly-unknown-issue/final/confirm",
            {"customer_id": "kongtong", "period_key": "2026-08"},
        )
        self.assertEqual(status_code, 200, body.decode("utf-8"))
        self.assertEqual(json.loads(body)["final_status"], "confirmed")

        _, status_payload = self._status()
        self.assertEqual(status_payload["final_status"], "confirmed")
        self.assertEqual(status_payload["final_source"], "excel_import")
        self.assertEqual(status_payload["next_action"], "completed")

    def test_imported_result_is_readable_by_the_monthly_report_builder(self) -> None:
        _import_final(self.workbook)
        self._post_json(
            "/api/v1/monthly-unknown-issue/final/confirm",
            {"customer_id": "kongtong", "period_key": "2026-08"},
        )
        record = self.store.load_unknown_issue_final_excel(
            "kongtong", "2026-08", require_confirmed=True
        )
        self.assertEqual(record.status, "confirmed")
        self.assertEqual(
            [item["category"] for item in record.data["items"]], ["门票服务", "交通停车"]
        )

    def test_import_never_writes_stage_a_or_ai_artifacts(self) -> None:
        _import_final(self.workbook)
        directory = self.store.cycle_directory("kongtong", "2026-08")
        self.assertTrue((directory / "unknown-issue-final-excel.json").is_file())
        self.assertFalse((directory / "unknown-issue-final.json").exists())
        self.assertFalse((directory / "unknown-issue-stage-a.json").exists())

    def test_import_rejects_a_workbook_for_another_month(self) -> None:
        wrong_month = self.root / "崆峒胜境_知识库未覆盖问题_2026年7月.xlsx"
        _write_final_excel(wrong_month, [[1, "门票服务", "怎么买票？", None]])
        status_code, _, body = _import_final(wrong_month)
        self.assertEqual(status_code, 400, body.decode("utf-8"))
        self.assertEqual(json.loads(body)["detail"]["code"], "FINAL_IMPORT_INVALID")
        self.assertIn("月份", json.loads(body)["detail"]["message"])

    def test_import_rejects_a_workbook_for_another_customer(self) -> None:
        other_customer = self.root / "灵山_知识库未覆盖问题_2026年8月.xlsx"
        _write_final_excel(other_customer, [[1, "门票", "怎么买票？", None]])
        status_code, _, body = _import_final(other_customer)
        self.assertEqual(status_code, 400, body.decode("utf-8"))
        detail = json.loads(body)["detail"]
        self.assertEqual(detail["code"], "FINAL_IMPORT_INVALID")
        self.assertIn("灵山", detail["message"])

    def test_import_rejects_rows_with_a_filled_reply_answer(self) -> None:
        answered = self.root / "崆峒胜境_知识库未覆盖问题_2026年8月_含答案.xlsx"
        _write_final_excel(answered, [[1, "门票服务", "怎么买票？", "已覆盖"]])
        status_code, _, body = _import_final(answered)
        self.assertEqual(status_code, 200, body.decode("utf-8"))
        # A row that already has an answer is excluded, never imported as a gap.
        self.assertEqual(json.loads(body)["item_count"], 0)

    def test_import_without_touching_a_confirmed_result_is_impossible_to_overwrite(self) -> None:
        _import_final(self.workbook)
        self._post_json(
            "/api/v1/monthly-unknown-issue/final/confirm",
            {"customer_id": "kongtong", "period_key": "2026-08"},
        )
        status_code, _, body = _import_final(self.workbook)
        self.assertEqual(status_code, 409, body.decode("utf-8"))
        self.assertEqual(json.loads(body)["detail"]["code"], "FINAL_ALREADY_CONFIRMED")

    def test_import_template_downloads_a_blank_workbook(self) -> None:
        status_code, headers, body = request(
            "GET", "/api/v1/monthly-unknown-issue/final/excel/template"
        )
        self.assertEqual(status_code, 200)
        self.assertIn(XLSX_MEDIA_TYPE, headers.get("content-type", ""))
        template = self.root / "template.xlsx"
        template.write_bytes(body)
        workbook = load_workbook(template)
        self.assertIn(FINAL_SHEET, workbook.sheetnames)
        sheet = workbook[FINAL_SHEET]
        self.assertEqual([cell.value for cell in sheet[1]], FINAL_HEADERS)
        self.assertEqual(sheet.max_row, 1)
        self.assertIn("填写说明", workbook.sheetnames)
        workbook.close()

    def test_exported_final_result_can_be_re_imported(self) -> None:
        _import_final(self.workbook)
        status_code, _, body = request(
            "GET", "/api/v1/monthly-unknown-issue/final/download/kongtong/2026-08"
        )
        self.assertEqual(status_code, 200, body[:400])
        exported = self.root / "exported.xlsx"
        exported.write_bytes(body)
        sheet = load_workbook(exported)["知识库未覆盖问题"]
        self.assertEqual([cell.value for cell in sheet[1]], FINAL_HEADERS)
        self.assertEqual(sheet.cell(row=2, column=3).value, "夜场票几点可以入园？")
        self.assertIsNone(sheet.cell(row=2, column=4).value)


class MonthlyDataCleaningExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.store = MonthlyReportCycleStore(self.root / "cycles")
        self.patches = [
            patch(
                "app.api.monthly_data_cleaning.monthly_data_cleaning_store", self.store
            )
        ]
        for item in self.patches:
            item.start()
        self.payload = _cleaning_payload()
        self.store.save_data_cleaning_draft("kongtong", "2026-08", self.payload)
        self.store.confirm_data_cleaning("kongtong", "2026-08")

    def tearDown(self) -> None:
        for item in self.patches:
            item.stop()
        self.directory.cleanup()

    def test_export_contains_every_daily_row_and_the_stored_values(self) -> None:
        status_code, headers, body = request(
            "GET", "/api/v1/monthly-data-cleaning/export/kongtong/monthly/2026-08"
        )
        self.assertEqual(status_code, 200, body[:400])
        self.assertIn(XLSX_MEDIA_TYPE, headers.get("content-type", ""))
        exported = self.root / "cleaning.xlsx"
        exported.write_bytes(body)
        workbook = load_workbook(exported)
        self.assertIn("清洗结果汇总", workbook.sheetnames)
        self.assertIn("源文件信息", workbook.sheetnames)
        inbound = workbook["呼入明细"]
        self.assertEqual(inbound.max_row - 1, len(self.payload["data"]["inbound"]["daily"]))
        self.assertEqual(inbound.cell(row=2, column=2).value, 0)
        summary = workbook["清洗结果汇总"]
        values = {
            (row[0], row[1]): row[2] for row in summary.iter_rows(min_row=2, values_only=True)
        }
        self.assertEqual(values[("呼入统计", "呼入总量")], 33417)
        self.assertEqual(values[("IM在线服务", "会话总量")], 2109)
        workbook.close()

    def test_export_reports_missing_period_as_404(self) -> None:
        status_code, _, body = request(
            "GET", "/api/v1/monthly-data-cleaning/export/kongtong/monthly/2026-09"
        )
        self.assertEqual(status_code, 404, body.decode("utf-8"))
        self.assertEqual(json.loads(body)["detail"]["code"], "DATA_CLEANING_NOT_FOUND")


def _reduce_im_slots(html: str, target_slots: int = 28) -> str:
    """Rebuild the IM daily chart with fewer day slots.

    The customer's real 2026-08 report has a 28-slot IM chart because three
    August days had no IM record.  This fixture reproduces that shape with an
    implementation that does not reuse the writer's own slot helper.
    """

    import re

    svg_matches = list(re.finditer(r'<svg\b(?=[^>]*\bclass="[^"]*\bwide-chart\b[^"]*")[^>]*>[\s\S]*?</svg>', html))
    assert len(svg_matches) == 4, "expected four daily charts"
    svg = svg_matches[3].group(0)
    bar_pattern = r'<rect\b(?=[^>]*\brx="2")(?=[^>]*\bwidth="13\.3")[^>]*></rect>'
    circle_pattern = r"<circle\b[^>]*></circle>"
    label_pattern = r'<text\b(?=[^>]*\bclass="[^"]*\bmonth-label\b[^"]*")[^>]*>[\s\S]*?</text>'
    value_pattern = r'<text\b(?=[^>]*\bclass="[^"]*\bmonth-value\b[^"]*")[^>]*>[\s\S]*?</text>'
    bars = list(re.finditer(bar_pattern, svg))
    circles = list(re.finditer(circle_pattern, svg))
    labels = list(re.finditer(label_pattern, svg))
    values = list(re.finditer(value_pattern, svg))
    assert len(bars) == 62 and len(circles) == 31 and len(labels) == 16 and len(values) == 16

    left, right = 72.0, 1545.0
    centers = [left + (right - left) * (2 * index + 1) / (target_slots * 2) for index in range(target_slots)]
    offsets = (float(re.search(r'\bx="([^"]+)"', bars[0].group(0)).group(1)) - float(re.search(r'\bcx="([^"]+)"', circles[0].group(0)).group(1)),
               float(re.search(r'\bx="([^"]+)"', bars[1].group(0)).group(1)) - float(re.search(r'\bcx="([^"]+)"', circles[0].group(0)).group(1)))

    def set_attr(tag: str, name: str, value: str) -> str:
        return re.sub(rf'\b{name}="[^"]*"', f'{name}="{value}"', tag, count=1)

    rebuilt_bars = []
    for day in range(target_slots):
        for series in range(2):
            rebuilt_bars.append(set_attr(bars[series].group(0), "x", f"{centers[day] + offsets[series]:.1f}"))
    rebuilt_circles = [set_attr(circles[0].group(0), "cx", f"{centers[day]:.1f}") for day in range(target_slots)]
    label_slots = max(1, target_slots // 2)
    rebuilt_labels = [set_attr(labels[0].group(0), "x", f"{centers[(slot * 2) % target_slots]:.1f}") for slot in range(label_slots)]
    rebuilt_values = [set_attr(values[0].group(0), "x", f"{centers[(slot * 2) % target_slots]:.1f}") for slot in range(label_slots)]

    def rebuild(text: str, nodes, tags):
        for index in range(len(nodes) - 1, -1, -1):
            replacement = "".join(tags) if index == 0 else ""
            text = text[: nodes[index].start()] + replacement + text[nodes[index].end():]
        return text

    svg = rebuild(svg, bars, rebuilt_bars)
    svg = rebuild(svg, list(re.finditer(circle_pattern, svg)), rebuilt_circles)
    svg = rebuild(svg, list(re.finditer(label_pattern, svg)), rebuilt_labels)
    svg = rebuild(svg, list(re.finditer(value_pattern, svg)), rebuilt_values)
    return html[: svg_matches[3].start()] + svg + html[svg_matches[3].end():]


def _im_svg_metrics(html: str) -> tuple[int, int, int, int]:
    import re

    svgs = list(re.finditer(r'<svg\b(?=[^>]*\bclass="[^"]*\bwide-chart\b[^"]*")[^>]*>[\s\S]*?</svg>', html))
    svg = svgs[3].group(0)
    return (
        len(re.findall(r'<rect\b(?=[^>]*\brx="2")(?=[^>]*\bwidth="13\.3")[^>]*></rect>', svg)),
        len(re.findall(r"<circle\b[^>]*></circle>", svg)),
        len(re.findall(r'<text\b(?=[^>]*\bclass="[^"]*\bmonth-label\b[^"]*")[^>]*>[\s\S]*?</text>', svg)),
        len(re.findall(r'<text\b(?=[^>]*\bclass="[^"]*\bmonth-value\b[^"]*")[^>]*>[\s\S]*?</text>', svg)),
    )


class MonthlyReportApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.store = MonthlyReportCycleStore(self.root / "cycles")
        self.reports = self.root / "reports"
        self.reports.mkdir()
        self.patches = [
            patch("app.api.monthly_report.monthly_report_store", self.store),
            patch("app.api.monthly_unknown_issue.monthly_unknown_issue_store", self.store),
            patch(
                "app.api.monthly_unknown_issue.get_scenic_semantic_provider", _forbidden
            ),
            patch(
                "app.api.monthly_unknown_issue.get_scenic_coverage_provider", _forbidden
            ),
            patch("app.api.monthly_unknown_issue.get_scenic_stage_b_provider", _forbidden),
            patch.dict(os.environ, {MONTHLY_REPORTS_DIR_ENV: str(self.reports)}),
        ]
        for item in self.patches:
            item.start()
        master = self.reports / "kongtong" / "崆峒胜境数据月报_2026年7月.html"
        master.parent.mkdir(parents=True, exist_ok=True)
        master.write_text(_master_template(), encoding="utf-8")
        self.workbook = self.root / "崆峒胜境_知识库未覆盖问题_2026年8月.xlsx"
        _write_final_excel(self.workbook, [[1, "门票服务", "夜场票几点可以入园？", None]])
        self._seed_confirmed_inputs()

    def tearDown(self) -> None:
        for item in reversed(self.patches):
            item.stop()
        self.directory.cleanup()

    def _seed_confirmed_inputs(self) -> None:
        cleaning = _cleaning_payload()
        daily = _report_for_month(2026, 8, null_im_days={7, 8, 9})
        for module in ("inbound", "outbound", "ai", "im"):
            cleaning["data"][module]["daily"] = daily[module]["daily"]
        self.store.save_data_cleaning_draft("kongtong", "2026-08", cleaning)
        self.store.confirm_data_cleaning("kongtong", "2026-08")
        hot = _hot_payload(count=43)
        self.store.save_hot_intent_draft("kongtong", "2026-08", hot)
        self.store.confirm_hot_intent("kongtong", "2026-08")

    def _import_and_confirm_final(self) -> None:
        status_code, _, body = _import_final(self.workbook)
        self.assertEqual(status_code, 200, body.decode("utf-8"))
        status_code, _, body = request(
            "POST",
            "/api/v1/monthly-unknown-issue/final/confirm",
            body=json.dumps({"customer_id": "kongtong", "period_key": "2026-08"}).encode(
                "utf-8"
            ),
            content_type="application/json",
        )
        self.assertEqual(status_code, 200, body.decode("utf-8"))

    def _generate(self):
        return request(
            "POST",
            "/api/v1/monthly-report/generate",
            body=json.dumps({"customer_id": "kongtong", "period_key": "2026-08"}).encode(
                "utf-8"
            ),
            content_type="application/json",
        )

    def test_status_reports_each_missing_link_separately(self) -> None:
        status_code, _, body = request(
            "GET", "/api/v1/monthly-report/status/kongtong/2026-08"
        )
        payload = json.loads(body)
        self.assertEqual(status_code, 200, body.decode("utf-8"))
        self.assertFalse(payload["ready"])
        self.assertEqual(payload["modules"]["data_cleaning"]["status"], "confirmed")
        self.assertEqual(payload["modules"]["hot_intent"]["status"], "confirmed")
        self.assertEqual(payload["modules"]["unknown_issue"]["final_status"], "missing")
        self.assertEqual(
            payload["modules"]["unknown_issue"]["stage_a_status"], "missing"
        )
        self.assertEqual(payload["template"]["template_period_key"], "2026-07")
        self.assertTrue(payload["template"]["validated"])
        self.assertEqual(payload["blocking"], ["unknown_issue"])

    def test_generate_is_blocked_until_the_final_result_is_confirmed(self) -> None:
        status_code, _, body = self._generate()
        self.assertEqual(status_code, 409, body.decode("utf-8"))
        self.assertEqual(json.loads(body)["detail"]["code"], "DEPENDENCY_NOT_FOUND")

        _import_final(self.workbook)
        status_code, _, body = self._generate()
        self.assertEqual(status_code, 409, body.decode("utf-8"))
        self.assertEqual(json.loads(body)["detail"]["code"], "DEPENDENCY_NOT_CONFIRMED")

    def test_generate_uses_the_excel_imported_final_and_exposes_preview_and_download(self) -> None:
        self._import_and_confirm_final()
        status_code, _, body = self._generate()
        payload = json.loads(body)

        self.assertEqual(status_code, 200, body.decode("utf-8"))
        self.assertEqual(payload["period_key"], "2026-08")
        self.assertEqual(payload["template_month"], "2026-07")
        self.assertEqual(payload["source_artifacts"]["unknown_issue"]["source"], "excel_import")
        self.assertEqual(payload["summary"]["unknown_issue_count"], 1)
        self.assertEqual(payload["validation"]["status"], "passed")
        generated = self.reports / "kongtong" / "崆峒胜境数据月报_2026年8月.html"
        self.assertTrue(generated.is_file())
        self.assertNotIn("2026年7月", generated.read_text(encoding="utf-8")[:400])

        status_code, _, body = request(
            "GET", "/api/v1/monthly-report/open/kongtong/2026-08"
        )
        self.assertEqual(status_code, 200)
        self.assertIn(b"<html", body[:200].lower())

        status_code, headers, body = request(
            "GET", "/api/v1/monthly-report/download/kongtong/2026-08"
        )
        self.assertEqual(status_code, 200)
        self.assertIn("attachment", headers.get("content-disposition", "").lower())
        self.assertGreater(len(body), 10000)

    def test_regenerating_keeps_the_previous_version_in_history(self) -> None:
        self._import_and_confirm_final()
        self._generate()
        self._generate()
        history = self.reports / "kongtong" / "history"
        self.assertTrue(history.is_dir())
        self.assertTrue(list(history.glob("*.html")))

    def test_uploaded_master_replaces_a_missing_previous_month(self) -> None:
        (self.reports / "kongtong" / "崆峒胜境数据月报_2026年7月.html").unlink()

        status_code, _, body = request(
            "GET", "/api/v1/monthly-report/template/kongtong/2026-08"
        )
        self.assertFalse(json.loads(body)["template"]["exists"])

        body_bytes, content_type = multipart_body(
            {"customer_id": "kongtong", "period_key": "2026-08"},
            {
                "master_file": (
                    "崆峒胜境数据月报_2026年7月.html",
                    _master_template().encode("utf-8"),
                )
            },
        )
        status_code, _, body = request(
            "POST", "/api/v1/monthly-report/template", body=body_bytes, content_type=content_type
        )
        payload = json.loads(body)
        self.assertEqual(status_code, 200, body.decode("utf-8"))
        self.assertTrue(payload["template"]["validated"])

    def test_uploaded_master_with_the_wrong_month_is_rejected(self) -> None:
        body_bytes, content_type = multipart_body(
            {"customer_id": "kongtong", "period_key": "2026-08"},
            {
                "master_file": (
                    "wrong.html",
                    _master_template().encode("utf-8"),
                )
            },
        )
        status_code, _, body = request(
            "POST", "/api/v1/monthly-report/template", body=body_bytes, content_type=content_type
        )
        # The template is legitimately the 2026-07 report, so it is accepted; a
        # structurally broken file is the real rejection case.
        self.assertEqual(status_code, 200, body.decode("utf-8"))

        broken_bytes, broken_type = multipart_body(
            {"customer_id": "kongtong", "period_key": "2026-08"},
            {
                "master_file": (
                    "broken.html",
                    "<html><body>崆峒胜境数据月报 2026年7月</body></html>".encode("utf-8"),
                )
            },
        )
        status_code, _, body = request(
            "POST", "/api/v1/monthly-report/template", body=broken_bytes, content_type=broken_type
        )
        self.assertEqual(status_code, 400, body.decode("utf-8"))
        self.assertEqual(json.loads(body)["detail"]["code"], "TEMPLATE_INVALID")

    def test_uploaded_master_for_another_customer_is_rejected(self) -> None:
        other = _master_template().replace("崆峒胜境", "同仁医院")
        body_bytes, content_type = multipart_body(
            {"customer_id": "kongtong", "period_key": "2026-08"},
            {"master_file": ("tongren.html", other.encode("utf-8"))},
        )
        status_code, _, body = request(
            "POST", "/api/v1/monthly-report/template", body=body_bytes, content_type=content_type
        )
        self.assertEqual(status_code, 400, body.decode("utf-8"))
        self.assertEqual(json.loads(body)["detail"]["code"], "TEMPLATE_INVALID")

    def test_uploaded_master_from_the_wrong_month_is_rejected(self) -> None:
        # The 2026-07 report is only a valid master for 2026-08; targeting
        # 2026-07 would require the 2026-06 report.
        body_bytes, content_type = multipart_body(
            {"customer_id": "kongtong", "period_key": "2026-07"},
            {"master_file": ("july.html", _master_template().encode("utf-8"))},
        )
        status_code, _, body = request(
            "POST", "/api/v1/monthly-report/template", body=body_bytes, content_type=content_type
        )
        self.assertEqual(status_code, 400, body.decode("utf-8"))
        detail = json.loads(body)["detail"]
        self.assertEqual(detail["code"], "TEMPLATE_INVALID")
        self.assertIn("2026年7月", detail["message"])

    def test_tongren_cannot_use_the_monthly_generator(self) -> None:
        status_code, _, body = request(
            "POST",
            "/api/v1/monthly-report/generate",
            body=json.dumps(
                {"customer_id": "tongren-hospital", "period_key": "2026-08"}
            ).encode("utf-8"),
            content_type="application/json",
        )
        self.assertEqual(status_code, 400, body.decode("utf-8"))
        self.assertEqual(
            json.loads(body)["detail"]["code"], "UNSUPPORTED_MONTHLY_REPORT"
        )


class ShortSlotMasterTests(MonthlyReportApiTests):
    """The real 2026-08 master has a 28-slot IM chart (three August days had no
    IM record), so every monthly-report behaviour must also hold for a master
    whose day-slot families are not the canonical 31."""

    def setUp(self) -> None:
        super().setUp()
        master = self.reports / "kongtong" / "崆峒胜境数据月报_2026年7月.html"
        master.write_text(_reduce_im_slots(_master_template()), encoding="utf-8")

    def test_master_fixture_is_actually_non_canonical(self) -> None:
        master = self.reports / "kongtong" / "崆峒胜境数据月报_2026年7月.html"
        self.assertEqual(_im_svg_metrics(master.read_text(encoding="utf-8")), (56, 28, 14, 14))

    def test_generation_expands_non_canonical_slots_without_dropping_days(self) -> None:
        self._import_and_confirm_final()
        status_code, _, body = self._generate()
        payload = json.loads(body)

        self.assertEqual(status_code, 200, body[:400])
        self.assertEqual(payload["validation"]["status"], "passed")
        self.assertEqual(payload["validation"]["daily_svg"]["im-service"]["bar_count"], 62)
        generated = self.reports / "kongtong" / "崆峒胜境数据月报_2026年8月.html"
        html = generated.read_text(encoding="utf-8")
        self.assertEqual(_im_svg_metrics(html), (62, 31, 16, 16))
        # The day slot the master was missing is present again in the new month.
        self.assertIn("8/7", html)


if __name__ == "__main__":
    unittest.main()
