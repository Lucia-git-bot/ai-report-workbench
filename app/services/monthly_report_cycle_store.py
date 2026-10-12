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
UNKNOWN_ISSUE_STAGE_A_DATA_FILENAME = "unknown-issue-stage-a.json"
UNKNOWN_ISSUE_STAGE_A_METADATA_FILENAME = "unknown-issue-stage-a-metadata.json"
UNKNOWN_ISSUE_STAGE_A_INPUT_FILENAME = "unknown-issue-stage-a-input.json"
UNKNOWN_ISSUE_FINAL_DATA_FILENAME = "unknown-issue-final.json"
UNKNOWN_ISSUE_FINAL_METADATA_FILENAME = "unknown-issue-final-metadata.json"
# Excel-imported final results are stored beside (never on top of) the AI
# artifact so an import can never destroy Stage B lineage.
UNKNOWN_ISSUE_FINAL_EXCEL_DATA_FILENAME = "unknown-issue-final-excel.json"
UNKNOWN_ISSUE_FINAL_EXCEL_METADATA_FILENAME = "unknown-issue-final-excel-metadata.json"
# Source roles as written into metadata (kept for legacy artifacts that only have
# the human-readable role, without the newer roleKey).
CURRENT_SOURCE_ROLE = "本月热门意图源数据"
PREVIOUS_SOURCE_ROLE = "上月热门意图源数据"


class MonthlyDataCleaningConfirmedOverwriteError(ReportCycleIntegrityError):
    """A confirmed monthly cleaning artifact requires an explicit reopen action."""


class MonthlyHotIntentConfirmedOverwriteError(ReportCycleIntegrityError):
    """A confirmed monthly hot-intent artifact cannot be silently overwritten."""


class MonthlyUnknownIssueStageAConfirmedOverwriteError(ReportCycleIntegrityError):
    """A confirmed Stage A review cannot be silently overwritten."""


class MonthlyUnknownIssueFinalConfirmedOverwriteError(ReportCycleIntegrityError):
    """A confirmed Stage B final artifact cannot be silently overwritten."""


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


_MAX_SOURCE_FILE_NAME_LENGTH = 200


