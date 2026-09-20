"""Clean Kongtong monthly sources and save the canonical result as a draft."""

from __future__ import annotations

from app.services.kongtong_monthly_data_cleaner import clean_kongtong_monthly_data
from app.services.monthly_report_cycle_store import MonthlyReportCycleStore
from app.services.report_cycle_store import ReportCycleArtifactRecord


def clean_and_save_kongtong_monthly_data_draft(
    inbound_excel: object,
    outbound_excel: object,
    ai_excel: object,
    im_excel: object,
    *,
    period_key: str,
    store: MonthlyReportCycleStore | None = None,
    allow_overwrite_confirmed: bool = False,
) -> ReportCycleArtifactRecord:
    """Run the standalone cleaner, then persist its unmodified standard payload."""

    payload = clean_kongtong_monthly_data(
        inbound_excel,
        outbound_excel,
        ai_excel,
        im_excel,
        period_key=period_key,
    )
    cycle_store = store or MonthlyReportCycleStore()
    return cycle_store.save_data_cleaning_draft(
        payload["customer_id"],
        payload["period_key"],
        payload,
        allow_overwrite_confirmed=allow_overwrite_confirmed,
    )


__all__ = ["clean_and_save_kongtong_monthly_data_draft"]
