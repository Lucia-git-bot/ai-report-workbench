"""Manual diagnostics for the hospital unknown-issue first AI stage.

Read-only: never writes analysis results, never touches ``data/``.

Modes
-----
``--mode ping``   Send ONE very short request through the *same* provider,
                  model, endpoint, timeout and retry logic that the workbench
                  uses, and print status/elapsed/usage.
``--mode sample`` Take a few real unknown-issue rows (from a stored cycle or an
                  Excel file) and run the existing cleaning/grouping call, then
                  validate the AI output with the existing Python validator.

Examples
--------
    .venv\\Scripts\\python.exe scripts\\test_unknown_issue_cleaning_small_sample.py
    .venv\\Scripts\\python.exe scripts\\test_unknown_issue_cleaning_small_sample.py --mode sample --rows 8
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import Iterable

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
    rows = tuple(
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
    return rows


def _usage_summary(provider) -> str:
    client = getattr(provider, "client", None)
    records = tuple(getattr(client, "usage_records", ()) or ())
    if not records:
        return "usage=未记录"
    parts = []
    for record in records[-3:]:
        parts.append(
            "call={call} stage={stage} in={input_tokens} out={output_tokens} "
            "total={total_tokens} elapsed={elapsed:.1f}s http={status}".format(
                call=getattr(record, "call_number", "?"),
                stage=getattr(record, "stage", "?"),
                input_tokens=getattr(record, "input_tokens", None),
                output_tokens=getattr(record, "output_tokens", None),
                total_tokens=getattr(record, "total_tokens", None),
                elapsed=float(getattr(record, "elapsed_seconds", 0.0) or 0.0),
                status=getattr(record, "http_status", None),
            )
        )
    return "usage=" + " | ".join(parts)


def _describe_provider(provider, label: object) -> None:
    settings = getattr(provider, "settings", None)
    print(f"provider_label={label}")
    print(f"provider_class={type(provider).__name__}")
    for name in ("model", "wire_api", "timeout_seconds", "candidate_limit", "retrieval_mode"):
        if settings is not None and hasattr(settings, name):
            print(f"{name}={getattr(settings, name)}")
    endpoint = getattr(settings, "endpoint", None) if settings is not None else None
    print(f"endpoint={endpoint}")


def run_ping(provider, label: object) -> int:
    _describe_provider(provider, label)
    client = getattr(provider, "client", None)
    if client is None:
        print("[ERROR] provider 没有可用的 client 属性，无法发小请求。")
        return 2
    started = time.perf_counter()
    try:
        result = client.complete_json(
            system_prompt="你是连通性测试助手。只输出JSON对象。",
            user_payload={"ping": 1, "expect": '{"ok":true}'},
            stage="连通性冒烟-1条",
            input_count=1,
        )
    except Exception as exc:  # noqa: BLE001 - diagnostics script
        elapsed = time.perf_counter() - started
        print(f"result=ERROR elapsed={elapsed:.1f}s type={type(exc).__name__}")
        print(f"error={exc}")
        print(_usage_summary(provider))
        return 3
    elapsed = time.perf_counter() - started
    print(f"result=OK elapsed={elapsed:.1f}s payload={result!r}")
    print(_usage_summary(provider))
    return 0


def run_sample(provider, label: object, rows: tuple[SourceUnknownIssue, ...]) -> int:
    _describe_provider(provider, label)
    print(f"input_rows={len(rows)}")
    for row in rows:
        print(f"  - order={row.source_order} question={row.question[:40]}")
    started = time.perf_counter()
    try:
        ai_result = provider.classify_and_group(rows)
    except (AIProcessingError, AIOutputValidationError) as exc:
        elapsed = time.perf_counter() - started
        print(f"cleaning=ERROR elapsed={elapsed:.1f}s type={type(exc).__name__}")
        print(f"error={exc}")
        print(_usage_summary(provider))
        return 3
    except Exception as exc:  # noqa: BLE001 - diagnostics script
        elapsed = time.perf_counter() - started
        print(f"cleaning=ERROR elapsed={elapsed:.1f}s type={type(exc).__name__}")
        print(f"error={exc}")
        print(_usage_summary(provider))
        return 3
    elapsed = time.perf_counter() - started
    groups = getattr(ai_result, "groups", ())
    print(f"cleaning=OK elapsed={elapsed:.1f}s groups={len(groups)}")
    print(_usage_summary(provider))
    try:
        classification = build_classification_output(rows, ai_result)
    except AIOutputValidationError as exc:
        print(f"format_validation=ERROR {exc}")
        return 4
    dispositions = {}
    for issue in classification.all_groups:
        dispositions[issue.disposition.value] = dispositions.get(issue.disposition.value, 0) + 1
    print(f"format_validation=OK groups={len(classification.all_groups)} dispositions={dispositions}")
    covered = sorted(order for issue in classification.all_groups for order in
                     (row.source_order for row in issue.source_rows))
    print(f"source_orders_covered={covered}")
    return 0


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="医院未知问题首个AI阶段诊断")
    parser.add_argument("--mode", choices=("ping", "sample"), default="ping")
    parser.add_argument("--rows", type=int, default=8, help="sample 模式使用多少条真实问题（5–10）")
    parser.add_argument("--cycle", default="", help="指定周期目录；默认取最新周期")
    parser.add_argument("--excel", default="", help="直接读取未知问题 Excel（优先于 --cycle）")
    args = parser.parse_args(list(argv) if argv is not None else None)

    provider, label = get_ai_provider()
    if args.mode == "ping":
        return run_ping(provider, label)

    if args.excel:
        unknown = read_unknown_issue_excel(args.excel)
        rows = tuple(unknown.rows[: max(1, args.rows)])
    else:
        cycle = Path(args.cycle) if args.cycle else _latest_cycle(DEFAULT_CLIENT_DIR)
        rows = _rows_from_cycle(cycle, max(1, args.rows))
    return run_sample(provider, label, rows)


if __name__ == "__main__":
    raise SystemExit(main())
