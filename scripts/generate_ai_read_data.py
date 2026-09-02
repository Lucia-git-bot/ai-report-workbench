"""从四份真实输入生成 AI读取数据表 与对账结果。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.services.ai_read_data_builder import (  # noqa: E402
    AIReadDataBuildError,
    build_ai_read_data,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="从通话详单、极联云+AI、AI统计详情和上期工作簿生成AI读取数据表"
    )
    parser.add_argument("--call-detail", required=True, help="本期通话详单.xlsx")
    parser.add_argument("--service-ai", required=True, help="本期极联云+AI数据.xlsx")
    parser.add_argument("--ai-statistics", required=True, help="本期AI统计详情.xlsx")
    parser.add_argument("--previous", required=True, help="上期AI读取数据表.xlsx")
    parser.add_argument("--output", required=True, help="自动生成Excel输出路径")
    parser.add_argument(
        "--validation-output",
        help="对账JSON输出路径；默认与Excel同目录的validation-results.json",
    )
    parser.add_argument(
        "--reference",
        help="可选人工验收标准Excel；传入后执行逐项历史对账",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        result = build_ai_read_data(
            call_detail_excel=Path(args.call_detail),
            service_ai_excel=Path(args.service_ai),
            ai_statistics_excel=Path(args.ai_statistics),
            previous_ai_read_excel=Path(args.previous),
            output_path=Path(args.output),
            validation_output=(Path(args.validation_output) if args.validation_output else None),
            reference_excel=(Path(args.reference) if args.reference else None),
        )
    except AIReadDataBuildError as exc:
        print(f"Generation failed: {exc}", file=sys.stderr)
        return 1

    start, end = result.report_period
    totals = result.metrics["totals"]
    summary = result.validation["summary"]
    print(f"Excel: {result.output_path}")
    print(f"Validation: {result.validation_path}")
    print(f"Period: {start.isoformat()} to {end.isoformat()}")
    print(
        "Summary: "
        f"inbound={totals['totalInbound']}, "
        f"ai_sessions={totals['aiSessions']}, "
        f"ai_resolved={totals['aiResolved']}"
    )
    print(
        f"Validation: {result.validation['status']} "
        f"({summary['passed']}/{summary['totalChecks']} passed)"
    )
    return 0 if result.validation["status"] == "passed" else 2


if __name__ == "__main__":
    raise SystemExit(main())

