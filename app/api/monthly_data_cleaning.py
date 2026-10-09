from __future__ import annotations

import logging
import shutil
import tempfile
import time
from pathlib import Path
from typing import Annotated, Any, Mapping, Sequence
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.config.clients import canonical_customer_id
from app.services.excel_compat import (
    ExcelCompatibilityError,
    UNSUPPORTED_EXCEL_MESSAGE,
    is_supported_excel,
)
from app.services.kongtong_monthly_data_cleaner import (
    KongtongMonthlyDataValidationError,
    clean_kongtong_monthly_data,
)
from app.services.kongtong_monthly_data_cleaning_export import (
    cleaning_export_filename,
    export_kongtong_monthly_cleaning_excel,
)
from app.services.monthly_report_cycle_data_cleaning import (
    clean_and_save_kongtong_monthly_data_draft,
)
from app.services.monthly_report_cycle_store import (
    MonthlyDataCleaningConfirmedOverwriteError,
    MonthlyReportCycleStore,
    normalize_period_key,
)
from app.services.report_cycle_store import (
    ReportCycleArtifactRecord,
    ReportCycleIntegrityError,
    ReportCycleNotConfirmedError,
    ReportCycleNotFoundError,
    ReportCycleStoreError,
)


router = APIRouter(prefix="/monthly-data-cleaning", tags=["monthly-data-cleaning"])
logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
_TEMP_DIRECTORY = tempfile.TemporaryDirectory(prefix="ai-report-kongtong-cleaning-")
_TEMP_ROOT = Path(_TEMP_DIRECTORY.name)
_EXPORT_ROOT = _TEMP_ROOT / "cleaning-exports"
CLEANING_EXPORT_TTL_SECONDS = 24 * 60 * 60
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
monthly_data_cleaning_store = MonthlyReportCycleStore()


class UploadRequestError(Exception):
    """A safe validation error for the multipart upload request."""


class ConfirmMonthlyDataCleaningRequest(BaseModel):
    customer_id: str
    report_type: str
    period_key: str


def _request_error(
    code: str,
    message: str,
    status_code: int = 400,
    **details: Any,
) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message, **details},
    )


def _validation_error(
    errors: Sequence[Mapping[str, Any]],
) -> HTTPException:
    normalized = [dict(item) for item in errors]
    first = normalized[0] if normalized else {
        "code": "DATA_VALIDATION_FAILED",
        "message": "源数据校验失败。",
        "source": "unknown",
    }
    detail = dict(first)
    detail["errors"] = normalized
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


