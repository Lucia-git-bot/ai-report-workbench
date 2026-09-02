"""从四份原始通话/AI输入直接生成固定HTML周报。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.services.report_html_generator import DEFAULT_TEMPLATE_PATH  # noqa: E402
from app.services.weekly_report_pipeline import (  # noqa: E402
    WeeklyReportPipelineError,
    generate_weekly_report_from_raw,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="从本期原始通话/AI数据和上期AI读取数据表直接生成HTML周报"
    )
    parser.add_argument("--call-detail", required=True, help="本期通话详单.xlsx")
    parser.add_argument("--service-ai", required=True, help="本期极联云+AI数据.xlsx")
    parser.add_argument("--ai-statistics", required=True, help="本期AI统计详情.xlsx")
    parser.add_argument("--previous", required=True, help="上期AI读取数据表.xlsx")
    parser.add_argument("--hot-intent", required=True, help="本期热门意图.xlsx")
    parser.add_argument("--knowledge-base", required=True, help="AI知识库全集.xlsx")
    parser.add_argument("--output", required=True, help="最终周报HTML输出路径")
    parser.add_argument(
        "--intermediate-dir",
        help="可选：保留标准AI读取Excel、校验JSON和report-data的目录",
    )
    parser.add_argument(
        "--template",
        default=str(DEFAULT_TEMPLATE_PATH),
        help="固定HTML模板路径",
    )
    parser.add_argument(
        "--new-question",
        action="append",
        default=[],
        help="可选本期新增问题；可重复传入",
    )
    parser.add_argument(
        "--new-questions-file",
        help="可选UTF-8文本文件，每行一条本期新增问题",
    )
    return parser


def _load_new_questions(args: argparse.Namespace) -> list[str]:
    questions = list(args.new_question)
    if args.new_questions_file:
        path = Path(args.new_questions_file)
        try:
            questions.extend(path.read_text(encoding="utf-8-sig").splitlines())
        except (OSError, UnicodeError) as exc:
            raise WeeklyReportPipelineError(f"本期新增问题文件无法读取：{path}。") from exc
    return questions


def main() -> int:
    args = build_parser().parse_args()
    try:
        result = generate_weekly_report_from_raw(
            call_detail_excel=Path(args.call_detail),
            service_ai_excel=Path(args.service_ai),
            ai_statistics_excel=Path(args.ai_statistics),
            previous_ai_read_excel=Path(args.previous),
            hot_intent_excel=Path(args.hot_intent),
            knowledge_base_excel=Path(args.knowledge_base),
            output_html=Path(args.output),
            new_questions=_load_new_questions(args),
            intermediate_directory=(
                Path(args.intermediate_dir) if args.intermediate_dir else None
            ),
            template_path=Path(args.template),
        )
    except WeeklyReportPipelineError as exc:
        print(f"Generation failed: {exc}", file=sys.stderr)
        return 1

    period = result.report_data["basicInfo"]["reportPeriod"]
    print(f"Output: {result.output_path}")
    print(f"Period: {period['startDate']} to {period['endDate']}")
    print(f"Client: {result.report_data['basicInfo']['clientName']}")
    print(f"Intermediate files: {result.intermediate_lifecycle}")
    if result.intermediate_files:
        for label, path in result.intermediate_files.items():
            print(f"  {label}: {path}")
    print(
        "Validation checks: "
        f"ai_read={result.ai_read_validation['summary']['passed']}, "
        f"report_data={len(result.report_data_checks)}, "
        f"html={len(result.html_checks)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

