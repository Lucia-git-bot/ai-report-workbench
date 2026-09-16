from __future__ import annotations

import logging
import os
import shutil
import tempfile
import time
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Mapping
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.services.unknown_issue_processor import (
    MatchClassification,
    UnknownIssueAnalysis,
    UnknownIssueProcessingError,
    analyze_unknown_issues,
)
from app.services.excel_compat import (
    UNSUPPORTED_EXCEL_MESSAGE,
    excel_suffix,
    is_supported_excel,
)
from app.services.unknown_issue_ai_provider import (
    AIProviderConfigurationError,
    AIProviderNotConfiguredError,
    OpenAIUnknownIssueAIProvider,
)
from app.services.unknown_issue_demo_provider import DemoUnknownIssueAIProvider
from app.services.report_cycle_unknown_issue import (
    confirm_unknown_issue,
    load_unknown_issue,
    reopen_unknown_issue_for_edit,
    save_unknown_issue_draft,
    update_final_new_questions,
)
from app.services.report_cycle_store import (
    ReportCycleArtifactRecord,
    ReportCycleIntegrityError,
    ReportCycleNotConfirmedError,
    ReportCycleNotFoundError,
    ReportCycleStore,
    ReportCycleStoreError,
)
from scripts.generate_unknown_issue_report import (
    ReplayAIProvider,
    export_unknown_issue_excel,
    load_ai_provider,
)


router = APIRouter(prefix="/unknown-issue", tags=["unknown-issue"])
logger = logging.getLogger(__name__)
provider_logger = logging.getLogger("uvicorn.error")

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
RESULT_TTL_SECONDS = 24 * 60 * 60
MAX_RESULT_FILES = 100
OUTPUT_FILENAME = "未知问题分析结果.xlsx"
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_TEMP_DIRECTORY = tempfile.TemporaryDirectory(prefix="ai-report-unknown-issue-")
_TEMP_ROOT = Path(_TEMP_DIRECTORY.name)
_RESULT_FILES: dict[str, Path] = {}
cycle_store = ReportCycleStore()


class UploadRequestError(Exception):
    """可直接显示给用户的上传请求错误。"""


class FinalQuestionDecision(BaseModel):
    issueId: str | None = None
    sourceType: str = "ai_candidate"
    sourceId: str | None = None
    questionText: str
    retained: bool


class ReviewUnknownIssueRequest(BaseModel):
    client: str
    start_date: date
    end_date: date
    decisions: list[FinalQuestionDecision]


class ConfirmUnknownIssueRequest(BaseModel):
    client: str
    start_date: date
    end_date: date


def _remove_result(analysis_id: str, output_path: Path) -> None:
    _RESULT_FILES.pop(analysis_id, None)
    shutil.rmtree(output_path.parent, ignore_errors=True)


def _cleanup_results() -> None:
    cutoff = time.time() - RESULT_TTL_SECONDS
    existing: list[tuple[str, Path, float]] = []
    for analysis_id, output_path in list(_RESULT_FILES.items()):
        try:
            modified_at = output_path.stat().st_mtime
        except OSError:
            _remove_result(analysis_id, output_path)
            continue
        if modified_at < cutoff:
            _remove_result(analysis_id, output_path)
        else:
            existing.append((analysis_id, output_path, modified_at))

    for analysis_id, output_path, _ in sorted(existing, key=lambda item: item[2])[:-MAX_RESULT_FILES]:
        _remove_result(analysis_id, output_path)


def _request_error(code: str, message: str, status_code: int = 400) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message},
    )


def _validate_upload(upload: UploadFile | None, label: str) -> UploadFile:
    if upload is None or not upload.filename:
        raise UploadRequestError(f"请上传{label}Excel。")
    if not is_supported_excel(upload.filename):
        raise UploadRequestError(f"{label}文件格式不正确，{UNSUPPORTED_EXCEL_MESSAGE}")
    return upload


