from __future__ import annotations

import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
PAGE = (PROJECT_ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
SCRIPT = (PROJECT_ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")


class WeeklyReportCycleFrontendTests(unittest.TestCase):
    def _cycle_generation_source(self) -> str:
        start = SCRIPT.index("async function runCycleReportGeneration")
        end = SCRIPT.index("async function runLegacyReportGeneration", start)
        return SCRIPT[start:end]

    def test_primary_view_loads_and_selects_real_report_cycles(self) -> None:
        self.assertIn('id="report-cycle-select"', PAGE)
        self.assertIn('fetch("/api/v1/weekly-report/report-cycles")', SCRIPT)
        self.assertIn("reportState.cycles[0]", SCRIPT)
        self.assertIn('reportCycleSelect.addEventListener("change"', SCRIPT)

    def test_primary_view_shows_all_three_module_states(self) -> None:
        for marker in (
            'data-report-module="cleanedData"',
            'data-report-module="hotIntent"',
            'data-report-module="unknownIssue"',
        ):
            self.assertIn(marker, PAGE)
        for label in ("✓ 已确认", "● 待确认", "○ 未完成"):
            self.assertIn(label, SCRIPT)

    def test_switching_cycle_resets_result_and_renders_selected_statuses(self) -> None:
        start = SCRIPT.index("function selectReportCycle")
        end = SCRIPT.index("async function loadReportCycles", start)
        source = SCRIPT[start:end]
        self.assertIn("resetReportResult()", source)
        self.assertIn("renderReportCycleReadiness()", source)
        self.assertIn("cycleKey(cycle) === value", source)

    def test_generate_button_requires_three_confirmed_modules(self) -> None:
        self.assertIn("const ready = Boolean(cycle) && !firstIncomplete", SCRIPT)
        self.assertIn("reportCycleGenerateButton.disabled = !ready || reportState.isGenerating", SCRIPT)
        for field in ("cleaned_data_status", "hot_intent_status", "unknown_issue_status"):
            self.assertIn(field, SCRIPT)

    def test_incomplete_module_has_specific_message_and_navigation(self) -> None:
        for label in ("数据清洗", "热门意图分析", "未知问题分析"):
            self.assertIn(label, SCRIPT)
        self.assertIn("请先完成并确认本周期的${label}", SCRIPT)
        self.assertIn('data-report-go="data-cleaning"', PAGE)
        self.assertIn('data-report-go="hot-intent"', PAGE)
        self.assertIn('data-report-go="unknown-issue"', PAGE)

    def test_cycle_generation_only_posts_binding_fields(self) -> None:
        source = self._cycle_generation_source()
        self.assertIn('fetch("/api/v1/weekly-report/generate-from-cycle"', source)
        self.assertIn("client: cycle.client", source)
        self.assertIn("start_date: cycle.start_date", source)
        self.assertIn("end_date: cycle.end_date", source)
        self.assertNotIn("FormData", source)
        for forbidden in ("call_detail_file", "hot_intent_file", "knowledge_base_file", "finalNewQuestions"):
            self.assertNotIn(forbidden, source)

    def test_primary_flow_contains_no_upload_or_manual_business_inputs(self) -> None:
        weekly = PAGE[PAGE.index('id="view-weekly-report"'):]
        primary = weekly[:weekly.index('id="report-legacy-workflow"')]
        for forbidden in (
            "report-call-detail-file", "report-previous-ai-read-file", "report-hot-intent-file",
            "report-knowledge-base-file", "report-new-questions", "report-monthly-ai-month",
            "report-monthly-ai-rate",
        ):
            self.assertNotIn(forbidden, primary)

    def test_legacy_six_file_flow_is_kept_in_collapsed_compatibility_area(self) -> None:
        details_start = PAGE.index('id="report-legacy-workflow"')
        details_tag_end = PAGE.index(">", details_start)
        self.assertNotIn(" open", PAGE[details_start:details_tag_end])
        self.assertIn("旧版文件生成方式（兼容）", PAGE)
        self.assertIn('fetch("/api/v1/weekly-report/generate-from-raw"', SCRIPT)
        self.assertIn("async function runLegacyReportGeneration", SCRIPT)

    def test_success_result_keeps_open_and_download_actions(self) -> None:
        self.assertIn('id="report-result-client"', PAGE)
        self.assertIn('id="report-open-button"', PAGE)
        self.assertIn('id="report-download-button"', PAGE)
        source = self._cycle_generation_source()
        self.assertIn("payload.open_url", source)
        self.assertIn("payload.download_url", source)
        self.assertIn("renderReportResult(payload)", source)

    def test_knowledge_base_snapshot_is_required_before_cycle_generation(self) -> None:
        self.assertIn("showReportError(message)", self._cycle_generation_source())
        service = (PROJECT_ROOT / "app" / "services" / "report_cycle_weekly_report.py").read_text(encoding="utf-8")
        self.assertIn("当前周期尚未绑定可用的AI知识库快照。", service)
        primary = PAGE[PAGE.index('id="view-weekly-report"'):PAGE.index('id="report-legacy-workflow"')]
        self.assertIn('id="report-knowledge-snapshot-file"', primary)
        self.assertIn('fetch("/api/v1/weekly-report/knowledge-base/upload"', SCRIPT)
        self.assertIn('knowledge_base_status !== "confirmed"', SCRIPT)


if __name__ == "__main__":
    unittest.main()
