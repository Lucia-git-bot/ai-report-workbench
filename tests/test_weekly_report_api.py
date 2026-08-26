from __future__ import annotations

import asyncio
import json
import re
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from app.main import app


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

    def test_unknown_report_id_returns_clear_error(self) -> None:
        status_code, _, response_body = request(
            "GET", "/api/v1/weekly-report/download/not-found"
        )
        self.assertEqual(status_code, 404)
        self.assertIn("未找到本次周报", json.loads(response_body)["detail"]["message"])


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


if __name__ == "__main__":
    unittest.main()
