"""Independent switch + local Top-N candidate selection for 同仁医院 unknown issues.

Stage 2B (minimal): when the switch below is ON, the hospital unknown-issue flow
selects its knowledge-base candidates **locally** with the Stage-1 retriever and
the AI only receives those Top-N candidates for the existing scoring step.  The
AI "read the whole catalog and pick candidates" call is skipped entirely.

Design rules
------------
* The switch is independent from ``retrieval_mode`` and defaults to ``off``, so
  the production path is unchanged unless someone opts in.
* Resolution order: environment variable > ``config/ai.json`` (``unknown_issue``
  section) > default.  When off this module returns ``None`` and the provider
  keeps its previous behaviour byte for byte.
* Retrieval failures raise :class:`HospitalRetrievalError`.  There is no silent
  fallback to the high-token whole-catalog AI call.
* Only the hospital provider (Tongren weekly unknown issues) calls this module;
  scenic/Kongtong providers, hot intent and weekly report are untouched.

Environment / config keys
-------------------------
===============================  ===========================  ==============
env                              config key                   default
===============================  ===========================  ==============
UNKNOWN_ISSUE_AI_HOSPITAL_RETRIEVER     hospital_retriever           off
UNKNOWN_ISSUE_AI_HOSPITAL_CANDIDATE_LIMIT  hospital_candidate_limit   30
===============================  ===========================  ==============
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from app.services.hospital_knowledge_candidate_retriever import (
    HospitalKnowledgeIndex,
    HospitalRetrievalSettings,
)
from app.services.unknown_issue_processor import GroupedIssue, KnowledgeBaseItem


logger = logging.getLogger(__name__)

RETRIEVER_OFF = "off"
RETRIEVER_ON = "on"
ALLOWED_RETRIEVER_MODES: tuple[str, ...] = (RETRIEVER_OFF, RETRIEVER_ON)

DEFAULT_HOSPITAL_CANDIDATE_LIMIT = 30
MAX_HOSPITAL_CANDIDATE_LIMIT = 200

ENV_RETRIEVER = "UNKNOWN_ISSUE_AI_HOSPITAL_RETRIEVER"
ENV_CANDIDATE_LIMIT = "UNKNOWN_ISSUE_AI_HOSPITAL_CANDIDATE_LIMIT"
CONFIG_RETRIEVER_KEY = "hospital_retriever"
CONFIG_CANDIDATE_LIMIT_KEY = "hospital_candidate_limit"
CONFIG_SECTION = "unknown_issue"

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "ai.json"


class HospitalRetrievalError(RuntimeError):
    """Local candidate retrieval failed and must not fall back to AI catalog."""


@dataclass(frozen=True)
class HospitalRetrieverConfig:
    enabled: bool
    mode: str
    candidate_limit: int
    source: str


@dataclass(frozen=True)
class HospitalSelection:
    candidates: tuple[KnowledgeBaseItem, ...]
    knowledge_item_count: int
    elapsed_ms: float
    candidate_limit: int


_CONFIG_CACHE: dict[str, tuple[float, Mapping[str, Any]]] = {}


def _read_config_section(path: Path) -> Mapping[str, Any]:
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    cache_key = str(path)
    cached = _CONFIG_CACHE.get(cache_key)
    if cached is not None and cached[0] == mtime:
        return cached[1]
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    section = payload.get(CONFIG_SECTION)
    result: Mapping[str, Any] = section if isinstance(section, Mapping) else {}
    _CONFIG_CACHE[cache_key] = (mtime, result)
    return result


def _positive_int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def resolve_hospital_retriever_config(
    env: Mapping[str, str] | None = None,
    *,
    config_path: Path | None = None,
) -> HospitalRetrieverConfig:
    """Resolve the independent switch (env > config file > default off)."""

    environ: Mapping[str, str] = os.environ if env is None else env
    section = _read_config_section(config_path or DEFAULT_CONFIG_PATH)

    raw_mode = str(environ.get(ENV_RETRIEVER, "") or "").strip().casefold()
    source = "env" if raw_mode else ""
    if not raw_mode:
        raw_mode = str(section.get(CONFIG_RETRIEVER_KEY) or "").strip().casefold()
        if raw_mode:
            source = "config"
    if not raw_mode:
        raw_mode = RETRIEVER_OFF
        source = "default"
    if raw_mode not in ALLOWED_RETRIEVER_MODES:
        raise HospitalRetrievalError(
            f"{ENV_RETRIEVER}仅支持{ '或'.join(ALLOWED_RETRIEVER_MODES) }，"
            f"当前值为“{raw_mode}”。"
        )

    raw_limit = environ.get(ENV_CANDIDATE_LIMIT)
    limit_source = "env"
    if raw_limit is None or not str(raw_limit).strip():
        raw_limit = section.get(CONFIG_CANDIDATE_LIMIT_KEY)
        limit_source = "config"
    limit = _positive_int(raw_limit)
    if limit is None:
        limit = DEFAULT_HOSPITAL_CANDIDATE_LIMIT
        limit_source = "default"
    if limit > MAX_HOSPITAL_CANDIDATE_LIMIT:
        raise HospitalRetrievalError(
            f"{ENV_CANDIDATE_LIMIT}不能超过{MAX_HOSPITAL_CANDIDATE_LIMIT}，当前为{limit}。"
        )
    return HospitalRetrieverConfig(
        enabled=raw_mode == RETRIEVER_ON,
        mode=raw_mode,
        candidate_limit=limit,
        source=f"{source}/{limit_source}",
    )


def hospital_retriever_enabled(env: Mapping[str, str] | None = None) -> bool:
    return resolve_hospital_retriever_config(env).enabled


def _knowledge_key(items: Sequence[KnowledgeBaseItem]) -> str:
    digest = hashlib.sha256()
    for item in items:
        digest.update(str(item.source_order).encode("utf-8"))
        digest.update(b"\x1f")
        digest.update(str(item.question).encode("utf-8"))
        digest.update(b"\x1f")
        digest.update(str(item.answer).encode("utf-8"))
        digest.update(b"\x1e")
    return digest.hexdigest()


class HospitalCandidateSelector:
    """Local Top-N selection with an index cache and explicit failures."""

    def __init__(self) -> None:
        self._index_key: str | None = None
        self._index: HospitalKnowledgeIndex | None = None
        self._settings: HospitalRetrievalSettings | None = None

    def _index_for(
        self, knowledge_items: Sequence[KnowledgeBaseItem], limit: int
    ) -> HospitalKnowledgeIndex:
        key = _knowledge_key(knowledge_items)
        if (
            self._index is not None
            and self._index_key == key
            and self._settings is not None
            and self._settings.rank_sizes == (limit,)
        ):
            return self._index
        settings = HospitalRetrievalSettings(rank_sizes=(limit,))
        index = HospitalKnowledgeIndex(knowledge_items, settings=settings)
        self._index_key = key
        self._index = index
        self._settings = settings
        return index

    def select(
        self,
        issue: GroupedIssue,
        knowledge_items: Sequence[KnowledgeBaseItem],
        limit: int = DEFAULT_HOSPITAL_CANDIDATE_LIMIT,
    ) -> HospitalSelection:
        if not knowledge_items:
            raise HospitalRetrievalError(
                "本地知识库候选检索失败：知识库为空，已中止本次匹配"
                "（不会回退到整库AI候选检索）。"
            )
        started = time.perf_counter()
        try:
            index = self._index_for(knowledge_items, limit)
            result = index.retrieve(issue)
        except HospitalRetrievalError:
            raise
        except Exception as exc:  # noqa: BLE001 - must surface, never degrade
            raise HospitalRetrievalError(
                "本地知识库候选检索失败"
                f"（{type(exc).__name__}: {exc}），已中止本次匹配"
                "（不会回退到整库AI候选检索）。"
            ) from exc
        candidates = tuple(candidate.item for candidate in result.top(limit))
        if not candidates:
            raise HospitalRetrievalError(
                "本地知识库候选检索返回空候选集，已中止本次匹配"
                "（不会回退到整库AI候选检索）。"
            )
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        logger.info(
            "医院本地候选检索 issue_id=%s kb_items=%s candidate_limit=%s "
            "candidate_count=%s elapsed_ms=%.1f",
            issue.issue_id,
            len(knowledge_items),
            limit,
            len(candidates),
            elapsed_ms,
        )
        return HospitalSelection(
            candidates=candidates,
            knowledge_item_count=len(knowledge_items),
            elapsed_ms=elapsed_ms,
            candidate_limit=limit,
        )


_SELECTOR = HospitalCandidateSelector()


def select_hospital_candidates(
    issue: GroupedIssue,
    knowledge_items: Sequence[KnowledgeBaseItem],
    *,
    env: Mapping[str, str] | None = None,
    selector: HospitalCandidateSelector | None = None,
) -> HospitalSelection | None:
    """Return the local Top-N selection, or ``None`` when the switch is off.

    ``None`` means "keep the existing behaviour"; failures raise
    :class:`HospitalRetrievalError`.
    """

    config = resolve_hospital_retriever_config(env)
    if not config.enabled:
        return None
    active = selector or _SELECTOR
    return active.select(issue, knowledge_items, config.candidate_limit)


__all__ = [
    "ALLOWED_RETRIEVER_MODES",
    "CONFIG_CANDIDATE_LIMIT_KEY",
    "CONFIG_RETRIEVER_KEY",
    "DEFAULT_CONFIG_PATH",
    "DEFAULT_HOSPITAL_CANDIDATE_LIMIT",
    "ENV_CANDIDATE_LIMIT",
    "ENV_RETRIEVER",
    "HospitalCandidateSelector",
    "HospitalRetrievalError",
    "HospitalRetrieverConfig",
    "HospitalSelection",
    "RETRIEVER_OFF",
    "RETRIEVER_ON",
    "hospital_retriever_enabled",
    "resolve_hospital_retriever_config",
    "select_hospital_candidates",
]
