from __future__ import annotations

import asyncio
import json
import re
import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

from app.main import app
from app.services.weekly_report_pipeline import AIReadDataGenerationError
from openpyxl import load_workbook
from openpyxl.utils.datetime import to_excel


XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAIN_DATA_FILE = Path(
    r"D:\B月报&周报\同仁医院\2026.08.17-08.23\html\AI读取数据表（08.17-08.23）.xlsx"
)
HOT_INTENT_FILE = Path(
    r"D:\B月报&周报\同仁医院\2026.08.17-08.23\html\同仁医院本期热门意图--新.xlsx"
)
KNOWLEDGE_BASE_FILE = Path(
    r"D:\B月报&周报\同仁医院\2026.08.17-08.23\html\同仁医院AI知识库全集.xlsx"
)
HISTORICAL_FILES_AVAILABLE = all(
    path.is_file() for path in (MAIN_DATA_FILE, HOT_INTENT_FILE, KNOWLEDGE_BASE_FILE)
)
RAW_CURRENT_ROOT = Path(r"D:\B月报&周报\同仁医院\2026.08.24-08.30")
RAW_CALL_DETAIL_FILE = RAW_CURRENT_ROOT / "通话详单20260831110756_1.xlsx"
RAW_SERVICE_AI_FILE = RAW_CURRENT_ROOT / "20260831110959260同仁医院.xlsx"
RAW_AI_STATISTICS_FILE = RAW_CURRENT_ROOT / "export-knowledge (50).xlsx"
RAW_PREVIOUS_AI_READ_FILE = Path(
    r"D:\B月报&周报\同仁医院\2026.08.17-08.23\html\AI读取数据表（08.17-08.23）.xlsx"
)
RAW_HOT_INTENT_FILE = RAW_CURRENT_ROOT / "html" / "同仁医院本期热门意图--新 (4).xlsx"
RAW_KNOWLEDGE_BASE_FILE = RAW_CURRENT_ROOT / "html" / "同仁医院AI知识库全集.xlsx"
RAW_HISTORICAL_FILES_AVAILABLE = all(
    path.is_file()
    for path in (
        RAW_CALL_DETAIL_FILE,
        RAW_SERVICE_AI_FILE,
        RAW_AI_STATISTICS_FILE,
        RAW_PREVIOUS_AI_READ_FILE,
        RAW_HOT_INTENT_FILE,
        RAW_KNOWLEDGE_BASE_FILE,
    )
)


def multipart_body(
    files: dict[str, tuple[str, bytes]], fields: dict[str, str] | None = None
) -> tuple[bytes, str]:
    boundary = "----CodexWeeklyReportBoundary"
    body = bytearray()
    for name, value in (fields or {}).items():
        body.extend(f"--{boundary}\r\n".encode())
        body.extend(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        body.extend(value.encode("utf-8"))
        body.extend(b"\r\n")
    for name, (filename, content) in files.items():
        body.extend(f"--{boundary}\r\n".encode())
        body.extend(
            (
                f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
                f"Content-Type: {XLSX_MEDIA_TYPE}\r\n\r\n"
            ).encode("utf-8")
        )
        body.extend(content)
        body.extend(b"\r\n")
    body.extend(f"--{boundary}--\r\n".encode())
    return bytes(body), f"multipart/form-data; boundary={boundary}"


async def asgi_request(
    method: str,
    path: str,
    *,
    body: bytes = b"",
    content_type: str | None = None,
) -> tuple[int, dict[str, str], bytes]:
    parsed = urlsplit(path)
    headers = [(b"host", b"testserver")]
    if content_type:
        headers.append((b"content-type", content_type.encode("latin-1")))
    if body:
        headers.append((b"content-length", str(len(body)).encode("ascii")))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "http",
        "path": parsed.path,
        "raw_path": parsed.path.encode("utf-8"),
        "query_string": parsed.query.encode("ascii"),
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    request_sent = False
    messages: list[dict] = []

    async def receive() -> dict:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict) -> None:
        messages.append(message)

    await app(scope, receive, send)
    start = next(item for item in messages if item["type"] == "http.response.start")
    response_headers = {
        key.decode("latin-1"): value.decode("latin-1") for key, value in start["headers"]
    }
    response_body = b"".join(
        item.get("body", b"")
        for item in messages
        if item["type"] == "http.response.body"
    )
    return start["status"], response_headers, response_body


