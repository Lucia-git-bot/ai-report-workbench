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
        self.assertIn("if (response.status === 404) {", SCRIPT)
        self.assertIn('status: "missing", updatedAt: null, detail: "该月份尚未完成数据清洗"', SCRIPT)

    def test_hot_intent_status_uses_existing_monthly_api(self) -> None:
        self.assertIn("/api/v1/hot-intent/monthly-cycle/${encodeURIComponent(workspaceState.customerId)}/", SCRIPT)
        self.assertIn("payload.cycle_binding?.status || payload.status", SCRIPT)

    def test_unknown_issue_status_uses_the_real_status_api(self) -> None:
        self.assertIn("async function readMonthlyUnknownIssueStatus(periodKey)", SCRIPT)
        self.assertIn("/api/v1/monthly-unknown-issue/${encodeURIComponent(workspaceState.customerId)}/", SCRIPT)
        self.assertIn("Stage A 已确认，最终结果未完成", SCRIPT)
        self.assertIn("final_source", SCRIPT)
        # The placeholder that always reported "missing" must be gone.
        self.assertNotIn('monthlyReportState.modules.unknownIssue = { status: "missing"', SCRIPT)

    def test_statuses_cover_missing_draft_confirmed_and_error(self) -> None:
        for label in ("○ 未开始", "● 待确认", "✓ 已确认", "! 读取异常"):
            self.assertIn(label, SCRIPT)

    def test_generate_button_requires_modules_and_a_validated_template(self) -> None:
        source = SCRIPT[SCRIPT.index("function renderMonthlyReportReadiness"):SCRIPT.index("async function readMonthlyDataCleaningStatus")]
        self.assertIn('if (moduleState.status !== "confirmed") allConfirmed = false', source)
        self.assertIn("monthlyReportGenerateButton.disabled = !readyToGenerate", source)
        self.assertIn("monthlyReportState.template?.validated", source)
        self.assertIn("monthlyReportBlockingHint", source)

    def test_all_three_processing_routes_are_available(self) -> None:
        for route in ("data-cleaning", "hot-intent", "unknown-issue"):
            self.assertIn(f'data-monthly-report-go="{route}"', PAGE)
        self.assertIn("navigate(button.dataset.monthlyReportGo)", SCRIPT)

    def test_template_area_reads_real_status_and_supports_upload(self) -> None:
        self.assertIn("上月报告母版", PAGE)
        self.assertIn('id="monthly-report-template-state"', PAGE)
        self.assertIn('id="monthly-report-master-file"', PAGE)
        self.assertIn('id="monthly-report-master-upload"', PAGE)
        self.assertIn("async function readMonthlyReportTemplateStatus(periodKey)", SCRIPT)
        self.assertIn("/api/v1/monthly-report/template/", SCRIPT)
        self.assertIn('fetch("/api/v1/monthly-report/template", {', SCRIPT)
        # The old "capability not integrated" placeholder must be gone.
        self.assertNotIn("历史HTML存储能力尚未接入", PAGE)

    def test_generate_preview_and_download_are_wired_to_the_backend(self) -> None:
        self.assertIn('fetch("/api/v1/monthly-report/generate", {', SCRIPT)
        self.assertIn('monthlyReportFileUrl("open")', SCRIPT)
        self.assertIn('monthlyReportFileUrl("download")', SCRIPT)
        self.assertIn('id="monthly-report-preview-button"', PAGE)
        self.assertIn('id="monthly-report-download-button"', PAGE)
        self.assertNotIn("月报生成将在后续开发中接入", SCRIPT)

    def test_monthly_period_is_restored_and_never_defaults_to_today(self) -> None:
        self.assertIn("rememberedMonthlyPeriod", SCRIPT)
        self.assertIn("rememberMonthlyPeriod", SCRIPT)
        self.assertIn("/api/v1/monthly-report/periods?customer_id=", SCRIPT)
        self.assertIn("async function ensureMonthlyReportPeriod()", SCRIPT)
        self.assertNotIn("toISOString().slice(0, 7)", SCRIPT)

    def test_workspace_selection_survives_a_refresh(self) -> None:
        self.assertIn('const WORKSPACE_STORAGE_KEY = "ai-report-workbench:workspace-selection"', SCRIPT)
        self.assertIn("rememberWorkspaceSelection", SCRIPT)
        self.assertIn("readStorage(WORKSPACE_STORAGE_KEY, null)", SCRIPT)

    def test_late_responses_cannot_overwrite_another_customer_or_month(self) -> None:
        source = SCRIPT[SCRIPT.index("async function loadMonthlyReportDependencies"):SCRIPT.index("function selectMonthlyReportPeriod")]
        self.assertIn("monthlyReportContextMatches(customerIdSnapshot, periodKey)", source)
        self.assertIn("requestSequence !== monthlyReportState.requestSequence", source)

    def test_flow_steps_are_driven_by_readiness_and_generation(self) -> None:
        self.assertIn("function renderMonthlyReportSteps(readyToGenerate, generated)", SCRIPT)
        self.assertIn('step.dataset.stepStatus = statuses[index]', SCRIPT)
        self.assertIn('data-step-status="active">1. 选择报告月份', PAGE)
        self.assertIn('data-step-status="active">2. 检查数据准备情况', PAGE)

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
