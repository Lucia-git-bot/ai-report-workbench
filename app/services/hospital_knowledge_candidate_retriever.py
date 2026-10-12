"""Tongren (hospital) local candidate retrieval for unknown-issue matching.

Stage-1 goal: shrink the FAQ catalog the AI has to read during unknown-issue
knowledge matching, without touching prompts, model settings or the production
API path.  This module is deliberately inert: no production route imports it
yet, and the shadow test in ``scripts/shadow_test_hospital_local_retrieval.py``
is the only caller.

Reuse policy
------------
The deterministic BM25 / RRF primitives already validated for the generic
medical retriever are imported from
``app.services.knowledge_candidate_retriever``.  The Kongtong (scenic) index,
its scenic concept aliases and its business rules are intentionally NOT
imported, so the two customers never share retrieval vocabulary.

Indexed fields
--------------
Whatever the hospital knowledge base actually carries:

* ``question`` – FAQ 标准问法 / 意图名称
* ``answer``   – 回复答案
* ``keywords`` – 关键词（现网文件该列为空，仍保留通道）
* ``category`` – 分类（现网文件该列为空，仍保留通道）
* optional similar-question / alias text supplied separately, because the
  current workbook has no such column.

Every candidate keeps the original knowledge-base record id
(``KnowledgeBaseItem.source_order`` and ``excel_row``).
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Mapping, Sequence

from app.services.knowledge_candidate_retriever import (
    DEFAULT_CONCEPT_ALIASES,
    character_ngrams,
    normalize_text,
)
from app.services.knowledge_candidate_retriever import _bm25_scores as bm25_scores
from app.services.knowledge_candidate_retriever import _dice as dice_similarity
from app.services.unknown_issue_processor import GroupedIssue, KnowledgeBaseItem


DEFAULT_RANK_SIZES: tuple[int, ...] = (16, 30)

CHANNEL_LABELS = {
    "question": "问题",
    "answer": "答案",
    "keywords": "关键词",
    "category": "分类",
}


def channel_label(channel: str) -> str:
    """Chinese label used in the human readable evidence string."""

    if channel.startswith("alias_"):
        return f"别名{channel.split('_', 1)[1]}"
    return CHANNEL_LABELS.get(channel, channel)


@dataclass(frozen=True)
class HospitalRetrievalSettings:
    """Tongren-only settings; no scenic weights or aliases are inherited."""

    rank_sizes: tuple[int, ...] = DEFAULT_RANK_SIZES
    rrf_k: int = 30
    channel_depth: int = 160
    question_weight: float = 20.0
    answer_weight: float = 20.0
    keyword_weight: float = 4.0
    category_weight: float = 1.5
    alias_weight: float = 60.0
    exact_weight: float = 0.5
    overlap_weight: float = 0.2
    standard_question_weight: int = 4
    original_question_weight: int = 1
    evidence_term_limit: int = 8
    concepts: tuple[tuple[str, ...], ...] = DEFAULT_CONCEPT_ALIASES

    @property
    def pool_limit(self) -> int:
        return max(self.rank_sizes) if self.rank_sizes else 0

    def validate(self) -> None:
        if not self.rank_sizes:
            raise ValueError("本地候选排名规模不能为空。")
        if any(size <= 0 for size in self.rank_sizes):
            raise ValueError("本地候选排名规模必须大于0。")
        if self.rrf_k <= 0:
            raise ValueError("RRF k 必须大于0。")


@dataclass(frozen=True)
class HospitalCandidate:
    """One retrieved FAQ candidate with its rank and matching evidence."""

    item: KnowledgeBaseItem
    rank: int
    score: float
    channel_ranks: Mapping[str, int] = field(default_factory=dict)
    channel_scores: Mapping[str, float] = field(default_factory=dict)
    matched_terms: tuple[str, ...] = ()
    matched_question_terms: tuple[str, ...] = ()

    @property
    def source_order(self) -> int:
        return self.item.source_order

    @property
    def excel_row(self) -> int:
        return self.item.excel_row

    def evidence_text(self) -> str:
        """Human readable one-liner: which channels ranked it and why."""

        if self.channel_ranks:
            ranked = "、".join(
                f"{channel_label(channel)}第{rank}名"
                for channel, rank in sorted(
                    self.channel_ranks.items(), key=lambda pair: pair[1]
                )
            )
        else:
            ranked = "无内容通道排名（仅弱匹配）"
        terms = "、".join(self.matched_terms) or "无共同词"
        return f"{ranked}；命中词：{terms}"


@dataclass(frozen=True)
class HospitalCandidateRetrievalResult:
    """Ranked candidates for one issue, exposed at every requested rank size."""

    issue_id: str
    candidates: tuple[HospitalCandidate, ...]
    all_candidates: tuple[HospitalCandidate, ...]
    top_by_size: Mapping[int, tuple[HospitalCandidate, ...]]
    full_ranks: Mapping[int, int]
    elapsed_ms: float

    def top(self, size: int) -> tuple[HospitalCandidate, ...]:
        return self.top_by_size.get(size, self.candidates[:size])

    def candidate_for(self, source_order: int) -> HospitalCandidate | None:
        """Any ranked candidate, including ones outside the returned pool."""

        rank = self.full_ranks.get(source_order)
        if rank is None:
            return None
        return self.all_candidates[rank - 1]

    def rank_of(self, source_order: int) -> int | None:
        """Rank among *all* knowledge items, not only the returned shortlist."""

        return self.full_ranks.get(source_order)

    def contains(self, source_order: int, size: int) -> bool:
        rank = self.rank_of(source_order)
        return rank is not None and rank <= size


def _field_tokens(items: Sequence[KnowledgeBaseItem]) -> dict[str, list[Counter[str]]]:
    def tokens(value: object) -> Counter[str]:
        return Counter(character_ngrams(value))

    return {
        "question": [tokens(item.question) for item in items],
        "keywords": [tokens(item.keywords) for item in items],
        "answer": [tokens(item.answer) for item in items],
        "category": [tokens(item.category) for item in items],
    }


def _alias_tokens(
    items: Sequence[KnowledgeBaseItem],
    aliases: Mapping[int, Sequence[str]] | None,
) -> list[Counter[str]]:
    if not aliases:
        return [Counter() for _ in items]
    result: list[Counter[str]] = []
    for item in items:
        extra = aliases.get(item.source_order, ())
        counter: Counter[str] = Counter()
        for value in extra:
            counter.update(character_ngrams(value))
        result.append(counter)
    return result


def hospital_concept_aliases(issue: GroupedIssue, settings: HospitalRetrievalSettings):
    """Query-side concept expansion (same medical vocabulary as the legacy retriever)."""

    queries = [issue.standard_question, *issue.original_questions]
    normalized = "".join(normalize_text(value) for value in queries if value)
    active: list[Counter[str]] = []
    for concept in settings.concepts:
        if any(normalize_text(term) in normalized for term in concept):
            counter: Counter[str] = Counter()
            for term in concept:
                counter.update(character_ngrams(term))
            active.append(counter)
    return active


class HospitalKnowledgeIndex:
    """Deterministic multi-field BM25/RRF index over a hospital FAQ snapshot."""

    def __init__(
        self,
        items: Sequence[KnowledgeBaseItem],
        *,
        settings: HospitalRetrievalSettings | None = None,
        aliases: Mapping[int, Sequence[str]] | None = None,
    ) -> None:
        self.settings = settings or HospitalRetrievalSettings()
        self.settings.validate()
        self.items: tuple[KnowledgeBaseItem, ...] = tuple(items)
        started = time.perf_counter()
        self._fields = _field_tokens(self.items)
        self._aliases = _alias_tokens(self.items, aliases)
        self.build_ms = (time.perf_counter() - started) * 1000.0

    @property
    def item_count(self) -> int:
        return len(self.items)

    def _rank_channel(
        self, query: Counter[str], documents: Sequence[Counter[str]]
    ) -> tuple[tuple[float, ...], dict[int, int]]:
        scores = bm25_scores(query, documents)
        ordered = sorted(
            range(len(self.items)),
            key=lambda index: (-scores[index], self.items[index].source_order),
        )
        ranks = {
            index: rank
            for rank, index in enumerate(ordered[: self.settings.channel_depth], start=1)
            if scores[index] > 0
        }
        return scores, ranks

    def retrieve(self, issue: GroupedIssue) -> HospitalCandidateRetrievalResult:
        started = time.perf_counter()
        if not self.items:
            return HospitalCandidateRetrievalResult(
                issue_id=issue.issue_id,
                candidates=(),
                all_candidates=(),
                top_by_size={size: () for size in self.settings.rank_sizes},
                full_ranks={},
                elapsed_ms=(time.perf_counter() - started) * 1000.0,
            )

        normalized_queries = [
            normalize_text(value)
            for value in (issue.standard_question, *issue.original_questions)
            if value
        ]
        query_tokens: Counter[str] = Counter()
        query_tokens.update(
            {
                token: count * self.settings.standard_question_weight
                for token, count in Counter(
                    character_ngrams(issue.standard_question)
                ).items()
            }
        )
        for question in issue.original_questions:
            for token, count in Counter(character_ngrams(question)).items():
                query_tokens[token] += count * self.settings.original_question_weight

        channel_weights = {
            "question": self.settings.question_weight,
            "keywords": self.settings.keyword_weight,
            "answer": self.settings.answer_weight,
            "category": self.settings.category_weight,
        }
        category_query = Counter(character_ngrams(issue.category))

        raw_scores: dict[str, tuple[float, ...]] = {}
        channel_ranks: dict[str, dict[int, int]] = {}
        for channel, documents in self._fields.items():
            active_query = category_query if channel == "category" else query_tokens
            scores, ranks = self._rank_channel(active_query, documents)
            raw_scores[channel] = scores
            channel_ranks[channel] = ranks

        combined_documents = [
            self._fields["question"][index]
            + self._fields["answer"][index]
            + self._fields["keywords"][index]
            + self._aliases[index]
            for index in range(len(self.items))
        ]
        alias_channels: list[str] = []
        for alias_index, alias_query in enumerate(
            hospital_concept_aliases(issue, self.settings), start=1
        ):
            channel = f"alias_{alias_index}"
            scores, ranks = self._rank_channel(alias_query, combined_documents)
            raw_scores[channel] = scores
            channel_ranks[channel] = ranks
            alias_channels.append(channel)

        scored: list[HospitalCandidate] = []
        for index, item in enumerate(self.items):
            ranks: dict[str, int] = {}
            raw: dict[str, float] = {}
            total = 0.0
            for channel, weight in channel_weights.items():
                rank = channel_ranks[channel].get(index)
                raw[channel] = raw_scores[channel][index]
                if rank is not None:
                    ranks[channel] = rank
                    total += weight / (self.settings.rrf_k + rank)
            best_alias = 0.0
            for channel in alias_channels:
                alias_rank = channel_ranks[channel].get(index)
                raw[channel] = raw_scores[channel][index]
                if alias_rank is not None:
                    ranks[channel] = alias_rank
                    best_alias = max(
                        best_alias,
                        self.settings.alias_weight / (self.settings.rrf_k + alias_rank),
                    )
            total += best_alias

            normalized_question = normalize_text(item.question)
            normalized_document = normalize_text(
                " ".join(
                    filter(
                        None,
                        (item.question, item.answer, item.keywords, item.category),
                    )
                )
            )
            exact = max(
                (
                    1.0
                    if query
                    and normalized_question
                    and (query in normalized_question or normalized_question in query)
                    else 0.0
                    for query in normalized_queries
                ),
                default=0.0,
            )
            overlap = max(
                (dice_similarity(query, normalized_document) for query in normalized_queries),
                default=0.0,
            )
            raw["exact"] = exact
            raw["overlap"] = overlap
            total += self.settings.exact_weight * exact
            total += self.settings.overlap_weight * overlap

            shared = set(query_tokens) & (
                set(self._fields["question"][index])
                | set(self._fields["answer"][index])
                | set(self._fields["keywords"][index])
                | set(self._aliases[index])
            )
            shared_question = set(query_tokens) & set(self._fields["question"][index])
            limit = self.settings.evidence_term_limit
            matched_terms = tuple(
                sorted(shared, key=lambda term: (-len(term), term))[:limit]
            )
            matched_question_terms = tuple(
                sorted(shared_question, key=lambda term: (-len(term), term))[:limit]
            )
            scored.append(
                HospitalCandidate(
                    item=item,
                    rank=0,
                    score=total,
                    channel_ranks=ranks,
                    channel_scores=raw,
                    matched_terms=matched_terms,
                    matched_question_terms=matched_question_terms,
                )
            )

        ordered = sorted(
            scored, key=lambda candidate: (-candidate.score, candidate.item.source_order)
        )
        ranked = tuple(
            HospitalCandidate(
                item=candidate.item,
                rank=rank,
                score=candidate.score,
                channel_ranks=candidate.channel_ranks,
                channel_scores=candidate.channel_scores,
                matched_terms=candidate.matched_terms,
                matched_question_terms=candidate.matched_question_terms,
            )
            for rank, candidate in enumerate(ordered, start=1)
        )
        pool = ranked[: self.settings.pool_limit]
        top_by_size = {
            size: ranked[:size] for size in sorted(set(self.settings.rank_sizes))
        }
        return HospitalCandidateRetrievalResult(
            issue_id=issue.issue_id,
            candidates=pool,
            all_candidates=ranked,
            top_by_size=top_by_size,
            full_ranks={candidate.source_order: candidate.rank for candidate in ranked},
            elapsed_ms=(time.perf_counter() - started) * 1000.0,
        )


def build_hospital_knowledge_index(
    items: Sequence[KnowledgeBaseItem],
    *,
    settings: HospitalRetrievalSettings | None = None,
    aliases: Mapping[int, Sequence[str]] | None = None,
) -> HospitalKnowledgeIndex:
    return HospitalKnowledgeIndex(items, settings=settings, aliases=aliases)


__all__ = [
    "DEFAULT_RANK_SIZES",
    "HospitalCandidate",
    "HospitalCandidateRetrievalResult",
    "HospitalKnowledgeIndex",
    "HospitalRetrievalSettings",
    "build_hospital_knowledge_index",
    "hospital_concept_aliases",
]
