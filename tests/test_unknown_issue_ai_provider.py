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
    _extract_responses_text,
    _extract_responses_usage,
    load_unknown_issue_ai_settings,
)
from app.api.unknown_issue import _provider_runtime_label, get_ai_provider
from app.services.unknown_issue_demo_provider import DemoUnknownIssueAIProvider
from app.services.unknown_issue_processor import (
    AIOutputValidationError,
    AIProcessingError,
    GroupedIssue,
    IssueDisposition,
    KnowledgeBaseItem,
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

    def complete_json(
        self,
        *,
        system_prompt: str,
        user_payload: object,
        stage: str = "其他",
        input_count: int = 0,
    ) -> dict:
        self.calls.append(
            {
                "system_prompt": system_prompt,
                "user_payload": user_payload,
                "stage": stage,
                "input_count": input_count,
            }
        )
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
                    "output": [
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [
                                {
                                    "type": "output_text",
                                    "text": json.dumps(response_content, ensure_ascii=False),
                                }
                            ],
                        }
                    ]
                }
                if "__usage__" in response_content:
                    response_payload["usage"] = response_content["__usage__"]
                    response_content = {
                        key: value
                        for key, value in response_content.items()
                        if key != "__usage__"
                    }
                    response_payload["output"][0]["content"][0]["text"] = json.dumps(
                        response_content, ensure_ascii=False
                    )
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
            config.write_text(
                json.dumps(
                    {
                        "unknown_issue": {
                            "provider": "litellm",
                            "api_key": "must-not-be-read-from-file",
                        }
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                AIProviderConfigurationError,
                "LITELLM_API_KEY",
            ):
                load_unknown_issue_ai_settings({}, config_path=config)

    def test_non_secret_json_config_is_used_with_environment_key(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir) / "ai.json"
            config.write_text(
                json.dumps(
                    {
                        "unknown_issue": {
                            "provider": "litellm",
                            "base_url": "https://config.example/v1",
                            "username": "config-user",
                            "model": "config-model",
                            "wire_api": "responses",
                            "reasoning_effort": "high",
                        }
                    }
                ),
                encoding="utf-8",
            )
            settings = load_unknown_issue_ai_settings(
                {"LITELLM_API_KEY": "env-secret"}, config_path=config
            )

        self.assertEqual(settings.base_url, "https://config.example/v1")
        self.assertEqual(settings.api_key, "env-secret")
        self.assertEqual(settings.username, "config-user")
        self.assertEqual(settings.model, "config-model")
        self.assertEqual(settings.reasoning_effort, "high")
        self.assertNotIn("env-secret", repr(settings))
        self.assertNotIn("config-user", repr(settings))

    def test_environment_variables_take_priority_over_json_config(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir) / "ai.json"
            config.write_text(
                json.dumps(
                    {
                        "unknown_issue": {
                            "provider": "litellm",
                            "base_url": "https://config.example/v1",
                            "username": "config-user",
                            "model": "config-model",
                            "wire_api": "responses",
                            "reasoning_effort": "low",
                        }
                    }
                ),
                encoding="utf-8",
            )
            settings = load_unknown_issue_ai_settings(
                {
                    "LITELLM_BASE_URL": "https://env.example/v1",
                    "LITELLM_API_KEY": "env-secret",
                    "LITELLM_USERNAME": "env-user",
                    "LITELLM_MODEL": "env-model",
                    "LITELLM_REASONING_EFFORT": "medium",
                },
                config_path=config,
            )
        self.assertEqual(settings.base_url, "https://env.example/v1")
        self.assertEqual(settings.api_key, "env-secret")
        self.assertEqual(settings.username, "env-user")
        self.assertEqual(settings.model, "env-model")
        self.assertEqual(settings.reasoning_effort, "medium")
        self.assertNotIn("env-secret", repr(settings))
        self.assertNotIn("env-user", repr(settings))

    def test_startup_log_does_not_expose_configured_credentials(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir) / "ai.json"
            config.write_text(
                json.dumps(
                    {
                        "unknown_issue": {
                            "provider": "litellm",
                            "base_url": "https://config.example/v1",
                            "username": "never-print-this-test-user",
                            "model": "config-model",
                            "wire_api": "responses",
                        }
                    }
                ),
                encoding="utf-8",
            )
            environment = {
                "UNKNOWN_ISSUE_AI_CONFIG_FILE": str(config),
                "UNKNOWN_ISSUE_AI_MODE": "auto",
                "LITELLM_API_KEY": "never-print-this-test-key",
            }
            output = StringIO()
            with patch.dict(os.environ, environment, clear=True), redirect_stdout(output):
                log_ai_provider_mode()

        logged = output.getvalue()
        self.assertIn(
            "AI Provider: LiteLLM Responses provider (model=config-model)",
            logged,
        )
        self.assertNotIn("never-print-this-test-key", logged)
        self.assertNotIn("never-print-this-test-user", logged)

    def test_litellm_username_defaults_to_required_header_value(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir) / "ai.json"
            config.write_text("{}", encoding="utf-8")
            settings = load_unknown_issue_ai_settings(
                {"LITELLM_API_KEY": "test-secret"}, config_path=config
            )
        self.assertEqual(settings.username, "lushuqin")

    def test_litellm_responses_and_sol_are_the_real_provider_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir) / "ai.json"
            config.write_text("{}", encoding="utf-8")
            settings = load_unknown_issue_ai_settings(
                {
                    "LITELLM_API_KEY": "test-secret",
                },
                config_path=config,
            )
        self.assertEqual(
            settings.endpoint,
            "https://litellm-ai.cemsmart.com/v1/responses",
        )
        self.assertEqual(settings.model, "gpt-5.6-sol")
        self.assertEqual(settings.reasoning_effort, "medium")
        self.assertEqual(settings.username, "lushuqin")

    def test_legacy_provider_environment_cannot_override_litellm(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir) / "ai.json"
            config.write_text("{}", encoding="utf-8")
            settings = load_unknown_issue_ai_settings(
                {
                    "LITELLM_API_KEY": "litellm-secret",
                    "COMPANY_AI_BASE_URL": "https://legacy.example/v1",
                    "COMPANY_AI_MODEL": "legacy-model",
                    "OPENAI_API_KEY": "legacy-secret",
                },
                config_path=config,
            )
        self.assertEqual(settings.endpoint, "https://litellm-ai.cemsmart.com/v1/responses")
        self.assertEqual(settings.model, "gpt-5.6-sol")
        self.assertEqual(settings.api_key, "litellm-secret")

    def test_responses_output_text_is_extracted_without_chat_choices(self) -> None:
        payload = {
            "output": [
                {"type": "reasoning", "summary": []},
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [
                        {"type": "output_text", "text": '{"status":"OK"}'}
                    ],
                },
            ]
        }
        self.assertEqual(_extract_responses_text(payload), '{"status":"OK"}')

    def test_frontend_contains_required_unconfigured_message(self) -> None:
        script = Path("app/static/app.js").read_text(encoding="utf-8")
        self.assertIn("AI分析服务未配置，请完成配置后运行。", script)

    def test_web_provider_loader_uses_openai_compatible_environment(self) -> None:
        values = {
            "UNKNOWN_ISSUE_AI_PROVIDER": "",
            "UNKNOWN_ISSUE_AI_REPLAY": "",
            "UNKNOWN_ISSUE_AI_MODE": "auto",
            "LITELLM_BASE_URL": "https://example.test/v1",
            "LITELLM_API_KEY": "test-secret",
            "LITELLM_USERNAME": "test-user",
            "LITELLM_MODEL": "test-model",
        }
        with patch.dict(os.environ, values, clear=False):
            provider, label = get_ai_provider()
        self.assertIsInstance(provider, OpenAIUnknownIssueAIProvider)
        self.assertEqual(label, "litellm:test-model")
        self.assertEqual(
            _provider_runtime_label(provider, label),
            "LiteLLM Responses provider (model=test-model)",
        )

    def test_real_api_configuration_takes_priority_over_replay(self) -> None:
        values = {
            "UNKNOWN_ISSUE_AI_PROVIDER": "",
            "UNKNOWN_ISSUE_AI_REPLAY": "tests/fixtures/unknown_issue_historical_replay.json",
            "UNKNOWN_ISSUE_AI_MODE": "auto",
            "LITELLM_BASE_URL": "https://example.test/v1",
            "LITELLM_API_KEY": "test-secret",
            "LITELLM_USERNAME": "test-user",
            "LITELLM_MODEL": "test-model",
        }
        with patch.dict(os.environ, values, clear=False):
            provider, label = get_ai_provider()
        self.assertIsInstance(provider, OpenAIUnknownIssueAIProvider)
        self.assertEqual(label, "litellm:test-model")

    def test_demo_mode_can_be_forced_for_repeatable_testing(self) -> None:
        values = {
            "UNKNOWN_ISSUE_AI_PROVIDER": "",
            "UNKNOWN_ISSUE_AI_REPLAY": "",
            "UNKNOWN_ISSUE_AI_MODE": "demo",
            "LITELLM_BASE_URL": "https://example.test/v1",
            "LITELLM_API_KEY": "test-secret",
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
        self.assertIn("candidate_group_count=2", diagnostic)
        self.assertNotIn("冲突问题", diagnostic)
        self.assertNotIn("标准问法A", diagnostic)
        self.assertNotIn("标准问法B", diagnostic)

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

    def test_http_error_message_and_logs_redact_credentials(self) -> None:
        secret = "never-expose-this-test-key"
        username = "never-expose-this-test-user"
        responses = [
            {
                "__http_status__": 401,
                "message": f"invalid key: {secret}; invalid user: {username}",
            }
        ]
        with FakeOpenAIServer(responses) as server:
            settings = UnknownIssueAISettings(
                base_url=server.base_url,
                api_key=secret,
                username=username,
                model="test-model",
                timeout_seconds=5,
            )
            client = OpenAICompatibleChatClient(settings)
            with (
                self.assertLogs(
                    "uvicorn.error", level="WARNING"
                ) as logs,
                self.assertRaises(AIProcessingError) as captured,
            ):
                client.complete_json(
                    system_prompt="test",
                    user_payload={"test": True},
                    stage="其他-凭证脱敏测试",
                    input_count=1,
                )

        diagnostic = "\n".join([str(captured.exception), *logs.output])
        self.assertNotIn(secret, diagnostic)
        self.assertNotIn(username, diagnostic)
        self.assertIn("***REDACTED***", str(captured.exception))

    def test_first_500_is_retried_and_second_attempt_returns_one_result(self) -> None:
        responses = [
            {"__http_status__": 500, "message": "temporary upstream failure"},
            {
                "groups": [
                    {
                        "source_orders": [0],
                        "disposition": "低价值问题",
                        "standard_question": "测试标准问法",
                        "category": "其他",
                        "reason": "测试",
                        "manual_confirmation_point": "",
                    }
                ]
            },
        ]
        with (
            FakeOpenAIServer(responses) as server,
            patch("app.services.unknown_issue_ai_provider.time.sleep") as sleep,
            self.assertLogs("uvicorn.error", level="INFO") as logs,
        ):
            settings = UnknownIssueAISettings(
                base_url=server.base_url,
                api_key="test-secret",
                username="test-user",
                model="test-model",
                timeout_seconds=5,
            )
            provider = OpenAIUnknownIssueAIProvider(settings)

            result = provider.classify_and_group((source_row(0, "测试问题"),))

        self.assertEqual(len(server.requests), 2)
        sleep.assert_called_once_with(2.0)
        self.assertEqual(len(result.groups), 1)
        self.assertEqual(result.groups[0].source_orders, (0,))
        diagnostic = "\n".join(logs.output)
        self.assertIn("call=1", diagnostic)
        self.assertIn("stage=首次问题清洗/归并", diagnostic)
        self.assertIn("input_count=1", diagnostic)
        self.assertIn("request_chars=", diagnostic)
        self.assertIn("request_bytes=", diagnostic)
        self.assertIn("estimated_tokens=", diagnostic)
        self.assertIn("model=test-model", diagnostic)
        self.assertIn("started_at=", diagnostic)
        self.assertIn("elapsed_seconds=", diagnostic)
        self.assertIn("http_status=500", diagnostic)

    def test_three_consecutive_500_responses_fail_after_three_attempts(self) -> None:
        responses = [
            {"__http_status__": 500, "message": "temporary failure 1"},
            {"__http_status__": 500, "message": "temporary failure 2"},
            {"__http_status__": 500, "message": "temporary failure 3"},
        ]
        with (
            FakeOpenAIServer(responses) as server,
            patch("app.services.unknown_issue_ai_provider.time.sleep") as sleep,
        ):
            settings = UnknownIssueAISettings(
                base_url=server.base_url,
                api_key="test-secret",
                username="test-user",
                model="test-model",
                timeout_seconds=5,
            )
            client = OpenAICompatibleChatClient(settings)
            with self.assertRaisesRegex(
                AIProcessingError,
                "阶段：知识库匹配-候选检索.*输入数量：482.*请求字符数",
            ):
                client.complete_json(
                    system_prompt="test",
                    user_payload={"knowledge_catalog": [1, 2, 3]},
                    stage="知识库匹配-候选检索",
                    input_count=482,
                )

        self.assertEqual(len(server.requests), 3)
        self.assertEqual(
            [item.args[0] for item in sleep.call_args_list],
            [2.0, 5.0],
        )

    def test_401_and_403_are_not_retried(self) -> None:
        for status_code in (401, 403):
            with self.subTest(status_code=status_code):
                responses = [
                    {"__http_status__": status_code, "message": "access denied"}
                ]
                with FakeOpenAIServer(responses) as server:
                    settings = UnknownIssueAISettings(
                        base_url=server.base_url,
                        api_key="test-secret",
                        username="test-user",
                        model="test-model",
                        timeout_seconds=5,
                    )
                    client = OpenAICompatibleChatClient(settings)
                    with self.assertRaisesRegex(AIProcessingError, f"HTTP {status_code}"):
                        client.complete_json(
                            system_prompt="test",
                            user_payload={"test": True},
                            stage="其他-鉴权测试",
                            input_count=1,
                        )

                self.assertEqual(len(server.requests), 1)

    def test_large_knowledge_catalog_is_batched_and_shortlist_is_consolidated(self) -> None:
        client = SequenceJSONClient(
            [
                {"candidate_orders": [0]},
                {"candidate_orders": [1]},
                {"candidate_orders": [2]},
                {"candidate_orders": [1, 2]},
            ]
        )
        settings = UnknownIssueAISettings(
            base_url="https://example.test/v1",
            api_key="test-secret",
            username="test-user",
            model="test-model",
            candidate_limit=2,
        )
        provider = OpenAIUnknownIssueAIProvider(settings, client=client)
        issue = GroupedIssue(
            issue_id="issue-1",
            source_rows=(source_row(0, "需要匹配的问题"),),
            disposition=IssueDisposition.HIGH_FREQUENCY,
            standard_question="需要匹配的标准问法？",
            category="检查与检验项目",
            reason="测试",
            manual_confirmation_point="",
            merged_inquiry_count=Decimal("1"),
            original_question_count=1,
            first_seen_order=0,
            frequency_rank=1,
        )
        knowledge_items = tuple(
            KnowledgeBaseItem(
                excel_row=index + 2,
                source_order=index,
                question=f"知识库问题{index}",
                answer="较长答案" * 20,
            )
            for index in range(3)
        )

        with patch(
            "app.services.unknown_issue_ai_provider."
            "KNOWLEDGE_CATALOG_BATCH_BYTE_BUDGET",
            1,
        ):
            selected = provider._select_knowledge_candidates(issue, knowledge_items)

        self.assertEqual([item.source_order for item in selected], [1, 2])
        self.assertEqual(len(client.calls), 4)
        self.assertEqual(
            [call["stage"] for call in client.calls],
            [
                "知识库匹配-候选检索分批1/3",
                "知识库匹配-候选检索分批2/3",
                "知识库匹配-候选检索分批3/3",
                "知识库匹配-候选汇总",
            ],
        )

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
        self.assertTrue(all(item["path"] == "/v1/responses" for item in server.requests))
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
                [message["role"] for message in item["payload"]["input"]]
                == ["system", "user"]
                for item in server.requests
            )
        )
        self.assertTrue(
            all(
                item["payload"]["reasoning"] == {"effort": "medium"}
                for item in server.requests
            )
        )
        self.assertTrue(
            all(
                item["payload"]["text"] == {"format": {"type": "json_object"}}
                for item in server.requests
            )
        )
        candidate_payload = json.loads(
            server.requests[1]["payload"]["input"][1]["content"]
        )
        self.assertEqual(
            candidate_payload["knowledge_catalog"][0]["answer"],
            "仅介绍另一项检查",
        )


