from __future__ import annotations

import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
INDEX_HTML = PROJECT_ROOT / "app" / "static" / "index.html"
APP_JS = PROJECT_ROOT / "app" / "static" / "app.js"


class WeeklyReportFrontendTests(unittest.TestCase):
    def test_weekly_report_navigation_is_available(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        nav_start = page.index('data-view="weekly-report"')
        nav_end = page.index("</button>", nav_start)
        self.assertNotIn("开发中", page[nav_start:nav_end])
        self.assertIn('id="view-weekly-report"', page)
        self.assertNotIn('id="view-coming-soon"', page)

    def test_page_has_three_uploads_optional_questions_and_result_actions(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        for marker in (
            'id="report-call-ai-file"',
            'id="report-hot-intent-file"',
            'id="report-knowledge-base-file"',
            'id="report-new-questions"',
            'id="report-generate-button"',
            'id="report-open-button"',
            'id="report-download-button"',
            'id="report-period"',
            'id="report-status"',
        ):
            self.assertIn(marker, page)

    def test_script_calls_weekly_report_api_with_existing_pipeline_inputs(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn('formData.append("call_ai_file", reportState.callAi)', script)
        self.assertIn('formData.append("hot_intent_file", reportState.hotIntent)', script)
        self.assertIn('formData.append("knowledge_base_file", reportState.knowledgeBase)', script)
        self.assertIn('formData.append("new_questions", reportNewQuestions.value)', script)
        self.assertIn('fetch("/api/v1/weekly-report/generate"', script)
        self.assertIn("payload.open_url", script)
        self.assertIn("payload.download_url", script)
        self.assertIn("if (opened) opened.opener = null", script)

    def test_readiness_requires_all_three_excel_files(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn("const allReady = selectedCount === 3", script)
        self.assertIn("reportGenerateButton.disabled = !allReady || reportState.isGenerating", script)


if __name__ == "__main__":
    unittest.main()
