"""LiteLLM Responses API 最小连通性测试。

本脚本与现有业务 Provider 完全独立，只从环境变量读取配置，不读取或处理业务数据。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import ssl
import sys
from dataclasses import dataclass, replace
from http.client import HTTPConnection, HTTPSConnection
from typing import Mapping
from urllib.parse import urlsplit


ENV_API_KEY = "LITELLM_API_KEY"
ENV_BASE_URL = "LITELLM_BASE_URL"
ENV_USERNAME = "LITELLM_USERNAME"
ENV_MODEL = "LITELLM_MODEL"
ENV_REASONING_EFFORT = "LITELLM_REASONING_EFFORT"

DEFAULT_BASE_URL = "https://litellm-ai.cemsmart.com/v1"
DEFAULT_USERNAME = "lushuqin"
DEFAULT_MODEL = "gpt-5.6-sol"
DEFAULT_REASONING_EFFORT = "medium"
PROMPT = "请只回复：OK"
TIMEOUT_SECONDS = 30
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_ERROR_CHARS = 2_000
REQUEST_HEADER_NAMES = (
    "Authorization",
    "UserName",
    "Content-Type",
    "Accept",
)
TRACE_HEADER_NAMES = {
    "request-id",
    "x-request-id",
    "x-ms-request-id",
    "apim-request-id",
    "trace-id",
    "x-trace-id",
    "traceparent",
    "correlation-id",
    "x-correlation-id",
    "x-ms-correlation-request-id",
}


class ConnectionTestError(Exception):
    """可安全展示给用户的连通性测试错误。"""


class HTTPConnectionTestError(ConnectionTestError):
    """带脱敏响应诊断信息的HTTP错误。"""

    def __init__(
        self,
        status_code: int,
        message: str,
        response_body: str,
        trace_headers: Mapping[str, str],
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response_body = response_body
        self.trace_headers = dict(trace_headers)


@dataclass(frozen=True)
class AIConnectionSettings:
    base_url: str
    api_key: str
    username: str
    model: str
    reasoning_effort: str

    @property
    def responses_url(self) -> str:
        normalized = self.base_url.rstrip("/")
        return normalized if normalized.endswith("/responses") else f"{normalized}/responses"


def _required_value(environ: Mapping[str, str], name: str) -> str:
    value = environ.get(name, "").strip()
    if not value:
        raise ConnectionTestError(f"缺少环境变量：{name}")
    return value


def load_settings(
    environ: Mapping[str, str] | None = None,
    *,
    model_override: str | None = None,
) -> AIConnectionSettings:
    source = os.environ if environ is None else environ
    settings = AIConnectionSettings(
        base_url=source.get(ENV_BASE_URL, "").strip() or DEFAULT_BASE_URL,
        api_key=_required_value(source, ENV_API_KEY),
        username=source.get(ENV_USERNAME, "").strip() or DEFAULT_USERNAME,
        model=model_override or source.get(ENV_MODEL, "").strip() or DEFAULT_MODEL,
        reasoning_effort=(
            source.get(ENV_REASONING_EFFORT, "").strip()
            or DEFAULT_REASONING_EFFORT
        ),
    )
    parsed = urlsplit(settings.base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ConnectionTestError(
            f"{ENV_BASE_URL} 必须是以 http:// 或 https:// 开头的有效地址。"
        )
    return settings


def _redact(text: str, api_key: str) -> str:
    safe = text.replace(api_key, "***REDACTED***") if api_key else text
    safe = re.sub(
        r"(?i)(authorization[\"']?\s*[:=]\s*[\"']?bearer\s+)[^\s\"',}]+",
        r"\1***REDACTED***",
        safe,
    )
    safe = re.sub(
        r"(?i)([?&](?:api[-_]?key|token)=)[^&\s]+",
        r"\1***REDACTED***",
        safe,
    )
    return safe[:MAX_ERROR_CHARS]


def _extract_error_message(raw_body: bytes, api_key: str) -> str:
    text = raw_body.decode("utf-8", errors="replace").strip()
    if not text:
        return "服务未返回错误详情。"
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return _redact(text, api_key)

    error = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(error, dict):
        message = error.get("message") or error.get("code") or error.get("type")
        if message:
            return _redact(str(message), api_key)
    if isinstance(error, str):
        return _redact(error, api_key)
    if isinstance(payload, dict) and payload.get("message"):
        return _redact(str(payload["message"]), api_key)
    return _redact(text, api_key)


def _sanitized_response_body(raw_body: bytes, api_key: str) -> str:
    text = raw_body.decode("utf-8", errors="replace").strip()
    return _redact(text, api_key) if text else "[empty response body]"


def _trace_headers(headers: object, api_key: str) -> dict[str, str]:
    if not hasattr(headers, "items"):
        return {}
    result: dict[str, str] = {}
    for name, value in headers.items():
        if str(name).lower() in TRACE_HEADER_NAMES:
            result[str(name)] = _redact(str(value), api_key)
    return result


def _extract_output_text(payload: object) -> str:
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
            if isinstance(text, str) and text.strip():
                fragments.append(text.strip())
    return "\n".join(fragments).strip()


def _create_system_ssl_context() -> ssl.SSLContext:
    try:
        import truststore
    except ImportError:
        raise ConnectionTestError(
            "缺少测试依赖truststore，请先运行："
            ".\\.venv\\Scripts\\python.exe -m pip install "
            "-r requirements-ai-test.txt"
        ) from None

    # PROTOCOL_TLS_CLIENT keeps certificate-chain and hostname verification enabled.
    # On Windows, truststore delegates verification to the native system trust store.
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


def _request_payload(settings: AIConnectionSettings) -> dict[str, object]:
    return {
        "model": settings.model,
        "input": [
            {
                "role": "user",
                "content": PROMPT,
            }
        ],
        "reasoning": {"effort": settings.reasoning_effort},
    }


def _request_body(settings: AIConnectionSettings) -> bytes:
    return json.dumps(
        _request_payload(settings),
        ensure_ascii=False,
    ).encode("utf-8")


def _request_headers(settings: AIConnectionSettings) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {settings.api_key}",
        "UserName": settings.username,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _print_request_diagnostics(settings: AIConnectionSettings) -> None:
    print("阶段：provider-smoke")
    print(f"请求URL：{settings.responses_url}")
    print("HTTP方法：POST")
    print("Wire API：responses")
    print(f"模型名：{settings.model}")
    print(f"推理强度：{settings.reasoning_effort}")
    print(f"Header名称：{', '.join(REQUEST_HEADER_NAMES)}")
    print(
        "Body结构："
        + json.dumps(_request_payload(settings), ensure_ascii=False)
    )


def call_responses_api(settings: AIConnectionSettings) -> tuple[int, str]:
    ssl_context = _create_system_ssl_context()
    parsed_endpoint = urlsplit(settings.responses_url)
    request_path = parsed_endpoint.path or "/"
    if parsed_endpoint.query:
        request_path = f"{request_path}?{parsed_endpoint.query}"
    connection: HTTPConnection
    if parsed_endpoint.scheme == "https":
        connection = HTTPSConnection(
            parsed_endpoint.hostname,
            parsed_endpoint.port,
            timeout=TIMEOUT_SECONDS,
            context=ssl_context,
        )
    else:
        connection = HTTPConnection(
            parsed_endpoint.hostname,
            parsed_endpoint.port,
            timeout=TIMEOUT_SECONDS,
        )

    try:
        connection.request(
            "POST",
            request_path,
            body=_request_body(settings),
            headers=_request_headers(settings),
        )
        response = connection.getresponse()
        raw_body = response.read(MAX_RESPONSE_BYTES + 1)
        status_code = response.status
        if status_code >= 400:
            detail = _extract_error_message(raw_body, settings.api_key)
            raise HTTPConnectionTestError(
                status_code=status_code,
                message=f"HTTP {status_code}：{detail}",
                response_body=_sanitized_response_body(raw_body, settings.api_key),
                trace_headers=_trace_headers(response.headers, settings.api_key),
            )
    except HTTPConnectionTestError:
        raise
    except (OSError, TimeoutError, socket.timeout, ssl.SSLError) as exc:
        detail = _redact(str(exc), settings.api_key)
        raise ConnectionTestError(f"网络连接失败：{detail}") from None
    finally:
        connection.close()

    if len(raw_body) > MAX_RESPONSE_BYTES:
        raise HTTPConnectionTestError(
            status_code=status_code,
            message="接口响应过大，已停止读取。",
            response_body="[response body exceeded size limit]",
            trace_headers={},
        )
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ConnectionTestError(
            f"HTTP {status_code}：接口返回的不是有效JSON。"
        ) from None

    output_text = _extract_output_text(payload)
    if not output_text:
        raise ConnectionTestError(
            f"HTTP {status_code}：响应中没有可读取的模型文本。"
        )
    return status_code, output_text


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="LiteLLM Responses API最小连通性测试"
    )
    return parser


def main() -> int:
    build_parser().parse_args()
    try:
        settings = load_settings()
    except ConnectionTestError as exc:
        print(f"API连接失败：{exc}", file=sys.stderr)
        return 1

    test_models = (settings.model,)
    results: list[tuple[str, int | None, bool]] = []
    for index, model in enumerate(test_models, start=1):
        current = replace(settings, model=model)
        print(f"\n=== 测试 {index}/{len(test_models)}：{model} ===")
        _print_request_diagnostics(current)
        try:
            status_code, output_text = call_responses_api(current)
        except HTTPConnectionTestError as exc:
            print(f"HTTP状态码：{exc.status_code}")
            if exc.trace_headers:
                print("响应追踪Header：")
                for name, value in exc.trace_headers.items():
                    print(f"  {name}: {value}")
            else:
                print("响应追踪Header：未发现request-id/trace-id")
            print(f"{exc.status_code}响应Body：")
            print(exc.response_body)
            print(f"API连接失败：{exc}")
            results.append((model, exc.status_code, False))
        except ConnectionTestError as exc:
            print(f"API连接失败：{exc}")
            results.append((model, None, False))
        else:
            print(f"HTTP状态码：{status_code}")
            print("TLS证书验证：Windows系统证书存储（已开启）")
            print(f"模型返回文本：{output_text}")
            print("API连接成功")
            results.append((model, status_code, True))

    print("\n=== 测试汇总 ===")
    for model, status_code, succeeded in results:
        outcome = "成功" if succeeded else (
            f"HTTP {status_code}" if status_code is not None else "连接失败"
        )
        print(f"{model}: {outcome}")

    return 0 if all(succeeded for _, _, succeeded in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
