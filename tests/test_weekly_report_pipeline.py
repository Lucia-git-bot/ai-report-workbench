from __future__ import annotations

import copy
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook

from app.services.ai_read_data_builder import CALL_DETAIL_HEADERS, WorkbookValidationError
from app.services.report_data_builder import write_report_data
from app.services.report_html_generator import DEFAULT_TEMPLATE_PATH, generate_report_html
from app.services.weekly_report_pipeline import (
    AIReadDataGenerationError,
    RawDataPreprocessingError,
    generate_weekly_report_from_raw,
)


CURRENT_ROOT = Path(r"D:\B月报&周报\同仁医院\2026.08.24-08.30")
CALL_DETAIL_FILE = CURRENT_ROOT / "通话详单20260831110756_1.xlsx"
SERVICE_AI_FILE = CURRENT_ROOT / "20260831110959260同仁医院.xlsx"
AI_STATISTICS_FILE = CURRENT_ROOT / "export-knowledge (50).xlsx"
PREVIOUS_AI_READ_FILE = Path(
    r"D:\B月报&周报\同仁医院\2026.08.17-08.23\html\AI读取数据表（08.17-08.23）.xlsx"
)
MANUAL_AI_READ_FILE = CURRENT_ROOT / "html" / "AI读取数据表（08.24-08.30）.xlsx"
HOT_INTENT_FILE = CURRENT_ROOT / "html" / "同仁医院本期热门意图--新 (4).xlsx"
KNOWLEDGE_BASE_FILE = CURRENT_ROOT / "html" / "同仁医院AI知识库全集.xlsx"
HISTORICAL_FILES_AVAILABLE = all(
    path.is_file()
    for path in (
        CALL_DETAIL_FILE,
        SERVICE_AI_FILE,
        AI_STATISTICS_FILE,
        PREVIOUS_AI_READ_FILE,
        MANUAL_AI_READ_FILE,
        HOT_INTENT_FILE,
        KNOWLEDGE_BASE_FILE,
    )
)


def _remove_source_metadata(report_data: dict) -> dict:
    normalized = copy.deepcopy(report_data)
    normalized["basicInfo"].pop("sourceFiles", None)
    return normalized


def _remove_html_source_metadata(view_data: dict) -> dict:
    normalized = copy.deepcopy(view_data)
    normalized["baseline"].pop("dataSources", None)
    return normalized


def _create_dummy_xlsx(path: Path) -> None:
    workbook = Workbook()
    workbook.active.title = "Sheet1"
    workbook.save(path)
    workbook.close()


def _create_call_workbook(path: Path, dates: list[date], *, omit_call_time: bool = False) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "通话详单"
    headers = [name for name in CALL_DETAIL_HEADERS if not (omit_call_time and name == "呼叫时间")]
    sheet.append(headers)
    for index, current_date in enumerate(dates, start=1):
        values = {name: "--" for name in headers}
        values["电话标识"] = f"test-{index}"
        if "呼叫时间" in values:
            values["呼叫时间"] = f"{current_date.isoformat()} 12:00:00"
        values["客户等待接通时长"] = "0s"
        sheet.append([values[name] for name in headers])
    workbook.save(path)
    workbook.close()