async def _save_upload(upload: UploadFile, destination: Path, label: str) -> None:
    total_size = 0
    try:
        with destination.open("wb") as output:
            while chunk := await upload.read(1024 * 1024):
                total_size += len(chunk)
                if total_size > MAX_UPLOAD_BYTES:
                    raise UploadRequestError(f"{label}Excel不能超过50 MB。")
                output.write(chunk)
    except UploadRequestError:
        raise
    except OSError as exc:
        raise UploadRequestError(f"{label}Excel上传失败，请重新选择文件后再试。") from exc


def get_ai_provider():
    """按“显式Provider > 真实AI > Demo”加载语义分析Provider。

    ``UNKNOWN_ISSUE_AI_MODE=demo`` 可在已经配置真实AI的机器上显式进入
    本地测试模式。未指定该开关时，只要存在有效API配置，就不会被遗留的
    回放文件环境变量覆盖。
    """

    provider_spec = os.environ.get("UNKNOWN_ISSUE_AI_PROVIDER", "").strip()
    replay_path = os.environ.get("UNKNOWN_ISSUE_AI_REPLAY", "").strip()
    provider_mode = os.environ.get("UNKNOWN_ISSUE_AI_MODE", "auto").strip().casefold()
    if provider_mode not in {"auto", "demo"}:
        raise AIProviderConfigurationError(
            "UNKNOWN_ISSUE_AI_MODE仅支持auto或demo。"
        )
    if provider_spec:
        return load_ai_provider(provider_spec), provider_spec
    if provider_mode != "demo":
        try:
            provider = OpenAIUnknownIssueAIProvider.from_environment()
            return provider, provider.settings.provider_label
        except AIProviderNotConfiguredError:
            pass
    if replay_path:
        path = Path(replay_path)
        return ReplayAIProvider.from_path(path), f"replay:{path.name}"
    provider = DemoUnknownIssueAIProvider()
    return provider, provider.provider_label


def _provider_runtime_label(provider: object, provider_label: str) -> str:
    if isinstance(provider, OpenAIUnknownIssueAIProvider):
        return f"LiteLLM Responses provider (model={provider.settings.model})"
    if isinstance(provider, DemoUnknownIssueAIProvider) or provider_label.startswith(
        ("demo-", "replay:")
    ):
        return f"demo provider ({provider_label})"
    return provider_label


def _number_for_json(value: Decimal) -> int | float:
    integral = value.to_integral_value()
    return int(integral) if value == integral else float(value)


def _original_questions(issue) -> list[str]:
    return list(issue.original_questions)


def _knowledge_question(candidate) -> str:
    if candidate is None or candidate.knowledge_item is None:
        return ""
    return candidate.knowledge_item.question


def _cycle_binding(record: ReportCycleArtifactRecord) -> dict[str, object]:
    period = record.data["reportPeriod"]
    final_questions = record.data["unknownIssues"].get("finalNewQuestions")
    return {
        "client": record.data["client"],
        "start_date": period["startDate"],
        "end_date": period["endDate"],
        "display_text": period["displayText"],
        "status": record.status,
        "confirmed_at": record.metadata["confirmedAt"],
        "final_new_question_count": (
            len(final_questions) if isinstance(final_questions, list) else None
        ),
    }


