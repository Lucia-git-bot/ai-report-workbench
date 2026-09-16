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
        script = APP_JS.read_text(encoding="utf-8")
        config = (PROJECT_ROOT / "app" / "static" / "customer-config.js").read_text(encoding="utf-8")
        self.assertIn('route: "unknown-issue"', config)
        self.assertIn('view: "unknown-question"', config)
        self.assertNotIn('route: "knowledge-match"', config)
        self.assertNotIn('"knowledge-match":', script)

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

    def test_manual_review_rows_can_be_added_without_copying_text(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn("部分匹配 / 人工确认", page)
        self.assertIn("加入本期新增问题", script)
        self.assertIn("dataset.addManualQuestion", script)
        self.assertIn("addManualReviewQuestion(item)", script)
        self.assertIn("questionText: question", script)
        self.assertIn('sourceType: "manual_confirm"', script)

    def test_custom_questions_are_added_as_individual_editable_items(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn('id="unknown-add-custom-button"', page)
        self.assertIn("+ 自定义添加问题", page)
        self.assertIn("function addCustomUnknownQuestion", script)
        self.assertIn('sourceType: "manual_add"', script)
        self.assertIn("data-unknown-final-question", script)

    def test_manual_and_custom_items_can_be_deleted(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn('class="unknown-review-remove"', script)
        self.assertIn("unknownState.extraReviewItems = unknownState.extraReviewItems.filter", script)
        self.assertIn("item.remove()", script)

    def test_confirmation_submits_sources_and_blocks_exact_duplicates(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        start = script.index("async function confirmUnknownResult()")
        end = script.index("\nasync function downloadUnknownResult", start)
        confirmation = script[start:end]
        self.assertIn("sourceType: item.dataset.sourceType", confirmation)
        self.assertIn("sourceId: item.dataset.sourceId", confirmation)
        self.assertIn("存在完全相同的新增问题", confirmation)

    def test_weekly_report_primary_flow_still_has_no_manual_question_box(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        weekly = page[page.index('id="view-weekly-report"'):]
        primary = weekly[:weekly.index('id="report-legacy-workflow"')]
        self.assertNotIn('id="report-new-questions"', primary)

    def test_confirmed_result_has_edit_button(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn('id="unknown-edit-button"', page)
        self.assertIn("编辑结果", page)
        self.assertIn('unknownEditButton.hidden = unknownState.status !== "confirmed"', script)

    def test_edit_button_reopens_saved_result_without_resubmitting_analysis(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        start = script.index("async function editConfirmedUnknownResult()")
        end = script.index("\nasync function downloadUnknownResult", start)
        editing = script[start:end]
        self.assertIn('fetch("/api/v1/unknown-issue/edit-confirmed"', editing)
        self.assertIn("unknownState.isEditingConfirmed = true", editing)
        self.assertIn("未知问题结果待重新确认", script)
        self.assertNotIn("new_faq_candidates", editing)

    def test_editing_uses_existing_inputs_and_requires_reconfirmation(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn('input.disabled = confirmed', script)
        self.assertIn('remove.hidden = confirmed', script)
        self.assertIn('select.disabled = unknownState.status === "confirmed"', script)
        self.assertIn('"确认未知问题结果"', script)


if __name__ == "__main__":
    unittest.main()
