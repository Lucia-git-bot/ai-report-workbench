from __future__ import annotations

import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
STATIC_ROOT = PROJECT_ROOT / "app" / "static"
INDEX_HTML = (STATIC_ROOT / "index.html").read_text(encoding="utf-8")
APP_JS = (STATIC_ROOT / "app.js").read_text(encoding="utf-8")
CUSTOMER_CONFIG = (STATIC_ROOT / "customer-config.js").read_text(encoding="utf-8")


class CustomerWorkspaceFrontendTests(unittest.TestCase):
    def test_home_has_customer_and_report_type_selectors(self) -> None:
        self.assertIn('id="home-customer-select"', INDEX_HTML)
        self.assertIn('id="home-report-type-select"', INDEX_HTML)

    def test_first_customer_config_contains_the_six_requested_customers(self) -> None:
        for customer in ("同仁医院", "崆峒胜境", "灵山", "拈花湾", "尼山", "海昌集团"):
            self.assertIn(f'name: "{customer}"', CUSTOMER_CONFIG)

    def test_tongren_only_supports_weekly_with_complete_features(self) -> None:
        start = CUSTOMER_CONFIG.index('id: "tongren-hospital"')
        end = CUSTOMER_CONFIG.index('id: "kongtong"')
        config = CUSTOMER_CONFIG[start:end]
        self.assertIn("weekly:", config)
        self.assertNotIn("monthly:", config)
        for feature in ("data_cleaning", "hot_intent", "unknown_issue", "report_generation"):
            self.assertIn(f'"{feature}"', config)
        self.assertNotIn('"knowledge_match"', config)

    def test_kongtong_only_supports_monthly_with_complete_features(self) -> None:
        start = CUSTOMER_CONFIG.index('id: "kongtong"')
        end = CUSTOMER_CONFIG.index('id: "lingshan"')
        config = CUSTOMER_CONFIG[start:end]
        self.assertIn("monthly:", config)
        self.assertNotIn("weekly:", config)
        for feature in ("data_cleaning", "hot_intent", "unknown_issue", "report_generation"):
            self.assertIn(f'"{feature}"', config)
        self.assertNotIn('"knowledge_match"', config)

    def test_other_scenic_customers_only_enable_monthly_hot_intent(self) -> None:
        self.assertIn('name: "海洋王国"', CUSTOMER_CONFIG)
        for customer_id in (
            "lingshan",
            "nianhuawan",
            "nishan",
            "haichang",
            "changsha-ice-world",
            "ocean-kingdom",
        ):
            marker = f'id: "{customer_id}"'
            start = CUSTOMER_CONFIG.index(marker)
            next_start = CUSTOMER_CONFIG.find("\n  {", start + len(marker))
            config = CUSTOMER_CONFIG[start:next_start if next_start >= 0 else len(CUSTOMER_CONFIG)]
            self.assertIn('reports: { monthly: { features: ["hot_intent"] } }', config)
            self.assertNotIn("unknown_issue", config)
            self.assertNotIn("report_generation", config)

    def test_report_type_options_are_derived_from_selected_customer(self) -> None:
        self.assertIn("supportedReportTypes(customer)", APP_JS)
        self.assertIn("homeReportTypeSelect.replaceChildren()", APP_JS)
        self.assertIn("homeReportTypeSelect.disabled = reportTypes.length <= 1", APP_JS)

    def test_feature_visibility_is_driven_by_data_feature_attributes(self) -> None:
        self.assertIn('document.querySelectorAll("[data-feature]")', APP_JS)
        self.assertIn("element.hidden = !workspaceState.features.has(element.dataset.feature)", APP_JS)
        for feature in ("data_cleaning", "hot_intent", "unknown_issue", "report_generation"):
            self.assertIn(f'feature: "{feature}"', CUSTOMER_CONFIG)

    def test_customer_or_report_change_reapplies_configuration(self) -> None:
        self.assertIn('homeCustomerSelect.addEventListener("change"', APP_JS)
        self.assertIn('homeReportTypeSelect.addEventListener("change"', APP_JS)
        self.assertGreaterEqual(APP_JS.count("applyWorkspaceConfiguration();"), 2)

    def test_unsupported_current_module_returns_home(self) -> None:
        self.assertIn("if (keepCurrentView && !isViewAvailable(currentView)) navigate(\"home\")", APP_JS)
        self.assertIn('const safeView = isViewAvailable(requestedView) ? requestedView : "home"', APP_JS)

    def test_knowledge_match_is_internal_to_unknown_issue(self) -> None:
        self.assertNotIn('route: "knowledge-match"', CUSTOMER_CONFIG)
        self.assertIn('route: "unknown-issue"', CUSTOMER_CONFIG)
        self.assertIn('view: "unknown-question"', CUSTOMER_CONFIG)
        self.assertEqual(INDEX_HTML.count('id="view-unknown-question"'), 1)


if __name__ == "__main__":
    unittest.main()
