from __future__ import annotations

import logging
import shutil
import tempfile
import time
from datetime import date
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.services.report_data_builder import ReportDataBuildError, write_report_data
from app.services.excel_compat import UNSUPPORTED_EXCEL_MESSAGE, is_supported_excel
from app.services.report_html_generator import (
    DEFAULT_TEMPLATE_PATH,
    ReportHtmlGenerationError,
    generate_report_html,
)
from app.services.weekly_report_pipeline import (
    WeeklyReportPipelineError,
    generate_weekly_report_from_raw,
)
from app.services.report_cycle_weekly_report import (
    CycleWeeklyReportError,
    generate_weekly_report_from_cycle,
)
from app.services.report_cycle_store import ReportCycleStore, ReportCycleStoreError
from app.services.knowledge_base_snapshot_store import (
    KnowledgeBaseSnapshotError,
    KnowledgeBaseSnapshotStore,
)


router = APIRouter(prefix="/weekly-report", tags=["weekly-report"])
logger = logging.getLogger(__name__)
cycle_store = ReportCycleStore()

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_NEW_QUESTIONS_CHARS = 50_000
RESULT_TTL_SECONDS = 24 * 60 * 60
MAX_RESULT_FILES = 50
OUTPUT_FILENAME = "同仁医院周报.html"
HTML_MEDIA_TYPE = "text/html; charset=utf-8"
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_TEMP_DIRECTORY = tempfile.TemporaryDirectory(prefix="ai-report-weekly-report-")
_TEMP_ROOT = Path(_TEMP_DIRECTORY.name)
_RESULT_FILES: dict[str, Path] = {}
_AI_READ_RESULT_FILES: dict[str, Path] = {}


class UploadRequestError(Exception):
    """可直接显示给用户的周报上传请求错误。"""


class GenerateFromCycleRequest(BaseModel):
    client: str
    start_date: date
    end_date: date


def _knowledge_status(client: str, start_date: date, end_date: date) -> dict[str, object]:
    try:
        return KnowledgeBaseSnapshotStore(cycle_store).describe_for_cycle(
            client, start_date, end_date
        )
    except Exception as exc:
        logger.warning("周期知识库快照状态读取失败：%s", exc)
        return {
            "status": "error",
            "message": str(exc),
            "snapshotId": None,
            "itemCount": None,
        }


@router.get("/report-cycles")
async def report_cycles() -> dict[str, object]:
    """List real stored cycles and their three module readiness states."""

    try:
        cycles = []
        for record in cycle_store.list_cycles(require_confirmed=False):
            cleaned = record.cleaned_data
            period = cleaned["reportPeriod"]
            start = date.fromisoformat(period["startDate"])
            end = date.fromisoformat(period["endDate"])
            statuses = cycle_store.module_statuses(cleaned["client"], start, end)
            knowledge = _knowledge_status(cleaned["client"], start, end)
            cycles.append({
                "client": cleaned["client"],
                "start_date": period["startDate"],
                "end_date": period["endDate"],
                "display_text": period["displayText"],
                "cleaned_data_status": statuses["cleanedData"],
                "hot_intent_status": statuses["hotIntent"],
                "unknown_issue_status": statuses["unknownIssue"],
                "knowledge_base_status": knowledge["status"],
                "knowledge_base_message": knowledge["message"],
                "knowledge_base_snapshot_id": knowledge["snapshotId"],
                "knowledge_base_item_count": knowledge["itemCount"],
                "ready": all(value == "confirmed" for value in statuses.values())
                and knowledge["status"] == "confirmed",
            })
        return {"cycles": cycles}
    except ReportCycleStoreError:
        logger.exception("周报报告周期列表读取失败")
        raise _request_error(
            "CYCLE_LIST_FAILED", "报告周期列表读取失败，请稍后重试。", 500
        ) from None


@router.get("/knowledge-base")
async def knowledge_base_status(
    client: str,
    start_date: date,
    end_date: date,
) -> dict[str, object]:
    """Return the knowledge-base snapshot bound to one confirmed cycle."""

    try:
        cycle_store.load_cycle(client, start_date, end_date, require_confirmed=True)
        knowledge = _knowledge_status(client, start_date, end_date)
        return {
            "client": client,
            "report_period": {
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat(),
            },
            "status": knowledge["status"],
            "message": knowledge["message"],
            "snapshot_id": knowledge["snapshotId"],
            "item_count": knowledge["itemCount"],
            "source_file_name": knowledge.get("sourceFileName"),
        }
    except ReportCycleStoreError as exc:
        raise _request_error(
            "CYCLE_NOT_READY", str(exc), status.HTTP_409_CONFLICT
        ) from None


