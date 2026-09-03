from __future__ import annotations

import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
INDEX_HTML = PROJECT_ROOT / "app" / "static" / "index.html"
APP_JS = PROJECT_ROOT / "app" / "static" / "app.js"


class UnknownIssueFrontendTests(unittest.TestCase):
    def test_navigation_opens_a_real_unknown_issue_view(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        self.assertIn('id="view-unknown-question"', page)
        nav_start = page.index('data-view="unknown-question"')
        nav_end = page.index("</button>", nav_start)
        self.assertNotIn("开发中", page[nav_start:nav_end])
        self.assertIn("包含知识库匹配能力", page[nav_start:nav_end])
        self.assertNotIn('data-view="knowledge-match"', page)

    def test_unknown_issue_page_explains_the_integrated_flow(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        card_start = page.index('class="unknown-process-card"')
        flow_tag_start = page.index('class="unknown-process-flow"', card_start)
        flow_start = page.index(">", flow_tag_start) + 1
        flow_end = page.index("</div>", flow_start)
        flow = page[flow_start:flow_end]
        steps = (
            "上传未知问题Excel + AI知识库Excel",
            "问题清洗",
            "问题归并",
            "标准问法生成",
            "知识库匹配",
            "新增FAQ候选筛选",
        )
        positions = [flow.index(step) for step in steps]
        self.assertEqual(positions, sorted(positions))

    def test_page_has_upload_readiness_tabs_and_download_controls(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        for marker in (
            'id="unknown-issue-file"',
            'id="unknown-knowledge-file"',
            'id="unknown-analyze-button"',
            'id="unknown-score-value"',
            'data-unknown-tab="new"',
            'data-unknown-tab="covered"',
            'data-unknown-tab="manual"',
            'id="unknown-download-button"',
        ):
            self.assertIn(marker, page)

    def test_script_posts_both_files_and_renders_all_result_groups(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn('formData.append("unknown_file", unknownState.unknown)', script)
        self.assertIn('formData.append("knowledge_file", unknownState.knowledge)', script)
        self.assertIn('fetch("/api/v1/unknown-issue/analyze"', script)
        self.assertIn("payload.new_faq_candidates", script)
        self.assertIn("payload.covered_faqs", script)
        self.assertIn("payload.manual_review", script)

    def test_real_ai_frontend_waits_up_to_thirty_minutes(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        unknown_start = script.index("async function runUnknownAnalysis")
        unknown_end = script.index("async function downloadUnknownResult", unknown_start)
        unknown_analysis = script[unknown_start:unknown_end]
        self.assertIn("const UNKNOWN_ANALYSIS_TIMEOUT_MS = 30 * 60 * 1000", script)
        self.assertIn("controller.abort(), UNKNOWN_ANALYSIS_TIMEOUT_MS", unknown_analysis)
        self.assertNotIn("controller.abort(), 300000", unknown_analysis)

    def test_page_selects_an_existing_confirmed_report_cycle(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn('id="unknown-cycle-select"', page)
        self.assertIn("仅显示基础数据已经确认的周期", page)
        self.assertIn('fetch("/api/v1/unknown-issue/report-cycles")', script)
        self.assertIn("unknownState.cycles[0]", script)
        self.assertNotIn("从文件名", page)

    def test_analysis_posts_selected_cycle_and_saves_draft(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn('formData.append("client", unknownState.selectedCycle.client)', script)
        self.assertIn('formData.append("start_date", unknownState.selectedCycle.start_date)', script)
        self.assertIn('formData.append("end_date", unknownState.selectedCycle.end_date)', script)
        self.assertIn("renderUnknownReview(payload)", script)
        self.assertIn("未知问题分析完成并保存为待确认", script)

    def test_candidate_review_supports_decision_and_editing(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn('id="unknown-review-section"', page)
        self.assertIn('id="unknown-review-list"', page)
        self.assertIn('data-unknown-review-decision', script)
        self.assertIn('<option value="keep">保留</option>', script)
        self.assertIn('<option value="reject">不保留</option>', script)
        self.assertIn('data-unknown-final-question', script)

    def test_confirm_requires_every_candidate_and_only_submits_decisions(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        start = script.index("async function confirmUnknownResult()")
        end = script.index("\nasync function downloadUnknownResult", start)
        confirmation = script[start:end]
        self.assertIn("请先完成所有候选问题", confirmation)
        self.assertIn('fetch("/api/v1/unknown-issue/review-final-questions"', confirmation)
        self.assertIn('fetch("/api/v1/unknown-issue/confirm"', confirmation)
        self.assertIn("decisions", confirmation)
        self.assertNotIn("new_faq_candidates", confirmation)

    def test_empty_candidate_set_can_be_confirmed(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn("本期暂无候选新增问题，可直接确认。", script)
        self.assertIn("reviewed !== selects.length", script)
        self.assertIn("已确认：本期暂无新增问题。", script)

    def test_switching_cycle_resets_and_reloads_its_own_result(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        start = script.index("async function selectUnknownCycle")
        end = script.index("\nasync function loadUnknownCycles", start)
        selection = script[start:end]
        self.assertIn("resetUnknownResults();", selection)
        self.assertIn("loadSelectedUnknownResult()", selection)
        self.assertIn("encodeURIComponent(cycle.client)", script)

    def test_excel_download_remains_independent_from_confirmation(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn('id="unknown-download-button"', page)
        self.assertIn('id="unknown-confirm-button"', page)
        self.assertIn("downloadUnknownResult", script)
        self.assertIn("confirmUnknownResult", script)


if __name__ == "__main__":
    unittest.main()
