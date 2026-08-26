"""OpenAI 兼容的未知问题语义分析 Provider。

本模块只实现 ``UnknownIssueAIProvider`` 所需的三个语义步骤。清洗后的频次、
排序、匹配率、阈值分类和最终结果编排仍由 ``unknown_issue_processor`` 完成。
"""

from __future__ import annotations

import json
import os
import socket
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app.services.unknown_issue_processor import (
    AIMatchCandidate,
    AINewFAQReview,
    AIClassificationResult,
    AIGroupDecision,
    AIOutputValidationError,
    AIProcessingError,
    GroupedIssue,
    IssueDisposition,
    IssueKnowledgeMatch,
    KnowledgeBaseItem,
    SourceUnknownIssue,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "ai.json"
DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_TIMEOUT_SECONDS = 180.0
DEFAULT_CANDIDATE_LIMIT = 12


class AIProviderConfigurationError(Exception):
    """AI Provider 配置缺失或格式无效。"""


class AIProviderNotConfiguredError(AIProviderConfigurationError):
    """没有配置 API Key，可由网页入口回退到本地 Demo Provider。"""


@dataclass(frozen=True)
class UnknownIssueAISettings:
    base_url: str
    api_key: str = field(repr=False)
    model: str
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    candidate_limit: int = DEFAULT_CANDIDATE_LIMIT
    json_mode: bool = True

    @property
    def endpoint(self) -> str:
        normalized = self.base_url.rstrip("/")
        if normalized.endswith("/chat/completions"):
            return normalized
        return f"{normalized}/chat/completions"

    @property
    def provider_label(self) -> str:
        return f"openai-compatible:{self.model}"


def _read_config(path: Path, *, required: bool) -> dict[str, object]:
    if not path.is_file():
        if required:
            raise AIProviderConfigurationError(f"AI配置文件不存在：{path}")
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise AIProviderConfigurationError(f"AI配置文件无法读取或JSON格式不正确：{exc}") from exc
    if not isinstance(payload, dict):
        raise AIProviderConfigurationError("AI配置文件顶层必须是JSON对象。")
    section = payload.get("unknown_issue", payload)
    if not isinstance(section, dict):
        raise AIProviderConfigurationError("AI配置文件中的unknown_issue必须是JSON对象。")
    return section


def _first_nonempty(*values: object) -> str:
    for value in values:
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _positive_float(value: object, label: str, default: float) -> float:
    if value is None or str(value).strip() == "":
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        raise AIProviderConfigurationError(f"{label}必须是有效数字。") from None
    if parsed <= 0:
        raise AIProviderConfigurationError(f"{label}必须大于0。")
    return parsed


def _positive_int(value: object, label: str, default: int) -> int:
    if value is None or str(value).strip() == "":
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise AIProviderConfigurationError(f"{label}必须是有效整数。") from None
    if parsed <= 0:
        raise AIProviderConfigurationError(f"{label}必须大于0。")
    return parsed


def _boolean(value: object, default: bool) -> bool:
    if value is None or str(value).strip() == "":
        return default
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise AIProviderConfigurationError("json_mode必须是true或false。")


def load_unknown_issue_ai_settings(
    environ: Mapping[str, str] | None = None,
    *,
    config_path: str | Path | None = None,
) -> UnknownIssueAISettings:
    """加载配置；环境变量优先于配置文件。"""

    env = os.environ if environ is None else environ
    explicit_path = config_path or env.get("UNKNOWN_ISSUE_AI_CONFIG_FILE")
    path = Path(explicit_path).expanduser() if explicit_path else DEFAULT_CONFIG_PATH
    file_config = _read_config(path, required=bool(explicit_path))

    base_url = _first_nonempty(
        env.get("UNKNOWN_ISSUE_AI_BASE_URL"),
        env.get("OPENAI_BASE_URL"),
        file_config.get("base_url"),
        DEFAULT_BASE_URL,
    )
    api_key = _first_nonempty(
        env.get("UNKNOWN_ISSUE_AI_API_KEY"),
        env.get("OPENAI_API_KEY"),
        file_config.get("api_key"),
    )
    model = _first_nonempty(
        env.get("UNKNOWN_ISSUE_AI_MODEL"),
        env.get("OPENAI_MODEL"),
        file_config.get("model"),
    )
    if not api_key:
        raise AIProviderNotConfiguredError(
            "AI分析服务未配置，请完成配置后运行。当前未知问题AI分析器尚未配置。"
        )
    if not model:
        raise AIProviderConfigurationError("AI模型名称未配置，请完成配置后运行。")

    timeout_seconds = _positive_float(
        _first_nonempty(
            env.get("UNKNOWN_ISSUE_AI_TIMEOUT_SECONDS"),
            file_config.get("timeout_seconds"),
        ),
        "AI请求超时时间",
        DEFAULT_TIMEOUT_SECONDS,
    )
    candidate_limit = _positive_int(
        _first_nonempty(
            env.get("UNKNOWN_ISSUE_AI_CANDIDATE_LIMIT"),
            file_config.get("candidate_limit"),
        ),
        "知识库候选数量",
        DEFAULT_CANDIDATE_LIMIT,
    )
    json_mode_value = env.get("UNKNOWN_ISSUE_AI_JSON_MODE")
    if json_mode_value is None:
        json_mode_value = file_config.get("json_mode")

    return UnknownIssueAISettings(
        base_url=base_url,
        api_key=api_key,
        model=model,
        timeout_seconds=timeout_seconds,
        candidate_limit=candidate_limit,
        json_mode=_boolean(json_mode_value, True),
    )


class OpenAICompatibleChatClient:
    """使用标准库调用 OpenAI 兼容的 ``/chat/completions`` 接口。"""

    def __init__(self, settings: UnknownIssueAISettings) -> None:
        self.settings = settings

    def complete_json(self, *, system_prompt: str, user_payload: object) -> dict:
        body: dict[str, object] = {
            "model": self.settings.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": json.dumps(user_payload, ensure_ascii=False, separators=(",", ":")),
                },
            ],
        }
        if self.settings.json_mode:
            body["response_format"] = {"type": "json_object"}

        request = Request(
            self.settings.endpoint,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.settings.api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.settings.timeout_seconds) as response:
                response_payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            message = "请检查服务地址、API Key和模型名称。"
            try:
                error_payload = json.loads(exc.read().decode("utf-8"))
                api_message = error_payload.get("error", {}).get("message")
                if api_message:
                    message = str(api_message)[:300]
            except (UnicodeError, json.JSONDecodeError, AttributeError):
                pass
            raise AIProcessingError(f"AI服务请求失败（HTTP {exc.code}）：{message}") from exc
        except (URLError, TimeoutError, socket.timeout) as exc:
            raise AIProcessingError("无法连接AI分析服务，请检查服务地址和网络连接。") from exc
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise AIOutputValidationError("AI服务返回的响应不是有效JSON。") from exc

        try:
            content = response_payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise AIOutputValidationError("AI服务响应缺少choices[0].message.content。") from None
        if isinstance(content, list):
            content = "".join(
                str(item.get("text", "")) if isinstance(item, dict) else str(item)
                for item in content
            )
        if isinstance(content, dict):
            return content
        return _parse_json_object(str(content))