@router.post("/knowledge-base/upload")
async def upload_knowledge_base(
    client: Annotated[str, Form(description="报告周期客户")],
    start_date: Annotated[date, Form(description="报告周期开始日期")],
    end_date: Annotated[date, Form(description="报告周期结束日期")],
    knowledge_base_file: Annotated[
        UploadFile | None, File(description="完整AI知识库Excel")
    ] = None,
) -> dict[str, object]:
    """Persist a complete knowledge-base snapshot and bind it to one cycle."""

    job_directory: Path | None = None
    try:
        cycle_store.load_cycle(client, start_date, end_date, require_confirmed=True)
        upload = _validate_upload(knowledge_base_file, "AI知识库全集Excel")
        job_directory = _TEMP_ROOT / uuid4().hex
        upload_directory = job_directory / "knowledge-base"
        upload_directory.mkdir(parents=True, exist_ok=False)
        destination = upload_directory / _safe_upload_name(
            upload.filename or "knowledge-base.xlsx", "knowledge-base.xlsx"
        )
        await _save_upload(upload, destination, "AI知识库全集Excel")
        store = KnowledgeBaseSnapshotStore(cycle_store)
        snapshot = await run_in_threadpool(
            store.save_workbook, client, destination
        )
        await run_in_threadpool(
            store.bind, client, start_date, end_date, snapshot.snapshot_id
        )
        return {
            "status": "confirmed",
            "message": f"知识库已保存，共{snapshot.item_count}条。",
            "snapshot_id": snapshot.snapshot_id,
            "item_count": snapshot.item_count,
            "source_file_name": snapshot.source_file_name,
        }
    except KnowledgeBaseSnapshotError as exc:
        raise _request_error("KNOWLEDGE_BASE_INVALID", str(exc)) from None
    except UploadRequestError as exc:
        raise _request_error("INVALID_INPUT", str(exc)) from None
    except ReportCycleStoreError as exc:
        raise _request_error("CYCLE_NOT_READY", str(exc), status.HTTP_409_CONFLICT) from None
    finally:
        if knowledge_base_file is not None:
            await knowledge_base_file.close()
        if job_directory is not None:
            shutil.rmtree(job_directory, ignore_errors=True)


def _request_error(code: str, message: str, status_code: int = 400) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message})


def _remove_result(report_id: str, output_path: Path) -> None:
    _RESULT_FILES.pop(report_id, None)
    _AI_READ_RESULT_FILES.pop(report_id, None)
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
    if not is_supported_excel(upload.filename):
        raise UploadRequestError(f"{label}格式不正确，{UNSUPPORTED_EXCEL_MESSAGE}")
    return upload


def _safe_upload_name(filename: str, fallback: str) -> str:
    name = Path(filename.replace("\\", "/")).name.strip()
    return name or fallback


async def _save_upload(upload: UploadFile, destination: Path, label: str) -> None:
    total_size = 0
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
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


def _build_weekly_report_from_raw(
    call_detail_path: Path,
    service_ai_path: Path,
    ai_statistics_path: Path,
    previous_ai_read_path: Path,
    hot_intent_path: Path,
    knowledge_base_path: Path,
    new_questions: str | None,
    monthly_ai_month: str | None,
    monthly_ai_resolution_rate: str | None,
    output_path: Path,
    intermediate_directory: Path,
):
    return generate_weekly_report_from_raw(
        call_detail_excel=call_detail_path,
        service_ai_excel=service_ai_path,
        ai_statistics_excel=ai_statistics_path,
        previous_ai_read_excel=previous_ai_read_path,
        hot_intent_excel=hot_intent_path,
        knowledge_base_excel=knowledge_base_path,
        output_html=output_path,
        new_questions=new_questions,
        monthly_ai_month=monthly_ai_month,
        monthly_ai_resolution_rate=monthly_ai_resolution_rate,
        intermediate_directory=intermediate_directory,
    )


