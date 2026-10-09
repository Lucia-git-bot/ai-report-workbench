"""Report-directory, master-template and generated-report management.

One directory per customer holds the finalized monthly HTML reports.  Last
month's finalized file doubles as the next month's master because the existing
generator resolves the master by the canonical
``崆峒胜境数据月报_YYYY年M月.html`` name, so the chain
``8月母版 -> 生成9月报告 -> 9月成为10月母版`` needs no hidden state.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.config.clients import canonical_customer_id, get_client_config
from app.services.kongtong_monthly_report_data import (
    KongtongMonthlyReportDataError,
    parse_previous_month_html,
)
from app.services.kongtong_monthly_report_generator import (
    REPORT_FILE_PREFIX,
    _previous_period_key,
)
from app.services.monthly_report_cycle_store import normalize_period_key


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MONTHLY_REPORTS_ROOT = PROJECT_ROOT / "data" / "monthly_reports"
MONTHLY_REPORTS_DIR_ENV = "MONTHLY_REPORTS_DIR"


class KongtongMonthlyReportFileError(ValueError):
    """The master or generated report file cannot be trusted."""


def reports_root() -> Path:
    override = os.environ.get(MONTHLY_REPORTS_DIR_ENV, "").strip()
    return Path(override) if override else DEFAULT_MONTHLY_REPORTS_ROOT


def reports_directory(customer_id: str) -> Path:
    return reports_root() / canonical_customer_id(customer_id)


def month_label(period_key: str) -> str:
    year, month = (int(part) for part in normalize_period_key(period_key).split("-"))
    return f"{year}年{month}月"


def report_filename(period_key: str) -> str:
    return f"{REPORT_FILE_PREFIX}_{month_label(period_key)}.html"


def generated_report_path(customer_id: str, period_key: str) -> Path:
    return reports_directory(customer_id) / report_filename(period_key)


def master_path(customer_id: str, period_key: str) -> Path:
    """Canonical path of the master for ``period_key`` (its previous month)."""

    return generated_report_path(customer_id, _previous_period_key(normalize_period_key(period_key)))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temporary.open("wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise KongtongMonthlyReportFileError(f"月报文件无法安全写入：{path.name}。") from exc


def template_status(customer_id: str, period_key: str) -> dict[str, Any]:
    """Report whether the previous-month master exists and is structurally valid."""

    canonical_id = canonical_customer_id(customer_id)
    normalized_period = normalize_period_key(period_key)
    template_period = _previous_period_key(normalized_period)
    directory = reports_directory(canonical_id)
    path = master_path(canonical_id, normalized_period)
    status: dict[str, Any] = {
        "customer_id": canonical_id,
        "period_key": normalized_period,
        "template_period_key": template_period,
        "template_period_label": month_label(template_period),
        "reports_directory": str(directory),
        "reports_directory_configured": bool(os.environ.get(MONTHLY_REPORTS_DIR_ENV, "").strip()),
        "expected_file_name": path.name,
        "exists": path.is_file(),
        "validated": False,
        "validation_error": None,
        "file_name": None,
        "size_bytes": None,
        "sha256": None,
        "generated_report_exists": generated_report_path(canonical_id, normalized_period).is_file(),
    }
    if not path.is_file():
        return status
    status["file_name"] = path.name
    status["size_bytes"] = path.stat().st_size
    status["sha256"] = _sha256(path)
    try:
        parsed = parse_previous_month_html(path, expected_period_key=template_period)
    except KongtongMonthlyReportDataError as exc:
        status["validation_error"] = str(exc)
        return status
    status["validated"] = True
    status["page_title"] = parsed.get("page_title")
    return status


def validate_master_html(content: bytes, *, period_key: str, expected_customer_name: str) -> None:
    """Validate an uploaded master before it is stored as the canonical file."""

    try:
        html = content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise KongtongMonthlyReportFileError("母版HTML必须为UTF-8编码。") from exc
    if expected_customer_name not in html:
        raise KongtongMonthlyReportFileError(
            f"母版HTML中未找到客户名称{expected_customer_name}，请确认上传的是该客户的月报。"
        )
    template_period = _previous_period_key(normalize_period_key(period_key))
    label = month_label(template_period)
    # A monthly report always contains both its own month and the previous
    # month (the comparison), so the month must be read from the report's own
    # identity markers (title / cover period) instead of a loose substring test.
    own_month = _report_own_month_label(html)
    if own_month is None:
        raise KongtongMonthlyReportFileError(
            f"母版HTML缺少可识别的报告月份标记，上传的应是{label}的最终月报。"
        )
    if own_month != label:
        raise KongtongMonthlyReportFileError(
            f"母版HTML的报告月份是{own_month}，与目标月份{period_key}要求的{label}不一致。"
        )


def _report_own_month_label(html: str) -> str | None:
    """Read the month the report itself reports (not its comparison month)."""

    match = re.search(r"<title[^>]*>([\s\S]*?)</title>", html, flags=re.IGNORECASE)
    if match:
        found = re.search(r"(20\d{2})年(0?[1-9]|1[0-2])月", match.group(1))
        if found:
            return f"{found.group(1)}年{int(found.group(2))}月"
    period = re.search(
        r'<[^>]*class="[^"]*\bperiod\b[^"]*"[^>]*>([\s\S]*?)</', html, flags=re.IGNORECASE
    )
    if period:
        found = re.search(r"(20\d{2})年(0?[1-9]|1[0-2])月", period.group(1))
        if found:
            return f"{found.group(1)}年{int(found.group(2))}月"
    months = re.findall(r'\bdata-months=\'\[\s*"[^"]*"\s*,\s*"([^"]+)"\s*\]\'', html)
    if months:
        return months[-1]
    return None


def save_master_html(
    customer_id: str, period_key: str, content: bytes
) -> dict[str, Any]:
    """Validate and store an uploaded master under the canonical file name."""

    canonical_id = canonical_customer_id(customer_id)
    if canonical_id != "kongtong":
        raise KongtongMonthlyReportFileError("月报母版管理当前仅支持崆峒胜境。")
    normalized_period = normalize_period_key(period_key)
    display_name = get_client_config(canonical_id).client_name
    validate_master_html(
        content, period_key=normalized_period, expected_customer_name=display_name
    )
    path = master_path(canonical_id, normalized_period)
    # Re-validate through the real template parser before it can be used, so a
    # structurally broken HTML can never become the master.
    _atomic_write(path, content)
    try:
        parse_previous_month_html(path, expected_period_key=_previous_period_key(normalized_period))
    except KongtongMonthlyReportDataError as exc:
        path.unlink(missing_ok=True)
        raise KongtongMonthlyReportFileError(f"母版HTML结构校验失败：{exc}") from exc
    return {
        "customer_id": canonical_id,
        "period_key": normalized_period,
        "template_period_key": _previous_period_key(normalized_period),
        "file_name": path.name,
        "size_bytes": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
    }


def store_generated_report(
    customer_id: str, period_key: str, content: bytes, *, keep_history: bool = True
) -> Path:
    """Atomically replace this month's generated report (never the master)."""

    canonical_id = canonical_customer_id(customer_id)
    normalized_period = normalize_period_key(period_key)
    target = generated_report_path(canonical_id, normalized_period)
    if target.is_file() and keep_history:
        history_dir = target.parent / "history"
        history_dir.mkdir(parents=True, exist_ok=True)
        stamp = target.stat().st_mtime
        archived = history_dir / f"{target.stem}_{int(stamp)}{target.suffix}"
        if not archived.exists():
            archived.write_bytes(target.read_bytes())
    _atomic_write(target, content)
    return target


def list_available_periods(customer_id: str) -> list[str]:
    """Period keys present for the customer, newest first."""

    canonical_id = canonical_customer_id(customer_id)
    root = PROJECT_ROOT / "data" / "monthly_report_cycles" / canonical_id
    if not root.is_dir():
        return []
    periods = [
        entry.name
        for entry in root.iterdir()
        if entry.is_dir() and re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", entry.name)
    ]
    return sorted(periods, reverse=True)


__all__ = [
    "DEFAULT_MONTHLY_REPORTS_ROOT",
    "KongtongMonthlyReportFileError",
    "MONTHLY_REPORTS_DIR_ENV",
    "generated_report_path",
    "list_available_periods",
    "master_path",
    "month_label",
    "report_filename",
    "reports_directory",
    "reports_root",
    "save_master_html",
    "store_generated_report",
    "template_status",
    "validate_master_html",
]
