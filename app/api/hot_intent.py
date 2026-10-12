from __future__ import annotations

import logging
import hashlib
import shutil
import tempfile
import time
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Mapping
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.config.clients import canonical_customer_id
from app.services.hot_intent import get_requirements
from app.services.hot_intent_processor import (
    HotIntentAnalysis,
    HotIntentProcessingError,
    WorkbookExportError,
    process_and_export,
)
from app.services.excel_exporter import WorkbookExportError as ScenicWorkbookExportError
from app.services.excel_compat import (
    UNSUPPORTED_EXCEL_MESSAGE,
    excel_suffix,
    is_supported_excel,
)
from app.services.hot_intent_engine_adapter import (
    SUPPORTED_ROUTES,
    UnsupportedIntentRouteError,
    analyze_and_export as analyze_scenic_and_export,
    to_workbench_response,
)
from app.services.intent_engine import IntentAnalysisError
from app.services.monthly_report_cycle_hot_intent import save_monthly_hot_intent_draft
from app.services.monthly_report_cycle_store import (
    MonthlyHotIntentConfirmedOverwriteError,
    MonthlyReportCycleStore,
    sanitize_source_file_name,
)
from app.services.report_cycle_hot_intent import (
    confirm_hot_intent,
    load_hot_intent,
    save_hot_intent_draft,
)
from app.services.report_cycle_store import (
    ReportCycleArtifactRecord,
    ReportCycleIntegrityError,
    ReportCycleNotConfirmedError,
    ReportCycleNotFoundError,
    ReportCycleStore,
    ReportCycleStoreError,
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
cycle_store = ReportCycleStore()
monthly_cycle_store = MonthlyReportCycleStore()
MONTHLY_CYCLE_ROUTES = frozenset({("kongtong", "monthly")})


class UploadRequestError(Exception):
    """可直接显示给用户的上传请求错误。"""


class ConfirmHotIntentRequest(BaseModel):
    client: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    customer_id: str | None = None
    report_type: str | None = None
    period_key: str | None = None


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


def _request_error(
    code: str, message: str, status_code: int = 400, **details: Any
) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message, **details},
    )


def _require_confirmed_monthly_cleaning(customer_id: str, period_key: str) -> None:
    try:
        monthly_cycle_store.load_data_cleaning(
            customer_id, period_key, require_confirmed=True
        )
    except (ReportCycleNotFoundError, ReportCycleNotConfirmedError, ReportCycleIntegrityError):
        raise _request_error(
            "CLEANED_DATA_NOT_CONFIRMED",
            "请先完成并确认该月份的数据清洗。",
            status.HTTP_409_CONFLICT,
        ) from None


def _load_confirmed_monthly_hot_intent(
    customer_id: str, period_key: str
) -> ReportCycleArtifactRecord:
    try:
        return monthly_cycle_store.load_hot_intent(
            customer_id, period_key, require_confirmed=True
        )
    except (ReportCycleNotFoundError, ReportCycleNotConfirmedError):
        raise _request_error(
            "HOT_INTENT_PREVIEW_REQUIRES_CONFIRMED",
            "仅已确认月份可以使用重新测试；请先完成并确认正式热门意图分析。",
            status.HTTP_409_CONFLICT,
        ) from None
    except ReportCycleIntegrityError as exc:
        raise _request_error(
            "HOT_INTENT_ARTIFACT_INVALID", str(exc), status.HTTP_409_CONFLICT
        ) from None