def _parse_json_object(content: str) -> dict:
    text = content.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            raise AIOutputValidationError("AI返回内容不是有效的JSON对象。") from None
        try:
            payload = json.loads(text[start : end + 1])
        except json.JSONDecodeError as exc:
            raise AIOutputValidationError("AI返回内容不是有效的JSON对象。") from exc
    if not isinstance(payload, dict):
        raise AIOutputValidationError("AI返回内容必须是JSON对象。")
    return payload


def _required_list(payload: dict, key: str) -> list:
    value = payload.get(key)
    if not isinstance(value, list):
        raise AIOutputValidationError(f"AI返回字段“{key}”必须是列表。")
    return value


def _required_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise AIOutputValidationError(f"AI返回字段“{label}”必须是整数。")
    return value


def _required_bool(value: object, label: str) -> bool:
    if not isinstance(value, bool):
        raise AIOutputValidationError(f"AI返回字段“{label}”必须是布尔值。")
    return value


class OpenAIUnknownIssueAIProvider:
    """基于 OpenAI 兼容 Chat Completions 的真实语义 Provider。"""

    def __init__(
        self,
        settings: UnknownIssueAISettings,
        *,
        client: OpenAICompatibleChatClient | None = None,
    ) -> None:
        self.settings = settings
        self.client = client or OpenAICompatibleChatClient(settings)

    @classmethod
    def from_environment(cls) -> "OpenAIUnknownIssueAIProvider":
        return cls(load_unknown_issue_ai_settings())

    def classify_and_group(
        self, rows: Sequence[SourceUnknownIssue]
    ) -> AIClassificationResult:
        system_prompt = """你是医院知识库运营分析助手。严格按以下规则清洗并归并未知问题，不得补充医院事实，不得遗漏或重复任何source_order，只输出JSON对象。

处理类型只能是：高频疑似新增问题、需人工确认、低价值问题、直接删除。
直接删除：语气词、寒暄、无意义碎片、无法识别ASR错误、与医院无关内容、明显误拨。
保留问题需具有明确用户意图、患者服务价值、可归纳成标准问法，并且不依赖实时人工查询。
将含义相同的自然表达归并为一个标准问法；不要把不同检查、不同人群、不同院区或不同办理条件错误合并。
医生排班、号源、报告状态、预约状态、个人投诉、个人病例、个人费用等实时或个案问题不得自动作为高价值新增FAQ，可归为低价值或需人工确认。
除“直接删除”外，每组必须提供标准问法和类别。

返回结构：
{"groups":[{"source_orders":[0],"disposition":"高频疑似新增问题","standard_question":"...","category":"...","reason":"...","manual_confirmation_point":""}]}
所有输入source_order必须且只能出现一次。"""
        payload = {
            "task": "清洗、归并并分类未知问题",
            "rows": [
                {
                    "source_order": row.source_order,
                    "question": row.question,
                    "inquiry_count": str(row.inquiry_count),
                }
                for row in rows
            ],
        }
        result = self.client.complete_json(system_prompt=system_prompt, user_payload=payload)
        decisions: list[AIGroupDecision] = []
        for index, item in enumerate(_required_list(result, "groups"), start=1):
            if not isinstance(item, dict):
                raise AIOutputValidationError(f"AI返回groups第{index}项必须是对象。")
            orders = tuple(
                _required_int(order, f"groups[{index}].source_orders")
                for order in _required_list(item, "source_orders")
            )
            try:
                disposition = IssueDisposition(item.get("disposition"))
            except ValueError:
                raise AIOutputValidationError(
                    f"AI返回groups第{index}项的disposition无效。"
                ) from None
            decisions.append(
                AIGroupDecision(
                    source_orders=orders,
                    disposition=disposition,
                    standard_question=str(item.get("standard_question", "")),
                    category=str(item.get("category", "")),
                    reason=str(item.get("reason", "")),
                    manual_confirmation_point=str(
                        item.get("manual_confirmation_point", "")
                    ),
                )
            )
        return AIClassificationResult(groups=tuple(decisions))

    def _select_knowledge_candidates(
        self,
        issue: GroupedIssue,
        knowledge_items: Sequence[KnowledgeBaseItem],
    ) -> tuple[KnowledgeBaseItem, ...]:
        system_prompt = f"""你是医院FAQ语义检索助手。根据用户问题，从知识库目录中选择最可能回答该问题的候选，最多{self.settings.candidate_limit}条。重点判断核心意图、检查或服务类型、人群、院区和办理条件；不要只按字面相似。只输出JSON对象：{{"candidate_orders":[0,1]}}。候选序号必须来自输入source_order；即使没有完全匹配，也应返回最相关的弱候选，确实完全无关时可以返回空列表。"""
        payload = {
            "issue": {
                "standard_question": issue.standard_question,
                "category": issue.category,
                "original_questions": list(issue.original_questions),
            },
            "knowledge_catalog": [
                {
                    "source_order": item.source_order,
                    "question": item.question,
                    "answer": item.answer,
                    "category": item.category or "",
                    "keywords": item.keywords or "",
                }
                for item in knowledge_items
            ],
        }
        result = self.client.complete_json(system_prompt=system_prompt, user_payload=payload)
        requested_orders = [
            _required_int(value, "candidate_orders")
            for value in _required_list(result, "candidate_orders")
        ]
        items_by_order = {item.source_order: item for item in knowledge_items}
        selected: list[KnowledgeBaseItem] = []
        seen: set[int] = set()
        for order in requested_orders:
            if order in seen:
                continue
            if order not in items_by_order:
                raise AIOutputValidationError(f"AI引用了不存在的知识库序号{order}。")
            selected.append(items_by_order[order])
            seen.add(order)
            if len(selected) >= self.settings.candidate_limit:
                break
        return tuple(selected)

    def score_knowledge_matches(
        self,
        issue: GroupedIssue,
        knowledge_items: Sequence[KnowledgeBaseItem],
    ) -> Sequence[AIMatchCandidate]:
        selected = self._select_knowledge_candidates(issue, knowledge_items)
        system_prompt = """你是医院知识库匹配审核助手。判断现有答案是否真正回答用户问题，而不是只判断文字相似。不得虚构医院事实。只输出JSON对象。

每个候选按四项离散锚点评分：
1. 用户核心意图一致度：30完全同一问题；20高度相关但范围有差异；10同一大类但不确定；0无关。
2. 答案覆盖度：40可直接回答；30基本回答但缺少部分条件；20只能回答部分；10相关但无法解决；0无法回答。
3. 关键条件覆盖度：20条件完全一致；10部分条件缺失；0关键条件冲突。
4. 类别一致度：10同业务场景；5相关业务；0不同业务。

返回最多3项，按总分降序、答案覆盖度降序排列。总分70-89时suggested_action只能是“建议合并到已有FAQ”或“建议优化已有FAQ”。低于70或高于等于90时suggested_action留空。若没有任何知识库候选，返回一项knowledge_source_order为null、四项均为0的结果。
返回结构：
{"candidates":[{"knowledge_source_order":0,"intent_score":30,"answer_score":40,"condition_score":20,"category_score":10,"answer_summary":"...","reason":"...","suggested_action":"","confirmation_point":""}]}"""
        payload = {
            "issue": {
                "standard_question": issue.standard_question,
                "category": issue.category,
                "original_questions": list(issue.original_questions),
            },
            "knowledge_candidates": [
                {
                    "source_order": item.source_order,
                    "question": item.question,
                    "answer": item.answer,
                    "category": item.category or "",
                    "keywords": item.keywords or "",
                }
                for item in selected
            ],
        }
        result = self.client.complete_json(system_prompt=system_prompt, user_payload=payload)
        candidates: list[AIMatchCandidate] = []
        selected_orders = {item.source_order for item in selected}
        for index, item in enumerate(_required_list(result, "candidates"), start=1):
            if not isinstance(item, dict):
                raise AIOutputValidationError(f"AI返回candidates第{index}项必须是对象。")
            order = item.get("knowledge_source_order")
            if order is not None:
                order = _required_int(order, f"candidates[{index}].knowledge_source_order")
                if order not in selected_orders:
                    raise AIOutputValidationError(
                        f"AI评分结果引用了未进入候选集的知识库序号{order}。"
                    )
            candidates.append(
                AIMatchCandidate(
                    knowledge_source_order=order,
                    intent_score=_required_int(item.get("intent_score"), "intent_score"),
                    answer_score=_required_int(item.get("answer_score"), "answer_score"),
                    condition_score=_required_int(item.get("condition_score"), "condition_score"),
                    category_score=_required_int(item.get("category_score"), "category_score"),
                    answer_summary=str(item.get("answer_summary", "")),
                    reason=str(item.get("reason", "")),
                    suggested_action=str(item.get("suggested_action", "")),
                    confirmation_point=str(item.get("confirmation_point", "")),
                )
            )
        return tuple(candidates)

    def review_new_faq_candidate(
        self,
        issue: GroupedIssue,
        match: IssueKnowledgeMatch,
    ) -> AINewFAQReview:
        system_prompt = """你是医院FAQ运营复核助手。只基于输入判断该未匹配问题是否适合成为新增FAQ候选，不得虚构医院是否实际提供某项服务。四项必须分别判断：用户问题具有普适性；可能被多个患者重复咨询；医院可能存在稳定明确且可由业务人员确认的答案；适合沉淀固定FAQ。医生排班、号源、报告状态、预约状态、个人投诉、个人病例和个人费用等实时或个案问题不能通过。只输出JSON对象：{"is_universal":true,"is_repeatable":true,"has_stable_answer":true,"is_suitable_for_faq":true,"reason":"..."}。"""
        primary = match.primary_candidate
        payload = {
            "issue": {
                "standard_question": issue.standard_question,
                "category": issue.category,
                "original_questions": list(issue.original_questions),
                "inquiry_count": str(issue.merged_inquiry_count),
            },
            "best_existing_match": {
                "knowledge_question": (
                    primary.knowledge_item.question
                    if primary.knowledge_item is not None
                    else ""
                ),
                "match_rate": primary.match_rate,
                "reason": primary.reason,
            },
        }
        result = self.client.complete_json(system_prompt=system_prompt, user_payload=payload)
        return AINewFAQReview(
            is_universal=_required_bool(result.get("is_universal"), "is_universal"),
            is_repeatable=_required_bool(result.get("is_repeatable"), "is_repeatable"),
            has_stable_answer=_required_bool(
                result.get("has_stable_answer"), "has_stable_answer"
            ),
            is_suitable_for_faq=_required_bool(
                result.get("is_suitable_for_faq"), "is_suitable_for_faq"
            ),
            reason=str(result.get("reason", "")),
        )
