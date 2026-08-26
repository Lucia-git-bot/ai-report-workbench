from __future__ import annotations

import unittest
from pathlib import Path

from app.api.unknown_issue import _analysis_response
from app.services.unknown_issue_demo_provider import DemoUnknownIssueAIProvider
from app.services.unknown_issue_processor import analyze_unknown_issues


PROJECT_ROOT = Path(__file__).resolve().parents[1]
INDEX_HTML = PROJECT_ROOT / "app" / "static" / "index.html"
APP_JS = PROJECT_ROOT / "app" / "static" / "app.js"
HISTORICAL_UNKNOWN_FILE = Path(r"D:\AI产品自动化\export-unknown-issue (15).xlsx")
HISTORICAL_KNOWLEDGE_FILE = Path(
    r"D:\B月报&周报\同仁医院\2026.08.17-08.23\html\同仁医院AI知识库全集.xlsx"
)
HISTORICAL_FILES_AVAILABLE = (
    HISTORICAL_UNKNOWN_FILE.exists() and HISTORICAL_KNOWLEDGE_FILE.exists()
)


class ManualReviewFrontendTests(unittest.TestCase):
    def test_manual_review_table_uses_required_four_columns(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        panel_start = page.index('data-unknown-panel="manual"')
        panel_end = page.index("</section>", panel_start)
        panel = page[panel_start:panel_end]
        for heading in ("原始问题", "AI推断问法", "不确定原因", "建议确认点"):
            self.assertIn(f"<th>{heading}</th>", panel)

    def test_frontend_preserves_original_lines_and_marks_inference(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn('item.original_questions.join("\\n")', script)
        self.assertIn("formatInferredQuestion(item.standard_question)", script)
        self.assertIn('text.endsWith("（推断）")', script)


@unittest.skipUnless(HISTORICAL_FILES_AVAILABLE, "历史测试文件在当前环境中不可用")
class ManualReviewHistoricalDisplayTests(unittest.TestCase):
    def test_historical_manual_review_keeps_seven_rows_and_original_questions(self) -> None:
        analysis = analyze_unknown_issues(
            HISTORICAL_UNKNOWN_FILE,
            HISTORICAL_KNOWLEDGE_FILE,
            DemoUnknownIssueAIProvider(),
        )
        payload = _analysis_response("display-test", analysis)
        rows = payload["manual_review"]
        self.assertEqual(len(rows), 7)
        self.assertEqual(payload["summary"]["manual_review_count"], 7)
        self.assertTrue(all(item["original_questions"] for item in rows))
        self.assertTrue(all(item["standard_question"] for item in rows))


if __name__ == "__main__":
    unittest.main()
