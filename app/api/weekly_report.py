from __future__ import annotations

import logging
import shutil
import tempfile
import time
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from app.services.report_data_builder import ReportDataBuildError, write_report_data
from app.services.report_html_generator import (
    DEFAULT_TEMPLATE_PATH,
    ReportHtmlGenerationError,
    generate_report_html,
)


router = APIRouter(prefix="/weekly-report", tags=["weekly-report"])
logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_NEW_QUESTIONS_CHARS = 50_000
RESULT_TTL_SECONDS = 24 * 60 * 60
MAX_RESULT_FILES = 50
OUTPUT_FILENAME = "同仁医院周报.html"
HTML_MEDIA_TYPE = "text/html; charset=utf-8"
_TEMP_DIRECTORY = tempfile.TemporaryDirectory(prefix="ai-report-weekly-report-")
_TEMP_ROOT = Path(_TEMP_DIRECTORY.name)
_RESULT_FILES: dict[str, Path] = {}


class UploadRequestError(Exception):
    """可直接显示给用户的周报上传请求错误。"""


def _request_error(code: str, message: str, status_code: int = 400) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message})


def _remove_result(report_id: str, output_path: Path) -> None:
    _RESULT_FILES.pop(report_id, None)
    shutil.rmtree(output_path.parent, ignore_errors=True)


def _cleanup_results() -> None:
    cutoff = time.time() - RESULT_TTL_SECONDS
    existing: list[tuple[str, Path, float]] = []
    for report_id, output_path in list(_RESULT_FILES.items()):
        try:
            modified_at = output_path.stat().st_mtime
        except OSError:
            _remove_result(report_id, output_path)
            continue
        if modified_at < cutoff:
            _remove_result(report_id, output_path)
        else:
            existing.append((report_id, output_path, modified_at))

    for report_id, output_path, _ in sorted(existing, key=lambda item: item[2])[:-MAX_RESULT_FILES]:
        _remove_result(report_id, output_path)


def _validate_upload(upload: UploadFile | None, label: str) -> UploadFile:
    if upload is None or not upload.filename:
        raise UploadRequestError(f"请上传{label}。")
    if Path(upload.filename).suffix.lower() != ".xlsx":
        raise UploadRequestError(f"{label}格式不正确，当前仅支持 .xlsx 文件。")
    return upload


def _safe_upload_name(filename: str, fallback: str) -> str:
    name = Path(filename.replace("\\", "/")).name.strip()
    return name or fallback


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


def _build_weekly_report(
    call_ai_path: Path,
    hot_intent_path: Path,
    knowledge_base_path: Path,
    new_questions: str | None,
    report_data_path: Path,
    output_path: Path,
):
    build_result = write_report_data(
        call_ai_excel=call_ai_path,
        hot_intent_excel=hot_intent_path,
        knowledge_base_excel=knowledge_base_path,
        output_path=report_data_path,
        new_questions=new_questions,
    )
    html_result = generate_report_html(
        report_data_path=report_data_path,
        template_path=DEFAULT_TEMPLATE_PATH,
        output_path=output_path,
    )
    return build_result, html_result


