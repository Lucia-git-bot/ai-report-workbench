from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook

from app.services.unknown_issue_ai_provider import (
    AIProviderConfigurationError,
    OpenAICompatibleChatClient,
    OpenAIUnknownIssueAIProvider,
    UnknownIssueAISettings,
    load_unknown_issue_ai_settings,
)
from app.api.unknown_issue import _provider_runtime_label, get_ai_provider
from app.services.unknown_issue_demo_provider import DemoUnknownIssueAIProvider
from app.services.unknown_issue_processor import (
    AIOutputValidationError,
    AIProcessingError,
    SourceUnknownIssue,
    analyze_unknown_issues,
)
from scripts.start_web import log_ai_provider_mode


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


def source_row(order: int, question: str) -> SourceUnknownIssue:
    return SourceUnknownIssue(
        excel_row=order + 2,
        source_order=order,
        question=question,
        inquiry_count=Decimal("1"),
        inquiry_time=None,
        session_id=f"s{order}",
    )


class SequenceJSONClient:
    def __init__(self, responses: list[dict]) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []

    def complete_json(self, *, system_prompt: str, user_payload: object) -> dict:
        self.calls.append({"system_prompt": system_prompt, "user_payload": user_payload})
        if not self.responses:
            raise AssertionError("Unexpected AI call")
        return self.responses.pop(0)


