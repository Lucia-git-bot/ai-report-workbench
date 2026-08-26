from __future__ import annotations

import logging
import shutil
import tempfile
import time
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from app.services.hot_intent import get_requirements
from app.services.hot_intent_processor import (
    HotIntentAnalysis,
    HotIntentProcessingError,
    WorkbookExportError,
    process_and_export,
)


router = APIRouter(prefix="/hot-intent", tags=["hot-intent"])
logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
RESULT_TTL_SECONDS = 24 * 60 * 60
MAX_RESULT_FILES = 100
OUTPUT_FILENAME = "同仁医院本期热门意图--新.xlsx"
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_TEMP_DIRECTORY = tempfile.TemporaryDirectory(prefix="ai-report-hot-intent-")
_TEMP_ROOT = Path(_TEMP_DIRECTORY.name)
_RESULT_FILES: dict[str, Path] = {}


class UploadRequestError(Exception):
    """可直接显示给用户的上传请求错误。"""


def _remove_result(analysis_id: str, output_path: Path) -> None:
    _RESULT_FILES.pop(analysis_id, None)
    shutil.rmtree(output_path.parent, ignore_errors=True)


def _cleanup_results() -> None:
    """删除过期结果，并限制单进程内保留的结果数量。"""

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


def _parse_date(value: str | None, label: str) -> date:
    if not value:
        raise UploadRequestError(f"请填写{label}。")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise UploadRequestError(f"{label}格式不正确，请重新选择日期。") from None


def _format_report_period(start: date, end: date) -> str:
    return (
        f"{start.year}.{start.month}.{start.day}"
        f"—{end.year}.{end.month}.{end.day}"
    )


def _validate_upload(upload: UploadFile | None, label: str) -> UploadFile:
    if upload is None or not upload.filename:
        raise UploadRequestError(f"请上传{label}Excel。")
    if Path(upload.filename).suffix.lower() != ".xlsx":
        raise UploadRequestError(f"{label}文件格式不正确，当前仅支持 .xlsx 文件。")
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


def _number_for_json(value: Decimal) -> int | float:
    integral = value.to_integral_value()
    return int(integral) if value == integral else float(value)


def _analysis_response(analysis_id: str, analysis: HotIntentAnalysis) -> dict[str, object]:
    current = analysis.current
    top_intent = current.intents[0] if current.intents else None
    rows = [
        {
            "rank": item.rank,
            "intent_name": item.intent_name,
            "hit_count": _number_for_json(item.hit_count),
            "share": float(item.share),
            "share_display": f"{item.share:.2%}",
            "rank_change": item.rank_change,
        }
        for item in current.intents[:20]
    ]
    return {
        "status": "completed",
        "message": "分析完成",
        "analysis_id": analysis_id,
        "download_url": f"/api/v1/hot-intent/download/{analysis_id}",
        "file_name": OUTPUT_FILENAME,
        "report_period": analysis.report_period,
        "summary": {
            "total_hit_count": _number_for_json(current.total_hit_count),
            "intent_count": current.intent_count,
            "top_intent": (
                {
                    "intent_name": top_intent.intent_name,
                    "hit_count": _number_for_json(top_intent.hit_count),
                }
                if top_intent
                else None
            ),
        },
        "top_twenty": rows,
    }


@router.get("/requirements")
async def requirements() -> dict[str, object]:
    return get_requirements()


@router.post("/analyze")
async def analyze(
    current_file: Annotated[UploadFile | None, File(description="本期 Excel")] = None,
    previous_file: Annotated[UploadFile | None, File(description="上期 Excel")] = None,
    start_date: Annotated[str | None, Form(description="本期开始日期，YYYY-MM-DD")] = None,
    end_date: Annotated[str | None, Form(description="本期结束日期，YYYY-MM-DD")] = None,
) -> dict[str, object]:
    job_directory: Path | None = None
    completed = False
    try:
        _cleanup_results()
        current_upload = _validate_upload(current_file, "本期")
        previous_upload = _validate_upload(previous_file, "上期")
        parsed_start = _parse_date(start_date, "开始日期")
        parsed_end = _parse_date(end_date, "结束日期")
        if parsed_start > parsed_end:
            raise UploadRequestError("开始日期不能晚于结束日期，请重新选择报告周期。")

        analysis_id = uuid4().hex
        job_directory = _TEMP_ROOT / analysis_id
        job_directory.mkdir(parents=True, exist_ok=False)
        current_path = job_directory / "current.xlsx"
        previous_path = job_directory / "previous.xlsx"
        output_path = job_directory / OUTPUT_FILENAME

        await _save_upload(current_upload, current_path, "本期")
        await _save_upload(previous_upload, previous_path, "上期")

        report_period = _format_report_period(parsed_start, parsed_end)
        analysis = await run_in_threadpool(
            process_and_export,
            current_path,
            previous_path,
            report_period,
            output_path,
        )

        current_path.unlink(missing_ok=True)
        previous_path.unlink(missing_ok=True)
        _RESULT_FILES[analysis_id] = output_path
        completed = True
        return _analysis_response(analysis_id, analysis)
    except UploadRequestError as exc:
        raise _request_error("INVALID_INPUT", str(exc)) from None
    except WorkbookExportError:
        logger.exception("热门意图结果Excel生成失败")
        raise _request_error(
            "EXPORT_FAILED",
            "结果Excel生成失败，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None
    except HotIntentProcessingError as exc:
        raise _request_error("PROCESSING_FAILED", str(exc)) from None
    except HTTPException:
        raise
    except Exception:
        logger.exception("热门意图分析发生未预期异常")
        raise _request_error(
            "INTERNAL_ERROR",
            "分析过程中出现异常，请检查文件后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None
    finally:
        for upload in (current_file, previous_file):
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
