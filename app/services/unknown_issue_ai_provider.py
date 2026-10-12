"""LiteLLM Responses API 未知问题语义分析 Provider。

本模块只实现 ``UnknownIssueAIProvider`` 所需的三个语义步骤。清洗后的频次、
排序、匹配率、阈值分类和最终结果编排仍由 ``unknown_issue_processor`` 完成。
"""

from __future__ import annotations

import json
import logging
import os
import socket
import ssl
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime
from http.client import HTTPConnection, HTTPSConnection
from itertools import count
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit

from app.services.knowledge_candidate_retriever import (
    KnowledgeCandidateRetriever,
    LocalRetrievalSettings,
)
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
DEFAULT_PROVIDER = "litellm"
DEFAULT_BASE_URL = "https://litellm-ai.cemsmart.com/v1"
DEFAULT_MODEL = "gpt-5.6-sol"
DEFAULT_WIRE_API = "responses"
DEFAULT_REASONING_EFFORT = "medium"
DEFAULT_USERNAME = "lushuqin"
DEFAULT_TIMEOUT_SECONDS = 180.0
DEFAULT_CANDIDATE_LIMIT = 12
DEFAULT_RETRIEVAL_MODE = "shadow"
DEFAULT_CHAT_MAX_TOKENS = 8192
MAX_CLASSIFICATION_REPAIR_ATTEMPTS = 2
MAX_TRANSIENT_HTTP_ATTEMPTS = 3
TRANSIENT_HTTP_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
TRANSIENT_HTTP_RETRY_DELAYS_SECONDS = (2.0, 5.0)
MAX_RETRY_AFTER_SECONDS = 60.0
LARGE_REQUEST_BYTE_THRESHOLD = 128 * 1024
KNOWLEDGE_CATALOG_BATCH_BYTE_BUDGET = 80 * 1024
logger = logging.getLogger(__name__)
request_logger = logging.getLogger("uvicorn.error")


class AIProviderConfigurationError(Exception):
    """AI Provider 配置缺失或格式无效。"""


class AIProviderNotConfiguredError(AIProviderConfigurationError):
    """没有配置 API Key，可由网页入口回退到本地 Demo Provider。"""


@dataclass(frozen=True)
class UnknownIssueAISettings:
    base_url: str
    api_key: str = field(repr=False)
    username: str = field(repr=False)
    model: str
    provider: str = DEFAULT_PROVIDER
    wire_api: str = DEFAULT_WIRE_API
    reasoning_effort: str = DEFAULT_REASONING_EFFORT
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    candidate_limit: int = DEFAULT_CANDIDATE_LIMIT
    retrieval_mode: str = DEFAULT_RETRIEVAL_MODE
    local_retrieval: LocalRetrievalSettings = field(
        default_factory=LocalRetrievalSettings
    )
    json_mode: bool = True
    chat_max_tokens: int = DEFAULT_CHAT_MAX_TOKENS

    @property
    def endpoint(self) -> str:
        normalized = self.base_url.rstrip("/")

        if self.wire_api == "chat_completions":
            if normalized.endswith("/chat/completions"):
                return normalized
            return f"{normalized}/chat/completions"

        if normalized.endswith("/responses"):
            return normalized
        return f"{normalized}/responses"

    @property
    def provider_label(self) -> str:
        return f"litellm:{self.model}"


@dataclass(frozen=True)
class ResponsesUsageRecord:
    """Non-sensitive audit data for one successful Responses request."""

    call_number: int
    stage: str
    input_count: int
    request_chars: int
    request_bytes: int
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    cost: float | None
    elapsed_seconds: float
    attempt_count: int
    http_status: int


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


def _local_retrieval_settings(config: object, *, limit: int) -> LocalRetrievalSettings:
    values = config if isinstance(config, dict) else {}
    defaults = LocalRetrievalSettings(limit=limit)
    return LocalRetrievalSettings(
        limit=limit,
        rrf_k=_positive_int(values.get("rrf_k"), "本地召回RRF参数", defaults.rrf_k),
        channel_depth=_positive_int(
            values.get("channel_depth"), "本地召回通道深度", defaults.channel_depth
        ),
        question_weight=_positive_float(
            values.get("question_weight"), "FAQ问题召回权重", defaults.question_weight
        ),
        keyword_weight=_positive_float(
            values.get("keyword_weight"), "关键词召回权重", defaults.keyword_weight
        ),
        answer_weight=_positive_float(
            values.get("answer_weight"), "FAQ答案召回权重", defaults.answer_weight
        ),
        category_weight=_positive_float(
            values.get("category_weight"), "类别召回权重", defaults.category_weight
        ),
        exact_weight=_positive_float(
            values.get("exact_weight"), "精确包含召回权重", defaults.exact_weight
        ),
        overlap_weight=_positive_float(
            values.get("overlap_weight"), "字符重合召回权重", defaults.overlap_weight
        ),
        alias_weight=_positive_float(
            values.get("alias_weight"), "概念别名召回权重", defaults.alias_weight
        ),
        standard_question_weight=_positive_int(
            values.get("standard_question_weight"),
            "标准问法召回权重",
            defaults.standard_question_weight,
        ),
        original_question_weight=_positive_int(
            values.get("original_question_weight"),
            "原始问法召回权重",
            defaults.original_question_weight,
        ),
    )


def _extract_responses_text(payload: object) -> str:
    """从 Responses API 原始响应中提取最终 assistant 文本。"""

    if not isinstance(payload, dict):
        return ""
    output_text = payload.get("output_text")
    if isinstance(output_text, str) and output_text.strip():
        return output_text.strip()

    fragments: list[str] = []
    output = payload.get("output")
    if not isinstance(output, list):
        return ""
    for item in output:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        content = item.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict) or part.get("type") != "output_text":
                continue
            text = part.get("text")
            if isinstance(text, str) and text:
                fragments.append(text)
    return "".join(fragments).strip()


