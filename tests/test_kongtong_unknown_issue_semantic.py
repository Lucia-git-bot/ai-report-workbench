from __future__ import annotations

import unittest
from dataclasses import dataclass

from app.services.kongtong_unknown_issue_ai_provider import (
    FIRST_PASS_PROMPT,
    KongtongScenicSemanticAIProvider,
    SECOND_PASS_PROMPT,
)
from app.services.kongtong_unknown_issue_semantic import (
    KongtongSemanticAIOutputError,
    analyze_kongtong_question_semantics,
)
from app.services.unknown_issue_ai_provider import UnknownIssueAISettings


def stage_a_payload(rows: list[tuple[int, str, int]]) -> dict:
    return {
        "schema_version": "1.0.0",
        "customer_id": "kongtong",
        "report_type": "monthly",
        "period_key": "2026-08",
        "unknown_questions": [
            {
                "source_order": source_order,
                "question_text": question,
                "effective_frequency": frequency,
                "duplicate_row_count": 1,
                "session_ids": [],
                "asked_times": [],
            }
            for source_order, question, frequency in rows
        ],
    }


@dataclass(frozen=True)
class FakeUsage:
    stage: str
    input_tokens: int = 10
    output_tokens: int = 2
    total_tokens: int = 12
    cost: float | None = None
    attempt_count: int = 1


class RuleBasedScenicProvider:
    def __init__(self) -> None:
        self.normalization_calls: list[list[dict]] = []
        self.merge_calls: list[list[dict]] = []
        self.usage_records: list[FakeUsage] = []

    def normalize_questions(self, items):
        self.normalization_calls.append(list(items))
        self.usage_records.append(FakeUsage("景区语义第一遍-标准化"))
        result = []
        for item in items:
            source_order = item["source_order"]
            question = item["question_text"]
            if question in {"你好", "再见"}:
                result.append(
                    {
                        "source_order": source_order,
                        "is_valid": False,
                        "reason_code": "GREETING",
                        "reason": "仅为寒暄或结束语",
                    }
                )
                continue
            if question == "啊啊滋滋":
                result.append(
                    {
                        "source_order": source_order,
                        "is_valid": False,
                        "reason_code": "ASR_NOISE",
                        "reason": "无法推断明确意图",
                    }
                )
                continue
            if "门票怎么买" in question:
                extracted = "门票怎么买"
                standard = "景区门票如何购买？"
                category = "门票购买"
            elif question in {"景区几点关门", "什么时候闭园"}:
                extracted = question
                standard = "景区几点闭园？"
                category = "开放时间"
            elif "居住证" in question:
                extracted = question
                standard = "持居住证可以购买市民票吗？"
                category = "市民票资格"
            elif "社保" in question:
                extracted = question
                standard = "缴纳社保可以购买市民票吗？"
                category = "市民票资格"
            elif "房产" in question:
                extracted = question
                standard = "持有房产可以购买市民票吗？"
                category = "市民票资格"
            else:
                extracted = question
                standard = question.rstrip("？?") + "？"
                category = "景区服务"
            result.append(
                {
                    "source_order": source_order,
                    "is_valid": True,
                    "extracted_question": extracted,
                    "preliminary_standard_question": standard,
                    "preliminary_category": category,
                    "reason": "存在明确景区业务意图",
                }
            )
        return {"items": result}

    def repair_normalization(self, items, previous_output, validation_error):
        raise AssertionError("rule provider should not require normalization repair")

    def merge_questions(self, items):
        self.merge_calls.append(list(items))
        self.usage_records.append(FakeUsage("景区语义第二遍-跨批归并"))
        grouped: dict[str, list[dict]] = {}
        for item in items:
            grouped.setdefault(item["preliminary_standard_question"], []).append(item)
        return {
            "groups": [
                {
                    "source_orders": [item["source_order"] for item in group],
                    "standard_question": standard,
                    "category": group[0]["preliminary_category"],
                    "merge_reason": "只有可由同一完整答案回答的问法才归并",
                }
                for standard, group in grouped.items()
            ]
        }

    def repair_merge(self, items, previous_output, validation_error):
        raise AssertionError("rule provider should not require merge repair")


class MissingThenRepairProvider(RuleBasedScenicProvider):
    def __init__(self) -> None:
        super().__init__()
        self.repair_calls = 0

    def normalize_questions(self, items):
        complete = super().normalize_questions(items)
        return {"items": complete["items"][:-1]}

    def repair_normalization(self, items, previous_output, validation_error):
        self.repair_calls += 1
        result = RuleBasedScenicProvider.normalize_questions(self, items)
        self.usage_records[-1] = FakeUsage("景区语义第一遍-repair")
        return result


class UnknownOrderProvider(RuleBasedScenicProvider):
    def normalize_questions(self, items):
        result = super().normalize_questions(items)
        result["items"].append(
            {
                "source_order": 999,
                "is_valid": False,
                "reason_code": "OTHER_INVALID",
                "reason": "虚构项",
            }
        )
        return result


class DuplicateMergeProvider(RuleBasedScenicProvider):
    def merge_questions(self, items):
        result = super().merge_questions(items)
        result["groups"].append(dict(result["groups"][0]))
        return result

    def repair_merge(self, items, previous_output, validation_error):
        return self.merge_questions(items)


class RecordingClient:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.usage_records = []

    def complete_json(self, **kwargs):
        self.calls.append(kwargs)
        return {"items": []}