def request(method: str, path: str, **kwargs):
    return asyncio.run(asgi_request(method, path, **kwargs))


def raw_historical_files(previous_file: Path = RAW_PREVIOUS_AI_READ_FILE) -> dict[str, tuple[str, bytes]]:
    return {
        "call_detail_file": (RAW_CALL_DETAIL_FILE.name, RAW_CALL_DETAIL_FILE.read_bytes()),
        "service_ai_file": (RAW_SERVICE_AI_FILE.name, RAW_SERVICE_AI_FILE.read_bytes()),
        "ai_statistics_file": (RAW_AI_STATISTICS_FILE.name, RAW_AI_STATISTICS_FILE.read_bytes()),
        "previous_ai_read_file": (previous_file.name, previous_file.read_bytes()),
        "hot_intent_file": (RAW_HOT_INTENT_FILE.name, RAW_HOT_INTENT_FILE.read_bytes()),
        "knowledge_base_file": (
            RAW_KNOWLEDGE_BASE_FILE.name,
            RAW_KNOWLEDGE_BASE_FILE.read_bytes(),
        ),
    }


def embedded_report_data(payload: dict[str, object]) -> dict[str, object]:
    status_code, _, html_bytes = request("GET", str(payload["open_url"]))
    if status_code != 200:
        raise AssertionError(f"无法读取生成HTML，HTTP {status_code}")
    match = re.search(
        r'<script id="report-data" type="application/json">\s*(.*?)\s*</script>',
        html_bytes.decode("utf-8"),
        re.DOTALL,
    )
    if match is None:
        raise AssertionError("生成HTML缺少report-data")
    return json.loads(match.group(1))


