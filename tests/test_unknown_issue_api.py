from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from openpyxl import Workbook, load_workbook

from app.main import app
from app.api.unknown_issue import get_ai_provider
from app.services.unknown_issue_demo_provider import DemoUnknownIssueAIProvider
from app.services.unknown_issue_processor import (
    AIMatchCandidate,
    AINewFAQReview,
    AIClassificationResult,
    AIGroupDecision,
    IssueDisposition,
)
from scripts.generate_unknown_issue_report import (
    ReplayAIProvider,
    SHEET_FINAL_CANDIDATES,
    SHEET_HIGH_FREQUENCY,
    SHEET_KNOWLEDGE_MATCH,
    SHEET_MANUAL_REVIEW,
)


XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
HISTORICAL_UNKNOWN_FILE = Path(r"D:\AI产品自动化\export-unknown-issue (15).xlsx")
HISTORICAL_KNOWLEDGE_FILE = Path(
    r"D:\B月报&周报\同仁医院\2026.08.17-08.23\html\同仁医院AI知识库全集.xlsx"
)
HISTORICAL_REPLAY_FILE = Path("tests/fixtures/unknown_issue_historical_replay.json")
HISTORICAL_FILES_AVAILABLE = (
    HISTORICAL_UNKNOWN_FILE.exists()
    and HISTORICAL_KNOWLEDGE_FILE.exists()
    and HISTORICAL_REPLAY_FILE.exists()
)


