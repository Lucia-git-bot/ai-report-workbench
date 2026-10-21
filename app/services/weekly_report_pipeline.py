"""原始周报数据到固定 HTML 周报的后端编排层。

本模块只负责串联三个已经独立验证的服务：

1. ``ai_read_data_builder``：四份原始输入 → 标准 AI读取数据表；
2. ``report_data_builder``：标准 AI读取数据表 + 热门意图 + 知识库 → report-data；
3. ``report_html_generator``：report-data → 固定模板 HTML。

这里不包含也不复制任何通话统计、AI解决率、热门意图或HTML映射规则。
现有“直接提供AI读取数据表”的旧流程保持不变。
"""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from app.services.ai_read_data_builder import (
    AIReadDataBuildError,
    DataConsistencyError as AIReadDataConsistencyError,
    WorkbookReadError as AIReadWorkbookReadError,
    WorkbookValidationError as AIReadWorkbookValidationError,
    build_ai_read_data,
)
from app.services.report_data_builder import (
    ReportDataBuildError,
    ReportDataBuildResult,
    write_report_data,
)
from app.services.excel_compat import UNSUPPORTED_EXCEL_MESSAGE, is_supported_excel
from app.services.report_html_generator import (
    DEFAULT_TEMPLATE_PATH,
    ReportHtmlGenerationError,
    ReportHtmlGenerationResult,
    generate_report_html,
)
from app.services.knowledge_base_snapshot_store import snapshot_identifier


STANDARD_AI_READ_FILENAME = "AI读取数据表_自动生成.xlsx"
AI_READ_VALIDATION_FILENAME = "validation-results.json"
REPORT_DATA_FILENAME = "report-data.json"


class WeeklyReportPipelineError(Exception):
    """可安全显示给调用方的后端编排错误。"""

    stage: str = "pipeline"

    def __init__(self, message: str):
        self.detail = message
        super().__init__(f"{self.stage}失败：{message}")


class RawDataPreprocessingError(WeeklyReportPipelineError):
    """原始文件缺失、损坏或字段结构错误。"""

    stage = "原始数据预处理"


class AIReadDataGenerationError(WeeklyReportPipelineError):
    """标准AI读取数据生成或一致性检查失败。"""

    stage = "AI读取数据生成"


class ReportDataStageError(WeeklyReportPipelineError):
    """report-data构建或写入失败。"""

    stage = "report-data构建"


class HtmlGenerationStageError(WeeklyReportPipelineError):
    """固定模板HTML生成失败。"""

    stage = "HTML生成"


@dataclass(frozen=True)
class WeeklyReportPipelineResult:
    """一次完整原始数据周报构建的结果与审计信息。"""

    output_path: Path
    report_data: Mapping[str, Any]
    ai_read_metrics: Mapping[str, Any]
    ai_read_validation: Mapping[str, Any]
    report_data_checks: tuple[Mapping[str, object], ...]
    html_checks: tuple[Mapping[str, str], ...]
    html_view_data: Mapping[str, Any]
    intermediate_files: Mapping[str, Path] | None
    intermediate_lifecycle: str


def _require_xlsx(source: str | Path | None, *, label: str, raw_input: bool) -> Path:
    error_type = RawDataPreprocessingError if raw_input else ReportDataStageError
    if source is None:
        raise error_type(f"缺少{label}。")
    path = Path(source)
    if not path.is_file():
        raise error_type(f"缺少{label}：{path}。")
    if not is_supported_excel(path):
        raise error_type(f"{label}格式不正确，{UNSUPPORTED_EXCEL_MESSAGE}")
    return path


def _is_raw_structure_error(exc: AIReadDataBuildError) -> bool:
    """区分源文件结构错误与计算/周期阶段错误，不改变底层判断规则。"""

    if isinstance(exc, AIReadWorkbookReadError):
        return True
    if not isinstance(exc, AIReadWorkbookValidationError):
        return False
    message = str(exc)
    if "跨月通话明细滚动规则" in message:
        return False
    source_markers = (
        "缺少必要字段",
        "缺少“",
        "工作表未找到必要表头",
        "未找到包含必要字段的表头",
        "无法读取",
        "没有有效通话明细",
        "不是有效日期时间",
        "不是有效等待秒数",
    )
    return any(marker in message for marker in source_markers)


