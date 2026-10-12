from __future__ import annotations

import json
import os
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from app.services.hospital_knowledge_candidate_retriever import HospitalKnowledgeIndex
from app.services.hospital_unknown_issue_retrieval import (
    DEFAULT_HOSPITAL_CANDIDATE_LIMIT,
    ENV_CANDIDATE_LIMIT,
    ENV_RETRIEVER,
    HospitalCandidateSelector,
    HospitalRetrievalError,
    hospital_retriever_enabled,
    resolve_hospital_retriever_config,
    select_hospital_candidates,
)
from app.services.unknown_issue_ai_provider import (
    AIProcessingError,
    OpenAIUnknownIssueAIProvider,
    load_unknown_issue_ai_settings,
)
from app.services.unknown_issue_processor import (
    GroupedIssue,
    IssueDisposition,
    KnowledgeBaseItem,
    SourceUnknownIssue,
)


def issue(standard_question: str, *, original: str = "") -> GroupedIssue:
    row = SourceUnknownIssue(
        excel_row=2,
        source_order=0,
        question=original or standard_question,
        inquiry_count=Decimal("3"),
        inquiry_time=None,
        session_id="s1",
    )
    return GroupedIssue(
        issue_id="issue-1",
        source_rows=(row,),
        disposition=IssueDisposition.HIGH_FREQUENCY,
        standard_question=standard_question,
        category="其他便民服务",
        reason="",
        manual_confirmation_point="",
        merged_inquiry_count=Decimal("3"),
        original_question_count=1,
        first_seen_order=0,
        frequency_rank=1,
    )


def item(order: int, question: str, answer: str = "答案") -> KnowledgeBaseItem:
    return KnowledgeBaseItem(
        excel_row=order + 2,
        source_order=order,
        question=question,
        answer=answer,
    )


def knowledge_base(count: int = 60) -> tuple[KnowledgeBaseItem, ...]:
    head = (
        item(0, "检查报告领取时间", "两小时后自助打印。"),
        item(1, "检查报告领取地点", "门诊一楼自助机。"),
    )
    tail = tuple(
        item(order, f"无关条目{order}", f"无关答案{order}")
        for order in range(2, count)
    )
    return head + tail


class SwitchResolutionTests(unittest.TestCase):
    def test_defaults_to_off_with_missing_config(self) -> None:
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "ai.json"
            resolved = resolve_hospital_retriever_config({}, config_path=config)
        self.assertFalse(resolved.enabled)
        self.assertEqual(resolved.mode, "off")
        self.assertEqual(resolved.candidate_limit, DEFAULT_HOSPITAL_CANDIDATE_LIMIT)
        self.assertEqual(resolved.source, "default/default")
        self.assertFalse(hospital_retriever_enabled({}))

    def test_env_enables_and_sets_limit(self) -> None:
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "ai.json"
            resolved = resolve_hospital_retriever_config(
                {ENV_RETRIEVER: "ON", ENV_CANDIDATE_LIMIT: "30"},
                config_path=config,
            )
        self.assertTrue(resolved.enabled)
        self.assertEqual(resolved.mode, "on")
        self.assertEqual(resolved.candidate_limit, 30)
        self.assertTrue(resolved.source.startswith("env/"))

    def test_invalid_values_are_rejected(self) -> None:
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "ai.json"
            with self.assertRaises(HospitalRetrievalError):
                resolve_hospital_retriever_config({ENV_RETRIEVER: "yes"}, config_path=config)
            with self.assertRaises(HospitalRetrievalError):
                resolve_hospital_retriever_config(
                    {ENV_RETRIEVER: "on", ENV_CANDIDATE_LIMIT: "999"}, config_path=config
                )
            # An unusable limit falls back to the default instead of failing.
            resolved = resolve_hospital_retriever_config(
                {ENV_RETRIEVER: "on", ENV_CANDIDATE_LIMIT: "abc"}, config_path=config
            )
        self.assertEqual(resolved.candidate_limit, DEFAULT_HOSPITAL_CANDIDATE_LIMIT)

    def test_config_file_is_used_and_env_wins(self) -> None:
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "ai.json"
            config.write_text(
                json.dumps(
                    {
                        "unknown_issue": {
                            "hospital_retriever": "on",
                            "hospital_candidate_limit": 25,
                        }
                    }
                ),
                encoding="utf-8",
            )
            from_config = resolve_hospital_retriever_config({}, config_path=config)
            from_env = resolve_hospital_retriever_config(
                {ENV_RETRIEVER: "off"}, config_path=config
            )
        self.assertTrue(from_config.enabled)
        self.assertEqual(from_config.candidate_limit, 25)
        self.assertTrue(from_config.source.startswith("config/"))
        self.assertFalse(from_env.enabled)
        self.assertTrue(from_env.source.startswith("env/"))