def create_unknown_workbook(path: Path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "未知问题"
    sheet.append(["问题名称", "询问次数", "询问时间", "sessionid"])
    sheet.append(["已有表达", 3, None, "s1"])
    sheet.append(["部分表达", 2, None, "s2"])
    sheet.append(["新增表达", 4, None, "s3"])
    sheet.append(["待确认表达", 1, None, "s4"])
    workbook.save(path)
    workbook.close()


def create_knowledge_workbook(path: Path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "知识库"
    sheet.append(["意图名称", "回复答案"])
    sheet.append(["已有FAQ", "已有答案"])
    workbook.save(path)
    workbook.close()


class WebAIProvider:
    def classify_and_group(self, rows):
        return AIClassificationResult(
            groups=(
                AIGroupDecision((0,), IssueDisposition.HIGH_FREQUENCY, "标准已有？", "服务", "有明确意图"),
                AIGroupDecision((1,), IssueDisposition.HIGH_FREQUENCY, "标准部分？", "服务", "有明确意图"),
                AIGroupDecision((2,), IssueDisposition.HIGH_FREQUENCY, "标准新增？", "服务", "有明确意图"),
                AIGroupDecision(
                    (3,),
                    IssueDisposition.MANUAL_REVIEW,
                    "标准待确认？",
                    "服务",
                    "问题含义不够明确",
                    "确认具体办理事项",
                ),
            )
        )

    def score_knowledge_matches(self, issue, knowledge_items):
        scores = {
            "标准已有？": (30, 40, 20, 10),
            "标准部分？": (20, 20, 10, 10),
            "标准新增？": (10, 20, 10, 5),
        }[issue.standard_question]
        return (
            AIMatchCandidate(
                knowledge_source_order=0,
                intent_score=scores[0],
                answer_score=scores[1],
                condition_score=scores[2],
                category_score=scores[3],
                answer_summary="测试答案摘要",
                reason="测试判断理由",
                confirmation_point="确认适用条件",
            ),
        )

    def review_new_faq_candidate(self, issue, match):
        return AINewFAQReview(True, True, True, True, "满足新增FAQ的四项条件")


def multipart_body(files: dict[str, tuple[str, bytes]]) -> tuple[bytes, str]:
    boundary = "----CodexUnknownIssueBoundary"
    body = bytearray()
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
    start = next(item for item in messages if item["type"] == "http.response.start")
    response_headers = {
        key.decode("latin-1"): value.decode("latin-1")
        for key, value in start["headers"]
    }
    response_body = b"".join(
        item.get("body", b"")
        for item in messages
        if item["type"] == "http.response.body"
    )
    return start["status"], response_headers, response_body


def request(method: str, path: str, **kwargs):
    return asyncio.run(asgi_request(method, path, **kwargs))


class UnknownIssueApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_directory = tempfile.TemporaryDirectory()
        self.temp_path = Path(self.temp_directory.name)
        self.unknown = self.temp_path / "unknown.xlsx"
        self.knowledge = self.temp_path / "knowledge.xlsx"
        create_unknown_workbook(self.unknown)
        create_knowledge_workbook(self.knowledge)

    def tearDown(self) -> None:
        self.temp_directory.cleanup()

    def post_analysis(self, *, include_unknown: bool = True, include_knowledge: bool = True):
        files = {}
        if include_unknown:
            files["unknown_file"] = ("unknown.xlsx", self.unknown.read_bytes())
        if include_knowledge:
            files["knowledge_file"] = ("knowledge.xlsx", self.knowledge.read_bytes())
        body, content_type = multipart_body(files)
        with patch(
            "app.api.unknown_issue.get_ai_provider",
            return_value=(WebAIProvider(), "test-provider"),
        ):
            return request(
                "POST",
                "/api/v1/unknown-issue/analyze",
                body=body,
                content_type=content_type,
            )

    def test_upload_validation_uses_clear_business_message(self) -> None:
        status_code, _, body = self.post_analysis(include_unknown=False)
        self.assertEqual(status_code, 400)
        self.assertIn("请上传未知问题Excel", json.loads(body)["detail"]["message"])

    def test_local_ai_config_is_not_exposed_by_the_web_app(self) -> None:
        status_code, _, _ = request("GET", "/config/ai.json")
        self.assertEqual(status_code, 404)

    def test_uploading_two_excels_returns_three_result_groups(self) -> None:
        status_code, _, body = self.post_analysis()
        self.assertEqual(status_code, 200)
        payload = json.loads(body)
        self.assertEqual(payload["status"], "completed")
        self.assertEqual(payload["summary"]["new_faq_count"], 1)
        self.assertEqual(payload["summary"]["covered_count"], 1)
        self.assertEqual(payload["summary"]["manual_review_count"], 2)
        self.assertEqual(payload["new_faq_candidates"][0]["standard_question"], "标准新增？")
        self.assertEqual(payload["covered_faqs"][0]["match_rate"], 100)
        self.assertEqual(
            {item["standard_question"] for item in payload["manual_review"]},
            {"标准部分？", "标准待确认？"},
        )

    def test_analysis_logs_the_selected_provider(self) -> None:
        with self.assertLogs("uvicorn.error", level="INFO") as captured:
            status_code, _, _ = self.post_analysis()
        self.assertEqual(status_code, 200)
        self.assertTrue(
            any("AI Provider: test-provider" in message for message in captured.output)
        )
        self.assertTrue(
            any(
                "Unknown issue analysis completed" in message
                and "elapsed_seconds=" in message
                for message in captured.output
            )
        )

    def test_download_returns_the_same_completed_analysis_workbook(self) -> None:
        status_code, _, body = self.post_analysis()
        self.assertEqual(status_code, 200)
        payload = json.loads(body)

        download_status, headers, download_body = request("GET", payload["download_url"])
        self.assertEqual(download_status, 200)
        self.assertEqual(headers["content-type"], XLSX_MEDIA_TYPE)
        downloaded = self.temp_path / "downloaded.xlsx"
        downloaded.write_bytes(download_body)
        workbook = load_workbook(downloaded, data_only=False)
        try:
            self.assertEqual(
                workbook.sheetnames,
                [
                    SHEET_HIGH_FREQUENCY,
                    SHEET_KNOWLEDGE_MATCH,
                    SHEET_MANUAL_REVIEW,
                    SHEET_FINAL_CANDIDATES,
                ],
            )
            self.assertEqual(workbook[SHEET_FINAL_CANDIDATES]["B2"].value, "标准新增？")
        finally:
            workbook.close()

    def test_missing_ai_configuration_uses_local_demo_provider(self) -> None:
        empty_config = self.temp_path / "empty-ai.json"
        empty_config.write_text("{}", encoding="utf-8")
        with patch.dict(
            os.environ,
            {
                "UNKNOWN_ISSUE_AI_PROVIDER": "",
                "UNKNOWN_ISSUE_AI_REPLAY": "",
                "UNKNOWN_ISSUE_AI_CONFIG_FILE": str(empty_config),
                "COMPANY_AI_API_KEY": "",
                "COMPANY_AI_USERNAME": "",
                "UNKNOWN_ISSUE_AI_API_KEY": "",
                "OPENAI_API_KEY": "",
                "UNKNOWN_ISSUE_AI_MODEL": "",
                "OPENAI_MODEL": "",
            },
            clear=False,
        ):
            provider, label = get_ai_provider()
        self.assertIsInstance(provider, DemoUnknownIssueAIProvider)
        self.assertTrue(label.startswith("demo-replay:"))


@unittest.skipUnless(HISTORICAL_FILES_AVAILABLE, "历史测试文件在当前环境中不可用")
class UnknownIssueHistoricalWebFlowTests(unittest.TestCase):
    def test_historical_upload_response_and_download(self) -> None:
        body, content_type = multipart_body(
            {
                "unknown_file": (
                    HISTORICAL_UNKNOWN_FILE.name,
                    HISTORICAL_UNKNOWN_FILE.read_bytes(),
                ),
                "knowledge_file": (
                    HISTORICAL_KNOWLEDGE_FILE.name,
                    HISTORICAL_KNOWLEDGE_FILE.read_bytes(),
                ),
            }
        )
        provider = ReplayAIProvider.from_path(HISTORICAL_REPLAY_FILE)
        with patch(
            "app.api.unknown_issue.get_ai_provider",
            return_value=(provider, "historical-replay"),
        ):
            status_code, _, response_body = request(
                "POST",
                "/api/v1/unknown-issue/analyze",
                body=body,
                content_type=content_type,
            )

        self.assertEqual(status_code, 200)
        payload = json.loads(response_body)
        self.assertEqual(
            payload["summary"],
            {
                "new_faq_count": 4,
                "covered_count": 5,
                "manual_review_count": 7,
                "high_frequency_count": 12,
            },
        )
        download_status, _, download_body = request("GET", payload["download_url"])
        self.assertEqual(download_status, 200)

        with tempfile.TemporaryDirectory() as temp_dir:
            downloaded = Path(temp_dir) / "historical-web-result.xlsx"
            downloaded.write_bytes(download_body)
            workbook = load_workbook(downloaded, read_only=True, data_only=False)
            try:
                self.assertEqual(workbook[SHEET_HIGH_FREQUENCY].max_row - 1, 12)
                self.assertEqual(workbook[SHEET_MANUAL_REVIEW].max_row - 1, 7)
                self.assertEqual(workbook[SHEET_FINAL_CANDIDATES].max_row - 1, 4)
            finally:
                workbook.close()


if __name__ == "__main__":
    unittest.main()