def _ai_read_filename(start_date: str, end_date: str) -> str:
    try:
        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)
    except (TypeError, ValueError) as exc:
        raise UploadRequestError("报告周期格式异常，无法生成本期AI读取数据文件名。") from exc
    return f"AI读取数据表（{start:%m.%d}-{end:%m.%d}）.xlsx"


def _retain_ai_read_workbook(
    pipeline_result,
    *,
    job_directory: Path,
    filename: str,
) -> Path:
    intermediate_files = pipeline_result.intermediate_files or {}
    source_path = intermediate_files.get("aiReadWorkbook")
    if source_path is None or not Path(source_path).is_file():
        raise UploadRequestError("本期AI读取数据表未生成，无法完成跨期数据保存。")
    destination = job_directory / filename
    Path(source_path).replace(destination)
    return destination


@router.post("/generate-from-cycle")
async def generate_from_cycle(request: GenerateFromCycleRequest) -> dict[str, object]:
    """Generate a report using only the three confirmed cycle modules."""

    job_directory: Path | None = None
    completed = False
    try:
        _cleanup_results()
        report_id = uuid4().hex
        job_directory = _TEMP_ROOT / report_id
        job_directory.mkdir(parents=True, exist_ok=False)
        output_path = job_directory / OUTPUT_FILENAME
        report_data_path = job_directory / "report-data.json"
        result = await run_in_threadpool(
            generate_weekly_report_from_cycle,
            request.client,
            request.start_date,
            request.end_date,
            output_path,
            output_report_data=report_data_path,
        )
        _RESULT_FILES[report_id] = output_path
        completed = True
        period = result.report_data["basicInfo"]["reportPeriod"]
        return {
            "status": "completed",
            "message": "周报生成完成",
            "client": request.client,
            "report_id": report_id,
            "file_name": OUTPUT_FILENAME,
            "open_url": f"/api/v1/weekly-report/open/{report_id}",
            "download_url": f"/api/v1/weekly-report/download/{report_id}",
            "report_period": {
                "start_date": period["startDate"],
                "end_date": period["endDate"],
                "display_text": period["displayText"],
            },
            "validation_checks": len(result.html_result.checks),
            "source_mode": "confirmed-cycle",
        }
    except CycleWeeklyReportError as exc:
        raise _request_error("CYCLE_NOT_READY", str(exc), status.HTTP_409_CONFLICT) from None
    except ReportHtmlGenerationError as exc:
        raise _request_error("HTML_GENERATION_FAILED", str(exc)) from None
    except HTTPException:
        raise
    except Exception:
        logger.exception("周期周报生成发生未预期异常")
        raise _request_error("INTERNAL_ERROR", "周期周报生成过程中出现异常，请稍后重试。", 500) from None
    finally:
        if job_directory is not None and not completed:
            shutil.rmtree(job_directory, ignore_errors=True)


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


