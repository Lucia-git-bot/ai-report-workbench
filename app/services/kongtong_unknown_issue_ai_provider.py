"""Scenic-domain AI prompts for Kongtong unknown-question semantic processing."""

from __future__ import annotations

from typing import Mapping, Sequence

from app.services.unknown_issue_ai_provider import (
    OpenAICompatibleChatClient,
    ResponsesUsageRecord,
    UnknownIssueAISettings,
    load_unknown_issue_ai_settings,
)


FIRST_PASS_PROMPT = """你是景区游客咨询问题清洗助手。你只理解和标准化游客问题，不回答景区事实，不使用知识库，不判断知识库是否覆盖，也不判断是否新增FAQ。必须只输出JSON对象。

景区业务语境包括但不限于：门票、开放时间、交通、停车、游览、服务设施、优惠政策、活动、观光车、餐饮、预约。

逐条处理输入，每个source_order必须且只能返回一次：
1. 有明确景区业务意图时is_valid=true。提取真实业务问题，生成自然、明确且不添加事实的preliminary_standard_question和preliminary_category。
2. 情绪、抱怨或口语赘词与明确业务问题同时存在时，只提取业务问题，不得因为情绪删除。
3. 纯语气词、寒暄、结束语、无明确意图碎片、无法推断的ASR错误、无关闲聊、背景噪声、误拨、单纯辱骂、单纯评价机器人时is_valid=false。
4. 不得因为频次低或只出现一次而删除。
5. 不得虚构游客未表达的问题，不得修改source_order。

无效reason_code只能是：GREETING、NO_CLEAR_INTENT、ASR_NOISE、OFF_TOPIC、EMOTIONAL_ONLY、ROBOT_COMMENT、OTHER_INVALID。

返回结构：
{"items":[{"source_order":1,"is_valid":true,"extracted_question":"...","preliminary_standard_question":"...","preliminary_category":"...","reason":"..."},{"source_order":2,"is_valid":false,"reason_code":"GREETING","reason":"..."}]}"""


SECOND_PASS_PROMPT = """你是景区游客咨询语义归并助手。输入已经经过逐条清洗，当前任务只做语义归并并确定最终标准问法和类别。不得回答景区事实，不使用知识库，不判断覆盖或新增FAQ，只输出JSON对象。

只有同时满足以下条件才允许归并：
1. 属于同一个游客咨询场景；
2. 可以由同一套完整答案回答；
3. 合并后不会掩盖不同业务规则、资格条件、适用人群、地点、时间或办理方式。

必须保守归并。即使都属于市民票，“有居住证能否购买”“缴纳社保能否购买”“有房产能否购买”也可能对应不同资格规则，必须分别成组。不得仅因类别相同、共享少量关键词或都与门票有关就合并。

每个输入source_order必须且只能进入一个group。final standard_question和category必须非空，source_order不得修改、遗漏、重复或创造。

返回结构：
{"groups":[{"source_orders":[1,7,22],"standard_question":"...","category":"...","merge_reason":"..."}]}"""


REPAIR_PROMPT = """你是景区未知问题结构化结果修复助手。根据输入的问题清单、上一次输出和校验错误，返回一份完整修正结果。只修复结构、source_order覆盖和必填字段，不回答景区事实，不使用知识库，不增加输入之外的source_order。必须只输出JSON对象，并严格使用requested_schema。"""


class KongtongScenicSemanticAIProvider:
    """LiteLLM Responses adapter using scenic prompts instead of medical prompts."""

    def __init__(
        self,
        settings: UnknownIssueAISettings,
        *,
        client: OpenAICompatibleChatClient | None = None,
    ) -> None:
        self.settings = settings
        self.client = client or OpenAICompatibleChatClient(settings)

    @classmethod
    def from_environment(cls) -> "KongtongScenicSemanticAIProvider":
        return cls(load_unknown_issue_ai_settings())

    @property
    def usage_records(self) -> tuple[ResponsesUsageRecord, ...]:
        records = getattr(self.client, "usage_records", ())
        return tuple(records)

    def normalize_questions(self, items: Sequence[Mapping[str, object]]) -> dict:
        return self.client.complete_json(
            system_prompt=FIRST_PASS_PROMPT,
            user_payload={"task": "逐条清洗并标准化景区游客问题", "items": list(items)},
            stage="景区语义第一遍-标准化",
            input_count=len(items),
        )

    def repair_normalization(
        self,
        items: Sequence[Mapping[str, object]],
        previous_output: Mapping[str, object],
        validation_error: str,
    ) -> dict:
        return self.client.complete_json(
            system_prompt=REPAIR_PROMPT,
            user_payload={
                "task": "修复景区问题标准化结果",
                "requested_schema": {
                    "items": [
                        {
                            "source_order": 1,
                            "is_valid": True,
                            "extracted_question": "...",
                            "preliminary_standard_question": "...",
                            "preliminary_category": "...",
                            "reason_code": "仅无效项填写",
                            "reason": "...",
                        }
                    ]
                },
                "validation_error": validation_error,
                "source_items": list(items),
                "previous_output": dict(previous_output),
            },
            stage="景区语义第一遍-repair",
            input_count=len(items),
        )

    def merge_questions(self, items: Sequence[Mapping[str, object]]) -> dict:
        return self.client.complete_json(
            system_prompt=SECOND_PASS_PROMPT,
            user_payload={"task": "跨原始批次语义归并", "items": list(items)},
            stage="景区语义第二遍-跨批归并",
            input_count=len(items),
        )

    def repair_merge(
        self,
        items: Sequence[Mapping[str, object]],
        previous_output: Mapping[str, object],
        validation_error: str,
    ) -> dict:
        return self.client.complete_json(
            system_prompt=REPAIR_PROMPT,
            user_payload={
                "task": "修复景区语义归并结果",
                "requested_schema": {
                    "groups": [
                        {
                            "source_orders": [1],
                            "standard_question": "...",
                            "category": "...",
                            "merge_reason": "...",
                        }
                    ]
                },
                "validation_error": validation_error,
                "source_items": list(items),
                "previous_output": dict(previous_output),
            },
            stage="景区语义第二遍-repair",
            input_count=len(items),
        )


__all__ = [
    "FIRST_PASS_PROMPT",
    "KongtongScenicSemanticAIProvider",
    "REPAIR_PROMPT",
    "SECOND_PASS_PROMPT",
]
