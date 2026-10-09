"""FastAPI routes for the Kongtong monthly unknown-issue workflow.

This module is a thin HTTP layer over the already-validated Kongtong Stage A /
Stage B services.  It never re-implements business rules, prompts or retrieval:
it only validates the request context, calls the existing services and maps
their errors to stable business error codes.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Annotated, Any, Mapping
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.config.clients import CLIENT_CONFIGS, canonical_customer_id
from app.services.excel_compat import (
    UNSUPPORTED_EXCEL_MESSAGE,
    excel_suffix,
    is_supported_excel,
)
from app.services.kongtong_unknown_issue_ai_provider import (
    KongtongScenicSemanticAIProvider,
)
from app.services.kongtong_unknown_issue_coverage import (
    EXCEL_HEADERS as STAGE_A_EXCEL_HEADERS,
    KongtongCoverageAIOutputError,
    KongtongCoverageError,
    KongtongCoverageInputError,
    build_kongtong_stage_a_review,
    export_kongtong_stage_a_review_excel,
)
from app.services.kongtong_unknown_issue_coverage_provider import (
    KongtongCoverageAIProvider,
)
from app.services.kongtong_unknown_issue_semantic import (
    KongtongSemanticAIOutputError,
    KongtongSemanticInputError,
    KongtongSemanticProcessingError,
    analyze_kongtong_question_semantics,
)
from app.services.kongtong_unknown_issue_stage_a import (
    KongtongUnknownIssueInputError,
    KongtongUnknownIssueInputValidationError,
    prepare_kongtong_unknown_issue_stage_a,
)
from app.services.kongtong_unknown_issue_stage_b import (
    KongtongStageBAIOutputError,
    KongtongStageBError,
    KongtongStageBInputError,
    build_kongtong_unknown_issue_final,
    export_kongtong_unknown_issue_final_excel,
)
from app.services.kongtong_unknown_issue_stage_b_provider import (
    KongtongStageBAIProvider,
)
from app.services.kongtong_unknown_issue_final_excel_import import (
    KongtongFinalExcelImportError,
    build_final_result_import_template,
    parse_final_result_excel,
    write_final_result_excel,
)
from app.services.monthly_report_cycle_store import (
    MonthlyReportCycleStore,
    MonthlyUnknownIssueFinalConfirmedOverwriteError,
    MonthlyUnknownIssueStageAConfirmedOverwriteError,
    normalize_period_key,
)
from app.services.report_cycle_store import (
    ReportCycleArtifactRecord,
    ReportCycleIntegrityError,
    ReportCycleNotConfirmedError,
    ReportCycleNotFoundError,
    ReportCycleStoreError,
)
from app.services.unknown_issue_ai_provider import AIProviderConfigurationError
from app.services.unknown_issue_processor import (
    AIOutputValidationError,
    AIProcessingError,
)


router = APIRouter(prefix="/monthly-unknown-issue", tags=["monthly-unknown-issue"])
logger = logging.getLogger(__name__)
provider_logger = logging.getLogger("uvicorn.error")

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
DISPLAY_NAME = "崆峒胜境"
STAGE_A_DOWNLOAD_FILENAME = "景区未知问题知识库匹配审核.xlsx"
FINAL_IMPORT_TEMPLATE_FILENAME = "知识库未覆盖问题_导入模板.xlsx"
KNOWN_CUSTOMER_DISPLAY_NAMES = tuple(
    sorted({config.client_name for config in CLIENT_CONFIGS.values()})
)
MONTHLY_CYCLE_ROUTES = frozenset({("kongtong", "monthly")})
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
RESULT_TTL_SECONDS = 24 * 60 * 60
MAX_RESULT_FILES = 100

_TEMP_DIRECTORY = tempfile.TemporaryDirectory(prefix="ai-report-kongtong-unknown-issue-")
_TEMP_ROOT = Path(_TEMP_DIRECTORY.name)
_RESULT_FILES: dict[str, Path] = {}
monthly_unknown_issue_store = MonthlyReportCycleStore()
class UploadRequestError(Exception):
    """A safe validation error for the multipart upload request."""


class MonthlyUnknownIssueRequest(BaseModel):
    customer_id: str
    period_key: str


def get_scenic_semantic_provider() -> KongtongScenicSemanticAIProvider:
    """Load the scenic semantic provider; tests override this factory."""

    return KongtongScenicSemanticAIProvider.from_environment()


def get_scenic_coverage_provider() -> KongtongCoverageAIProvider:
    """Load the scenic coverage provider; tests override this factory."""

    return KongtongCoverageAIProvider.from_environment()


def get_scenic_stage_b_provider() -> KongtongStageBAIProvider:
    """Load the scenic Stage B provider; tests override this factory."""

    return KongtongStageBAIProvider.from_environment()


def _request_error(
    code: str, message: str, status_code: int = 400, **details: Any
) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message, **details},
    )


def _validate_context(customer_id: object, period_key: object) -> tuple[str, str]:
    canonical_id = canonical_customer_id(str(customer_id or ""))
    if (canonical_id, "monthly") not in MONTHLY_CYCLE_ROUTES:
        raise _request_error(
            "UNSUPPORTED_UNKNOWN_ISSUE_WORKFLOW",
            "崆峒月度未知问题分析仅支持崆峒胜境月报。",
            status.HTTP_400_BAD_REQUEST,
            customer_id=canonical_id,
        )
    try:
        normalized_period = normalize_period_key(period_key)
    except ReportCycleIntegrityError as exc:
        raise _request_error(
            "INVALID_PERIOD_KEY", str(exc), status.HTTP_400_BAD_REQUEST, source="period"
        ) from None
    return canonical_id, normalized_period


def _validate_upload(upload: UploadFile | None, label: str) -> UploadFile:
    if upload is None or not upload.filename:
        raise UploadRequestError(f"请上传{label}Excel。")
    if not is_supported_excel(upload.filename):
        raise UploadRequestError(f"{label}文件格式不正确，{UNSUPPORTED_EXCEL_MESSAGE}")
    return upload


async def _save_upload(upload: UploadFile, destination: Path, label: str) -> None:
    total_size = 0
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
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


def _require_confirmed_stage_a(
    customer_id: str, period_key: str
) -> ReportCycleArtifactRecord:
    try:
        return monthly_unknown_issue_store.load_unknown_issue_stage_a(
            customer_id, period_key, require_confirmed=True
        )
    except ReportCycleNotConfirmedError:
        raise _request_error(
            "STAGE_A_NOT_CONFIRMED",
            "请先确认Stage A审核结果，再生成最终未覆盖问题。",
            status.HTTP_409_CONFLICT,
        ) from None
    except ReportCycleNotFoundError:
        raise _request_error(
            "STAGE_A_NOT_FOUND",
            "该月份尚未运行Stage A分析，请先上传文件并完成分析。",
            status.HTTP_409_CONFLICT,
        ) from None
    except ReportCycleIntegrityError as exc:
        raise _request_error(
            "STAGE_A_ARTIFACT_INVALID", str(exc), status.HTTP_409_CONFLICT
        ) from None


def _ensure_stage_a_writable(customer_id: str, period_key: str) -> None:
    try:
        existing = monthly_unknown_issue_store.load_unknown_issue_stage_a(
            customer_id, period_key, require_confirmed=False
        )
    except ReportCycleNotFoundError:
        return
    except ReportCycleIntegrityError as exc:
        raise _request_error(
            "STAGE_A_ARTIFACT_INVALID", str(exc), status.HTTP_409_CONFLICT
        ) from None
    if existing.status == "confirmed":
        raise _request_error(
            "STAGE_A_ALREADY_CONFIRMED",
            "该月份Stage A结果已确认；正式分析不会覆盖已确认结果。",
            status.HTTP_409_CONFLICT,
        )


def _ensure_final_writable(customer_id: str, period_key: str) -> None:
    try:
        existing = monthly_unknown_issue_store.load_unknown_issue_final(
            customer_id, period_key, require_confirmed=False
        )
    except ReportCycleNotFoundError:
        return
    except ReportCycleIntegrityError as exc:
        raise _request_error(
            "FINAL_ARTIFACT_INVALID", str(exc), status.HTTP_409_CONFLICT
        ) from None
    if existing.status == "confirmed":
        raise _request_error(
            "FINAL_ALREADY_CONFIRMED",
            "该月份最终未覆盖问题已确认；禁止无提示覆盖。",
            status.HTTP_409_CONFLICT,
        )

def _stage_a_rows(items: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for index, item in enumerate(items if isinstance(items, list) else [], start=1):
        rows.append(
            {
                "index": index,
                "category": item.get("category", ""),
                "standard_question": item.get("standard_question", ""),
                "representative_questions": list(item.get("representative_questions") or []),
                "total_frequency": item.get("total_frequency", 0),
                "merged_question_count": item.get("merged_question_count", 0),
                "coverage_status": item.get("coverage_status", ""),
                "matched_questions": list(item.get("matched_questions") or []),
                "answer_summary": item.get("answer_summary", ""),
                "covered_part": item.get("covered_part", ""),
                "missing_part": item.get("missing_part", ""),
                "judgment_reason": item.get("judgment_reason", ""),
                "suggested_action": item.get("suggested_action", ""),
            }
        )
    return rows


def _final_rows(items: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for index, item in enumerate(items if isinstance(items, list) else [], start=1):
        rows.append(
            {
                "index": index,
                "category": item.get("category", ""),
                "natural_question": item.get("natural_question", ""),
                "current_status": "待景区补充答案",
            }
        )
    return rows


def _period_display(period_key: str) -> str:
    try:
        year, month = (int(part) for part in period_key.split("-"))
    except ValueError:
        return period_key
    return f"{year}年{month:02d}月"


def _final_excel_name(data: Mapping[str, Any]) -> str:
    period_key = str(data.get("period_key") or "")
    display_name = str(data.get("display_name") or DISPLAY_NAME)
    try:
        year, month = (int(part) for part in period_key.split("-"))
    except ValueError:
        return f"{display_name}_知识库未覆盖问题.xlsx"
    return f"{display_name}_知识库未覆盖问题_{year}年{month}月.xlsx"


def _stage_a_response(
    record: ReportCycleArtifactRecord, *, message: str
) -> dict[str, Any]:
    data = record.data
    statistics = data.get("statistics") or {}
    customer_id = str(record.metadata.get("customerId") or "")
    return {
        "status": record.status,
        "message": message,
        "period_key": data.get("period_key"),
        "display_name": DISPLAY_NAME,
        "stage_a_status": record.status,
        "confirmed_at": record.metadata.get("confirmedAt"),
        "review_columns": list(STAGE_A_EXCEL_HEADERS),
        "review_rows": _stage_a_rows(data.get("items")),
        "item_count": len(data.get("items") or []),
        "coverage_counts": dict(statistics.get("coverage_counts") or {}),
        "download_url": (
            "/api/v1/monthly-unknown-issue/stage-a/download/"
            f"{customer_id}/{data.get('period_key')}"
        ),
        "download_name": STAGE_A_DOWNLOAD_FILENAME,
    }


def _final_response(
    record: ReportCycleArtifactRecord, *, message: str
) -> dict[str, Any]:
    data = record.data
    customer_id = str(record.metadata.get("customerId") or "")
    source = str(record.metadata.get("source") or data.get("source") or "ai_analysis")
    response: dict[str, Any] = {
        "status": record.status,
        "message": message,
        "period_key": data.get("period_key"),
        "display_name": data.get("display_name") or DISPLAY_NAME,
        "final_status": record.status,
        "source": source,
        "source_label": "Excel导入" if source == "excel_import" else "AI分析",
        "confirmed_at": record.metadata.get("confirmedAt"),
        "rows": _final_rows(data.get("items")),
        "item_count": len(data.get("items") or []),
        "download_url": (
            "/api/v1/monthly-unknown-issue/final/download/"
            f"{customer_id}/{data.get('period_key')}"
        ),
        "download_name": _final_excel_name(data),
    }
    # Stage B lineage only exists for the AI channel; never fabricate it for an
    # imported workbook.
    if source != "excel_import":
        response["filtered_count"] = len(data.get("filtered_items") or [])
        response["knowledge_version_changed"] = bool(
            (data.get("source_lineage") or {}).get("knowledge_version_changed")
        )
    return response


def _load_any_unknown_issue_final(
    customer_id: str, period_key: str
) -> tuple[ReportCycleArtifactRecord | None, str | None]:
    """Load the AI or the Excel-imported final artifact for one cycle.

    Returns the most recently confirmed channel when both exist, otherwise the
    most recently updated one, and ``None`` when neither has been written.
    """

    records: list[tuple[str, ReportCycleArtifactRecord]] = []
    for source, loader in (
        ("ai_analysis", monthly_unknown_issue_store.load_unknown_issue_final),
        ("excel_import", monthly_unknown_issue_store.load_unknown_issue_final_excel),
    ):
        try:
            records.append((source, loader(customer_id, period_key, require_confirmed=False)))
        except ReportCycleNotFoundError:
            continue
    if not records:
        return None, None
    confirmed = [
        item
        for item in records
        if item[1].status == "confirmed" and item[1].metadata.get("confirmedAt")
    ]
    if confirmed:
        source, record = max(
            confirmed, key=lambda item: str(item[1].metadata.get("confirmedAt"))
        )
        return record, source
    source, record = max(
        records, key=lambda item: str(item[1].metadata.get("updatedAt") or "")
    )
    return record, source


def _next_action(stage_a_status: str, final_status: str) -> str:
    # Data cleaning is a parallel upstream module of the monthly report, not a
    # prerequisite of the unknown-issue workflow: the unknown-issue Excel already
    # carries its own calendar-month validation.
    # The final result can be completed by either channel (AI Stage B or an
    # imported workbook), so an existing final result always wins over the
    # Stage A guidance.
    if final_status == "confirmed":
        return "completed"
    if final_status == "draft":
        return "confirm_final"
    if stage_a_status == "missing":
        return "run_stage_a"
    if stage_a_status == "draft":
        return "confirm_stage_a"
    return "run_stage_b"

def _knowledge_sha(normalized_input: Mapping[str, Any]) -> str:
    files = normalized_input.get("source_files")
    if not isinstance(files, list):
        return ""
    for item in files:
        if isinstance(item, Mapping) and item.get("role") == "knowledge_base":
            digest = str(item.get("sha256") or "")
            if len(digest) == 64:
                return digest
    return ""


@router.get("/{customer_id}/{period_key}")
async def monthly_unknown_issue_status(
    customer_id: str, period_key: str
) -> dict[str, Any]:
    try:
        canonical_id, normalized_period = _validate_context(customer_id, period_key)
        # Informational only: data cleaning is a parallel upstream module of the
        # monthly report and must never gate the unknown-issue workflow.
        try:
            monthly_unknown_issue_store.load_data_cleaning(
                canonical_id, normalized_period, require_confirmed=True
            )
            cleaning_confirmed = True
        except ReportCycleStoreError:
            cleaning_confirmed = False

        try:
            stage_a_record = monthly_unknown_issue_store.load_unknown_issue_stage_a(
                canonical_id, normalized_period, require_confirmed=False
            )
        except ReportCycleNotFoundError:
            stage_a_record = None

        final_record, final_source = _load_any_unknown_issue_final(
            canonical_id, normalized_period
        )

        stage_a_status = stage_a_record.status if stage_a_record else "missing"
        final_status = final_record.status if final_record else "missing"
        response: dict[str, Any] = {
            "status": "ok",
            "customer_id": canonical_id,
            "display_name": DISPLAY_NAME,
            "report_type": "monthly",
            "period_key": normalized_period,
            "period_display": _period_display(normalized_period),
            "data_cleaning_confirmed": cleaning_confirmed,
            "stage_a_status": stage_a_status,
            "stage_a_confirmed_at": (
                stage_a_record.metadata.get("confirmedAt") if stage_a_record else None
            ),
            "stage_a_exists": stage_a_record is not None,
            "final_status": final_status,
            "final_source": final_source,
            "final_source_label": (
                "Excel导入" if final_source == "excel_import"
                else "AI分析" if final_source == "ai_analysis"
                else None
            ),
            "final_channels": {
                "ai_analysis": (
                    monthly_unknown_issue_store.cycle_directory(canonical_id, normalized_period)
                    / "unknown-issue-final.json"
                ).is_file(),
                "excel_import": (
                    monthly_unknown_issue_store.cycle_directory(canonical_id, normalized_period)
                    / "unknown-issue-final-excel.json"
                ).is_file(),
            },
            "final_confirmed_at": (
                final_record.metadata.get("confirmedAt") if final_record else None
            ),
            "final_exists": final_record is not None,
            "next_action": _next_action(stage_a_status, final_status),
        }
        if stage_a_record is not None:
            response["stage_a"] = _stage_a_response(
                stage_a_record, message="已读取该月份Stage A审核结果。"
            )
        if final_record is not None:
            response["final"] = _final_response(
                final_record, message="已读取该月份最终未覆盖问题。"
            )
        return response
    except HTTPException:
        raise
    except ReportCycleIntegrityError as exc:
        raise _request_error(
            "UNKNOWN_ISSUE_ARTIFACT_INVALID", str(exc), status.HTTP_409_CONFLICT
        ) from None
    except ReportCycleStoreError:
        logger.exception("崆峒月度未知问题状态读取失败")
        raise _request_error(
            "UNKNOWN_ISSUE_STORE_FAILED",
            "未知问题状态无法读取，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None


@router.post("/stage-a/analyze")
async def analyze_stage_a(
    customer_id: Annotated[str | None, Form(description="工作台客户ID")] = None,
    period_key: Annotated[str | None, Form(description="月报月份，YYYY-MM")] = None,
    unknown_issue_file: Annotated[
        UploadFile | None, File(description="未知问题Excel")
    ] = None,
    knowledge_base_file: Annotated[
        UploadFile | None, File(description="景区知识库Excel")
    ] = None,
) -> dict[str, Any]:
    job_directory: Path | None = None
    completed = False
    started_at = time.perf_counter()
    try:
        canonical_id, normalized_period = _validate_context(customer_id, period_key)
        _ensure_stage_a_writable(canonical_id, normalized_period)

        unknown_upload = _validate_upload(unknown_issue_file, "未知问题")
        knowledge_upload = _validate_upload(knowledge_base_file, "景区知识库")

        job_directory = _TEMP_ROOT / uuid4().hex
        job_directory.mkdir(parents=True, exist_ok=False)
        unknown_path = job_directory / f"unknown-issue{excel_suffix(unknown_upload.filename or '')}"
        knowledge_path = job_directory / f"knowledge-base{excel_suffix(knowledge_upload.filename or '')}"
        await _save_upload(unknown_upload, unknown_path, "未知问题")
        await _save_upload(knowledge_upload, knowledge_path, "景区知识库")

        normalized_input = await run_in_threadpool(
            prepare_kongtong_unknown_issue_stage_a,
            unknown_path,
            knowledge_path,
            period_key=normalized_period,
        )

        semantic_provider = get_scenic_semantic_provider()
        coverage_provider = get_scenic_coverage_provider()
        provider_logger.info(
            "崆峒未知问题Stage A provider: %s / %s",
            type(semantic_provider).__name__,
            type(coverage_provider).__name__,
        )

        semantic_result = await run_in_threadpool(
            analyze_kongtong_question_semantics, normalized_input, semantic_provider
        )
        stage_a_review = await run_in_threadpool(
            build_kongtong_stage_a_review,
            normalized_input,
            semantic_result,
            coverage_provider,
        )

        record = await run_in_threadpool(
            monthly_unknown_issue_store.save_unknown_issue_stage_a_draft,
            canonical_id,
            normalized_period,
            stage_a_review,
        )
        await run_in_threadpool(
            monthly_unknown_issue_store.save_unknown_issue_stage_a_input,
            canonical_id,
            normalized_period,
            normalized_input,
        )
        completed = True
        provider_logger.info(
            "崆峒未知问题Stage A完成 period=%s items=%s elapsed_seconds=%.3f",
            normalized_period,
            len(stage_a_review.get("items") or []),
            time.perf_counter() - started_at,
        )
        return _stage_a_response(record, message="Stage A分析完成，请审核匹配结果。")
    except UploadRequestError as exc:
        raise _request_error("INVALID_INPUT", str(exc)) from None
    except KongtongUnknownIssueInputValidationError as exc:
        raise _request_error(
            "INPUT_VALIDATION_FAILED",
            str(exc),
            status.HTTP_400_BAD_REQUEST,
            errors=[dict(item) for item in exc.errors],
        ) from None
    except KongtongUnknownIssueInputError as exc:
        raise _request_error("INPUT_VALIDATION_FAILED", str(exc)) from None
    except AIProviderConfigurationError as exc:
        raise _request_error(
            "AI_PROVIDER_NOT_CONFIGURED",
            str(exc),
            status.HTTP_503_SERVICE_UNAVAILABLE,
        ) from None
    except KongtongSemanticInputError as exc:
        raise _request_error("INPUT_VALIDATION_FAILED", str(exc)) from None
    except (AIProcessingError, AIOutputValidationError) as exc:
        raise _request_error(
            "AI_PROCESSING_FAILED", str(exc), status.HTTP_502_BAD_GATEWAY
        ) from None
    except (KongtongSemanticAIOutputError, KongtongCoverageAIOutputError) as exc:
        raise _request_error(
            "AI_PROCESSING_FAILED", str(exc), status.HTTP_502_BAD_GATEWAY
        ) from None
    except (KongtongSemanticProcessingError, KongtongCoverageError) as exc:
        raise _request_error("PROCESSING_FAILED", str(exc)) from None
    except MonthlyUnknownIssueStageAConfirmedOverwriteError:
        raise _request_error(
            "STAGE_A_ALREADY_CONFIRMED",
            "该月份Stage A结果已确认；正式分析不会覆盖已确认结果。",
            status.HTTP_409_CONFLICT,
        ) from None
    except HTTPException:
        raise
    except ReportCycleIntegrityError as exc:
        raise _request_error(
            "UNKNOWN_ISSUE_ARTIFACT_INVALID", str(exc), status.HTTP_409_CONFLICT
        ) from None
    except ReportCycleStoreError:
        logger.exception("崆峒未知问题Stage A结果保存失败")
        raise _request_error(
            "UNKNOWN_ISSUE_STORE_FAILED",
            "Stage A结果无法保存，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None
    except Exception:
        logger.exception("崆峒未知问题Stage A分析发生未预期异常")
        raise _request_error(
            "INTERNAL_ERROR",
            "Stage A分析过程中出现异常，请检查文件后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None
    finally:
        for upload in (unknown_issue_file, knowledge_base_file):
            if upload is not None:
                await upload.close()
        if job_directory is not None and not completed:
            shutil.rmtree(job_directory, ignore_errors=True)

@router.post("/stage-a/confirm")
async def confirm_stage_a(request: MonthlyUnknownIssueRequest) -> dict[str, Any]:
    try:
        canonical_id, normalized_period = _validate_context(
            request.customer_id, request.period_key
        )
        record = monthly_unknown_issue_store.confirm_unknown_issue_stage_a(
            canonical_id, normalized_period
        )
        return _stage_a_response(record, message="Stage A审核结果已确认。")
    except ReportCycleNotConfirmedError:
        raise _request_error(
            "STAGE_A_NOT_DRAFT",
            "该月份Stage A结果不是待确认状态。",
            status.HTTP_409_CONFLICT,
        ) from None
    except ReportCycleNotFoundError:
        raise _request_error(
            "STAGE_A_NOT_FOUND",
            "该月份尚未运行Stage A分析，请先上传文件并完成分析。",
            status.HTTP_409_CONFLICT,
        ) from None
    except HTTPException:
        raise
    except ReportCycleIntegrityError as exc:
        raise _request_error(
            "STAGE_A_ARTIFACT_INVALID", str(exc), status.HTTP_409_CONFLICT
        ) from None
    except ReportCycleStoreError:
        logger.exception("崆峒未知问题Stage A确认失败")
        raise _request_error(
            "UNKNOWN_ISSUE_STORE_FAILED",
            "Stage A结果无法确认，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None


_STAGE_B_IN_FLIGHT: set[tuple[str, str]] = set()
_STAGE_B_IN_FLIGHT_LOCK = threading.Lock()


def _acquire_stage_b(key: tuple[str, str], request_id: str) -> None:
    """Refuse a concurrent duplicate Stage B run for the same customer/month."""

    with _STAGE_B_IN_FLIGHT_LOCK:
        if key in _STAGE_B_IN_FLIGHT:
            raise _request_error(
                "STAGE_B_ALREADY_RUNNING",
                "该客户与月份的Stage B正在运行中，请等待当前任务结束后再试。",
                status.HTTP_409_CONFLICT,
                request_id=request_id,
            )
        _STAGE_B_IN_FLIGHT.add(key)


def _release_stage_b(key: tuple[str, str]) -> None:
    with _STAGE_B_IN_FLIGHT_LOCK:
        _STAGE_B_IN_FLIGHT.discard(key)


def _stage_b_diagnostic(
    request_id: str,
    customer_id: str,
    period_key: str,
    elapsed: float,
    *,
    code: str,
    message: str,
) -> None:
    """Structured, secret-free Stage B failure record.

    The message already carries the failing group_id / field / rule produced by
    the Stage B validators; no prompt text, file content or credential is logged.
    """

    provider_logger.error(
        "崆峒未知问题Stage B失败 request_id=%s customer=%s period=%s elapsed=%.3fs code=%s reason=%s",
        request_id,
        customer_id,
        period_key,
        elapsed,
        code,
        message,
    )


@router.post("/stage-b/run")
async def run_stage_b(request: MonthlyUnknownIssueRequest) -> dict[str, Any]:
    started = time.perf_counter()
    request_id = uuid4().hex[:12]
    guard_key = (
        canonical_customer_id(str(request.customer_id or "")),
        str(request.period_key or ""),
    )
    try:
        canonical_id, normalized_period = _validate_context(
            request.customer_id, request.period_key
        )
        _acquire_stage_b(guard_key, request_id)
        stage_a_record = _require_confirmed_stage_a(canonical_id, normalized_period)
        _ensure_final_writable(canonical_id, normalized_period)

        try:
            normalized_input = monthly_unknown_issue_store.load_unknown_issue_stage_a_input(
                canonical_id, normalized_period
            )
        except ReportCycleNotFoundError:
            raise _request_error(
                "STAGE_A_INPUT_MISSING",
                "未找到该月份Stage A的原始输入，请重新运行Stage A分析。",
                status.HTTP_409_CONFLICT,
            ) from None

        knowledge_base = normalized_input.get("knowledge_base")
        if not isinstance(knowledge_base, list) or not knowledge_base:
            raise _request_error(
                "STAGE_A_INPUT_MISSING",
                "该月份Stage A原始输入缺少景区知识库，请重新运行Stage A分析。",
                status.HTTP_409_CONFLICT,
            )

        lineage = stage_a_record.data.get("source_lineage") or {}
        expected_kb_sha = str(lineage.get("knowledge_base_sha256") or "")
        actual_kb_sha = _knowledge_sha(normalized_input)
        if expected_kb_sha and expected_kb_sha != actual_kb_sha:
            raise _request_error(
                "STAGE_A_INPUT_MISMATCH",
                "Stage A原始输入与已确认结果的知识库版本不一致，请重新运行Stage A分析。",
                status.HTTP_409_CONFLICT,
            )

        provider = get_scenic_stage_b_provider()
        provider_logger.info(
            "崆峒未知问题Stage B开始 request_id=%s customer=%s period=%s provider=%s stage_a_items=%s",
            request_id,
            canonical_id,
            normalized_period,
            type(provider).__name__,
            len(stage_a_record.data.get("items") or []),
        )
        final_result = await run_in_threadpool(
            build_kongtong_unknown_issue_final,
            stage_a_record.data,
            knowledge_base,
            provider,
            display_name=DISPLAY_NAME,
            stage_a_status=stage_a_record.status,
            stage_a_result_sha256=str(stage_a_record.metadata.get("resultSha256") or ""),
            stage_b_knowledge_sha256=actual_kb_sha,
        )
        record = await run_in_threadpool(
            monthly_unknown_issue_store.save_unknown_issue_final_draft,
            canonical_id,
            normalized_period,
            final_result,
        )
        response = _final_response(record, message="最终知识库未覆盖问题已生成，请确认。")
        elapsed = time.perf_counter() - started
        response["request_id"] = request_id
        response["elapsed_seconds"] = round(elapsed, 3)
        provider_logger.info(
            "崆峒未知问题Stage B完成 request_id=%s customer=%s period=%s final_items=%s elapsed=%.3fs",
            request_id,
            canonical_id,
            normalized_period,
            len(final_result.get("items") or []),
            elapsed,
        )
        return response
    except AIProviderConfigurationError as exc:
        _stage_b_diagnostic(
            request_id, guard_key[0], guard_key[1], time.perf_counter() - started,
            code="AI_PROVIDER_NOT_CONFIGURED", message=str(exc),
        )
        raise _request_error(
            "AI_PROVIDER_NOT_CONFIGURED",
            str(exc),
            status.HTTP_503_SERVICE_UNAVAILABLE,
        ) from None
    except (AIProcessingError, AIOutputValidationError) as exc:
        _stage_b_diagnostic(
            request_id, guard_key[0], guard_key[1], time.perf_counter() - started,
            code="AI_PROCESSING_FAILED", message=str(exc),
        )
        raise _request_error(
            "AI_PROCESSING_FAILED",
            str(exc),
            status.HTTP_502_BAD_GATEWAY,
            request_id=request_id,
        ) from None
    except (KongtongStageBInputError, KongtongStageBAIOutputError) as exc:
        # The Stage B validators name the exact failing group_id / field / rule.
        _stage_b_diagnostic(
            request_id, guard_key[0], guard_key[1], time.perf_counter() - started,
            code="PROCESSING_FAILED", message=str(exc),
        )
        raise _request_error("PROCESSING_FAILED", str(exc), request_id=request_id) from None
    except KongtongStageBError as exc:
        _stage_b_diagnostic(
            request_id, guard_key[0], guard_key[1], time.perf_counter() - started,
            code="PROCESSING_FAILED", message=str(exc),
        )
        raise _request_error("PROCESSING_FAILED", str(exc), request_id=request_id) from None
    except MonthlyUnknownIssueFinalConfirmedOverwriteError:
        raise _request_error(
            "FINAL_ALREADY_CONFIRMED",
            "该月份最终未覆盖问题已确认；禁止无提示覆盖。",
            status.HTTP_409_CONFLICT,
        ) from None
    except HTTPException:
        raise
    except ReportCycleIntegrityError as exc:
        raise _request_error(
            "UNKNOWN_ISSUE_ARTIFACT_INVALID", str(exc), status.HTTP_409_CONFLICT
        ) from None
    except ReportCycleStoreError:
        logger.exception("崆峒未知问题Stage B结果保存失败")
        raise _request_error(
            "UNKNOWN_ISSUE_STORE_FAILED",
            "最终结果无法保存，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None
    except Exception as exc:
        _stage_b_diagnostic(
            request_id, guard_key[0], guard_key[1], time.perf_counter() - started,
            code="INTERNAL_ERROR", message=f"{type(exc).__name__}: {exc}",
        )
        logger.exception(
            "崆峒未知问题Stage B运行发生未预期异常 request_id=%s customer=%s period=%s",
            request_id,
            guard_key[0],
            guard_key[1],
        )
        raise _request_error(
            "INTERNAL_ERROR",
            "生成最终未覆盖问题时出现异常，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            request_id=request_id,
        ) from None
    finally:
        # Always release the in-flight slot, including validation failures that
        # happened before the guard was acquired.
        _release_stage_b(guard_key)


@router.post("/final/confirm")
async def confirm_final(request: MonthlyUnknownIssueRequest) -> dict[str, Any]:
    try:
        canonical_id, normalized_period = _validate_context(
            request.customer_id, request.period_key
        )
        # Two mutually exclusive final channels exist.  The AI artifact keeps
        # precedence when it has been written; otherwise the imported workbook is
        # confirmed.  Neither ever overwrites the other.
        try:
            record = monthly_unknown_issue_store.confirm_unknown_issue_final(
                canonical_id, normalized_period
            )
            message = "最终未覆盖问题已确认。"
        except ReportCycleNotFoundError:
            record = monthly_unknown_issue_store.confirm_unknown_issue_final_excel(
                canonical_id, normalized_period
            )
            message = "Excel导入的最终未覆盖问题已确认。"
        return _final_response(record, message=message)
    except ReportCycleNotConfirmedError:
        raise _request_error(
            "FINAL_NOT_DRAFT",
            "该月份最终未覆盖问题不是待确认状态。",
            status.HTTP_409_CONFLICT,
        ) from None
    except ReportCycleNotFoundError:
        raise _request_error(
            "FINAL_NOT_FOUND",
            "该月份尚未生成最终未覆盖问题，请先运行Stage B。",
            status.HTTP_409_CONFLICT,
        ) from None
    except HTTPException:
        raise
    except ReportCycleIntegrityError as exc:
        raise _request_error(
            "FINAL_ARTIFACT_INVALID", str(exc), status.HTTP_409_CONFLICT
        ) from None
    except ReportCycleStoreError:
        logger.exception("崆峒未知问题final确认失败")
        raise _request_error(
            "UNKNOWN_ISSUE_STORE_FAILED",
            "最终结果无法确认，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None

@router.get("/stage-a/download/{customer_id}/{period_key}")
async def download_stage_a(customer_id: str, period_key: str) -> FileResponse:
    try:
        canonical_id, normalized_period = _validate_context(customer_id, period_key)
        record = monthly_unknown_issue_store.load_unknown_issue_stage_a(
            canonical_id, normalized_period, require_confirmed=False
        )
        _cleanup_results()
        job_directory = _TEMP_ROOT / uuid4().hex
        job_directory.mkdir(parents=True, exist_ok=False)
        output_path = await run_in_threadpool(
            export_kongtong_stage_a_review_excel,
            record.data,
            job_directory / STAGE_A_DOWNLOAD_FILENAME,
        )
        _RESULT_FILES[str(job_directory.name)] = output_path
        return FileResponse(
            output_path,
            media_type=XLSX_MEDIA_TYPE,
            filename=STAGE_A_DOWNLOAD_FILENAME,
        )
    except ReportCycleNotFoundError:
        raise _request_error(
            "STAGE_A_NOT_FOUND",
            "该月份尚未运行Stage A分析，无法下载审核Excel。",
            status.HTTP_404_NOT_FOUND,
        ) from None
    except HTTPException:
        raise
    except KongtongCoverageError as exc:
        raise _request_error("EXPORT_FAILED", str(exc)) from None
    except ReportCycleIntegrityError as exc:
        raise _request_error(
            "STAGE_A_ARTIFACT_INVALID", str(exc), status.HTTP_409_CONFLICT
        ) from None
    except ReportCycleStoreError:
        logger.exception("崆峒未知问题Stage A审核Excel生成失败")
        raise _request_error(
            "EXPORT_FAILED",
            "审核Excel生成失败，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None


@router.get("/final/download/{customer_id}/{period_key}")
async def download_final(customer_id: str, period_key: str) -> FileResponse:
    try:
        canonical_id, normalized_period = _validate_context(customer_id, period_key)
        record, source = _load_any_unknown_issue_final(canonical_id, normalized_period)
        if record is None:
            raise ReportCycleNotFoundError("未找到未知问题最终结果。")
        _cleanup_results()
        job_directory = _TEMP_ROOT / uuid4().hex
        job_directory.mkdir(parents=True, exist_ok=False)
        if source == "excel_import":
            output_path = await run_in_threadpool(
                write_final_result_excel,
                record.data,
                job_directory / _final_excel_name(record.data),
            )
        else:
            output_path = await run_in_threadpool(
                export_kongtong_unknown_issue_final_excel, record.data, job_directory
            )
        _RESULT_FILES[str(job_directory.name)] = output_path
        return FileResponse(
            output_path,
            media_type=XLSX_MEDIA_TYPE,
            filename=output_path.name,
        )
    except ReportCycleNotFoundError:
        raise _request_error(
            "FINAL_NOT_FOUND",
            "该月份尚未生成最终未覆盖问题，无法下载Excel。",
            status.HTTP_404_NOT_FOUND,
        ) from None
    except HTTPException:
        raise
    except KongtongStageBError as exc:
        raise _request_error("EXPORT_FAILED", str(exc)) from None
    except ReportCycleIntegrityError as exc:
        raise _request_error(
            "FINAL_ARTIFACT_INVALID", str(exc), status.HTTP_409_CONFLICT
        ) from None
    except ReportCycleStoreError:
        logger.exception("崆峒未知问题最终Excel生成失败")
        raise _request_error(
            "EXPORT_FAILED",
            "最终Excel生成失败，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None


@router.get("/final/excel/template")
async def download_final_excel_template() -> FileResponse:
    """Download the blank import template for the Excel fallback channel."""

    try:
        _cleanup_results()
        job_directory = _TEMP_ROOT / uuid4().hex
        job_directory.mkdir(parents=True, exist_ok=False)
        output_path = await run_in_threadpool(
            build_final_result_import_template,
            job_directory / FINAL_IMPORT_TEMPLATE_FILENAME,
        )
        _RESULT_FILES[str(job_directory.name)] = output_path
        return FileResponse(
            output_path,
            media_type=XLSX_MEDIA_TYPE,
            filename=FINAL_IMPORT_TEMPLATE_FILENAME,
        )
    except HTTPException:
        raise
    except OSError:
        logger.exception("崆峒未知问题导入模板生成失败")
        raise _request_error(
            "EXPORT_FAILED",
            "导入模板生成失败，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None


@router.post("/final/excel/import")
async def import_final_excel(
    customer_id: Annotated[str, Form(description="客户ID")],
    period_key: Annotated[str, Form(description="报告月份，YYYY-MM")],
    final_result_file: Annotated[
        UploadFile | None, File(description="最终分析结果Excel")
    ] = None,
) -> dict[str, Any]:
    """Import an externally finished unknown-issue workbook as the final result.

    This channel never calls the AI, never re-runs Stage A/B and never touches the
    Stage A history.  A failed import leaves every existing artifact untouched.
    """

    job_directory: Path | None = None
    try:
        canonical_id, normalized_period = _validate_context(customer_id, period_key)
        upload = _validate_upload(final_result_file, "最终分析结果")
        job_directory = _TEMP_ROOT / uuid4().hex
        job_directory.mkdir(parents=True, exist_ok=False)
        destination = job_directory / (upload.filename or "final-result.xlsx")
        await _save_upload(upload, destination, "最终分析结果")
        payload = await run_in_threadpool(
            parse_final_result_excel,
            destination,
            customer_id=canonical_id,
            period_key=normalized_period,
            display_name=DISPLAY_NAME,
            known_display_names=KNOWN_CUSTOMER_DISPLAY_NAMES,
        )
        record = await run_in_threadpool(
            monthly_unknown_issue_store.save_unknown_issue_final_excel_draft,
            canonical_id,
            normalized_period,
            payload,
        )
        return _final_response(
            record,
            message=(
                f"Excel导入完成：已读取{len(payload['items'])}条未覆盖问题，"
                "确认后该结果可供月报生成读取。"
            ),
        )
    except UploadRequestError as exc:
        raise _request_error("INVALID_INPUT", str(exc)) from None
    except KongtongFinalExcelImportError as exc:
        raise _request_error("FINAL_IMPORT_INVALID", str(exc)) from None
    except MonthlyUnknownIssueFinalConfirmedOverwriteError:
        raise _request_error(
            "FINAL_ALREADY_CONFIRMED",
            "该月份Excel导入结果已确认；如需更新，请先确认后重新导入新的月份文件。",
            status.HTTP_409_CONFLICT,
        ) from None
    except HTTPException:
        raise
    except ReportCycleIntegrityError as exc:
        raise _request_error(
            "FINAL_ARTIFACT_INVALID", str(exc), status.HTTP_409_CONFLICT
        ) from None
    except ReportCycleStoreError:
        logger.exception("崆峒未知问题Excel导入保存失败")
        raise _request_error(
            "UNKNOWN_ISSUE_STORE_FAILED",
            "导入结果无法保存，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None
    finally:
        if job_directory is not None:
            shutil.rmtree(job_directory, ignore_errors=True)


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
    for analysis_id, output_path, _ in sorted(existing, key=lambda item: item[2])[
        :-MAX_RESULT_FILES
    ]:
        _remove_result(analysis_id, output_path)


__all__ = [
    "DISPLAY_NAME",
    "MONTHLY_CYCLE_ROUTES",
    "STAGE_A_DOWNLOAD_FILENAME",
    "get_scenic_coverage_provider",
    "get_scenic_semantic_provider",
    "get_scenic_stage_b_provider",
    "monthly_unknown_issue_store",
    "router",
]
