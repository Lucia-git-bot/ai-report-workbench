from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.hot_intent import router as hot_intent_router
from app.api.manual_issues import router as manual_issues_router
from app.api.monthly_data_cleaning import router as monthly_data_cleaning_router
from app.api.monthly_report import router as monthly_report_router
from app.api.monthly_unknown_issue import router as monthly_unknown_issue_router
from app.api.report_cycle import router as report_cycle_router
from app.api.unknown_issue import router as unknown_issue_router
from app.api.weekly_report import router as weekly_report_router


BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(
    title="AI 报告工作台",
    description="本地优先的 AI 报告工作台 MVP",
    version="0.1.0",
)

app.include_router(hot_intent_router, prefix="/api/v1")
app.include_router(manual_issues_router, prefix="/api/v1")
app.include_router(monthly_data_cleaning_router, prefix="/api/v1")
app.include_router(monthly_report_router, prefix="/api/v1")
app.include_router(monthly_unknown_issue_router, prefix="/api/v1")
app.include_router(report_cycle_router, prefix="/api/v1")
app.include_router(unknown_issue_router, prefix="/api/v1")
app.include_router(weekly_report_router, prefix="/api/v1")
app.mount("/assets", StaticFiles(directory=STATIC_DIR), name="assets")


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "ai-report-workbench"}


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")
