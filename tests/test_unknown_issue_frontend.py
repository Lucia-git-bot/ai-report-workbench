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


if __name__ == "__main__":
    unittest.main()
