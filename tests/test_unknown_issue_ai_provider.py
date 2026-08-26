from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook

from app.services.unknown_issue_ai_provider import (
    AIProviderConfigurationError,
    OpenAIUnknownIssueAIProvider,
    UnknownIssueAISettings,
    load_unknown_issue_ai_settings,
)
from app.api.unknown_issue import get_ai_provider
from app.services.unknown_issue_demo_provider import DemoUnknownIssueAIProvider
from app.services.unknown_issue_processor import analyze_unknown_issues


def create_unknown_workbook(path: Path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "未知问题"
    sheet.append(["问题名称", "询问次数", "询问时间", "sessionid"])
    sheet.append(["医院可以做某项检查吗", 2, None, "s1"])
    sheet.append(["嗯嗯", 1, None, "s2"])
    workbook.save(path)
    workbook.close()


def create_knowledge_workbook(path: Path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "知识库"
    sheet.append(["意图名称", "回复答案"])
    sheet.append(["相关检查", "仅介绍另一项检查"])
    workbook.save(path)
    workbook.close()


class FakeOpenAIServer:
    def __init__(self, responses: list[dict]) -> None:
        self.responses = list(responses)
        self.requests: list[dict] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                request_payload = json.loads(self.rfile.read(length).decode("utf-8"))
                owner.requests.append(
                    {
                        "path": self.path,
                        "authorization": self.headers.get("Authorization"),
                        "payload": request_payload,
                    }
                )
                response_content = owner.responses.pop(0)
                response_payload = {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": json.dumps(response_content, ensure_ascii=False),
                            }
                        }
                    ]
                }
                encoded = json.dumps(response_payload, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, format: str, *args) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self.server.server_address
        return f"http://{host}:{port}/v1"

    def __enter__(self) -> "FakeOpenAIServer":
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


class UnknownIssueAIConfigurationTests(unittest.TestCase):
    def test_missing_api_key_returns_required_message(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir) / "ai.json"
            config.write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(
                AIProviderConfigurationError,
                "AI分析服务未配置，请完成配置后运行",
            ):
                load_unknown_issue_ai_settings({}, config_path=config)

    def test_json_config_and_environment_override_are_supported(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir) / "ai.json"
            config.write_text(
                json.dumps(
                    {
                        "unknown_issue": {
                            "base_url": "https://config.example/v1",
                            "api_key": "config-secret",
                            "model": "config-model",
                        }
                    }
                ),
                encoding="utf-8",
            )
            settings = load_unknown_issue_ai_settings(
                {
                    "UNKNOWN_ISSUE_AI_BASE_URL": "https://env.example/v1",
                    "UNKNOWN_ISSUE_AI_API_KEY": "env-secret",
                    "UNKNOWN_ISSUE_AI_MODEL": "env-model",
                },
                config_path=config,
            )
        self.assertEqual(settings.base_url, "https://env.example/v1")
        self.assertEqual(settings.api_key, "env-secret")
        self.assertEqual(settings.model, "env-model")
        self.assertNotIn("env-secret", repr(settings))

    def test_frontend_contains_required_unconfigured_message(self) -> None:
        script = Path("app/static/app.js").read_text(encoding="utf-8")
        self.assertIn("AI分析服务未配置，请完成配置后运行。", script)

    def test_web_provider_loader_uses_openai_compatible_environment(self) -> None:
        values = {
            "UNKNOWN_ISSUE_AI_PROVIDER": "",
            "UNKNOWN_ISSUE_AI_REPLAY": "",
            "UNKNOWN_ISSUE_AI_MODE": "auto",
            "UNKNOWN_ISSUE_AI_BASE_URL": "https://example.test/v1",
            "UNKNOWN_ISSUE_AI_API_KEY": "test-secret",
            "UNKNOWN_ISSUE_AI_MODEL": "test-model",
        }
        with patch.dict(os.environ, values, clear=False):
            provider, label = get_ai_provider()
        self.assertIsInstance(provider, OpenAIUnknownIssueAIProvider)
        self.assertEqual(label, "openai-compatible:test-model")

    def test_real_api_configuration_takes_priority_over_replay(self) -> None:
        values = {
            "UNKNOWN_ISSUE_AI_PROVIDER": "",
            "UNKNOWN_ISSUE_AI_REPLAY": "tests/fixtures/unknown_issue_historical_replay.json",
            "UNKNOWN_ISSUE_AI_MODE": "auto",
            "UNKNOWN_ISSUE_AI_BASE_URL": "https://example.test/v1",
            "UNKNOWN_ISSUE_AI_API_KEY": "test-secret",
            "UNKNOWN_ISSUE_AI_MODEL": "test-model",
        }
        with patch.dict(os.environ, values, clear=False):
            provider, label = get_ai_provider()
        self.assertIsInstance(provider, OpenAIUnknownIssueAIProvider)
        self.assertEqual(label, "openai-compatible:test-model")

    def test_demo_mode_can_be_forced_for_repeatable_testing(self) -> None:
        values = {
            "UNKNOWN_ISSUE_AI_PROVIDER": "",
            "UNKNOWN_ISSUE_AI_REPLAY": "",
            "UNKNOWN_ISSUE_AI_MODE": "demo",
            "UNKNOWN_ISSUE_AI_BASE_URL": "https://example.test/v1",
            "UNKNOWN_ISSUE_AI_API_KEY": "test-secret",
            "UNKNOWN_ISSUE_AI_MODEL": "test-model",
        }
        with patch.dict(os.environ, values, clear=False):
            provider, label = get_ai_provider()
        self.assertIsInstance(provider, DemoUnknownIssueAIProvider)
        self.assertTrue(label.startswith("demo-replay:"))


