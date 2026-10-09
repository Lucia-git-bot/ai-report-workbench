from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal, Mapping


TieBreakRule = Literal["standard", "original_order"]
SummaryMode = Literal["standard", "knowledge_base_change"]
DisplayMode = Literal["top20_with_long_tail", "full_list"]


@dataclass(frozen=True)
class ClientConfig:
    client_id: str
    client_name: str
    excluded_intents_extra: frozenset[str]
    protected_intents: frozenset[str]
    tie_break_rule: TieBreakRule
    intent_aliases: Mapping[str, tuple[str, ...]]
    summary_mode: SummaryMode
    knowledge_base_change_note: bool
    show_statistics_row: bool
    output_filename: str
    title_template: str
    period_overrides: Mapping[str, Mapping[str, object]]
    manual_previous_ranks: Mapping[str, int]
    manual_rank_changes: Mapping[str, str]
    display_mode: DisplayMode = "top20_with_long_tail"
    ranking_change_limit: int = 20
    excluded_intents_override: frozenset[str] | None = None

    def for_period(self, period_key: str | None) -> "ClientConfig":
        if not period_key:
            return self
        overrides = self.period_overrides.get(period_key)
        return replace(self, **overrides) if overrides else self


CLIENT_CONFIGS: dict[str, ClientConfig] = {
    "haichang": ClientConfig(
        client_id="haichang",
        client_name="海昌",
        excluded_intents_extra=frozenset(),
        protected_intents=frozenset({"其他-时间"}),
        tie_break_rule="original_order",
        intent_aliases={"咨询门票票价": ("咨询票价",)},
        summary_mode="standard",
        knowledge_base_change_note=False,
        show_statistics_row=False,
        output_filename="海昌本月热门意图--新.xlsx",
        title_template="{period}海昌乐园来电问题意图分析 TOP20",
        period_overrides={
            "2026-06": {
                "summary_mode": "knowledge_base_change",
                "knowledge_base_change_note": True,
            }
        },
        manual_previous_ranks={},
        manual_rank_changes={},
    ),
    "lingshan": ClientConfig(
        client_id="lingshan",
        client_name="灵山",
        excluded_intents_extra=frozenset({"表明官方客服身份"}),
        protected_intents=frozenset(),
        tie_break_rule="standard",
        intent_aliases={},
        summary_mode="standard",
        knowledge_base_change_note=False,
        show_statistics_row=True,
        output_filename="灵山本月热门意图--新.xlsx",
        title_template="{period}灵山乐园来电问题意图分析 TOP20",
        period_overrides={},
        manual_previous_ranks={},
        manual_rank_changes={},
    ),
    "nianhuawan": ClientConfig(
        client_id="nianhuawan",
        client_name="拈花湾",
        excluded_intents_extra=frozenset({"其他-呼叫转移", "表明官方客服身份"}),
        protected_intents=frozenset(),
        tie_break_rule="standard",
        intent_aliases={},
        summary_mode="standard",
        knowledge_base_change_note=False,
        show_statistics_row=False,
        output_filename="拈花湾本月热门意图--新.xlsx",
        title_template="{period}拈花湾来电问题意图分析 TOP20",
        period_overrides={},
        manual_previous_ranks={},
        manual_rank_changes={},
    ),
    "nishan": ClientConfig(
        client_id="nishan",
        client_name="尼山",
        excluded_intents_extra=frozenset(),
        protected_intents=frozenset(),
        tie_break_rule="standard",
        intent_aliases={},
        summary_mode="standard",
        knowledge_base_change_note=False,
        show_statistics_row=False,
        output_filename="尼山本月热门意图--新.xlsx",
        title_template="{period}尼山来电问题意图分析 TOP20",
        period_overrides={},
        manual_previous_ranks={},
        manual_rank_changes={},
    ),
    "kongtong": ClientConfig(
        client_id="kongtong",
        client_name="崆峒胜境",
        excluded_intents_extra=frozenset({"其他-量词", "OTA平台客服来电"}),
        protected_intents=frozenset(),
        tie_break_rule="standard",
        intent_aliases={},
        summary_mode="standard",
        knowledge_base_change_note=False,
        show_statistics_row=True,
        output_filename="崆峒胜境本期热门意图--新.xlsx",
        title_template="{period}崆峒胜境来电问题意图分析",
        period_overrides={},
        manual_previous_ranks={},
        manual_rank_changes={},
        display_mode="full_list",
        ranking_change_limit=20,
        excluded_intents_override=frozenset({"转接人工", "英文转人工"}),
    ),
    "changsha-ice-world": ClientConfig(
        client_id="changsha-ice-world",
        client_name="长沙冰雪世界",
        # 继承公共排除集合，仅追加本客户专属排除项。
        excluded_intents_extra=frozenset(
            {
                "意图-第三方平台",
                "意图-官方平台",
                "OTA平台进线优化（勿动）",
                "意图-肯定答复",
                "聊天-问候",
            }
        ),
        protected_intents=frozenset(
            {"请求投诉", "取消/更改/退款订单", "冰雪世界营业时间"}
        ),
        tie_break_rule="standard",
        intent_aliases={},
        summary_mode="standard",
        knowledge_base_change_note=False,
        show_statistics_row=False,
        output_filename="长沙冰雪世界本月热门意图--新.xlsx",
        title_template="{period}长沙冰雪世界来电问题意图分析 TOP20",
        period_overrides={},
        manual_previous_ranks={},
        manual_rank_changes={},
        display_mode="top20_with_long_tail",
        ranking_change_limit=20,
    ),
    "ocean-kingdom": ClientConfig(
        client_id="ocean-kingdom",
        client_name="海洋王国",
        # 继承公共排除集合，仅追加本客户已确认的专属排除项。
        excluded_intents_extra=frozenset(
            {
                "意图-肯定答复",
                "意图-否定答复",
                "其他-量词",
                "意图-第三方平台",
                "身份质疑",
                "转接总机",
                "其他-时间",
            }
        ),
        # 真实业务咨询：即使命中名单相邻也不得删除。
        protected_intents=frozenset(
            {
                "请求投诉",
                "请求人工协助",
                "咨询物品遗失",
                "请求维修设备",
                "海洋王国营业时间",
            }
        ),
        tie_break_rule="standard",
        intent_aliases={},
        summary_mode="standard",
        knowledge_base_change_note=False,
        show_statistics_row=False,
        output_filename="海洋王国本月热门意图--新.xlsx",
        title_template="{period}海洋王国来电问题意图分析 TOP20",
        period_overrides={},
        manual_previous_ranks={},
        manual_rank_changes={},
        display_mode="top20_with_long_tail",
        ranking_change_limit=20,
    ),
}


CUSTOMER_ID_ALIASES = {
    "tongren": "tongren-hospital",
    "tongren-hospital": "tongren-hospital",
    "kongtong-scenic-area": "kongtong",
    "kongtong": "kongtong",
    "haichang-group": "haichang",
    "haichang": "haichang",
    "lingshan": "lingshan",
    "nianhuawan": "nianhuawan",
    "nishan": "nishan",
    "changsha-ice-world": "changsha-ice-world",
    "ocean-kingdom": "ocean-kingdom",
}


def canonical_customer_id(customer_id: str) -> str:
    normalized = customer_id.strip().lower()
    return CUSTOMER_ID_ALIASES.get(normalized, normalized)


def get_client_config(client_id: str, period_key: str | None = None) -> ClientConfig:
    canonical_id = canonical_customer_id(client_id)
    try:
        config = CLIENT_CONFIGS[canonical_id]
    except KeyError as exc:
        raise KeyError("客户配置不存在，请重新选择客户。") from exc
    return config.for_period(period_key)
