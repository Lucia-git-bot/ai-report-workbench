"""HTTP API for manually entered 本期新增问题 (Tongren weekly report).

The store root ``data/report_cycles`` only contains the weekly hospital cycles,
so this module is inherently Tongren-only.  No AI provider is used here.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.services.manual_new_questions_store import (
    ManualNewQuestionsStore,
    ManualQuestionError,
    split_pasted_questions,
)
from app.services.report_cycle_store import (
    ReportCycleNotFoundError,
    ReportCycleStore,
    ReportCycleStoreError,
)


router = APIRouter(prefix="/manual-issues", tags=["manual-issues"])
logger = logging.getLogger(__name__)

cycle_store = ReportCycleStore()
manual_store = ManualNewQuestionsStore(cycle_store)


class ManualQuestionsRequest(BaseModel):
    questions: str | None = None
    items: list[str] | None = None


class ManualQuestionUpdateRequest(BaseModel):
    questionText: str


def _request_error(code: str, message: str, status_code: int = 400) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message})


def _parse_period(start_date: str, end_date: str) -> tuple[date, date]:
    try:
        parsed_start = date.fromisoformat(str(start_date))
        parsed_end = date.fromisoformat(str(end_date))
    except ValueError:
        raise _request_error("INVALID_PERIOD", "报告周期必须使用YYYY-MM-DD格式。") from None
    if parsed_end < parsed_start:
        raise _request_error("INVALID_PERIOD", "报告周期结束日期不能早于开始日期。")
    return parsed_start, parsed_end


def _require_cycle(client: str, start: date, end: date) -> None:
    try:
        cycle_store.load_cycle(client, start, end, require_confirmed=False)
    except ReportCycleNotFoundError:
        raise _request_error(
            "CYCLE_NOT_FOUND",
            "未找到该客户的报告周期，请先完成并确认该周期的数据清洗。",
            404,
        ) from None
    except ReportCycleStoreError as exc:
        raise _request_error("CYCLE_READ_FAILED", str(exc), 409) from None


def _manual_response(client: str, start: date, end: date, payload: dict[str, Any]) -> dict[str, Any]:
    items = list(payload.get("items") or [])
    return {
        "status": "ok",
        "client": client,
        "reportPeriod": {
            "startDate": start.isoformat(),
            "endDate": end.isoformat(),
        },
        "count": len(items),
        "items": items,
        "confirmed": bool(payload.get("confirmedAt")) and bool(items),
        "confirmedAt": payload.get("confirmedAt"),
        "updatedAt": payload.get("updatedAt"),
    }


@router.get("/cycles")
async def list_cycles() -> dict[str, Any]:
    """Report cycles that manual questions can be attached to."""

    cycles: list[dict[str, Any]] = []
    try:
        for cycle in cycle_store.list_cycles(require_confirmed=False):
            cleaned = cycle.cleaned_data
            period = cleaned.get("reportPeriod") or {}
            cycles.append(
                {
                    "client": cleaned.get("client") or "",
                    "startDate": period.get("startDate"),
                    "endDate": period.get("endDate"),
                    "displayText": period.get("displayText") or "",
                    "cleanedDataStatus": cycle.status,
                }
            )
    except ReportCycleStoreError as exc:
        logger.exception("手动新增问题：周期列表读取失败")
        raise _request_error("CYCLE_LIST_FAILED", str(exc), 500) from None
    return {"status": "ok", "cycles": cycles, "manualSource": "local-file"}


@router.get("/{client}/{start_date}/{end_date}")
async def load_manual_questions(
    client: str, start_date: str, end_date: str
) -> dict[str, Any]:
    start, end = _parse_period(start_date, end_date)
    _require_cycle(client, start, end)
    try:
        payload = manual_store.load(client, start, end)
    except ManualQuestionError as exc:
        raise _request_error("MANUAL_QUESTIONS_INVALID", str(exc)) from None
    return _manual_response(client, start, end, payload)


@router.post("/{client}/{start_date}/{end_date}")
async def add_manual_questions(
    client: str, start_date: str, end_date: str, request: ManualQuestionsRequest
) -> dict[str, Any]:
    start, end = _parse_period(start_date, end_date)
    _require_cycle(client, start, end)
    questions = split_pasted_questions(request.items if request.items else request.questions)
    if not questions:
        # 没有新输入时：若本周期已有保存的问题，按「确认保存」处理，不报错。
        try:
            existing = manual_store.load(client, start, end)
        except ManualQuestionError as exc:
            raise _request_error("MANUAL_QUESTIONS_INVALID", str(exc)) from None
        if existing.get("items"):
            try:
                confirmed = manual_store.confirm(client, start, end)
            except ManualQuestionError as exc:
                raise _request_error("MANUAL_QUESTIONS_INVALID", str(exc)) from None
            response = _manual_response(client, start, end, confirmed)
            response["added"] = []
            response["addedCount"] = 0
            response["duplicates"] = []
            response["message"] = "已确认保存（本次没有新增问题）。"
            return response
        raise _request_error(
            "EMPTY_QUESTIONS", "请先点击「+ 自定义添加问题」并输入至少一条问题。"
        )
    try:
        result = manual_store.add(client, start, end, questions)
    except ManualQuestionError as exc:
        raise _request_error("MANUAL_QUESTIONS_INVALID", str(exc)) from None
    response = _manual_response(client, start, end, result["payload"])
    response["added"] = result["added"]
    response["addedCount"] = len(result["added"])
    response["duplicates"] = result["duplicates"]
    return response


@router.post("/{client}/{start_date}/{end_date}/confirm")
async def confirm_manual_questions(
    client: str, start_date: str, end_date: str
) -> dict[str, Any]:
    """确认该周期已保存的手动新增问题（周报「已确认（手动）」的直接入口）。"""

    start, end = _parse_period(start_date, end_date)
    _require_cycle(client, start, end)
    try:
        payload = manual_store.confirm(client, start, end)
    except ManualQuestionError as exc:
        raise _request_error("MANUAL_QUESTIONS_NOT_FOUND", str(exc)) from None
    response = _manual_response(client, start, end, payload)
    response["added"] = []
    response["addedCount"] = 0
    response["duplicates"] = []
    response["message"] = "已确认保存（本次没有新增问题）。"
    return response


@router.patch("/{client}/{start_date}/{end_date}/{item_id}")
async def update_manual_question(
    client: str,
    start_date: str,
    end_date: str,
    item_id: str,
    request: ManualQuestionUpdateRequest,
) -> dict[str, Any]:
    start, end = _parse_period(start_date, end_date)
    _require_cycle(client, start, end)
    try:
        payload = manual_store.update(
            client, start, end, item_id, request.questionText
        )
    except ManualQuestionError as exc:
        raise _request_error("MANUAL_QUESTION_UPDATE_FAILED", str(exc)) from None
    return _manual_response(client, start, end, payload)


@router.delete("/{client}/{start_date}/{end_date}/{item_id}")
async def delete_manual_question(
    client: str, start_date: str, end_date: str, item_id: str
) -> dict[str, Any]:
    start, end = _parse_period(start_date, end_date)
    _require_cycle(client, start, end)
    try:
        payload = manual_store.delete(client, start, end, item_id)
    except ManualQuestionError as exc:
        raise _request_error("MANUAL_QUESTION_DELETE_FAILED", str(exc)) from None
    return _manual_response(client, start, end, payload)


__all__ = [
    "ManualQuestionUpdateRequest",
    "ManualQuestionsRequest",
    "cycle_store",
    "manual_store",
    "router",
]
