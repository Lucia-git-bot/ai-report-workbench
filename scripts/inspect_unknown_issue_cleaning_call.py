"""Inspect ONE real cleaning/grouping AI call: prompt, params, raw response, usage.

Read-only: captures the exact request body and the raw response body of the
hospital unknown-issue first AI stage, then prints where the output tokens go
(final JSON vs. anything else such as model reasoning tokens).

Never writes analysis results; never touches ``data/``.

Usage::

    .venv\\Scripts\\python.exe scripts\\inspect_unknown_issue_cleaning_call.py --rows 5
    .venv\\Scripts\\python.exe scripts\\inspect_unknown_issue_cleaning_call.py --rows 5 --prompt-chars 1200
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.api.unknown_issue import get_ai_provider  # noqa: E402
from app.services.unknown_issue_processor import (  # noqa: E402
    AIOutputValidationError,
    AIProcessingError,
    SourceUnknownIssue,
    build_classification_output,
    read_unknown_issue_excel,
)

DEFAULT_CLIENT_DIR = PROJECT_ROOT / "data" / "report_cycles" / "同仁医院-9efac606c4"


def _latest_cycle(directory: Path) -> Path:
    cycles = sorted(
        path
        for path in directory.iterdir()
        if path.is_dir() and (path / "unknown-issue.json").is_file()
    )
    if not cycles:
        raise SystemExit(f"{directory} 下没有可用的未知问题周期产物。")
    return cycles[-1]


def _rows_from_cycle(cycle: Path, limit: int) -> tuple[SourceUnknownIssue, ...]:
    payload = json.loads((cycle / "unknown-issue.json").read_text(encoding="utf-8"))
    raw_rows = payload["unknownIssues"]["source"]["rows"]
    return tuple(
        SourceUnknownIssue(
            excel_row=int(row.get("excelRow") or 0),
            source_order=int(row.get("sourceOrder") or 0),
            question=str(row.get("question") or ""),
            inquiry_count=Decimal(str(row.get("inquiryCount") or 0)),
            inquiry_time=row.get("inquiryTime"),
            session_id=row.get("sessionId"),
        )
        for row in raw_rows[:limit]
    )


class _RecordingConnection:
    """Wraps the client's connection to capture request/response bodies."""

    def __init__(self, inner, store: dict[str, Any]) -> None:
        self._inner = inner
        self._store = store

    def request(self, method, url, body=None, headers=None):  # noqa: D401
        self._store["method"] = method
        self._store["url"] = url
        self._store["request_body"] = body
        self._store["request_headers"] = {
            key: ("<redacted>" if key.lower() == "authorization" else value)
            for key, value in dict(headers or {}).items()
        }
        return self._inner.request(method, url, body=body, headers=headers)

    def getresponse(self):
        response = self._inner.getresponse()
        self._store["status"] = getattr(response, "status", None)
        original_read = response.read

        def read(*args, **kwargs):
            data = original_read(*args, **kwargs)
            self._store["response_body"] = data
            return data

        response.read = read  # type: ignore[method-assign]
        return response

    def close(self):
        return self._inner.close()


