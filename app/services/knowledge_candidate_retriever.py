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
from typing import Any, Mapping, Sequence

from app.services.unknown_issue_processor import GroupedIssue, KnowledgeBaseItem


DEFAULT_LOCAL_CANDIDATE_LIMIT = 30

SCENIC_CONCEPT_ALIASES: tuple[tuple[str, ...], ...] = (
    ("门票", "购票", "票务"),
    ("开放", "营业", "开园", "闭园"),
    ("停车", "停车场"),
    ("交通", "公交", "路线"),
    ("观光车", "摆渡车"),
    ("优惠", "免票", "优待"),
    ("预约", "预订"),
    ("厕所", "卫生间"),
)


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


@dataclass(frozen=True)
class ScenicRetrievalSettings:
    """Kongtong-only retrieval settings; no medical aliases are inherited."""

    pool_limit: int = 30
    candidate_limit: int = 16
    rrf_k: int = 30
    faq_question_weight: float = 22.0
    similar_questions_weight: float = 18.0
    faq_answer_weight: float = 22.0
    category_reference_weight: float = 5.0
    alias_weight: float = 8.0
    exact_weight: float = 0.7
    overlap_weight: float = 0.3
    concepts: tuple[tuple[str, ...], ...] = SCENIC_CONCEPT_ALIASES


@dataclass(frozen=True)
class ScenicCandidateRetrievalResult:
    candidates: tuple[dict[str, Any], ...]
    pool_count: int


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