@router.post("/generate")
async def generate(
    call_ai_file: Annotated[
        UploadFile | None, File(description="AI读取数据表 Excel")
    ] = None,
    hot_intent_file: Annotated[
        UploadFile | None, File(description="本期热门意图 Excel")
    ] = None,
    knowledge_base_file: Annotated[
        UploadFile | None, File(description="AI知识库全集 Excel")
    ] = None,
    new_questions: Annotated[
        str | None, Form(description="可选：本期新增问题，每行一条")
    ] = None,
) -> dict[str, object]:
    job_directory: Path | None = None
    completed = False
    uploads = (call_ai_file, hot_intent_file, knowledge_base_file)
    try:
        _cleanup_results()
        call_ai_upload = _validate_upload(call_ai_file, "AI读取数据表Excel")
        hot_intent_upload = _validate_upload(hot_intent_file, "本期热门意图Excel")
        knowledge_upload = _validate_upload(knowledge_base_file, "AI知识库全集Excel")
        if new_questions is not None and len(new_questions) > MAX_NEW_QUESTIONS_CHARS:
            raise UploadRequestError("本期新增问题文本过长，请控制在50000个字符以内。")

        report_id = uuid4().hex
        job_directory = _TEMP_ROOT / report_id
        job_directory.mkdir(parents=True, exist_ok=False)
        call_ai_path = job_directory / "call-ai" / _safe_upload_name(
            call_ai_upload.filename or "call-ai.xlsx", "call-ai.xlsx"
        )
        hot_intent_path = job_directory / "hot-intent" / _safe_upload_name(
            hot_intent_upload.filename or "hot-intent.xlsx", "hot-intent.xlsx"
        )
        knowledge_path = job_directory / "knowledge-base" / _safe_upload_name(
            knowledge_upload.filename or "knowledge-base.xlsx", "knowledge-base.xlsx"
        )
        report_data_path = job_directory / "report-data.json"
        output_path = job_directory / OUTPUT_FILENAME

        await _save_upload(call_ai_upload, call_ai_path, "AI读取数据表Excel")
        await _save_upload(hot_intent_upload, hot_intent_path, "本期热门意图Excel")
        await _save_upload(knowledge_upload, knowledge_path, "AI知识库全集Excel")

        build_result, html_result = await run_in_threadpool(
            _build_weekly_report,
            call_ai_path,
            hot_intent_path,
            knowledge_path,
            new_questions,
            report_data_path,
            output_path,
        )

        for source_path in (call_ai_path, hot_intent_path, knowledge_path, report_data_path):
            source_path.unlink(missing_ok=True)
        for source_dir in (call_ai_path.parent, hot_intent_path.parent, knowledge_path.parent):
            source_dir.rmdir()

        _RESULT_FILES[report_id] = output_path
        completed = True
        period = build_result.data["basicInfo"]["reportPeriod"]
        return {
            "status": "completed",
            "message": "周报生成完成",
            "report_id": report_id,
            "file_name": OUTPUT_FILENAME,
            "open_url": f"/api/v1/weekly-report/open/{report_id}",
            "download_url": f"/api/v1/weekly-report/download/{report_id}",
            "report_period": {
                "start_date": period["startDate"],
                "end_date": period["endDate"],
                "display_text": period["displayText"],
            },
            "validation_checks": len(build_result.checks) + len(html_result.checks),
        }
    except UploadRequestError as exc:
        raise _request_error("INVALID_INPUT", str(exc)) from None
    except ReportDataBuildError as exc:
        raise _request_error("REPORT_DATA_FAILED", str(exc)) from None
    except ReportHtmlGenerationError as exc:
        raise _request_error("HTML_GENERATION_FAILED", str(exc)) from None
    except HTTPException:
        raise
    except Exception:
        logger.exception("周报生成发生未预期异常")
        raise _request_error(
            "INTERNAL_ERROR",
            "周报生成过程中出现异常，请检查文件后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None
    finally:
        for upload in uploads:
            if upload is not None:
                await upload.close()
        if job_directory is not None and not completed:
            shutil.rmtree(job_directory, ignore_errors=True)


def _result_path(report_id: str) -> Path:
    _cleanup_results()
    output_path = _RESULT_FILES.get(report_id)
    if output_path is None or not output_path.is_file():
        raise _request_error(
            "RESULT_NOT_FOUND",
            "未找到本次周报，可能服务已重启，请重新生成。",
            status.HTTP_404_NOT_FOUND,
        )
    return output_path


@router.get("/open/{report_id}")
async def open_report(report_id: str) -> FileResponse:
    return FileResponse(
        _result_path(report_id),
        media_type=HTML_MEDIA_TYPE,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/download/{report_id}")
async def download_report(report_id: str) -> FileResponse:
    return FileResponse(
        _result_path(report_id),
        media_type=HTML_MEDIA_TYPE,
        filename=OUTPUT_FILENAME,
        headers={"Cache-Control": "no-store"},
    )