def _estimate_tokens(text: str) -> int:
    """Rough CJK-aware estimate; only used for the 'final JSON share' ratio."""

    return max(1, (len(text) + 1) // 2)


def _print_usage(raw_body: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeError, ValueError):
        print("response_json=无法解析")
        return {}
    usage = payload.get("usage") or {}
    choices = payload.get("choices") or []
    finish_reason = choices[0].get("finish_reason") if choices else None
    message = (choices[0].get("message") or {}) if choices else {}
    content = message.get("content") or ""
    print(f"finish_reason={finish_reason}")
    print(f"usage={json.dumps(usage, ensure_ascii=False)}")
    print(f"message_keys={sorted(message.keys())}")
    if message.get("reasoning_content"):
        print(f"reasoning_content_chars={len(str(message['reasoning_content']))}")
    if message.get("reasoning"):
        print(f"reasoning_chars={len(str(message['reasoning']))}")
    print(f"final_content_chars={len(str(content))}")
    estimated = _estimate_tokens(str(content))
    print(f"final_content_estimated_tokens≈{estimated}")
    completion = None
    for key in ("completion_tokens", "output_tokens"):
        if isinstance(usage.get(key), int):
            completion = usage[key]
            break
    if completion:
        print(
            "final_json_share≈{share:.1%}（completion_tokens={total}）".format(
                share=estimated / completion, total=completion
            )
        )
    details = usage.get("completion_tokens_details") or {}
    if isinstance(details, dict) and details:
        print(f"completion_tokens_details={json.dumps(details, ensure_ascii=False)}")
    try:
        return json.loads(str(content))
    except ValueError:
        return {}


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="检查一次清洗归并调用的真实请求与响应")
    parser.add_argument("--rows", type=int, default=5)
    parser.add_argument("--cycle", default="")
    parser.add_argument("--excel", default="")
    parser.add_argument("--prompt-chars", type=int, default=900)
    parser.add_argument("--user-chars", type=int, default=900)
    args = parser.parse_args(list(argv) if argv is not None else None)

    provider, label = get_ai_provider()
    settings = getattr(provider, "settings", None)
    print(f"provider_label={label}")
    print(f"provider_class={type(provider).__name__}")
    for name in ("model", "wire_api", "timeout_seconds", "chat_max_tokens", "json_mode"):
        if settings is not None and hasattr(settings, name):
            print(f"{name}={getattr(settings, name)}")
    print(f"endpoint={getattr(settings, 'endpoint', None)}")

    client = getattr(provider, "client", None)
    if client is None:
        print("[ERROR] provider 没有 client 属性。")
        return 2

    if args.excel:
        rows = tuple(read_unknown_issue_excel(args.excel).rows[: max(1, args.rows)])
    else:
        cycle = Path(args.cycle) if args.cycle else _latest_cycle(DEFAULT_CLIENT_DIR)
        rows = _rows_from_cycle(cycle, max(1, args.rows))
    print(f"input_rows={len(rows)}")

    store: dict[str, Any] = {}
    original_factory = client._create_connection

    def recording_factory(parsed_endpoint):
        return _RecordingConnection(original_factory(parsed_endpoint), store)

    client._create_connection = recording_factory
    started = time.perf_counter()
    try:
        ai_result = provider.classify_and_group(rows)
    except (AIProcessingError, AIOutputValidationError) as exc:
        elapsed = time.perf_counter() - started
        print(f"call=ERROR elapsed={elapsed:.1f}s type={type(exc).__name__}")
        print(f"error={exc}")
    except Exception as exc:  # noqa: BLE001 - diagnostics script
        elapsed = time.perf_counter() - started
        print(f"call=ERROR elapsed={elapsed:.1f}s type={type(exc).__name__}")
        print(f"error={exc}")
    else:
        elapsed = time.perf_counter() - started
        print(f"call=OK elapsed={elapsed:.1f}s")
    finally:
        client._create_connection = original_factory

    request_body = store.get("request_body") or b""
    print("=== REQUEST ===")
    print(f"url={store.get('url')} request_bytes={len(request_body)}")
    try:
        request_payload = json.loads(request_body.decode("utf-8"))
    except (UnicodeError, ValueError):
        request_payload = {}
    messages = request_payload.get("messages") or []
    for index, message in enumerate(messages):
        content = str(message.get("content") or "")
        limit = args.prompt_chars if message.get("role") == "system" else args.user_chars
        print(f"--- message[{index}] role={message.get('role')} chars={len(content)}")
        print(content[:limit] + ("…" if len(content) > limit else ""))
    for key in ("model", "response_format", "max_tokens", "temperature"):
        if key in request_payload:
            print(f"{key}={json.dumps(request_payload[key], ensure_ascii=False)}")

    print("=== RESPONSE ===")
    print(f"http_status={store.get('status')}")
    raw_body = store.get("response_body") or b""
    print(f"response_bytes={len(raw_body)}")
    parsed = _print_usage(raw_body) if raw_body else {}

    print("=== PARSED GROUPS ===")
    for index, group in enumerate(parsed.get("groups") or [], start=1):
        print(
            "group[{index}] source_orders={orders} disposition={disposition!r} "
            "standard_question_chars={sq} category_chars={cat} reason_chars={reason} "
            "manual_point_chars={point}".format(
                index=index,
                orders=group.get("source_orders"),
                disposition=group.get("disposition"),
                sq=len(str(group.get("standard_question") or "")),
                cat=len(str(group.get("category") or "")),
                reason=len(str(group.get("reason") or "")),
                point=len(str(group.get("manual_confirmation_point") or "")),
            )
        )
        print(f"    standard_question={group.get('standard_question')!r}")
        print(f"    reason={group.get('reason')!r}")

    if "ai_result" in dir() and ai_result is not None:
        try:
            classification = build_classification_output(rows, ai_result)
        except AIOutputValidationError as exc:
            print(f"format_validation=ERROR {exc}")
        else:
            covered = sorted(
                row.source_order
                for issue in classification.all_groups
                for row in issue.source_rows
            )
            print(
                f"format_validation=OK groups={len(classification.all_groups)} "
                f"covered_orders={covered}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
