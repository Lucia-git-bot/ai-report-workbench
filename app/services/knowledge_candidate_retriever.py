"""Deterministic local candidate retrieval for unknown-issue knowledge matching.

The retriever deliberately favors recall.  It does not decide whether a FAQ is a
match; it only narrows the catalog passed to the existing semantic scorer.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from typing import Mapping, Sequence

from app.services.unknown_issue_processor import GroupedIssue, KnowledgeBaseItem


DEFAULT_LOCAL_CANDIDATE_LIMIT = 30


# These are query-expansion concepts, not customer decisions.  They bridge common
# patient wording and FAQ-operational wording while leaving final judgment to GPT.
DEFAULT_CONCEPT_ALIASES: tuple[tuple[str, ...], ...] = (
    ("挂号", "预约", "改约", "取消预约", "人工挂号", "不会预约", "微信", "公众号", "小程序"),
    ("微信", "公众号", "小程序", "互联网医院", "线上", "挂号", "预约"),
    ("开药", "购药", "配药", "取药", "续方", "药房", "叶酸", "挂号", "预约", "公众号"),
    ("身份认证", "实名", "就诊人", "就诊卡", "建档", "档案", "证件", "台胞证", "亲属关系", "手机号"),
    ("地址", "位置", "哪里", "哪栋楼", "院区", "分院", "科室"),
    ("妇科", "妇产科", "产科", "产前", "孕期", "排畸"),
    ("检查", "检验", "检查单", "CT", "核磁", "磁共振", "B超", "超声"),
    ("胆固醇", "血脂", "脂蛋白", "密脂蛋白"),
    ("基因", "染色体", "遗传"),
    ("受伤", "伤口", "摔伤", "割伤", "磕破", "缝合"),
    ("转诊", "转院", "转院单", "转诊单"),
    ("注射", "打针", "输液", "静脉"),
    ("肺部", "肺结节", "肺功能", "呼吸科"),
    ("费用", "收费", "价格", "多少钱", "病房收费"),
    ("电话", "座机", "联系方式", "联系科室"),
    ("疫苗", "接种", "流感"),
    ("耳科", "耳鼻喉", "洗耳", "预约", "地址", "院区"),
)


@dataclass(frozen=True)
class LocalRetrievalSettings:
    limit: int = DEFAULT_LOCAL_CANDIDATE_LIMIT
    rrf_k: int = 30
    channel_depth: int = 160
    question_weight: float = 20.0
    keyword_weight: float = 4.0
    answer_weight: float = 20.0
    category_weight: float = 1.5
    exact_weight: float = 0.5
    overlap_weight: float = 0.2
    alias_weight: float = 60.0
    standard_question_weight: int = 4
    original_question_weight: int = 1
    concepts: tuple[tuple[str, ...], ...] = DEFAULT_CONCEPT_ALIASES


@dataclass(frozen=True)
class CandidateRetrievalScore:
    item: KnowledgeBaseItem
    total_score: float
    channel_ranks: Mapping[str, int] = field(default_factory=dict)
    channel_scores: Mapping[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class CandidateRetrievalResult:
    candidates: tuple[KnowledgeBaseItem, ...]
    scores: tuple[CandidateRetrievalScore, ...]


_ASCII_TOKEN = re.compile(r"[a-z]+|\d+")


def normalize_text(value: object) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return "".join(
        character
        for character in text
        if "\u4e00" <= character <= "\u9fff"
        or "a" <= character <= "z"
        or character.isdigit()
    )


def character_ngrams(value: object) -> tuple[str, ...]:
    text = normalize_text(value)
    tokens: list[str] = []
    for size in (2, 3):
        tokens.extend(
            text[index : index + size]
            for index in range(len(text) - size + 1)
            if all("\u4e00" <= char <= "\u9fff" for char in text[index : index + size])
        )
    tokens.extend(_ASCII_TOKEN.findall(text))
    return tuple(tokens)


def _bm25_scores(
    query: Counter[str], documents: Sequence[Counter[str]]
) -> tuple[float, ...]:
    if not documents:
        return ()
    lengths = [sum(document.values()) for document in documents]
    average_length = sum(lengths) / len(lengths) or 1.0
    document_frequency: Counter[str] = Counter()
    for document in documents:
        document_frequency.update(document.keys())
    scores: list[float] = []
    for document, length in zip(documents, lengths):
        score = 0.0
        for token, query_frequency in query.items():
            frequency = document.get(token, 0)
            if not frequency:
                continue
            inverse_frequency = math.log(
                1
                + (len(documents) - document_frequency[token] + 0.5)
                / (document_frequency[token] + 0.5)
            )
            denominator = frequency + 1.5 * (
                0.25 + 0.75 * length / average_length
            )
            score += (
                inverse_frequency
                * frequency
                * 2.5
                / denominator
                * min(query_frequency, 4)
            )
        scores.append(score)
    return tuple(scores)


def _dice(left: str, right: str) -> float:
    left_chars = set(left)
    right_chars = set(right)
    if not left_chars or not right_chars:
        return 0.0
    return 2.0 * len(left_chars & right_chars) / (len(left_chars) + len(right_chars))


class KnowledgeCandidateRetriever:
    """Build a deterministic high-recall shortlist without external services."""

    def __init__(self, settings: LocalRetrievalSettings | None = None) -> None:
        self.settings = settings or LocalRetrievalSettings()
        if self.settings.limit <= 0:
            raise ValueError("本地知识库候选数量必须大于0。")

    def retrieve(
        self,
        issue: GroupedIssue,
        knowledge_items: Sequence[KnowledgeBaseItem],
    ) -> CandidateRetrievalResult:
        if not knowledge_items:
            return CandidateRetrievalResult(candidates=(), scores=())

        query_texts = [issue.standard_question, *issue.original_questions]
        normalized_queries = [normalize_text(value) for value in query_texts if value]
        query_tokens: Counter[str] = Counter()
        query_tokens.update(
            {
                token: count * self.settings.standard_question_weight
                for token, count in Counter(character_ngrams(issue.standard_question)).items()
            }
        )
        for question in issue.original_questions:
            for token, count in Counter(character_ngrams(question)).items():
                query_tokens[token] += count * self.settings.original_question_weight

        active_alias_queries: list[Counter[str]] = []
        normalized_query = "".join(normalized_queries)
        for concept in self.settings.concepts:
            if any(normalize_text(term) in normalized_query for term in concept):
                alias_tokens: Counter[str] = Counter()
                for term in concept:
                    alias_tokens.update(character_ngrams(term))
                active_alias_queries.append(alias_tokens)

        fields = {
            "question": [Counter(character_ngrams(item.question)) for item in knowledge_items],
            "keywords": [Counter(character_ngrams(item.keywords)) for item in knowledge_items],
            "answer": [Counter(character_ngrams(item.answer)) for item in knowledge_items],
            "category": [Counter(character_ngrams(item.category)) for item in knowledge_items],
        }
        channel_weights = {
            "question": self.settings.question_weight,
            "keywords": self.settings.keyword_weight,
            "answer": self.settings.answer_weight,
            "category": self.settings.category_weight,
        }
        category_query = Counter(character_ngrams(issue.category))
        channel_raw_scores: dict[str, tuple[float, ...]] = {}
        channel_ranks: dict[str, dict[int, int]] = {}

        for channel, documents in fields.items():
            active_query = category_query if channel == "category" else query_tokens
            scores = _bm25_scores(active_query, documents)
            channel_raw_scores[channel] = scores
            ranked = sorted(
                range(len(knowledge_items)),
                key=lambda index: (-scores[index], knowledge_items[index].source_order),
            )
            channel_ranks[channel] = {
                index: rank
                for rank, index in enumerate(ranked[: self.settings.channel_depth], start=1)
                if scores[index] > 0
            }

        combined_documents = [
            fields["question"][index]
            + fields["keywords"][index]
            + fields["answer"][index]
            for index in range(len(knowledge_items))
        ]
        alias_channels: list[str] = []
        for alias_index, alias_query in enumerate(active_alias_queries, start=1):
            channel = f"alias_{alias_index}"
            scores = _bm25_scores(alias_query, combined_documents)
            ranked = sorted(
                range(len(knowledge_items)),
                key=lambda index: (-scores[index], knowledge_items[index].source_order),
            )
            channel_raw_scores[channel] = scores
            channel_ranks[channel] = {
                index: rank
                for rank, index in enumerate(ranked[: self.settings.channel_depth], start=1)
                if scores[index] > 0
            }
            alias_channels.append(channel)

        scored: list[CandidateRetrievalScore] = []
        for index, item in enumerate(knowledge_items):
            ranks: dict[str, int] = {}
            raw: dict[str, float] = {}
            total = 0.0
            for channel, weight in channel_weights.items():
                rank = channel_ranks[channel].get(index)
                raw[channel] = channel_raw_scores[channel][index]
                if rank is not None:
                    ranks[channel] = rank
                    total += weight / (self.settings.rrf_k + rank)
            best_alias_contribution = 0.0
            for channel in alias_channels:
                alias_rank = channel_ranks[channel].get(index)
                raw[channel] = channel_raw_scores[channel][index]
                if alias_rank is not None:
                    ranks[channel] = alias_rank
                    best_alias_contribution = max(
                        best_alias_contribution,
                        self.settings.alias_weight
                        / (self.settings.rrf_k + alias_rank),
                    )
            total += best_alias_contribution

            normalized_question = normalize_text(item.question)
            normalized_document = normalize_text(
                " ".join(
                    filter(None, (item.question, item.keywords, item.category, item.answer))
                )
            )
            exact = max(
                (
                    1.0
                    if query and normalized_question and (
                        query in normalized_question or normalized_question in query
                    )
                    else 0.0
                    for query in normalized_queries
                ),
                default=0.0,
            )
            overlap = max(
                (_dice(query, normalized_document) for query in normalized_queries),
                default=0.0,
            )
            raw["exact"] = exact
            raw["overlap"] = overlap
            total += self.settings.exact_weight * exact
            total += self.settings.overlap_weight * overlap
            scored.append(
                CandidateRetrievalScore(
                    item=item,
                    total_score=total,
                    channel_ranks=ranks,
                    channel_scores=raw,
                )
            )

        ordered = tuple(
            sorted(
                scored,
                key=lambda candidate: (
                    -candidate.total_score,
                    candidate.item.source_order,
                ),
            )
        )
        return CandidateRetrievalResult(
            candidates=tuple(
                candidate.item for candidate in ordered[: self.settings.limit]
            ),
            scores=ordered,
        )
