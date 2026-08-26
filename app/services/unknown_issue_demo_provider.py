"""未知问题分析的本地 MVP Demo Provider。

Demo 使用已经通过历史验收的 JSON 语义结果回放，不替代未来的真实 AI Provider。
适用于当前同仁医院历史样例的本地演示和流程验收。
"""

from __future__ import annotations

from pathlib import Path

from scripts.generate_unknown_issue_report import ReplayAIProvider


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DEMO_REPLAY_PATH = (
    PROJECT_ROOT / "tests" / "fixtures" / "unknown_issue_historical_replay.json"
)


class DemoUnknownIssueAIProvider:
    """通过组合历史回放实现现有 ``UnknownIssueAIProvider`` 接口。"""

    def __init__(self, replay_path: str | Path = DEFAULT_DEMO_REPLAY_PATH) -> None:
        self.replay_path = Path(replay_path)
        self._provider = ReplayAIProvider.from_path(self.replay_path)

    @property
    def provider_label(self) -> str:
        return f"demo-replay:{self.replay_path.name}"

    def classify_and_group(self, rows):
        return self._provider.classify_and_group(rows)

    def score_knowledge_matches(self, issue, knowledge_items):
        return self._provider.score_knowledge_matches(issue, knowledge_items)

    def review_new_faq_candidate(self, issue, match):
        return self._provider.review_new_faq_candidate(issue, match)