class KongtongUnknownIssueSemanticTests(unittest.TestCase):
    def test_valid_greeting_emotion_and_frequency_one_are_handled(self) -> None:
        payload = stage_a_payload(
            [
                (1, "你好", 8),
                (2, "这机器人真气人，门票怎么买", 1),
                (3, "景区有没有寄存服务", 1),
            ]
        )
        result = analyze_kongtong_question_semantics(payload, RuleBasedScenicProvider())

        self.assertEqual(result["deleted_items"][0]["reason_code"], "GREETING")
        preliminary = {item["source_order"]: item for item in result["preliminary_items"]}
        self.assertEqual(preliminary[2]["extracted_question"], "门票怎么买")
        self.assertTrue(preliminary[3]["is_valid"])

    def test_same_meaning_across_first_pass_batches_is_merged(self) -> None:
        payload = stage_a_payload(
            [
                (1, "景区几点关门", 3),
                (2, "你好", 1),
                (3, "停车场在哪里", 2),
                (4, "什么时候闭园", 4),
            ]
        )
        provider = RuleBasedScenicProvider()
        result = analyze_kongtong_question_semantics(
            payload,
            provider,
            first_pass_batch_size=2,
            second_pass_batch_size=3,
        )

        closing_group = next(
            group for group in result["semantic_groups"] if set(group["source_orders"]) == {1, 4}
        )
        self.assertEqual(closing_group["standard_question"], "景区几点闭园？")
        self.assertEqual(len(provider.normalization_calls), 2)
        self.assertTrue(
            any({1, 4}.issubset({item["source_order"] for item in batch}) for batch in provider.merge_calls)
        )

    def test_different_qualification_rules_are_not_overmerged(self) -> None:
        payload = stage_a_payload(
            [
                (1, "有居住证能否购买市民票", 1),
                (2, "缴纳社保能否购买市民票", 1),
                (3, "有房产能否购买市民票", 1),
            ]
        )
        result = analyze_kongtong_question_semantics(payload, RuleBasedScenicProvider())

        self.assertEqual(len(result["semantic_groups"]), 3)
        self.assertEqual(
            [group["merged_question_count"] for group in result["semantic_groups"]],
            [1, 1, 1],
        )

    def test_python_recomputes_frequency_count_and_representatives(self) -> None:
        payload = stage_a_payload(
            [(1, "景区几点关门", 3), (2, "什么时候闭园", 4)]
        )
        result = analyze_kongtong_question_semantics(payload, RuleBasedScenicProvider())
        group = result["semantic_groups"][0]

        self.assertEqual(group["total_frequency"], 7)
        self.assertEqual(group["merged_question_count"], 2)
        self.assertEqual(
            group["representative_questions"], ["景区几点关门", "什么时候闭园"]
        )

    def test_first_pass_missing_item_uses_repair(self) -> None:
        provider = MissingThenRepairProvider()
        result = analyze_kongtong_question_semantics(
            stage_a_payload([(1, "停车场在哪", 1), (2, "门票怎么买", 2)]),
            provider,
        )

        self.assertEqual(provider.repair_calls, 1)
        self.assertEqual(result["execution_audit"]["first_pass"]["repair_call_count"], 1)
        self.assertEqual(result["statistics"]["source_question_count"], 2)

    def test_unknown_source_order_is_rejected_without_silent_repair(self) -> None:
        with self.assertRaisesRegex(KongtongSemanticAIOutputError, "未知source_order"):
            analyze_kongtong_question_semantics(
                stage_a_payload([(1, "停车场在哪", 1)]), UnknownOrderProvider()
            )

    def test_persistent_duplicate_in_second_pass_is_rejected(self) -> None:
        with self.assertRaisesRegex(KongtongSemanticAIOutputError, "重复source_order"):
            analyze_kongtong_question_semantics(
                stage_a_payload([(1, "停车场在哪", 1)]), DuplicateMergeProvider()
            )

    def test_execution_audit_aggregates_calls_tokens_and_batch_sizes(self) -> None:
        result = analyze_kongtong_question_semantics(
            stage_a_payload([(1, "景区几点关门", 1), (2, "什么时候闭园", 1)]),
            RuleBasedScenicProvider(),
            first_pass_batch_size=1,
        )
        audit = result["execution_audit"]

        self.assertEqual(audit["first_pass"]["call_count"], 2)
        self.assertEqual(audit["first_pass"]["batch_sizes"], [1, 1])
        self.assertEqual(audit["second_pass"]["call_count"], 1)
        self.assertEqual(audit["total"]["input_tokens"], 30)
        self.assertEqual(audit["total"]["output_tokens"], 6)
        self.assertEqual(audit["total"]["total_tokens"], 36)

    def test_scenic_provider_uses_independent_non_medical_prompts(self) -> None:
        client = RecordingClient()
        provider = KongtongScenicSemanticAIProvider(
            UnknownIssueAISettings(
                base_url="https://example.test/v1",
                api_key="secret",
                username="user",
                model="model",
            ),
            client=client,
        )
        provider.normalize_questions([{"source_order": 1, "question_text": "怎么买票"}])
        provider.merge_questions(
            [
                {
                    "source_order": 1,
                    "extracted_question": "怎么买票",
                    "preliminary_standard_question": "景区门票如何购买？",
                    "preliminary_category": "门票购买",
                }
            ]
        )

        prompts = FIRST_PASS_PROMPT + SECOND_PASS_PROMPT
        for medical_term in ("医院", "患者", "医生", "科室", "挂号", "就诊", "检查"):
            self.assertNotIn(medical_term, prompts)
        for scenic_term in ("游客", "景区", "门票", "开放时间", "停车", "观光车"):
            self.assertIn(scenic_term, prompts)
        self.assertEqual([call["stage"] for call in client.calls], ["景区语义第一遍-标准化", "景区语义第二遍-跨批归并"])


if __name__ == "__main__":
    unittest.main()