def _extract_responses_usage(payload: object) -> tuple[int | None, int | None]:
    """Return token counts without retaining request or response content."""

    if not isinstance(payload, dict) or not isinstance(payload.get("usage"), dict):
        return None, None
    usage = payload["usage"]

    def token_count(name: str) -> int | None:
        value = usage.get(name)
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    return token_count("input_tokens"), token_count("output_tokens")


def _extract_chat_completions_text(payload: object) -> str:
    if not isinstance(payload, dict):
        return ""

    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""

    first = choices[0]
    if not isinstance(first, dict):
        return ""

    message = first.get("message")
    if not isinstance(message, dict):
        return ""

    content = message.get("content")
    return content.strip() if isinstance(content, str) else ""


def _extract_chat_completions_usage(
    payload: object,
) -> tuple[int | None, int | None]:
    if not isinstance(payload, dict) or not isinstance(payload.get("usage"), dict):
        return None, None

    usage = payload["usage"]

    prompt_tokens = usage.get("prompt_tokens")
    completion_tokens = usage.get("completion_tokens")

    input_tokens = (
        prompt_tokens
        if isinstance(prompt_tokens, int) and not isinstance(prompt_tokens, bool)
        else None
    )

    output_tokens = (
        completion_tokens
        if isinstance(completion_tokens, int)
        and not isinstance(completion_tokens, bool)
        else None
    )

    return input_tokens, output_tokens


def _extract_response_cost(payload: object) -> float | None:
    """Read an optional gateway-reported request cost without assuming it exists."""

    if not isinstance(payload, dict):
        return None
    candidates: list[object] = [payload.get("response_cost"), payload.get("cost")]
    usage = payload.get("usage")
    if isinstance(usage, dict):
        candidates.extend((usage.get("cost"), usage.get("response_cost")))
    hidden = payload.get("_hidden_params")
    if isinstance(hidden, dict):
        candidates.append(hidden.get("response_cost"))
    for value in candidates:
        if isinstance(value, bool) or value is None:
            continue
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            continue
        if parsed >= 0:
            return parsed
    return None


def _chat_completions_finish_reason(payload: object) -> str:
    """Read the first choice finish_reason without touching message content."""

    if not isinstance(payload, dict):
        return ""
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    first = choices[0]
    if not isinstance(first, dict):
        return ""
    finish_reason = first.get("finish_reason")
    return finish_reason.strip() if isinstance(finish_reason, str) else ""


def _retry_delay_seconds(response: object, attempt: int) -> float:
    """Prefer Retry-After when the gateway sends it, otherwise use backoff."""

    backoff = TRANSIENT_HTTP_RETRY_DELAYS_SECONDS[attempt - 1]
    headers = getattr(response, "headers", None)
    if headers is None:
        return backoff
    try:
        raw_value = headers.get("Retry-After")
    except AttributeError:
        return backoff
    if raw_value is None or str(raw_value).strip() == "":
        return backoff
    try:
        parsed = float(str(raw_value).strip())
    except (TypeError, ValueError):
        return backoff
    if parsed <= 0:
        return backoff
    return min(parsed, MAX_RETRY_AFTER_SECONDS)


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

    configured_provider = str(file_config.get("provider", "")).strip().casefold()
    litellm_config = file_config if configured_provider == DEFAULT_PROVIDER else {}
    provider = _first_nonempty(
        env.get("UNKNOWN_ISSUE_AI_PROVIDER_TYPE"),
        litellm_config.get("provider"),
        DEFAULT_PROVIDER,
    ).casefold()
    if provider != DEFAULT_PROVIDER:
        raise AIProviderConfigurationError("未知问题AI provider必须为litellm。")

    base_url = _first_nonempty(
        env.get("LITELLM_BASE_URL"),
        litellm_config.get("base_url"),
        DEFAULT_BASE_URL,
    )
    parsed_base_url = urlsplit(base_url)
    if parsed_base_url.scheme not in {"http", "https"} or not parsed_base_url.netloc:
        raise AIProviderConfigurationError(
            "公司AI服务地址必须是以http://或https://开头的有效URL。"
        )
    api_key = _first_nonempty(env.get("LITELLM_API_KEY"))
    username = _first_nonempty(
        env.get("LITELLM_USERNAME"),
        litellm_config.get("username"),
        (
            litellm_config.get("http_headers", {}).get("UserName")
            if isinstance(litellm_config.get("http_headers"), dict)
            else ""
        ),
        DEFAULT_USERNAME,
    )
    model = _first_nonempty(
        env.get("LITELLM_MODEL"),
        litellm_config.get("model"),
        DEFAULT_MODEL,
    )
    wire_api = _first_nonempty(
        env.get("LITELLM_WIRE_API"),
        litellm_config.get("wire_api"),
        DEFAULT_WIRE_API,
    ).casefold()

    if wire_api not in {"responses", "chat_completions"}:
        raise AIProviderConfigurationError(
            "未知问题AI wire_api仅支持responses或chat_completions。"
        )

    reasoning_effort = _first_nonempty(
        env.get("LITELLM_REASONING_EFFORT"),
        litellm_config.get("reasoning_effort"),
        litellm_config.get("model_reasoning_effort"),
        DEFAULT_REASONING_EFFORT,
    ).casefold()
    if not api_key:
        raise AIProviderNotConfiguredError(
            "AI分析服务未配置，请设置LITELLM_API_KEY后重启服务。"
        )

    timeout_seconds = _positive_float(
        _first_nonempty(
            env.get("UNKNOWN_ISSUE_AI_TIMEOUT_SECONDS"),
            litellm_config.get("timeout_seconds"),
        ),
        "AI请求超时时间",
        DEFAULT_TIMEOUT_SECONDS,
    )
    candidate_limit = _positive_int(
        _first_nonempty(
            env.get("UNKNOWN_ISSUE_AI_CANDIDATE_LIMIT"),
            litellm_config.get("candidate_limit"),
        ),
        "知识库候选数量",
        DEFAULT_CANDIDATE_LIMIT,
    )
    retrieval_mode = _first_nonempty(
        env.get("UNKNOWN_ISSUE_AI_RETRIEVAL_MODE"),
        litellm_config.get("retrieval_mode"),
        DEFAULT_RETRIEVAL_MODE,
    ).casefold()
    if retrieval_mode not in {"legacy_gpt_catalog", "local_hybrid", "shadow"}:
        raise AIProviderConfigurationError(
            "retrieval_mode仅支持legacy_gpt_catalog、local_hybrid或shadow。"
        )
    local_candidate_limit = _positive_int(
        _first_nonempty(
            env.get("UNKNOWN_ISSUE_AI_LOCAL_CANDIDATE_LIMIT"),
            litellm_config.get("local_candidate_limit"),
        ),
        "本地知识库候选数量",
        LocalRetrievalSettings().limit,
    )
    local_retrieval = _local_retrieval_settings(
        litellm_config.get("local_retrieval"), limit=local_candidate_limit
    )
    json_mode_value = env.get("UNKNOWN_ISSUE_AI_JSON_MODE")
    if json_mode_value is None:
        json_mode_value = litellm_config.get("json_mode")
    chat_max_tokens = _positive_int(
        _first_nonempty(
            env.get("UNKNOWN_ISSUE_AI_CHAT_MAX_TOKENS"),
            litellm_config.get("chat_max_tokens"),
        ),
        "chat_completions输出上限",
        DEFAULT_CHAT_MAX_TOKENS,
    )

    return UnknownIssueAISettings(
        base_url=base_url,
        api_key=api_key,
        username=username,
        model=model,
        provider=provider,
        wire_api=wire_api,
        reasoning_effort=reasoning_effort,
        timeout_seconds=timeout_seconds,
        candidate_limit=candidate_limit,
        retrieval_mode=retrieval_mode,
        local_retrieval=local_retrieval,
        json_mode=_boolean(json_mode_value, True),
        chat_max_tokens=chat_max_tokens,
    )