class RetrievalModeTests(unittest.TestCase):
    @staticmethod
    def _issue() -> GroupedIssue:
        return GroupedIssue(
            issue_id="issue-1",
            source_rows=(source_row(0, "如何预约挂号"),),
            disposition=IssueDisposition.HIGH_FREQUENCY,
            standard_question="如何预约挂号？",
            category="门诊服务",
            reason="",
            manual_confirmation_point="",
            merged_inquiry_count=Decimal("1"),
            original_question_count=1,
            first_seen_order=0,
            frequency_rank=1,
        )

    @staticmethod
    def _knowledge() -> tuple[KnowledgeBaseItem, ...]:
        return (
            KnowledgeBaseItem(2, 0, "停车收费", "停车按小时收费"),
            KnowledgeBaseItem(3, 1, "预约挂号", "请通过微信公众号预约挂号"),
        )

    @staticmethod
    def _score(order: int) -> dict:
        return {
            "candidates": [
                {
                    "knowledge_source_order": order,
                    "intent_score": 30,
                    "answer_score": 40,
                    "condition_score": 20,
                    "category_score": 10,
                    "answer_summary": "可回答",
                    "reason": "完全匹配",
                    "suggested_action": "",
                    "confirmation_point": "",
                }
            ]
        }

    def test_shadow_mode_keeps_legacy_result_and_call_pattern(self) -> None:
        client = SequenceJSONClient([{"candidate_orders": [0]}, self._score(0)])
        settings = UnknownIssueAISettings(
            base_url="https://example.test/v1",
            api_key="secret",
            username="user",
            model="model",
            retrieval_mode="shadow",
        )
        result = OpenAIUnknownIssueAIProvider(settings, client=client).score_knowledge_matches(
            self._issue(), self._knowledge()
        )
        self.assertEqual(result[0].knowledge_source_order, 0)
        self.assertEqual(
            [call["stage"] for call in client.calls],
            ["知识库匹配-候选检索", "知识库匹配-候选评分"],
        )

    def test_legacy_mode_keeps_existing_gpt_catalog_retrieval(self) -> None:
        client = SequenceJSONClient([{"candidate_orders": [0]}, self._score(0)])
        settings = UnknownIssueAISettings(
            base_url="https://example.test/v1",
            api_key="secret",
            username="user",
            model="model",
            retrieval_mode="legacy_gpt_catalog",
        )
        OpenAIUnknownIssueAIProvider(settings, client=client).score_knowledge_matches(
            self._issue(), self._knowledge()
        )
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(client.calls[0]["stage"], "知识库匹配-候选检索")

    def test_local_mode_skips_gpt_retrieval_but_keeps_gpt_scoring(self) -> None:
        client = SequenceJSONClient([self._score(1)])
        settings = UnknownIssueAISettings(
            base_url="https://example.test/v1",
            api_key="secret",
            username="user",
            model="model",
            retrieval_mode="local_hybrid",
        )
        result = OpenAIUnknownIssueAIProvider(settings, client=client).score_knowledge_matches(
            self._issue(), self._knowledge()
        )
        self.assertEqual(result[0].knowledge_source_order, 1)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0]["stage"], "知识库匹配-候选评分")
        self.assertEqual(len(client.calls[0]["user_payload"]["knowledge_candidates"]), 2)

    def test_responses_usage_is_extracted_as_counts_only(self) -> None:
        self.assertEqual(
            _extract_responses_usage(
                {"usage": {"input_tokens": 123, "output_tokens": 45}}
            ),
            (123, 45),
        )
        self.assertEqual(_extract_responses_usage({}), (None, None))

    def test_usage_log_has_counts_without_request_content_or_api_key(self) -> None:
        response = {
            "status": "OK",
            "__usage__": {"input_tokens": 12, "output_tokens": 3},
        }
        with FakeOpenAIServer([response]) as server:
            settings = UnknownIssueAISettings(
                base_url=server.base_url,
                api_key="super-secret-value",
                username="test-user",
                model="test-model",
            )
            with self.assertLogs("uvicorn.error", level="INFO") as captured:
                OpenAICompatibleChatClient(settings).complete_json(
                    system_prompt="private-system-prompt",
                    user_payload={"patient": "private-question"},
                    stage="usage-test",
                    input_count=1,
                )
        log_text = "\n".join(captured.output)
        self.assertIn("usage.input_tokens=12", log_text)
        self.assertIn("usage.output_tokens=3", log_text)
        self.assertNotIn("super-secret-value", log_text)
        self.assertNotIn("private-system-prompt", log_text)
        self.assertNotIn("private-question", log_text)

    def test_successful_request_keeps_structured_non_sensitive_usage_record(self) -> None:
        response = {
            "status": "OK",
            "__usage__": {"input_tokens": 12, "output_tokens": 3, "cost": 0.25},
        }
        with FakeOpenAIServer([response]) as server:
            settings = UnknownIssueAISettings(
                base_url=server.base_url,
                api_key="super-secret-value",
                username="test-user",
                model="test-model",
            )
            client = OpenAICompatibleChatClient(settings)
            client.complete_json(
                system_prompt="private-system-prompt",
                user_payload={"visitor": "private-question"},
                stage="景区语义第一遍-标准化",
                input_count=1,
            )

        self.assertEqual(len(client.usage_records), 1)
        usage = client.usage_records[0]
        self.assertEqual(usage.input_tokens, 12)
        self.assertEqual(usage.output_tokens, 3)
        self.assertEqual(usage.total_tokens, 15)
        self.assertEqual(usage.cost, 0.25)
        self.assertEqual(usage.http_status, 200)
        self.assertNotIn("private-question", repr(usage))
        self.assertNotIn("super-secret-value", repr(usage))


