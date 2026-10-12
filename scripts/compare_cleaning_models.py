"""List gateway models and A/B one cleaning/grouping call with another model.

Read-only for the project: the production config is never modified.  The
candidate model is applied only to an in-memory copy of the settings, and only
``classify_and_group`` is called (knowledge matching and everything else is
untouched).

Usage::

    # 1) what models does the gateway expose?
    .venv\\Scripts\\python.exe scripts\\compare_cleaning_models.py --mode list

    # 2) same 8 real questions: production model vs one or two candidates
    .venv\\Scripts\\python.exe scripts\\compare_cleaning_models.py --mode compare ^
        --candidate deepseek-v4.1-flash --candidate gpt-5.6-sol --rows 8
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import time
from decimal import Decimal
from http.client import HTTPSConnection
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from urllib.parse import urlsplit

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.api.unknown_issue import get_ai_provider  # noqa: E402
from app.services.unknown_issue_ai_provider import (  # noqa: E402
    OpenAICompatibleChatClient,
    OpenAIUnknownIssueAIProvider,
)
from app.services.unknown_issue_processor import (  # noqa: E402
    AIOutputValidationError,
    AIProcessingError,
    SourceUnknownIssue,
    build_classification_output,
    read_unknown_issue_excel,
)

DEFAULT_CLIENT_DIR = PROJECT_ROOT / "data" / "report_cycles" / "同仁医院-9efac606c4"
MODEL_LIST_TIMEOUT_SECONDS = 30.0
LOW_COST_HINTS = ("flash", "luna", "mini", "small", "lite", "turbo", "fast", "instant")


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


def _load_rows(args) -> tuple[SourceUnknownIssue, ...]:
    if args.excel:
        return tuple(read_unknown_issue_excel(args.excel).rows[: max(1, args.rows)])
    cycle = Path(args.cycle) if args.cycle else _latest_cycle(DEFAULT_CLIENT_DIR)
    return _rows_from_cycle(cycle, max(1, args.rows))


def _models_path(endpoint: str) -> str:
    path = urlsplit(endpoint).path or "/v1/chat/completions"
    for suffix in ("/chat/completions", "/responses", "/completions"):
        if path.endswith(suffix):
            path = path[: -len(suffix)]
            break
    return path.rstrip("/") + "/models"


def _ssl_context():
    try:
        from app.services.unknown_issue_ai_provider import _create_system_ssl_context

        return _create_system_ssl_context()
    except Exception:  # noqa: BLE001 - diagnostics script
        import ssl

        return ssl.create_default_context()


def run_list(settings) -> int:
    endpoint = getattr(settings, "endpoint", "")
    parsed = urlsplit(endpoint)
    path = _models_path(endpoint)
    print(f"gateway={parsed.scheme}://{parsed.hostname}:{parsed.port or 443}{path}")
    headers = {
        "Authorization": f"Bearer {settings.api_key}",
        "UserName": getattr(settings, "username", "") or "",
        "Accept": "application/json",
    }
    connection = HTTPSConnection(
        parsed.hostname,
        parsed.port,
        timeout=MODEL_LIST_TIMEOUT_SECONDS,
        context=_ssl_context(),
    )
    try:
        started = time.perf_counter()
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        body = response.read()
        elapsed = time.perf_counter() - started
    except Exception as exc:  # noqa: BLE001 - diagnostics script
        print(f"models=ERROR type={type(exc).__name__} error={exc}")
        return 2
    finally:
        connection.close()
    print(f"http_status={response.status} elapsed={elapsed:.1f}s bytes={len(body)}")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeError, ValueError):
        print(f"models_raw={body[:500]!r}")
        return 3
    entries = payload.get("data") if isinstance(payload, Mapping) else payload
    if not isinstance(entries, list):
        print(f"models_payload={json.dumps(payload, ensure_ascii=False)[:800]}")
        return 3
    ids: list[str] = []
    for entry in entries:
        if isinstance(entry, Mapping):
            identifier = entry.get("id") or entry.get("model")
            if identifier:
                ids.append(str(identifier))
        elif isinstance(entry, str):
            ids.append(entry)
    print(f"model_count={len(ids)}")
    for identifier in sorted(ids):
        hint = "  ← 低推理成本候选" if any(key in identifier.lower() for key in LOW_COST_HINTS) else ""
        print(f"  {identifier}{hint}")
    if any(key in identifier.lower() for identifier in ids for key in ("deepseek", "gpt")):
        print("提示：以上仅为网关暴露的清单，是否支持 chat_completions + JSON 结构化输出需用 --mode compare 实测。")
    return 0


def _usage_since(client, start_index: int) -> dict[str, Any]:
    records = tuple(getattr(client, "usage_records", ()) or ())
    new_records = records[start_index:]
    totals: dict[str, Any] = {
        "calls": len(new_records),
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "elapsed_seconds": 0.0,
    }
    for record in new_records:
        totals["input_tokens"] += int(getattr(record, "input_tokens", 0) or 0)
        totals["output_tokens"] += int(getattr(record, "output_tokens", 0) or 0)
        totals["total_tokens"] += int(getattr(record, "total_tokens", 0) or 0)
        totals["elapsed_seconds"] = max(
            totals["elapsed_seconds"], float(getattr(record, "elapsed_seconds", 0.0) or 0.0)
        )
    if not new_records:
        totals["usage_note"] = "客户端未记录 usage（可能是上游未返回）"
    return totals


def _run_one(provider, rows: Sequence[SourceUnknownIssue], label: str) -> dict[str, Any]:
    settings = getattr(provider, "settings", None)
    client = getattr(provider, "client", None)
    model = getattr(settings, "model", label)
    print(f"--- model={model} ({label})")
    start_index = len(tuple(getattr(client, "usage_records", ()) or ())) if client else 0
    started = time.perf_counter()
    result: dict[str, Any] = {"model": model, "label": label}
    try:
        ai_result = provider.classify_and_group(rows)
    except (AIProcessingError, AIOutputValidationError) as exc:
        result.update(
            {
                "status": "AI_ERROR",
                "error_type": type(exc).__name__,
                "error": str(exc)[:400],
                "elapsed_seconds": round(time.perf_counter() - started, 1),
            }
        )
    except Exception as exc:  # noqa: BLE001 - diagnostics script
        result.update(
            {
                "status": "TRANSPORT_OR_UNKNOWN_ERROR",
                "error_type": type(exc).__name__,
                "error": str(exc)[:400],
                "elapsed_seconds": round(time.perf_counter() - started, 1),
            }
        )
    else:
        elapsed = time.perf_counter() - started
        result.update({"status": "OK", "elapsed_seconds": round(elapsed, 1)})
        groups = getattr(ai_result, "groups", ())
        result["groups_count"] = len(groups)
        result["groups"] = [
            {
                "source_orders": list(getattr(group, "source_orders", ()) or ()),
                "disposition": str(getattr(group, "disposition", "")),
                "standard_question": str(getattr(group, "standard_question", "")),
                "category": str(getattr(group, "category", "")),
                "reason": str(getattr(group, "reason", "")),
                "manual_confirmation_point": str(
                    getattr(group, "manual_confirmation_point", "")
                ),
            }
            for group in groups
        ]
        try:
            classification = build_classification_output(rows, ai_result)
        except AIOutputValidationError as exc:
            result["format_validation"] = f"ERROR: {exc}"
        else:
            result["format_validation"] = "OK"
            result["dispositions"] = {}
            for issue in classification.all_groups:
                key = issue.disposition.value
                result["dispositions"][key] = result["dispositions"].get(key, 0) + 1
            result["covered_orders"] = sorted(
                row.source_order
                for issue in classification.all_groups
                for row in issue.source_rows
            )
    if client is not None:
        result["usage"] = _usage_since(client, start_index)
    print(f"    status={result['status']} elapsed={result.get('elapsed_seconds')}s")
    if result.get("usage"):
        usage = result["usage"]
        print(
            "    calls={calls} input_tokens={input_tokens} output_tokens={output_tokens} "
            "total_tokens={total_tokens}".format(**{**{"calls": 0, "input_tokens": 0,
                                                     "output_tokens": 0, "total_tokens": 0},
                                                    **usage})
        )
    if result.get("error"):
        print(f"    error={result['error_type']}: {result['error']}")
    if result.get("format_validation"):
        print(f"    format_validation={result['format_validation']}")
    if result.get("groups_count") is not None:
        print(f"    groups={result['groups_count']} dispositions={result.get('dispositions')}")
        for index, group in enumerate(result.get("groups") or [], start=1):
            print(
                "      group[{index}] orders={orders} disposition={disposition} "
                "standard_question={sq!r} reason={reason!r}".format(
                    index=index,
                    orders=group["source_orders"],
                    disposition=group["disposition"],
                    sq=group["standard_question"][:40],
                    reason=group["reason"][:60],
                )
            )
    return result


def _partition(result: Mapping[str, Any]) -> set[frozenset[int]]:
    return {
        frozenset(int(order) for order in group.get("source_orders") or ())
        for group in result.get("groups") or ()
    }


def _quality_compare(baseline: Mapping[str, Any], candidate: Mapping[str, Any]) -> None:
    print("=== 质量对照 ===")
    if baseline.get("status") != "OK" or candidate.get("status") != "OK":
        print("至少一侧未成功，无法对照；请先看上面的错误。")
        return
    base_partition = _partition(baseline)
    cand_partition = _partition(candidate)
    print(f"分组是否完全一致={base_partition == cand_partition}")
    if base_partition != cand_partition:
        only_base = sorted(sorted(item) for item in base_partition - cand_partition)
        only_cand = sorted(sorted(item) for item in cand_partition - base_partition)
        print(f"  仅旧模型有的分组={only_base}")
        print(f"  仅新模型有的分组={only_cand}")
    base_dispositions = baseline.get("dispositions") or {}
    cand_dispositions = candidate.get("dispositions") or {}
    print(f"处置分布 旧={base_dispositions} 新={cand_dispositions}")
    print(
        "覆盖一致="
        f"{baseline.get('covered_orders') == candidate.get('covered_orders')} "
        f"旧={baseline.get('covered_orders')} 新={candidate.get('covered_orders')}"
    )
    base_groups = len(baseline.get("groups") or ())
    cand_groups = len(candidate.get("groups") or ())
    if cand_groups < base_groups:
        print(f"  提示：新模型归并更激进（{base_groups}→{cand_groups} 组），需人工确认是否掩盖了不同业务规则")
    if cand_groups > base_groups:
        print(f"  提示：新模型分组更碎（{base_groups}→{cand_groups} 组），需确认是否拆散了同一场景")
    slowest = max(
        float(baseline.get("elapsed_seconds") or 0.0),
        float(candidate.get("elapsed_seconds") or 0.0),
    )
    if slowest:
        speedup = float(baseline.get("elapsed_seconds") or 0.0) / max(
            1e-9, float(candidate.get("elapsed_seconds") or 0.0)
        )
        base_out = int((baseline.get("usage") or {}).get("output_tokens") or 0)
        cand_out = int((candidate.get("usage") or {}).get("output_tokens") or 0)
        print(
            "耗时比(旧/新)={speedup:.2f} 输出Token比(旧/新)={token_ratio:.2f}".format(
                speedup=speedup,
                token_ratio=(base_out / cand_out) if cand_out else float("inf"),
            )
        )


def run_compare(settings, args) -> int:
    rows = _load_rows(args)
    print(f"input_rows={len(rows)}")
    for row in rows:
        print(f"  - order={row.source_order} question={row.question[:40]}")
    baseline_provider, label = get_ai_provider()
    print(f"baseline_label={label}")
    baseline = _run_one(baseline_provider, rows, "baseline")
    exit_code = 0
    for candidate_model in args.candidate:
        try:
            candidate_settings = dataclasses.replace(settings, model=candidate_model)
        except TypeError as exc:
            print(f"[ERROR] 无法复制设置：{exc}")
            return 2
        try:
            provider = OpenAIUnknownIssueAIProvider(candidate_settings)
        except TypeError:
            provider = OpenAIUnknownIssueAIProvider(
                candidate_settings, client=OpenAICompatibleChatClient(candidate_settings)
            )
        candidate = _run_one(provider, rows, f"candidate:{candidate_model}")
        _quality_compare(baseline, candidate)
        if candidate.get("status") != "OK":
            exit_code = max(exit_code, 4)
    if not args.candidate:
        print("未提供 --candidate，仅完成基线调用；请先 --mode list 查看可用模型。")
    return exit_code


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="清洗归并模型清单与 A/B 对照")
    parser.add_argument("--mode", choices=("list", "compare"), default="list")
    parser.add_argument("--candidate", action="append", default=[], help="候选模型，可重复")
    parser.add_argument("--rows", type=int, default=8)
    parser.add_argument("--cycle", default="")
    parser.add_argument("--excel", default="")
    args = parser.parse_args(list(argv) if argv is not None else None)

    provider, label = get_ai_provider()
    settings = getattr(provider, "settings", None)
    if settings is None:
        print("[ERROR] 无法取得 AI 设置。")
        return 2
    print(f"baseline_model={getattr(settings, 'model', None)} endpoint={getattr(settings, 'endpoint', None)}")
    if args.mode == "list":
        return run_list(settings)
    return run_compare(settings, args)


if __name__ == "__main__":
    raise SystemExit(main())