def _validate_context(customer_id: object, report_type: object, period_key: object) -> tuple[str, str]:
    canonical_id = canonical_customer_id(str(customer_id or ""))
    normalized_report_type = str(report_type or "").strip().lower()
    if canonical_id != "kongtong" or normalized_report_type != "monthly":
        raise _request_error(
            "UNSUPPORTED_DATA_CLEANING_WORKFLOW",
            "本轮数据清洗API仅支持崆峒胜境月报。",
            status.HTTP_400_BAD_REQUEST,
            customer_id=canonical_id,
            report_type=normalized_report_type,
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
        raise UploadRequestError(f"请上传{label}。")
    if not is_supported_excel(upload.filename):
        raise UploadRequestError(f"{label}格式不正确，{UNSUPPORTED_EXCEL_MESSAGE}")
    return upload


def _safe_upload_name(filename: str, fallback: str) -> str:
    return Path(filename.replace("\\", "/")).name.strip() or fallback


async def _save_upload(upload: UploadFile, destination: Path, label: str) -> None:
    total_size = 0
    try:
        destination.parent.mkdir(parents=True, exist_ok=False)
        with destination.open("wb") as output:
            while chunk := await upload.read(1024 * 1024):
                total_size += len(chunk)
                if total_size > MAX_UPLOAD_BYTES:
                    raise UploadRequestError(f"{label}不能超过50 MB。")
                output.write(chunk)
    except UploadRequestError:
        raise
    except OSError as exc:
        raise UploadRequestError(f"{label}上传失败，请重新选择文件后再试。") from exc


def _artifact_response(
    record: ReportCycleArtifactRecord, *, message: str
) -> dict[str, Any]:
    data = record.data
    metadata = record.metadata
    return {
        "message": message,
        "schema_version": data["schema_version"],
        "customer_id": data["customer_id"],
        "report_type": data["report_type"],
        "period_key": data["period_key"],
        "period": dict(data["period"]),
        "status": metadata["status"],
        "data": data["data"],
        "validation": data["validation"],
        "warnings": data["validation"]["warnings"],
        "source_files": data["source_files"],
        "created_at": metadata["createdAt"],
        "updated_at": metadata["updatedAt"],
        "confirmed_at": metadata["confirmedAt"],
        "data_sha256": metadata["dataSha256"],
    }


def _preview_response(
    payload: Mapping[str, Any], *, official: ReportCycleArtifactRecord
) -> dict[str, Any]:
    """Return an isolated test result without representing it as a stored artifact."""

    return {
        "message": "测试清洗完成；本结果不会保存或覆盖正式数据。",
        "schema_version": payload["schema_version"],
        "customer_id": payload["customer_id"],
        "report_type": payload["report_type"],
        "period_key": payload["period_key"],
        "period": dict(payload["period"]),
        "status": "preview",
        "preview": True,
        "persisted": False,
        "data": payload["data"],
        "validation": payload["validation"],
        "warnings": payload["validation"]["warnings"],
        "source_files": payload["source_files"],
        "official_artifact": {
            "status": official.status,
            "confirmed_at": official.metadata["confirmedAt"],
            "data_sha256": official.metadata["dataSha256"],
        },
    }


@router.post("/clean")
async def clean_monthly_data(
    customer_id: Annotated[str, Form(description="客户ID")],
    report_type: Annotated[str, Form(description="报告类型")],
    period_key: Annotated[str, Form(description="报告月份，YYYY-MM")],
    inbound_file: Annotated[
        UploadFile | None, File(description="呼入统计报表")
    ] = None,
    outbound_file: Annotated[
        UploadFile | None, File(description="呼出统计报表")
    ] = None,
    ai_file: Annotated[
        UploadFile | None, File(description="AI智能客服统计详情")
    ] = None,
    im_file: Annotated[
        UploadFile | None, File(description="IM会话详单")
    ] = None,
) -> dict[str, Any]:
    uploads = (inbound_file, outbound_file, ai_file, im_file)
    job_directory: Path | None = None
    try:
        canonical_id, normalized_period = _validate_context(
            customer_id, report_type, period_key
        )
        try:
            existing = monthly_data_cleaning_store.load_data_cleaning(
                canonical_id, normalized_period, require_confirmed=False
            )
        except ReportCycleNotFoundError:
            existing = None
        if existing is not None and existing.status == "confirmed":
            raise _request_error(
                "DATA_CLEANING_ALREADY_CONFIRMED",
                "该月份数据清洗结果已确认，如需重新处理，需要先进入重新编辑流程。",
                status.HTTP_409_CONFLICT,
            )

        validated = (
            (_validate_upload(inbound_file, "呼入统计报表"), "inbound", "呼入统计报表"),
            (_validate_upload(outbound_file, "呼出统计报表"), "outbound", "呼出统计报表"),
            (_validate_upload(ai_file, "AI智能客服数据"), "ai", "AI智能客服数据"),
            (_validate_upload(im_file, "IM会话详单"), "im", "IM会话详单"),
        )
        job_directory = _TEMP_ROOT / uuid4().hex
        job_directory.mkdir(parents=True, exist_ok=False)
        paths: list[Path] = []
        for upload, directory_name, label in validated:
            destination = job_directory / directory_name / _safe_upload_name(
                upload.filename or f"{directory_name}.xlsx",
                f"{directory_name}.xlsx",
            )
            await _save_upload(upload, destination, label)
            paths.append(destination)

        record = await run_in_threadpool(
            clean_and_save_kongtong_monthly_data_draft,
            *paths,
            period_key=normalized_period,
            store=monthly_data_cleaning_store,
        )
        return _artifact_response(record, message="数据清洗完成，请核对后确认。")
    except UploadRequestError as exc:
        raise _request_error("INVALID_INPUT", str(exc)) from None
    except KongtongMonthlyDataValidationError as exc:
        raise _validation_error(exc.errors) from None
    except MonthlyDataCleaningConfirmedOverwriteError:
        raise _request_error(
            "DATA_CLEANING_ALREADY_CONFIRMED",
            "该月份数据清洗结果已确认，如需重新处理，需要先进入重新编辑流程。",
            status.HTTP_409_CONFLICT,
        ) from None
    except ExcelCompatibilityError as exc:
        raise _request_error("EXCEL_READ_FAILED", str(exc), status.HTTP_400_BAD_REQUEST) from None
    except ReportCycleIntegrityError as exc:
        raise _request_error(
            "DATA_CLEANING_ARTIFACT_INVALID",
            str(exc),
            status.HTTP_409_CONFLICT,
        ) from None
    except HTTPException:
        raise
    except ReportCycleStoreError:
        logger.exception("崆峒月报数据清洗保存失败")
        raise _request_error(
            "DATA_CLEANING_STORE_FAILED",
            "数据清洗结果无法安全保存，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None
    except Exception:
        logger.exception("崆峒月报数据清洗发生未预期异常")
        raise _request_error(
            "INTERNAL_ERROR",
            "数据清洗过程中出现异常，请检查文件后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None
    finally:
        for upload in uploads:
            if upload is not None:
                await upload.close()
        if job_directory is not None:
            shutil.rmtree(job_directory, ignore_errors=True)


@router.post("/preview")
async def preview_confirmed_monthly_data(
    customer_id: Annotated[str, Form(description="客户ID")],
    report_type: Annotated[str, Form(description="报告类型")],
    period_key: Annotated[str, Form(description="报告月份，YYYY-MM")],
    inbound_file: Annotated[
        UploadFile | None, File(description="呼入统计报表")
    ] = None,
    outbound_file: Annotated[
        UploadFile | None, File(description="呼出统计报表")
    ] = None,
    ai_file: Annotated[
        UploadFile | None, File(description="AI智能客服统计详情")
    ] = None,
    im_file: Annotated[
        UploadFile | None, File(description="IM会话详单")
    ] = None,
) -> dict[str, Any]:
    """Run the cleaner against uploads while leaving the confirmed artifact untouched."""

    uploads = (inbound_file, outbound_file, ai_file, im_file)
    job_directory: Path | None = None
    try:
        canonical_id, normalized_period = _validate_context(
            customer_id, report_type, period_key
        )
        try:
            official = monthly_data_cleaning_store.load_data_cleaning(
                canonical_id, normalized_period, require_confirmed=True
            )
        except (ReportCycleNotFoundError, ReportCycleNotConfirmedError):
            raise _request_error(
                "DATA_CLEANING_PREVIEW_REQUIRES_CONFIRMED",
                "仅已确认月份可以使用重新测试；请先完成正式数据清洗。",
                status.HTTP_409_CONFLICT,
            ) from None
        except ReportCycleIntegrityError as exc:
            raise _request_error(
                "DATA_CLEANING_ARTIFACT_INVALID", str(exc), status.HTTP_409_CONFLICT
            ) from None

        validated = (
            (_validate_upload(inbound_file, "呼入统计报表"), "inbound", "呼入统计报表"),
            (_validate_upload(outbound_file, "呼出统计报表"), "outbound", "呼出统计报表"),
            (_validate_upload(ai_file, "AI智能客服数据"), "ai", "AI智能客服数据"),
            (_validate_upload(im_file, "IM会话详单"), "im", "IM会话详单"),
        )
        job_directory = _TEMP_ROOT / uuid4().hex
        job_directory.mkdir(parents=True, exist_ok=False)
        paths: list[Path] = []
        for upload, directory_name, label in validated:
            destination = job_directory / directory_name / _safe_upload_name(
                upload.filename or f"{directory_name}.xlsx",
                f"{directory_name}.xlsx",
            )
            await _save_upload(upload, destination, label)
            paths.append(destination)

        payload = await run_in_threadpool(
            clean_kongtong_monthly_data,
            *paths,
            period_key=normalized_period,
        )
        return _preview_response(payload, official=official)
    except UploadRequestError as exc:
        raise _request_error("INVALID_INPUT", str(exc)) from None
    except KongtongMonthlyDataValidationError as exc:
        raise _validation_error(exc.errors) from None
    except ExcelCompatibilityError as exc:
        raise _request_error(
            "EXCEL_READ_FAILED", str(exc), status.HTTP_400_BAD_REQUEST
        ) from None
    except HTTPException:
        raise
    except ReportCycleStoreError:
        logger.exception("崆峒月报正式数据读取失败")
        raise _request_error(
            "DATA_CLEANING_STORE_FAILED",
            "正式数据状态无法读取，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None
    except Exception:
        logger.exception("崆峒月报测试清洗发生未预期异常")
        raise _request_error(
            "INTERNAL_ERROR",
            "测试清洗过程中出现异常，请检查文件后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None
    finally:
        for upload in uploads:
            if upload is not None:
                await upload.close()
        if job_directory is not None:
            shutil.rmtree(job_directory, ignore_errors=True)


@router.get("/{customer_id}/{report_type}/{period_key}")
async def get_monthly_data_cleaning(
    customer_id: str, report_type: str, period_key: str
) -> dict[str, Any]:
    try:
        canonical_id, normalized_period = _validate_context(
            customer_id, report_type, period_key
        )
        record = monthly_data_cleaning_store.load_data_cleaning(
            canonical_id, normalized_period, require_confirmed=False
        )
        return _artifact_response(record, message="已读取本月数据清洗结果。")
    except ReportCycleNotFoundError:
        raise _request_error(
            "DATA_CLEANING_NOT_FOUND",
            "未找到该客户及月份的数据清洗结果。",
            status.HTTP_404_NOT_FOUND,
            customer_id=canonical_customer_id(customer_id),
            report_type=str(report_type).strip().lower(),
            period_key=str(period_key).strip(),
        ) from None
    except ReportCycleIntegrityError as exc:
        raise _request_error(
            "DATA_CLEANING_ARTIFACT_INVALID",
            str(exc),
            status.HTTP_409_CONFLICT,
        ) from None
    except HTTPException:
        raise
    except ReportCycleStoreError:
        logger.exception("崆峒月报数据清洗读取失败")
        raise _request_error(
            "DATA_CLEANING_STORE_FAILED",
            "数据清洗结果无法读取，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None


@router.get("/export/{customer_id}/{report_type}/{period_key}")
async def export_monthly_data_cleaning(
    customer_id: str, report_type: str, period_key: str
) -> FileResponse:
    """Export the stored cleaning result as a complete, round-trippable workbook.

    The export reuses the persisted artifact and never re-runs the cleaning
    rules; ``require_confirmed=False`` so an operator can inspect a draft before
    confirming it.
    """

    try:
        canonical_id, normalized_period = _validate_context(
            customer_id, report_type, period_key
        )
        record = monthly_data_cleaning_store.load_data_cleaning(
            canonical_id, normalized_period, require_confirmed=False
        )
        _cleanup_cleaning_exports()
        job_directory = _EXPORT_ROOT / uuid4().hex
        job_directory.mkdir(parents=True, exist_ok=False)
        filename = cleaning_export_filename(record.data)
        output_path = await run_in_threadpool(
            export_kongtong_monthly_cleaning_excel,
            record.data,
            job_directory / filename,
            metadata=record.metadata,
        )
        return FileResponse(
            output_path, media_type=XLSX_MEDIA_TYPE, filename=filename
        )
    except ReportCycleNotFoundError:
        raise _request_error(
            "DATA_CLEANING_NOT_FOUND",
            "未找到该客户及月份的数据清洗结果，无法导出。",
            status.HTTP_404_NOT_FOUND,
        ) from None
    except HTTPException:
        raise
    except ReportCycleIntegrityError as exc:
        raise _request_error(
            "DATA_CLEANING_ARTIFACT_INVALID", str(exc), status.HTTP_409_CONFLICT
        ) from None
    except ReportCycleStoreError:
        logger.exception("崆峒月报数据清洗导出失败")
        raise _request_error(
            "DATA_CLEANING_EXPORT_FAILED",
            "清洗结果导出失败，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None


def _cleanup_cleaning_exports() -> None:
    if not _EXPORT_ROOT.is_dir():
        return
    cutoff = time.time() - CLEANING_EXPORT_TTL_SECONDS
    for entry in _EXPORT_ROOT.iterdir():
        try:
            if entry.is_dir() and entry.stat().st_mtime < cutoff:
                shutil.rmtree(entry, ignore_errors=True)
        except OSError:
            continue


@router.post("/confirm")
async def confirm_monthly_data_cleaning(
    request: ConfirmMonthlyDataCleaningRequest,
) -> dict[str, Any]:
    try:
        canonical_id, normalized_period = _validate_context(
            request.customer_id, request.report_type, request.period_key
        )
        current = monthly_data_cleaning_store.load_data_cleaning(
            canonical_id, normalized_period, require_confirmed=False
        )
        if current.status != "draft":
            raise _request_error(
                "DATA_CLEANING_NOT_DRAFT",
                "该月份数据清洗结果已经确认，不能重复确认。",
                status.HTTP_409_CONFLICT,
            )
        confirmed = monthly_data_cleaning_store.confirm_data_cleaning(
            canonical_id, normalized_period
        )
        return _artifact_response(confirmed, message="该月份数据清洗结果已确认。")
    except ReportCycleNotFoundError:
        raise _request_error(
            "DATA_CLEANING_NOT_FOUND",
            "未找到该客户及月份的数据清洗结果。",
            status.HTTP_404_NOT_FOUND,
        ) from None
    except ReportCycleIntegrityError as exc:
        raise _request_error(
            "DATA_CLEANING_ARTIFACT_INVALID",
            str(exc),
            status.HTTP_409_CONFLICT,
        ) from None
    except HTTPException:
        raise
    except ReportCycleStoreError:
        logger.exception("崆峒月报数据清洗确认失败")
        raise _request_error(
            "DATA_CLEANING_STORE_FAILED",
            "数据清洗结果无法确认，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None


__all__ = ["router"]
