from __future__ import annotations

import logging
import shutil
import tempfile
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Mapping
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.services.ai_read_data_builder import AIReadDataBuildError
from app.services.report_cycle_cleaner import (
    HistoricalInitializationError,
    ReportCycleCleaningError,
    clean_report_cycle,
    initialize_history_cycle,
)
from app.services.report_cycle_store import (
    PreviousCycleNotFoundError,
    ReportCycleIntegrityError,
    ReportCycleNotFoundError,
    ReportCycleRecord,
    ReportCycleStore,
    ReportCycleStoreError,
)
from app.services.excel_compat import UNSUPPORTED_EXCEL_MESSAGE, is_supported_excel


router = APIRouter(prefix="/report-cycle", tags=["report-cycle"])
logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
_TEMP_DIRECTORY = tempfile.TemporaryDirectory(prefix="ai-report-cycle-cleaning-")
_TEMP_ROOT = Path(_TEMP_DIRECTORY.name)
cycle_store = ReportCycleStore()


class UploadRequestError(Exception):
    """A safe, user-facing upload request error."""


class ConfirmCycleRequest(BaseModel):
    client: str
    start_date: date
    end_date: date


def _request_error(code: str, message: str, status_code: int = 400) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message})


def _validate_upload(upload: UploadFile | None, label: str) -> UploadFile:
    if upload is None or not upload.filename:
        raise UploadRequestError(f"请上传{label}。")
    if not is_supported_excel(upload.filename):
        raise UploadRequestError(f"{label}格式不正确，{UNSUPPORTED_EXCEL_MESSAGE}")
    return upload


def _validate_history_upload(upload: UploadFile | None) -> UploadFile:
    if upload is None or not upload.filename:
        raise UploadRequestError("请选择上一期周报HTML或report-data.json。")
    if Path(upload.filename).suffix.lower() not in {".html", ".json"}:
        raise UploadRequestError("历史初始化仅支持含结构化report-data的.html或report-data.json文件。")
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


def _cycle_response(record: ReportCycleRecord, *, message: str) -> dict[str, Any]:
    cleaned = record.cleaned_data
    metadata = record.metadata
    business_data: Mapping[str, Any] = cleaned["businessData"]
    return {
        "message": message,
        "client": cleaned["client"],
        "report_period": dict(cleaned["reportPeriod"]),
        "status": metadata["status"],
        "created_at": metadata["createdAt"],
        "confirmed_at": metadata["confirmedAt"],
        "business_data": business_data,
        "rolling_state_complete": bool(cleaned["rollingState"]["complete"]),
    }