class WeeklyReportPipelineValidationTests(unittest.TestCase):
    def test_missing_raw_file_identifies_preprocessing_stage(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            missing = root / "missing-call.xlsx"
            with self.assertRaisesRegex(
                RawDataPreprocessingError,
                r"原始数据预处理失败：缺少本期通话详单",
            ):
                generate_weekly_report_from_raw(
                    missing,
                    missing,
                    missing,
                    missing,
                    missing,
                    missing,
                    root / "output.html",
                )

    def test_missing_source_field_identifies_preprocessing_stage(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            call = root / "call.xlsx"
            _create_call_workbook(call, [date(2026, 8, 24)], omit_call_time=True)
            other_files = [root / f"input-{index}.xlsx" for index in range(5)]
            for path in other_files:
                _create_dummy_xlsx(path)
            with self.assertRaisesRegex(
                RawDataPreprocessingError,
                r"原始数据预处理失败：.*必要表头",
            ):
                generate_weekly_report_from_raw(
                    call,
                    other_files[0],
                    other_files[1],
                    other_files[2],
                    other_files[3],
                    other_files[4],
                    root / "output.html",
                )

    def test_monthly_update_validation_identifies_ai_read_generation_stage(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            files = [root / f"input-{index}.xlsx" for index in range(6)]
            for path in files:
                _create_dummy_xlsx(path)
            with patch(
                "app.services.weekly_report_pipeline.build_ai_read_data",
                side_effect=WorkbookValidationError("月度AI解决率月份必须使用YYYY-MM格式。"),
            ) as build_mock:
                with self.assertRaisesRegex(
                    AIReadDataGenerationError,
                    r"AI读取数据生成失败：月度AI解决率月份必须使用YYYY-MM格式",
                ):
                    generate_weekly_report_from_raw(
                        *files,
                        root / "output.html",
                        monthly_ai_month="2026/08",
                        monthly_ai_resolution_rate="75.3%",
                    )
            self.assertEqual(build_mock.call_args.kwargs["monthly_ai_month"], "2026/08")
            self.assertEqual(
                build_mock.call_args.kwargs["monthly_ai_resolution_rate"], "75.3%"
            )


@unittest.skipUnless(HISTORICAL_FILES_AVAILABLE, "08.24-08.30历史周报文件不可用")
class HistoricalWeeklyReportPipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temp = tempfile.TemporaryDirectory()
        root = Path(cls.temp.name)
        cls.old_report_data_path = root / "old-report-data.json"
        cls.old_html_path = root / "old-report.html"
        cls.old_build = write_report_data(
            call_ai_excel=MANUAL_AI_READ_FILE,
            hot_intent_excel=HOT_INTENT_FILE,
            knowledge_base_excel=KNOWLEDGE_BASE_FILE,
            output_path=cls.old_report_data_path,
            new_questions=None,
        )
        cls.old_html = generate_report_html(
            report_data_path=cls.old_report_data_path,
            template_path=DEFAULT_TEMPLATE_PATH,
            output_path=cls.old_html_path,
        )

        cls.new_html_path = root / "new-report.html"
        cls.intermediate_directory = root / "intermediates"
        cls.new_result = generate_weekly_report_from_raw(
            call_detail_excel=CALL_DETAIL_FILE,
            service_ai_excel=SERVICE_AI_FILE,
            ai_statistics_excel=AI_STATISTICS_FILE,
            previous_ai_read_excel=PREVIOUS_AI_READ_FILE,
            hot_intent_excel=HOT_INTENT_FILE,
            knowledge_base_excel=KNOWLEDGE_BASE_FILE,
            output_html=cls.new_html_path,
            intermediate_directory=cls.intermediate_directory,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temp.cleanup()

    def test_four_raw_inputs_generate_html_and_preserved_intermediates(self) -> None:
        self.assertTrue(self.new_result.output_path.is_file())
        self.assertEqual(self.new_result.output_path, self.new_html_path.resolve())
        self.assertIsNotNone(self.new_result.intermediate_files)
        self.assertTrue(
            all(path.is_file() for path in self.new_result.intermediate_files.values())
        )
        self.assertIn("调用方负责清理", self.new_result.intermediate_lifecycle)

    def test_old_and_new_report_data_business_fields_are_identical(self) -> None:
        self.assertEqual(
            _remove_source_metadata(self.old_build.data),
            _remove_source_metadata(dict(self.new_result.report_data)),
        )

    def test_old_and_new_html_business_data_are_identical(self) -> None:
        self.assertEqual(
            _remove_html_source_metadata(self.old_html.template_view_data),
            _remove_html_source_metadata(dict(self.new_result.html_view_data)),
        )

    def test_period_client_calls_ai_comparison_and_monthly_are_identical(self) -> None:
        old = self.old_build.data
        new = self.new_result.report_data
        self.assertEqual(old["basicInfo"]["reportPeriod"], new["basicInfo"]["reportPeriod"])
        self.assertEqual(old["basicInfo"]["clientName"], new["basicInfo"]["clientName"])
        self.assertEqual(old["callOverview"], new["callOverview"])
        self.assertEqual(old["answerWithin20Seconds"], new["answerWithin20Seconds"])
        self.assertEqual(old["aiAutoResolution"], new["aiAutoResolution"])
        self.assertEqual(
            new["aiAutoResolution"]["monthlyTrend"],
            old["aiAutoResolution"]["monthlyTrend"],
        )


if __name__ == "__main__":
    unittest.main()
