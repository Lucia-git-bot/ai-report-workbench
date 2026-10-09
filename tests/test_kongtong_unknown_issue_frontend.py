from __future__ import annotations

import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
PAGE = (PROJECT_ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
SCRIPT = (PROJECT_ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
STYLES = (PROJECT_ROOT / "app" / "static" / "styles.css").read_text(encoding="utf-8")


class KongtongUnknownIssueFrontendTests(unittest.TestCase):
    def test_tongren_weekly_blocks_are_marked_weekly_only(self) -> None:
        self.assertIn("data-unknown-weekly-only", PAGE)
        self.assertIn("data-unknown-monthly-only", PAGE)
        self.assertIn('id="unknown-cycle-select"', PAGE)
        self.assertIn("患者自然语言未知问题记录", PAGE)
        self.assertIn("上传未知问题Excel + AI知识库Excel", PAGE)

    def test_kongtong_monthly_block_uses_natural_month_and_scenic_copy(self) -> None:
        start = PAGE.index('id="kongtong-unknown-monthly"')
        block = PAGE[start:]
        self.assertIn('type="month" id="kongtong-unknown-period-key"', block)
        self.assertIn("景区知识库Excel", block)
        self.assertIn("游客自然语言未知问题记录", block)
        self.assertIn("未知问题Excel", block)
        self.assertNotIn("患者自然语言", block)
        self.assertNotIn("同仁医院", block)

    def test_context_card_shows_customer_report_type_and_month(self) -> None:
        self.assertIn('id="kongtong-unknown-context"', PAGE)
        self.assertIn("<span>客户</span><strong>崆峒胜境</strong>", PAGE)
        self.assertIn("<span>报告类型</span><strong>月报</strong>", PAGE)
        self.assertIn('id="kongtong-unknown-period-display"', PAGE)

    def test_six_step_flow_is_explicit(self) -> None:
        for step in (
            "1. 上传文件",
            "2. 问题清洗与语义归并",
            "3. 知识库匹配",
            "4. Stage A人工审核",
            "5. 生成未覆盖问题",
            "6. Final确认",
        ):
            self.assertIn(step, PAGE)

    def test_mode_split_function_isolates_tongren_and_kongtong(self) -> None:
        source = SCRIPT[SCRIPT.index("function isKongtongMonthlyUnknownIssueMode"):SCRIPT.index("function renderKongtongUnknownContext")]
        self.assertIn('workspaceState.customerId === "kongtong"', source)
        self.assertIn('workspaceState.reportType === "monthly"', source)
        self.assertIn('element.classList.toggle("cleaning-mode-hidden", monthly)', source)
        self.assertIn("element.hidden = !monthly", source)

    def test_navigation_routes_kongtong_to_monthly_flow_only(self) -> None:
        source = SCRIPT[SCRIPT.index("function navigate(viewName)"):SCRIPT.index("function isViewAvailable")]
        self.assertIn("if (isUnknownQuestion) {", source)
        self.assertIn("configureUnknownIssueMode();", source)
        self.assertIn("if (!isKongtongMonthlyUnknownIssueMode()) loadUnknownCycles();", source)

    def test_workspace_switch_reconfigures_the_unknown_view(self) -> None:
        source = SCRIPT[SCRIPT.index("function applyWorkspaceConfiguration"):SCRIPT.index("function initializeWorkspaceConfiguration")]
        self.assertIn('if (renderedView === "unknown-question") {', source)
        self.assertIn("configureUnknownIssueMode();", source)
        self.assertIn("if (!isKongtongMonthlyUnknownIssueMode()) loadUnknownCycles();", source)

    def test_stage_a_request_posts_two_files_and_month_context(self) -> None:
        for statement in (
            'formData.append("customer_id", workspaceState.customerId)',
            'formData.append("period_key", kongtongUnknownState.periodKey)',
            'formData.append("unknown_issue_file", kongtongUnknownState.unknown)',
            'formData.append("knowledge_base_file", kongtongUnknownState.knowledge)',
        ):
            self.assertIn(statement, SCRIPT)
        self.assertIn('fetch("/api/v1/monthly-unknown-issue/stage-a/analyze"', SCRIPT)
        self.assertIn('fetch("/api/v1/monthly-unknown-issue/stage-a/confirm"', SCRIPT)
        self.assertIn('fetch("/api/v1/monthly-unknown-issue/stage-b/run"', SCRIPT)
        self.assertIn('fetch("/api/v1/monthly-unknown-issue/final/confirm"', SCRIPT)

    def test_stage_a_renders_thirteen_review_columns(self) -> None:
        source = SCRIPT[SCRIPT.index("function renderKongtongStageA"):SCRIPT.index("function renderKongtongFinal")]
        for field in (
            "row.index",
            "row.category",
            "row.standard_question",
            "row.representative_questions",
            "row.total_frequency",
            "row.merged_question_count",
            "row.coverage_status",
            "row.matched_questions",
            "row.answer_summary",
            "row.covered_part",
            "row.missing_part",
            "row.judgment_reason",
            "row.suggested_action",
        ):
            self.assertIn(field, source)
        self.assertIn("payload.review_columns", source)

    def test_final_table_only_exposes_four_delivery_columns(self) -> None:
        self.assertIn("<th>序号</th><th>分类</th><th>游客自然问法</th><th>当前状态</th>", PAGE)
        source = SCRIPT[SCRIPT.index("function renderKongtongFinal"):SCRIPT.index("function formatCleaningTimestamp")]
        self.assertIn("row.natural_question", source)
        self.assertIn("row.current_status", source)
        self.assertNotIn("judgment_reason", source)

    def test_data_cleaning_is_not_a_prerequisite(self) -> None:
        source = SCRIPT[SCRIPT.index("function updateKongtongUnknownReadiness"):SCRIPT.index("function updateKongtongUnknownStatusCard")]
        self.assertIn("const allReady = periodReady && filesReady && rulesReady", source)
        self.assertNotIn("cleaningReady", source)
        self.assertNotIn("请先完成并确认该月份的数据清洗。", SCRIPT)
        self.assertNotIn("dataCleaningConfirmed", SCRIPT)
        self.assertNotIn("热门意图已确认", source)

    def test_four_readiness_requirements_are_period_files_and_rules(self) -> None:
        self.assertNotIn("data-kongtong-unknown-requirement=\"cleaning\"", PAGE)
        for name in ("period", "unknown", "knowledge", "rules"):
            self.assertIn(f'data-kongtong-unknown-requirement="{name}"', PAGE)
        self.assertEqual(PAGE.count("data-kongtong-unknown-requirement="), 4)

    def test_full_readiness_reaches_one_hundred_percent(self) -> None:
        source = SCRIPT[SCRIPT.index("function updateKongtongUnknownReadiness"):SCRIPT.index("function updateKongtongUnknownStatusCard")]
        self.assertIn("const percent = Math.round((readyCount / 4) * 100)", source)
        self.assertIn("Number(rulesReady)", source)

    def test_new_month_shows_not_started_instead_of_an_error(self) -> None:
        source = SCRIPT[SCRIPT.index("function updateKongtongUnknownStatusCard"):SCRIPT.index("async function loadKongtongUnknownStatus")]
        self.assertIn("Stage A：未开始", source)
        self.assertIn("知识库未覆盖问题：未开始", source)
        self.assertNotIn('card.dataset.status = "error"', source)

    def test_bare_framework_not_found_is_mapped_to_a_business_message(self) -> None:
        source = SCRIPT[SCRIPT.index("const UNKNOWN_ISSUE_FRAMEWORK_DETAILS"):SCRIPT.index("function setKongtongUnknownRequirement")]
        self.assertIn('"not found"', source)
        self.assertIn("重启工作台", source)
        self.assertIn("UNKNOWN_ISSUE_FRAMEWORK_DETAILS.has(detail.trim().toLowerCase())", source)

    def test_stage_b_requires_confirmed_stage_a(self) -> None:
        source = SCRIPT[SCRIPT.index("async function runKongtongStageB"):SCRIPT.index("async function confirmKongtongFinal")]
        self.assertIn('if (kongtongUnknownState.stageAStatus !== "confirmed")', source)
        self.assertIn("请先确认Stage A审核结果", source)
        self.assertIn('kongtongUnknownState.finalStatus === "confirmed"', source)

    def test_stage_b_has_an_explicit_button_gated_on_confirmed_stage_a(self) -> None:
        self.assertIn('id="kongtong-unknown-stage-b-run"', PAGE)
        self.assertIn("生成未覆盖问题", PAGE)
        self.assertIn('kongtongUnknownStageBRun.addEventListener("click", runKongtongStageB)', SCRIPT)
        source = SCRIPT[SCRIPT.index("function updateKongtongUnknownReadiness"):SCRIPT.index("function updateKongtongUnknownStatusCard")]
        self.assertIn("kongtongUnknownStageBRun.hidden = !stageAConfirmed", source)

    def test_confirmed_results_are_read_only(self) -> None:
        source = SCRIPT[SCRIPT.index("function renderKongtongStageA"):SCRIPT.index("function renderKongtongFinal")]
        self.assertIn("kongtongUnknownStageAConfirm.hidden = confirmed", source)
        final_source = SCRIPT[SCRIPT.index("function renderKongtongFinal"):SCRIPT.index("function formatCleaningTimestamp")]
        self.assertIn("kongtongUnknownFinalConfirm.hidden = confirmed", final_source)
        self.assertIn("该结果已可供月报生成读取。", final_source)

    def test_status_is_restored_from_artifacts_on_reload(self) -> None:
        self.assertIn("/api/v1/monthly-unknown-issue/${encodeURIComponent(workspaceState.customerId)}/${encodeURIComponent(periodKey)}", SCRIPT)
        source = SCRIPT[SCRIPT.index("function applyKongtongUnknownStatus"):SCRIPT.index("function resetKongtongUnknownResults")]
        self.assertIn("payload.stage_a_status", source)
        self.assertIn("payload.final_status", source)

    def test_downloads_use_stage_a_and_final_artifacts(self) -> None:
        self.assertIn("景区未知问题知识库匹配审核.xlsx", SCRIPT)
        self.assertIn("崆峒胜境_知识库未覆盖问题_", SCRIPT)
        self.assertIn("stageA.download_url", SCRIPT)
        self.assertIn("download_name", SCRIPT)
        self.assertIn("final.download_url", SCRIPT)

    def test_business_errors_surface_step_context(self) -> None:
        for message in (
            "请先选择报告月份。",
            "请先选择未知问题Excel与景区知识库Excel。",
            "仅支持 XLS / XLSX Excel 文件。",
        ):
            self.assertIn(message, SCRIPT)
        self.assertIn('id="kongtong-unknown-error"', PAGE)

    def test_no_real_ai_endpoint_is_called_from_frontend(self) -> None:
        self.assertNotIn("litellm", SCRIPT.lower())
        self.assertNotIn("api.openai.com", SCRIPT)

    def test_monthly_report_still_requires_all_three_confirmed_modules(self) -> None:
        source = SCRIPT[SCRIPT.index("function renderMonthlyReportReadiness"):SCRIPT.index("async function readMonthlyDataCleaningStatus")]
        self.assertIn('if (moduleState.status !== "confirmed") allConfirmed = false', source)
        self.assertIn("monthlyReportGenerateButton.disabled = !readyToGenerate", source)
        self.assertIn("monthlyReportState.template?.validated", source)
        self.assertIn("monthlyReportBlockingHint", source)

    def test_excel_import_channel_is_wired_and_never_calls_ai(self) -> None:
        self.assertIn('id="kongtong-unknown-final-file"', PAGE)
        self.assertIn('id="kongtong-unknown-final-import-button"', PAGE)
        self.assertIn('id="kongtong-unknown-final-template-download"', PAGE)
        self.assertIn('fetch("/api/v1/monthly-unknown-issue/final/excel/import", {', SCRIPT)
        self.assertIn("/api/v1/monthly-unknown-issue/final/excel/template", SCRIPT)
        source = SCRIPT[SCRIPT.index("async function importKongtongFinalExcel"):SCRIPT.index("function reportCycleOptionLabel")]
        self.assertNotIn("stage-b/run", source)
        self.assertNotIn("stage-a/analyze", source)

    def test_imported_final_result_is_labelled_by_source(self) -> None:
        self.assertIn('payload.source === "excel_import" ? "Excel导入" : "AI分析"', SCRIPT)

    def test_stage_b_rerun_is_blocked_while_a_run_is_in_flight(self) -> None:
        source = SCRIPT[SCRIPT.index("async function runKongtongStageB"):SCRIPT.index("async function confirmKongtongFinal")]
        self.assertIn("kongtongUnknownState.isConfirming = true", source)
        self.assertIn("kongtongUnknownState.isConfirming = false", source)
        self.assertIn('showKongtongUnknownError("该月份最终未覆盖问题已确认；禁止无提示覆盖。")', source)

    def test_error_banner_is_cleared_after_successful_stage_a(self) -> None:
        source = SCRIPT[SCRIPT.index("async function runKongtongStageAAnalysis"):SCRIPT.index("async function confirmKongtongStageA")]
        success = source[: source.index("} catch (error) {")]
        # Only the post-response success block matters: the pre-request hide cannot
        # clear a banner that a previous failure left behind.
        applied = success[success.index("kongtongUnknownState.stageA = payload;"):]
        self.assertIn("hideKongtongUnknownError();", applied)
        self.assertLess(applied.index("hideKongtongUnknownError();"), applied.index('showToast("Stage A分析完成'))
        self.assertIn("showKongtongUnknownError(message);", source[source.index("} catch (error) {"):])

    def test_error_banner_is_cleared_after_successful_status_refresh(self) -> None:
        source = SCRIPT[SCRIPT.index("async function loadKongtongUnknownStatus"):SCRIPT.index("function applyKongtongUnknownStatus")]
        success = source[: source.index("} catch (error) {")]
        self.assertIn("applyKongtongUnknownStatus(payload);", success)
        self.assertIn("hideKongtongUnknownError();", success)
        self.assertLess(success.index("applyKongtongUnknownStatus(payload);"), success.index("hideKongtongUnknownError();"))
        self.assertIn("showKongtongUnknownError(message);", source[source.index("} catch (error) {"):])

    def test_monthly_styles_exist(self) -> None:
        for selector in (
            ".unknown-context-card",
            ".unknown-stage-banner",
            ".unknown-banner-actions",
            ".unknown-stage-metrics",
            ".unknown-coverage-badge",
            ".unknown-status-chip",
        ):
            self.assertIn(selector, STYLES)


if __name__ == "__main__":
    unittest.main()