@router.post("/generate-from-raw")
async def generate_from_raw(
    call_detail_file: Annotated[
        UploadFile | None, File(description="本期通话详单 Excel")
    ] = None,
    service_ai_file: Annotated[
        UploadFile | None, File(description="本期极联云+AI数据 Excel")
    ] = None,
    ai_statistics_file: Annotated[
        UploadFile | None, File(description="本期AI统计详情 Excel")
    ] = None,
    previous_ai_read_file: Annotated[
        UploadFile | None, File(description="上期AI读取数据表 Excel")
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
    monthly_ai_month: Annotated[
        str | None, Form(description="可选：月度AI解决率对应月份，YYYY-MM")
    ] = None,
    monthly_ai_resolution_rate: Annotated[
        str | None, Form(description="可选：月度AI解决率，例如75.3%")
    ] = None,
) -> dict[str, object]:
    """从本期原始数据一次生成HTML周报；旧的 /generate 入口继续保留。"""

    job_directory: Path | None = None
    completed = False
    uploads = (
        call_detail_file,
        service_ai_file,
        ai_statistics_file,
        previous_ai_read_file,
        hot_intent_file,
        knowledge_base_file,
    )
    try:
        _cleanup_results()
        validated_uploads = (
            (_validate_upload(call_detail_file, "本期通话详单Excel"), "call-detail", "本期通话详单Excel"),
            (_validate_upload(service_ai_file, "本期极联云+AI数据Excel"), "service-ai", "本期极联云+AI数据Excel"),
            (_validate_upload(ai_statistics_file, "本期AI统计详情Excel"), "ai-statistics", "本期AI统计详情Excel"),
            (_validate_upload(previous_ai_read_file, "上期AI读取数据表Excel"), "previous-ai-read", "上期AI读取数据表Excel"),
            (_validate_upload(hot_intent_file, "本期热门意图Excel"), "hot-intent", "本期热门意图Excel"),
            (_validate_upload(knowledge_base_file, "AI知识库全集Excel"), "knowledge-base", "AI知识库全集Excel"),
        )
        if new_questions is not None and len(new_questions) > MAX_NEW_QUESTIONS_CHARS:
            raise UploadRequestError("本期新增问题文本过长，请控制在50000个字符以内。")
        normalized_month = (monthly_ai_month or "").strip() or None
        normalized_rate = (monthly_ai_resolution_rate or "").strip() or None
        if bool(normalized_month) != bool(normalized_rate):
            raise UploadRequestError("请同时填写月份和月度AI解决率，或全部留空。")

        report_id = uuid4().hex
        job_directory = _TEMP_ROOT / report_id
        job_directory.mkdir(parents=True, exist_ok=False)
        saved_paths: list[Path] = []
        for upload, directory_name, label in validated_uploads:
            destination = job_directory / directory_name / _safe_upload_name(
                upload.filename or f"{directory_name}.xlsx", f"{directory_name}.xlsx"
            )
            await _save_upload(upload, destination, label)
            saved_paths.append(destination)

        output_path = job_directory / OUTPUT_FILENAME
        intermediate_directory = job_directory / "generated-data"
        pipeline_result = await run_in_threadpool(
            _build_weekly_report_from_raw,
            *saved_paths,
            new_questions,
            normalized_month,
            normalized_rate,
            output_path,
            intermediate_directory,
        )

        for source_path in saved_paths:
            source_path.unlink(missing_ok=True)
            source_path.parent.rmdir()

        period = pipeline_result.report_data["basicInfo"]["reportPeriod"]
        ai_read_file_name = _ai_read_filename(period["startDate"], period["endDate"])
        ai_read_path = _retain_ai_read_workbook(
            pipeline_result,
            job_directory=job_directory,
            filename=ai_read_file_name,
        )
        shutil.rmtree(intermediate_directory, ignore_errors=True)

        _RESULT_FILES[report_id] = output_path
        _AI_READ_RESULT_FILES[report_id] = ai_read_path
        completed = True
        return {
            "status": "completed",
            "message": "周报生成完成",
            "report_id": report_id,
            "file_name": OUTPUT_FILENAME,
            "open_url": f"/api/v1/weekly-report/open/{report_id}",
            "download_url": f"/api/v1/weekly-report/download/{report_id}",
            "ai_read_file_name": ai_read_file_name,
            "ai_read_download_url": f"/api/v1/weekly-report/download-ai-read/{report_id}",
            "report_period": {
                "start_date": period["startDate"],
                "end_date": period["endDate"],
                "display_text": period["displayText"],
            },
            "validation_checks": (
                pipeline_result.ai_read_validation["summary"]["passed"]
                + len(pipeline_result.report_data_checks)
                + len(pipeline_result.html_checks)
            ),
            "source_mode": "raw-data",
        }
    except UploadRequestError as exc:
        raise _request_error("INVALID_INPUT", str(exc)) from None
    except WeeklyReportPipelineError as exc:
        raise _request_error("RAW_PIPELINE_FAILED", str(exc)) from None
    except HTTPException:
        raise
    except Exception:
        logger.exception("原始数据周报生成发生未预期异常")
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


def _ai_read_result_path(report_id: str) -> Path:
    _cleanup_results()
    output_path = _AI_READ_RESULT_FILES.get(report_id)
    if output_path is None or not output_path.is_file():
        raise _request_error(
            "AI_READ_RESULT_NOT_FOUND",
            "未找到本次生成的AI读取数据表，可能服务已重启，请重新生成周报。",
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


@router.get("/download-ai-read/{report_id}")
async def download_ai_read_workbook(report_id: str) -> FileResponse:
    output_path = _ai_read_result_path(report_id)
    return FileResponse(
        output_path,
        media_type=XLSX_MEDIA_TYPE,
        filename=output_path.name,
        headers={"Cache-Control": "no-store"},
    )
