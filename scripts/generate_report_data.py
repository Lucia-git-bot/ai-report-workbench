"""从三份Excel生成并校验周报中间层 report-data.json。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.services.report_data_builder import (  # noqa: E402
    ReportDataBuildError,
    write_report_data,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="从Excel生成周报report-data.json")
    parser.add_argument("--call-ai", required=True, help="AI读取数据表.xlsx路径")
    parser.add_argument("--hot-intent", required=True, help="本期热门意图.xlsx路径")
    parser.add_argument("--knowledge-base", required=True, help="AI知识库全集.xlsx路径")
    parser.add_argument("--output", required=True, help="report-data.json输出路径")
    parser.add_argument(
        "--new-question",
        action="append",
        default=[],
        help="本期新增问题，可重复传入；每次一条",
    )
    parser.add_argument(
        "--new-questions-file",
        help="可选UTF-8文本文件，每行一条本期新增问题",
    )
    parser.add_argument(
        "--validation-output",
        help="可选：将通过的校验清单另存为JSON",
    )
    return parser


def _load_new_questions(args: argparse.Namespace) -> list[str]:
    questions = list(args.new_question)
    if args.new_questions_file:
        path = Path(args.new_questions_file)
        try:
            questions.extend(path.read_text(encoding="utf-8-sig").splitlines())
        except (OSError, UnicodeError) as exc:
            raise ReportDataBuildError(f"本期新增问题文件无法读取：{path}。") from exc
    return questions


def main() -> int:
    args = build_parser().parse_args()
    try:
        result = write_report_data(
            call_ai_excel=Path(args.call_ai),
            hot_intent_excel=Path(args.hot_intent),
            knowledge_base_excel=Path(args.knowledge_base),
            output_path=Path(args.output),
            new_questions=_load_new_questions(args),
        )
        if args.validation_output:
            validation_path = Path(args.validation_output)
            validation_path.parent.mkdir(parents=True, exist_ok=True)
            validation_path.write_text(
                json.dumps(result.checks_as_dicts(), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
    except ReportDataBuildError as exc:
        print(f"Build failed: {exc}", file=sys.stderr)
        return 1
    except (OSError, UnicodeError) as exc:
        print(f"Build failed: validation output cannot be written: {exc}", file=sys.stderr)
        return 1

    data = result.data
    print(f"Output: {Path(args.output).resolve()}")
    print(
        "Period: "
        f"{data['basicInfo']['reportPeriod']['startDate']} to "
        f"{data['basicInfo']['reportPeriod']['endDate']}"
    )
    print(f"Validation checks: {len(result.checks)} passed")
    print(
        "Summary: "
        f"inbound={data['callOverview']['summary']['totalInboundCalls']}, "
        f"ai_sessions={data['aiAutoResolution']['aiSessions']}, "
        f"intent_hits={data['hotIntents']['totalHitCount']}, "
        f"knowledge_entries={data['knowledgeBase']['totalEntries']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