def _analysis_response(
    analysis_id: str,
    analysis: UnknownIssueAnalysis,
    *,
    cycle_result: ReportCycleArtifactRecord | None = None,
) -> dict[str, object]:
    new_faq_candidates = []
    for item in analysis.final_new_faq_candidates:
        match = item.match
        primary = match.primary_candidate
        new_faq_candidates.append(
            {
                "issue_id": match.issue.issue_id,
                "standard_question": match.issue.standard_question,
                "category": match.issue.category,
                "original_questions": _original_questions(match.issue),
                "inquiry_count": _number_for_json(match.issue.merged_inquiry_count),
                "recommendation": "建议新增FAQ",
                "reason": item.review.reason,
            }
        )

    covered_faqs = []
    for match in analysis.knowledge_matches:
        if match.classification is not MatchClassification.MATCHED:
            continue
        primary = match.primary_candidate
        covered_faqs.append(
            {
                "standard_question": match.issue.standard_question,
                "matched_knowledge_question": _knowledge_question(primary),
                "match_rate": primary.match_rate,
                "reason": primary.reason,
                "recommendation": match.recommended_action,
            }
        )

    manual_review = []
    for item in analysis.manual_review:
        manual_review.append(
            {
                "issue_id": item.issue.issue_id,
                "original_questions": _original_questions(item.issue),
                "standard_question": item.issue.standard_question,
                "uncertain_reason": item.uncertain_reason,
                "confirmation_point": item.confirmation_point,
                "possible_match": _knowledge_question(item.possible_match),
                "match_rate": item.match_rate,
                "source": item.source,
            }
        )

    response: dict[str, object] = {
        "status": "completed",
        "message": "分析完成",
        "analysis_id": analysis_id,
        "download_url": f"/api/v1/unknown-issue/download/{analysis_id}",
        "file_name": OUTPUT_FILENAME,
        "summary": {
            "new_faq_count": len(new_faq_candidates),
            "covered_count": len(covered_faqs),
            "manual_review_count": len(manual_review),
            "high_frequency_count": len(analysis.classification.high_frequency_issues),
        },
        "new_faq_candidates": new_faq_candidates,
        "covered_faqs": covered_faqs,
        "manual_review": manual_review,
    }
    if cycle_result is not None:
        response["cycle_binding"] = _cycle_binding(cycle_result)
        response["candidate_reviews"] = cycle_result.data["unknownIssues"].get(
            "candidateReviews"
        )
        response["final_new_questions"] = cycle_result.data["unknownIssues"].get(
            "finalNewQuestions"
        )
    return response


def _stored_analysis_response(record: ReportCycleArtifactRecord) -> dict[str, object]:
    unknown = record.data["unknownIssues"]
    groups = {
        item["issueId"]: item for item in unknown["classification"]["allGroups"]
    }
    new_candidates = []
    for item in unknown["finalNewFaqCandidates"]:
        group = groups[item["issueId"]]
        new_candidates.append({
            "issue_id": item["issueId"],
            "standard_question": item["standardQuestion"],
            "category": item["category"],
            "original_questions": [row["question"] for row in group["sourceRows"]],
            "inquiry_count": group["mergedInquiryCount"],
            "recommendation": "建议新增FAQ",
            "reason": item["reason"],
        })
    covered = []
    for match in unknown["knowledgeMatches"]:
        if match["classification"] != MatchClassification.MATCHED.value:
            continue
        group = groups[match["issueId"]]
        primary = match["candidates"][0]
        knowledge_item = primary.get("knowledgeItem") or {}
        covered.append({
            "standard_question": group["standardQuestion"],
            "matched_knowledge_question": knowledge_item.get("question", ""),
            "match_rate": primary["matchRate"],
            "reason": primary["reason"],
            "recommendation": match["recommendedAction"],
        })
    manual = []
    for item in unknown["manualReview"]:
        group = groups[item["issueId"]]
        possible = item.get("possibleMatch") or {}
        knowledge_item = possible.get("knowledgeItem") or {}
        manual.append({
            "issue_id": item["issueId"],
            "original_questions": [row["question"] for row in group["sourceRows"]],
            "standard_question": group["standardQuestion"],
            "uncertain_reason": item["uncertainReason"],
            "confirmation_point": item["confirmationPoint"],
            "possible_match": knowledge_item.get("question", ""),
            "match_rate": item["matchRate"],
            "source": item["source"],
        })
    return {
        "status": record.status,
        "message": "已读取本周期未知问题结果。",
        "summary": {
            "new_faq_count": len(new_candidates),
            "covered_count": len(covered),
            "manual_review_count": len(manual),
            "high_frequency_count": len(
                unknown["classification"]["highFrequencyIssueIds"]
            ),
        },
        "new_faq_candidates": new_candidates,
        "covered_faqs": covered,
        "manual_review": manual,
        "candidate_reviews": unknown.get("candidateReviews"),
        "final_new_questions": unknown.get("finalNewQuestions"),
        "cycle_binding": _cycle_binding(record),
    }