def sanitize_source_file_name(value: object) -> str:
    """Return a display-only base file name for provenance records.

    A client-supplied name never keeps a directory component, so a local path
    (``C:\\Users\\...\\x.xlsx``) can never be persisted into an artifact.
    """

    raw = str(value or "").replace("\\", "/").split("/")[-1]
    cleaned = "".join(ch for ch in raw if ch.isprintable() and ch not in {'"', "'"}).strip()
    return cleaned[:_MAX_SOURCE_FILE_NAME_LENGTH]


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
    def source_file_metadata(
        source: str | Path,
        *,
        role: str,
        role_key: str | None = None,
        original_name: str | None = None,
        uploaded_at: str | None = None,
    ) -> dict[str, Any]:
        path = Path(source)
        if not path.is_file():
            raise ReportCycleStoreError(f"{role}文件不存在或无法读取。")
        content = path.read_bytes()
        item: dict[str, Any] = {
            "role": role,
            "fileName": path.name,
            "sizeBytes": len(content),
            "sha256": _sha256(content),
        }
        # Additive provenance fields only: existing keys (role/fileName/sizeBytes/
        # sha256) keep their meaning, and artifacts written before this feature
        # simply lack the extra keys.
        if role_key:
            item["roleKey"] = str(role_key)
        if original_name is not None:
            sanitized = sanitize_source_file_name(original_name)
            if sanitized:
                item["originalName"] = sanitized
        if uploaded_at:
            item["uploadedAt"] = str(uploaded_at)
        return item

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

    def find_confirmed_current_source_matches(
        self,
        customer_id: str,
        *,
        sha256: str,
        exclude_period: str | None = None,
    ) -> list[dict[str, Any]]:
        """Find confirmed months of this customer whose 本月源文件 has this SHA256.

        Only that customer's confirmed hot-intent artifacts are inspected: drafts,
        other customers and entries whose role or SHA256 cannot be read reliably
        are skipped instead of guessed.  A SHA256 match only means the file
        content is identical — it never proves the workbook's data month.
        """

        canonical_id = canonical_customer_id(customer_id)
        digest = str(sha256 or "").strip().lower()
        if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            return []
        root = self.root / canonical_id
        if not root.is_dir():
            return []
        excluded: str | None = None
        if exclude_period:
            try:
                excluded = normalize_period_key(exclude_period)
            except ReportCycleIntegrityError:
                excluded = str(exclude_period)
        matches: list[dict[str, Any]] = []
        for directory in sorted(root.iterdir()):
            if (
                not directory.is_dir()
                or re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", directory.name) is None
            ):
                continue
            if excluded is not None and directory.name == excluded:
                continue
            metadata_path = directory / HOT_INTENT_METADATA_FILENAME
            if not metadata_path.is_file():
                continue
            try:
                metadata = json.loads(metadata_path.read_text("utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                continue
            if not isinstance(metadata, Mapping) or metadata.get("status") != "confirmed":
                continue
            if (
                metadata.get("customerId") != canonical_id
                or metadata.get("reportType") != "monthly"
                or metadata.get("periodKey") != directory.name
            ):
                continue
            for item in metadata.get("sourceFiles") or []:
                if not isinstance(item, Mapping):
                    continue
                role_key = item.get("roleKey")
                role = item.get("role")
                if role_key != "current" and role != CURRENT_SOURCE_ROLE:
                    continue
                item_digest = str(item.get("sha256") or "").strip().lower()
                if re.fullmatch(r"[0-9a-f]{64}", item_digest) is None:
                    continue
                if item_digest == digest:
                    matches.append(
                        {
                            "periodKey": directory.name,
                            "sha256": item_digest,
                            "role": role,
                            "roleKey": role_key or "current",
                        }
                    )
        return matches

    def save_hot_intent_draft(
        self,
        customer_id: str,
        period_key: str,
        data: Mapping[str, Any],
        *,
        source_files: Sequence[Mapping[str, Any]] = (),
        source_checks: Mapping[str, Any] | None = None,
        month_assertion: Mapping[str, Any] | None = None,
        historical_source_check: Mapping[str, Any] | None = None,
    ) -> ReportCycleArtifactRecord:
        canonical_id = canonical_customer_id(customer_id)
        normalized_period = normalize_period_key(period_key)
        payload = deepcopy(dict(data))
        _validate_payload(payload, canonical_id, normalized_period)
        directory = self.cycle_directory(canonical_id, normalized_period)
        metadata_path = directory / HOT_INTENT_METADATA_FILENAME
        now = _utc_now()
        created_at = now
        data_bytes = _json_bytes(payload)
        with self._lock:
            data_path = directory / HOT_INTENT_DATA_FILENAME
            if data_path.exists() != metadata_path.exists():
                raise ReportCycleIntegrityError("月报热门意图artifact文件不完整，禁止覆盖。")
            if metadata_path.is_file():
                existing = self.load_hot_intent(
                    canonical_id, normalized_period, require_confirmed=False
                )
                if existing.status == "confirmed":
                    raise MonthlyHotIntentConfirmedOverwriteError(
                        "该月报周期的热门意图结果已经确认，禁止无提示覆盖。"
                    )
                created_at = str(existing.metadata.get("createdAt") or now)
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
            if source_checks is not None:
                metadata["sourceChecks"] = dict(source_checks)
            # 操作人的月份声明（仅声明，不代表系统已验证数据实际月份）。
            if month_assertion is not None:
                metadata["monthAssertion"] = dict(month_assertion)
            # 跨月份重复文件检查（仅记录：命中月份 + SHA256 + 是否人工确认）
            if historical_source_check is not None:
                metadata["historicalSourceCheck"] = dict(historical_source_check)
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

    def save_unknown_issue_stage_a_draft(
        self,
        customer_id: str,
        period_key: str,
        data: Mapping[str, Any],
    ) -> ReportCycleArtifactRecord:
        from app.services.kongtong_unknown_issue_coverage import (
            KongtongCoverageInputError,
            immutable_review_source_sha256,
            validate_kongtong_stage_a_review,
        )

        canonical_id = canonical_customer_id(customer_id)
        normalized_period = normalize_period_key(period_key)
        if canonical_id != "kongtong":
            raise ReportCycleIntegrityError("未知问题阶段A月度artifact当前仅支持崆峒胜境。")
        payload = deepcopy(dict(data))
        try:
            validate_kongtong_stage_a_review(payload)
        except KongtongCoverageInputError as exc:
            raise ReportCycleIntegrityError(f"未知问题阶段A结果无效：{exc}") from exc
        if payload.get("period_key") != normalized_period:
            raise ReportCycleIntegrityError("未知问题阶段A结果与目标月份不一致。")
        lineage = payload.get("source_lineage")
        if not isinstance(lineage, Mapping):
            raise ReportCycleIntegrityError("未知问题阶段A结果缺少来源追溯信息。")
        required_hashes = (
            "unknown_source_sha256",
            "knowledge_base_sha256",
            "semantic_result_sha256",
        )
        if any(re.fullmatch(r"[0-9a-f]{64}", str(lineage.get(key) or "")) is None for key in required_hashes):
            raise ReportCycleIntegrityError("未知问题阶段A来源SHA256不完整。")

        directory = self.cycle_directory(canonical_id, normalized_period)
        data_path = directory / UNKNOWN_ISSUE_STAGE_A_DATA_FILENAME
        metadata_path = directory / UNKNOWN_ISSUE_STAGE_A_METADATA_FILENAME
        data_bytes = _json_bytes(payload)
        immutable_sha = immutable_review_source_sha256(payload)
        with self._lock:
            now = _utc_now()
            created_at = now
            if data_path.exists() != metadata_path.exists():
                raise ReportCycleIntegrityError("未知问题阶段A artifact文件不完整，禁止覆盖。")
            if metadata_path.is_file():
                existing = self.load_unknown_issue_stage_a(
                    canonical_id, normalized_period, require_confirmed=False
                )
                if existing.status == "confirmed":
                    raise MonthlyUnknownIssueStageAConfirmedOverwriteError(
                        "该月份未知问题阶段A结果已经确认，禁止无提示覆盖。"
                    )
                if existing.metadata.get("immutableSourceSha256") != immutable_sha:
                    raise ReportCycleIntegrityError(
                        "人工审核不得修改原始问题、source_order或频次来源。"
                    )
                created_at = str(existing.metadata.get("createdAt") or now)
            metadata = {
                "schemaVersion": METADATA_SCHEMA_VERSION,
                "customerId": canonical_id,
                "reportType": "monthly",
                "periodKey": normalized_period,
                "module": "unknownIssueStageA",
                "status": "draft",
                "createdAt": created_at,
                "updatedAt": now,
                "confirmedAt": None,
                "unknownSourceSha256": lineage["unknown_source_sha256"],
                "knowledgeBaseSha256": lineage["knowledge_base_sha256"],
                "semanticResultSha256": lineage["semantic_result_sha256"],
                "immutableSourceSha256": immutable_sha,
                "resultSha256": _sha256(data_bytes),
            }
            self._atomic_write(data_path, data_bytes)
            self._atomic_write(metadata_path, _json_bytes(metadata))
        return ReportCycleArtifactRecord(data=payload, metadata=metadata)

    def save_unknown_issue_stage_a_input(
        self,
        customer_id: str,
        period_key: str,
        data: Mapping[str, Any],
    ) -> Path:
        """Persist the normalized Stage A input so Stage B can reuse its knowledge base.

        This is a working file, not a reviewable artifact: it carries no status
        and is only written while Stage A is still a draft.
        """

        canonical_id = canonical_customer_id(customer_id)
        normalized_period = normalize_period_key(period_key)
        if canonical_id != "kongtong":
            raise ReportCycleIntegrityError("未知问题阶段A输入当前仅支持崆峒胜境。")
        payload = deepcopy(dict(data))
        if payload.get("period_key") != normalized_period:
            raise ReportCycleIntegrityError("未知问题阶段A输入与目标月份不一致。")
        directory = self.cycle_directory(canonical_id, normalized_period)
        path = directory / UNKNOWN_ISSUE_STAGE_A_INPUT_FILENAME
        with self._lock:
            self._atomic_write(path, _json_bytes(payload))
        return path

    def load_unknown_issue_stage_a_input(
        self, customer_id: str, period_key: str
    ) -> dict[str, Any]:
        canonical_id = canonical_customer_id(customer_id)
        normalized_period = normalize_period_key(period_key)
        directory = self.cycle_directory(canonical_id, normalized_period)
        path = directory / UNKNOWN_ISSUE_STAGE_A_INPUT_FILENAME
        if not path.is_file():
            raise ReportCycleNotFoundError(
                f"未找到{canonical_id} {normalized_period}的未知问题阶段A原始输入。"
            )
        try:
            payload = json.loads(path.read_text("utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ReportCycleIntegrityError("未知问题阶段A原始输入损坏或无法读取。") from exc
        if not isinstance(payload, dict):
            raise ReportCycleIntegrityError("未知问题阶段A原始输入必须是JSON对象。")
        return payload

    def load_unknown_issue_stage_a(
        self,
        customer_id: str,
        period_key: str,
        *,
        require_confirmed: bool = True,
    ) -> ReportCycleArtifactRecord:
        from app.services.kongtong_unknown_issue_coverage import (
            KongtongCoverageInputError,
            immutable_review_source_sha256,
            validate_kongtong_stage_a_review,
        )

        canonical_id = canonical_customer_id(customer_id)
        normalized_period = normalize_period_key(period_key)
        directory = self.cycle_directory(canonical_id, normalized_period)
        data_path = directory / UNKNOWN_ISSUE_STAGE_A_DATA_FILENAME
        metadata_path = directory / UNKNOWN_ISSUE_STAGE_A_METADATA_FILENAME
        if not data_path.is_file() or not metadata_path.is_file():
            raise ReportCycleNotFoundError(
                f"未找到{canonical_id} {normalized_period}的未知问题阶段A结果。"
            )
        try:
            data_bytes = data_path.read_bytes()
            data = json.loads(data_bytes.decode("utf-8"))
            metadata = json.loads(metadata_path.read_text("utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ReportCycleIntegrityError("未知问题阶段A artifact损坏或无法读取。") from exc
        try:
            validate_kongtong_stage_a_review(data)
        except KongtongCoverageInputError as exc:
            raise ReportCycleIntegrityError(f"未知问题阶段A结果无效：{exc}") from exc
        if (
            metadata.get("schemaVersion") != METADATA_SCHEMA_VERSION
            or metadata.get("customerId") != canonical_id
            or metadata.get("reportType") != "monthly"
            or metadata.get("periodKey") != normalized_period
            or metadata.get("module") != "unknownIssueStageA"
            or data.get("period_key") != normalized_period
        ):
            raise ReportCycleIntegrityError("未知问题阶段A目录、数据与metadata身份不一致。")
        status = metadata.get("status")
        confirmed_at = metadata.get("confirmedAt")
        if status not in {"draft", "confirmed"} or (
            status == "draft" and confirmed_at is not None
        ) or (status == "confirmed" and not confirmed_at):
            raise ReportCycleIntegrityError("未知问题阶段A审核状态无效。")
        if metadata.get("resultSha256") != _sha256(data_bytes):
            raise ReportCycleIntegrityError("未知问题阶段A结果SHA256校验失败。")
        lineage = data.get("source_lineage") or {}
        for data_key, metadata_key in (
            ("unknown_source_sha256", "unknownSourceSha256"),
            ("knowledge_base_sha256", "knowledgeBaseSha256"),
            ("semantic_result_sha256", "semanticResultSha256"),
        ):
            if lineage.get(data_key) != metadata.get(metadata_key):
                raise ReportCycleIntegrityError("未知问题阶段A来源SHA256与metadata不一致。")
        if metadata.get("immutableSourceSha256") != immutable_review_source_sha256(data):
            raise ReportCycleIntegrityError("未知问题阶段A不可编辑来源字段已被修改。")
        if require_confirmed and status != "confirmed":
            raise ReportCycleNotConfirmedError("该月份未知问题阶段A结果仍为待确认状态。")
        return ReportCycleArtifactRecord(data=data, metadata=metadata)

    def confirm_unknown_issue_stage_a(
        self, customer_id: str, period_key: str
    ) -> ReportCycleArtifactRecord:
        with self._lock:
            record = self.load_unknown_issue_stage_a(
                customer_id, period_key, require_confirmed=False
            )
            if record.status != "draft":
                raise ReportCycleIntegrityError("该月份未知问题阶段A结果不是待确认状态。")
            metadata = deepcopy(dict(record.metadata))
            now = _utc_now()
            metadata.update(status="confirmed", updatedAt=now, confirmedAt=now)
            path = self.cycle_directory(customer_id, period_key) / UNKNOWN_ISSUE_STAGE_A_METADATA_FILENAME
            self._atomic_write(path, _json_bytes(metadata))
        return ReportCycleArtifactRecord(data=record.data, metadata=metadata)

    def save_unknown_issue_final_draft(
        self, customer_id: str, period_key: str, data: Mapping[str, Any]
    ) -> ReportCycleArtifactRecord:
        from app.services.kongtong_unknown_issue_stage_b import validate_kongtong_unknown_issue_final

        canonical_id = canonical_customer_id(customer_id)
        normalized_period = normalize_period_key(period_key)
        if canonical_id != "kongtong":
            raise ReportCycleIntegrityError("未知问题final artifact当前仅支持崆峒胜境。")
        payload = deepcopy(dict(data))
        payload["status"] = "draft"
        try:
            validate_kongtong_unknown_issue_final(payload)
        except Exception as exc:
            raise ReportCycleIntegrityError(f"未知问题final结果无效：{exc}") from exc
        if payload.get("period_key") != normalized_period:
            raise ReportCycleIntegrityError("未知问题final结果与目标月份不一致。")
        lineage = payload["source_lineage"]
        directory = self.cycle_directory(canonical_id, normalized_period)
        data_path = directory / UNKNOWN_ISSUE_FINAL_DATA_FILENAME
        metadata_path = directory / UNKNOWN_ISSUE_FINAL_METADATA_FILENAME
        with self._lock:
            now = _utc_now()
            created_at = now
            if data_path.exists() != metadata_path.exists():
                raise ReportCycleIntegrityError("未知问题final artifact文件不完整，禁止覆盖。")
            if metadata_path.is_file():
                existing = self.load_unknown_issue_final(canonical_id, normalized_period, require_confirmed=False)
                if existing.status == "confirmed":
                    raise MonthlyUnknownIssueFinalConfirmedOverwriteError("该月份未知问题final已经确认，禁止无提示覆盖。")
                created_at = str(existing.metadata.get("createdAt") or now)
            data_bytes = _json_bytes(payload)
            metadata = {
                "schemaVersion": METADATA_SCHEMA_VERSION,
                "customerId": canonical_id,
                "displayName": payload["display_name"],
                "reportType": "monthly",
                "periodKey": normalized_period,
                "module": "unknownIssueFinal",
                "status": "draft",
                "createdAt": created_at,
                "updatedAt": now,
                "confirmedAt": None,
                "stageAResultSha256": lineage["stage_a_result_sha256"],
                "stageAKnowledgeSha256": lineage["stage_a_knowledge_sha256"],
                "stageBKnowledgeSha256": lineage["stage_b_knowledge_sha256"],
                "knowledgeVersionChanged": lineage["knowledge_version_changed"],
                "finalResultSha256": _sha256(data_bytes),
                # Compatibility with the existing monthly-report dependency reader.
                "dataSha256": _sha256(data_bytes),
            }
            self._atomic_write(data_path, data_bytes)
            self._atomic_write(metadata_path, _json_bytes(metadata))
        return ReportCycleArtifactRecord(data=payload, metadata=metadata)

    def load_unknown_issue_final(
        self, customer_id: str, period_key: str, *, require_confirmed: bool = True
    ) -> ReportCycleArtifactRecord:
        from app.services.kongtong_unknown_issue_stage_b import validate_kongtong_unknown_issue_final

        canonical_id = canonical_customer_id(customer_id)
        normalized_period = normalize_period_key(period_key)
        directory = self.cycle_directory(canonical_id, normalized_period)
        data_path = directory / UNKNOWN_ISSUE_FINAL_DATA_FILENAME
        metadata_path = directory / UNKNOWN_ISSUE_FINAL_METADATA_FILENAME
        if not data_path.is_file() or not metadata_path.is_file():
            raise ReportCycleNotFoundError(f"未找到{canonical_id} {normalized_period}的未知问题final结果。")
        try:
            data_bytes = data_path.read_bytes()
            data = json.loads(data_bytes.decode("utf-8"))
            metadata = json.loads(metadata_path.read_text("utf-8"))
            validate_kongtong_unknown_issue_final(data)
        except Exception as exc:
            if isinstance(exc, (ReportCycleIntegrityError, ReportCycleNotFoundError)):
                raise
            raise ReportCycleIntegrityError(f"未知问题final artifact损坏或无效：{exc}") from exc
        if (
            metadata.get("schemaVersion") != METADATA_SCHEMA_VERSION
            or metadata.get("customerId") != canonical_id
            or metadata.get("reportType") != "monthly"
            or metadata.get("periodKey") != normalized_period
            or metadata.get("module") != "unknownIssueFinal"
            or data.get("period_key") != normalized_period
        ):
            raise ReportCycleIntegrityError("未知问题final目录、数据与metadata身份不一致。")
        status = metadata.get("status")
        if status not in {"draft", "confirmed"} or data.get("status") != status:
            raise ReportCycleIntegrityError("未知问题final状态不一致。")
        if status == "confirmed" and not metadata.get("confirmedAt"):
            raise ReportCycleIntegrityError("未知问题final确认时间缺失。")
        actual = _sha256(data_bytes)
        if metadata.get("finalResultSha256") != actual or metadata.get("dataSha256") != actual:
            raise ReportCycleIntegrityError("未知问题final SHA256校验失败。")
        lineage = data["source_lineage"]
        for data_key, metadata_key in (
            ("stage_a_result_sha256", "stageAResultSha256"),
            ("stage_a_knowledge_sha256", "stageAKnowledgeSha256"),
            ("stage_b_knowledge_sha256", "stageBKnowledgeSha256"),
            ("knowledge_version_changed", "knowledgeVersionChanged"),
        ):
            if lineage.get(data_key) != metadata.get(metadata_key):
                raise ReportCycleIntegrityError("未知问题final来源SHA与metadata不一致。")
        if require_confirmed and status != "confirmed":
            raise ReportCycleNotConfirmedError("该月份未知问题final结果仍为待确认状态。")
        return ReportCycleArtifactRecord(data=data, metadata=metadata)

    def confirm_unknown_issue_final(self, customer_id: str, period_key: str) -> ReportCycleArtifactRecord:
        with self._lock:
            record = self.load_unknown_issue_final(customer_id, period_key, require_confirmed=False)
            if record.status != "draft":
                raise ReportCycleIntegrityError("该月份未知问题final结果不是待确认状态。")
            data = deepcopy(dict(record.data))
            metadata = deepcopy(dict(record.metadata))
            data["status"] = "confirmed"
            data_bytes = _json_bytes(data)
            now = _utc_now()
            metadata.update(
                status="confirmed", updatedAt=now, confirmedAt=now,
                finalResultSha256=_sha256(data_bytes), dataSha256=_sha256(data_bytes),
            )
            directory = self.cycle_directory(customer_id, period_key)
            self._atomic_write(directory / UNKNOWN_ISSUE_FINAL_DATA_FILENAME, data_bytes)
            self._atomic_write(directory / UNKNOWN_ISSUE_FINAL_METADATA_FILENAME, _json_bytes(metadata))
        return ReportCycleArtifactRecord(data=data, metadata=metadata)

    def save_unknown_issue_final_excel_draft(
        self,
        customer_id: str,
        period_key: str,
        data: Mapping[str, Any],
        *,
        source_files: Sequence[Mapping[str, Any]] = (),
    ) -> ReportCycleArtifactRecord:
        """Persist an imported final-result workbook as a draft artifact.

        The payload must already be the report-facing projection produced by
        ``parse_final_result_excel``; this method never fabricates Stage B
        lineage.
        """

        from app.services.kongtong_unknown_issue_final_excel_import import (
            validate_kongtong_unknown_issue_final_excel,
        )

        canonical_id = canonical_customer_id(customer_id)
        normalized_period = normalize_period_key(period_key)
        if canonical_id != "kongtong":
            raise ReportCycleIntegrityError("未知问题final artifact当前仅支持崆峒胜境。")
        payload = deepcopy(dict(data))
        payload["status"] = "draft"
        try:
            validate_kongtong_unknown_issue_final_excel(payload)
        except Exception as exc:
            raise ReportCycleIntegrityError(f"未知问题Excel导入结果无效：{exc}") from exc
        if payload.get("period_key") != normalized_period:
            raise ReportCycleIntegrityError("未知问题Excel导入结果与目标月份不一致。")
        directory = self.cycle_directory(canonical_id, normalized_period)
        data_path = directory / UNKNOWN_ISSUE_FINAL_EXCEL_DATA_FILENAME
        metadata_path = directory / UNKNOWN_ISSUE_FINAL_EXCEL_METADATA_FILENAME
        with self._lock:
            now = _utc_now()
            created_at = now
            if data_path.exists() != metadata_path.exists():
                raise ReportCycleIntegrityError("未知问题Excel导入artifact文件不完整，禁止覆盖。")
            if metadata_path.is_file():
                existing = self.load_unknown_issue_final_excel(
                    canonical_id, normalized_period, require_confirmed=False
                )
                if existing.status == "confirmed":
                    raise MonthlyUnknownIssueFinalConfirmedOverwriteError(
                        "该月份Excel导入的未知问题结果已经确认，禁止无提示覆盖。"
                    )
                created_at = str(existing.metadata.get("createdAt") or now)
            data_bytes = _json_bytes(payload)
            metadata = {
                "schemaVersion": METADATA_SCHEMA_VERSION,
                "customerId": canonical_id,
                "displayName": payload["display_name"],
                "reportType": "monthly",
                "periodKey": normalized_period,
                "module": "unknownIssueFinalExcel",
                "source": "excel_import",
                "status": "draft",
                "createdAt": created_at,
                "updatedAt": now,
                "confirmedAt": None,
                "itemCount": len(payload["items"]),
                "sourceFiles": [dict(item) for item in (source_files or payload.get("source_files") or ())],
                "dataSha256": _sha256(data_bytes),
            }
            self._atomic_write(data_path, data_bytes)
            self._atomic_write(metadata_path, _json_bytes(metadata))
        return ReportCycleArtifactRecord(data=payload, metadata=metadata)

    def load_unknown_issue_final_excel(
        self, customer_id: str, period_key: str, *, require_confirmed: bool = True
    ) -> ReportCycleArtifactRecord:
        from app.services.kongtong_unknown_issue_final_excel_import import (
            validate_kongtong_unknown_issue_final_excel,
        )

        canonical_id = canonical_customer_id(customer_id)
        normalized_period = normalize_period_key(period_key)
        directory = self.cycle_directory(canonical_id, normalized_period)
        data_path = directory / UNKNOWN_ISSUE_FINAL_EXCEL_DATA_FILENAME
        metadata_path = directory / UNKNOWN_ISSUE_FINAL_EXCEL_METADATA_FILENAME
        if not data_path.is_file() or not metadata_path.is_file():
            raise ReportCycleNotFoundError(
                f"未找到{canonical_id} {normalized_period}的Excel导入未知问题结果。"
            )
        try:
            data_bytes = data_path.read_bytes()
            data = json.loads(data_bytes.decode("utf-8"))
            metadata = json.loads(metadata_path.read_text("utf-8"))
            validate_kongtong_unknown_issue_final_excel(data)
        except Exception as exc:
            if isinstance(exc, (ReportCycleIntegrityError, ReportCycleNotFoundError)):
                raise
            raise ReportCycleIntegrityError(f"未知问题Excel导入artifact损坏或无效：{exc}") from exc
        if (
            metadata.get("schemaVersion") != METADATA_SCHEMA_VERSION
            or metadata.get("customerId") != canonical_id
            or metadata.get("reportType") != "monthly"
            or metadata.get("periodKey") != normalized_period
            or metadata.get("module") != "unknownIssueFinalExcel"
            or metadata.get("source") != "excel_import"
            or data.get("period_key") != normalized_period
        ):
            raise ReportCycleIntegrityError("未知问题Excel导入目录、数据与metadata身份不一致。")
        status = metadata.get("status")
        if status not in {"draft", "confirmed"} or data.get("status") != status:
            raise ReportCycleIntegrityError("未知问题Excel导入状态不一致。")
        if status == "confirmed" and not metadata.get("confirmedAt"):
            raise ReportCycleIntegrityError("未知问题Excel导入确认时间缺失。")
        if metadata.get("dataSha256") != _sha256(data_bytes):
            raise ReportCycleIntegrityError("未知问题Excel导入SHA256校验失败。")
        if require_confirmed and status != "confirmed":
            raise ReportCycleNotConfirmedError("该月份Excel导入的未知问题结果仍为待确认状态。")
        return ReportCycleArtifactRecord(data=data, metadata=metadata)

    def confirm_unknown_issue_final_excel(
        self, customer_id: str, period_key: str
    ) -> ReportCycleArtifactRecord:
        with self._lock:
            record = self.load_unknown_issue_final_excel(
                customer_id, period_key, require_confirmed=False
            )
            if record.status != "draft":
                raise ReportCycleIntegrityError("该月份Excel导入的未知问题结果不是待确认状态。")
            data = deepcopy(dict(record.data))
            metadata = deepcopy(dict(record.metadata))
            data["status"] = "confirmed"
            data_bytes = _json_bytes(data)
            now = _utc_now()
            metadata.update(
                status="confirmed",
                updatedAt=now,
                confirmedAt=now,
                dataSha256=_sha256(data_bytes),
            )
            directory = self.cycle_directory(customer_id, period_key)
            self._atomic_write(directory / UNKNOWN_ISSUE_FINAL_EXCEL_DATA_FILENAME, data_bytes)
            self._atomic_write(
                directory / UNKNOWN_ISSUE_FINAL_EXCEL_METADATA_FILENAME, _json_bytes(metadata)
            )
        return ReportCycleArtifactRecord(data=data, metadata=metadata)


__all__ = [
    "DATA_CLEANING_DATA_FILENAME",
    "DATA_CLEANING_METADATA_FILENAME",
    "CURRENT_SOURCE_ROLE",
    "DEFAULT_MONTHLY_CYCLE_STORE_ROOT",
    "MONTHLY_DATA_CLEANING_SCHEMA_VERSION",
    "MONTHLY_HOT_INTENT_SCHEMA_VERSION",
    "PREVIOUS_SOURCE_ROLE",
    "MonthlyDataCleaningConfirmedOverwriteError",
    "MonthlyHotIntentConfirmedOverwriteError",
    "MonthlyUnknownIssueStageAConfirmedOverwriteError",
    "MonthlyUnknownIssueFinalConfirmedOverwriteError",
    "MonthlyReportCycleStore",
    "UNKNOWN_ISSUE_STAGE_A_DATA_FILENAME",
    "UNKNOWN_ISSUE_STAGE_A_INPUT_FILENAME",
    "UNKNOWN_ISSUE_STAGE_A_METADATA_FILENAME",
    "UNKNOWN_ISSUE_FINAL_DATA_FILENAME",
    "UNKNOWN_ISSUE_FINAL_EXCEL_DATA_FILENAME",
    "UNKNOWN_ISSUE_FINAL_EXCEL_METADATA_FILENAME",
    "UNKNOWN_ISSUE_FINAL_METADATA_FILENAME",
    "monthly_date_range",
    "normalize_period_key",
    "sanitize_source_file_name",
]
