"""Structured AI provider contract and prompt for Kongtong unknown-issue Stage B.

The historical manually curated workbook is deliberately not part of either prompt.
"""

from __future__ import annotations

from typing import Any, Mapping, Protocol, Sequence

from app.services.unknown_issue_ai_provider import (
    OpenAICompatibleChatClient,
    ResponsesUsageRecord,
    UnknownIssueAISettings,
    load_unknown_issue_ai_settings,
)


STAGE_B_RECHECK_PROMPT = """
你是景区知识库缺口复核员。输入包含阶段A问题、阶段A缺失部分和完整知识库的本地召回候选。
请按候选FAQ的真实答案做答案级复核，而不是判断标题相似度；多条知识可以联合覆盖。
结论只能是：完整覆盖、部分覆盖、未覆盖、不适合沉淀为FAQ。
部分覆盖时 gap_question 只能保留仍未被回答的知识点，不得带回已经覆盖的部分。
实时开放、船班、余票或天气状态，个人订单、预约、核销、退款改约，后台查询、人工代办、电话转接、
投诉纠纷、个性化现场导航、内部流程、临时活动、特定日期产品和极端低复用问题等不能形成稳定答案的问题，
应判为不适合沉淀为FAQ。频次为1不能单独作为删除理由。不得编造景区政策或答案。
必须逐个返回输入的 group_id。
""".strip()


STAGE_B_MERGE_PROMPT = """
你是景区FAQ缺口整理员。输入只包含已经二次复核后仍需沉淀的真实知识缺口。
只有同一咨询场景、可由同一套完整答案回答、且不会掩盖不同规则时才允许归并。
为每个最终组生成具体业务意图分类和游客会自然说出的完整问题；不要使用“门票问题/其他问题”等宽泛分类，
不要输出内部术语、缺少XX知识、关键词串，也不得引入来源中不存在的金额、日期、资格或政策事实。
每个输入 group_id 必须且只能进入一个 final_group。
""".strip()


class ScenicStageBAIProvider(Protocol):
    def recheck_candidates(self, items: Sequence[Mapping[str, object]]) -> dict[str, Any]: ...

    def repair_recheck(
        self,
        items: Sequence[Mapping[str, object]],
        previous_output: Mapping[str, object],
        validation_error: str,
    ) -> dict[str, Any]: ...

    def merge_final_gaps(self, items: Sequence[Mapping[str, object]]) -> dict[str, Any]: ...

    def repair_merge(
        self,
        items: Sequence[Mapping[str, object]],
        previous_output: Mapping[str, object],
        validation_error: str,
    ) -> dict[str, Any]: ...


STAGE_B_REPAIR_PROMPT = """
你是景区知识库阶段B JSON修复助手。根据原始输入、上次输出和Python校验错误，返回覆盖全部输入ID的完整JSON。
只修复结构、枚举、ID归属和必填字段；不得增加来源中不存在的问题、知识ID、金额、日期、资格或政策事实。
""".strip()


class KongtongStageBAIProvider:
    """Inert-until-called LiteLLM adapter for a future explicit real-AI validation."""

    def __init__(self, settings: UnknownIssueAISettings, *, client: OpenAICompatibleChatClient | None = None) -> None:
        self.settings = settings
        self.client = client or OpenAICompatibleChatClient(settings)

    @classmethod
    def from_environment(cls) -> "KongtongStageBAIProvider":
        return cls(load_unknown_issue_ai_settings())

    @property
    def usage_records(self) -> tuple[ResponsesUsageRecord, ...]:
        return tuple(getattr(self.client, "usage_records", ()))

    def recheck_candidates(self, items: Sequence[Mapping[str, object]]) -> dict[str, Any]:
        return self.client.complete_json(
            system_prompt=STAGE_B_RECHECK_PROMPT,
            user_payload={"task": "阶段B答案级二次复核和知识缺口提取", "items": list(items)},
            stage="景区未知问题阶段B-二次复核",
            input_count=len(items),
        )

    def repair_recheck(self, items, previous_output, validation_error):
        return self.client.complete_json(
            system_prompt=STAGE_B_REPAIR_PROMPT,
            user_payload={"task": "修复阶段B二次复核结果", "source_items": list(items), "previous_output": dict(previous_output), "validation_error": validation_error},
            stage="景区未知问题阶段B-二次复核-repair",
            input_count=len(items),
        )

    def merge_final_gaps(self, items: Sequence[Mapping[str, object]]) -> dict[str, Any]:
        return self.client.complete_json(
            system_prompt=STAGE_B_MERGE_PROMPT,
            user_payload={"task": "阶段B最终知识缺口归并和自然问法生成", "items": list(items)},
            stage="景区未知问题阶段B-最终归并",
            input_count=len(items),
        )

    def repair_merge(self, items, previous_output, validation_error):
        return self.client.complete_json(
            system_prompt=STAGE_B_REPAIR_PROMPT,
            user_payload={"task": "修复阶段B最终归并结果", "source_items": list(items), "previous_output": dict(previous_output), "validation_error": validation_error},
            stage="景区未知问题阶段B-最终归并-repair",
            input_count=len(items),
        )


__all__ = ["KongtongStageBAIProvider", "STAGE_B_MERGE_PROMPT", "STAGE_B_RECHECK_PROMPT", "STAGE_B_REPAIR_PROMPT", "ScenicStageBAIProvider"]