class WeeklyReportApiValidationTests(unittest.TestCase):
    def test_missing_required_file_returns_clear_error(self) -> None:
        body, content_type = multipart_body({})
        status_code, _, response_body = request(
            "POST",
            "/api/v1/weekly-report/generate",
            body=body,
            content_type=content_type,
        )
        self.assertEqual(status_code, 400)
        payload = json.loads(response_body)
        self.assertEqual(payload["detail"]["code"], "INVALID_INPUT")
        self.assertIn("AI读取数据表Excel", payload["detail"]["message"])

    def test_missing_raw_file_returns_clear_error(self) -> None:
        body, content_type = multipart_body({})
        status_code, _, response_body = request(
            "POST",
            "/api/v1/weekly-report/generate-from-raw",
            body=body,
            content_type=content_type,
        )
        self.assertEqual(status_code, 400)
        payload = json.loads(response_body)
        self.assertEqual(payload["detail"]["code"], "INVALID_INPUT")
        self.assertIn("本期通话详单Excel", payload["detail"]["message"])

    def test_raw_pipeline_stage_error_is_returned_without_stack_trace(self) -> None:
        files = {
            "call_detail_file": ("call.xlsx", b"xlsx"),
            "service_ai_file": ("service.xlsx", b"xlsx"),
            "ai_statistics_file": ("ai.xlsx", b"xlsx"),
            "previous_ai_read_file": ("previous.xlsx", b"xlsx"),
            "hot_intent_file": ("intent.xlsx", b"xlsx"),
            "knowledge_base_file": ("knowledge.xlsx", b"xlsx"),
        }
        body, content_type = multipart_body(files)
        with patch(
            "app.api.weekly_report.generate_weekly_report_from_raw",
            side_effect=AIReadDataGenerationError("月度AI解决率必须在0%到100%之间。"),
        ):
            status_code, _, response_body = request(
                "POST",
                "/api/v1/weekly-report/generate-from-raw",
                body=body,
                content_type=content_type,
            )
        self.assertEqual(status_code, 400)
        payload = json.loads(response_body)
        self.assertEqual(payload["detail"]["code"], "RAW_PIPELINE_FAILED")
        self.assertEqual(
            payload["detail"]["message"],
            "AI读取数据生成失败：月度AI解决率必须在0%到100%之间。",
        )
        self.assertNotIn("Traceback", response_body.decode("utf-8"))

    def test_monthly_update_requires_both_fields(self) -> None:
        files = {
            "call_detail_file": ("call.xlsx", b"xlsx"),
            "service_ai_file": ("service.xlsx", b"xlsx"),
            "ai_statistics_file": ("ai.xlsx", b"xlsx"),
            "previous_ai_read_file": ("previous.xlsx", b"xlsx"),
            "hot_intent_file": ("intent.xlsx", b"xlsx"),
            "knowledge_base_file": ("knowledge.xlsx", b"xlsx"),
        }
        body, content_type = multipart_body(files, {"monthly_ai_month": "2026-08"})
        status_code, _, response_body = request(
            "POST",
            "/api/v1/weekly-report/generate-from-raw",
            body=body,
            content_type=content_type,
        )
        self.assertEqual(status_code, 400)
        payload = json.loads(response_body)
        self.assertEqual(payload["detail"]["code"], "INVALID_INPUT")
        self.assertEqual(
            payload["detail"]["message"],
            "请同时填写月份和月度AI解决率，或全部留空。",
        )

    def test_cross_month_named_upload_reaches_pipeline_without_api_block(self) -> None:
        files = {
            "call_detail_file": ("本期通话详单08.31-09.06.xlsx", b"xlsx"),
            "service_ai_file": ("service.xlsx", b"xlsx"),
            "ai_statistics_file": ("ai.xlsx", b"xlsx"),
            "previous_ai_read_file": ("previous.xlsx", b"xlsx"),
            "hot_intent_file": ("intent.xlsx", b"xlsx"),
            "knowledge_base_file": ("knowledge.xlsx", b"xlsx"),
        }
        body, content_type = multipart_body(files)

        expected_ai_read_content = b"same-pipeline-ai-read-workbook"

        def fake_pipeline(**kwargs):
            Path(kwargs["output_html"]).write_text("<html></html>", encoding="utf-8")
            intermediate_directory = Path(kwargs["intermediate_directory"])
            intermediate_directory.mkdir(parents=True, exist_ok=True)
            ai_read_workbook = intermediate_directory / "AI读取数据表_自动生成.xlsx"
            ai_read_workbook.write_bytes(expected_ai_read_content)
            return SimpleNamespace(
                report_data={
                    "basicInfo": {
                        "reportPeriod": {
                            "startDate": "2026-08-31",
                            "endDate": "2026-09-06",
                            "displayText": "2026.8.31—2026.9.6",
                        }
                    }
                },
                ai_read_validation={"summary": {"passed": 4}},
                report_data_checks=(),
                html_checks=(),
                intermediate_files={"aiReadWorkbook": ai_read_workbook},
            )

        with patch(
            "app.api.weekly_report.generate_weekly_report_from_raw",
            side_effect=fake_pipeline,
        ) as pipeline_mock:
            status_code, _, response_body = request(
                "POST",
                "/api/v1/weekly-report/generate-from-raw",
                body=body,
                content_type=content_type,
            )
        self.assertEqual(status_code, 200)
        payload = json.loads(response_body)
        self.assertEqual(payload["report_period"]["start_date"], "2026-08-31")
        self.assertEqual(payload["ai_read_file_name"], "AI读取数据表（08.31-09.06）.xlsx")
        download_status, download_headers, download_body = request(
            "GET", payload["ai_read_download_url"]
        )
        self.assertEqual(download_status, 200)
        self.assertEqual(download_body, expected_ai_read_content)
        self.assertTrue(download_headers["content-type"].startswith(XLSX_MEDIA_TYPE))
        self.assertIsNone(pipeline_mock.call_args.kwargs["monthly_ai_month"])
        self.assertIsNone(pipeline_mock.call_args.kwargs["monthly_ai_resolution_rate"])
        self.assertIn("intermediate_directory", pipeline_mock.call_args.kwargs)

    def test_unknown_report_id_returns_clear_error(self) -> None:
        status_code, _, response_body = request(
            "GET", "/api/v1/weekly-report/download/not-found"
        )
        self.assertEqual(status_code, 404)
        self.assertIn("未找到本次周报", json.loads(response_body)["detail"]["message"])

    def test_unknown_or_path_like_ai_read_report_id_returns_404(self) -> None:
        for report_id in ("not-found", "..%2Fconfig%2Fai.json"):
            status_code, _, response_body = request(
                "GET", f"/api/v1/weekly-report/download-ai-read/{report_id}"
            )
            self.assertEqual(status_code, 404)
            payload = json.loads(response_body)
            self.assertEqual(payload["detail"]["code"], "AI_READ_RESULT_NOT_FOUND")


