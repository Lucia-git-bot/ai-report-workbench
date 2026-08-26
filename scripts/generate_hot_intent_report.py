"""从命令行生成热门意图分析Excel。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.services.hot_intent_processor import HotIntentProcessingError, process_and_export


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="生成热门意图分析Excel")
    parser.add_argument("--current", required=True, help="本期原始Excel路径")
    parser.add_argument("--previous", required=True, help="上期原始Excel路径")
    parser.add_argument("--period", required=True, help="报告周期，例如2026.8.17—2026.8.23")
    parser.add_argument("--output", required=True, help="最终Excel保存路径")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        analysis = process_and_export(
            current_path=Path(args.current),
            previous_path=Path(args.previous),
            report_period=args.period,
            output_path=Path(args.output),
        )
    except HotIntentProcessingError as exc:
        print(f"处理失败：{exc}", file=sys.stderr)
        return 1

    print(f"生成成功：{args.output}")
    print(f"本期清洗后总命中次数：{analysis.current.total_hit_count}")
    print(f"本期有效意图数：{analysis.current.intent_count}")
    print(f"上期清洗后总命中次数：{analysis.previous.total_hit_count}")
    print(f"上期有效意图数：{analysis.previous.intent_count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
