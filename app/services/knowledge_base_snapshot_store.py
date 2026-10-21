"""Immutable knowledge-base snapshots and per-cycle bindings.

The weekly report uses the existing knowledge-base workbook parser and the
existing report-cycle directory layout.  This module only persists parsed
snapshots so knowledge-base display no longer depends on the unknown-issue AI
workflow.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import unicodedata
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from uuid import uuid4

from app.services.report_cycle_store import ReportCycleStore
from app.services.report_data_builder import parse_knowledge_base_workbook


SCHEMA_VERSION = "1.0.0"
SNAPSHOT_ROOT_NAME = "knowledge-base-snapshots"
BINDING_FILENAME = "knowledge-base-binding.json"


class KnowledgeBaseSnapshotError(Exception):
    """A knowledge-base snapshot cannot be safely read or persisted."""


@dataclass(frozen=True)
class KnowledgeBaseSnapshot:
    snapshot_id: str
    knowledge: Mapping[str, Any]
    metadata: Mapping[str, Any]

    @property
    def item_count(self) -> int:
        return len(self.knowledge.get("items") or [])

    @property
    def source_file_name(self) -> str:
        return str(self.metadata.get("sourceFileName") or "")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _json_bytes(value: Mapping[str, Any]) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _normalize_client(client: object) -> str:
    normalized = unicodedata.normalize("NFKC", str(client or "")).strip()
    if not normalized:
        raise KnowledgeBaseSnapshotError("客户名称不能为空。")
    return normalized


def _client_directory_name(client: str) -> str:
    safe = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff._-]+", "_", client).strip("._-")
    safe = (safe or "client")[:48]
    digest = hashlib.sha256(client.encode("utf-8")).hexdigest()[:10]
    return f"{safe}-{digest}"


def _snapshot_id(client: str, content_sha256: str) -> str:
    client_digest = hashlib.sha256(client.encode("utf-8")).hexdigest()[:8]
    return f"kb-{client_digest}-{content_sha256[:12]}"


def _content_sha256(items: list[Mapping[str, Any]]) -> str:
    canonical = json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def snapshot_identifier(client: str, knowledge: Mapping[str, Any]) -> str:
    """Return a deterministic identifier for an embedded knowledge snapshot."""

    normalized = {
        **deepcopy(dict(knowledge)),
        "items": [deepcopy(dict(item)) for item in (knowledge.get("items") or [])],
    }
    digest = hashlib.sha256(
        json.dumps(
            normalized,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return _snapshot_id(_normalize_client(client), digest)


class KnowledgeBaseSnapshotStore:
    """Store immutable parsed snapshots next to report-cycle data."""

    def __init__(
        self,
        cycle_store: ReportCycleStore | None = None,
        *,
        root: str | Path | None = None,
    ) -> None:
        self.cycle_store = cycle_store or ReportCycleStore()
        self.root = Path(root) if root is not None else (
            self.cycle_store.root.parent / SNAPSHOT_ROOT_NAME
        )
        self._lock = threading.RLock()

    def _client_directory(self, client: str) -> Path:
        return self.root / _client_directory_name(_normalize_client(client))

    def _snapshot_directory(self, client: str, snapshot_id: str) -> Path:
        return self._client_directory(client) / snapshot_id

    def binding_path(self, client: str, start_date: date, end_date: date) -> Path:
        return self.cycle_store.cycle_directory(client, start_date, end_date) / BINDING_FILENAME

    @staticmethod
    def _atomic_write(path: Path, content: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        try:
            temporary.write_bytes(content)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def save_workbook(
        self,
        client: str,
        source: str | Path,
        *,
        created_at: str | None = None,
        source_file_name: str | None = None,
    ) -> KnowledgeBaseSnapshot:
        """Parse and persist one complete knowledge-base workbook."""

        normalized_client = _normalize_client(client)
        path = Path(source)
        if not path.is_file():
            raise KnowledgeBaseSnapshotError("知识库Excel文件不存在或无法读取。")
        try:
            source_bytes = path.read_bytes()
            knowledge = parse_knowledge_base_workbook(path)
        except Exception as exc:
            raise KnowledgeBaseSnapshotError(f"知识库Excel无法读取：{exc}") from exc
        items = list(knowledge.get("items") or [])
        return self._persist(
            normalized_client,
            knowledge,
            source_file_name=source_file_name or path.name,
            source_sha256=_sha256(source_bytes),
            source_size=len(source_bytes),
            created_at=created_at or _utc_now(),
        )

    def _persist(
        self,
        client: str,
        knowledge: Mapping[str, Any],
        *,
        source_file_name: str,
        source_sha256: str,
        source_size: int,
        created_at: str,
    ) -> KnowledgeBaseSnapshot:
        items = [deepcopy(dict(item)) for item in (knowledge.get("items") or [])]
        if not items:
            raise KnowledgeBaseSnapshotError("知识库快照没有有效条目。")
        normalized_knowledge = {
            **deepcopy(dict(knowledge)),
            "items": items,
        }
        content_digest = _content_sha256(items)
        knowledge_base_digest = hashlib.sha256(
            json.dumps(
                normalized_knowledge,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        snapshot_id = _snapshot_id(client, knowledge_base_digest)
        payload = {
            "schemaVersion": SCHEMA_VERSION,
            "client": client,
            "snapshotId": snapshot_id,
            "createdAt": created_at,
            "knowledgeBase": normalized_knowledge,
        }
        data_bytes = _json_bytes(payload)
        metadata = {
            "schemaVersion": SCHEMA_VERSION,
            "client": client,
            "snapshotId": snapshot_id,
            "createdAt": created_at,
            "sourceFileName": source_file_name,
            "sourceSha256": source_sha256,
            "sourceSizeBytes": source_size,
            "contentSha256": content_digest,
            "itemCount": len(items),
            "dataSha256": _sha256(data_bytes),
        }
        directory = self._snapshot_directory(client, snapshot_id)
        data_path = directory / "knowledge-base.json"
        metadata_path = directory / "metadata.json"
        with self._lock:
            if data_path.is_file() and metadata_path.is_file():
                return self.load(client, snapshot_id)
            self._atomic_write(data_path, data_bytes)
            self._atomic_write(metadata_path, _json_bytes(metadata))
        return KnowledgeBaseSnapshot(
            snapshot_id=snapshot_id,
            knowledge=payload["knowledgeBase"],
            metadata=metadata,
        )

    def load(self, client: str, snapshot_id: str) -> KnowledgeBaseSnapshot:
        normalized_client = _normalize_client(client)
        directory = self._snapshot_directory(normalized_client, snapshot_id)
        data_path = directory / "knowledge-base.json"
        metadata_path = directory / "metadata.json"
        if not data_path.is_file() or not metadata_path.is_file():
            raise KnowledgeBaseSnapshotError(f"未找到知识库快照：{snapshot_id}。")
        try:
            data_bytes = data_path.read_bytes()
            payload = json.loads(data_bytes.decode("utf-8"))
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise KnowledgeBaseSnapshotError("知识库快照损坏或无法读取。") from exc
        if (
            payload.get("client") != normalized_client
            or payload.get("snapshotId") != snapshot_id
            or metadata.get("client") != normalized_client
            or metadata.get("snapshotId") != snapshot_id
        ):
            raise KnowledgeBaseSnapshotError("知识库快照身份校验失败。")
        if metadata.get("dataSha256") != _sha256(data_bytes):
            raise KnowledgeBaseSnapshotError("知识库快照内容与校验值不一致。")
        knowledge = payload.get("knowledgeBase")
        if not isinstance(knowledge, Mapping) or not isinstance(knowledge.get("items"), list):
            raise KnowledgeBaseSnapshotError("知识库快照结构无效。")
        if str(payload.get("createdAt") or "") != str(metadata.get("createdAt") or ""):
            raise KnowledgeBaseSnapshotError("知识库快照创建时间与metadata不一致。")
        return KnowledgeBaseSnapshot(
            snapshot_id=snapshot_id,
            knowledge=knowledge,
            metadata=metadata,
        )

    def bind(
        self,
        client: str,
        start_date: date,
        end_date: date,
        snapshot_id: str,
    ) -> KnowledgeBaseSnapshot:
        snapshot = self.load(client, snapshot_id)
        binding = {
            "schemaVersion": SCHEMA_VERSION,
            "client": _normalize_client(client),
            "reportPeriod": {
                "startDate": start_date.isoformat(),
                "endDate": end_date.isoformat(),
            },
            "snapshotId": snapshot_id,
            "boundAt": _utc_now(),
        }
        self._atomic_write(
            self.binding_path(client, start_date, end_date),
            _json_bytes(binding),
        )
        return snapshot

    def _binding_snapshot(
        self, client: str, start_date: date, end_date: date
    ) -> KnowledgeBaseSnapshot | None:
        path = self.binding_path(client, start_date, end_date)
        if not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise KnowledgeBaseSnapshotError("知识库周期绑定文件损坏或无法读取。") from exc
        period = payload.get("reportPeriod") or {}
        if (
            payload.get("client") != _normalize_client(client)
            or period.get("startDate") != start_date.isoformat()
            or period.get("endDate") != end_date.isoformat()
        ):
            raise KnowledgeBaseSnapshotError("知识库周期绑定与报告周期不一致。")
        return self.load(client, str(payload.get("snapshotId") or ""))

    def _snapshot_from_unknown_issue(
        self,
        client: str,
        start_date: date,
        end_date: date,
    ) -> KnowledgeBaseSnapshot | None:
        directory = self.cycle_store.cycle_directory(client, start_date, end_date)
        data_path = directory / "unknown-issue.json"
        metadata_path = directory / "unknown-issue-metadata.json"
        if not data_path.is_file() or not metadata_path.is_file():
            return None
        try:
            data_bytes = data_path.read_bytes()
            data = json.loads(data_bytes.decode("utf-8"))
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return None
        if metadata.get("status") != "confirmed":
            return None
        if metadata.get("dataSha256") != _sha256(data_bytes):
            return None
        if (
            data.get("client") != _normalize_client(client)
            or (data.get("reportPeriod") or {}).get("startDate") != start_date.isoformat()
            or (data.get("reportPeriod") or {}).get("endDate") != end_date.isoformat()
        ):
            return None
        knowledge = data.get("unknownIssues", {}).get("knowledgeBaseReportData")
        if not isinstance(knowledge, Mapping) or not knowledge.get("items"):
            return None
        source_files = metadata.get("sourceFiles") or []
        source = next(
            (
                item
                for item in source_files
                if isinstance(item, Mapping) and item.get("role") == "AI知识库源数据"
            ),
            {},
        )
        return self._persist(
            _normalize_client(client),
            knowledge,
            source_file_name=str(source.get("fileName") or "unknown-issue knowledge snapshot"),
            source_sha256=str(
                source.get("sha256")
                or hashlib.sha256(
                    json.dumps(
                        list(knowledge["items"]),
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("utf-8")
                ).hexdigest()
            ),
            source_size=int(source.get("sizeBytes") or 0),
            created_at=str(metadata.get("confirmedAt") or _utc_now()),
        )

    def import_from_unknown_issue(
        self,
        client: str,
        start_date: date,
        end_date: date,
    ) -> KnowledgeBaseSnapshot | None:
        """Migrate an already-confirmed AI knowledge snapshot without rebinding."""

        return self._snapshot_from_unknown_issue(client, start_date, end_date)

    def bind_from_unknown_issue(
        self,
        client: str,
        start_date: date,
        end_date: date,
    ) -> KnowledgeBaseSnapshot | None:
        """Persist and bind the real knowledge data stored with an AI cycle."""

        snapshot = self._snapshot_from_unknown_issue(client, start_date, end_date)
        if snapshot is not None:
            self.bind(client, start_date, end_date, snapshot.snapshot_id)
        return snapshot

    def _latest_prior_unknown_snapshot(
        self,
        client: str,
        end_date: date,
    ) -> KnowledgeBaseSnapshot | None:
        client_directory = self.cycle_store.root / _client_directory_name(_normalize_client(client))
        if not client_directory.is_dir():
            return None
        candidates: list[tuple[date, str, KnowledgeBaseSnapshot]] = []
        for directory in client_directory.iterdir():
            if not directory.is_dir():
                continue
            try:
                period_start_text, period_end_text = directory.name.split("_", 1)
                period_start = date.fromisoformat(period_start_text)
                period_end = date.fromisoformat(period_end_text)
            except (ValueError, TypeError):
                continue
            if period_end > end_date:
                continue
            snapshot = self._snapshot_from_unknown_issue(
                client, period_start, period_end
            )
            if snapshot is not None:
                candidates.append((period_end, str(snapshot.metadata.get("createdAt") or ""), snapshot))
        return max(candidates, key=lambda item: (item[0], item[1]))[2] if candidates else None

    def _latest_independent_snapshot(
        self,
        client: str,
        end_date: date,
    ) -> KnowledgeBaseSnapshot | None:
        client_directory = self._client_directory(client)
        if not client_directory.is_dir():
            return None
        candidates: list[tuple[str, KnowledgeBaseSnapshot]] = []
        for directory in client_directory.iterdir():
            if not directory.is_dir():
                continue
            try:
                snapshot = self.load(client, directory.name)
            except KnowledgeBaseSnapshotError:
                continue
            created_at = str(snapshot.metadata.get("createdAt") or "")
            try:
                created_date = datetime.fromisoformat(
                    created_at.replace("Z", "+00:00")
                ).date()
            except ValueError:
                continue
            if created_date <= end_date:
                candidates.append((created_at, snapshot))
        return max(candidates, key=lambda item: item[0])[1] if candidates else None

    def resolve_for_cycle(
        self,
        client: str,
        start_date: date,
        end_date: date,
        *,
        bind: bool = True,
    ) -> KnowledgeBaseSnapshot | None:
        """Resolve own AI snapshot, explicit binding, or the latest prior version."""

        bound = self._binding_snapshot(client, start_date, end_date)
        if bound is not None:
            return bound
        own = self._snapshot_from_unknown_issue(client, start_date, end_date)
        if own is not None:
            if bind:
                self.bind(client, start_date, end_date, own.snapshot_id)
            return own
        prior = self._latest_prior_unknown_snapshot(client, end_date)
        if prior is None:
            prior = self._latest_independent_snapshot(client, end_date)
        if prior is not None and bind:
            self.bind(client, start_date, end_date, prior.snapshot_id)
        return prior

    def describe_for_cycle(
        self, client: str, start_date: date, end_date: date
    ) -> dict[str, Any]:
        try:
            snapshot = self.resolve_for_cycle(client, start_date, end_date)
        except KnowledgeBaseSnapshotError as exc:
            return {"status": "error", "message": str(exc), "snapshotId": None, "itemCount": None}
        if snapshot is None:
            return {
                "status": "missing",
                "message": "尚未找到可用知识库快照。",
                "snapshotId": None,
                "itemCount": None,
            }
        return {
            "status": "confirmed",
            "message": f"已绑定知识库快照，共{snapshot.item_count}条。",
            "snapshotId": snapshot.snapshot_id,
            "itemCount": snapshot.item_count,
            "sourceFileName": snapshot.source_file_name,
        }


__all__ = [
    "BINDING_FILENAME",
    "KnowledgeBaseSnapshot",
    "KnowledgeBaseSnapshotError",
    "KnowledgeBaseSnapshotStore",
    "SCHEMA_VERSION",
    "SNAPSHOT_ROOT_NAME",
    "snapshot_identifier",
]