@unittest.skipUnless(HISTORICAL_FILES_AVAILABLE, "历史周报测试文件不可用")
class WeeklyReportHistoricalWebFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        body, content_type = multipart_body(
            {
                "call_ai_file": (MAIN_DATA_FILE.name, MAIN_DATA_FILE.read_bytes()),
                "hot_intent_file": (HOT_INTENT_FILE.name, HOT_INTENT_FILE.read_bytes()),
                "knowledge_base_file": (
                    KNOWLEDGE_BASE_FILE.name,
                    KNOWLEDGE_BASE_FILE.read_bytes(),
                ),
            },
            {"new_questions": "网页新增问题一\n网页新增问题二"},
        )
        cls.status_code, _, response_body = request(
            "POST",
            "/api/v1/weekly-report/generate",
            body=body,
            content_type=content_type,
        )
        cls.payload = json.loads(response_body)

    def test_historical_upload_generates_report(self) -> None:
        self.assertEqual(self.status_code, 200)
        self.assertEqual(self.payload["status"], "completed")
        self.assertEqual(self.payload["message"], "周报生成完成")
        self.assertEqual(
            self.payload["report_period"],
            {
                "start_date": "2026-08-17",
                "end_date": "2026-08-23",
                "display_text": "2026.8.17—2026.8.23",
            },
        )
        self.assertGreaterEqual(self.payload["validation_checks"], 14)

    def test_open_and_download_return_the_same_generated_html(self) -> None:
        open_status, open_headers, open_body = request("GET", self.payload["open_url"])
        download_status, download_headers, download_body = request(
            "GET", self.payload["download_url"]
        )
        self.assertEqual(open_status, 200)
        self.assertEqual(download_status, 200)
        self.assertTrue(open_headers["content-type"].startswith("text/html"))
        self.assertTrue(download_headers["content-type"].startswith("text/html"))
        self.assertNotIn("content-disposition", open_headers)
        self.assertIn("attachment", download_headers["content-disposition"])
        self.assertEqual(open_body, download_body)

    def test_generated_html_contains_expected_historical_data(self) -> None:
        status_code, _, html_bytes = request("GET", self.payload["open_url"])
        self.assertEqual(status_code, 200)
        html = html_bytes.decode("utf-8")
        match = re.search(
            r'<script id="report-data" type="application/json">\s*(.*?)\s*</script>',
            html,
            re.DOTALL,
        )
        self.assertIsNotNone(match)
        data = json.loads(match.group(1))
        self.assertEqual(
            sum(row["switchboard"] + row["service400"] for row in data["overview"]["daily"]),
            8407,
        )
        self.assertEqual(sum(row["within20s"] for row in data["serviceManual"]["daily"]), 1607)
        self.assertEqual(sum(row["sessions"] for row in data["aiService"]["daily"]), 2076)
        self.assertEqual(sum(row["resolved"] for row in data["aiService"]["daily"]), 1567)
        self.assertEqual(len(data["intent"]["top20"]), 20)
        self.assertEqual(len(data["intent"]["longTail"]), 84)
        self.assertEqual(len(data["knowledgeBase"]["rows"]), 482)
        self.assertEqual(data["intent"]["newQuestions"], ["网页新增问题一", "网页新增问题二"])
        self.assertNotIn("{{", html)
        self.assertNotIn("【在这里填写】", html)


