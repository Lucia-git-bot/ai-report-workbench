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

    def test_page_has_six_uploads_optional_questions_and_result_actions(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        for marker in (
            'id="report-call-detail-file"',
            'id="report-service-ai-file"',
            'id="report-ai-statistics-file"',
            'id="report-previous-ai-read-file"',
            'id="report-hot-intent-file"',
            'id="report-knowledge-base-file"',
            'id="report-monthly-ai-month"',
            'id="report-monthly-ai-rate"',
            'id="report-monthly-ai-error"',
            'id="report-new-questions"',
            'id="report-generate-button"',
            'id="report-open-button"',
            'id="report-download-button"',
            'id="report-ai-read-download-button"',
            'id="report-period"',
            'id="report-status"',
        ):
            self.assertIn(marker, page)

    def test_script_calls_raw_weekly_report_api_with_pipeline_inputs(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn('formData.append("call_detail_file", reportState.callDetail)', script)
        self.assertIn('formData.append("service_ai_file", reportState.serviceAi)', script)
        self.assertIn('formData.append("ai_statistics_file", reportState.aiStatistics)', script)
        self.assertIn('formData.append("previous_ai_read_file", reportState.previousAiRead)', script)
        self.assertIn('formData.append("hot_intent_file", reportState.hotIntent)', script)
        self.assertIn('formData.append("knowledge_base_file", reportState.knowledgeBase)', script)
        self.assertIn('formData.append("new_questions", reportNewQuestions.value)', script)
        self.assertIn('formData.append("monthly_ai_month", monthlyUpdate.month)', script)
        self.assertIn(
            'formData.append("monthly_ai_resolution_rate", monthlyUpdate.rate)', script
        )
        self.assertIn('fetch("/api/v1/weekly-report/generate-from-raw"', script)
        self.assertIn("payload.open_url", script)
        self.assertIn("payload.download_url", script)
        self.assertIn("payload.ai_read_download_url", script)
        self.assertIn("payload.ai_read_file_name", script)
        self.assertIn("if (opened) opened.opener = null", script)

    def test_readiness_requires_all_six_excel_files(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn("const allReady = selectedCount === REPORT_REQUIRED_FILES.length", script)
        self.assertIn(
            "reportGenerateButton.disabled = !allReady || !monthlyUpdate.valid || reportState.isGenerating",
            script,
        )

    def test_page_exposes_all_generation_stage_messages(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        for message in ("文件已准备", "原始数据处理中", "周报数据生成中", "HTML周报生成中", "周报生成失败"):
            self.assertIn(message, script)

    def test_monthly_update_is_visually_optional_and_explained(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        self.assertIn("月度AI解决率更新", page)
        self.assertIn("仅在月初取得上月正式AI解决率时填写", page)
        self.assertIn("其他周次可留空", page)

    def test_monthly_update_requires_both_fields_or_neither(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn("if (!month && !rateText)", script)
        self.assertIn("if (!month || !rateText)", script)
        self.assertIn("请同时填写月份和月度AI解决率，或全部留空。", script)
        self.assertIn("normalizedRate < 0 || normalizedRate > 1", script)
        self.assertIn("!allReady || !monthlyUpdate.valid || reportState.isGenerating", script)

    def test_ai_read_workbook_download_is_presented_as_next_period_data(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn("下载本期AI读取数据", page)
        self.assertIn("用于下一期生成周报时作为“上期AI读取数据表”上传", page)
        self.assertIn("downloadReportAiReadResult", script)
        self.assertIn("reportState.aiReadDownloadUrl", script)


if __name__ == "__main__":
    unittest.main()
