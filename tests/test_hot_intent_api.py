from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from openpyxl import Workbook, load_workbook

from app.main import app
from app.services.hot_intent_processor import process_and_export
from app.services.hot_intent_processor import WorkbookExportError


CURRENT_FILE = Path(r"D:\B月报&周报\同仁医院\2026.08.17-08.23\同仁医院本期热门意图.xlsx")
PREVIOUS_FILE = Path(r"D:\B月报&周报\同仁医院\2026.08.17-08.23\同仁医院上期热门意图.xlsx")
HISTORICAL_FILES_AVAILABLE = CURRENT_FILE.exists() and PREVIOUS_FILE.exists()
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def create_workbook(path: Path, *, sheet_name: str = "问题", headers=None, rows=None) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = sheet_name
    sheet.append(headers or ["场景名称", "意图名称", "命中次数"])
    for row in rows or [["有效场景", "测试意图", 1]]:
        sheet.append(row)
    workbook.save(path)
    workbook.close()


def multipart_body(
    fields: dict[str, str],
    files: dict[str, tuple[str, bytes]],
) -> tuple[bytes, str]:
    boundary = "----CodexHotIntentBoundary"
    body = bytearray()
    for name, value in fields.items():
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
            ).encode()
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
    start = next(message for message in messages if message["type"] == "http.response.start")
    response_headers = {
        key.decode("latin-1"): value.decode("latin-1")
        for key, value in start["headers"]
    }
    response_body = b"".join(
        message.get("body", b"")
        for message in messages
        if message["type"] == "http.response.body"
    )
    return start["status"], response_headers, response_body


def request(method: str, path: str, **kwargs):
    return asyncio.run(asgi_request(method, path, **kwargs))


def post_analysis(
    *,
    current: Path | None,
    previous: Path | None,
    start_date: str | None = "2026-08-17",
    end_date: str | None = "2026-08-23",
    current_filename: str = "current.xlsx",
) -> tuple[int, dict[str, str], bytes]:
    fields = {}
    if start_date is not None:
        fields["start_date"] = start_date
    if end_date is not None:
        fields["end_date"] = end_date
    files = {}
    if current is not None:
        files["current_file"] = (current_filename, current.read_bytes())
    if previous is not None:
        files["previous_file"] = ("previous.xlsx", previous.read_bytes())
    body, content_type = multipart_body(fields, files)
    return request(
        "POST",
        "/api/v1/hot-intent/analyze",
        body=body,
        content_type=content_type,
    )


class HotIntentApiValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_directory = tempfile.TemporaryDirectory()
        self.temp_path = Path(self.temp_directory.name)
        self.valid = self.temp_path / "valid.xlsx"
        create_workbook(self.valid)

    def tearDown(self) -> None:
        self.temp_directory.cleanup()

    def test_missing_inputs_and_dates_return_business_messages(self) -> None:
        cases = (
            ({"current": None, "previous": self.valid}, "请上传本期Excel"),
            ({"current": self.valid, "previous": None}, "请上传上期Excel"),
            ({"current": self.valid, "previous": self.valid, "start_date": None}, "请填写开始日期"),
            ({"current": self.valid, "previous": self.valid, "end_date": None}, "请填写结束日期"),
        )
        for arguments, expected in cases:
            with self.subTest(expected=expected):
                status_code, _, body = post_analysis(**arguments)
                self.assertEqual(status_code, 400)
                self.assertIn(expected, json.loads(body)["detail"]["message"])

    def test_invalid_date_order_and_extension_are_rejected(self) -> None:
        status_code, _, body = post_analysis(
            current=self.valid,
            previous=self.valid,
            start_date="2026-08-24",
            end_date="2026-08-23",
        )
        self.assertEqual(status_code, 400)
        self.assertIn("开始日期不能晚于结束日期", json.loads(body)["detail"]["message"])

        status_code, _, body = post_analysis(
            current=self.valid,
            previous=self.valid,
            current_filename="current.csv",
        )
        self.assertEqual(status_code, 400)
        self.assertIn("仅支持 XLS / XLSX", json.loads(body)["detail"]["message"])

    def test_workbook_errors_are_safe_and_understandable(self) -> None:
        missing_sheet = self.temp_path / "missing-sheet.xlsx"
        create_workbook(missing_sheet, sheet_name="其他")
        missing_field = self.temp_path / "missing-field.xlsx"
        create_workbook(missing_field, headers=["场景名称", "意图名称"])
        invalid_number = self.temp_path / "invalid-number.xlsx"
        create_workbook(invalid_number, rows=[["有效场景", "测试意图", "非法数字"]])
        malformed_number = self.temp_path / "malformed-number.xlsx"
        create_workbook(malformed_number, rows=[["有效场景", "测试意图", "1,2"]])
        corrupt = self.temp_path / "corrupt.xlsx"
        corrupt.write_bytes(b"not-an-excel-workbook")

        cases = (
            (missing_sheet, "缺少工作表“问题”"),
            (missing_field, "缺少必需字段：命中次数"),
            (invalid_number, "无法转换为有效数字"),
            (malformed_number, "无法转换为有效数字"),
            (corrupt, "无法读取Excel文件"),
        )
        for current, expected in cases:
            with self.subTest(expected=expected):
                status_code, _, body = post_analysis(current=current, previous=self.valid)
                message = json.loads(body)["detail"]["message"]
                self.assertEqual(status_code, 400)
                self.assertIn(expected, message)
                self.assertNotIn("Traceback", message)

    def test_unknown_download_is_friendly(self) -> None:
        status_code, _, body = request("GET", "/api/v1/hot-intent/download/not-found")
        self.assertEqual(status_code, 404)
        self.assertIn("请重新运行分析", json.loads(body)["detail"]["message"])

    def test_export_failure_does_not_expose_local_paths(self) -> None:
        with patch(
            "app.api.hot_intent.process_and_export",
            side_effect=WorkbookExportError(r"无法保存C:\Users\secret\report.xlsx"),
        ):
            with self.assertLogs("app.api.hot_intent", level="ERROR"):
                status_code, _, body = post_analysis(current=self.valid, previous=self.valid)
        message = json.loads(body)["detail"]["message"]
        self.assertEqual(status_code, 500)
        self.assertEqual(message, "结果Excel生成失败，请稍后重试。")
        self.assertNotIn("C:\\Users", message)

        with patch(
            "app.api.hot_intent.process_and_export",
            side_effect=RuntimeError(r"unexpected failure at C:\Users\secret"),
        ):
            with self.assertLogs("app.api.hot_intent", level="ERROR"):
                status_code, _, body = post_analysis(current=self.valid, previous=self.valid)
        message = json.loads(body)["detail"]["message"]
        self.assertEqual(status_code, 500)
        self.assertEqual(message, "分析过程中出现异常，请检查文件后重试。")
        self.assertNotIn("C:\\Users", message)

    def test_formula_like_intent_is_exported_as_literal_text(self) -> None:
        formula_like = self.temp_path / "formula-like.xlsx"
        create_workbook(formula_like, rows=[["有效场景", "=1+1", 8]])
        workbook = load_workbook(formula_like)
        workbook["问题"]["B2"].data_type = "s"
        workbook.save(formula_like)
        workbook.close()
        status_code, _, body = post_analysis(current=formula_like, previous=self.valid)
        self.assertEqual(status_code, 200)
        payload = json.loads(body)
        download_status, _, download_body = request("GET", payload["download_url"])
        self.assertEqual(download_status, 200)

        downloaded = self.temp_path / "literal-text.xlsx"
        downloaded.write_bytes(download_body)
        workbook = load_workbook(downloaded, data_only=False)
        try:
            cell = workbook["Top意图排行"]["B4"]
            self.assertEqual(cell.value, "=1+1")
            self.assertEqual(cell.data_type, "s")
        finally:
            workbook.close()

    def test_page_contains_real_workflow_controls(self) -> None:
        status_code, _, body = request("GET", "/")
        page = body.decode("utf-8")
        self.assertEqual(status_code, 200)
        for element_id in (
            'id="current-file"',
            'id="previous-file"',
            'id="hot-intent-cycle-select"',
            'id="hot-intent-cycle-summary"',
            'id="analyze-button"',
            'id="download-button"',
            'id="result-table-body"',
        ):
            self.assertIn(element_id, page)