class KongtongKnowledgeCandidateRetriever:
    """Multi-field BM25/RRF recall for scenic knowledge-base records."""

    def __init__(self, settings: ScenicRetrievalSettings | None = None) -> None:
        self.settings = settings or ScenicRetrievalSettings()
        if self.settings.pool_limit <= 0 or self.settings.candidate_limit <= 0:
            raise ValueError("景区知识库候选数量必须大于0。")
        if self.settings.candidate_limit > self.settings.pool_limit:
            raise ValueError("最终AI候选数量不能大于本地候选池数量。")

    def retrieve(
        self,
        group: Mapping[str, object],
        knowledge_items: Sequence[Mapping[str, object]],
    ) -> ScenicCandidateRetrievalResult:
        if not knowledge_items:
            return ScenicCandidateRetrievalResult(candidates=(), pool_count=0)

        standard_question = str(group.get("standard_question") or "").strip()
        representatives = [
            str(value).strip()
            for value in group.get("representative_questions", [])
            if str(value or "").strip()
        ]
        category = str(group.get("category") or "").strip()
        query_texts = [standard_question, *representatives]
        query_tokens: Counter[str] = Counter()
        for index, text in enumerate(query_texts):
            weight = 4 if index == 0 else 1
            for token, count in Counter(character_ngrams(text)).items():
                query_tokens[token] += count * weight
        category_tokens = Counter(character_ngrams(category))

        def values(field: str) -> list[str]:
            result: list[str] = []
            for item in knowledge_items:
                value = item.get(field)
                if isinstance(value, list):
                    result.append(" ".join(str(part) for part in value if str(part).strip()))
                else:
                    result.append(str(value or ""))
            return result

        field_texts = {
            "faq_question": values("faq_question"),
            "similar_questions": values("similar_questions"),
            "faq_answer": values("faq_answer"),
            "category_reference": values("category_reference"),
        }
        field_documents = {
            field: [Counter(character_ngrams(text)) for text in texts]
            for field, texts in field_texts.items()
        }
        field_weights = {
            "faq_question": self.settings.faq_question_weight,
            "similar_questions": self.settings.similar_questions_weight,
            "faq_answer": self.settings.faq_answer_weight,
            "category_reference": self.settings.category_reference_weight,
        }
        raw_scores: dict[str, tuple[float, ...]] = {}
        ranks: dict[str, dict[int, int]] = {}
        for field, documents in field_documents.items():
            query = category_tokens if field == "category_reference" else query_tokens
            scores = _bm25_scores(query, documents)
            raw_scores[field] = scores
            ranked = sorted(range(len(knowledge_items)), key=lambda i: (-scores[i], i))
            ranks[field] = {
                item_index: rank
                for rank, item_index in enumerate(ranked, start=1)
                if scores[item_index] > 0
            }

        normalized_query = "".join(normalize_text(text) for text in query_texts)
        alias_query: Counter[str] = Counter()
        for concept in self.settings.concepts:
            if any(normalize_text(term) in normalized_query for term in concept):
                for term in concept:
                    alias_query.update(character_ngrams(term))
        combined_documents = [
            field_documents["faq_question"][index]
            + field_documents["similar_questions"][index]
            + field_documents["faq_answer"][index]
            for index in range(len(knowledge_items))
        ]
        alias_scores = _bm25_scores(alias_query, combined_documents) if alias_query else tuple(0.0 for _ in knowledge_items)
        alias_ranked = sorted(range(len(knowledge_items)), key=lambda i: (-alias_scores[i], i))
        alias_ranks = {
            item_index: rank
            for rank, item_index in enumerate(alias_ranked, start=1)
            if alias_scores[item_index] > 0
        }

        normalized_queries = [normalize_text(text) for text in query_texts if text]
        scored: list[tuple[float, int, dict[str, Any]]] = []
        for index, item in enumerate(knowledge_items):
            total = 0.0
            matched_fields: list[str] = []
            channel_ranks: dict[str, int] = {}
            channel_scores: dict[str, float] = {}
            for field, weight in field_weights.items():
                score = raw_scores[field][index]
                channel_scores[field] = round(score, 6)
                rank = ranks[field].get(index)
                if rank is not None:
                    total += weight / (self.settings.rrf_k + rank)
                    matched_fields.append(field)
                    channel_ranks[field] = rank
            alias_rank = alias_ranks.get(index)
            if alias_rank is not None:
                total += self.settings.alias_weight / (self.settings.rrf_k + alias_rank)
                matched_fields.append("scenic_alias")
                channel_ranks["scenic_alias"] = alias_rank
                channel_scores["scenic_alias"] = round(alias_scores[index], 6)
            question_text = normalize_text(item.get("faq_question"))
            document_text = normalize_text(
                " ".join(
                    [
                        str(item.get("faq_question") or ""),
                        " ".join(str(value) for value in item.get("similar_questions", []) or []),
                        str(item.get("faq_answer") or ""),
                        str(item.get("category_reference") or ""),
                    ]
                )
            )
            exact = max(
                (1.0 if query and question_text and (query in question_text or question_text in query) else 0.0 for query in normalized_queries),
                default=0.0,
            )
            overlap = max((_dice(query, document_text) for query in normalized_queries), default=0.0)
            total += self.settings.exact_weight * exact + self.settings.overlap_weight * overlap
            if exact:
                matched_fields.append("text_contains")
            if overlap:
                matched_fields.append("character_overlap")
            if total <= 0:
                continue
            candidate = {
                "knowledge_id": item.get("knowledge_id"),
                "faq_question": str(item.get("faq_question") or ""),
                "faq_answer": str(item.get("faq_answer") or ""),
                "category_reference": item.get("category_reference"),
                "similar_questions": list(item.get("similar_questions") or []),
                "retrieval_score": round(total, 6),
                "matched_fields": sorted(set(matched_fields)),
                "channel_ranks": channel_ranks,
                "channel_scores": channel_scores,
            }
            scored.append((total, index, candidate))
        scored.sort(key=lambda value: (-value[0], value[1]))
        pool = scored[: self.settings.pool_limit]
        candidates: list[dict[str, Any]] = []
        for rank, (_, _, candidate) in enumerate(pool[: self.settings.candidate_limit], start=1):
            candidates.append({**candidate, "retrieval_rank": rank})
        return ScenicCandidateRetrievalResult(candidates=tuple(candidates), pool_count=len(pool))


__all__ = [
    "CandidateRetrievalResult",
    "CandidateRetrievalScore",
    "DEFAULT_CONCEPT_ALIASES",
    "DEFAULT_LOCAL_CANDIDATE_LIMIT",
    "KnowledgeCandidateRetriever",
    "KongtongKnowledgeCandidateRetriever",
    "LocalRetrievalSettings",
    "SCENIC_CONCEPT_ALIASES",
    "ScenicCandidateRetrievalResult",
    "ScenicRetrievalSettings",
    "character_ngrams",
    "normalize_text",
]