class OpenAIUnknownIssueProviderTests(unittest.TestCase):
    def test_configured_provider_calls_compatible_api_and_completes_pipeline(self) -> None:
        responses = [
            {
                "groups": [
                    {
                        "source_orders": [0],
                        "disposition": "高频疑似新增问题",
                        "standard_question": "医院可以做某项检查吗？",
                        "category": "检查与检验项目",
                        "reason": "具有患者服务价值",
                        "manual_confirmation_point": "",
                    },
                    {
                        "source_orders": [1],
                        "disposition": "直接删除",
                        "standard_question": "",
                        "category": "",
                        "reason": "语气词",
                        "manual_confirmation_point": "",
                    },
                ]
            },
            {"candidate_orders": [0]},
            {
                "candidates": [
                    {
                        "knowledge_source_order": 0,
                        "intent_score": 10,
                        "answer_score": 20,
                        "condition_score": 10,
                        "category_score": 5,
                        "answer_summary": "只能回答相关检查",
                        "reason": "现有答案不能直接回答",
                        "suggested_action": "",
                        "confirmation_point": "",
                    }
                ]
            },
            {
                "is_universal": True,
                "is_repeatable": True,
                "has_stable_answer": True,
                "is_suitable_for_faq": True,
                "reason": "满足四项条件",
            },
        ]
        with tempfile.TemporaryDirectory() as temp_dir, FakeOpenAIServer(responses) as server:
            temp = Path(temp_dir)
            unknown = temp / "unknown.xlsx"
            knowledge = temp / "knowledge.xlsx"
            create_unknown_workbook(unknown)
            create_knowledge_workbook(knowledge)
            settings = UnknownIssueAISettings(
                base_url=server.base_url,
                api_key="test-secret",
                model="test-model",
                timeout_seconds=5,
            )
            provider = OpenAIUnknownIssueAIProvider(settings)

            analysis = analyze_unknown_issues(unknown, knowledge, provider)

        self.assertEqual(len(analysis.classification.high_frequency_issues), 1)
        self.assertEqual(len(analysis.final_new_faq_candidates), 1)
        self.assertEqual(len(server.requests), 4)
        self.assertTrue(all(item["path"] == "/v1/chat/completions" for item in server.requests))
        self.assertTrue(
            all(item["authorization"] == "Bearer test-secret" for item in server.requests)
        )
        self.assertTrue(
            all(item["payload"]["model"] == "test-model" for item in server.requests)
        )
        candidate_payload = json.loads(
            server.requests[1]["payload"]["messages"][1]["content"]
        )
        self.assertEqual(
            candidate_payload["knowledge_catalog"][0]["answer"],
            "仅介绍另一项检查",
        )


if __name__ == "__main__":
    unittest.main()
