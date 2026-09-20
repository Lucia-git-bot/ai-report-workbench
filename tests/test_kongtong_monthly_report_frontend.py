from __future__ import annotations

import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
PAGE = (PROJECT_ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
SCRIPT = (PROJECT_ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")


class KongtongMonthlyReportFrontendTests(unittest.TestCase):
    def test_kongtong_uses_monthly_title_without_removing_weekly_title(self) -> None:
        self.assertIn('id="kongtong-monthly-report"', PAGE)
        self.assertIn("monthly ? \"月报生成\" : \"周报生成\"", SCRIPT)
        self.assertIn('id="weekly-report-title">周报生成', PAGE)

    def test_monthly_report_uses_natural_month_input(self) -> None:
        self.assertIn('type="month" id="monthly-report-period-key"', PAGE)
        self.assertIn("formatMonthlyReportPeriod", SCRIPT)
        self.assertIn("年${match[2]}月", SCRIPT)

    def test_data_cleaning_status_uses_existing_monthly_api(self) -> None:
        self.assertIn("/api/v1/monthly-data-cleaning/${encodeURIComponent(workspaceState.customerId)}/monthly/", SCRIPT)
        self.assertIn("if (response.status === 404) return { status: \"missing\"", SCRIPT)

    def test_hot_intent_status_uses_existing_monthly_api(self) -> None:
        self.assertIn("/api/v1/hot-intent/monthly-cycle/${encodeURIComponent(workspaceState.customerId)}/", SCRIPT)
        self.assertIn("payload.cycle_binding?.status || payload.status", SCRIPT)

    def test_unknown_issue_is_explicitly_reserved_as_incomplete(self) -> None:
        self.assertIn("未知问题分析尚未完成", PAGE)
        self.assertIn('unknownIssue: { status: "missing", updatedAt: null }', SCRIPT)

    def test_statuses_cover_missing_draft_confirmed_and_error(self) -> None:
        for label in ("○ 未开始", "● 待确认", "✓ 已确认", "! 不可用/异常"):
            self.assertIn(label, SCRIPT)

    def test_generate_button_requires_all_three_confirmed_modules(self) -> None:
        source = SCRIPT[SCRIPT.index("function renderMonthlyReportReadiness"):SCRIPT.index("async function readMonthlyDataCleaningStatus")]
        self.assertIn('if (moduleState.status !== "confirmed") allConfirmed = false', source)
        self.assertIn("monthlyReportGenerateButton.disabled = !allConfirmed", source)
        self.assertIn("请先完成并确认全部月报数据模块。", source)

    def test_all_three_processing_routes_are_available(self) -> None:
        for route in ("data-cleaning", "hot-intent", "unknown-issue"):
            self.assertIn(f'data-monthly-report-go="{route}"', PAGE)
        self.assertIn("navigate(button.dataset.monthlyReportGo)", SCRIPT)

    def test_template_area_is_placeholder_only(self) -> None:
        self.assertIn("上月报告母版", PAGE)
        self.assertIn("母版状态", PAGE)
        self.assertIn("未找到", PAGE)
        self.assertIn("历史HTML存储能力尚未接入", PAGE)

    def test_only_first_two_flow_steps_are_active(self) -> None:
        self.assertIn('data-step-status="active">1. 选择报告月份', PAGE)
        self.assertIn('data-step-status="active">2. 检查数据准备情况', PAGE)
        self.assertIn('data-step-status="pending">3. 生成月报', PAGE)
        self.assertIn('data-step-status="pending">5. 下载HTML', PAGE)

    def test_weekly_cycle_and_legacy_generation_remain_present(self) -> None:
        self.assertIn('fetch("/api/v1/weekly-report/report-cycles")', SCRIPT)
        self.assertIn('fetch("/api/v1/weekly-report/generate-from-cycle"', SCRIPT)
        self.assertIn('id="report-legacy-workflow"', PAGE)
        self.assertIn("else loadReportCycles()", SCRIPT)


if __name__ == "__main__":
    unittest.main()
