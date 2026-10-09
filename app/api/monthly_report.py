"""HTTP layer for the Kongtong monthly-report generation workflow.

This module is a thin boundary over the already-validated services:
``generate_kongtong_monthly_report`` (aggregation + template rendering) and
``app.services.kongtong_monthly_reports`` (report directory and master
management).  It never re-implements report rules and never calls the upstream
AI modules: generation only reads confirmed formal artifacts.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.config.clients import canonical_customer_id
from app.services.kongtong_monthly_report_generator import (
    KongtongMonthlyReportGenerationError,
    generate_kongtong_monthly_report,
)
from app.services.kongtong_monthly_reports import (
    KongtongMonthlyReportFileError,
    generated_report_path,
    list_available_periods,
    month_label,
    reports_directory,
    save_master_html,
    store_generated_report,
    template_status,
)
from app.services.monthly_report_cycle_store import (
    MonthlyReportCycleStore,
    normalize_period_key,
)
from app.services.report_cycle_store import (
    ReportCycleIntegrityError,
    ReportCycleNotFoundError,
    ReportCycleStoreError,
)


router = APIRouter(prefix="/monthly-report", tags=["monthly-report"])
logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
HTML_SUFFIXES = frozenset({".html", ".htm"})
MONTHLY_REPORT_ROUTES = frozenset({("kongtong", "monthly")})
monthly_report_store = MonthlyReportCycleStore()


class GenerateMonthlyReportRequest(BaseModel):
    customer_id: str
    period_key: str


def _request_error(
    code: str, message: str, status_code: int = 400, **details: Any
) -> HTTPException:
    return HTTPException(
        status_code=status_code, detail={"code": code, "message": message, **details}
    )


def _validate_context(customer_id: object, period_key: object) -> tuple[str, str]:
    canonical_id = canonical_customer_id(str(customer_id or ""))
    if (canonical_id, "monthly") not in MONTHLY_REPORT_ROUTES:
        raise _request_error(
            "UNSUPPORTED_MONTHLY_REPORT",
            "月报生成当前仅支持崆峒胜境月报。",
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


def _module_state(loader, customer_id: str, period_key: str) -> dict[str, Any]:
    try:
        record = loader(customer_id, period_key, require_confirmed=False)
    except ReportCycleNotFoundError:
        return {"exists": False, "status": "missing", "confirmed_at": None}
    except ReportCycleIntegrityError as exc:
        return {"exists": True, "status": "error", "confirmed_at": None, "error": str(exc)}
    return {
        "exists": True,
        "status": record.status,
        "confirmed_at": record.metadata.get("confirmedAt"),
        "updated_at": record.metadata.get("updatedAt"),
    }


def _unknown_issue_state(customer_id: str, period_key: str) -> dict[str, Any]:
    state: dict[str, Any] = {
        "stage_a_status": "missing",
        "stage_a_confirmed_at": None,
        "final_status": "missing",
        "final_source": None,
        "final_confirmed_at": None,
    }
    try:
        stage_a = monthly_report_store.load_unknown_issue_stage_a(
            customer_id, period_key, require_confirmed=False
        )
        state["stage_a_status"] = stage_a.status
        state["stage_a_confirmed_at"] = stage_a.metadata.get("confirmedAt")
    except ReportCycleNotFoundError:
        pass
    except ReportCycleIntegrityError as exc:
        state["stage_a_status"] = "error"
        state["stage_a_error"] = str(exc)
    for source, loader in (
        ("ai_analysis", monthly_report_store.load_unknown_issue_final),
        ("excel_import", monthly_report_store.load_unknown_issue_final_excel),
    ):
        try:
            record = loader(customer_id, period_key, require_confirmed=False)
        except ReportCycleNotFoundError:
            continue
        except ReportCycleIntegrityError as exc:
            state["final_status"] = "error"
            state["final_error"] = str(exc)
            continue
        if state["final_source"] is None or record.status == "confirmed":
            state["final_status"] = record.status
            state["final_source"] = source
            state["final_confirmed_at"] = record.metadata.get("confirmedAt")
    return state


def _readiness_payload(customer_id: str, period_key: str) -> dict[str, Any]:
    cleaning = _module_state(
        monthly_report_store.load_data_cleaning, customer_id, period_key
    )
    hot_intent = _module_state(
        monthly_report_store.load_hot_intent, customer_id, period_key
    )
    unknown_issue = _unknown_issue_state(customer_id, period_key)
    template = template_status(customer_id, period_key)
    blocking: list[str] = []
    if cleaning["status"] != "confirmed":
        blocking.append("data_cleaning")
    if hot_intent["status"] != "confirmed":
        blocking.append("hot_intent")
    if unknown_issue["final_status"] != "confirmed":
        blocking.append("unknown_issue")
    if not template["validated"]:
        blocking.append("previous_month_template")
    return {
        "status": "ok",
        "customer_id": customer_id,
        "period_key": period_key,
        "period_display": month_label(period_key),
        "modules": {
            "data_cleaning": cleaning,
            "hot_intent": hot_intent,
            "unknown_issue": unknown_issue,
        },
        "template": template,
        "ready": not blocking,
        "blocking": blocking,
        "generated_report_exists": generated_report_path(customer_id, period_key).is_file(),
    }


@router.get("/periods")
async def list_periods(customer_id: str = Query(description="客户ID")) -> dict[str, Any]:
    """Available report periods for the customer, newest first."""

    canonical_id = canonical_customer_id(customer_id)
    if (canonical_id, "monthly") not in MONTHLY_REPORT_ROUTES:
        raise _request_error(
            "UNSUPPORTED_MONTHLY_REPORT", "月报生成当前仅支持崆峒胜境月报。"
        )
    periods = list_available_periods(canonical_id)
    return {
        "status": "ok",
        "customer_id": canonical_id,
        "periods": [
            {
                "period_key": period,
                "period_display": month_label(period),
                "report_generated": generated_report_path(canonical_id, period).is_file(),
            }
            for period in periods
        ],
    }


@router.get("/status/{customer_id}/{period_key}")
async def monthly_report_status(
    customer_id: str, period_key: str
) -> dict[str, Any]:
    canonical_id, normalized_period = _validate_context(customer_id, period_key)
    try:
        return _readiness_payload(canonical_id, normalized_period)
    except ReportCycleStoreError:
        logger.exception("崆峒月报数据准备状态读取失败")
        raise _request_error(
            "MONTHLY_REPORT_STATUS_FAILED",
            "月报数据准备状态无法读取，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None


@router.get("/template/{customer_id}/{period_key}")
async def monthly_report_template(
    customer_id: str, period_key: str
) -> dict[str, Any]:
    canonical_id, normalized_period = _validate_context(customer_id, period_key)
    return {
        "status": "ok",
        "customer_id": canonical_id,
        "period_key": normalized_period,
        "template": template_status(canonical_id, normalized_period),
    }


@router.post("/template")
async def upload_monthly_report_template(
    customer_id: Annotated[str, Form(description="客户ID")],
    period_key: Annotated[str, Form(description="待生成月份，YYYY-MM")],
    master_file: Annotated[
        UploadFile | None, File(description="上月最终HTML母版")
    ] = None,
) -> dict[str, Any]:
    """Upload the previous-month finalized HTML as the fixed master."""

    canonical_id, normalized_period = _validate_context(customer_id, period_key)
    upload = master_file
    if upload is None or not upload.filename:
        raise _request_error("INVALID_INPUT", "请选择上月最终HTML母版文件。")
    if Path(upload.filename).suffix.lower() not in HTML_SUFFIXES:
        raise _request_error("INVALID_INPUT", "母版文件必须是 HTML 文件。")
    try:
        content = await upload.read()
    except OSError:
        raise _request_error("INVALID_INPUT", "母版文件读取失败，请重新选择。") from None
    if not content:
        raise _request_error("INVALID_INPUT", "母版文件为空。")
    if len(content) > MAX_UPLOAD_BYTES:
        raise _request_error("INVALID_INPUT", "母版文件不能超过50 MB。")
    try:
        saved = await run_in_threadpool(
            save_master_html, canonical_id, normalized_period, content
        )
    except KongtongMonthlyReportFileError as exc:
        raise _request_error("TEMPLATE_INVALID", str(exc)) from None
    return {
        "status": "ok",
        "message": "上月母版已保存并通过结构校验。",
        "customer_id": canonical_id,
        "period_key": normalized_period,
        "template": template_status(canonical_id, normalized_period),
        "saved": saved,
    }


@router.post("/generate")
async def generate_monthly_report(
    request: GenerateMonthlyReportRequest,
) -> dict[str, Any]:
    canonical_id, normalized_period = _validate_context(
        request.customer_id, request.period_key
    )
    directory = reports_directory(canonical_id)
    directory.mkdir(parents=True, exist_ok=True)
    final_name = generated_report_path(canonical_id, normalized_period).name
    temporary = directory / f".{final_name}.{uuid4().hex}.tmp.html"
    try:
        result = await run_in_threadpool(
            generate_kongtong_monthly_report,
            customer_id=canonical_id,
            period_key=normalized_period,
            reports_directory=directory,
            output_path=temporary,
            store=monthly_report_store,
        )
        target = await run_in_threadpool(
            store_generated_report,
            canonical_id,
            normalized_period,
            temporary.read_bytes(),
        )
    except KongtongMonthlyReportGenerationError as exc:
        temporary.unlink(missing_ok=True)
        http_status = (
            status.HTTP_409_CONFLICT
            if exc.code
            in {
                "DEPENDENCY_NOT_FOUND",
                "DEPENDENCY_NOT_CONFIRMED",
                "PREVIOUS_HTML_NOT_FOUND",
                "OUTPUT_ALREADY_EXISTS",
                "UNSUPPORTED_CUSTOMER",
            }
            else status.HTTP_422_UNPROCESSABLE_ENTITY
        )
        raise _request_error(
            exc.code, str(exc), http_status, source=exc.source
        ) from None
    except (OSError, ReportCycleStoreError):
        temporary.unlink(missing_ok=True)
        logger.exception("崆峒月报生成写入失败")
        raise _request_error(
            "OUTPUT_WRITE_FAILED",
            "月报文件无法保存，请稍后重试。",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None
    finally:
        temporary.unlink(missing_ok=True)
    report_data = result.get("report_data") or {}
    return {
        "status": "ok",
        "message": "月报生成完成。",
        "customer_id": canonical_id,
        "period_key": normalized_period,
        "period_display": month_label(normalized_period),
        "template_month": result.get("template_month"),
        "template_file_name": result["source_artifacts"]["previous_html"]["file_name"],
        "output_file_name": target.name,
        "output_sha256": result.get("output_sha256"),
        "validation": result.get("validation"),
        "source_artifacts": result.get("source_artifacts"),
        "summary": {
            "inbound_total_calls": (report_data.get("inbound") or {}).get("monthly", {}).get("total_calls"),
            "outbound_total_calls": (report_data.get("outbound") or {}).get("monthly", {}).get("total_calls"),
            "ai_connected_sessions": (report_data.get("ai") or {}).get("monthly", {}).get("connected_sessions"),
            "im_total_sessions": (report_data.get("im") or {}).get("monthly", {}).get("total_sessions"),
            "hot_intent_valid_count": (report_data.get("hot_intent") or {}).get("valid_intent_count"),
            "unknown_issue_count": (report_data.get("unknown_issue") or {}).get("count"),
        },
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "open_url": f"/api/v1/monthly-report/open/{canonical_id}/{normalized_period}",
        "download_url": f"/api/v1/monthly-report/download/{canonical_id}/{normalized_period}",
    }


@router.get("/open/{customer_id}/{period_key}")
async def open_monthly_report(customer_id: str, period_key: str) -> FileResponse:
    canonical_id, normalized_period = _validate_context(customer_id, period_key)
    path = generated_report_path(canonical_id, normalized_period)
    if not path.is_file():
        raise _request_error(
            "MONTHLY_REPORT_NOT_FOUND",
            "该月份尚未生成月报HTML。",
            status.HTTP_404_NOT_FOUND,
        )
    return FileResponse(path, media_type="text/html")


@router.get("/download/{customer_id}/{period_key}")
async def download_monthly_report(customer_id: str, period_key: str) -> FileResponse:
    canonical_id, normalized_period = _validate_context(customer_id, period_key)
    path = generated_report_path(canonical_id, normalized_period)
    if not path.is_file():
        raise _request_error(
            "MONTHLY_REPORT_NOT_FOUND",
            "该月份尚未生成月报HTML。",
            status.HTTP_404_NOT_FOUND,
        )
    return FileResponse(
        path, media_type="text/html", filename=path.name
    )


__all__ = [
    "MONTHLY_REPORT_ROUTES",
    "generate_monthly_report",
    "monthly_report_store",
    "router",
]