@unittest.skipUnless(HISTORICAL_FILES_AVAILABLE, "历史测试文件在当前环境中不可用")
class HotIntentApiHistoricalFlowTests(unittest.TestCase):
    def test_complete_analysis_and_download_match_processor(self) -> None:
        status_code, _, body = post_analysis(current=CURRENT_FILE, previous=PREVIOUS_FILE)
        self.assertEqual(status_code, 200)
        payload = json.loads(body)
        self.assertEqual(payload["status"], "completed")
        self.assertEqual(payload["report_period"], "2026.8.17—2026.8.23")
        self.assertEqual(payload["summary"]["total_hit_count"], 886)
        self.assertEqual(payload["summary"]["intent_count"], 104)
        self.assertEqual(payload["summary"]["top_intent"], {"intent_name": "服务-预约挂号", "hit_count": 162})
        self.assertEqual(len(payload["top_twenty"]), 20)
        self.assertEqual(
            [row["rank_change"] for row in payload["top_twenty"]],
            [
                "—", "—", "—", "—", "↑2", "↓1", "↑3", "↑1", "↓3", "↑14",
                "↑3", "↓1", "↓5", "↑4", "↑11", "↑1", "↑15", "↓5", "↓7", "↑2",
            ],
        )

        download_status, download_headers, download_body = request("GET", payload["download_url"])
        self.assertEqual(download_status, 200)
        self.assertEqual(download_headers["content-type"], XLSX_MEDIA_TYPE)
        self.assertIn("filename*=utf-8''", download_headers["content-disposition"].lower())

        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            downloaded = temp / "downloaded.xlsx"
            downloaded.write_bytes(download_body)
            expected = temp / "expected.xlsx"
            process_and_export(
                CURRENT_FILE,
                PREVIOUS_FILE,
                "2026.8.17—2026.8.23",
                expected,
            )

            downloaded_book = load_workbook(downloaded, data_only=False)
            expected_book = load_workbook(expected, data_only=False)
            try:
                self.assertEqual(downloaded_book.sheetnames, expected_book.sheetnames)
                downloaded_sheet = downloaded_book["Top意图排行"]
                expected_sheet = expected_book["Top意图排行"]
                self.assertEqual(
                    list(downloaded_sheet.iter_rows(values_only=True)),
                    list(expected_sheet.iter_rows(values_only=True)),
                )
                self.assertEqual(downloaded_sheet.freeze_panes, "A4")
                self.assertEqual(downloaded_sheet.auto_filter.ref, "A3:E107")
                self.assertTrue(
                    all(downloaded_sheet.cell(row=row, column=5).value is None for row in range(24, 108))
                )
            finally:
                downloaded_book.close()
                expected_book.close()


if __name__ == "__main__":
    unittest.main()
