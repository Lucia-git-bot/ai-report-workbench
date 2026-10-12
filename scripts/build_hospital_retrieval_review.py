"""Build the Stage-2A human review dataset for Tongren local retrieval.

Reads the stored historical cycles (read-only) and writes:

* ``annotation.xlsx`` – the workbook a human fills in (manual columns blank),
* ``snapshots.json``  – knowledge-base snapshots + FAQ id mapping (traceability),
* ``build-summary.json`` – what was included and how it was sampled.

No AI provider is called and nothing under ``data/`` is modified.

Usage::

    .venv\\Scripts\\python.exe scripts\\build_hospital_retrieval_review.py
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from collections import Counter
from pathlib import Path
from typing import Iterable

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.services.hospital_retrieval_review import (  # noqa: E402
    DEFAULT_EXTRA_PER_CATEGORY,
    DEFAULT_MATCHED_TOTAL,
    DEFAULT_RANK_SIZES,
    INCLUSION_MATCHED,
    build_plan,
    count_manual_annotations,
    overwrite_guard,
    utc_now,
    write_review_workbook,
    write_snapshot_manifest,
)

DEFAULT_ROOT = PROJECT_ROOT / "data" / "report_cycles"
DEFAULT_CLIENT_DIR = "同仁医院-9efac606c4"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "work" / "local-retrieval-recall"


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build Tongren Stage-2A review dataset")
    parser.add_argument("--root", default=str(DEFAULT_ROOT))
    parser.add_argument("--client-dir", default=DEFAULT_CLIENT_DIR)
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR))
    parser.add_argument(
        "--ranks",
        default=",".join(str(size) for size in DEFAULT_RANK_SIZES),
        help="逗号分隔的候选规模，默认 16,30,50",
    )
    parser.add_argument(
        "--matched-total",
        type=int,
        default=DEFAULT_MATCHED_TOTAL,
        help="从进入匹配环节的问题中抽取的代表样本条数，默认 40",
    )
    parser.add_argument(
        "--extra-per-category",
        type=int,
        default=DEFAULT_EXTRA_PER_CATEGORY,
        help="每类补样条数（需人工确认/低价值问题/直接删除），默认各 6 条",
    )
    parser.add_argument(
        "--force-overwrite",
        action="store_true",
        help="已存在人工标注时仍重新生成（会先备份原文件）；默认拒绝覆盖",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    workbook_path = output_dir / "annotation.xlsx"
    allowed, overwrite_message = overwrite_guard(
        workbook_path, force=args.force_overwrite
    )
    print(f"[覆盖检查] {overwrite_message}")
    if not allowed:
        return 2
    backup_path: Path | None = None
    if workbook_path.is_file() and count_manual_annotations(workbook_path) > 0:
        stamp = utc_now().replace(":", "").replace("-", "")
        backup_path = output_dir / f"annotation.backup-{stamp}.xlsx"
        shutil.copy2(workbook_path, backup_path)
        print(f"[备份] 人工标注已备份到 {backup_path}")

    rank_sizes = tuple(int(value) for value in args.ranks.split(",") if value.strip())
    plan = build_plan(
        Path(args.root),
        args.client_dir,
        rank_sizes=rank_sizes,
        matched_total=args.matched_total,
        extra_per_category=args.extra_per_category,
    )
    workbook_path = write_review_workbook(workbook_path, plan)
    manifest_path = write_snapshot_manifest(output_dir / "snapshots.json", plan)

    composition = Counter(issue.inclusion for issue in plan.issues)
    per_cycle = Counter(issue.period for issue in plan.issues)
    extra_by_category = Counter(
        issue.disposition
        for issue in plan.issues
        if issue.inclusion != INCLUSION_MATCHED
    )
    extra_by_category_and_cycle = Counter(
        f"{issue.disposition}@{issue.period}"
        for issue in plan.issues
        if issue.inclusion != INCLUSION_MATCHED
    )
    summary = {
        "generatedAt": utc_now(),
        "clientDir": args.client_dir,
        "rankSizes": list(rank_sizes),
        "issues": len(plan.issues),
        "matchedTotalTarget": args.matched_total,
        "extraPerCategoryTarget": args.extra_per_category,
        "matchedSelected": sum(
            1 for issue in plan.issues if issue.inclusion == INCLUSION_MATCHED
        ),
        "extraSelected": sum(
            1 for issue in plan.issues if issue.inclusion != INCLUSION_MATCHED
        ),
        "composition": dict(composition),
        "categoryDistribution": dict(extra_by_category),
        "perCycle": dict(per_cycle),
        "extraByCategoryAndCycle": dict(extra_by_category_and_cycle),
        "shortfallNotes": list(plan.selection_notes),
        "issueRows": [
            {
                "period": issue.period,
                "snapshotId": issue.snapshot_id,
                "issueId": issue.issue_id,
                "inclusion": issue.inclusion,
                "selectionNote": issue.selection_note,
                "disposition": issue.disposition,
                "oldAiStatus": issue.old_ai_status,
            }
            for issue in plan.issues
        ],
        "snapshots": [
            {
                "snapshotId": snapshot.snapshot_id,
                "period": snapshot.period,
                "knowledgeItemCount": len(snapshot.items),
                "cycleStatus": snapshot.cycle_status,
                "confirmedAt": snapshot.confirmed_at,
            }
            for snapshot in plan.snapshots
        ],
        "workbook": str(workbook_path),
        "manifest": str(manifest_path),
        "overwriteDecision": overwrite_message,
        "annotationBackup": str(backup_path) if backup_path else None,
        "extraSelectionRule": (
            "匹配环节样本：全周期按匹配问题数分层（最大余数法），周期内优先覆盖旧AI部分匹配问题，"
            f"其余按询问量降序，共 {args.matched_total} 条；"
            "补样：三类平均分配（需人工确认/低价值问题/直接删除），"
            f"每类 {args.extra_per_category} 条，先按“每周期每类1条”，不足时从其他周期同类补充"
        ),
    }
    (output_dir / "build-summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(f"annotations={len(plan.issues)} snapshots={len(plan.snapshots)}")
    print(f"  matched={summary['matchedSelected']} extra={summary['extraSelected']}")
    print(f"  补样类别分布={summary['categoryDistribution']}")
    print(f"  各周期样本数={summary['perCycle']}")
    for note in summary["shortfallNotes"]:
        print(f"  [提示] {note}")
    for item in summary["snapshots"]:
        print(
            "  {snapshotId} kb={knowledgeItemCount} status={cycleStatus}".format(**item)
        )
    print(f"workbook: {workbook_path}")
    print(f"manifest: {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