@router.get("/report-cycles")
async def report_cycles() -> dict[str, Any]:
    try:
        cycles = []
        for cycle in cycle_store.list_cycles(require_confirmed=True):
            cleaned = cycle.cleaned_data
            period = cleaned["reportPeriod"]
            statuses = cycle_store.module_statuses(
                cleaned["client"],
                date.fromisoformat(period["startDate"]),
                date.fromisoformat(period["endDate"]),
            )
            cycles.append({
                "client": cleaned["client"],
                "start_date": period["startDate"],
                "end_date": period["endDate"],
                "display_text": period["displayText"],
                "cleaned_data_status": statuses["cleanedData"],
                "hot_intent_status": statuses["hotIntent"],
                "unknown_issue_status": statuses["unknownIssue"],
            })
        return {"cycles": cycles}
    except ReportCycleStoreError:
        logger.exception("未知问题报告周期列表读取失败")
        raise _request_error("CYCLE_LIST_FAILED", "报告周期列表读取失败，请稍后重试。", 500) from None


@router.get("/cycle/{client}/{start_date}/{end_date}")
async def cycle_result(client: str, start_date: date, end_date: date) -> dict[str, object]:
    try:
        cycle_store.load_cycle(client, start_date, end_date, require_confirmed=True)
        try:
            record = load_unknown_issue(
                client, start_date, end_date, store=cycle_store, require_confirmed=False
            )
        except ReportCycleNotFoundError:
            return {
                "status": "missing",
                "message": "该报告周期尚未分析未知问题。",
                "cycle_binding": {
                    "client": client,
                    "start_date": start_date.isoformat(),
                    "end_date": end_date.isoformat(),
                    "status": "missing",
                    "confirmed_at": None,
                    "final_new_question_count": None,
                },
            }
        return _stored_analysis_response(record)
    except ReportCycleNotConfirmedError:
        raise _request_error("CLEANED_DATA_NOT_CONFIRMED", "请先完成并确认本周期的数据清洗。", 409) from None
    except ReportCycleNotFoundError:
        raise _request_error("CYCLE_NOT_FOUND", "未找到指定的报告周期。", 404) from None
    except ReportCycleStoreError:
        logger.exception("未知问题周期结果读取失败")
        raise _request_error("CYCLE_READ_FAILED", "未知问题周期结果读取失败，请稍后重试。", 500) from None


@router.post("/review-final-questions")
async def review_final_questions(request: ReviewUnknownIssueRequest) -> dict[str, object]:
    try:
        record = update_final_new_questions(
            request.client,
            request.start_date,
            request.end_date,
            [item.model_dump() for item in request.decisions],
            store=cycle_store,
        )
        return _stored_analysis_response(record)
    except ReportCycleNotFoundError:
        raise _request_error("RESULT_NOT_FOUND", "未找到该周期的未知问题待审核结果。", 404) from None
    except ReportCycleNotConfirmedError:
        raise _request_error("CLEANED_DATA_NOT_CONFIRMED", "请先完成并确认本周期的数据清洗。", 409) from None
    except ReportCycleIntegrityError as exc:
        raise _request_error("REVIEW_INVALID", str(exc), 409) from None
    except ReportCycleStoreError:
        logger.exception("未知问题人工审核结果保存失败")
        raise _request_error("REVIEW_SAVE_FAILED", "人工审核结果保存失败，请稍后重试。", 500) from None