class FakeChatCompletionsServer:
    """Minimal OpenAI chat/completions server for DeepSeek compatibility tests."""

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
                    if "__retry_after__" in response_content:
                        self.send_header(
                            "Retry-After", str(response_content["__retry_after__"])
                        )
                    self.send_header("Content-Length", str(len(encoded)))
                    self.end_headers()
                    self.wfile.write(encoded)
                    return
                response_payload = {
                    "id": "chatcmpl-test",
                    "object": "chat.completion",
                    "model": request_payload.get("model", "test-model"),
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": json.dumps(
                                    response_content["content"], ensure_ascii=False
                                ),
                            },
                            "finish_reason": response_content.get(
                                "__finish_reason__", "stop"
                            ),
                        }
                    ],
                }
                if "__usage__" in response_content:
                    response_payload["usage"] = response_content["__usage__"]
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

    def __enter__(self) -> "FakeChatCompletionsServer":
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def chat_settings(server: "FakeChatCompletionsServer", **overrides: object) -> UnknownIssueAISettings:
    values: dict[str, object] = {
        "base_url": server.base_url,
        "api_key": "test-secret",
        "username": "test-user",
        "model": "deepseek-v4-pro",
        "wire_api": "chat_completions",
        "timeout_seconds": 5,
    }
    values.update(overrides)
    return UnknownIssueAISettings(**values)