@unittest.skipUnless(RAW_HISTORICAL_FILES_AVAILABLE, "08.24-08.30原始周报测试文件不可用")
class WeeklyReportRawHistoricalWebFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        body, content_type = multipart_body(raw_historical_files())
        cls.status_code, _, response_body = request(
            "POST",
            "/api/v1/weekly-report/generate-from-raw",
            body=body,
            content_type=content_type,
        )
        cls.payload = json.loads(response_body)

    def test_raw_upload_generates_report(self) -> None:
        self.assertEqual(self.status_code, 200)
        self.assertEqual(self.payload["status"], "completed")
        self.assertEqual(self.payload["source_mode"], "raw-data")
        self.assertEqual(
            self.payload["report_period"],
            {
                "start_date": "2026-08-24",
                "end_date": "2026-08-30",
                "display_text": "2026.8.24—2026.8.30",
            },
        )

    def test_raw_generated_html_contains_verified_business_results(self) -> None:
        status_code, _, html_bytes = request("GET", self.payload["open_url"])
        self.assertEqual(status_code, 200)
        html = html_bytes.decode("utf-8")
        match = re.search(
            r'<script id="report-data" type="application/json">\s*(.*?)\s*</script>',
            html,
            re.DOTALL,
        )
        self.assertIsNotNone(match)
        data = json.loads(match.group(1))
        self.assertEqual(data["meta"]["customerName"], "同仁医院")
        self.assertEqual(data["meta"]["currentWeekLabel"], "08.24-08.30")
        self.assertEqual(
            sum(row["switchboard"] + row["service400"] for row in data["overview"]["daily"]),
            8260,
        )
        self.assertEqual(sum(row["within20s"] for row in data["serviceManual"]["daily"]), 1730)
        self.assertAlmostEqual(
            sum(row["within20s"] for row in data["serviceManual"]["daily"])
            / sum(row["total"] for row in data["serviceManual"]["daily"]),
            1730 / 2654,
            places=9,
        )
        self.assertEqual(sum(row["sessions"] for row in data["aiService"]["daily"]), 1902)
        self.assertEqual(sum(row["resolved"] for row in data["aiService"]["daily"]), 1431)
        self.assertAlmostEqual(1431 / 1902, 0.752365930599, places=9)
        self.assertAlmostEqual(data["serviceManual"]["previous20sRate"], 59.45246022937481)
        self.assertAlmostEqual(data["aiService"]["previousResolutionRate"], 75.4816955684008)
        self.assertEqual(len(data["aiService"]["monthly"]), 16)
        self.assertEqual(data["aiService"]["monthly"][0]["month"], "2025.04")
        self.assertEqual(data["aiService"]["monthly"][-1]["month"], "2026.07")

    def test_raw_open_and_download_return_same_html(self) -> None:
        open_status, _, open_body = request("GET", self.payload["open_url"])
        download_status, download_headers, download_body = request(
            "GET", self.payload["download_url"]
        )
        self.assertEqual(open_status, 200)
        self.assertEqual(download_status, 200)
        self.assertIn("attachment", download_headers["content-disposition"])
        self.assertEqual(open_body, download_body)

    def test_generated_ai_read_workbook_can_be_downloaded_for_next_period(self) -> None:
        self.assertEqual(
            self.payload["ai_read_file_name"],
            "AI读取数据表（08.24-08.30）.xlsx",
        )
        status_code, headers, body = request("GET", self.payload["ai_read_download_url"])
        self.assertEqual(status_code, 200)
        self.assertTrue(headers["content-type"].startswith(XLSX_MEDIA_TYPE))
        self.assertIn("attachment", headers["content-disposition"])
        self.assertGreater(len(body), 0)

        with tempfile.TemporaryDirectory() as temp_directory:
            downloaded = Path(temp_directory) / "downloaded.xlsx"
            downloaded.write_bytes(body)
            workbook = load_workbook(downloaded, read_only=True, data_only=True)
            try:
                self.assertEqual(
                    workbook.sheetnames,
                    [
                        "数据汇总",
                        "总话量及接通率",
                        "AI全自动化率",
                        "极联云+AI",
                        "全自动解决率月度",
                        "通话详单",
                    ],
                )
            finally:
                workbook.close()