def test_settings() -> UnknownIssueAISettings:
    return UnknownIssueAISettings(
        base_url="https://example.test/v1",
        api_key="test-secret",
        username="test-user",
        model="test-model",
    )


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
                        "username": self.headers.get("UserName"),
                        "content_type": self.headers.get("Content-Type"),
                        "accept": self.headers.get("Accept"),
                        "header_names": [name for name, _ in self.headers.raw_items()],
                        "payload": request_payload,
                    }
                )
                response_content = owner.responses.pop(0)
                if "__http_status__" in response_content:
                    encoded = json.dumps(
                        {
                            "error": {
                                "message": response_content.get("message", "request failed")
                            }
                        },
                        ensure_ascii=False,
                    ).encode("utf-8")
                    self.send_response(int(response_content["__http_status__"]))
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(encoded)))
                    self.end_headers()
                    self.wfile.write(encoded)
                    return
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

    def test_json_config_is_used_when_environment_is_not_configured(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir) / "ai.json"
            config.write_text(
                json.dumps(
                    {
                        "unknown_issue": {
                            "base_url": "https://config.example/v1",
                            "api_key": "config-secret",
                            "username": "config-user",
                            "model": "config-model",
                        }
                    }
                ),
                encoding="utf-8",
            )
            settings = load_unknown_issue_ai_settings({}, config_path=config)

        self.assertEqual(settings.base_url, "https://config.example/v1")
        self.assertEqual(settings.api_key, "config-secret")
        self.assertEqual(settings.username, "config-user")
        self.assertEqual(settings.model, "config-model")
        self.assertNotIn("config-secret", repr(settings))
        self.assertNotIn("config-user", repr(settings))

    def test_environment_variables_take_priority_over_json_config(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir) / "ai.json"
            config.write_text(
                json.dumps(
                    {
                        "unknown_issue": {
                            "base_url": "https://config.example/v1",
                            "api_key": "config-secret",
                            "username": "config-user",
                            "model": "config-model",
                        }
                    }
                ),
                encoding="utf-8",
            )
            settings = load_unknown_issue_ai_settings(
                {
                    "COMPANY_AI_BASE_URL": "https://env.example/v1",
                    "COMPANY_AI_API_KEY": "env-secret",
                    "COMPANY_AI_USERNAME": "env-user",
                    "COMPANY_AI_MODEL": "env-model",
                },
                config_path=config,
            )
        self.assertEqual(settings.base_url, "https://env.example/v1")
        self.assertEqual(settings.api_key, "env-secret")
        self.assertEqual(settings.username, "env-user")
        self.assertEqual(settings.model, "env-model")
        self.assertNotIn("env-secret", repr(settings))
        self.assertNotIn("env-user", repr(settings))

    def test_startup_log_does_not_expose_configured_credentials(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir) / "ai.json"
            config.write_text(
                json.dumps(
                    {
                        "unknown_issue": {
                            "base_url": "https://config.example/v1",
                            "api_key": "never-print-this-test-key",
                            "username": "never-print-this-test-user",
                            "model": "config-model",
                        }
                    }
                ),
                encoding="utf-8",
            )
            environment = {
                "UNKNOWN_ISSUE_AI_CONFIG_FILE": str(config),
                "UNKNOWN_ISSUE_AI_MODE": "auto",
            }
            output = StringIO()
            with patch.dict(os.environ, environment, clear=True), redirect_stdout(output):
                log_ai_provider_mode()

        logged = output.getvalue()
        self.assertIn(
            "AI Provider: real company AI provider (model=config-model)",
            logged,
        )
        self.assertNotIn("never-print-this-test-key", logged)
        self.assertNotIn("never-print-this-test-user", logged)

    def test_company_username_is_required_when_api_key_is_configured(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir) / "ai.json"
            config.write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(
                AIProviderConfigurationError,
                "COMPANY_AI_USERNAME",
            ):
                load_unknown_issue_ai_settings(
                    {"COMPANY_AI_API_KEY": "test-secret"},
                    config_path=config,
                )

    def test_company_gateway_and_luna_are_the_real_provider_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir) / "ai.json"
            config.write_text("{}", encoding="utf-8")
            settings = load_unknown_issue_ai_settings(
                {
                    "COMPANY_AI_API_KEY": "test-secret",
                    "COMPANY_AI_USERNAME": "test-user",
                },
                config_path=config,
            )
        self.assertEqual(
            settings.endpoint,
            "https://azure_openai.vocustcorp.com/openai/v1/chat/completions",
        )
        self.assertEqual(settings.model, "gpt-5.6-luna")

    def test_frontend_contains_required_unconfigured_message(self) -> None:
        script = Path("app/static/app.js").read_text(encoding="utf-8")
        self.assertIn("AI分析服务未配置，请完成配置后运行。", script)

    def test_web_provider_loader_uses_openai_compatible_environment(self) -> None:
        values = {
            "UNKNOWN_ISSUE_AI_PROVIDER": "",
            "UNKNOWN_ISSUE_AI_REPLAY": "",
            "UNKNOWN_ISSUE_AI_MODE": "auto",
            "COMPANY_AI_BASE_URL": "https://example.test/v1",
            "COMPANY_AI_API_KEY": "test-secret",
            "COMPANY_AI_USERNAME": "test-user",
            "COMPANY_AI_MODEL": "test-model",
        }
        with patch.dict(os.environ, values, clear=False):
            provider, label = get_ai_provider()
        self.assertIsInstance(provider, OpenAIUnknownIssueAIProvider)
        self.assertEqual(label, "real-company-ai:test-model")
        self.assertEqual(
            _provider_runtime_label(provider, label),
            "real company AI provider (model=test-model)",
        )

    def test_real_api_configuration_takes_priority_over_replay(self) -> None:
        values = {
            "UNKNOWN_ISSUE_AI_PROVIDER": "",
            "UNKNOWN_ISSUE_AI_REPLAY": "tests/fixtures/unknown_issue_historical_replay.json",
            "UNKNOWN_ISSUE_AI_MODE": "auto",
            "COMPANY_AI_BASE_URL": "https://example.test/v1",
            "COMPANY_AI_API_KEY": "test-secret",
            "COMPANY_AI_USERNAME": "test-user",
            "COMPANY_AI_MODEL": "test-model",
        }
        with patch.dict(os.environ, values, clear=False):
            provider, label = get_ai_provider()
        self.assertIsInstance(provider, OpenAIUnknownIssueAIProvider)
        self.assertEqual(label, "real-company-ai:test-model")

    def test_demo_mode_can_be_forced_for_repeatable_testing(self) -> None:
        values = {
            "UNKNOWN_ISSUE_AI_PROVIDER": "",
            "UNKNOWN_ISSUE_AI_REPLAY": "",
            "UNKNOWN_ISSUE_AI_MODE": "demo",
            "COMPANY_AI_BASE_URL": "https://example.test/v1",
            "COMPANY_AI_API_KEY": "test-secret",
            "COMPANY_AI_USERNAME": "test-user",
            "COMPANY_AI_MODEL": "test-model",
        }
        with patch.dict(os.environ, values, clear=False):
            provider, label = get_ai_provider()
        self.assertIsInstance(provider, DemoUnknownIssueAIProvider)
        self.assertTrue(label.startswith("demo-replay:"))
        self.assertTrue(_provider_runtime_label(provider, label).startswith("demo provider"))

    def test_auto_mode_falls_back_to_demo_without_environment_or_json(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            missing_config = Path(temp_dir) / "missing-ai.json"
            with (
                patch.dict(os.environ, {"UNKNOWN_ISSUE_AI_MODE": "auto"}, clear=True),
                patch(
                    "app.services.unknown_issue_ai_provider.DEFAULT_CONFIG_PATH",
                    missing_config,
                ),
            ):
                provider, label = get_ai_provider()

        self.assertIsInstance(provider, DemoUnknownIssueAIProvider)
        self.assertTrue(label.startswith("demo-replay:"))
        self.assertTrue(_provider_runtime_label(provider, label).startswith("demo provider"))


class OpenAIUnknownIssueProviderTests(unittest.TestCase):
    def test_duplicate_source_is_reassigned_to_exactly_one_ai_selected_group(self) -> None:
        client = SequenceJSONClient(
            [
                {
                    "groups": [
                        {
                            "source_orders": [0, 1],
                            "disposition": "高频疑似新增问题",
                            "standard_question": "标准问法A",
                            "category": "分类A",
                        },
                        {
                            "source_orders": [1, 2],
                            "disposition": "需人工确认",
                            "standard_question": "标准问法B",
                            "category": "分类B",
                        },
                    ]
                },
                {"source_order": 1, "action": "existing", "group_index": 1},
            ]
        )
        provider = OpenAIUnknownIssueAIProvider(test_settings(), client=client)
        rows = (source_row(0, "问题A"), source_row(1, "冲突问题"), source_row(2, "问题B"))

        with self.assertLogs(
            "app.services.unknown_issue_ai_provider", level="WARNING"
        ) as captured:
            result = provider.classify_and_group(rows)

        occurrences = sum(
            group.source_orders.count(1) for group in result.groups
        )
        self.assertEqual(occurrences, 1)
        self.assertEqual(result.groups[0].source_orders, (0, 1))
        self.assertEqual(result.groups[1].source_orders, (2,))
        conflict_payload = client.calls[1]["user_payload"]
        self.assertEqual(conflict_payload["source"]["question"], "冲突问题")
        self.assertEqual(
            [item["standard_question"] for item in conflict_payload["candidate_groups"]],
            ["标准问法A", "标准问法B"],
        )
        diagnostic = "\n".join(captured.output)
        self.assertIn("source_order=1", diagnostic)
        self.assertIn("标准问法A", diagnostic)
        self.assertIn("标准问法B", diagnostic)

    def test_missing_source_is_explicitly_repaired_as_a_new_group(self) -> None:
        client = SequenceJSONClient(
            [
                {
                    "groups": [
                        {
                            "source_orders": [0, 1],
                            "disposition": "低价值问题",
                            "standard_question": "已有分组",
                            "category": "其他",
                        }
                    ]
                },
                {
                    "assignments": [
                        {
                            "source_order": 2,
                            "action": "new",
                            "disposition": "需人工确认",
                            "standard_question": "遗漏问题标准问法",
                            "category": "就医咨询",
                            "reason": "需要确认",
                            "manual_confirmation_point": "确认医院能力",
                        }
                    ]
                },
            ]
        )
        provider = OpenAIUnknownIssueAIProvider(test_settings(), client=client)
        rows = (source_row(0, "问题A"), source_row(1, "问题B"), source_row(2, "遗漏问题"))

        with self.assertLogs(
            "app.services.unknown_issue_ai_provider", level="WARNING"
        ):
            result = provider.classify_and_group(rows)

        returned = [order for group in result.groups for order in group.source_orders]
        self.assertEqual(sorted(returned), [0, 1, 2])
        self.assertEqual(len(returned), len(set(returned)))
        self.assertEqual(result.groups[-1].standard_question, "遗漏问题标准问法")

    def test_duplicate_repair_stops_after_two_failed_attempts(self) -> None:
        initial = {
            "groups": [
                {
                    "source_orders": [0, 1],
                    "disposition": "低价值问题",
                    "standard_question": "分组A",
                    "category": "其他",
                },
                {
                    "source_orders": [1],
                    "disposition": "需人工确认",
                    "standard_question": "分组B",
                    "category": "其他",
                },
            ]
        }
        invalid_resolution = {
            "source_order": 1,
            "action": "existing",
            "group_index": 999,
        }
        client = SequenceJSONClient([initial, invalid_resolution, invalid_resolution])
        provider = OpenAIUnknownIssueAIProvider(test_settings(), client=client)

        with (
            self.assertLogs("app.services.unknown_issue_ai_provider", level="WARNING"),
            self.assertRaisesRegex(AIOutputValidationError, "重复分配"),
        ):
            provider.classify_and_group((source_row(0, "A"), source_row(1, "B")))

        self.assertEqual(len(client.calls), 3)

    def test_unknown_source_order_is_never_silently_removed(self) -> None:
        client = SequenceJSONClient(
            [
                {
                    "groups": [
                        {
                            "source_orders": [0, 1, 999],
                            "disposition": "直接删除",
                            "standard_question": "",
                            "category": "",
                        }
                    ]
                }
            ]
        )
        provider = OpenAIUnknownIssueAIProvider(test_settings(), client=client)

        with (
            self.assertLogs("app.services.unknown_issue_ai_provider", level="WARNING"),
            self.assertRaisesRegex(AIOutputValidationError, "不存在的原始问题序号"),
        ):
            provider.classify_and_group((source_row(0, "A"), source_row(1, "B")))

        self.assertEqual(len(client.calls), 1)

    def test_http_error_message_redacts_the_api_key(self) -> None:
        secret = "never-expose-this-test-key"
        responses = [{"__http_status__": 401, "message": f"invalid key: {secret}"}]
        with FakeOpenAIServer(responses) as server:
            settings = UnknownIssueAISettings(
                base_url=server.base_url,
                api_key=secret,
                username="test-user",
                model="test-model",
                timeout_seconds=5,
            )
            client = OpenAICompatibleChatClient(settings)
            with self.assertRaises(AIProcessingError) as captured:
                client.complete_json(system_prompt="test", user_payload={"test": True})

        message = str(captured.exception)
        self.assertNotIn(secret, message)
        self.assertIn("***REDACTED***", message)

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
                username="test-user",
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
        self.assertTrue(all(item["username"] == "test-user" for item in server.requests))
        self.assertTrue(all("UserName" in item["header_names"] for item in server.requests))
        self.assertTrue(
            all(item["content_type"] == "application/json" for item in server.requests)
        )
        self.assertTrue(all(item["accept"] == "application/json" for item in server.requests))
        self.assertTrue(
            all(item["payload"]["model"] == "test-model" for item in server.requests)
        )
        self.assertTrue(
            all(
                [message["role"] for message in item["payload"]["messages"]]
                == ["system", "user"]
                for item in server.requests
            )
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
