from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal


RankSource = Literal["automatic_recalculation", "published_ranking", "manual_confirmation"]


@dataclass(frozen=True)
class SourceIntentRow:
    excel_row: int
    source_order: int
    scene_name: str
    intent_name: str
    hit_count: Decimal | None


@dataclass(frozen=True)
class RankedIntent:
    rank: int
    intent_name: str
    hit_count: Decimal
    share: Decimal
    first_seen_order: int
    has_scene: bool
    previous_rank: int | None = None
    rank_change: str = ""


@dataclass(frozen=True)
class PeriodResult:
    intents: tuple[RankedIntent, ...]
    total_hit_count: Decimal
    rank_source: RankSource

    @property
    def intent_count(self) -> int:
        return len(self.intents)


@dataclass(frozen=True)
class LongTail:
    sequence: int
    intent_name: str
    hit_count: Decimal
    share: Decimal
    rank_change: str = ""


@dataclass(frozen=True)
class AnalysisResult:
    client_id: str
    client_name: str
    report_period: str
    period_key: str | None
    current: PeriodResult
    previous: PeriodResult
    top20: tuple[RankedIntent, ...]
    long_tail: LongTail | None
    summary_lines: tuple[str, ...]
    output_filename: str
    title: str
    show_statistics_row: bool
    display_mode: str

    @property
    def summary_text(self) -> str:
        return "\n\n".join(self.summary_lines)