def _run_pipeline(
    *,
    call_detail: Path,
    service_ai: Path,
    ai_statistics: Path,
    previous_ai_read: Path,
    hot_intent: Path,
    knowledge_base: Path,
    new_questions: Sequence[str] | str | None,
    monthly_ai_month: str | None,
    monthly_ai_resolution_rate: object | None,
    output_html: Path,
    work_directory: Path,
    preserve_intermediates: bool,
    template_path: Path,
) -> WeeklyReportPipelineResult:
    ai_read_path = work_directory / STANDARD_AI_READ_FILENAME
    ai_validation_path = work_directory / AI_READ_VALIDATION_FILENAME
    report_data_path = work_directory / REPORT_DATA_FILENAME

    try:
        ai_result = build_ai_read_data(
            call_detail_excel=call_detail,
            service_ai_excel=service_ai,
            ai_statistics_excel=ai_statistics,
            previous_ai_read_excel=previous_ai_read,
            output_path=ai_read_path,
            validation_output=ai_validation_path,
            monthly_ai_month=monthly_ai_month,
            monthly_ai_resolution_rate=monthly_ai_resolution_rate,
        )
    except AIReadDataBuildError as exc:
        if _is_raw_structure_error(exc):
            raise RawDataPreprocessingError(str(exc)) from exc
        raise AIReadDataGenerationError(str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise AIReadDataGenerationError(f"无法生成标准AI读取数据：{exc}") from exc

    try:
        report_result: ReportDataBuildResult = write_report_data(
            call_ai_excel=ai_read_path,
            hot_intent_excel=hot_intent,
            knowledge_base_excel=knowledge_base,
            output_path=report_data_path,
            new_questions=new_questions,
        )
        report_data = dict(report_result.data)
        source_files = report_data["basicInfo"]["sourceFiles"]
        source_files["knowledgeBaseSnapshotId"] = snapshot_identifier(
            report_data["basicInfo"]["clientName"],
            report_data["knowledgeBase"],
        )
        report_data_path.write_text(
            json.dumps(report_data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except ReportDataBuildError as exc:
        raise ReportDataStageError(str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise ReportDataStageError(f"report-data无法生成：{exc}") from exc

    try:
        html_result: ReportHtmlGenerationResult = generate_report_html(
            report_data_path=report_data_path,
            template_path=template_path,
            output_path=output_html,
        )
    except ReportHtmlGenerationError as exc:
        raise HtmlGenerationStageError(str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HtmlGenerationStageError(f"周报HTML无法生成：{exc}") from exc

    intermediate_files = (
        {
            "aiReadWorkbook": ai_read_path.resolve(),
            "aiReadValidation": ai_validation_path.resolve(),
            "reportData": report_data_path.resolve(),
        }
        if preserve_intermediates
        else None
    )
    lifecycle = (
        "保留在调用方指定的中间目录，由调用方负责清理。"
        if preserve_intermediates
        else "使用独立临时目录，HTML生成完成后自动清理。"
    )
    return WeeklyReportPipelineResult(
        output_path=html_result.output_path,
        report_data=report_data,
        ai_read_metrics=ai_result.metrics,
        ai_read_validation=ai_result.validation,
        report_data_checks=tuple(check.to_dict() for check in report_result.checks),
        html_checks=tuple(check.as_dict() for check in html_result.checks),
        html_view_data=html_result.template_view_data,
        intermediate_files=intermediate_files,
        intermediate_lifecycle=lifecycle,
    )


def generate_weekly_report_from_raw(
    call_detail_excel: str | Path | None,
    service_ai_excel: str | Path | None,
    ai_statistics_excel: str | Path | None,
    previous_ai_read_excel: str | Path | None,
    hot_intent_excel: str | Path | None,
    knowledge_base_excel: str | Path | None,
    output_html: str | Path,
    new_questions: Sequence[str] | str | None = None,
    *,
    intermediate_directory: str | Path | None = None,
    template_path: str | Path = DEFAULT_TEMPLATE_PATH,
    monthly_ai_month: str | None = None,
    monthly_ai_resolution_rate: object | None = None,
) -> WeeklyReportPipelineResult:
    """从四份原始AI/通话输入生成最终固定模板周报。

    ``intermediate_directory`` 为空时，中间Excel、校验JSON和report-data位于独立
    临时目录，并在生成结束（成功或失败）后自动删除。传入目录时，三份中间文件
    会保留，便于人工对账；调用方负责后续清理。
    """

    call_detail = _require_xlsx(call_detail_excel, label="本期通话详单", raw_input=True)
    service_ai = _require_xlsx(service_ai_excel, label="本期极联云+AI数据", raw_input=True)
    ai_statistics = _require_xlsx(ai_statistics_excel, label="本期AI统计详情", raw_input=True)
    previous_ai_read = _require_xlsx(
        previous_ai_read_excel, label="上期AI读取数据表", raw_input=True
    )
    hot_intent = _require_xlsx(hot_intent_excel, label="本期热门意图Excel", raw_input=False)
    knowledge_base = _require_xlsx(
        knowledge_base_excel, label="AI知识库全集Excel", raw_input=False
    )
    destination = Path(output_html)
    fixed_template = Path(template_path)

    if intermediate_directory is not None:
        workspace = Path(intermediate_directory)
        try:
            workspace.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise AIReadDataGenerationError(f"中间文件目录无法创建：{workspace}。") from exc
        return _run_pipeline(
            call_detail=call_detail,
            service_ai=service_ai,
            ai_statistics=ai_statistics,
            previous_ai_read=previous_ai_read,
            hot_intent=hot_intent,
            knowledge_base=knowledge_base,
            new_questions=new_questions,
            monthly_ai_month=monthly_ai_month,
            monthly_ai_resolution_rate=monthly_ai_resolution_rate,
            output_html=destination,
            work_directory=workspace,
            preserve_intermediates=True,
            template_path=fixed_template,
        )

    with tempfile.TemporaryDirectory(prefix="ai-report-raw-weekly-") as temp_directory:
        return _run_pipeline(
            call_detail=call_detail,
            service_ai=service_ai,
            ai_statistics=ai_statistics,
            previous_ai_read=previous_ai_read,
            hot_intent=hot_intent,
            knowledge_base=knowledge_base,
            new_questions=new_questions,
            monthly_ai_month=monthly_ai_month,
            monthly_ai_resolution_rate=monthly_ai_resolution_rate,
            output_html=destination,
            work_directory=Path(temp_directory),
            preserve_intermediates=False,
            template_path=fixed_template,
        )


__all__ = [
    "AIReadDataGenerationError",
    "HtmlGenerationStageError",
    "RawDataPreprocessingError",
    "ReportDataStageError",
    "WeeklyReportPipelineError",
    "WeeklyReportPipelineResult",
    "generate_weekly_report_from_raw",
]