class SelectorTests(unittest.TestCase):
    def test_switch_off_returns_none_so_behaviour_is_unchanged(self) -> None:
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "ai.json"
            with mock.patch(
                "app.services.hospital_unknown_issue_retrieval.DEFAULT_CONFIG_PATH", config
            ):
                selection = select_hospital_candidates(
                    issue("检查报告领取"),
                    knowledge_base(),
                    selector=HospitalCandidateSelector(),
                )
        self.assertIsNone(selection)

    def test_switch_on_returns_top_n_with_record_ids(self) -> None:
        kb = knowledge_base()
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "ai.json"
            with mock.patch(
                "app.services.hospital_unknown_issue_retrieval.DEFAULT_CONFIG_PATH", config
            ):
                selection = select_hospital_candidates(
                    issue("检查报告领取"),
                    kb,
                    env={ENV_RETRIEVER: "on"},
                    selector=HospitalCandidateSelector(),
                )
        self.assertIsNotNone(selection)
        assert selection is not None
        self.assertEqual(selection.candidate_limit, DEFAULT_HOSPITAL_CANDIDATE_LIMIT)
        self.assertEqual(selection.knowledge_item_count, len(kb))
        self.assertEqual(len(selection.candidates), DEFAULT_HOSPITAL_CANDIDATE_LIMIT)
        orders = [candidate.source_order for candidate in selection.candidates]
        self.assertEqual(len(set(orders)), len(orders))
        self.assertIn(0, orders[:2])
        self.assertTrue(all(0 <= order < len(kb) for order in orders))

    def test_empty_knowledge_base_raises_explicit_error(self) -> None:
        selector = HospitalCandidateSelector()
        with self.assertRaises(HospitalRetrievalError) as ctx:
            selector.select(issue("任意问题"), (), 30)
        self.assertIn("知识库为空", str(ctx.exception))
        self.assertIn("不会回退", str(ctx.exception))

    def test_index_failure_is_reported_and_never_silently_degrades(self) -> None:
        selector = HospitalCandidateSelector()
        with mock.patch.object(
            HospitalKnowledgeIndex, "retrieve", side_effect=ValueError("boom")
        ):
            with self.assertRaises(HospitalRetrievalError) as ctx:
                selector.select(issue("检查报告领取"), knowledge_base(), 30)
        message = str(ctx.exception)
        self.assertIn("本地知识库候选检索失败", message)
        self.assertIn("ValueError", message)
        self.assertIn("不会回退", message)


class _FakeClient:
    """Minimal stand-in for OpenAICompatibleChatClient.complete_json."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def complete_json(self, *, system_prompt: str, user_payload, stage="", input_count=0):
        self.calls.append(
            {
                "stage": stage,
                "input_count": input_count,
                "payload": user_payload,
                "system_prompt": system_prompt,
            }
        )
        if "candidate_orders" in system_prompt:
            return {"candidate_orders": [0, 1, 2]}
        return {
            "candidates": [
                {
                    "knowledge_source_order": 0,
                    "intent_score": 30,
                    "answer_score": 40,
                    "condition_score": 20,
                    "category_score": 10,
                    "answer_summary": "摘要",
                    "reason": "理由",
                    "suggested_action": "",
                    "confirmation_point": "",
                }
            ]
        }


def _settings(env_extra: dict | None = None):
    env = {"LITELLM_API_KEY": "test-key", "UNKNOWN_ISSUE_AI_RETRIEVAL_MODE": "shadow"}
    if env_extra:
        env.update(env_extra)
    try:
        return load_unknown_issue_ai_settings(env)
    except TypeError:
        return load_unknown_issue_ai_settings()


def _provider(settings, client: _FakeClient) -> OpenAIUnknownIssueAIProvider:
    try:
        provider = OpenAIUnknownIssueAIProvider(settings)
    except TypeError:
        provider = OpenAIUnknownIssueAIProvider(settings, client=client)
    provider.client = client
    return provider


class ProviderIntegrationTests(unittest.TestCase):
    def test_default_switch_off_keeps_the_ai_catalog_selection(self) -> None:
        kb = knowledge_base()
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "ai.json"
            with mock.patch(
                "app.services.hospital_unknown_issue_retrieval.DEFAULT_CONFIG_PATH", config
            ), mock.patch.dict(os.environ, {ENV_RETRIEVER: "off"}, clear=False):
                provider = _provider(_settings(), _FakeClient())
                client = provider.client
                provider.score_knowledge_matches(issue("检查报告领取"), kb)
        self.assertGreaterEqual(len(client.calls), 2)
        self.assertEqual(client.calls[0]["input_count"], len(kb))
        self.assertLess(client.calls[-1]["input_count"], len(kb))

    def test_switch_on_sends_only_top30_candidates_to_the_ai(self) -> None:
        kb = knowledge_base()
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "ai.json"
            with mock.patch(
                "app.services.hospital_unknown_issue_retrieval.DEFAULT_CONFIG_PATH", config
            ), mock.patch.dict(
                os.environ,
                {ENV_RETRIEVER: "on", ENV_CANDIDATE_LIMIT: "30"},
                clear=False,
            ):
                provider = _provider(_settings(), _FakeClient())
                client = provider.client
                matches = provider.score_knowledge_matches(issue("检查报告领取"), kb)
        # Exactly one AI call: the scoring step over the local Top30 shortlist.
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0]["input_count"], 30)
        payload = client.calls[0]["payload"]
        self.assertEqual(len(payload["knowledge_candidates"]), 30)
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].knowledge_source_order, 0)

    def test_switch_on_failure_raises_and_does_not_fall_back(self) -> None:
        kb = knowledge_base()
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "ai.json"
            with mock.patch(
                "app.services.hospital_unknown_issue_retrieval.DEFAULT_CONFIG_PATH", config
            ), mock.patch.dict(os.environ, {ENV_RETRIEVER: "on"}, clear=False), mock.patch.object(
                HospitalKnowledgeIndex, "retrieve", side_effect=ValueError("boom")
            ):
                provider = _provider(_settings(), _FakeClient())
                client = provider.client
                with self.assertRaises(AIProcessingError) as ctx:
                    provider.score_knowledge_matches(issue("检查报告领取"), kb)
        self.assertIn("本地知识库候选检索失败", str(ctx.exception))
        self.assertEqual(client.calls, [])


if __name__ == "__main__":
    unittest.main()
