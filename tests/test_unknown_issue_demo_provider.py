from __future__ import annotations

import unittest
from pathlib import Path

from app.services.unknown_issue_demo_provider import DemoUnknownIssueAIProvider
from app.services.unknown_issue_processor import MatchClassification, analyze_unknown_issues


HISTORICAL_UNKNOWN_FILE = Path(r"D:\AI产品自动化\export-unknown-issue (15).xlsx")
HISTORICAL_KNOWLEDGE_FILE = Path(
    r"D:\B月报&周报\同仁医院\2026.08.17-08.23\html\同仁医院AI知识库全集.xlsx"
)
HISTORICAL_FILES_AVAILABLE = (
    HISTORICAL_UNKNOWN_FILE.exists() and HISTORICAL_KNOWLEDGE_FILE.exists()
)


@unittest.skipUnless(HISTORICAL_FILES_AVAILABLE, "历史测试文件在当前环境中不可用")
class DemoUnknownIssueProviderTests(unittest.TestCase):
    def test_default_demo_replays_the_validated_historical_result(self) -> None:
        analysis = analyze_unknown_issues(
            HISTORICAL_UNKNOWN_FILE,
            HISTORICAL_KNOWLEDGE_FILE,
            DemoUnknownIssueAIProvider(),
        )
        counts = {
            classification: sum(
                item.classification is classification
                for item in analysis.knowledge_matches
            )
            for classification in MatchClassification
        }
        self.assertEqual(len(analysis.classification.high_frequency_issues), 12)
        self.assertEqual(counts[MatchClassification.MATCHED], 5)
        self.assertEqual(counts[MatchClassification.PARTIAL], 2)
        self.assertEqual(counts[MatchClassification.UNMATCHED], 5)
        self.assertEqual(len(analysis.manual_review), 7)
        self.assertEqual(len(analysis.final_new_faq_candidates), 4)


if __name__ == "__main__":
    unittest.main()
