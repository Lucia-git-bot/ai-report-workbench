from __future__ import annotations

import unittest

from scripts.test_ai_connection import (
    ConnectionTestError,
    _extract_output_text,
    _request_headers,
    _request_payload,
    load_settings,
)


class LiteLLMSmokeContractTests(unittest.TestCase):
    def test_missing_key_is_explicit(self) -> None:
        with self.assertRaisesRegex(ConnectionTestError, "LITELLM_API_KEY"):
            load_settings({})

    def test_defaults_target_required_responses_endpoint(self) -> None:
        settings = load_settings({"LITELLM_API_KEY": "test-secret"})
        self.assertEqual(
            settings.responses_url,
            "https://litellm-ai.cemsmart.com/v1/responses",
        )
        self.assertEqual(settings.model, "gpt-5.6-sol")
        self.assertEqual(settings.reasoning_effort, "medium")

    def test_request_contains_reasoning_and_username_without_exposing_key(self) -> None:
        settings = load_settings({"LITELLM_API_KEY": "test-secret"})
        payload = _request_payload(settings)
        headers = _request_headers(settings)
        self.assertEqual(payload["reasoning"], {"effort": "medium"})
        self.assertEqual(headers["UserName"], "lushuqin")
        self.assertNotIn("test-secret", str(payload))

    def test_responses_text_is_extracted(self) -> None:
        payload = {
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": "OK"}],
                }
            ]
        }
        self.assertEqual(_extract_output_text(payload), "OK")


if __name__ == "__main__":
    unittest.main()