class OpenAICompatibleChatClient:
    """使用标准库调用 LiteLLM 的 OpenAI Responses 兼容接口。"""

    def __init__(self, settings: UnknownIssueAISettings) -> None:
        self.settings = settings
        self.ssl_context = _create_system_ssl_context()
        self._call_sequence = count(1)
        self.usage_records: list[ResponsesUsageRecord] = []

    def complete_json(
        self,
        *,
        system_prompt: str,
        user_payload: object,
        stage: str = "其他",
        input_count: int = 0,
    ) -> dict:
        user_content = json.dumps(
            user_payload,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        if self.settings.wire_api == "chat_completions":
            body: dict[str, object] = {
                "model": self.settings.model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {
                        "role": "user",
                        "content": user_content,
                    },
                ],
            }

            if self.settings.json_mode:
                body["response_format"] = {"type": "json_object"}

            # DeepSeek等推理模型在chat_completions链路上不接收reasoning参数；
            # 推理强度由模型自身决定，这是有意行为，不是遗漏。
            body["max_tokens"] = self.settings.chat_max_tokens

        else:
            body = {
                "model": self.settings.model,
                "input": [
                    {"role": "system", "content": system_prompt},
                    {
                        "role": "user",
                        "content": user_content,
                    },
                ],
                "reasoning": {"effort": self.settings.reasoning_effort},
            }

            if self.settings.json_mode:
                body["text"] = {"format": {"type": "json_object"}}

        encoded_body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        request_character_count = len(system_prompt) + len(user_content)
        request_byte_count = len(encoded_body)
        estimated_token_count = max(1, (request_character_count + 1) // 2)
        is_large_request = request_byte_count >= LARGE_REQUEST_BYTE_THRESHOLD
        call_number = next(self._call_sequence)
        headers = {
            "Authorization": f"Bearer {self.settings.api_key}",
            "UserName": self.settings.username,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        parsed_endpoint = urlsplit(self.settings.endpoint)
        request_path = parsed_endpoint.path or "/"
        if parsed_endpoint.query:
            request_path = f"{request_path}?{parsed_endpoint.query}"
        response_payload: object | None = None
        for attempt in range(1, MAX_TRANSIENT_HTTP_ATTEMPTS + 1):
            started_at = datetime.now().astimezone().isoformat(timespec="milliseconds")
            started = time.perf_counter()
            request_logger.info(
                "AI call start call=%s stage=%s attempt=%s/%s input_count=%s "
                "request_chars=%s request_bytes=%s estimated_tokens=%s "
                "large_request=%s model=%s "
                "started_at=%s",
                call_number,
                stage,
                attempt,
                MAX_TRANSIENT_HTTP_ATTEMPTS,
                input_count,
                request_character_count,
                request_byte_count,
                estimated_token_count,
                is_large_request,
                self.settings.model,
                started_at,
            )
            connection = self._create_connection(parsed_endpoint)
            try:
                connection.request("POST", request_path, body=encoded_body, headers=headers)
                response = connection.getresponse()
                status_code = response.status
                response_body = response.read()
                elapsed_seconds = time.perf_counter() - started
                if not 200 <= status_code < 300:
                    request_logger.warning(
                        "AI call failed call=%s stage=%s attempt=%s/%s input_count=%s "
                        "request_chars=%s request_bytes=%s estimated_tokens=%s "
                        "large_request=%s model=%s elapsed_seconds=%.3f http_status=%s",
                        call_number,
                        stage,
                        attempt,
                        MAX_TRANSIENT_HTTP_ATTEMPTS,
                        input_count,
                        request_character_count,
                        request_byte_count,
                        estimated_token_count,
                        is_large_request,
                        self.settings.model,
                        elapsed_seconds,
                        status_code,
                    )
                    error = _CompanyAIHTTPError(status_code, response_body)
                    if (
                        status_code in TRANSIENT_HTTP_STATUS_CODES
                        and attempt < MAX_TRANSIENT_HTTP_ATTEMPTS
                    ):
                        retry_delay = _retry_delay_seconds(response, attempt)
                        request_logger.warning(
                            "AI call retry scheduled call=%s stage=%s next_attempt=%s/%s "
                            "delay_seconds=%.1f http_status=%s",
                            call_number,
                            stage,
                            attempt + 1,
                            MAX_TRANSIENT_HTTP_ATTEMPTS,
                            retry_delay,
                            status_code,
                        )
                        time.sleep(retry_delay)
                        continue
                    raise error
                response_payload = json.loads(response_body.decode("utf-8"))

                if self.settings.wire_api == "chat_completions":
                    usage_input_tokens, usage_output_tokens = _extract_chat_completions_usage(
                        response_payload
                    )
                else:
                    usage_input_tokens, usage_output_tokens = _extract_responses_usage(
                        response_payload
                    )

                if self.settings.wire_api == "chat_completions":
                    finish_reason = _chat_completions_finish_reason(response_payload)
                    if finish_reason == "length":
                        request_logger.warning(
                            "AI call truncated call=%s stage=%s input_count=%s model=%s "
                            "max_tokens=%s finish_reason=%s completion_tokens=%s",
                            call_number,
                            stage,
                            input_count,
                            self.settings.model,
                            self.settings.chat_max_tokens,
                            finish_reason,
                            usage_output_tokens,
                        )
                        raise AIOutputValidationError(
                            "AI输出达到长度上限，结果被截断。请缩小批次或提高chat_max_tokens后重试。"
                            f"（阶段：{stage}，输入数量：{input_count}，"
                            f"max_tokens：{self.settings.chat_max_tokens}）。"
                        )

                usage_total_tokens = (
                    usage_input_tokens + usage_output_tokens
                    if usage_input_tokens is not None and usage_output_tokens is not None
                    else None
                )
                usage_cost = _extract_response_cost(response_payload)
                completed_elapsed_seconds = time.perf_counter() - started
                self.usage_records.append(
                    ResponsesUsageRecord(
                        call_number=call_number,
                        stage=stage,
                        input_count=input_count,
                        request_chars=request_character_count,
                        request_bytes=request_byte_count,
                        input_tokens=usage_input_tokens,
                        output_tokens=usage_output_tokens,
                        total_tokens=usage_total_tokens,
                        cost=usage_cost,
                        elapsed_seconds=completed_elapsed_seconds,
                        attempt_count=attempt,
                        http_status=status_code,
                    )
                )
                request_logger.info(
                    "AI call completed call=%s stage=%s attempt=%s/%s input_count=%s "
                    "request_chars=%s request_bytes=%s estimated_tokens=%s "
                    "usage.input_tokens=%s usage.output_tokens=%s usage.total_tokens=%s "
                    "usage.cost=%s "
                    "large_request=%s model=%s elapsed_seconds=%.3f http_status=%s",
                    call_number,
                    stage,
                    attempt,
                    MAX_TRANSIENT_HTTP_ATTEMPTS,
                    input_count,
                    request_character_count,
                    request_byte_count,
                    estimated_token_count,
                    usage_input_tokens,
                    usage_output_tokens,
                    usage_total_tokens,
                    usage_cost,
                    is_large_request,
                    self.settings.model,
                    completed_elapsed_seconds,
                    status_code,
                )
                break
            except _CompanyAIHTTPError as exc:
                message = "请检查服务地址、API Key和模型名称。"
                try:
                    error_payload = json.loads(exc.response_body.decode("utf-8"))
                    api_message = error_payload.get("error", {}).get("message")
                    if api_message:
                        message = _redact_sensitive(
                            str(api_message),
                            self.settings.api_key,
                            self.settings.username,
                        )[:300]
                except (UnicodeError, json.JSONDecodeError, AttributeError):
                    pass
                if exc.status_code in TRANSIENT_HTTP_STATUS_CODES:
                    if exc.status_code == 429:
                        raise AIProcessingError(
                            "AI服务触发速率限制（TPM/并发），已按退避重试3次仍失败"
                            f"（HTTP 429，阶段：{stage}，输入数量：{input_count}，"
                            f"请求字符数：{request_character_count}，请求字节数：{request_byte_count}）。"
                            "请降低批次规模或稍后重试；"
                            "如仍失败，请联系管理员确认模型配额。"
                        ) from exc
                    raise AIProcessingError(
                        "AI服务瞬时错误连续发生3次，已停止重试"
                        f"（HTTP {exc.status_code}，阶段：{stage}，输入数量：{input_count}，"
                        f"请求字符数：{request_character_count}，请求字节数：{request_byte_count}）。"
                        "请稍后使用同一文件重试；"
                        "如仍失败，请联系管理员查看该阶段日志。"
                    ) from exc
                raise AIProcessingError(
                    f"AI服务请求失败（HTTP {exc.status_code}，阶段：{stage}）：{message}"
                ) from exc
            except (OSError, TimeoutError, socket.timeout, ssl.SSLError) as exc:
                request_logger.warning(
                    "AI call transport error call=%s stage=%s attempt=%s/%s "
                    "input_count=%s request_chars=%s request_bytes=%s "
                    "estimated_tokens=%s model=%s elapsed_seconds=%.3f "
                    "http_status=none error_type=%s",
                    call_number,
                    stage,
                    attempt,
                    MAX_TRANSIENT_HTTP_ATTEMPTS,
                    input_count,
                    request_character_count,
                    request_byte_count,
                    estimated_token_count,
                    self.settings.model,
                    time.perf_counter() - started,
                    type(exc).__name__,
                )
                raise AIProcessingError("无法连接AI分析服务，请检查服务地址和网络连接。") from exc
            except (UnicodeError, json.JSONDecodeError) as exc:
                request_logger.warning(
                    "AI call invalid response call=%s stage=%s attempt=%s/%s "
                    "input_count=%s request_chars=%s request_bytes=%s model=%s "
                    "elapsed_seconds=%.3f http_status=200",
                    call_number,
                    stage,
                    attempt,
                    MAX_TRANSIENT_HTTP_ATTEMPTS,
                    input_count,
                    request_character_count,
                    request_byte_count,
                    self.settings.model,
                    time.perf_counter() - started,
                )
                raise AIOutputValidationError("AI服务返回的响应不是有效JSON。") from exc
            finally:
                connection.close()

        if response_payload is None:
            raise AIProcessingError(
                f"AI服务请求未返回结果（阶段：{stage}，输入数量：{input_count}）。"
            )

        if self.settings.wire_api == "chat_completions":
            content = _extract_chat_completions_text(response_payload)
        else:
            content = _extract_responses_text(response_payload)

        if not content:
            raise AIOutputValidationError("AI服务响应中缺少最终文本。")

        return _parse_json_object(content)

    def _create_connection(self, parsed_endpoint) -> HTTPConnection:
        if parsed_endpoint.scheme == "https":
            return HTTPSConnection(
                parsed_endpoint.hostname,
                parsed_endpoint.port,
                timeout=self.settings.timeout_seconds,
                context=self.ssl_context,
            )
        return HTTPConnection(
            parsed_endpoint.hostname,
            parsed_endpoint.port,
            timeout=self.settings.timeout_seconds,
        )


class _CompanyAIHTTPError(Exception):
    def __init__(self, status_code: int, response_body: bytes) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code
        self.response_body = response_body


def _create_system_ssl_context() -> ssl.SSLContext:
    try:
        import truststore
    except ImportError:
        raise AIProviderConfigurationError(
            "缺少公司AI连接依赖truststore，请运行："
            ".\\.venv\\Scripts\\python.exe -m pip install -r requirements.txt"
        ) from None
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


def _redact_secret(message: str, api_key: str) -> str:
    return message.replace(api_key, "***REDACTED***") if api_key else message


def _redact_sensitive(message: str, *secrets: str) -> str:
    redacted = message
    for secret in secrets:
        redacted = _redact_secret(redacted, secret)
    return redacted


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


@dataclass(frozen=True)
class _ClassificationIntegrity:
    missing_orders: tuple[int, ...]
    duplicate_orders: tuple[int, ...]
    unknown_orders: tuple[int, ...]

    @property
    def is_complete(self) -> bool:
        return not (self.missing_orders or self.duplicate_orders or self.unknown_orders)


def _parse_group_decision(item: object, index: int) -> AIGroupDecision:
    if not isinstance(item, dict):
        raise AIOutputValidationError(f"AI返回groups第{index}项必须是对象。")
    orders = tuple(
        _required_int(order, f"groups[{index}].source_orders")
        for order in _required_list(item, "source_orders")
    )
    try:
        disposition = IssueDisposition(item.get("disposition"))
    except (TypeError, ValueError):
        raise AIOutputValidationError(
            f"AI返回groups第{index}项的disposition无效。"
        ) from None
    return AIGroupDecision(
        source_orders=orders,
        disposition=disposition,
        standard_question=str(item.get("standard_question", "")),
        category=str(item.get("category", "")),
        reason=str(item.get("reason", "")),
        manual_confirmation_point=str(item.get("manual_confirmation_point", "")),
    )


def _parse_classification_result(payload: dict) -> list[AIGroupDecision]:
    return [
        _parse_group_decision(item, index)
        for index, item in enumerate(_required_list(payload, "groups"), start=1)
    ]


def _classification_integrity(
    rows: Sequence[SourceUnknownIssue], groups: Sequence[AIGroupDecision]
) -> _ClassificationIntegrity:
    expected = {row.source_order for row in rows}
    counts = Counter(
        order for group in groups for order in group.source_orders
    )
    returned = set(counts)
    return _ClassificationIntegrity(
        missing_orders=tuple(sorted(expected - returned)),
        duplicate_orders=tuple(
            sorted(order for order, count in counts.items() if count != 1 and order in expected)
        ),
        unknown_orders=tuple(sorted(returned - expected)),
    )


def _integrity_error(integrity: _ClassificationIntegrity) -> AIOutputValidationError:
    details: list[str] = []
    if integrity.missing_orders:
        details.append(
            f"遗漏了{len(integrity.missing_orders)}条原始问题，序号"
            f"{list(integrity.missing_orders[:10])}"
        )
    if integrity.duplicate_orders:
        details.append(
            f"原始问题序号{list(integrity.duplicate_orders[:10])}被AI重复分配到多个分组"
        )
    if integrity.unknown_orders:
        details.append(
            f"引用了不存在的原始问题序号{list(integrity.unknown_orders[:10])}"
        )
    return AIOutputValidationError(
        "AI清洗结果完整性校验失败：" + "；".join(details) + "。"
    )


def _group_summary(index: int, group: AIGroupDecision) -> dict[str, object]:
    return {
        "group_index": index,
        "disposition": group.disposition.value,
        "standard_question": group.standard_question,
        "category": group.category,
    }


def _resolved_new_group(item: dict, source_order: int, label: str) -> AIGroupDecision:
    try:
        disposition = IssueDisposition(item.get("disposition"))
    except (TypeError, ValueError):
        raise AIOutputValidationError(f"{label}返回的disposition无效。") from None
    standard_question = str(item.get("standard_question", ""))
    category = str(item.get("category", ""))
    if disposition is not IssueDisposition.DELETE:
        if not standard_question.strip():
            raise AIOutputValidationError(f"{label}创建的新分组缺少标准问法。")
        if not category.strip():
            raise AIOutputValidationError(f"{label}创建的新分组缺少类别。")
    return AIGroupDecision(
        source_orders=(source_order,),
        disposition=disposition,
        standard_question=standard_question,
        category=category,
        reason=str(item.get("reason", "")),
        manual_confirmation_point=str(item.get("manual_confirmation_point", "")),
    )


def _apply_group_assignment(
    groups: Sequence[AIGroupDecision],
    *,
    source_order: int,
    assignment: dict,
    allowed_existing_indexes: set[int],
    label: str,
) -> list[AIGroupDecision]:
    action = str(assignment.get("action", "")).strip().casefold()
    selected_index: int | None = None
    new_group: AIGroupDecision | None = None
    if action == "existing":
        selected_index = _required_int(assignment.get("group_index"), f"{label}.group_index")
        if selected_index not in allowed_existing_indexes:
            raise AIOutputValidationError(f"{label}选择了不允许的候选分组{selected_index}。")
    elif action == "new":
        new_group = _resolved_new_group(assignment, source_order, label)
    else:
        raise AIOutputValidationError(f"{label}的action必须是existing或new。")

    updated: list[AIGroupDecision] = []
    for index, group in enumerate(groups, start=1):
        orders = [order for order in group.source_orders if order != source_order]
        if index == selected_index:
            orders.append(source_order)
        if orders:
            updated.append(replace(group, source_orders=tuple(sorted(set(orders)))))
    if new_group is not None:
        updated.append(new_group)
    return updated


class OpenAIUnknownIssueAIProvider:
    """基于 OpenAI 兼容 Chat Completions 的真实语义 Provider。"""

    def __init__(
        self,
        settings: UnknownIssueAISettings,
        *,
        client: OpenAICompatibleChatClient | None = None,
        local_retriever: KnowledgeCandidateRetriever | None = None,
    ) -> None:
        self.settings = settings
        self.client = client or OpenAICompatibleChatClient(settings)
        self.local_retriever = local_retriever or KnowledgeCandidateRetriever(
            settings.local_retrieval
        )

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
        result = self.client.complete_json(
            system_prompt=system_prompt,
            user_payload=payload,
            stage="首次问题清洗/归并",
            input_count=len(rows),
        )
        decisions = _parse_classification_result(result)
        rows_by_order = {row.source_order: row for row in rows}

        for attempt in range(1, MAX_CLASSIFICATION_REPAIR_ATTEMPTS + 1):
            integrity = _classification_integrity(rows, decisions)
            if integrity.is_complete:
                return AIClassificationResult(groups=tuple(decisions))
            self._log_integrity_diagnostics(
                rows_by_order, decisions, integrity, attempt=attempt
            )
            if integrity.unknown_orders:
                break
            try:
                for source_order in integrity.duplicate_orders:
                    decisions = self._resolve_duplicate_source(
                        rows_by_order[source_order], decisions, attempt=attempt
                    )
                remaining = _classification_integrity(rows, decisions)
                if remaining.missing_orders:
                    decisions = self._resolve_missing_sources(
                        [rows_by_order[order] for order in remaining.missing_orders],
                        decisions,
                        attempt=attempt,
                    )
            except AIOutputValidationError as exc:
                logger.warning(
                    "AI classification integrity repair attempt %s/%s failed: %s",
                    attempt,
                    MAX_CLASSIFICATION_REPAIR_ATTEMPTS,
                    exc,
                )
                continue

            repaired = _classification_integrity(rows, decisions)
            if repaired.is_complete:
                logger.info(
                    "AI classification integrity repaired on attempt %s/%s",
                    attempt,
                    MAX_CLASSIFICATION_REPAIR_ATTEMPTS,
                )
                return AIClassificationResult(groups=tuple(decisions))

        raise _integrity_error(_classification_integrity(rows, decisions))

    def _log_integrity_diagnostics(
        self,
        rows_by_order: Mapping[int, SourceUnknownIssue],
        groups: Sequence[AIGroupDecision],
        integrity: _ClassificationIntegrity,
        *,
        attempt: int,
    ) -> None:
        logger.warning(
            "AI classification integrity conflict attempt=%s/%s missing=%s duplicate=%s unknown=%s",
            attempt,
            MAX_CLASSIFICATION_REPAIR_ATTEMPTS,
            list(integrity.missing_orders),
            list(integrity.duplicate_orders),
            list(integrity.unknown_orders),
        )
        for source_order in integrity.duplicate_orders:
            row = rows_by_order[source_order]
            candidate_groups = [
                _group_summary(index, group)
                for index, group in enumerate(groups, start=1)
                if source_order in group.source_orders
            ]
            logger.warning(
                "AI duplicate source_order=%s question_chars=%s "
                "candidate_group_indexes=%s candidate_group_count=%s",
                source_order,
                len(row.question),
                [item["group_index"] for item in candidate_groups],
                len(candidate_groups),
            )
        for source_order in integrity.missing_orders:
            row = rows_by_order[source_order]
            logger.warning(
                "AI missing source_order=%s question_chars=%s",
                source_order,
                len(row.question),
            )

    def _resolve_duplicate_source(
        self,
        row: SourceUnknownIssue,
        groups: Sequence[AIGroupDecision],
        *,
        attempt: int,
    ) -> list[AIGroupDecision]:
        candidate_groups = [
            _group_summary(index, group)
            for index, group in enumerate(groups, start=1)
            if row.source_order in group.source_orders
        ]
        allowed_indexes = {int(item["group_index"]) for item in candidate_groups}
        system_prompt = """你是医院未知问题分组冲突裁决助手。一个原始问题被重复放入多个分组。你必须且只能为它选择一个最合适的候选分组；如果所有候选都不合适，可以创建一个独立分组。禁止同时选择多个分组，禁止修改source_order，禁止返回其他source_order，只输出JSON对象。

选择已有分组：
{"source_order":427,"action":"existing","group_index":1}

单独成组：
{"source_order":427,"action":"new","disposition":"需人工确认","standard_question":"...","category":"...","reason":"...","manual_confirmation_point":"..."}

disposition只能是：高频疑似新增问题、需人工确认、低价值问题、直接删除。非直接删除分组必须提供标准问法和类别。"""
        payload = {
            "task": "解决重复分组冲突",
            "repair_attempt": attempt,
            "source": {
                "source_order": row.source_order,
                "question": row.question,
                "inquiry_count": str(row.inquiry_count),
            },
            "candidate_groups": candidate_groups,
        }
        result = self.client.complete_json(
            system_prompt=system_prompt,
            user_payload=payload,
            stage="duplicate冲突处理",
            input_count=1,
        )
        returned_order = _required_int(result.get("source_order"), "conflict.source_order")
        if returned_order != row.source_order:
            raise AIOutputValidationError(
                f"重复冲突裁决返回了错误的原始问题序号{returned_order}。"
            )
        updated = _apply_group_assignment(
            groups,
            source_order=row.source_order,
            assignment=result,
            allowed_existing_indexes=allowed_indexes,
            label="重复冲突裁决",
        )
        logger.info(
            "AI duplicate resolved source_order=%s action=%s group_index=%s",
            row.source_order,
            result.get("action"),
            result.get("group_index"),
        )
        return updated

    def _resolve_missing_sources(
        self,
        rows: Sequence[SourceUnknownIssue],
        groups: Sequence[AIGroupDecision],
        *,
        attempt: int,
    ) -> list[AIGroupDecision]:
        system_prompt = """你是医院未知问题漏项修复助手。输入中的原始问题尚未被分配。每个source_order必须且只能返回一次：可以选择一个已有分组，或创建一个独立分组。禁止遗漏、重复、创造或修改source_order，只输出JSON对象。

返回结构：
{"assignments":[{"source_order":178,"action":"existing","group_index":1},{"source_order":179,"action":"new","disposition":"需人工确认","standard_question":"...","category":"...","reason":"...","manual_confirmation_point":"..."}]}

action只能是existing或new。disposition只能是：高频疑似新增问题、需人工确认、低价值问题、直接删除。非直接删除分组必须提供标准问法和类别。"""
        payload = {
            "task": "补全遗漏的原始问题分组",
            "repair_attempt": attempt,
            "missing_sources": [
                {
                    "source_order": row.source_order,
                    "question": row.question,
                    "inquiry_count": str(row.inquiry_count),
                }
                for row in rows
            ],
            "existing_groups": [
                _group_summary(index, group)
                for index, group in enumerate(groups, start=1)
            ],
        }
        result = self.client.complete_json(
            system_prompt=system_prompt,
            user_payload=payload,
            stage="missing补漏",
            input_count=len(rows),
        )
        assignments = _required_list(result, "assignments")
        expected = {row.source_order for row in rows}
        parsed: dict[int, dict] = {}
        for index, assignment in enumerate(assignments, start=1):
            if not isinstance(assignment, dict):
                raise AIOutputValidationError(f"漏项修复assignments第{index}项必须是对象。")
            source_order = _required_int(
                assignment.get("source_order"), f"assignments[{index}].source_order"
            )
            if source_order not in expected:
                raise AIOutputValidationError(
                    f"漏项修复返回了未请求的原始问题序号{source_order}。"
                )
            if source_order in parsed:
                raise AIOutputValidationError(
                    f"漏项修复重复返回原始问题序号{source_order}。"
                )
            parsed[source_order] = assignment
        missing_assignments = sorted(expected - set(parsed))
        if missing_assignments:
            raise AIOutputValidationError(
                f"漏项修复仍遗漏原始问题序号{missing_assignments}。"
            )

        updated = list(groups)
        existing_indexes = set(range(1, len(groups) + 1))
        for row in rows:
            updated = _apply_group_assignment(
                updated,
                source_order=row.source_order,
                assignment=parsed[row.source_order],
                allowed_existing_indexes=existing_indexes,
                label="漏项修复",
            )
        logger.info(
            "AI missing sources resolved source_orders=%s",
            [row.source_order for row in rows],
        )
        return updated

    def _select_knowledge_candidates(
        self,
        issue: GroupedIssue,
        knowledge_items: Sequence[KnowledgeBaseItem],
    ) -> tuple[KnowledgeBaseItem, ...]:
        system_prompt = f"""你是医院FAQ语义检索助手。根据用户问题，从知识库目录中选择最可能回答该问题的候选，最多{self.settings.candidate_limit}条。重点判断核心意图、检查或服务类型、人群、院区和办理条件；不要只按字面相似。只输出JSON对象：{{"candidate_orders":[0,1]}}。候选序号必须来自输入source_order；即使没有完全匹配，也应返回最相关的弱候选，确实完全无关时可以返回空列表。"""
        batches = self._partition_knowledge_catalog(
            issue,
            knowledge_items,
            system_prompt=system_prompt,
        )
        if len(batches) == 1:
            return self._select_candidates_from_catalog(
                issue,
                batches[0],
                system_prompt=system_prompt,
                stage="知识库匹配-候选检索",
            )

        request_logger.info(
            "AI knowledge catalog batching item_count=%s batch_count=%s "
            "byte_budget=%s",
            len(knowledge_items),
            len(batches),
            KNOWLEDGE_CATALOG_BATCH_BYTE_BUDGET,
        )
        shortlisted: list[KnowledgeBaseItem] = []
        seen: set[int] = set()
        for batch_index, batch in enumerate(batches, start=1):
            selected = self._select_candidates_from_catalog(
                issue,
                batch,
                system_prompt=system_prompt,
                stage=f"知识库匹配-候选检索分批{batch_index}/{len(batches)}",
            )
            for item in selected:
                if item.source_order not in seen:
                    shortlisted.append(item)
                    seen.add(item.source_order)

        if len(shortlisted) <= self.settings.candidate_limit:
            return tuple(shortlisted)
        return self._select_candidates_from_catalog(
            issue,
            shortlisted,
            system_prompt=system_prompt,
            stage="知识库匹配-候选汇总",
        )

    def _partition_knowledge_catalog(
        self,
        issue: GroupedIssue,
        knowledge_items: Sequence[KnowledgeBaseItem],
        *,
        system_prompt: str,
    ) -> tuple[tuple[KnowledgeBaseItem, ...], ...]:
        batches: list[tuple[KnowledgeBaseItem, ...]] = []
        current: list[KnowledgeBaseItem] = []
        for item in knowledge_items:
            candidate = [*current, item]
            payload = self._knowledge_candidate_payload(issue, candidate)
            request_bytes = len(system_prompt.encode("utf-8")) + len(
                json.dumps(
                    payload,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
            )
            if current and request_bytes > KNOWLEDGE_CATALOG_BATCH_BYTE_BUDGET:
                batches.append(tuple(current))
                current = [item]
            else:
                current = candidate
        if current:
            batches.append(tuple(current))
        return tuple(batches) or (tuple(),)

    @staticmethod
    def _knowledge_candidate_payload(
        issue: GroupedIssue,
        knowledge_items: Sequence[KnowledgeBaseItem],
    ) -> dict[str, object]:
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
        return payload

    def _select_candidates_from_catalog(
        self,
        issue: GroupedIssue,
        knowledge_items: Sequence[KnowledgeBaseItem],
        *,
        system_prompt: str,
        stage: str,
    ) -> tuple[KnowledgeBaseItem, ...]:
        payload = self._knowledge_candidate_payload(issue, knowledge_items)
        result = self.client.complete_json(
            system_prompt=system_prompt,
            user_payload=payload,
            stage=stage,
            input_count=len(knowledge_items),
        )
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
        local_result = None
        selected: Sequence[KnowledgeBaseItem]
        from app.services.hospital_unknown_issue_retrieval import (
            HospitalRetrievalError,
            select_hospital_candidates,
        )

        try:
            hospital_selection = select_hospital_candidates(issue, knowledge_items)
        except HospitalRetrievalError as exc:
            # 本地检索失败必须明确报错，绝不回退到高 Token 的整库AI候选检索。
            raise AIProcessingError(str(exc)) from exc
        if hospital_selection is not None:
            selected = hospital_selection.candidates
            request_logger.info(
                "Hospital local retrieval issue_id=%s kb_items=%s candidates=%s "
                "limit=%s elapsed_ms=%.1f",
                issue.issue_id,
                hospital_selection.knowledge_item_count,
                len(hospital_selection.candidates),
                hospital_selection.candidate_limit,
                hospital_selection.elapsed_ms,
            )
        else:
            if self.settings.retrieval_mode in {"local_hybrid", "shadow"}:
                local_result = self.local_retriever.retrieve(issue, knowledge_items)
            if self.settings.retrieval_mode == "local_hybrid":
                selected = local_result.candidates if local_result is not None else ()
            else:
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
        result = self.client.complete_json(
            system_prompt=system_prompt,
            user_payload=payload,
            stage="知识库匹配-候选评分",
            input_count=len(selected),
        )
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
        if self.settings.retrieval_mode == "shadow" and local_result is not None:
            local_positions = {
                item.source_order: rank
                for rank, item in enumerate(local_result.candidates, start=1)
            }
            official_orders = [
                candidate.knowledge_source_order
                for candidate in candidates
                if candidate.knowledge_source_order is not None
            ]
            request_logger.info(
                "Local retrieval shadow issue_id=%s candidate_count=%s "
                "official_top1_rank=%s official_top3_recalled=%s official_candidate_ranks=%s",
                issue.issue_id,
                len(local_result.candidates),
                local_positions.get(official_orders[0]) if official_orders else None,
                all(order in local_positions for order in official_orders[:3]),
                [local_positions.get(order) for order in official_orders[:3]],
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
        result = self.client.complete_json(
            system_prompt=system_prompt,
            user_payload=payload,
            stage="其他-新增FAQ候选判断",
            input_count=1,
        )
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
