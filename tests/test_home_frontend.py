from __future__ import annotations

import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
INDEX_HTML = (PROJECT_ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
APP_JS = (PROJECT_ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
CUSTOMER_CONFIG = (PROJECT_ROOT / "app" / "static" / "customer-config.js").read_text(encoding="utf-8")


class HomeFrontendTests(unittest.TestCase):
    def test_home_is_initial_view(self) -> None:
        self.assertIn('class="view active" id="view-home"', INDEX_HTML)

    def test_root_without_hash_uses_home(self) -> None:
        self.assertIn('navigate(window.location.hash.slice(1) || "home")', APP_JS)

    def test_unknown_hash_falls_back_to_home(self) -> None:
        self.assertIn('const requestedView = viewMeta[normalizedView] ? normalizedView : "home"', APP_JS)
        self.assertIn('const safeView = isViewAvailable(requestedView) ? requestedView : "home"', APP_JS)

    def test_home_hash_is_registered(self) -> None:
        self.assertIn('home: {\n    title: "首页"', APP_JS)

    def test_existing_module_hashes_remain_registered_and_refreshable(self) -> None:
        for view_name in (
            "data-cleaning",
            "hot-intent",
            "unknown-issue",
            "weekly-report",
        ):
            self.assertIn(f'route: "{view_name}"', CUSTOMER_CONFIG)
        self.assertIn('view: "unknown-question"', CUSTOMER_CONFIG)
        self.assertIn('"unknown-question": "unknown-issue"', APP_JS)

    def test_home_has_configured_feature_cards_with_correct_targets(self) -> None:
        expected_cards = {
            "data-cleaning": "数据清洗",
            "hot-intent": "热门意图分析",
            "unknown-issue": "未知问题分析",
            "weekly-report": "周报生成",
        }
        self.assertEqual(CUSTOMER_CONFIG.count("    route:"), 4)
        for view_name, label in expected_cards.items():
            self.assertIn(f'route: "{view_name}"', CUSTOMER_CONFIG)
            self.assertIn(f'title: "{label}"', CUSTOMER_CONFIG)
        self.assertNotIn('route: "knowledge-match"', CUSTOMER_CONFIG)
        self.assertIn('id="home-feature-grid"', INDEX_HTML)

    def test_feature_cards_use_one_extensible_navigation_handler(self) -> None:
        self.assertIn("WORKBENCH_MODULES.forEach((module)", APP_JS)
        self.assertIn("homeButton.dataset.homeView = module.route", APP_JS)
        self.assertIn('document.querySelectorAll("[data-home-view]")', APP_JS)
        self.assertIn("navigate(card.dataset.homeView)", APP_JS)

    def test_logo_returns_home(self) -> None:
        self.assertIn('id="home-brand"', INDEX_HTML)
        self.assertIn('#home-brand").addEventListener("click", () => navigate("home")', APP_JS)

    def test_breadcrumb_returns_home(self) -> None:
        self.assertIn('id="breadcrumb-home"', INDEX_HTML)
        self.assertIn('#breadcrumb-home").addEventListener("click", () => navigate("home")', APP_JS)

    def test_hash_navigation_is_preserved_on_change(self) -> None:
        self.assertIn(
            'window.addEventListener("hashchange", () => navigate(window.location.hash.slice(1)))',
            APP_JS,
        )
        self.assertIn('history.replaceState(null, "", `#${safeView}`)', APP_JS)


if __name__ == "__main__":
    unittest.main()
