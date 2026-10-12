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
UNKNOWN_ISSUE_DATA_FILENAME = "unknown-issue.json"
UNKNOWN_ISSUE_METADATA_FILENAME = "unknown-issue-metadata.json"
CLEANED_DATA_SCHEMA_VERSION = "1.0.0"
METADATA_SCHEMA_VERSION = "1.0.0"
HOT_INTENT_SCHEMA_VERSION = "1.0.0"
UNKNOWN_ISSUE_SCHEMA_VERSION = "1.0.0"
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


def _validate_unknown_issue_data(data: Mapping[str, Any]) -> tuple[str, date, date]:
    if data.get("schemaVersion") != UNKNOWN_ISSUE_SCHEMA_VERSION:
        raise ReportCycleIntegrityError("unknown-issue数据版本不受支持。")
    client = _normalize_client(data.get("client"))
    period = data.get("reportPeriod")
    if not isinstance(period, Mapping):
        raise ReportCycleIntegrityError("unknown-issue缺少报告周期。")
    start = _parse_date(period.get("startDate"), label="未知问题周期开始日期")
    end = _parse_date(period.get("endDate"), label="未知问题周期结束日期")
    if end < start:
        raise ReportCycleIntegrityError("未知问题周期结束日期不能早于开始日期。")
    analysis = data.get("unknownIssues")
    if not isinstance(analysis, Mapping):
        raise ReportCycleIntegrityError("unknown-issue缺少完整分析结果。")
    source = analysis.get("source")
    classification = analysis.get("classification")
    required_lists = (
        "knowledgeMatches",
        "manualReview",
        "newFaqReviews",
        "finalNewFaqCandidates",
    )
    if not isinstance(source, Mapping) or not isinstance(source.get("rows"), list):
        raise ReportCycleIntegrityError("unknown-issue缺少原始问题证据。")
    knowledge_report_data = analysis.get("knowledgeBaseReportData")
    if not isinstance(knowledge_report_data, Mapping) or not isinstance(
        knowledge_report_data.get("items"), list
    ):
        raise ReportCycleIntegrityError("unknown-issue缺少周报所需的完整知识库数据。")
    if not isinstance(classification, Mapping) or not isinstance(
        classification.get("allGroups"), list
    ):
        raise ReportCycleIntegrityError("unknown-issue缺少完整清洗归并结果。")
    if any(not isinstance(analysis.get(name), list) for name in required_lists):
        raise ReportCycleIntegrityError("unknown-issue缺少知识库匹配或人工审核结果。")
    groups = classification["allGroups"]
    issue_ids = [item.get("issueId") for item in groups if isinstance(item, Mapping)]
    if len(issue_ids) != len(groups) or len(set(issue_ids)) != len(issue_ids):
        raise ReportCycleIntegrityError("unknown-issue问题组标识缺失或重复。")
    final_candidates = analysis["finalNewFaqCandidates"]
    candidate_ids = [
        item.get("issueId") for item in final_candidates if isinstance(item, Mapping)
    ]
    if len(candidate_ids) != len(final_candidates) or len(set(candidate_ids)) != len(candidate_ids):
        raise ReportCycleIntegrityError("unknown-issue新增问题候选标识缺失或重复。")
    if not set(candidate_ids).issubset(set(issue_ids)):
        raise ReportCycleIntegrityError("unknown-issue新增问题候选引用了不存在的问题组。")
    candidate_reviews = analysis.get("candidateReviews")
    final_questions = analysis.get("finalNewQuestions")
    if candidate_reviews is not None:
        if not isinstance(candidate_reviews, list) or not isinstance(final_questions, list):
            raise ReportCycleIntegrityError("未知问题人工审核结果格式无效。")
        manual_ids = {
            item.get("issueId") for item in analysis["manualReview"] if isinstance(item, Mapping)
        }
        reviewed_keys: list[tuple[str, str]] = []
        reviewed_candidate_ids: set[str] = set()
        retained_texts: set[str] = set()
        for item in candidate_reviews:
            if not isinstance(item, Mapping):
                raise ReportCycleIntegrityError("未知问题人工审核结果必须为对象。")
            source_type = item.get("sourceType", "ai_candidate")
            source_id = item.get("sourceId") or item.get("issueId")
            if source_type not in {"ai_candidate", "manual_confirm", "manual_add"}:
                raise ReportCycleIntegrityError("未知问题人工审核来源无效。")
            if not isinstance(source_id, str) or not source_id.strip():
                raise ReportCycleIntegrityError("未知问题人工审核来源标识不能为空。")
            key = (source_type, source_id.strip())
            if key in reviewed_keys:
                raise ReportCycleIntegrityError("未知问题人工审核来源重复。")
            reviewed_keys.append(key)
            if source_type == "ai_candidate":
                if source_id not in candidate_ids:
                    raise ReportCycleIntegrityError("未知问题人工审核引用了无效的新增FAQ候选。")
                reviewed_candidate_ids.add(source_id)
            elif source_type == "manual_confirm" and source_id not in manual_ids:
                raise ReportCycleIntegrityError("未知问题人工审核引用了无效的部分匹配项。")
            if not isinstance(item.get("retained"), bool):
                raise ReportCycleIntegrityError("候选问题保留状态必须为布尔值。")
            question = item.get("questionText")
            if not isinstance(question, str) or not question.strip():
                raise ReportCycleIntegrityError("候选问题的最终文本不能为空。")
            if item["retained"]:
                normalized = question.strip()
                if normalized in retained_texts:
                    raise ReportCycleIntegrityError("本期新增问题存在完全相同的重复文本。")
                retained_texts.add(normalized)
        if reviewed_candidate_ids != set(candidate_ids):
            raise ReportCycleIntegrityError("必须完整审核全部新增问题候选。")
        retained = [item for item in candidate_reviews if item["retained"]]
        if final_questions != retained:
            raise ReportCycleIntegrityError("finalNewQuestions必须只包含人工确认保留的问题。")
    elif final_questions is not None:
        raise ReportCycleIntegrityError("finalNewQuestions缺少对应的候选审核记录。")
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

    def save_unknown_issue_draft(
        self,
        client: str,
        start_date: date,
        end_date: date,
        data: Mapping[str, Any],
        *,
        source_files: Sequence[Mapping[str, Any]] = (),
    ) -> ReportCycleArtifactRecord:
        """Save a complete unknown-issue analysis in an existing confirmed cycle."""

        cycle = self.load_cycle(client, start_date, end_date, require_confirmed=True)
        payload = deepcopy(dict(data))
        stored_client, stored_start, stored_end = _validate_unknown_issue_data(payload)
        if (stored_client, stored_start, stored_end) != (
            _normalize_client(client),
            start_date,
            end_date,
        ):
            raise ReportCycleIntegrityError("未知问题结果与目标客户或报告周期不一致。")
        cycle_period = cycle.cleaned_data["reportPeriod"]
        if (
            cycle.cleaned_data["client"] != stored_client
            or cycle_period["startDate"] != stored_start.isoformat()
            or cycle_period["endDate"] != stored_end.isoformat()
        ):
            raise ReportCycleIntegrityError("未知问题结果不能写入错误的报告周期。")

        directory = self.cycle_directory(client, start_date, end_date)
        data_path = directory / UNKNOWN_ISSUE_DATA_FILENAME
        metadata_path = directory / UNKNOWN_ISSUE_METADATA_FILENAME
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
            "module": "unknownIssue",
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

    def load_unknown_issue(
        self,
        client: str,
        start_date: date,
        end_date: date,
        *,
        require_confirmed: bool = True,
    ) -> ReportCycleArtifactRecord:
        self.load_cycle(client, start_date, end_date, require_confirmed=False)
        directory = self.cycle_directory(client, start_date, end_date)
        data_path = directory / UNKNOWN_ISSUE_DATA_FILENAME
        metadata_path = directory / UNKNOWN_ISSUE_METADATA_FILENAME
        if not data_path.is_file() or not metadata_path.is_file():
            raise ReportCycleNotFoundError(
                f"未找到{client} {start_date.isoformat()}至{end_date.isoformat()}的未知问题结果。"
            )
        try:
            data_bytes = data_path.read_bytes()
            data = json.loads(data_bytes.decode("utf-8"))
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ReportCycleIntegrityError("未知问题周期数据损坏或无法读取。") from exc
        stored_client, stored_start, stored_end = _validate_unknown_issue_data(data)
        if (stored_client, stored_start, stored_end) != (
            _normalize_client(client), start_date, end_date
        ):
            raise ReportCycleIntegrityError("未知问题目录与数据中的客户或日期不一致。")
        if metadata.get("dataSha256") != _sha256_bytes(data_bytes):
            raise ReportCycleIntegrityError("未知问题数据与metadata校验值不一致。")
        if metadata.get("status") not in {_STATUS_DRAFT, _STATUS_CONFIRMED}:
            raise ReportCycleIntegrityError("未知问题审核状态无效。")
        if require_confirmed and metadata["status"] != _STATUS_CONFIRMED:
            raise ReportCycleNotConfirmedError("该报告周期的未知问题仍为待确认状态。")
        return ReportCycleArtifactRecord(data=data, metadata=metadata)

    def update_final_new_questions(
        self,
        client: str,
        start_date: date,
        end_date: date,
        decisions: Sequence[Mapping[str, Any]],
    ) -> ReportCycleArtifactRecord:
        """Save human decisions without accepting a replacement AI analysis payload."""

        with self._lock:
            self.load_cycle(client, start_date, end_date, require_confirmed=True)
            record = self.load_unknown_issue(
                client, start_date, end_date, require_confirmed=False
            )
            if record.status != _STATUS_DRAFT:
                raise ReportCycleIntegrityError("已确认的未知问题结果不能直接修改，请重新分析。")
            data = deepcopy(dict(record.data))
            analysis = data["unknownIssues"]
            candidates = {
                item["issueId"]: item for item in analysis["finalNewFaqCandidates"]
            }
            groups = {
                item["issueId"]: item for item in analysis["classification"]["allGroups"]
            }
            manual_items = {
                item["issueId"]: item for item in analysis["manualReview"]
            }
            existing_reviews = {
                (
                    str(item.get("sourceType") or "ai_candidate"),
                    str(item.get("sourceId") or item.get("issueId") or ""),
                ): item
                for item in (analysis.get("candidateReviews") or [])
                if isinstance(item, Mapping)
            }
            submitted_candidates: dict[str, Mapping[str, Any]] = {}
            submitted_extras: list[Mapping[str, Any]] = []
            submitted_keys: set[tuple[str, str]] = set()
            retained_texts: set[str] = set()
            for index, item in enumerate(decisions, start=1):
                if not isinstance(item, Mapping):
                    raise ReportCycleIntegrityError(f"第{index}项人工审核结果必须为对象。")
                source_type = str(item.get("sourceType") or "ai_candidate").strip()
                source_id = str(item.get("sourceId") or item.get("issueId") or "").strip()
                if source_type not in {"ai_candidate", "manual_confirm", "manual_add"}:
                    raise ReportCycleIntegrityError(f"第{index}项人工审核来源无效。")
                if not source_id:
                    raise ReportCycleIntegrityError(f"第{index}项人工审核来源标识不能为空。")
                key = (source_type, source_id)
                if key in submitted_keys:
                    raise ReportCycleIntegrityError(f"人工审核重复提交来源：{source_id}。")
                submitted_keys.add(key)
                retained = item.get("retained")
                if not isinstance(retained, bool):
                    raise ReportCycleIntegrityError(f"问题{source_id}缺少明确的保留状态。")
                if source_type == "ai_candidate":
                    if source_id not in candidates:
                        raise ReportCycleIntegrityError(f"人工审核引用了无效的问题组：{source_id}。")
                    source_item = candidates[source_id]
                    default_question = source_item["standardQuestion"]
                    category = source_item.get("category", "")
                elif source_type == "manual_confirm":
                    if source_id not in manual_items or source_id not in groups:
                        raise ReportCycleIntegrityError(f"人工审核引用了无效的部分匹配项：{source_id}。")
                    source_item = groups[source_id]
                    default_question = source_item["standardQuestion"]
                    category = source_item.get("category", "")
                else:
                    default_question = ""
                    category = ""
                question = str(item.get("questionText") or default_question).strip()
                if not question:
                    raise ReportCycleIntegrityError(f"问题{source_id}的最终问题文本不能为空。")
                if retained:
                    normalized = question
                    if normalized in retained_texts:
                        raise ReportCycleIntegrityError("本期新增问题存在完全相同的重复文本。")
                    retained_texts.add(normalized)
                existing_item = existing_reviews.get(key)
                if existing_item is not None:
                    normalized_item = deepcopy(dict(existing_item))
                    normalized_item["questionText"] = question
                    normalized_item["retained"] = retained
                else:
                    normalized_item = {
                        "issueId": source_id,
                        "sourceType": source_type,
                        "sourceId": source_id,
                        "questionText": question,
                        "retained": retained,
                        "category": category,
                        "sourceStandardQuestion": default_question or question,
                    }
                if source_type == "ai_candidate":
                    submitted_candidates[source_id] = normalized_item
                else:
                    submitted_extras.append(normalized_item)
            if set(submitted_candidates) != set(candidates):
                missing = sorted(set(candidates) - set(submitted_candidates))
                raise ReportCycleIntegrityError(
                    f"人工审核尚未覆盖全部新增问题候选：{missing}。"
                )
            analysis["candidateReviews"] = [
                submitted_candidates[item["issueId"]]
                for item in analysis["finalNewFaqCandidates"]
            ] + submitted_extras
            analysis["finalNewQuestions"] = [
                item for item in analysis["candidateReviews"] if item["retained"]
            ]
            _validate_unknown_issue_data(data)
            data_bytes = _canonical_json_bytes(data)
            metadata = deepcopy(dict(record.metadata))
            metadata["updatedAt"] = _utc_now()
            metadata["dataSha256"] = _sha256_bytes(data_bytes)
            directory = self.cycle_directory(client, start_date, end_date)
            self._atomic_write(directory / UNKNOWN_ISSUE_DATA_FILENAME, data_bytes)
            self._atomic_write(
                directory / UNKNOWN_ISSUE_METADATA_FILENAME,
                _canonical_json_bytes(metadata),
            )
        return ReportCycleArtifactRecord(data=data, metadata=metadata)

    def reopen_unknown_issue_for_edit(
        self, client: str, start_date: date, end_date: date
    ) -> ReportCycleArtifactRecord:
        """Return a confirmed review to draft without changing its saved analysis or decisions."""

        with self._lock:
            self.load_cycle(client, start_date, end_date, require_confirmed=True)
            record = self.load_unknown_issue(
                client, start_date, end_date, require_confirmed=False
            )
            if record.status != _STATUS_CONFIRMED:
                raise ReportCycleIntegrityError("只有已确认的未知问题结果可以进入编辑状态。")
            metadata = deepcopy(dict(record.metadata))
            metadata["status"] = _STATUS_DRAFT
            metadata["updatedAt"] = _utc_now()
            metadata["confirmedAt"] = None
            path = self.cycle_directory(client, start_date, end_date) / UNKNOWN_ISSUE_METADATA_FILENAME
            self._atomic_write(path, _canonical_json_bytes(metadata))
        return ReportCycleArtifactRecord(data=record.data, metadata=metadata)

    def confirm_unknown_issue(
        self, client: str, start_date: date, end_date: date
    ) -> ReportCycleArtifactRecord:
        with self._lock:
            self.load_cycle(client, start_date, end_date, require_confirmed=True)
            record = self.load_unknown_issue(
                client, start_date, end_date, require_confirmed=False
            )
            if record.status != _STATUS_DRAFT:
                raise ReportCycleIntegrityError("该报告周期的未知问题不是待确认状态。")
            if record.data["unknownIssues"].get("candidateReviews") is None:
                raise ReportCycleIntegrityError("请先完成人工筛选本期新增问题。")
            metadata = deepcopy(dict(record.metadata))
            now = _utc_now()
            metadata["status"] = _STATUS_CONFIRMED
            metadata["updatedAt"] = now
            metadata["confirmedAt"] = now
            path = self.cycle_directory(client, start_date, end_date) / UNKNOWN_ISSUE_METADATA_FILENAME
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
        try:
            unknown_issue = self.load_unknown_issue(
                client, start_date, end_date, require_confirmed=False
            )
            unknown_issue_status = unknown_issue.status
        except ReportCycleNotFoundError:
            unknown_issue_status = "missing"
        # 同仁医院：AI 未知问题未确认时，若该周期已有「已确认的手动新增问题」，
        # 周报按已确认放行；不伪造任何 AI 分析结果。
        from app.services.manual_new_questions_store import (
            ManualNewQuestionsStore,
            resolve_unknown_issue_status,
        )

        manual_payload = None
        try:
            manual_payload = ManualNewQuestionsStore(self).load(
                client, start_date, end_date
            )
        except Exception:  # 手动模块异常不得影响原有状态查询
            manual_payload = None
        ai_status = unknown_issue_status
        return {
            "cleanedData": cycle.status,
            "hotIntent": hot_intent_status,
            "unknownIssue": resolve_unknown_issue_status(ai_status, manual_payload),
        }

    def list_cycles(self, *, require_confirmed: bool = False) -> list[ReportCycleRecord]:
        """List stored cycles newest first without exposing storage paths."""

        if not self.root.is_dir():
            return []
        records: list[ReportCycleRecord] = []
        for client_directory in self.root.iterdir():
            if not client_directory.is_dir():
                continue
            for cycle_directory in client_directory.iterdir():
                if not cycle_directory.is_dir():
                    continue
                metadata_path = cycle_directory / METADATA_FILENAME
                if not metadata_path.is_file():
                    continue
                try:
                    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                    client = _normalize_client(metadata.get("client"))
                    period = metadata.get("reportPeriod")
                    if not isinstance(period, Mapping):
                        raise ReportCycleIntegrityError("周期metadata缺少报告周期。")
                    start = _parse_date(period.get("startDate"), label="报告周期开始日期")
                    end = _parse_date(period.get("endDate"), label="报告周期结束日期")
                    record = self.load_cycle(
                        client, start, end, require_confirmed=require_confirmed
                    )
                except ReportCycleNotConfirmedError:
                    continue
                except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                    raise ReportCycleIntegrityError("周期metadata损坏或无法读取。") from exc
                records.append(record)
        records.sort(
            key=lambda item: (
                item.cleaned_data["reportPeriod"]["endDate"],
                item.cleaned_data["reportPeriod"]["startDate"],
                item.cleaned_data["client"],
            ),
            reverse=True,
        )
        return records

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
    "UNKNOWN_ISSUE_DATA_FILENAME",
    "UNKNOWN_ISSUE_METADATA_FILENAME",
    "UNKNOWN_ISSUE_SCHEMA_VERSION",
]
