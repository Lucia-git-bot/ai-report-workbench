"""Local, file-backed storage for reviewed report-cycle business data."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import unicodedata
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from uuid import uuid4


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CYCLE_STORE_ROOT = PROJECT_ROOT / "data" / "report_cycles"
CLEANED_DATA_FILENAME = "cleaned-data.json"
METADATA_FILENAME = "metadata.json"
HOT_INTENT_DATA_FILENAME = "hot-intent.json"
HOT_INTENT_METADATA_FILENAME = "hot-intent-metadata.json"
CLEANED_DATA_SCHEMA_VERSION = "1.0.0"
METADATA_SCHEMA_VERSION = "1.0.0"
HOT_INTENT_SCHEMA_VERSION = "1.0.0"
_STATUS_DRAFT = "draft"
_STATUS_CONFIRMED = "confirmed"


class ReportCycleStoreError(Exception):
    """A cycle cannot be safely stored or read."""


class ReportCycleNotFoundError(ReportCycleStoreError):
    """The requested cycle does not exist."""


class ReportCycleNotConfirmedError(ReportCycleStoreError):
    """The requested cycle exists but has not been confirmed."""


class PreviousCycleNotFoundError(ReportCycleStoreError):
    """No contiguous confirmed previous cycle is available."""


class ReportCycleIntegrityError(ReportCycleStoreError):
    """Stored JSON is incomplete, inconsistent, or corrupt."""


@dataclass(frozen=True)
class ReportCycleRecord:
    cleaned_data: Mapping[str, Any]
    metadata: Mapping[str, Any]

    @property
    def status(self) -> str:
        return str(self.metadata["status"])


@dataclass(frozen=True)
class ReportCycleArtifactRecord:
    data: Mapping[str, Any]
    metadata: Mapping[str, Any]

    @property
    def status(self) -> str:
        return str(self.metadata["status"])


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _canonical_json_bytes(value: Mapping[str, Any]) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _normalize_client(client: object) -> str:
    normalized = unicodedata.normalize("NFKC", str(client or "")).strip()
    if not normalized:
        raise ReportCycleStoreError("客户名称不能为空。")
    return normalized


def _parse_date(value: object, *, label: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError) as exc:
        raise ReportCycleStoreError(f"{label}必须使用YYYY-MM-DD格式。") from exc


def _client_directory_name(client: str) -> str:
    safe = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff._-]+", "_", client).strip("._-")
    safe = (safe or "client")[:48]
    digest = hashlib.sha256(client.encode("utf-8")).hexdigest()[:10]
    return f"{safe}-{digest}"


def _validate_cleaned_data(data: Mapping[str, Any]) -> tuple[str, date, date]:
    if data.get("schemaVersion") != CLEANED_DATA_SCHEMA_VERSION:
        raise ReportCycleIntegrityError("cleaned-data版本不受支持。")
    client = _normalize_client(data.get("client"))
    period = data.get("reportPeriod")
    if not isinstance(period, Mapping):
        raise ReportCycleIntegrityError("cleaned-data缺少报告周期。")
    start = _parse_date(period.get("startDate"), label="报告周期开始日期")
    end = _parse_date(period.get("endDate"), label="报告周期结束日期")
    if end < start:
        raise ReportCycleIntegrityError("报告周期结束日期不能早于开始日期。")
    required_sections = (
        "callOverview",
        "answerWithin20Seconds",
        "satisfaction",
        "aiAutoResolution",
    )
    business_data = data.get("businessData")
    if not isinstance(business_data, Mapping):
        raise ReportCycleIntegrityError("cleaned-data缺少基础业务数据。")
    missing = [name for name in required_sections if not isinstance(business_data.get(name), Mapping)]
    if missing:
        raise ReportCycleIntegrityError(f"cleaned-data缺少基础业务数据：{'、'.join(missing)}。")
    rolling = data.get("rollingState")
    if not isinstance(rolling, Mapping) or not isinstance(rolling.get("callRecords"), list):
        raise ReportCycleIntegrityError("cleaned-data缺少通话明细滚动状态。")
    return client, start, end


def _validate_hot_intent_data(data: Mapping[str, Any]) -> tuple[str, date, date]:
    if data.get("schemaVersion") != HOT_INTENT_SCHEMA_VERSION:
        raise ReportCycleIntegrityError("hot-intent数据版本不受支持。")
    client = _normalize_client(data.get("client"))
    period = data.get("reportPeriod")
    if not isinstance(period, Mapping):
        raise ReportCycleIntegrityError("hot-intent缺少报告周期。")
    start = _parse_date(period.get("startDate"), label="热门意图周期开始日期")
    end = _parse_date(period.get("endDate"), label="热门意图周期结束日期")
    hot_intents = data.get("hotIntents")
    if not isinstance(hot_intents, Mapping):
        raise ReportCycleIntegrityError("hot-intent缺少分析结果。")
    items = hot_intents.get("allIntents")
    if not isinstance(items, list):
        raise ReportCycleIntegrityError("hot-intent缺少完整意图列表。")
    expected_ranks = list(range(1, len(items) + 1))
    if [item.get("rank") for item in items if isinstance(item, Mapping)] != expected_ranks:
        raise ReportCycleIntegrityError("hot-intent完整意图列表排名必须从1开始连续排列。")
    if hot_intents.get("totalValidIntentCount") != len(items):
        raise ReportCycleIntegrityError("hot-intent有效意图数与完整列表不一致。")
    try:
        total_hits = sum(item["hitCount"] for item in items)
    except (KeyError, TypeError) as exc:
        raise ReportCycleIntegrityError("hot-intent完整意图列表缺少有效命中次数。") from exc
    if hot_intents.get("totalHitCount") != total_hits:
        raise ReportCycleIntegrityError("hot-intent总命中次数与完整列表不一致。")
    if hot_intents.get("top20") != items[:20] or hot_intents.get("top3") != items[:3]:
        raise ReportCycleIntegrityError("hot-intent的Top20或Top3与完整意图列表不一致。")
    long_tail = hot_intents.get("longTail")
    if not isinstance(long_tail, Mapping) or long_tail.get("items") != items[20:]:
        raise ReportCycleIntegrityError("hot-intent长尾与完整意图列表不一致。")
    return client, start, end


class ReportCycleStore:
    """Store one reviewed dataset per client and report period without a database."""

    def __init__(self, root: str | Path = DEFAULT_CYCLE_STORE_ROOT):
        self.root = Path(root)
        self._lock = threading.RLock()

    def cycle_directory(self, client: str, start_date: date, end_date: date) -> Path:
        normalized = _normalize_client(client)
        period_name = f"{start_date.isoformat()}_{end_date.isoformat()}"
        return self.root / _client_directory_name(normalized) / period_name

    @staticmethod
    def source_file_metadata(source: str | Path, *, role: str) -> dict[str, Any]:
        path = Path(source)
        if not path.is_file():
            raise ReportCycleStoreError(f"{role}文件不存在或无法读取。")
        digest = hashlib.sha256()
        try:
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            size = path.stat().st_size
        except OSError as exc:
            raise ReportCycleStoreError(f"{role}文件元数据无法读取。") from exc
        return {
            "role": role,
            "fileName": path.name,
            "sizeBytes": size,
            "sha256": digest.hexdigest(),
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
            raise ReportCycleStoreError(f"周期数据无法安全写入：{path.name}。") from exc

    def save_draft(
        self,
        cleaned_data: Mapping[str, Any],
        *,
        source_files: Sequence[Mapping[str, Any]],
    ) -> ReportCycleRecord:
        payload = deepcopy(dict(cleaned_data))
        client, start, end = _validate_cleaned_data(payload)
        cycle_directory = self.cycle_directory(client, start, end)
        cleaned_path = cycle_directory / CLEANED_DATA_FILENAME
        metadata_path = cycle_directory / METADATA_FILENAME
        now = _utc_now()
        created_at = now
        if metadata_path.is_file():
            try:
                old_metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                created_at = str(old_metadata.get("createdAt") or now)
            except (OSError, UnicodeError, json.JSONDecodeError):
                created_at = now
        cleaned_bytes = _canonical_json_bytes(payload)
        metadata = {
            "schemaVersion": METADATA_SCHEMA_VERSION,
            "client": client,
            "reportPeriod": {
                "startDate": start.isoformat(),
                "endDate": end.isoformat(),
            },
            "status": _STATUS_DRAFT,
            "createdAt": created_at,
            "updatedAt": now,
            "confirmedAt": None,
            "sourceFiles": [dict(item) for item in source_files],
            "cleanedDataSha256": _sha256_bytes(cleaned_bytes),
        }
        with self._lock:
            self._atomic_write(cleaned_path, cleaned_bytes)
            self._atomic_write(metadata_path, _canonical_json_bytes(metadata))
        return ReportCycleRecord(cleaned_data=payload, metadata=metadata)

    def load_cycle(
        self,
        client: str,
        start_date: date,
        end_date: date,
        *,
        require_confirmed: bool = True,
    ) -> ReportCycleRecord:
        cycle_directory = self.cycle_directory(client, start_date, end_date)
        cleaned_path = cycle_directory / CLEANED_DATA_FILENAME
        metadata_path = cycle_directory / METADATA_FILENAME
        if not cleaned_path.is_file() or not metadata_path.is_file():
            raise ReportCycleNotFoundError(
                f"未找到{client} {start_date.isoformat()}至{end_date.isoformat()}的周期数据。"
            )
        try:
            cleaned_bytes = cleaned_path.read_bytes()
            cleaned_data = json.loads(cleaned_bytes.decode("utf-8"))
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ReportCycleIntegrityError("周期数据文件损坏或无法读取。") from exc
        stored_client, stored_start, stored_end = _validate_cleaned_data(cleaned_data)
        if (stored_client, stored_start, stored_end) != (
            _normalize_client(client),
            start_date,
            end_date,
        ):
            raise ReportCycleIntegrityError("周期目录与cleaned-data中的客户或日期不一致。")
        if metadata.get("cleanedDataSha256") != _sha256_bytes(cleaned_bytes):
            raise ReportCycleIntegrityError("cleaned-data与metadata校验值不一致，文件可能未完整写入。")
        if metadata.get("status") not in {_STATUS_DRAFT, _STATUS_CONFIRMED}:
            raise ReportCycleIntegrityError("周期数据审核状态无效。")
        if require_confirmed and metadata["status"] != _STATUS_CONFIRMED:
            raise ReportCycleNotConfirmedError("该报告周期仍为待确认状态，不能用于正式后续流程。")
        return ReportCycleRecord(cleaned_data=cleaned_data, metadata=metadata)

    def confirm(self, client: str, start_date: date, end_date: date) -> ReportCycleRecord:
        with self._lock:
            record = self.load_cycle(
                client,
                start_date,
                end_date,
                require_confirmed=False,
            )
            metadata = deepcopy(dict(record.metadata))
            now = _utc_now()
            metadata["status"] = _STATUS_CONFIRMED
            metadata["updatedAt"] = now
            metadata["confirmedAt"] = now
            metadata_path = self.cycle_directory(client, start_date, end_date) / METADATA_FILENAME
            self._atomic_write(metadata_path, _canonical_json_bytes(metadata))
        return ReportCycleRecord(cleaned_data=record.cleaned_data, metadata=metadata)

    def save_hot_intent_draft(
        self,
        client: str,
        start_date: date,
        end_date: date,
        data: Mapping[str, Any],
        *,
        source_files: Sequence[Mapping[str, Any]] = (),
    ) -> ReportCycleArtifactRecord:
        """Save hot-intent results inside an existing report cycle as a draft."""

        cycle = self.load_cycle(client, start_date, end_date, require_confirmed=False)
        payload = deepcopy(dict(data))
        stored_client, stored_start, stored_end = _validate_hot_intent_data(payload)
        if (stored_client, stored_start, stored_end) != (
            _normalize_client(client),
            start_date,
            end_date,
        ):
            raise ReportCycleIntegrityError("热门意图结果与目标客户或报告周期不一致。")
        cycle_period = cycle.cleaned_data["reportPeriod"]
        if (
            cycle.cleaned_data["client"] != stored_client
            or cycle_period["startDate"] != stored_start.isoformat()
            or cycle_period["endDate"] != stored_end.isoformat()
        ):
            raise ReportCycleIntegrityError("热门意图结果不能写入错误的报告周期。")

        directory = self.cycle_directory(client, start_date, end_date)
        data_path = directory / HOT_INTENT_DATA_FILENAME
        metadata_path = directory / HOT_INTENT_METADATA_FILENAME
        now = _utc_now()
        created_at = now
        if metadata_path.is_file():
            try:
                old_metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                created_at = str(old_metadata.get("createdAt") or now)
            except (OSError, UnicodeError, json.JSONDecodeError):
                created_at = now
        data_bytes = _canonical_json_bytes(payload)
        metadata = {
            "schemaVersion": METADATA_SCHEMA_VERSION,
            "client": stored_client,
            "reportPeriod": {
                "startDate": stored_start.isoformat(),
                "endDate": stored_end.isoformat(),
            },
            "module": "hotIntent",
            "status": _STATUS_DRAFT,
            "createdAt": created_at,
            "updatedAt": now,
            "confirmedAt": None,
            "sourceFiles": [dict(item) for item in source_files],
            "dataSha256": _sha256_bytes(data_bytes),
        }
        with self._lock:
            self._atomic_write(data_path, data_bytes)
            self._atomic_write(metadata_path, _canonical_json_bytes(metadata))
        return ReportCycleArtifactRecord(data=payload, metadata=metadata)

    def load_hot_intent(
        self,
        client: str,
        start_date: date,
        end_date: date,
        *,
        require_confirmed: bool = True,
    ) -> ReportCycleArtifactRecord:
        self.load_cycle(client, start_date, end_date, require_confirmed=False)
        directory = self.cycle_directory(client, start_date, end_date)
        data_path = directory / HOT_INTENT_DATA_FILENAME
        metadata_path = directory / HOT_INTENT_METADATA_FILENAME
        if not data_path.is_file() or not metadata_path.is_file():
            raise ReportCycleNotFoundError(
                f"未找到{client} {start_date.isoformat()}至{end_date.isoformat()}的热门意图结果。"
            )
        try:
            data_bytes = data_path.read_bytes()
            data = json.loads(data_bytes.decode("utf-8"))
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ReportCycleIntegrityError("热门意图周期数据损坏或无法读取。") from exc
        stored_client, stored_start, stored_end = _validate_hot_intent_data(data)
        if (stored_client, stored_start, stored_end) != (
            _normalize_client(client), start_date, end_date
        ):
            raise ReportCycleIntegrityError("热门意图目录与数据中的客户或日期不一致。")
        if metadata.get("dataSha256") != _sha256_bytes(data_bytes):
            raise ReportCycleIntegrityError("热门意图数据与metadata校验值不一致。")
        if metadata.get("status") not in {_STATUS_DRAFT, _STATUS_CONFIRMED}:
            raise ReportCycleIntegrityError("热门意图审核状态无效。")
        if require_confirmed and metadata["status"] != _STATUS_CONFIRMED:
            raise ReportCycleNotConfirmedError("该报告周期的热门意图仍为待确认状态。")
        return ReportCycleArtifactRecord(data=data, metadata=metadata)

    def confirm_hot_intent(
        self, client: str, start_date: date, end_date: date
    ) -> ReportCycleArtifactRecord:
        with self._lock:
            record = self.load_hot_intent(
                client, start_date, end_date, require_confirmed=False
            )
            if record.status != _STATUS_DRAFT:
                raise ReportCycleIntegrityError("该报告周期的热门意图不是待确认状态。")
            metadata = deepcopy(dict(record.metadata))
            now = _utc_now()
            metadata["status"] = _STATUS_CONFIRMED
            metadata["updatedAt"] = now
            metadata["confirmedAt"] = now
            path = self.cycle_directory(client, start_date, end_date) / HOT_INTENT_METADATA_FILENAME
            self._atomic_write(path, _canonical_json_bytes(metadata))
        return ReportCycleArtifactRecord(data=record.data, metadata=metadata)

    def module_statuses(
        self, client: str, start_date: date, end_date: date
    ) -> dict[str, str]:
        cycle = self.load_cycle(client, start_date, end_date, require_confirmed=False)
        try:
            hot_intent = self.load_hot_intent(
                client, start_date, end_date, require_confirmed=False
            )
            hot_intent_status = hot_intent.status
        except ReportCycleNotFoundError:
            hot_intent_status = "missing"
        return {"cleanedData": cycle.status, "hotIntent": hot_intent_status}

    def find_previous_confirmed(self, client: str, current_start: date) -> ReportCycleRecord:
        expected_end = current_start - timedelta(days=1)
        client_root = self.root / _client_directory_name(_normalize_client(client))
        if client_root.is_dir():
            for directory in client_root.iterdir():
                if not directory.is_dir():
                    continue
                match = re.fullmatch(r"(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})", directory.name)
                if not match:
                    continue
                try:
                    start = date.fromisoformat(match.group(1))
                    end = date.fromisoformat(match.group(2))
                except ValueError:
                    continue
                if end != expected_end:
                    continue
                try:
                    return self.load_cycle(client, start, end, require_confirmed=True)
                except (ReportCycleNotFoundError, ReportCycleNotConfirmedError):
                    continue
        raise PreviousCycleNotFoundError(
            f"未找到{client}截至{expected_end.isoformat()}的已确认上期数据；"
            "请先确认上一报告周期，或使用report-data.json/含结构化report-data的HTML完成一次性历史初始化。"
        )


__all__ = [
    "CLEANED_DATA_FILENAME",
    "CLEANED_DATA_SCHEMA_VERSION",
    "DEFAULT_CYCLE_STORE_ROOT",
    "HOT_INTENT_DATA_FILENAME",
    "HOT_INTENT_METADATA_FILENAME",
    "HOT_INTENT_SCHEMA_VERSION",
    "METADATA_FILENAME",
    "PreviousCycleNotFoundError",
    "ReportCycleIntegrityError",
    "ReportCycleNotConfirmedError",
    "ReportCycleNotFoundError",
    "ReportCycleArtifactRecord",
    "ReportCycleRecord",
    "ReportCycleStore",
    "ReportCycleStoreError",
]