class ChatCompletionsCompatibilityTests(unittest.TestCase):
    def test_chat_request_body_includes_configured_max_tokens(self) -> None:
        responses = [
            {
                "content": {"ok": True},
                "__finish_reason__": "stop",
                "__usage__": {"prompt_tokens": 10, "completion_tokens": 5},
            }
        ]
        with FakeChatCompletionsServer(responses) as server:
            client = OpenAICompatibleChatClient(chat_settings(server))
            result = client.complete_json(
                system_prompt="test",
                user_payload={"test": True},
                stage="chat-请求体测试",
                input_count=1,
            )

        self.assertEqual(result, {"ok": True})
        self.assertEqual(len(server.requests), 1)
        request = server.requests[0]
        self.assertEqual(request["path"], "/v1/chat/completions")
        self.assertEqual(request["payload"]["max_tokens"], 8192)
        self.assertEqual(request["payload"]["model"], "deepseek-v4-pro")
        self.assertEqual(
            [message["role"] for message in request["payload"]["messages"]],
            ["system", "user"],
        )
        self.assertEqual(
            request["payload"]["response_format"], {"type": "json_object"}
        )
        self.assertNotIn("reasoning", request["payload"])
        self.assertNotIn("input", request["payload"])

    def test_chat_max_tokens_can_be_overridden_by_config_and_environment(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir) / "ai.json"
            config.write_text(
                json.dumps(
                    {
                        "unknown_issue": {
                            "provider": "litellm",
                            "wire_api": "chat_completions",
                            "chat_max_tokens": 4096,
                        }
                    }
                ),
                encoding="utf-8",
            )
            from_config = load_unknown_issue_ai_settings(
                {"LITELLM_API_KEY": "test-secret"}, config_path=config
            )
            from_environment = load_unknown_issue_ai_settings(
                {
                    "LITELLM_API_KEY": "test-secret",
                    "UNKNOWN_ISSUE_AI_CHAT_MAX_TOKENS": "16384",
                },
                config_path=config,
            )
        self.assertEqual(from_config.chat_max_tokens, 4096)
        self.assertEqual(from_environment.chat_max_tokens, 16384)

    def test_chat_max_tokens_defaults_to_8192(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir) / "ai.json"
            config.write_text(
                json.dumps(
                    {
                        "unknown_issue": {
                            "provider": "litellm",
                            "wire_api": "chat_completions",
                        }
                    }
                ),
                encoding="utf-8",
            )
            settings = load_unknown_issue_ai_settings(
                {"LITELLM_API_KEY": "test-secret"}, config_path=config
            )
        self.assertEqual(settings.chat_max_tokens, 8192)

    def test_responses_request_body_is_unaffected_by_chat_max_tokens(self) -> None:
        with FakeOpenAIServer([{"status": "OK"}]) as server:
            settings = UnknownIssueAISettings(
                base_url=server.base_url,
                api_key="test-secret",
                username="test-user",
                model="test-model",
                wire_api="responses",
                chat_max_tokens=1024,
            )
            OpenAICompatibleChatClient(settings).complete_json(
                system_prompt="test",
                user_payload={"test": True},
                stage="responses-请求体测试",
                input_count=1,
            )

        self.assertEqual(server.requests[0]["path"], "/v1/responses")
        payload = server.requests[0]["payload"]
        self.assertNotIn("max_tokens", payload)
        self.assertNotIn("messages", payload)
        self.assertEqual(payload["reasoning"], {"effort": "medium"})
        self.assertEqual(payload["text"], {"format": {"type": "json_object"}})

    def test_finish_reason_stop_is_parsed_normally(self) -> None:
        responses = [
            {"content": {"items": []}, "__finish_reason__": "stop"},
        ]
        with FakeChatCompletionsServer(responses) as server:
            client = OpenAICompatibleChatClient(chat_settings(server))
            result = client.complete_json(
                system_prompt="test",
                user_payload={"test": True},
                stage="chat-stop测试",
                input_count=1,
            )

        self.assertEqual(result, {"items": []})
        self.assertEqual(len(client.usage_records), 1)

    def test_finish_reason_length_raises_truncation_error(self) -> None:
        secret = "never-expose-this-chat-key"
        responses = [
            {
                "content": {"items": [1, 2]},
                "__finish_reason__": "length",
                "__usage__": {"prompt_tokens": 5560, "completion_tokens": 5567},
            }
        ]
        with FakeChatCompletionsServer(responses) as server:
            client = OpenAICompatibleChatClient(chat_settings(server, api_key=secret))
            with (
                self.assertLogs("uvicorn.error", level="WARNING") as logs,
                self.assertRaisesRegex(
                    AIOutputValidationError, "长度上限"
                ) as captured,
            ):
                client.complete_json(
                    system_prompt="private-system-prompt",
                    user_payload={"patient": "private-question"},
                    stage="景区语义第一遍-标准化",
                    input_count=60,
                )

        log_text = "\n".join(logs.output)
        diagnostic = "\n".join([str(captured.exception), log_text])
        self.assertIn("finish_reason=length", log_text)
        self.assertIn("max_tokens=8192", log_text)
        self.assertIn("completion_tokens=5567", log_text)
        self.assertIn("stage=景区语义第一遍-标准化", log_text)
        self.assertIn("input_count=60", log_text)
        self.assertIn("model=deepseek-v4-pro", log_text)
        self.assertNotIn(secret, diagnostic)
        self.assertNotIn("private-system-prompt", diagnostic)
        self.assertNotIn("private-question", diagnostic)
        self.assertEqual(len(server.requests), 1)

    def test_429_uses_retry_after_and_then_succeeds(self) -> None:
        responses = [
            {
                "__http_status__": 429,
                "message": "TPM limit exceeded",
                "__retry_after__": 3,
            },
            {"content": {"ok": True}, "__finish_reason__": "stop"},
        ]
        with (
            FakeChatCompletionsServer(responses) as server,
            patch("app.services.unknown_issue_ai_provider.time.sleep") as sleep,
        ):
            client = OpenAICompatibleChatClient(chat_settings(server))
            result = client.complete_json(
                system_prompt="test",
                user_payload={"test": True},
                stage="chat-429测试",
                input_count=1,
            )

        self.assertEqual(result, {"ok": True})
        self.assertEqual(len(server.requests), 2)
        sleep.assert_called_once_with(3.0)

    def test_429_without_retry_after_uses_existing_backoff(self) -> None:
        responses = [
            {"__http_status__": 429, "message": "TPM limit exceeded"},
            {"content": {"ok": True}, "__finish_reason__": "stop"},
        ]
        with (
            FakeChatCompletionsServer(responses) as server,
            patch("app.services.unknown_issue_ai_provider.time.sleep") as sleep,
        ):
            client = OpenAICompatibleChatClient(chat_settings(server))
            result = client.complete_json(
                system_prompt="test",
                user_payload={"test": True},
                stage="chat-429退避测试",
                input_count=1,
            )

        self.assertEqual(result, {"ok": True})
        self.assertEqual(len(server.requests), 2)
        sleep.assert_called_once_with(2.0)

    def test_repeated_429_reports_rate_limit_message_without_secrets(self) -> None:
        secret = "never-expose-this-429-key"
        responses = [
            {"__http_status__": 429, "message": f"TPM limit exceeded for {secret}"}
            for _ in range(3)
        ]
        with (
            FakeChatCompletionsServer(responses) as server,
            patch("app.services.unknown_issue_ai_provider.time.sleep") as sleep,
        ):
            client = OpenAICompatibleChatClient(chat_settings(server, api_key=secret))
            with self.assertRaisesRegex(AIProcessingError, "速率限制") as captured:
                client.complete_json(
                    system_prompt="test",
                    user_payload={"test": True},
                    stage="chat-429耗尽测试",
                    input_count=1,
                )

        self.assertEqual(len(server.requests), 3)
        self.assertEqual(
            [item.args[0] for item in sleep.call_args_list],
            [2.0, 5.0],
        )
        self.assertNotIn(secret, str(captured.exception))
        self.assertIn("HTTP 429", str(captured.exception))


if __name__ == "__main__":
    unittest.main()
