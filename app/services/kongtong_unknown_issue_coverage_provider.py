"""Scenic-domain AI adapter for Stage A answer-level coverage review."""

from __future__ import annotations

from typing import Mapping, Sequence

from app.services.unknown_issue_ai_provider import (
    OpenAICompatibleChatClient,
    ResponsesUsageRecord,
    UnknownIssueAISettings,
    load_unknown_issue_ai_settings,
)


# Retrieval bookkeeping produced by the local BM25/RRF recall step.  It is kept
# in the Python candidate objects (audit, draft, Excel, Stage B), but carries no
# information the coverage judge needs, so it is stripped from the AI request
# payload only.
_AI_EXCLUDED_CANDIDATE_FIELDS = frozenset(
    {
        "channel_scores",
        "channel_ranks",
        "matched_fields",
        "retrieval_score",
        "retrieval_rank",
    }
)
_AI_EXCLUDED_GROUP_FIELDS = frozenset(
    {
        "merge_reason",
        "status",
        "merged_question_count",
        "total_frequency",
    }
)


def _coverage_prompt_payload(
    items: Sequence[Mapping[str, object]],
) -> list[dict[str, object]]:
    """Copy recall items for the AI request, dropping non-judgement bookkeeping."""

    payload: list[dict[str, object]] = []
    for item in items:
        group = item.get("group")
        lean_group = (
            {
                key: value
                for key, value in group.items()
                if key not in _AI_EXCLUDED_GROUP_FIELDS
            }
            if isinstance(group, Mapping)
            else group
        )
        candidates = item.get("candidates")
        lean_candidates = (
            [
                {
                    key: value
                    for key, value in candidate.items()
                    if key not in _AI_EXCLUDED_CANDIDATE_FIELDS
                }
                for candidate in candidates
                if isinstance(candidate, Mapping)
            ]
            if isinstance(candidates, list)
            else candidates
        )
        payload.append({**item, "group": lean_group, "candidates": lean_candidates})
    return payload


COVERAGE_PROMPT = """你是景区游客问题的知识库答案覆盖审核助手。只判断现有知识库答案能否回答游客核心问题，不生成新答案，不补充景区事实，只输出JSON对象。

必须同时阅读：标准问题、代表性原始问法、候选FAQ标题、候选FAQ答案、相似问法和分类参考。问题标题不像但答案实际能回答时，仍可判定覆盖。允许多条知识联合覆盖，并在matched_knowledge_ids中列出全部必要知识ID。

coverage_status只能是：完整覆盖、部分覆盖、未覆盖、不适合沉淀为FAQ。
suggested_action必须严格对应：
- 完整覆盖 -> 不新增
- 部分覆盖 -> 补充或优化现有FAQ
- 未覆盖 -> 建议新增FAQ
- 不适合沉淀为FAQ -> 转人工或实时查询

完整覆盖：一条或多条现有答案合起来已能解决核心问题，missing_part必须为空。
部分覆盖：必须分别说明covered_part和missing_part，missing_part不能为空。
未覆盖：候选答案确实无法回答核心问题，matched_knowledge_ids应为空，并说明原因。
不适合沉淀为FAQ：包括实时开放或班次、实时余票、实时天气影响、个人订单或预约、核销、个人退款改约、人工代办、电话转接、投诉纠纷、个性化现场导航、必须查询后台、内部流程、无法形成稳定统一答案或明显临时低复用问题。frequency=1不能单独作为该判断理由。

每个group_id必须且只能返回一次，不得创造输入中不存在的group_id或knowledge_id。
返回结构：
{"judgments":[{"group_id":"group-0001","coverage_status":"部分覆盖","matched_knowledge_ids":[3,17],"answer_summary":"...","covered_part":"...","missing_part":"...","judgment_reason":"...","suggested_action":"补充或优化现有FAQ"}]}"""


REPAIR_PROMPT = """你是景区知识库覆盖审核JSON修复助手。根据原始批次、上一次输出和Python校验错误，返回完整修正结果。只修复结构、枚举、ID覆盖和必填字段；不得新增问题、知识ID或景区事实。必须只输出JSON对象并严格使用requested_schema。"""


class KongtongCoverageAIProvider:
    """LiteLLM adapter. Construction is inert; callers decide whether to invoke it."""

    def __init__(
        self,
        settings: UnknownIssueAISettings,
        *,
        client: OpenAICompatibleChatClient | None = None,
    ) -> None:
        self.settings = settings
        self.client = client or OpenAICompatibleChatClient(settings)

    @classmethod
    def from_environment(cls) -> "KongtongCoverageAIProvider":
        return cls(load_unknown_issue_ai_settings())

    @property
    def usage_records(self) -> tuple[ResponsesUsageRecord, ...]:
        return tuple(getattr(self.client, "usage_records", ()))

    def judge_coverage(self, items: Sequence[Mapping[str, object]]) -> dict:
        return self.client.complete_json(
            system_prompt=COVERAGE_PROMPT,
            user_payload={
                "task": "判断景区知识库答案覆盖情况",
                "items": _coverage_prompt_payload(items),
            },
            stage="景区未知问题阶段A-答案覆盖判断",
            input_count=len(items),
        )

    def repair_coverage(
        self,
        items: Sequence[Mapping[str, object]],
        previous_output: Mapping[str, object],
        validation_error: str,
    ) -> dict:
        return self.client.complete_json(
            system_prompt=REPAIR_PROMPT,
            user_payload={
                "task": "修复景区知识库答案覆盖结果",
                "requested_schema": {
                    "judgments": [
                        {
                            "group_id": "group-0001",
                            "coverage_status": "完整覆盖",
                            "matched_knowledge_ids": [1],
                            "answer_summary": "...",
                            "covered_part": "...",
                            "missing_part": "",
                            "judgment_reason": "...",
                            "suggested_action": "不新增",
                        }
                    ]
                },
                "validation_error": validation_error,
                "source_items": _coverage_prompt_payload(items),
                "previous_output": dict(previous_output),
            },
            stage="景区未知问题阶段A-repair",
            input_count=len(items),
        )


__all__ = [
    "COVERAGE_PROMPT",
    "KongtongCoverageAIProvider",
    "REPAIR_PROMPT",
    "_AI_EXCLUDED_CANDIDATE_FIELDS",
    "_AI_EXCLUDED_GROUP_FIELDS",
    "_coverage_prompt_payload",
]
