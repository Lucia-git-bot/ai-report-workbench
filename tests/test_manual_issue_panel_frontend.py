from __future__ import annotations

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"


class ManualIssuePanelFrontendTests(unittest.TestCase):
    """静态检查：面板注入到「未知问题分析」页内，且不再新增独立导航。"""

    def setUp(self) -> None:
        self.panel = (STATIC / "manual-issues-panel.js").read_text(encoding="utf-8")
        self.config = (STATIC / "customer-config.js").read_text(encoding="utf-8")
        self.app_js = (STATIC / "app.js").read_text(encoding="utf-8")

    def test_panel_is_injected_into_the_existing_unknown_issue_view(self) -> None:
        self.assertIn('panelQuery("view-unknown-question")', self.panel)
        self.assertIn("insertBefore(panel, host.firstChild)", self.panel)
        # 不再自建视图/导航
        self.assertNotIn("view-manual-issues", self.panel)
        self.assertNotIn("data-view", self.panel)

    def test_panel_exposes_both_modes_and_custom_add_flow(self) -> None:
        for label in ("AI 自动分析", "手动新增问题", "+ 自定义添加问题", "确认保存", "移除"):
            self.assertIn(label, self.panel)
        self.assertIn('setMode("manual")', self.panel)
        self.assertIn('setMode("ai")', self.panel)

    def test_panel_reuses_the_existing_manual_issue_api(self) -> None:
        self.assertIn("/api/v1/manual-issues", self.panel)
        self.assertIn('method: "POST"', self.panel)
        self.assertIn('method: "PATCH"', self.panel)
        self.assertIn('method: "DELETE"', self.panel)
        self.assertIn("/cycles", self.panel)

    def test_no_separate_navigation_entry_remains(self) -> None:
        self.assertNotIn("manual-issues", self.config)
        self.assertNotIn("manual_issue_management", self.config)
        self.assertEqual(self.config.count("route: \"manual-issues\""), 0)

    def test_app_js_loads_only_the_panel_module(self) -> None:
        self.assertIn('import("./manual-issues-panel.js")', self.app_js)
        self.assertNotIn('import("./manual-issues.js")', self.app_js)

    def test_panel_hides_ai_content_only_in_manual_mode(self) -> None:
        self.assertIn('manualPanelState.mode === "manual" ? "none" : ""', self.panel)
        self.assertIn("isKongtongMonthlyActive", self.panel)

    def test_confirm_save_no_longer_requires_new_input(self) -> None:
        # 已有保存内容时点「确认保存」不再走前端必填拦截，而是交给后端确认。
        self.assertNotIn("请先点击「+ 自定义添加问题」并输入至少一条问题", self.panel)
        self.assertIn("manual-issue-status", self.panel)
        self.assertIn("已确认（手动）", self.panel)
        self.assertIn("payload.message", self.panel)

    def test_panel_uses_confirm_endpoint_and_cache_busted_import(self) -> None:
        # 没有新输入时走专用确认入口，避免依赖"空 questions"的兼容分支。
        self.assertIn("await panelRequest(base, {", self.panel)
        self.assertIn("/confirm", self.panel)
        # 前端模块带版本参数，避免浏览器用旧缓存（app.js 里动态导入）。
        self.assertIn('import("./manual-issues-panel.js?v=', self.app_js)


if __name__ == "__main__":
    unittest.main()