@router.post("/confirm")
async def confirm_cycle_result(request: ConfirmUnknownIssueRequest) -> dict[str, object]:
    try:
        record = confirm_unknown_issue(
            request.client, request.start_date, request.end_date, store=cycle_store
        )
        response = _stored_analysis_response(record)
        response["message"] = "未知问题及本期新增问题已确认。"
        return response
    except ReportCycleNotFoundError:
        raise _request_error("RESULT_NOT_FOUND", "未找到该周期的未知问题待确认结果。", 404) from None
    except ReportCycleNotConfirmedError:
        raise _request_error("CLEANED_DATA_NOT_CONFIRMED", "请先完成并确认本周期的数据清洗。", 409) from None
    except ReportCycleIntegrityError as exc:
        raise _request_error("RESULT_NOT_READY", str(exc), 409) from None
    except ReportCycleStoreError:
        logger.exception("未知问题结果确认失败")
        raise _request_error("CONFIRM_FAILED", "未知问题结果确认失败，请稍后重试。", 500) from None


@router.post("/edit-confirmed")
async def edit_confirmed_cycle_result(
    request: ConfirmUnknownIssueRequest,
) -> dict[str, object]:
    try:
        record = reopen_unknown_issue_for_edit(
            request.client, request.start_date, request.end_date, store=cycle_store
        )
        response = _stored_analysis_response(record)
        response["message"] = "未知问题结果已进入编辑状态，请修改后重新确认。"
        return response
    except ReportCycleNotFoundError:
        raise _request_error("RESULT_NOT_FOUND", "未找到该周期的未知问题结果。", 404) from None
    except ReportCycleNotConfirmedError:
        raise _request_error("CLEANED_DATA_NOT_CONFIRMED", "请先完成并确认本周期的数据清洗。", 409) from None
    except ReportCycleIntegrityError as exc:
        raise _request_error("EDIT_NOT_ALLOWED", str(exc), 409) from None
    except ReportCycleStoreError:
        logger.exception("未知问题结果进入编辑状态失败")
        raise _request_error("EDIT_FAILED", "未知问题结果暂时无法编辑，请稍后重试。", 500) from None