@unittest.skipUnless(RAW_HISTORICAL_FILES_AVAILABLE, "08.24-08.30原始周报测试文件不可用")
class WeeklyReportMonthlyUpdateWebFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        new_body, new_content_type = multipart_body(
            raw_historical_files(),
            {
                "monthly_ai_month": "2026-08",
                "monthly_ai_resolution_rate": "75.3%",
            },
        )
        new_status, _, new_response = request(
            "POST",
            "/api/v1/weekly-report/generate-from-raw",
            body=new_body,
            content_type=new_content_type,
        )
        cls.new_status = new_status
        cls.new_payload = json.loads(new_response)
        cls.new_data = embedded_report_data(cls.new_payload) if new_status == 200 else {}

        cls.temp = tempfile.TemporaryDirectory()
        updated_previous = Path(cls.temp.name) / "previous-with-2026-08.xlsx"
        shutil.copy2(RAW_PREVIOUS_AI_READ_FILE, updated_previous)
        workbook = load_workbook(updated_previous, data_only=True)
        monthly = workbook["全自动解决率月度"]
        monthly.delete_rows(2, 1)
        monthly.append([to_excel(date(2026, 8, 1)), 0.753])
        workbook.save(updated_previous)
        workbook.close()

        update_body, update_content_type = multipart_body(
            raw_historical_files(updated_previous),
            {
                "monthly_ai_month": "2026-08",
                "monthly_ai_resolution_rate": "75.8%",
            },
        )
        update_status, _, update_response = request(
            "POST",
            "/api/v1/weekly-report/generate-from-raw",
            body=update_body,
            content_type=update_content_type,
        )
        cls.update_status = update_status
        cls.update_payload = json.loads(update_response)
        cls.update_data = embedded_report_data(cls.update_payload) if update_status == 200 else {}

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temp.cleanup()

    def test_new_month_is_added_to_html_without_changing_weekly_ai_rate(self) -> None:
        self.assertEqual(self.new_status, 200)
        monthly = self.new_data["aiService"]["monthly"]
        self.assertEqual(len(monthly), 16)
        self.assertEqual(monthly[0]["month"], "2025.05")
        self.assertEqual(monthly[-1], {"month": "2026.08", "rate": 75.3})
        sessions = sum(row["sessions"] for row in self.new_data["aiService"]["daily"])
        resolved = sum(row["resolved"] for row in self.new_data["aiService"]["daily"])
        self.assertEqual((sessions, resolved), (1902, 1431))
        self.assertAlmostEqual(resolved / sessions, 0.752365930599, places=9)

    def test_existing_month_is_overwritten_without_second_window_shift(self) -> None:
        self.assertEqual(self.update_status, 200)
        monthly = self.update_data["aiService"]["monthly"]
        self.assertEqual(len(monthly), 16)
        self.assertEqual(monthly[0]["month"], "2025.05")
        august = [row for row in monthly if row["month"] == "2026.08"]
        self.assertEqual(august, [{"month": "2026.08", "rate": 75.8}])


if __name__ == "__main__":
    unittest.main()