def _ensure_monthly_hot_intent_writable(customer_id: str, period_key: str) -> None:
    try:
        existing = monthly_cycle_store.load_hot_intent(
            customer_id, period_key, require_confirmed=False
        )
    except ReportCycleNotFoundError:
        return
    except ReportCycleIntegrityError as exc:
        raise _request_error(
            "HOT_INTENT_ARTIFACT_INVALID", str(exc), status.HTTP_409_CONFLICT
        ) from None
    if existing.status == "confirmed":
        raise _request_error(
            "HOT_INTENT_ALREADY_CONFIRMED",
            "该月份热门意图结果已确认；如需验证新文件，请使用重新测试。",
            status.HTTP_409_CONFLICT,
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


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_distinct_source_files(
    *,
    current_path: Path,
    previous_path: Path,
    current_name: str | None,
    previous_name: str | None,
) -> dict[str, Any]:
    """Refuse one workbook uploaded as both months and fingerprint the sources."""

    current_sha256 = _file_sha256(current_path)
    previous_sha256 = _file_sha256(previous_path)
    if current_sha256 == previous_sha256:
        raise _request_error(
            "SAME_SOURCE_FILE",
            "本月与上月使用了同一份文件（内容完全相同），已停止分析；请上传对应月份的两份文件。",
            status.HTTP_400_BAD_REQUEST,
            current_source={
                "name": sanitize_source_file_name(current_name),
                "sha256_prefix": current_sha256[:12],
            },
            previous_source={
                "name": sanitize_source_file_name(previous_name),
                "sha256_prefix": previous_sha256[:12],
            },
        )
    return {
        "currentSha256": current_sha256,
        "previousSha256": previous_sha256,
        "sameFile": False,
        "checkedAt": _utc_timestamp(),
    }


def _require_month_assertion(
    month_asserted: str | None,
    asserted_period_key: str | None,
    period_key: str,
) -> dict[str, Any]:
    """Require the operator's explicit month declaration for a new monthly run.

    The declaration is stored as-is; the system never claims that it verified the
    workbook's real data month.
    """

    asserted = str(month_asserted or "").strip().lower() in {"true", "1", "yes", "on"}
    declared = str(asserted_period_key or "").strip()
    if not asserted or declared != period_key:
        raise _request_error(
            "MONTH_ASSERTION_REQUIRED",
            "请先勾选并确认数据月份：本月上传文件属于所选报告月份，上月上传文件属于上一自然月。",
            status.HTTP_400_BAD_REQUEST,
            period_key=period_key,
            asserted_period_key=declared or None,
        )
    return {
        "declaredMonth": declared,
        "assertedAt": _utc_timestamp(),
        "source": "operator_checkbox",
    }


def _month_display(period_key: str) -> str:
    year, _, month = str(period_key or "").partition("-")
    return f"{year}年{int(month)}月" if year.isdigit() and month.isdigit() else str(period_key)


def _truthy_flag(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"true", "1", "yes", "on"}


def _check_historical_month_reuse(
    store: MonthlyReportCycleStore,
    *,
    customer_id: str,
    period_key: str,
    current_sha256: str,
    acknowledged: str | None,
) -> dict[str, Any]:
    """Detect that this 本月 workbook equals another confirmed month's 本月 file.

    A match is a risk signal, never a proven error: the run only proceeds after
    the operator explicitly acknowledges it, and both the hit and the
    acknowledgement are recorded in the new artifact's metadata.  The selected
    report month is never changed automatically.
    """

    matches = store.find_confirmed_current_source_matches(
        customer_id, sha256=current_sha256, exclude_period=period_key
    )
    checked_at = _utc_timestamp()
    if not matches:
        return {
            "checkedAt": checked_at,
            "currentSha256": current_sha256,
            "matchedMonths": [],
            "matches": [],
        }
    months = sorted({str(item["periodKey"]) for item in matches})
    if not _truthy_flag(acknowledged):
        raise _request_error(
            "HISTORICAL_MONTH_REUSE_SUSPECTED",
            "当前本月文件与"
            + "、".join(_month_display(month) for month in months)
            + "已确认的本月文件完全相同，请核实是否重复使用了历史月份数据。",
            status.HTTP_409_CONFLICT,
            period_key=period_key,
            matched_months=months,
            matched_sha256_prefix=current_sha256[:12],
        )
    return {
        "checkedAt": checked_at,
        "currentSha256": current_sha256,
        "matchedMonths": months,
        "matches": matches,
        "acknowledgedAt": _utc_timestamp(),
        "source": "operator_confirmation",
    }


def _number_for_json(value: Decimal) -> int | float:
    integral = value.to_integral_value()
    return int(integral) if value == integral else float(value)


def _analysis_response(
    analysis_id: str,
    analysis: HotIntentAnalysis,
    *,
    cycle_result: ReportCycleArtifactRecord | None = None,
) -> dict[str, object]:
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
    response: dict[str, object] = {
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
    if cycle_result is not None:
        response["cycle_binding"] = _cycle_binding(cycle_result)
    return response


def _cycle_binding(record: ReportCycleArtifactRecord) -> dict[str, object]:
    period = record.data["reportPeriod"]
    if record.data.get("reportType") == "monthly":
        return {
            "customer_id": record.data["customerId"],
            "report_type": "monthly",
            "period_key": period["periodKey"],
            "start_date": period["startDate"],
            "end_date": period["endDate"],
            "display_text": period["displayText"],
            "status": record.status,
            "confirmed_at": record.metadata["confirmedAt"],
        }
    return {
        "client": record.data["client"],
        "start_date": period["startDate"],
        "end_date": period["endDate"],
        "display_text": period["displayText"],
        "status": record.status,
        "confirmed_at": record.metadata["confirmedAt"],
    }


def _stored_result_response(record: ReportCycleArtifactRecord) -> dict[str, object]:
    hot = record.data["hotIntents"]
    source_rows = hot.get("displayIntents") or hot["top20"]
    rows = [
        {
            "rank": item["rank"],
            "intent_name": item["intentName"],
            "hit_count": item["hitCount"],
            "share": item["share"],
            "share_display": f"{float(item['share']):.2%}",
            "rank_change": item["rankChange"].get("displayText")
            if isinstance(item.get("rankChange"), Mapping)
            else item.get("rankChange"),
        }
        for item in source_rows
    ]
    top = rows[0] if rows else None
    return {
        "status": record.status,
        "message": "已读取本周期热门意图结果。",
        "report_period": record.data["reportPeriod"]["displayText"],
        "summary": {
            "total_hit_count": hot["totalHitCount"],
            "intent_count": hot["totalValidIntentCount"],
            "top_intent": (
                {"intent_name": top["intent_name"], "hit_count": top["hit_count"]}
                if top else None
            ),
        },
        "top_twenty": rows,
        "cycle_binding": _cycle_binding(record),
    }


@router.get("/requirements")
async def requirements() -> dict[str, object]:
    return get_requirements()


def _preview_analysis_response(
    analysis_id: str,
    analysis: Mapping[str, object],
    *,
    official: ReportCycleArtifactRecord,
) -> dict[str, object]:
    """Return an isolated test result without representing it as a stored artifact."""

    response = dict(analysis)
    response.update({
        "status": "preview",
        "preview": True,
        "persisted": False,
        "message": "测试分析完成；本结果不会保存或覆盖正式热门意图结果。",
        "analysis_id": analysis_id,
        "download_url": f"/api/v1/hot-intent/download/{analysis_id}",
        "official_artifact": {
            "status": official.status,
            "confirmed_at": official.metadata["confirmedAt"],
            "data_sha256": official.metadata["dataSha256"],
        },
    })
    return response


@router.get("/report-cycles")
async def report_cycles() -> dict[str, Any]:
    try:
        items = []
        for cycle in cycle_store.list_cycles(require_confirmed=True):
            cleaned = cycle.cleaned_data
            period = cleaned["reportPeriod"]
            statuses = cycle_store.module_statuses(
                cleaned["client"],
                date.fromisoformat(period["startDate"]),
                date.fromisoformat(period["endDate"]),
            )
            items.append({
                "client": cleaned["client"],
                "start_date": period["startDate"],
                "end_date": period["endDate"],
                "display_text": period["displayText"],
                "cleaned_data_status": statuses["cleanedData"],
                "hot_intent_status": statuses["hotIntent"],
            })
        return {"cycles": items}
    except ReportCycleStoreError:
        logger.exception("报告周期列表读取失败")
        raise _request_error(
            "CYCLE_LIST_FAILED", "报告周期列表读取失败，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None


@router.get("/cycle/{client}/{start_date}/{end_date}")
async def cycle_result(client: str, start_date: date, end_date: date) -> dict[str, object]:
    try:
        cycle_store.load_cycle(client, start_date, end_date, require_confirmed=True)
        try:
            record = load_hot_intent(
                client, start_date, end_date, store=cycle_store, require_confirmed=False
            )
        except ReportCycleNotFoundError:
            return {
                "status": "missing",
                "message": "该报告周期尚未分析热门意图。",
                "cycle_binding": {
                    "client": client,
                    "start_date": start_date.isoformat(),
                    "end_date": end_date.isoformat(),
                    "status": "missing",
                    "confirmed_at": None,
                },
            }
        return _stored_result_response(record)
    except ReportCycleNotConfirmedError:
        raise _request_error(
            "CLEANED_DATA_NOT_CONFIRMED", "请先完成并确认本周期的数据清洗。",
            status.HTTP_409_CONFLICT,
        ) from None
    except ReportCycleNotFoundError:
        raise _request_error(
            "CYCLE_NOT_FOUND", "未找到指定的报告周期。", status.HTTP_404_NOT_FOUND
        ) from None
    except ReportCycleStoreError:
        logger.exception("热门意图周期结果读取失败")
        raise _request_error(
            "CYCLE_READ_FAILED", "热门意图周期结果读取失败，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None


@router.get("/monthly-cycle/{customer_id}/{period_key}")
async def monthly_cycle_result(customer_id: str, period_key: str) -> dict[str, object]:
    canonical_id = canonical_customer_id(customer_id)
    if (canonical_id, "monthly") not in MONTHLY_CYCLE_ROUTES:
        raise _request_error("MONTHLY_CYCLE_NOT_ENABLED", "当前客户尚未启用月报周期。")
    try:
        record = monthly_cycle_store.load_hot_intent(
            canonical_id, period_key, require_confirmed=False
        )
        return _stored_result_response(record)
    except ReportCycleNotFoundError:
        return {
            "status": "missing",
            "message": "该月报周期尚未分析热门意图。",
            "cycle_binding": {
                "customer_id": canonical_id,
                "report_type": "monthly",
                "period_key": period_key,
                "status": "missing",
                "confirmed_at": None,
            },
        }
    except ReportCycleIntegrityError as exc:
        raise _request_error("CYCLE_DATA_INVALID", str(exc), status.HTTP_409_CONFLICT) from None
    except ReportCycleStoreError:
        logger.exception("月报热门意图周期结果读取失败")
        raise _request_error(
            "CYCLE_READ_FAILED", "月报热门意图周期结果读取失败，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None


@router.post("/confirm")
async def confirm_cycle_result(request: ConfirmHotIntentRequest) -> dict[str, object]:
    try:
        normalized_report_type = (request.report_type or "weekly").strip().lower()
        if normalized_report_type == "monthly":
            canonical_id = canonical_customer_id(request.customer_id or "")
            if (canonical_id, normalized_report_type) not in MONTHLY_CYCLE_ROUTES:
                raise UploadRequestError("当前客户尚未启用月报周期。")
            if not request.period_key:
                raise UploadRequestError("请选择报告月份。")
            record = monthly_cycle_store.confirm_hot_intent(canonical_id, request.period_key)
            response = _stored_result_response(record)
            response["message"] = "热门意图结果已确认。"
            return response
        if request.client is None or request.start_date is None or request.end_date is None:
            raise UploadRequestError("请选择报告周期。")
        cycle_store.load_cycle(
            request.client, request.start_date, request.end_date, require_confirmed=True
        )
        record = confirm_hot_intent(
            request.client,
            request.start_date,
            request.end_date,
            store=cycle_store,
        )
        response = _stored_result_response(record)
        response["message"] = "热门意图结果已确认。"
        return response
    except UploadRequestError as exc:
        raise _request_error("INVALID_INPUT", str(exc)) from None
    except ReportCycleNotConfirmedError:
        raise _request_error(
            "CLEANED_DATA_NOT_CONFIRMED", "请先完成并确认本周期的数据清洗。",
            status.HTTP_409_CONFLICT,
        ) from None
    except ReportCycleNotFoundError:
        raise _request_error(
            "RESULT_NOT_FOUND", "未找到该报告周期的热门意图待确认结果。",
            status.HTTP_404_NOT_FOUND,
        ) from None
    except ReportCycleIntegrityError as exc:
        raise _request_error("RESULT_NOT_DRAFT", str(exc), status.HTTP_409_CONFLICT) from None
    except ReportCycleStoreError:
        logger.exception("热门意图周期结果确认失败")
        raise _request_error(
            "CYCLE_CONFIRM_FAILED", "热门意图结果确认失败，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None


@router.post("/preview")
async def preview_monthly_hot_intent(
    current_file: Annotated[UploadFile | None, File(description="本月 Excel")] = None,
    previous_file: Annotated[UploadFile | None, File(description="上月 Excel")] = None,
    customer_id: Annotated[str | None, Form(description="工作台客户ID")] = None,
    report_type: Annotated[str | None, Form(description="报告类型")] = None,
    period_key: Annotated[str | None, Form(description="月报月份，YYYY-MM")] = None,
) -> dict[str, object]:
    """Run the scenic analyzer while leaving the confirmed artifact untouched."""

    job_directory: Path | None = None
    completed = False
    try:
        _cleanup_results()
        canonical_id = canonical_customer_id(customer_id or "")
        normalized_report_type = (report_type or "").strip().lower()
        if (canonical_id, normalized_report_type) not in MONTHLY_CYCLE_ROUTES:
            raise UploadRequestError("当前客户与报告类型尚未接入热门意图重新测试。")
        normalized_period = (period_key or "").strip()
        if not normalized_period:
            raise UploadRequestError("请选择报告月份。")
        _require_confirmed_monthly_cleaning(canonical_id, normalized_period)
        official = _load_confirmed_monthly_hot_intent(canonical_id, normalized_period)

        current_upload = _validate_upload(current_file, "本月")
        previous_upload = _validate_upload(previous_file, "上月")

        analysis_id = uuid4().hex
        job_directory = _TEMP_ROOT / analysis_id
        job_directory.mkdir(parents=True, exist_ok=False)
        current_path = job_directory / f"current{excel_suffix(current_upload.filename or '')}"
        previous_path = job_directory / f"previous{excel_suffix(previous_upload.filename or '')}"
        await _save_upload(current_upload, current_path, "本月")
        await _save_upload(previous_upload, previous_path, "上月")
        # 重新测试同样拦截“本月=上月同一文件”，但绝不写入或修改正式结果。
        _verify_distinct_source_files(
            current_path=current_path,
            previous_path=previous_path,
            current_name=current_upload.filename,
            previous_name=previous_upload.filename,
        )

        scenic_result, output_path = await run_in_threadpool(
            analyze_scenic_and_export,
            current_path,
            previous_path,
            customer_id=canonical_id,
            report_type=normalized_report_type,
            period_key=normalized_period,
            output_directory=job_directory,
            current_filename=current_upload.filename,
        )
        current_path.unlink(missing_ok=True)
        previous_path.unlink(missing_ok=True)
        _RESULT_FILES[analysis_id] = output_path
        completed = True
        return _preview_analysis_response(
            analysis_id, to_workbench_response(scenic_result), official=official
        )
    except UploadRequestError as exc:
        raise _request_error("INVALID_INPUT", str(exc)) from None
    except HTTPException:
        raise
    except (IntentAnalysisError, UnsupportedIntentRouteError) as exc:
        raise _request_error("PROCESSING_FAILED", str(exc)) from None
    except ReportCycleIntegrityError as exc:
        raise _request_error("CYCLE_DATA_INVALID", str(exc), status.HTTP_409_CONFLICT) from None
    except ReportCycleStoreError:
        logger.exception("热门意图重新测试读取正式结果失败")
        raise _request_error(
            "CYCLE_READ_FAILED", "正式热门意图结果无法读取，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None
    except Exception:
        logger.exception("热门意图重新测试发生未预期异常")
        raise _request_error(
            "INTERNAL_ERROR",
            "重新测试过程中出现异常，请检查文件后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None
    finally:
        for upload in (current_file, previous_file):
            if upload is not None:
                await upload.close()
        if job_directory is not None and not completed:
            shutil.rmtree(job_directory, ignore_errors=True)


@router.post("/analyze")
async def analyze(
    current_file: Annotated[UploadFile | None, File(description="本期 Excel")] = None,
    previous_file: Annotated[UploadFile | None, File(description="上期 Excel")] = None,
    start_date: Annotated[str | None, Form(description="本期开始日期，YYYY-MM-DD")] = None,
    end_date: Annotated[str | None, Form(description="本期结束日期，YYYY-MM-DD")] = None,
    client: Annotated[str | None, Form(description="绑定的报告周期客户")] = None,
    customer_id: Annotated[str | None, Form(description="工作台客户ID")] = None,
    report_type: Annotated[str | None, Form(description="报告类型")] = None,
    period_key: Annotated[str | None, Form(description="月报月份，YYYY-MM")] = None,
    month_asserted: Annotated[
        str | None, Form(description="月份人工确认标记（true/false）")
    ] = None,
    asserted_period_key: Annotated[
        str | None, Form(description="人工确认的报告月份，YYYY-MM")
    ] = None,
    reused_file_acknowledged: Annotated[
        str | None, Form(description="跨月份重复文件二次确认（true/false）")
    ] = None,
) -> dict[str, object]:
    job_directory: Path | None = None
    completed = False
    try:
        _cleanup_results()
        canonical_id = canonical_customer_id(customer_id or "tongren-hospital")
        normalized_report_type = (report_type or "weekly").strip().lower()
        route = (canonical_id, normalized_report_type)
        is_scenic_monthly = route in SUPPORTED_ROUTES
        if route != ("tongren-hospital", "weekly") and not is_scenic_monthly:
            raise UploadRequestError("当前客户与报告类型尚未接入热门意图分析。")
        if is_scenic_monthly and not (period_key or "").strip():
            raise UploadRequestError("请选择报告月份。")
        month_assertion: dict[str, Any] | None = None
        if route in MONTHLY_CYCLE_ROUTES:
            normalized_period = (period_key or "").strip()
            _require_confirmed_monthly_cleaning(canonical_id, normalized_period)
            _ensure_monthly_hot_intent_writable(canonical_id, normalized_period)
            # 月份人工确认：未确认、标记为假、或确认月份与请求月份不一致一律拒绝。
            month_assertion = _require_month_assertion(
                month_asserted, asserted_period_key, normalized_period
            )

        current_label = "本月" if is_scenic_monthly else "本期"
        previous_label = "上月" if is_scenic_monthly else "上期"
        current_upload = _validate_upload(current_file, current_label)
        previous_upload = _validate_upload(previous_file, previous_label)
        parsed_start = parsed_end = None
        normalized_client = None
        if not is_scenic_monthly:
            parsed_start = _parse_date(start_date, "开始日期")
            parsed_end = _parse_date(end_date, "结束日期")
            if parsed_start > parsed_end:
                raise UploadRequestError("开始日期不能晚于结束日期，请重新选择报告周期。")
            normalized_client = (client or "").strip() or None
            if client is not None and normalized_client is None:
                raise UploadRequestError("报告周期客户不能为空。")
            if normalized_client is not None:
                try:
                    cycle_store.load_cycle(
                        normalized_client, parsed_start, parsed_end, require_confirmed=True
                    )
                except ReportCycleNotConfirmedError:
                    raise _request_error(
                        "CLEANED_DATA_NOT_CONFIRMED", "请先完成并确认本周期的数据清洗。",
                        status.HTTP_409_CONFLICT,
                    ) from None
                except ReportCycleNotFoundError:
                    raise _request_error(
                        "CYCLE_NOT_FOUND", "未找到指定的报告周期，请重新选择。",
                        status.HTTP_404_NOT_FOUND,
                    ) from None

        analysis_id = uuid4().hex
        job_directory = _TEMP_ROOT / analysis_id
        job_directory.mkdir(parents=True, exist_ok=False)
        current_path = job_directory / f"current{excel_suffix(current_upload.filename or '')}"
        previous_path = job_directory / f"previous{excel_suffix(previous_upload.filename or '')}"
        output_path = job_directory / OUTPUT_FILENAME

        await _save_upload(current_upload, current_path, current_label)
        current_uploaded_at = _utc_timestamp()
        await _save_upload(previous_upload, previous_path, previous_label)
        previous_uploaded_at = _utc_timestamp()
        source_checks: dict[str, Any] | None = None
        historical_source_check: dict[str, Any] | None = None
        if route in MONTHLY_CYCLE_ROUTES:
            # 跨月份防错：同一份文件不得同时作为本月与上月。仅作用于会写入正式
            # 月报工件的流程（崆峒胜境月报），周报与其他客户的月度分析保持原行为。
            source_checks = _verify_distinct_source_files(
                current_path=current_path,
                previous_path=previous_path,
                current_name=current_upload.filename,
                previous_name=previous_upload.filename,
            )
            # 第三道防错：本月文件是否与同客户其他“已确认月份”的本月文件完全相同
            # （命中只提示风险，需操作人二次确认后才允许继续；不会自动改月份）。
            historical_source_check = _check_historical_month_reuse(
                monthly_cycle_store,
                customer_id=canonical_id,
                period_key=normalized_period,
                current_sha256=str(source_checks["currentSha256"]),
                acknowledged=reused_file_acknowledged,
            )

        if is_scenic_monthly:
            scenic_result, output_path = await run_in_threadpool(
                analyze_scenic_and_export,
                current_path,
                previous_path,
                customer_id=canonical_id,
                report_type=normalized_report_type,
                period_key=(period_key or "").strip(),
                output_directory=job_directory,
                current_filename=current_upload.filename,
            )
            response = to_workbench_response(scenic_result)
            response.update({
                "status": "completed",
                "message": "分析完成",
                "analysis_id": analysis_id,
                "download_url": f"/api/v1/hot-intent/download/{analysis_id}",
            })
            if route in MONTHLY_CYCLE_ROUTES:
                monthly_result = await run_in_threadpool(
                    save_monthly_hot_intent_draft,
                    scenic_result,
                    customer_id=canonical_id,
                    period_key=(period_key or "").strip(),
                    store=monthly_cycle_store,
                    current_source=current_path,
                    previous_source=previous_path,
                    current_original_name=current_upload.filename,
                    previous_original_name=previous_upload.filename,
                    current_uploaded_at=current_uploaded_at,
                    previous_uploaded_at=previous_uploaded_at,
                    source_checks=source_checks,
                    month_assertion=month_assertion,
                    historical_source_check=historical_source_check,
                )
                response["cycle_binding"] = _cycle_binding(monthly_result)
        else:
            assert parsed_start is not None and parsed_end is not None
            report_period = _format_report_period(parsed_start, parsed_end)
            analysis = await run_in_threadpool(
                process_and_export,
                current_path,
                previous_path,
                report_period,
                output_path,
            )

            cycle_result = None
            if normalized_client is not None:
                cycle_result = await run_in_threadpool(
                    save_hot_intent_draft,
                    analysis,
                    client=normalized_client,
                    start_date=parsed_start,
                    end_date=parsed_end,
                    store=cycle_store,
                    current_source=current_path,
                    previous_source=previous_path,
                )
            response = _analysis_response(analysis_id, analysis, cycle_result=cycle_result)

        current_path.unlink(missing_ok=True)
        previous_path.unlink(missing_ok=True)
        _RESULT_FILES[analysis_id] = output_path
        completed = True
        return response
    except UploadRequestError as exc:
        raise _request_error("INVALID_INPUT", str(exc)) from None
    except WorkbookExportError:
        logger.exception("热门意图结果Excel生成失败")
        raise _request_error(
            "EXPORT_FAILED",
            "结果Excel生成失败，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None
    except ScenicWorkbookExportError:
        logger.exception("景区热门意图结果Excel生成失败")
        raise _request_error(
            "EXPORT_FAILED",
            "结果Excel生成失败，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None
    except (IntentAnalysisError, UnsupportedIntentRouteError) as exc:
        raise _request_error("PROCESSING_FAILED", str(exc)) from None
    except HotIntentProcessingError as exc:
        raise _request_error("PROCESSING_FAILED", str(exc)) from None
    except ReportCycleIntegrityError as exc:
        raise _request_error("CYCLE_DATA_INVALID", str(exc), status.HTTP_409_CONFLICT) from None
    except MonthlyHotIntentConfirmedOverwriteError:
        raise _request_error(
            "HOT_INTENT_ALREADY_CONFIRMED",
            "该月份热门意图结果已确认；如需验证新文件，请使用重新测试。",
            status.HTTP_409_CONFLICT,
        ) from None
    except ReportCycleStoreError:
        logger.exception("热门意图结果保存到报告周期失败")
        raise _request_error(
            "CYCLE_SAVE_FAILED", "热门意图结果无法保存到报告周期，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None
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
        filename=output_path.name,
    )