@router.post("/clean")
async def clean_cycle(
    call_detail_file: Annotated[
        UploadFile | None, File(description="本期通话详单 Excel")
    ] = None,
    service_ai_file: Annotated[
        UploadFile | None, File(description="本期极联云+AI数据 Excel")
    ] = None,
    ai_statistics_file: Annotated[
        UploadFile | None, File(description="本期AI统计详情 Excel")
    ] = None,
    monthly_ai_month: Annotated[
        str | None, Form(description="可选：月度AI解决率对应月份，YYYY-MM")
    ] = None,
    monthly_ai_resolution_rate: Annotated[
        str | None, Form(description="可选：月度AI解决率，例如75.3%")
    ] = None,
) -> dict[str, Any]:
    uploads = (call_detail_file, service_ai_file, ai_statistics_file)
    job_directory: Path | None = None
    try:
        validated = (
            (_validate_upload(call_detail_file, "本期通话详单"), "call-detail", "本期通话详单"),
            (_validate_upload(service_ai_file, "本期极联云+AI数据"), "service-ai", "本期极联云+AI数据"),
            (_validate_upload(ai_statistics_file, "本期AI统计详情"), "ai-statistics", "本期AI统计详情"),
        )
        normalized_month = (monthly_ai_month or "").strip() or None
        normalized_rate = (monthly_ai_resolution_rate or "").strip() or None
        if bool(normalized_month) != bool(normalized_rate):
            raise UploadRequestError("请同时填写月份和月度AI解决率，或全部留空。")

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

        result = await run_in_threadpool(
            clean_report_cycle,
            *paths,
            store=cycle_store,
            monthly_ai_month=normalized_month,
            monthly_ai_resolution_rate=normalized_rate,
        )
        return _cycle_response(result.cycle, message="数据清洗完成，请核对后确认。")
    except UploadRequestError as exc:
        raise _request_error("INVALID_INPUT", str(exc)) from None
    except PreviousCycleNotFoundError as exc:
        raise _request_error("HISTORY_REQUIRED", str(exc), status.HTTP_409_CONFLICT) from None
    except (AIReadDataBuildError, ReportCycleCleaningError) as exc:
        raise _request_error("CLEANING_FAILED", str(exc)) from None
    except ReportCycleIntegrityError as exc:
        raise _request_error("CYCLE_DATA_INVALID", str(exc), status.HTTP_409_CONFLICT) from None
    except ReportCycleStoreError as exc:
        logger.exception("报告周期数据保存失败")
        raise _request_error(
            "CYCLE_STORE_FAILED",
            "本周期数据无法安全保存，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from exc
    except HTTPException:
        raise
    except Exception:
        logger.exception("数据清洗发生未预期异常")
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


@router.post("/initialize-history")
async def initialize_history(
    history_file: Annotated[
        UploadFile | None, File(description="上一期周报HTML或report-data.json")
    ] = None,
) -> dict[str, Any]:
    job_directory: Path | None = None
    try:
        upload = _validate_history_upload(history_file)
        job_directory = _TEMP_ROOT / uuid4().hex
        destination = job_directory / "history" / _safe_upload_name(
            upload.filename or "history.json",
            "history.json",
        )
        await _save_upload(upload, destination, "上一期周报数据")
        record = await run_in_threadpool(
            initialize_history_cycle,
            destination,
            store=cycle_store,
        )
        cleaned = record.cleaned_data
        period = cleaned["reportPeriod"]
        return {
            "message": "历史数据初始化完成。",
            "client": cleaned["client"],
            "start_date": period["startDate"],
            "end_date": period["endDate"],
            "report_period": dict(period),
            "status": record.status,
            "confirmed_at": record.metadata["confirmedAt"],
            "rolling_state_complete": bool(cleaned["rollingState"]["complete"]),
        }
    except UploadRequestError as exc:
        raise _request_error("INVALID_HISTORY_FILE", str(exc)) from None
    except HistoricalInitializationError as exc:
        raise _request_error("HISTORY_INITIALIZATION_FAILED", str(exc)) from None
    except ReportCycleIntegrityError as exc:
        raise _request_error("CYCLE_DATA_INVALID", str(exc), status.HTTP_409_CONFLICT) from None
    except ReportCycleStoreError:
        logger.exception("历史周期数据保存失败")
        raise _request_error(
            "CYCLE_STORE_FAILED",
            "历史数据无法安全保存，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None
    except Exception:
        logger.exception("历史数据初始化发生未预期异常")
        raise _request_error(
            "INTERNAL_ERROR",
            "历史数据初始化过程中出现异常，请检查文件后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None
    finally:
        if history_file is not None:
            await history_file.close()
        if job_directory is not None:
            shutil.rmtree(job_directory, ignore_errors=True)


@router.post("/confirm")
async def confirm_cycle(request: ConfirmCycleRequest) -> dict[str, Any]:
    try:
        record = cycle_store.load_cycle(
            request.client,
            request.start_date,
            request.end_date,
            require_confirmed=False,
        )
        if record.status != "draft":
            raise _request_error(
                "CYCLE_NOT_DRAFT",
                "该报告周期不是待确认状态，不能重复确认。",
                status.HTTP_409_CONFLICT,
            )
        confirmed = cycle_store.confirm(
            request.client,
            request.start_date,
            request.end_date,
        )
        return _cycle_response(confirmed, message="本周期数据已确认。")
    except ReportCycleNotFoundError as exc:
        raise _request_error("CYCLE_NOT_FOUND", str(exc), status.HTTP_404_NOT_FOUND) from None
    except ReportCycleIntegrityError as exc:
        raise _request_error("CYCLE_DATA_INVALID", str(exc), status.HTTP_409_CONFLICT) from None
    except HTTPException:
        raise
    except ReportCycleStoreError:
        logger.exception("报告周期确认失败")
        raise _request_error(
            "CYCLE_STORE_FAILED",
            "本周期数据无法确认，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None


@router.get("/{client}/{start_date}/{end_date}")
async def get_cycle(client: str, start_date: date, end_date: date) -> dict[str, Any]:
    try:
        record = cycle_store.load_cycle(
            client,
            start_date,
            end_date,
            require_confirmed=False,
        )
        return _cycle_response(record, message="已读取本周期数据。")
    except ReportCycleNotFoundError as exc:
        raise _request_error("CYCLE_NOT_FOUND", str(exc), status.HTTP_404_NOT_FOUND) from None
    except ReportCycleIntegrityError as exc:
        raise _request_error("CYCLE_DATA_INVALID", str(exc), status.HTTP_409_CONFLICT) from None
    except ReportCycleStoreError:
        logger.exception("报告周期读取失败")
        raise _request_error(
            "CYCLE_STORE_FAILED",
            "本周期数据无法读取，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None


__all__ = ["router"]
