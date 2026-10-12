"""Evaluate Tongren local retrieval recall from the human filled annotation.

Every metric comes from the manual columns only.  If those columns are still
empty the script reports "待标注" and produces no recall numbers – the previous
AI result is never used as a substitute for correctness.

Usage::

    .venv\\Scripts\\python.exe scripts\\evaluate_hospital_local_retrieval_recall.py
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Iterable

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.services.hospital_retrieval_review import (  # noqa: E402
    DEFAULT_RANK_SIZES,
    evaluate,
    evaluation_markdown,
    load_snapshot_manifest,
    read_annotations,
)

DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "work" / "local-retrieval-recall"


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate Tongren retrieval recall")
    parser.add_argument(
        "--workbook", default=str(DEFAULT_OUTPUT_DIR / "annotation.xlsx")
    )
    parser.add_argument(
        "--snapshots", default=str(DEFAULT_OUTPUT_DIR / "snapshots.json")
    )
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR))
    parser.add_argument(
        "--ranks",
        default=",".join(str(size) for size in DEFAULT_RANK_SIZES),
        help="逗号分隔的候选规模，默认 16,30,50",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    workbook_path = Path(args.workbook)
    manifest_path = Path(args.snapshots)
    if not workbook_path.is_file():
        raise SystemExit(f"未找到标注文件：{workbook_path}")
    if not manifest_path.is_file():
        raise SystemExit(f"未找到快照映射：{manifest_path}")

    plan = load_snapshot_manifest(manifest_path)
    annotations, warnings = read_annotations(workbook_path)
    rank_sizes = tuple(int(value) for value in args.ranks.split(",") if value.strip())
    report = evaluate(plan, annotations, warnings=warnings, rank_sizes=rank_sizes)

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "evaluation.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (output_dir / "evaluation.md").write_text(
        evaluation_markdown(report), encoding="utf-8"
    )

    counts = report["counts"]
    print(
        "status={status} rows={rows} labeled={labeled} unlabeled={unlabeled}".format(
            status=report["status"],
            rows=counts["rows"],
            labeled=counts["labeled"],
            unlabeled=counts["unlabeled"],
        )
    )
    if report["status"] == "待标注":
        print("人工确认字段尚未填写：本轮只报告“待标注”，不产出召回率。")
    else:
        for size, stats in report["issueRecall"].items():
            recall = stats["recall"]
            text = "n/a" if recall is None else f"{recall:.2%}"
            print(
                f"Top{size}: denominator={stats['denominator']} hits={stats['hits']} recall={text}"
            )
        print(f"misses={len(report['misses'])}")
    if report["validation"]:
        print(f"validation_warnings={len(report['validation'])}")
        for item in report["validation"]:
            print(f"  - {item}")
    print(f"report: {output_dir / 'evaluation.json'}")
    print(f"markdown: {output_dir / 'evaluation.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