@router.post("/analyze")
async def analyze(
    unknown_file: Annotated[UploadFile | None, File(description="未知问题 Excel")] = None,
    knowledge_file: Annotated[UploadFile | None, File(description="AI 知识库 Excel")] = None,
    client: Annotated[str | None, Form(description="绑定的报告周期客户")] = None,
    start_date: Annotated[str | None, Form(description="报告周期开始日期")] = None,
    end_date: Annotated[str | None, Form(description="报告周期结束日期")] = None,
) -> dict[str, object]:
    started_at = time.perf_counter()
    analysis_id: str | None = None
    job_directory: Path | None = None
    completed = False
    try:
        _cleanup_results()
        unknown_upload = _validate_upload(unknown_file, "未知问题")
        knowledge_upload = _validate_upload(knowledge_file, "AI知识库")
        binding_values = (client, start_date, end_date)
        if any(value is not None for value in binding_values) and not all(
            value is not None and str(value).strip() for value in binding_values
        ):
            raise UploadRequestError("客户和报告周期必须同时提供。")
        normalized_client = str(client).strip() if client is not None else None
        parsed_start = date.fromisoformat(str(start_date)) if start_date is not None else None
        parsed_end = date.fromisoformat(str(end_date)) if end_date is not None else None
        if normalized_client is not None:
            cycle_store.load_cycle(
                normalized_client, parsed_start, parsed_end, require_confirmed=True
            )
        provider, provider_label = get_ai_provider()
        provider_logger.info(
            "AI Provider: %s",
            _provider_runtime_label(provider, provider_label),
        )

        analysis_id = uuid4().hex
        job_directory = _TEMP_ROOT / analysis_id
        job_directory.mkdir(parents=True, exist_ok=False)
        unknown_path = job_directory / f"unknown-issues{excel_suffix(unknown_upload.filename or '')}"
        knowledge_path = job_directory / f"knowledge-base{excel_suffix(knowledge_upload.filename or '')}"
        output_path = job_directory / OUTPUT_FILENAME

        await _save_upload(unknown_upload, unknown_path, "未知问题")
        await _save_upload(knowledge_upload, knowledge_path, "AI知识库")

        ai_started_at = time.perf_counter()
        analysis = await run_in_threadpool(
            analyze_unknown_issues,
            unknown_path,
            knowledge_path,
            provider,
        )
        provider_logger.info(
            "Unknown issue AI pipeline completed analysis_id=%s elapsed_seconds=%.3f",
            analysis_id,
            time.perf_counter() - ai_started_at,
        )
        await run_in_threadpool(
            export_unknown_issue_excel,
            analysis,
            output_path,
            provider_label=provider_label,
        )

        cycle_result = None
        if normalized_client is not None:
            cycle_result = await run_in_threadpool(
                save_unknown_issue_draft,
                analysis,
                client=normalized_client,
                start_date=parsed_start,
                end_date=parsed_end,
                store=cycle_store,
                unknown_source=unknown_path,
                knowledge_source=knowledge_path,
            )

        unknown_path.unlink(missing_ok=True)
        knowledge_path.unlink(missing_ok=True)
        _RESULT_FILES[analysis_id] = output_path
        completed = True
        provider_logger.info(
            "Unknown issue analysis completed analysis_id=%s elapsed_seconds=%.3f",
            analysis_id,
            time.perf_counter() - started_at,
        )
        return _analysis_response(analysis_id, analysis, cycle_result=cycle_result)
    except UploadRequestError as exc:
        raise _request_error("INVALID_INPUT", str(exc)) from None
    except AIProviderConfigurationError as exc:
        raise _request_error(
            "AI_PROVIDER_NOT_CONFIGURED",
            str(exc),
            status.HTTP_503_SERVICE_UNAVAILABLE,
        ) from None
    except UnknownIssueProcessingError as exc:
        provider_logger.warning(
            "Unknown issue analysis failed analysis_id=%s elapsed_seconds=%.3f error=%s",
            analysis_id or "not-created",
            time.perf_counter() - started_at,
            exc,
        )
        raise _request_error("PROCESSING_FAILED", str(exc)) from None
    except (ValueError, ReportCycleStoreError) as exc:
        if isinstance(exc, ReportCycleNotConfirmedError):
            raise _request_error("CLEANED_DATA_NOT_CONFIRMED", "请先完成并确认本周期的数据清洗。", 409) from None
        if isinstance(exc, ReportCycleNotFoundError):
            raise _request_error("CYCLE_NOT_FOUND", "未找到指定的报告周期，请重新选择。", 404) from None
        if isinstance(exc, ValueError):
            raise _request_error("INVALID_PERIOD", "报告周期日期格式不正确。") from None
        logger.exception("未知问题结果保存到报告周期失败")
        raise _request_error("CYCLE_SAVE_FAILED", "未知问题结果无法保存到报告周期，请稍后重试。", 500) from None
    except HTTPException:
        raise
    except Exception:
        logger.exception("未知问题分析发生未预期异常")
        raise _request_error(
            "INTERNAL_ERROR",
            "分析过程中出现异常，请检查文件后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None
    finally:
        for upload in (unknown_file, knowledge_file):
            if upload is not None:
                await upload.close()
        if job_directory is not None and not completed:
            shutil.rmtree(job_directory, ignore_errors=True)


@router.get("/download/{analysis_id}")
async def download(analysis_id: str) -> FileResponse:
    _cleanup_results()
    output_path = _RESULT_FILES.get(analysis_id)
    if output_path is None or not output_path.is_file():
        raise _request_error(
            "RESULT_NOT_FOUND",
            "未找到本次分析结果，可能服务已重启，请重新运行分析。",
            status.HTTP_404_NOT_FOUND,
        )
    return FileResponse(
        output_path,
        media_type=XLSX_MEDIA_TYPE,
        filename=OUTPUT_FILENAME,
    )
