from __future__ import annotations

import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
INDEX_HTML = PROJECT_ROOT / "app" / "static" / "index.html"
APP_JS = PROJECT_ROOT / "app" / "static" / "app.js"
STYLES = PROJECT_ROOT / "app" / "static" / "styles.css"


class KongtongDataCleaningFrontendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.page = INDEX_HTML.read_text(encoding="utf-8")
        cls.script = APP_JS.read_text(encoding="utf-8")
        cls.styles = STYLES.read_text(encoding="utf-8")

    def test_kongtong_mode_has_month_and_four_source_uploads(self) -> None:
        self.assertIn('id="kongtong-clean-period-key"', self.page)
        for marker in (
            'data-kongtong-clean-dropzone="inbound"',
            'data-kongtong-clean-dropzone="outbound"',
            'data-kongtong-clean-dropzone="ai"',
            'data-kongtong-clean-dropzone="im"',
        ):
            self.assertIn(marker, self.page)
        self.assertEqual(self.page.count("data-kongtong-clean-dropzone="), 4)

    def test_im_upload_explicitly_requires_source_data_without_pivot(self) -> None:
        self.assertIn("上传IM会话源数据，无需制作透视表", self.page)
        self.assertIn("无需制作“每日统计”和“月度汇总”透视表", self.page)

    def test_tongren_inputs_and_monthly_inputs_are_mode_isolated(self) -> None:
        self.assertIn("data-cleaning-weekly-only", self.page)
        self.assertIn("data-cleaning-monthly-only", self.page)
        self.assertIn('id="clean-monthly-ai-rate"', self.page)
        self.assertIn('element.classList.toggle("cleaning-mode-hidden", monthly)', self.script)
        self.assertIn("element.hidden = !monthly", self.script)

    def test_kongtong_submission_uses_four_files_and_month_context(self) -> None:
        for statement in (
            'formData.append("customer_id", workspaceState.customerId)',
            'formData.append("report_type", workspaceState.reportType)',
            'formData.append("period_key", kongtongCleaningState.periodKey)',
            'formData.append("inbound_file", kongtongCleaningState.inbound)',
            'formData.append("outbound_file", kongtongCleaningState.outbound)',
            'formData.append("ai_file", kongtongCleaningState.ai)',
            'formData.append("im_file", kongtongCleaningState.im)',
        ):
            self.assertIn(statement, self.script)
        self.assertIn('"/api/v1/monthly-data-cleaning/clean"', self.script)
        self.assertIn("fetch(endpoint", self.script)

    def test_review_has_four_monthly_metric_sections(self) -> None:
        for heading in ("呼入数据", "呼出数据", "AI智能客服", "IM服务"):
            self.assertIn(f"<h4>{heading}</h4>", self.page)
        for target in (
            "kongtong-clean-inbound-metrics",
            "kongtong-clean-outbound-metrics",
            "kongtong-clean-ai-metrics",
            "kongtong-clean-im-metrics",
        ):
            self.assertIn(f'id="{target}"', self.page)

    def test_review_has_required_daily_tables(self) -> None:
        for target in (
            "kongtong-clean-inbound-daily",
            "kongtong-clean-outbound-daily",
            "kongtong-clean-ai-daily",
            "kongtong-clean-im-daily",
        ):
            self.assertIn(f'id="{target}"', self.page)
        self.assertIn("30秒内接通占比", self.page)
        self.assertIn("会话自动解决率", self.page)

    def test_percentage_display_uses_one_decimal_without_mutating_payload(self) -> None:
        formatter_start = self.script.index("function formatCleanPercent(value)")
        formatter_end = self.script.index("function formatCleaningMonth", formatter_start)
        formatter = self.script[formatter_start:formatter_end]
        self.assertIn("Number(value) * 100", formatter)
        self.assertIn("toFixed(1)", formatter)
        self.assertNotIn("= value", formatter)

    def test_im_missing_source_day_is_rendered_as_notice_not_error(self) -> None:
        self.assertIn("源数据无记录，已按0补齐", self.script)
        self.assertIn('row.source_record_present === false', self.script)
        self.assertIn("tr.source-missing td", self.styles)

    def test_warnings_are_listed_without_blocking_confirmation(self) -> None:
        self.assertIn("数据已完成清洗，但有${warnings.length}项需要注意。", self.script)
        self.assertIn('id="kongtong-clean-warning-list"', self.page)
        confirm_section = self.script[
            self.script.index("async function confirmKongtongCleanData()"):
            self.script.index("function setCleanWorkflow", self.script.index("async function confirmKongtongCleanData()"))
        ]
        self.assertNotIn("warnings.length", confirm_section)

    def test_business_error_message_and_context_are_rendered(self) -> None:
        error_start = self.script.index("async function monthlyCleaningResponseError")
        error_end = self.script.index("async function loadKongtongCleaningResult", error_start)
        error_code = self.script[error_start:error_end]
        for marker in ("detail.message", "detail.source", "detail.date", "detail.field", "detail.row"):
            self.assertIn(marker, error_code)

    def test_draft_and_confirmed_are_reloaded_by_month(self) -> None:
        self.assertIn("async function loadKongtongCleaningResult()", self.script)
        self.assertIn("/api/v1/monthly-data-cleaning/${encodeURIComponent(workspaceState.customerId)}", self.script)
        self.assertIn('if (response.status === 404)', self.script)
        self.assertIn("尚未进行数据清洗，请上传4份源数据", self.script)

    def test_confirmation_uses_monthly_api_and_keeps_rendered_result(self) -> None:
        self.assertIn('fetch("/api/v1/monthly-data-cleaning/confirm"', self.script)
        self.assertIn("renderKongtongCleanReview(payload)", self.script)
        self.assertIn("数据清洗结果已确认保存。", self.script)

    def test_confirmed_state_is_read_only_and_offers_isolated_retest(self) -> None:
        self.assertIn('id="kongtong-clean-confirmed-readonly"', self.page)
        self.assertIn('id="kongtong-clean-retest-button"', self.page)
        self.assertIn("该月份已有正式数据，当前为只读状态", self.page)
        self.assertIn("enterKongtongPreviewMode", self.script)
        self.assertIn('"/api/v1/monthly-data-cleaning/preview"', self.script)
        self.assertIn("测试结果，不会覆盖正式数据", self.script)
        self.assertIn("element.disabled = busy || confirmedReadonly", self.script)
        self.assertIn("kongtongCleanConfirmButton.hidden = confirmed", self.script)

    def test_preview_can_return_to_unchanged_official_result(self) -> None:
        self.assertIn('id="kongtong-clean-exit-preview-button"', self.page)
        self.assertIn("officialPayload", self.script)
        self.assertIn("exitKongtongPreviewMode", self.script)
        self.assertIn("renderKongtongCleanReview(kongtongCleaningState.officialPayload)", self.script)

    def test_three_states_and_workflow_steps_are_explicit(self) -> None:
        for marker in ('data-clean-step="files"', 'data-clean-step="cleaning"',
                       'data-clean-step="review"', 'data-clean-step="confirmed"'):
            self.assertIn(marker, self.page)
        self.assertIn('confirmed ? "confirmed" : "review"', self.script)
        self.assertIn('setCleanWorkflow("cleaning")', self.script)

    def test_switching_back_to_tongren_keeps_existing_weekly_flow(self) -> None:
        self.assertIn('fetch("/api/v1/report-cycle/clean"', self.script)
        self.assertIn('fetch("/api/v1/report-cycle/confirm"', self.script)
        self.assertIn("if (isKongtongMonthlyCleaningMode()) return runKongtongDataCleaning()", self.script)
        self.assertIn("if (cleaningState.lastPayload) renderCleanReview(cleaningState.lastPayload)", self.script)

    def test_cleaning_result_can_be_exported_as_a_full_workbook(self) -> None:
        self.assertIn('id="kongtong-clean-export-button"', self.page)
        self.assertIn("async function exportKongtongCleaningResult()", self.script)
        self.assertIn("/api/v1/monthly-data-cleaning/export/", self.script)
        source = self.script[
            self.script.index("async function exportKongtongCleaningResult")
            : self.script.index("function setKongtongUnknownFinalFile")
        ]
        # The export must never re-run cleaning or call an AI endpoint.
        self.assertNotIn("/clean", source)
        self.assertNotIn("litellm", source.lower())
        self.assertIn("link.download", source)


if __name__ == "__main__":
    unittest.main()
