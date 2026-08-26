from __future__ import annotations

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook, load_workbook

from app.services.hot_intent_processor import (
    OUTPUT_HEADERS,
    HotIntentProcessingError,
    WorkbookReadError,
    WorkbookValidationError,
    analyze_hot_intents,
    export_hot_intent_excel,
    process_period,
)


CURRENT_FILE = Path(r"D:\B月报&周报\同仁医院\2026.08.17-08.23\同仁医院本期热门意图.xlsx")
PREVIOUS_FILE = Path(r"D:\B月报&周报\同仁医院\2026.08.17-08.23\同仁医院上期热门意图.xlsx")
GROUND_TRUTH_FILE = Path(r"D:\B月报&周报\同仁医院\2026.08.17-08.23\html\同仁医院本期热门意图--新.xlsx")
HISTORICAL_FILES_AVAILABLE = all(path.exists() for path in (CURRENT_FILE, PREVIOUS_FILE, GROUND_TRUTH_FILE))


def create_workbook(path: Path, *, sheet_name: str = "问题", headers=None, rows=None) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = sheet_name
    sheet.append(headers or ["场景名称", "意图名称", "命中次数"])
    for row in rows or []:
        sheet.append(row)
    workbook.save(path)
    workbook.close()


@unittest.skipUnless(HISTORICAL_FILES_AVAILABLE, "历史测试文件在当前环境中不可用")
class HistoricalDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.analysis = analyze_hot_intents(
            CURRENT_FILE,
            PREVIOUS_FILE,
            "2026.8.17—2026.8.23",
        )

    def test_historical_totals_and_counts(self) -> None:
        self.assertEqual(self.analysis.current.total_hit_count, Decimal("886"))
        self.assertEqual(self.analysis.current.intent_count, 104)
        self.assertEqual(self.analysis.previous.total_hit_count, Decimal("886"))
        self.assertEqual(self.analysis.previous.intent_count, 99)

    def test_current_results_match_ground_truth_except_confirmed_bad_tail(self) -> None:
        workbook = load_workbook(GROUND_TRUTH_FILE, read_only=True, data_only=True)
        try:
            sheet = workbook["Top意图排行"]
            expected_rows = list(sheet.iter_rows(min_row=4, max_col=5, values_only=True))
        finally:
            workbook.close()

        self.assertEqual(len(expected_rows), len(self.analysis.current.intents))
        differences = []
        for expected, actual in zip(expected_rows, self.analysis.current.intents):
            comparable = {
                "rank": (actual.rank, expected[0]),
                "intent_name": (actual.intent_name, expected[1]),
                "hit_count": (actual.hit_count, Decimal(str(expected[2]))),
                "share": (actual.share, Decimal(str(expected[3]))),
            }
            for field, (program_value, expected_value) in comparable.items():
                if field == "share":
                    if abs(program_value - expected_value) > Decimal("1e-12"):
                        differences.append((actual.intent_name, field, program_value, expected_value))
                elif program_value != expected_value:
                    differences.append((actual.intent_name, field, program_value, expected_value))

            if actual.rank <= 20 and actual.rank_change != expected[4]:
                differences.append((actual.intent_name, "rank_change", actual.rank_change, expected[4]))

        self.assertEqual(differences, [])
        self.assertTrue(all(item.rank_change is None for item in self.analysis.current.intents[20:]))

    def test_top_twenty_rank_changes(self) -> None:
        expected = [
            "—", "—", "—", "—", "↑2", "↓1", "↑3", "↑1", "↓3", "↑14",
            "↑3", "↓1", "↓5", "↑4", "↑11", "↑1", "↑15", "↓5", "↓7", "↑2",
        ]
        self.assertEqual(
            [item.rank_change for item in self.analysis.current.intents[:20]],
            expected,
        )

    def test_previous_ranking_is_complete_stable_and_sequential(self) -> None:
        previous = self.analysis.previous.intents
        self.assertEqual([item.rank for item in previous], list(range(1, 100)))
        self.assertEqual(len({item.intent_name for item in previous}), 99)
        for prior, current in zip(previous, previous[1:]):
            self.assertGreaterEqual(prior.hit_count, current.hit_count)
            if prior.hit_count == current.hit_count:
                self.assertLess(prior.first_seen_order, current.first_seen_order)

    def test_exported_workbook_structure_and_format(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "同仁医院本期热门意图--新.xlsx"
            export_hot_intent_excel(self.analysis, output)
            workbook = load_workbook(output, data_only=False)
            try:
                self.assertEqual(workbook.sheetnames, ["Top意图排行"])
                sheet = workbook["Top意图排行"]
                self.assertEqual(sheet["A1"].value, "本周Top意图排行榜（2026.8.17—2026.8.23）")
                self.assertEqual(sheet["A2"].value, "清洗后总命中次数：886    有效意图数：104")
                self.assertEqual(tuple(cell.value for cell in sheet[3]), OUTPUT_HEADERS)
                self.assertEqual(str(sheet.merged_cells), "A1:E1 A2:E2")
                self.assertEqual(sheet.freeze_panes, "A4")
                self.assertEqual(sheet.auto_filter.ref, "A3:E107")
                self.assertEqual(sheet["D4"].number_format, "0.00%")
                self.assertIsInstance(sheet["D4"].value, float)
                self.assertEqual(sheet["E8"].font.color.rgb, "00FF0000")
                self.assertEqual(sheet["E9"].font.color.rgb, "0000B050")
                self.assertTrue(all(sheet.cell(row=row, column=5).value is None for row in range(24, 108)))
            finally:
                workbook.close()


class RuleAndValidationTests(unittest.TestCase):
    def test_duplicate_aggregation_and_first_seen_tie_break(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "duplicates.xlsx"
            create_workbook(
                path,
                rows=[
                    ["有效场景", "意图A", 3],
                    ["有效场景", "意图B", 5],
                    ["有效场景", "意图A", 2],
                    ["聊天互动", "意图C", 100],
                    ["有效场景", "转接人工", 100],
                    ["有效场景", "英文转人工", 100],
                    ["有效场景", "其他-对方电话忙音", 100],
                    ["有效场景", None, 100],
                    ["有效场景", "空命中", None],
                    ["有效场景", "零命中", 0],
                ],
            )
            result = process_period(path, period_label="测试")
            self.assertEqual(result.total_hit_count, Decimal("10"))
            self.assertEqual(
                [(item.rank, item.intent_name, item.hit_count) for item in result.intents],
                [(1, "意图A", Decimal("5")), (2, "意图B", Decimal("5"))],
            )

    def test_clear_validation_errors(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)

            missing_sheet = temp / "missing-sheet.xlsx"
            create_workbook(missing_sheet, sheet_name="其他")
            with self.assertRaisesRegex(WorkbookValidationError, "缺少工作表“问题”"):
                process_period(missing_sheet, period_label="测试")

            for missing_column, headers in (
                ("场景名称", ["意图名称", "命中次数"]),
                ("意图名称", ["场景名称", "命中次数"]),
                ("命中次数", ["场景名称", "意图名称"]),
            ):
                with self.subTest(missing_column=missing_column):
                    missing_field = temp / f"missing-{missing_column}.xlsx"
                    create_workbook(missing_field, headers=headers)
                    with self.assertRaisesRegex(WorkbookValidationError, f"缺少必需字段：{missing_column}"):
                        process_period(missing_field, period_label="测试")

            invalid_number = temp / "invalid-number.xlsx"
            create_workbook(invalid_number, rows=[["有效场景", "测试意图", "不是数字"]])
            with self.assertRaisesRegex(WorkbookValidationError, "第2行.*无法转换为有效数字"):
                process_period(invalid_number, period_label="测试")

            corrupt = temp / "corrupt.xlsx"
            corrupt.write_bytes(b"not an xlsx file")
            with self.assertRaisesRegex(WorkbookReadError, "无法读取Excel文件"):
                process_period(corrupt, period_label="测试")

    def test_empty_report_period_is_rejected(self) -> None:
        with self.assertRaisesRegex(WorkbookValidationError, "报告周期不能为空"):
            analyze_hot_intents("unused.xlsx", "unused.xlsx", "   ")


if __name__ == "__main__":
    unittest.main()
