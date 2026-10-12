"""Local storage for manually entered "本期新增问题" (Tongren weekly report).

Deliberately independent from the AI unknown-issue analysis:

* data lives in its own file ``manual-new-questions.json`` inside the report
  cycle directory, next to (but never inside) the AI artifacts;
* nothing here calls an AI provider, and nothing overwrites
  ``unknownIssues.finalNewQuestions``;
* the same shape as the AI/produced ``finalNewQuestions`` entries is provided by
  :func:`report_entries` so the weekly report can merge both without knowing
  where they came from.
"""

from __future__ import annotations

import json
import logging
import os
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from uuid import uuid4

from app.services.report_cycle_store import (
    ReportCycleStore,
    ReportCycleStoreError,
)


SCHEMA_VERSION = "1.0.0"
MANUAL_QUESTIONS_FILENAME = "manual-new-questions.json"
SOURCE_MANUAL = "manual"

logger = logging.getLogger(__name__)


class ManualQuestionError(Exception):
    """A manual new-question request cannot be served."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def normalize_question_text(value: object) -> str:
    """Dedupe key: NFKC, trimmed, internal whitespace collapsed."""

    text = unicodedata.normalize("NFKC", str(value or ""))
    return " ".join(text.split())


def split_pasted_questions(value: object) -> list[str]:
    """One question per line; blank lines and '#' comment lines are ignored."""

    if isinstance(value, (list, tuple)):
        raw_lines: Iterable[object] = value
    else:
        raw_lines = str(value or "").splitlines()
    questions: list[str] = []
    for line in raw_lines:
        text = str(line or "").strip()
        if not text or text.startswith("#"):
            continue
        questions.append(text)
    return questions


@dataclass(frozen=True)
class ManualQuestion:
    item_id: str
    question_text: str
    source: str
    created_at: str
    updated_at: str

    def to_payload(self) -> dict[str, Any]:
        return {
            "itemId": self.item_id,
            "questionText": self.question_text,
            "source": self.source,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
        }


class ManualNewQuestionsStore:
    """File based store; one JSON document per (client, report period)."""

    def __init__(self, store: ReportCycleStore | None = None) -> None:
        self.cycle_store = store or ReportCycleStore()

    def path_for(self, client: str, start_date: date, end_date: date) -> Path:
        return self.cycle_store.cycle_directory(client, start_date, end_date) / (
            MANUAL_QUESTIONS_FILENAME
        )

    def _require_cycle(self, client: str, start_date: date, end_date: date) -> None:
        try:
            self.cycle_store.load_cycle(
                client, start_date, end_date, require_confirmed=False
            )
        except ReportCycleStoreError as exc:
            raise ManualQuestionError(f"报告周期不存在或不可读取：{exc}") from exc

    def _empty_payload(
        self, client: str, start_date: date, end_date: date
    ) -> dict[str, Any]:
        return {
            "schemaVersion": SCHEMA_VERSION,
            "client": client,
            "reportPeriod": {
                "startDate": start_date.isoformat(),
                "endDate": end_date.isoformat(),
            },
            "confirmedAt": None,
            "updatedAt": utc_now(),
            "items": [],
        }

    def load(
        self, client: str, start_date: date, end_date: date
    ) -> dict[str, Any]:
        """Return the stored document (an empty shell when nothing was saved)."""

        self._require_cycle(client, start_date, end_date)
        path = self.path_for(client, start_date, end_date)
        if not path.is_file():
            return self._empty_payload(client, start_date, end_date)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ManualQuestionError(f"手动新增问题文件无法读取：{exc}") from exc
        items = payload.get("items")
        if not isinstance(items, list):
            raise ManualQuestionError("手动新增问题文件结构无效（items 必须是列表）。")
        payload.setdefault("schemaVersion", SCHEMA_VERSION)
        payload.setdefault("client", client)
        return payload

    def items(self, client: str, start_date: date, end_date: date) -> list[dict[str, Any]]:
        return list(self.load(client, start_date, end_date).get("items") or [])

    def confirm(self, client: str, start_date: date, end_date: date) -> dict[str, Any]:
        """人工确认本期手动新增问题（用于周报生成的「已确认（手动）」状态）。"""

        payload = self.load(client, start_date, end_date)
        if not payload.get("items"):
            raise ManualQuestionError("该周期还没有手动新增问题，无法确认。")
        payload["confirmedAt"] = utc_now()
        self._write(payload, self.path_for(client, start_date, end_date))
        return payload

    def _write(self, payload: Mapping[str, Any], path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = dict(payload)
        data["updatedAt"] = utc_now()
        encoded = (
            json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")
        temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        try:
            temporary.write_bytes(encoded)
            os.replace(temporary, path)
        finally:
            if temporary.exists():
                temporary.unlink(missing_ok=True)

    def add(
        self,
        client: str,
        start_date: date,
        end_date: date,
        questions: Sequence[str],
    ) -> dict[str, Any]:
        """Append questions, skipping ones already stored for this period."""

        payload = self.load(client, start_date, end_date)
        existing_keys = {
            normalize_question_text(item.get("questionText"))
            for item in payload.get("items") or []
        }
        added: list[dict[str, Any]] = []
        duplicates: list[str] = []
        now = utc_now()
        for raw in questions:
            # 原文照存（只去首尾空白），NFKC 归一化仅用于去重键。
            text = str(raw or "").strip()
            if not text:
                continue
            key = normalize_question_text(text)
            if key in existing_keys:
                duplicates.append(text)
                continue
            existing_keys.add(key)
            entry = ManualQuestion(
                item_id=f"manual-{uuid4().hex[:12]}",
                question_text=text,
                source=SOURCE_MANUAL,
                created_at=now,
                updated_at=now,
            )
            added.append(entry.to_payload())
        payload["items"] = list(payload.get("items") or []) + added
        # 点击「确认保存」等价于「保存并确认」：写入确认时间。
        payload["confirmedAt"] = now
        self._write(payload, self.path_for(client, start_date, end_date))
        return {"payload": payload, "added": added, "duplicates": duplicates}

    def update(
        self,
        client: str,
        start_date: date,
        end_date: date,
        item_id: str,
        question_text: str,
    ) -> dict[str, Any]:
        payload = self.load(client, start_date, end_date)
        # 修改时同样保留用户输入的原文，只把归一化结果用于查重。
        text = str(question_text or "").strip()
        if not text:
            raise ManualQuestionError("问题文本不能为空。")
        key = normalize_question_text(text)
        items = list(payload.get("items") or [])
        target = next(
            (item for item in items if str(item.get("itemId")) == str(item_id)), None
        )
        if target is None:
            raise ManualQuestionError(f"未找到要修改的问题：{item_id}")
        for item in items:
            if item is target:
                continue
            if normalize_question_text(item.get("questionText")) == key:
                raise ManualQuestionError("该问题在本周期已存在，不能修改为重复内容。")
        target["questionText"] = text
        target["updatedAt"] = utc_now()
        payload["items"] = items
        # 内容改动后原来的确认失效，需要再次「确认保存」。
        payload["confirmedAt"] = None
        self._write(payload, self.path_for(client, start_date, end_date))
        return payload

    def delete(
        self,
        client: str,
        start_date: date,
        end_date: date,
        item_id: str,
    ) -> dict[str, Any]:
        payload = self.load(client, start_date, end_date)
        items = [
            item
            for item in payload.get("items") or []
            if str(item.get("itemId")) != str(item_id)
        ]
        if len(items) == len(payload.get("items") or []):
            raise ManualQuestionError(f"未找到要删除的问题：{item_id}")
        payload["items"] = items
        payload["confirmedAt"] = None
        self._write(payload, self.path_for(client, start_date, end_date))
        return payload


def report_entries(
    client: str,
    start_date: date,
    end_date: date,
    *,
    store: ManualNewQuestionsStore | None = None,
) -> list[dict[str, Any]]:
    """Manual questions shaped exactly like ``finalNewQuestions`` entries."""

    active = store or ManualNewQuestionsStore()
    entries: list[dict[str, Any]] = []
    for item in active.items(client, start_date, end_date):
        text = str(item.get("questionText") or "").strip()
        if not text:
            continue
        item_id = str(item.get("itemId") or "")
        entries.append(
            {
                "issueId": item_id,
                "sourceType": "manual_add",
                "sourceId": item_id,
                "questionText": text,
                "retained": True,
                "category": "",
                "sourceStandardQuestion": text,
            }
        )
    return entries


def is_confirmed(payload: Mapping[str, Any] | None) -> bool:
    """手动新增问题是否已人工确认（周报「已确认（手动）」的判定依据）。"""

    payload = payload or {}
    return bool(payload.get("confirmedAt")) and bool(payload.get("items"))


def confirmed_report_entries(
    client: str,
    start_date: date,
    end_date: date,
    *,
    store: ManualNewQuestionsStore | None = None,
) -> list[dict[str, Any]]:
    """Same shape as :func:`report_entries`, but only when manually confirmed."""

    active = store or ManualNewQuestionsStore()
    if not is_confirmed(active.load(client, start_date, end_date)):
        return []
    return report_entries(client, start_date, end_date, store=active)


def is_manual_confirmation(ai_status: str | None, payload: Mapping[str, Any] | None) -> bool:
    """AI 未确认、但该周期已有「已确认的手动新增问题」时为真。"""

    return str(ai_status or "") != "confirmed" and is_confirmed(payload)


def resolve_unknown_issue_status(
    ai_status: str | None, payload: Mapping[str, Any] | None
) -> str:
    """未知问题模块对周报的有效状态。

    AI 已确认 → 原样返回；AI 未确认但手动已确认 → 视为 ``confirmed``（周报可生成）。
    """

    status = str(ai_status or "missing")
    if status == "confirmed":
        return status
    return "confirmed" if is_manual_confirmation(status, payload) else status


def merge_with_ai_new_questions(
    ai_entries: Sequence[Mapping[str, Any]] | None,
    manual_entries: Sequence[Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    """AI-confirmed new questions first, then manual ones, de-duplicated by text."""

    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in list(ai_entries or []) + list(manual_entries or []):
        if not isinstance(entry, Mapping):
            continue
        text = normalize_question_text(entry.get("questionText"))
        if not text or text in seen:
            continue
        seen.add(text)
        merged.append(dict(entry))
    return merged


def merge_manual_into_final_new_questions(
    record: object,
    ai_entries: Sequence[Mapping[str, Any]] | None,
    *,
    store: "ManualNewQuestionsStore" | None = None,
) -> list[dict[str, Any]]:
    """Merge manual questions into a cycle's ``finalNewQuestions`` list.

    The report period is read from the unknown-issue artifact metadata itself, so
    the caller only needs the record it already has.  When the period is unknown
    or nothing was entered manually, the AI entries are returned unchanged, so
    report generation never gets worse than before this module existed.
    """

    fallback = [
        dict(entry) for entry in (ai_entries or []) if isinstance(entry, Mapping)
    ]
    metadata = getattr(record, "metadata", None)
    data = getattr(record, "data", None)
    metadata = metadata if isinstance(metadata, Mapping) else {}
    data = data if isinstance(data, Mapping) else {}
    client = str(metadata.get("client") or data.get("client") or "").strip()
    period = metadata.get("reportPeriod") or data.get("reportPeriod") or {}
    start = str((period or {}).get("startDate") or "")
    end = str((period or {}).get("endDate") or "")
    if not client or not start or not end:
        return fallback
    try:
        manual = confirmed_report_entries(
            client, date.fromisoformat(start), date.fromisoformat(end), store=store
        )
    except (ValueError, ManualQuestionError) as exc:
        logger.warning("手动新增问题读取失败，已按原AI结果继续生成周报：%s", exc)
        return fallback
    return merge_with_ai_new_questions(ai_entries, manual)


__all__ = [
    "MANUAL_QUESTIONS_FILENAME",
    "ManualNewQuestionsStore",
    "ManualQuestion",
    "ManualQuestionError",
    "SOURCE_MANUAL",
    "confirmed_report_entries",
    "is_confirmed",
    "merge_with_ai_new_questions",
    "merge_manual_into_final_new_questions",
    "normalize_question_text",
    "report_entries",
    "split_pasted_questions",
    "utc_now",
]
