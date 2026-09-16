from __future__ import annotations

import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
INDEX_HTML = PROJECT_ROOT / "app" / "static" / "index.html"
APP_JS = PROJECT_ROOT / "app" / "static" / "app.js"


class HotIntentFrontendResultTests(unittest.TestCase):
    def test_result_page_has_summary_ranking_and_download_layers(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        ordered_ids = (
            'class="result-metrics"',
            'id="analysis-summary-title"',
            'id="ranking-title"',
            'id="download-button"',
        )
        positions = [page.index(marker) for marker in ordered_ids]
        self.assertEqual(positions, sorted(positions))
        for element_id in (
            'id="summary-overview"',
            'id="summary-top-three"',
            'id="summary-movement-list"',
            'id="ranking-description"',
            'id="download-description"',
        ):
            self.assertIn(element_id, page)

    def test_result_copy_is_generated_from_api_payload(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn("const displayedCount = payload.top_twenty.length", script)
        self.assertIn("const totalCount = payload.summary.intent_count", script)
        self.assertIn("rows.slice(0, 3)", script)
        self.assertIn('item.rank_change?.startsWith("↑")', script)
        self.assertIn('item.rank_change?.startsWith("↓")', script)
        self.assertIn('item.rank_change === "新上榜"', script)
        self.assertNotIn("完整结果共104条", script)

    def test_page_binds_analysis_to_an_existing_report_cycle(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        hot_view = page[page.index('id="view-hot-intent"'):page.index('id="view-unknown-question"')]
        self.assertEqual(hot_view.count('<select '), 1)
        self.assertEqual(hot_view.count('id="hot-intent-cycle-select"'), 1)
        self.assertNotIn('id="unknown-cycle-select"', hot_view)
        self.assertIn("仅显示基础数据已经确认的周期", hot_view)
        self.assertIn('id="hot-intent-cycle-summary"', hot_view)
        self.assertNotIn('id="start-date" type="date"', page)
        self.assertNotIn('id="end-date" type="date"', page)

    def test_cycle_selector_uses_confirmed_cycle_api_and_loads_selected_result(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn('fetch("/api/v1/hot-intent/report-cycles")', script)
        self.assertIn("cycleKey(state.cycles[0])", script)
        self.assertIn("/api/v1/hot-intent/cycle/${encodeURIComponent(cycle.client)}", script)
        self.assertIn('hotIntentCycleSelect.addEventListener("change"', script)
        self.assertIn("resetResults();", script)

    def test_entering_hot_intent_always_refreshes_confirmed_cycles(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        navigate = script[script.index("function navigate(viewName)"):script.index("\nfunction formatSize")]
        self.assertIn("if (!isMultiClientMonthlyMode()) loadHotIntentCycles();", navigate)
        self.assertNotIn("isHotIntent && !state.cyclesLoaded", navigate)

    def test_cycle_reload_preserves_valid_selection_otherwise_uses_latest(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        start = script.index("async function loadHotIntentCycles()")
        end = script.index("\nfunction resetResults", start)
        loader = script[start:end]
        self.assertIn("const previousSelection = state.selectedCycle ? cycleKey(state.selectedCycle) :", loader)
        self.assertIn("state.cycles.some((cycle) => cycleKey(cycle) === previousSelection)", loader)
        self.assertIn(": cycleKey(state.cycles[0])", loader)

    def test_bound_analysis_sends_cycle_identity_and_renders_draft(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn('formData.append("client", state.selectedCycle.client)', script)
        self.assertIn('formData.append("start_date", state.selectedCycle.start_date)', script)
        self.assertIn('formData.append("end_date", state.selectedCycle.end_date)', script)
        self.assertIn("renderHotIntentReview(payload.cycle_binding)", script)
        self.assertIn("热门意图结果待确认", script)

    def test_confirmation_only_submits_cycle_identity_not_visible_results(self) -> None:
        script = APP_JS.read_text(encoding="utf-8")
        function_start = script.index("async function confirmHotIntentResult()")
        function_end = script.index("\nfunction openRequirements", function_start)
        confirmation = script[function_start:function_end]
        self.assertIn('fetch("/api/v1/hot-intent/confirm"', confirmation)
        self.assertIn("client: cycle.client", confirmation)
        self.assertIn("start_date: cycle.start_date", confirmation)
        self.assertIn("end_date: cycle.end_date", confirmation)
        self.assertNotIn("top_twenty", confirmation)
        self.assertNotIn("result-table-body", confirmation)

    def test_review_area_supports_draft_confirmed_and_confirmation_time(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn('id="hot-intent-review-status"', page)
        self.assertIn('id="hot-intent-confirm-button"', page)
        self.assertIn('id="hot-intent-confirmed-at"', page)
        self.assertIn('status === "confirmed"', script)
        self.assertIn('status === "draft"', script)
        self.assertIn("确认时间：${state.confirmedAt}", script)

    def test_excel_download_remains_optional_for_confirmation(self) -> None:
        page = INDEX_HTML.read_text(encoding="utf-8")
        script = APP_JS.read_text(encoding="utf-8")
        self.assertIn('id="download-button"', page)
        self.assertIn("不下载也可确认并保存结果", page)
        self.assertIn("downloadButton.addEventListener", script)
        self.assertIn("hotIntentConfirmButton.addEventListener", script)


if __name__ == "__main__":
    unittest.main()
