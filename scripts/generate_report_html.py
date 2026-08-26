"""Generate a fixed-template weekly report from report-data.json."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.services.report_html_generator import (  # noqa: E402
    DEFAULT_TEMPLATE_PATH,
    ReportHtmlGenerationError,
    generate_report_html,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Inject report-data.json into the locked weekly-report HTML template."
    )
    parser.add_argument("--report-data", required=True, help="report-data.json input path")
    parser.add_argument(
        "--template",
        default=str(DEFAULT_TEMPLATE_PATH),
        help=f"locked HTML template path (default: {DEFAULT_TEMPLATE_PATH})",
    )
    parser.add_argument("--output", required=True, help="generated HTML output path")
    parser.add_argument(
        "--validation-output",
        help="optional path for the JSON validation report",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        result = generate_report_html(
            report_data_path=Path(args.report_data),
            template_path=Path(args.template),
            output_path=Path(args.output),
        )
        if args.validation_output:
            validation_path = Path(args.validation_output)
            validation_path.parent.mkdir(parents=True, exist_ok=True)
            validation_path.write_text(
                json.dumps(
                    {
                        "status": "passed",
                        "templateSha256": result.template_sha256,
                        "outputSha256": result.output_sha256,
                        "checks": result.checks_as_dicts(),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
    except ReportHtmlGenerationError as exc:
        print(f"Generation failed: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"Generation failed: validation output cannot be written: {exc}", file=sys.stderr)
        return 1

    print(f"Output: {result.output_path}")
    print(f"Validation checks: {len(result.checks)} passed")
    print(f"Template SHA-256: {result.template_sha256}")
    print(f"Output SHA-256: {result.output_sha256}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
