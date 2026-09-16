from __future__ import annotations

import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
INDEX_HTML = PROJECT_ROOT / "app" / "static" / "index.html"
APP_JS = PROJECT_ROOT / "app" / "static" / "app.js"


class ReportCycleFrontendTests(unittest.TestCase):
    def test_cleaning_navigation_precedes_existing_modules(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        config = (PROJECT_ROOT / "app" / "static" / "customer-config.js").read_text(encoding="utf-8")
        positions = [
            config.index(f'route: "{name}"')
            for name in ("data-cleaning", "hot-intent", "unknown-issue", "weekly-report")
        ]
        self.assertEqual(positions, sorted(positions))
        self.assertIn('id="view-data-cleaning"', page)

    def test_cleaning_view_has_exactly_three_current_source_uploads(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        start = page.index('id="view-data-cleaning"')
        end = page.index('id="view-hot-intent"', start)
        view = page[start:end]
        for marker in (
            'id="clean-call-detail-file"',
            'id="clean-service-ai-file"',
            'id="clean-ai-statistics-file"',
        ):
            self.assertIn(marker, view)
        self.assertEqual(view.count('data-clean-dropzone='), 3)
        self.assertNotIn("上期AI读取数据表", view)
        self.assertNotIn("本期AI读取数据表", view)

    def test_cleaning_view_exposes_review_and_confirmation(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        for marker in (
            'id="clean-review-client"',
            'id="clean-review-period"',
            'id="clean-call-metrics"',
            'id="clean-ai-metrics"',
            'id="clean-comparison-list"',
            'id="clean-monthly-summary"',
            'id="clean-confirm-button"',
        ):
            self.assertIn(marker, page)
        self.assertIn("数据待确认", page)
        self.assertIn("重新分析后，原确认状态会变为待确认", page)

    def test_monthly_update_is_optional_on_cleaning_view(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        self.assertIn('id="clean-monthly-ai-month"', page)
        self.assertIn('id="clean-monthly-ai-rate"', page)
        self.assertIn("其他周次留空即可继承已有历史", page)
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn("if (!month && !rateText)", script)
        self.assertIn("请同时填写月份和月度AI解决率，或全部留空。", script)
        self.assertIn("normalizedRate < 0 || normalizedRate > 1", script)

    def test_script_calls_clean_and_confirm_apis_without_server_paths(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn('fetch("/api/v1/report-cycle/clean"', script)
        self.assertIn('fetch("/api/v1/report-cycle/confirm"', script)
        self.assertIn('formData.append("call_detail_file", cleaningState.callDetail)', script)
        self.assertIn('formData.append("service_ai_file", cleaningState.serviceAi)', script)
        self.assertIn('formData.append("ai_statistics_file", cleaningState.aiStatistics)', script)
        self.assertNotIn('formData.append("previous_ai_read_file", cleaningState', script)
        self.assertIn('formData.append("monthly_ai_month", monthly.month)', script)

    def test_backend_errors_are_rendered_for_user(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn("await responseMessage(response)", script)
        self.assertIn("setCleaningError", script)
        self.assertIn('cleaningState.status = error.code === "HISTORY_REQUIRED" ? "history-required" : "error"', script)

    def test_history_required_state_reveals_one_time_initialization(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn('id="history-initialization"', page)
        self.assertIn("首次历史初始化", page)
        self.assertIn("上一期历史数据", page)
        self.assertIn("⚠ 未初始化", page)
        self.assertIn('error.code === "HISTORY_REQUIRED"', script)
        self.assertIn("showHistoryInitializationRequired()", script)

    def test_history_upload_accepts_one_html_or_json_file(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn('id="history-data-file" accept=".html,.json"', page)
        self.assertIn('formData.append("history_file", cleaningState.historyFile)', script)
        self.assertIn('fetch("/api/v1/report-cycle/initialize-history"', script)
        self.assertNotIn("上期AI读取数据表", page[page.index('id="view-data-cleaning"'):page.index('id="view-hot-intent"')])

    def test_history_success_preserves_current_files_and_marks_ready(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        initialization_start = script.index("async function initializeHistory()")
        initialization_end = script.index("function cleanMonthlyUpdate()", initialization_start)
        initialization = script[initialization_start:initialization_end]
        self.assertIn('cleaningState.historyRequired = false', initialization)
        self.assertIn('document.querySelector("#history-status-text").textContent = "✓ 已找到"', initialization)
        self.assertIn("三份本期文件已保留，可以直接开始数据清洗", initialization)
        self.assertNotIn("cleaningState.callDetail = null", initialization)
        self.assertNotIn("cleaningState.serviceAi = null", initialization)
        self.assertNotIn("cleaningState.aiStatistics = null", initialization)

    def test_successful_normal_cleaning_hides_initialization_helper(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn('document.querySelector("#history-initialization").hidden = true', script)
        self.assertIn("!allReady || !monthly.valid || cleaningState.historyRequired || busy", script)


if __name__ == "__main__":
    unittest.main()
