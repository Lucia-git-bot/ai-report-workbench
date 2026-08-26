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


if __name__ == "__main__":
    unittest.main()
