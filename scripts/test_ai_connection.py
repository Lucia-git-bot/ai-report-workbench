"""公司大模型 Responses API 最小连通性测试。

本脚本与现有业务 Provider 完全独立，只从环境变量读取配置，不读取或处理业务数据。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from typing import Mapping
from urllib.parse import urlsplit


ENV_BASE_URL = "COMPANY_AI_BASE_URL"
ENV_API_KEY = "COMPANY_AI_API_KEY"
ENV_USERNAME = "COMPANY_AI_USERNAME"
ENV_MODEL = "COMPANY_AI_MODEL"

PROMPT = "只回复 CONNECTED"
TIMEOUT_SECONDS = 30
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_ERROR_CHARS = 2_000
SUPPORTED_TEST_MODELS = (
    "gpt-5.6-sol",
    "gpt-5.6-luna",
    "gpt-5.6-terra",
)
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

    @property
    def responses_url(self) -> str:
        return f"{self.base_url.rstrip('/')}/responses"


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
        base_url=_required_value(source, ENV_BASE_URL),
        api_key=_required_value(source, ENV_API_KEY),
        username=_required_value(source, ENV_USERNAME),
        model=model_override or _required_value(source, ENV_MODEL),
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

    direct = payload.get("output_text")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()

    fragments: list[str] = []
    output = payload.get("output")
    if isinstance(output, list):
        for item in output:
            if not isinstance(item, dict):
                continue
            content = item.get("content")
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict):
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


def _request_payload(settings: AIConnectionSettings) -> dict[str, str]:
    return {"model": settings.model, "input": PROMPT}


def _build_request(settings: AIConnectionSettings) -> urllib.request.Request:
    body = json.dumps(
        _request_payload(settings),
        ensure_ascii=False,
    ).encode("utf-8")
    request = urllib.request.Request(
        settings.responses_url,
        data=body,
        method="POST",
    )
    # Direct assignment keeps the requested custom header spelling in diagnostics
    # and on the wire. Header names remain case-insensitive per HTTP semantics.
    request.headers["Authorization"] = f"Bearer {settings.api_key}"
    request.headers["UserName"] = settings.username
    request.headers["Content-Type"] = "application/json"
    request.headers["Accept"] = "application/json"
    return request


def _print_request_diagnostics(settings: AIConnectionSettings) -> None:
    print(f"请求URL：{settings.responses_url}")
    print("HTTP方法：POST")
    print(f"模型名：{settings.model}")
    print(f"Header名称：{', '.join(REQUEST_HEADER_NAMES)}")
    print(
        "Body结构："
        + json.dumps(_request_payload(settings), ensure_ascii=False)
    )


def call_responses_api(settings: AIConnectionSettings) -> tuple[int, str]:
    request = _build_request(settings)
    ssl_context = _create_system_ssl_context()

    try:
        with urllib.request.urlopen(
            request,
            timeout=TIMEOUT_SECONDS,
            context=ssl_context,
        ) as response:
            raw_body = response.read(MAX_RESPONSE_BYTES + 1)
            status_code = response.status
    except urllib.error.HTTPError as exc:
        error_body = exc.read(MAX_RESPONSE_BYTES + 1)
        detail = _extract_error_message(error_body, settings.api_key)
        raise HTTPConnectionTestError(
            status_code=exc.code,
            message=f"HTTP {exc.code}：{detail}",
            response_body=_sanitized_response_body(error_body, settings.api_key),
            trace_headers=_trace_headers(exc.headers, settings.api_key),
        ) from None
    except urllib.error.URLError as exc:
        detail = _redact(str(exc.reason), settings.api_key)
        raise ConnectionTestError(f"网络连接失败：{detail}") from None
    except TimeoutError:
        raise ConnectionTestError(
            f"请求超过 {TIMEOUT_SECONDS} 秒未完成，请检查网络或网关状态。"
        ) from None

    if len(raw_body) > MAX_RESPONSE_BYTES:
        raise ConnectionTestError("接口响应过大，已停止读取。")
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
        description="公司大模型Responses API最小连通性测试"
    )
    parser.add_argument(
        "--all-models",
        action="store_true",
        help="依次测试gpt-5.6-sol、gpt-5.6-luna和gpt-5.6-terra",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    models = SUPPORTED_TEST_MODELS if args.all_models else None
    try:
        settings = load_settings(
            model_override=models[0] if models else None,
        )
    except ConnectionTestError as exc:
        print(f"API连接失败：{exc}", file=sys.stderr)
        return 1

    test_models = models or (settings.model,)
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

    if len(results) == len(SUPPORTED_TEST_MODELS) and all(
        status_code == 502 for _, status_code, _ in results
    ):
        print(
            "初步判断：三个模型均返回502，不能归因于单一模型；"
            "需结合公司网关的成功请求规范和追踪ID进一步区分"
            "上游路由异常或网关专有Header/参数要求。"
        )
    return 0 if all(succeeded for _, _, succeeded in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
