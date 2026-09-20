"""File-backed storage for monthly report-cycle module artifacts."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from copy import deepcopy
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from uuid import uuid4

from app.config.clients import canonical_customer_id
from app.services.report_cycle_store import (
    ReportCycleArtifactRecord,
    ReportCycleIntegrityError,
    ReportCycleNotConfirmedError,
    ReportCycleNotFoundError,
    ReportCycleStoreError,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MONTHLY_CYCLE_STORE_ROOT = PROJECT_ROOT / "data" / "monthly_report_cycles"
MONTHLY_HOT_INTENT_SCHEMA_VERSION = "1.0.0"
MONTHLY_DATA_CLEANING_SCHEMA_VERSION = "1.0.0"
METADATA_SCHEMA_VERSION = "1.0.0"
HOT_INTENT_DATA_FILENAME = "hot-intent.json"
HOT_INTENT_METADATA_FILENAME = "hot-intent-metadata.json"
DATA_CLEANING_DATA_FILENAME = "data-cleaning.json"
DATA_CLEANING_METADATA_FILENAME = "data-cleaning-metadata.json"


class MonthlyDataCleaningConfirmedOverwriteError(ReportCycleIntegrityError):
    """A confirmed monthly cleaning artifact requires an explicit reopen action."""


def normalize_period_key(value: object) -> str:
    text = str(value or "").strip()
    match = re.fullmatch(r"(20\d{2})-(0[1-9]|1[0-2])", text)
    if not match:
        raise ReportCycleIntegrityError("月报周期必须使用YYYY-MM格式。")
    return text


def monthly_date_range(period_key: object) -> tuple[date, date]:
    normalized = normalize_period_key(period_key)
    year, month = (int(part) for part in normalized.split("-"))
    start = date(year, month, 1)
    if month == 12:
        next_month = date(year + 1, 1, 1)
    else:
        next_month = date(year, month + 1, 1)
    return start, date.fromordinal(next_month.toordinal() - 1)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _json_bytes(value: Mapping[str, Any]) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _validate_payload(
    data: Mapping[str, Any], customer_id: str, period_key: str
) -> None:
    if data.get("schemaVersion") != MONTHLY_HOT_INTENT_SCHEMA_VERSION:
        raise ReportCycleIntegrityError("月报hot-intent数据版本不受支持。")
    if data.get("customerId") != customer_id or data.get("reportType") != "monthly":
        raise ReportCycleIntegrityError("月报热门意图结果与目标客户或报告类型不一致。")
    period = data.get("reportPeriod")
    if not isinstance(period, Mapping) or period.get("periodKey") != period_key:
        raise ReportCycleIntegrityError("月报热门意图结果与目标月份不一致。")
    start, end = monthly_date_range(period_key)
    if period.get("startDate") != start.isoformat() or period.get("endDate") != end.isoformat():
        raise ReportCycleIntegrityError("月报周期日期范围与报告月份不一致。")
    hot = data.get("hotIntents")
    if not isinstance(hot, Mapping) or not isinstance(hot.get("allIntents"), list):
        raise ReportCycleIntegrityError("月报hot-intent缺少完整意图列表。")
    items = hot["allIntents"]
    if [item.get("rank") for item in items if isinstance(item, Mapping)] != list(range(1, len(items) + 1)):
        raise ReportCycleIntegrityError("月报热门意图排名必须从1开始连续排列。")
    if hot.get("totalValidIntentCount") != len(items):
        raise ReportCycleIntegrityError("月报热门意图有效意图数与完整列表不一致。")
    try:
        total = sum(item["hitCount"] for item in items)
    except (KeyError, TypeError) as exc:
        raise ReportCycleIntegrityError("月报热门意图缺少有效命中次数。") from exc
    if hot.get("totalHitCount") != total or hot.get("top20") != items[:20]:
        raise ReportCycleIntegrityError("月报热门意图汇总与完整列表不一致。")


def _validate_data_cleaning_payload(
    data: Mapping[str, Any], customer_id: str, period_key: str
) -> None:
    if data.get("schema_version") != MONTHLY_DATA_CLEANING_SCHEMA_VERSION:
        raise ReportCycleIntegrityError("月报数据清洗结果版本不受支持。")
    if data.get("customer_id") != customer_id or data.get("report_type") != "monthly":
        raise ReportCycleIntegrityError("月报数据清洗结果与目标客户或报告类型不一致。")
    if data.get("period_key") != period_key:
        raise ReportCycleIntegrityError("月报数据清洗结果与目标月份不一致。")
    start, end = monthly_date_range(period_key)
    period = data.get("period")
    if not isinstance(period, Mapping):
        raise ReportCycleIntegrityError("月报数据清洗结果缺少周期信息。")
    if (
        period.get("start_date") != start.isoformat()
        or period.get("end_date") != end.isoformat()
        or period.get("day_count") != (end - start).days + 1
    ):
        raise ReportCycleIntegrityError("月报数据清洗结果的日期范围不正确。")

    business = data.get("data")
    if not isinstance(business, Mapping):
        raise ReportCycleIntegrityError("月报数据清洗结果缺少标准业务数据。")
    expected_dates = [
        (start + date.resolution * offset).isoformat()
        for offset in range((end - start).days + 1)
    ]
    for module in ("inbound", "outbound", "ai", "im"):
        artifact = business.get(module)
        if not isinstance(artifact, Mapping) or not isinstance(artifact.get("monthly"), Mapping):
            raise ReportCycleIntegrityError(f"月报数据清洗结果缺少{module}月度汇总。")
        daily = artifact.get("daily")
        if not isinstance(daily, list) or [row.get("date") for row in daily if isinstance(row, Mapping)] != expected_dates:
            raise ReportCycleIntegrityError(f"月报数据清洗结果的{module}每日数据不完整。")

    validation = data.get("validation")
    if (
        not isinstance(validation, Mapping)
        or validation.get("status") != "valid"
        or validation.get("errors") != []
        or not isinstance(validation.get("warnings"), list)
    ):
        raise ReportCycleIntegrityError("月报数据清洗结果尚未通过源数据校验。")

    source_files = data.get("source_files")
    if not isinstance(source_files, list) or len(source_files) != 4:
        raise ReportCycleIntegrityError("月报数据清洗结果必须包含四份源文件metadata。")
    roles: set[str] = set()
    for item in source_files:
        if not isinstance(item, Mapping):
            raise ReportCycleIntegrityError("月报数据清洗源文件metadata格式不正确。")
        role = str(item.get("role") or "")
        digest = str(item.get("sha256") or "")
        if (
            role not in {"inbound", "outbound", "ai", "im"}
            or role in roles
            or not str(item.get("file_name") or "")
            or not isinstance(item.get("size_bytes"), int)
            or item["size_bytes"] < 0
            or re.fullmatch(r"[0-9a-f]{64}", digest) is None
        ):
            raise ReportCycleIntegrityError("月报数据清洗源文件metadata内容不正确。")
        roles.add(role)
    if roles != {"inbound", "outbound", "ai", "im"}:
        raise ReportCycleIntegrityError("月报数据清洗源文件角色不完整。")


def _validate_data_cleaning_metadata(
    metadata: Mapping[str, Any], customer_id: str, period_key: str
) -> None:
    if metadata.get("schemaVersion") != METADATA_SCHEMA_VERSION:
        raise ReportCycleIntegrityError("月报数据清洗metadata版本不受支持。")
    if (
        metadata.get("customerId") != customer_id
        or metadata.get("reportType") != "monthly"
        or metadata.get("periodKey") != period_key
        or metadata.get("module") != "dataCleaning"
    ):
        raise ReportCycleIntegrityError("月报数据清洗目录与metadata身份不一致。")
    status = metadata.get("status")
    if status not in {"draft", "confirmed"}:
        raise ReportCycleIntegrityError("月报数据清洗审核状态无效。")
    confirmed_at = metadata.get("confirmedAt")
    if (status == "draft" and confirmed_at is not None) or (
        status == "confirmed"
        and (not isinstance(confirmed_at, str) or not confirmed_at)
    ):
        raise ReportCycleIntegrityError("月报数据清洗审核状态与确认时间不一致。")
    if not isinstance(metadata.get("sourceFiles"), list):
        raise ReportCycleIntegrityError("月报数据清洗metadata缺少源文件信息。")


class MonthlyReportCycleStore:
    """Store monthly artifacts by canonical customer id and YYYY-MM period key."""

    def __init__(self, root: str | Path = DEFAULT_MONTHLY_CYCLE_STORE_ROOT):
        self.root = Path(root)
        self._lock = threading.RLock()

    def cycle_directory(self, customer_id: str, period_key: str) -> Path:
        canonical_id = canonical_customer_id(customer_id)
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", canonical_id):
            raise ReportCycleStoreError("客户ID格式无效。")
        return self.root / canonical_id / normalize_period_key(period_key)

    @staticmethod
    def source_file_metadata(source: str | Path, *, role: str) -> dict[str, Any]:
        path = Path(source)
        if not path.is_file():
            raise ReportCycleStoreError(f"{role}文件不存在或无法读取。")
        content = path.read_bytes()
        return {
            "role": role,
            "fileName": path.name,
            "sizeBytes": len(content),
            "sha256": _sha256(content),
        }

    @staticmethod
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
            raise ReportCycleStoreError(f"月报周期数据无法安全写入：{path.name}。") from exc

    def save_hot_intent_draft(
        self,
        customer_id: str,
        period_key: str,
        data: Mapping[str, Any],
        *,
        source_files: Sequence[Mapping[str, Any]] = (),
    ) -> ReportCycleArtifactRecord:
        canonical_id = canonical_customer_id(customer_id)
        normalized_period = normalize_period_key(period_key)
        payload = deepcopy(dict(data))
        _validate_payload(payload, canonical_id, normalized_period)
        directory = self.cycle_directory(canonical_id, normalized_period)
        metadata_path = directory / HOT_INTENT_METADATA_FILENAME
        now = _utc_now()
        created_at = now
        if metadata_path.is_file():
            try:
                created_at = str(json.loads(metadata_path.read_text("utf-8")).get("createdAt") or now)
            except (OSError, UnicodeError, json.JSONDecodeError):
                created_at = now
        data_bytes = _json_bytes(payload)
        metadata = {
            "schemaVersion": METADATA_SCHEMA_VERSION,
            "customerId": canonical_id,
            "reportType": "monthly",
            "periodKey": normalized_period,
            "module": "hotIntent",
            "status": "draft",
            "createdAt": created_at,
            "updatedAt": now,
            "confirmedAt": None,
            "sourceFiles": [dict(item) for item in source_files],
            "dataSha256": _sha256(data_bytes),
        }
        with self._lock:
            self._atomic_write(directory / HOT_INTENT_DATA_FILENAME, data_bytes)
            self._atomic_write(metadata_path, _json_bytes(metadata))
        return ReportCycleArtifactRecord(data=payload, metadata=metadata)

    def load_hot_intent(
        self, customer_id: str, period_key: str, *, require_confirmed: bool = True
    ) -> ReportCycleArtifactRecord:
        canonical_id = canonical_customer_id(customer_id)
        normalized_period = normalize_period_key(period_key)
        directory = self.cycle_directory(canonical_id, normalized_period)
        data_path = directory / HOT_INTENT_DATA_FILENAME
        metadata_path = directory / HOT_INTENT_METADATA_FILENAME
        if not data_path.is_file() or not metadata_path.is_file():
            raise ReportCycleNotFoundError(f"未找到{canonical_id} {normalized_period}的月报热门意图结果。")
        try:
            data_bytes = data_path.read_bytes()
            data = json.loads(data_bytes.decode("utf-8"))
            metadata = json.loads(metadata_path.read_text("utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ReportCycleIntegrityError("月报热门意图周期数据损坏或无法读取。") from exc
        _validate_payload(data, canonical_id, normalized_period)
        if metadata.get("customerId") != canonical_id or metadata.get("reportType") != "monthly" or metadata.get("periodKey") != normalized_period:
            raise ReportCycleIntegrityError("月报热门意图目录与metadata身份不一致。")
        if metadata.get("dataSha256") != _sha256(data_bytes):
            raise ReportCycleIntegrityError("月报热门意图数据与metadata校验值不一致。")
        if metadata.get("status") not in {"draft", "confirmed"}:
            raise ReportCycleIntegrityError("月报热门意图审核状态无效。")
        if require_confirmed and metadata["status"] != "confirmed":
            raise ReportCycleNotConfirmedError("该月报周期的热门意图仍为待确认状态。")
        return ReportCycleArtifactRecord(data=data, metadata=metadata)

    def confirm_hot_intent(self, customer_id: str, period_key: str) -> ReportCycleArtifactRecord:
        with self._lock:
            record = self.load_hot_intent(customer_id, period_key, require_confirmed=False)
            if record.status != "draft":
                raise ReportCycleIntegrityError("该月报周期的热门意图不是待确认状态。")
            metadata = deepcopy(dict(record.metadata))
            now = _utc_now()
            metadata.update(status="confirmed", updatedAt=now, confirmedAt=now)
            path = self.cycle_directory(customer_id, period_key) / HOT_INTENT_METADATA_FILENAME
            self._atomic_write(path, _json_bytes(metadata))
        return ReportCycleArtifactRecord(data=record.data, metadata=metadata)

    def save_data_cleaning_draft(
        self,
        customer_id: str,
        period_key: str,
        data: Mapping[str, Any],
        *,
        allow_overwrite_confirmed: bool = False,
    ) -> ReportCycleArtifactRecord:
        canonical_id = canonical_customer_id(customer_id)
        normalized_period = normalize_period_key(period_key)
        payload = deepcopy(dict(data))
        _validate_data_cleaning_payload(payload, canonical_id, normalized_period)
        source_files = deepcopy(payload["source_files"])
        directory = self.cycle_directory(canonical_id, normalized_period)
        data_path = directory / DATA_CLEANING_DATA_FILENAME
        metadata_path = directory / DATA_CLEANING_METADATA_FILENAME
        data_bytes = _json_bytes(payload)

        with self._lock:
            now = _utc_now()
            created_at = now
            if data_path.exists() != metadata_path.exists():
                raise ReportCycleIntegrityError("月报数据清洗artifact文件不完整，禁止覆盖。")
            if metadata_path.is_file():
                existing = self.load_data_cleaning(
                    canonical_id, normalized_period, require_confirmed=False
                )
                if (
                    existing.status == "confirmed"
                    and not allow_overwrite_confirmed
                ):
                    raise MonthlyDataCleaningConfirmedOverwriteError(
                        "该月报周期的数据清洗结果已经确认，禁止无提示覆盖。"
                    )
                created_at = str(existing.metadata.get("createdAt") or now)

            metadata = {
                "schemaVersion": METADATA_SCHEMA_VERSION,
                "customerId": canonical_id,
                "reportType": "monthly",
                "periodKey": normalized_period,
                "module": "dataCleaning",
                "status": "draft",
                "createdAt": created_at,
                "updatedAt": now,
                "confirmedAt": None,
                "sourceFiles": source_files,
                "dataSha256": _sha256(data_bytes),
            }
            self._atomic_write(data_path, data_bytes)
            self._atomic_write(metadata_path, _json_bytes(metadata))
        return ReportCycleArtifactRecord(data=payload, metadata=metadata)

    def load_data_cleaning(
        self, customer_id: str, period_key: str, *, require_confirmed: bool = True
    ) -> ReportCycleArtifactRecord:
        canonical_id = canonical_customer_id(customer_id)
        normalized_period = normalize_period_key(period_key)
        directory = self.cycle_directory(canonical_id, normalized_period)
        data_path = directory / DATA_CLEANING_DATA_FILENAME
        metadata_path = directory / DATA_CLEANING_METADATA_FILENAME
        if not data_path.is_file() or not metadata_path.is_file():
            raise ReportCycleNotFoundError(
                f"未找到{canonical_id} {normalized_period}的月报数据清洗结果。"
            )
        try:
            data_bytes = data_path.read_bytes()
            data = json.loads(data_bytes.decode("utf-8"))
            metadata = json.loads(metadata_path.read_text("utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ReportCycleIntegrityError("月报数据清洗artifact损坏或无法读取。") from exc
        _validate_data_cleaning_payload(data, canonical_id, normalized_period)
        _validate_data_cleaning_metadata(metadata, canonical_id, normalized_period)
        if metadata.get("dataSha256") != _sha256(data_bytes):
            raise ReportCycleIntegrityError("月报数据清洗结果与metadata校验值不一致。")
        if metadata.get("sourceFiles") != data.get("source_files"):
            raise ReportCycleIntegrityError("月报数据清洗源文件metadata与标准数据不一致。")
        if require_confirmed and metadata["status"] != "confirmed":
            raise ReportCycleNotConfirmedError("该月报周期的数据清洗结果仍为待确认状态。")
        return ReportCycleArtifactRecord(data=data, metadata=metadata)

    def confirm_data_cleaning(
        self, customer_id: str, period_key: str
    ) -> ReportCycleArtifactRecord:
        with self._lock:
            record = self.load_data_cleaning(
                customer_id, period_key, require_confirmed=False
            )
            if record.status != "draft":
                raise ReportCycleIntegrityError("该月报周期的数据清洗结果不是待确认状态。")
            metadata = deepcopy(dict(record.metadata))
            now = _utc_now()
            metadata.update(status="confirmed", updatedAt=now, confirmedAt=now)
            path = (
                self.cycle_directory(customer_id, period_key)
                / DATA_CLEANING_METADATA_FILENAME
            )
            self._atomic_write(path, _json_bytes(metadata))
        return ReportCycleArtifactRecord(data=record.data, metadata=metadata)


__all__ = [
    "DATA_CLEANING_DATA_FILENAME",
    "DATA_CLEANING_METADATA_FILENAME",
    "DEFAULT_MONTHLY_CYCLE_STORE_ROOT",
    "MONTHLY_DATA_CLEANING_SCHEMA_VERSION",
    "MONTHLY_HOT_INTENT_SCHEMA_VERSION",
    "MonthlyDataCleaningConfirmedOverwriteError",
    "MonthlyReportCycleStore",
    "monthly_date_range",
    "normalize_period_key",
]
