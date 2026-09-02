from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.utils.datetime import from_excel, to_excel

from app.services.ai_read_data_builder import (
    AI_HEADERS,
    CALL_DETAIL_HEADERS,
    OUTPUT_SHEETS,
    WorkbookValidationError,
    build_ai_read_data,
)


HISTORICAL_CALL_DETAIL = Path(
    r"D:\B月报&周报\同仁医院\2026.08.24-08.30\通话详单20260831110756_1.xlsx"
)
HISTORICAL_PLATFORM = Path(
    r"D:\B月报&周报\同仁医院\2026.08.24-08.30\20260831110959260同仁医院.xlsx"
)
HISTORICAL_AI = Path(
    r"D:\B月报&周报\同仁医院\2026.08.24-08.30\export-knowledge (50).xlsx"
)
HISTORICAL_PREVIOUS = Path(
    r"D:\B月报&周报\同仁医院\2026.08.17-08.23\html\AI读取数据表（08.17-08.23）.xlsx"
)
HISTORICAL_REFERENCE = Path(
    r"D:\B月报&周报\同仁医院\2026.08.24-08.30\html\AI读取数据表（08.24-08.30）.xlsx"
)
HISTORICAL_AVAILABLE = all(
    path.is_file()
    for path in (
        HISTORICAL_CALL_DETAIL,
        HISTORICAL_PLATFORM,
        HISTORICAL_AI,
        HISTORICAL_PREVIOUS,
        HISTORICAL_REFERENCE,
    )
)


def _call_row(
    identifier: str,
    current_date: date,
    *,
    call_type: str,
    called: str,
    source: str,
    status: str = "接通",
    manual_status: str = "--",
    wait: str = "0s",
) -> list[object]:
    values = {name: "--" for name in CALL_DETAIL_HEADERS}
    values.update(
        {
            "电话标识": identifier,
            "通话类型": call_type,
            "主叫号码": "13800000000",
            "被叫号码": called,
            "呼叫时间": f"{current_date.isoformat()} 12:00:00",
            "客户等待接通时长": wait,
            "通话状态": status,
            "人工通话状态": manual_status,
            "通话时长": "00:01:00",
            "客户来源": source,
        }
    )
    return [values[name] for name in CALL_DETAIL_HEADERS]


def _create_call_detail(path: Path, start: date) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "通话详单"
    sheet.append(CALL_DETAIL_HEADERS)
    for offset in range(7):
        current = start + timedelta(days=offset)
        rows = (
            _call_row(
                f"{current}-transfer",
                current,
                call_type="呼入",
                called="80010005tr",
                source="AI",
                manual_status="接通",
                wait="10s",
            ),
            _call_row(
                f"{current}-400",
                current,
                call_type="呼入",
                called="80010003tr",
                source="进入AI",
            ),
            _call_row(f"{current}-hangup", current, call_type="呼入", called="80010005tr", source="--"),
            _call_row(
                f"{current}-office", current, call_type="呼入", called="80010005tr", source="直拨分机"
            ),
            _call_row(
                f"{current}-logistics", current, call_type="呼入", called="80010005tr", source="按0-总机"
            ),
            _call_row(f"{current}-out", current, call_type="呼出", called="13900000000", source="--"),
        )
        for row in rows:
            sheet.append(row)
    workbook.save(path)
    workbook.close()


def _create_ai_statistics(path: Path, start: date) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "统计详情"
    sheet.append(AI_HEADERS)
    for offset in range(7):
        row = [None] * len(AI_HEADERS)
        row[0] = (start + timedelta(days=offset)).isoformat()
        row[18] = 1
        row[20] = 1
        row[21] = "100%"
        sheet.append(row)
    workbook.save(path)
    workbook.close()


def _platform_headers() -> list[str]:
    headers = [f"字段{index}" for index in range(1, 78)]
    replacements = {
        0: "时间段",
        3: "酒店名称",
        13: "平均通话时长",
        19: "参评数",
        21: "好评数",
        22: "电话满意度",
    }
    for index, value in replacements.items():
        headers[index] = value
    return headers


def _platform_row(start: date, end: date, *, duration: int) -> list[object]:
    row = [None] * 77
    row[0] = f"{start:%Y%m%d}-{end:%Y%m%d}"
    row[3] = "测试医院"
    row[13] = str(duration)
    row[19] = "1"
    row[21] = "1"
    row[22] = "100%"
    return row


def _create_platform(path: Path, start: date) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "极联云+AI"
    sheet.append(_platform_headers())
    sheet.append(_platform_row(start, start + timedelta(days=6), duration=71))
    workbook.save(path)
    workbook.close()


def _create_previous(
    path: Path,
    start: date,
    *,
    history_dates: list[date] | None = None,
    monthly_entries: list[tuple[date, float]] | None = None,
) -> None:
    workbook = Workbook()
    summary = workbook.active
    summary.title = "数据汇总"
    summary["B11"] = 35
    rates = workbook.create_sheet("总话量及接通率")
    rates["D11"] = 0.9
    rates["L11"] = 0.8
    rates["C11"] = 14
    rates["D28"] = 0.5
    rates["J28"] = 0.6
    rates["C28"] = 7
    ai = workbook.create_sheet("AI全自动化率")
    previous_start = start - timedelta(days=7)
    previous_end = start - timedelta(days=1)
    ai["S15"] = f"{previous_start:%m.%d}-{previous_end:%m.%d}"
    ai["V15"] = 0.75
    platform = workbook.create_sheet("极联云+AI")
    headers = _platform_headers()
    for column, value in enumerate(headers, start=1):
        platform.cell(9, column, value)
    for column, value in enumerate(
        _platform_row(previous_start, previous_end, duration=69), start=1
    ):
        platform.cell(10, column, value)
    monthly = workbook.create_sheet("全自动解决率月度")
    monthly.append(["全自动解决率\n数据月环比变化", None])
    for month, rate in monthly_entries or [(date(2025, 4, 1), 0.567)]:
        monthly.append([to_excel(month), rate])
    detail = workbook.create_sheet("通话详单")
    detail.append(CALL_DETAIL_HEADERS)
    selected_history_dates = history_dates or [
        date(start.year, start.month, 1),
        date(start.year, start.month, 2),
    ]
    for index, history_date in enumerate(selected_history_dates, start=1):
        detail.append(
            _call_row(
                f"history-{index}",
                history_date,
                call_type="呼入",
                called="x",
                source="--",
            )
        )
    workbook.save(path)
    workbook.close()


class AIReadDataBuilderTests(unittest.TestCase):
    def _fixtures(self, folder: Path, *, start: date = date(2026, 8, 24)) -> dict[str, Path]:
        files = {
            "call": folder / "call.xlsx",
            "platform": folder / "platform.xlsx",
            "ai": folder / "ai.xlsx",
            "previous": folder / "previous.xlsx",
        }
        _create_call_detail(files["call"], start)
        _create_platform(files["platform"], start)
        _create_ai_statistics(files["ai"], start)
        _create_previous(files["previous"], start)
        return files

    def test_builds_six_sheet_value_only_workbook(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            files = self._fixtures(folder)
            result = build_ai_read_data(
                files["call"],
                files["platform"],
                files["ai"],
                files["previous"],
                folder / "output.xlsx",
            )
            workbook = load_workbook(result.output_path, data_only=False, read_only=True)
            try:
                self.assertEqual(tuple(workbook.sheetnames), OUTPUT_SHEETS)
                self.assertEqual(workbook["数据汇总"]["B11"].value, 35)
                self.assertEqual(workbook["总话量及接通率"]["C11"].value, 14)
                self.assertEqual(workbook["总话量及接通率"]["J28"].value, 1.0)
                self.assertEqual(workbook["AI全自动化率"]["T15"].value, 7)
                self.assertEqual(workbook["AI全自动化率"]["U15"].value, 7)
                self.assertEqual(
                    sum(1 for _ in workbook["通话详单"].iter_rows(values_only=True)),
                    45,
                )
                formula_cells = [
                    cell.coordinate
                    for sheet in workbook.worksheets
                    for row in sheet.iter_rows()
                    for cell in row
                    if cell.data_type == "f"
                ]
                self.assertEqual(formula_cells, [])
            finally:
                workbook.close()
            self.assertEqual(result.validation["status"], "passed")

    def test_reference_comparison_writes_validation_json(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            files = self._fixtures(folder)
            reference = folder / "reference.xlsx"
            build_ai_read_data(
                files["call"], files["platform"], files["ai"], files["previous"], reference
            )
            result = build_ai_read_data(
                files["call"],
                files["platform"],
                files["ai"],
                files["previous"],
                folder / "actual.xlsx",
                validation_output=folder / "validation.json",
                reference_excel=reference,
            )
            payload = json.loads(result.validation_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["status"], "passed")
            self.assertEqual(payload["summary"]["dailyMetricChecks"], 84)
            self.assertEqual(payload["mismatches"], [])

    @staticmethod
    def _detail_dates(path: Path) -> list[date]:
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            sheet = workbook["通话详单"]
            call_time_column = CALL_DETAIL_HEADERS.index("呼叫时间")
            result = []
            for row in sheet.iter_rows(min_row=2, values_only=True):
                value = row[call_time_column]
                result.append(value.date() if hasattr(value, "date") else date.fromisoformat(str(value)[:10]))
            return result
        finally:
            workbook.close()

    @staticmethod
    def _monthly_values(path: Path) -> list[tuple[object, object]]:
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            return list(workbook["全自动解决率月度"].iter_rows(max_col=2, values_only=True))
        finally:
            workbook.close()

    @staticmethod
    def _sixteen_months() -> list[tuple[date, float]]:
        result = []
        year, month = 2025, 4
        for index in range(16):
            result.append((date(year, month, 1), 0.50 + index / 100))
            month += 1
            if month == 13:
                year += 1
                month = 1
        return result

    def test_same_month_roll_keeps_existing_current_month_history(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            files = self._fixtures(folder)
            output = folder / "output.xlsx"
            build_ai_read_data(
                files["call"], files["platform"], files["ai"], files["previous"], output
            )
            dates = self._detail_dates(output)
            self.assertEqual(min(dates), date(2026, 8, 1))
            self.assertEqual(max(dates), date(2026, 8, 30))
            self.assertEqual(dates.count(date(2026, 8, 1)), 1)
            self.assertEqual(dates.count(date(2026, 8, 2)), 1)

    def test_cross_month_period_replaces_previous_month_history(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            files = self._fixtures(folder, start=date(2026, 8, 31))
            output = folder / "output.xlsx"
            result = build_ai_read_data(
                files["call"], files["platform"], files["ai"], files["previous"], output
            )
            dates = self._detail_dates(output)
            self.assertEqual(set(dates), {date(2026, 8, 31) + timedelta(days=i) for i in range(7)})
            self.assertNotIn(date(2026, 8, 1), dates)
            self.assertNotIn(date(2026, 8, 2), dates)
            self.assertEqual(result.metrics["historicalDetailCount"], 0)

    def test_next_new_month_period_drops_cross_month_old_date(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            first_root = root / "first"
            second_root = root / "second"
            first_root.mkdir()
            second_root.mkdir()
            first = self._fixtures(first_root, start=date(2026, 8, 31))
            first_output = first_root / "output.xlsx"
            build_ai_read_data(
                first["call"], first["platform"], first["ai"], first["previous"], first_output
            )
            second = self._fixtures(second_root, start=date(2026, 9, 7))
            second_output = second_root / "output.xlsx"
            result = build_ai_read_data(
                second["call"], second["platform"], second["ai"], first_output, second_output
            )
            dates = self._detail_dates(second_output)
            self.assertNotIn(date(2026, 8, 31), dates)
            self.assertEqual(min(dates), date(2026, 9, 1))
            self.assertEqual(max(dates), date(2026, 9, 13))
            self.assertEqual(result.metrics["historicalDetailCount"], 36)

    def test_cross_month_week_metrics_only_use_report_period(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            files = self._fixtures(folder, start=date(2026, 8, 31))
            result = build_ai_read_data(
                files["call"], files["platform"], files["ai"], files["previous"], folder / "output.xlsx"
            )
            self.assertEqual(result.report_period, (date(2026, 8, 31), date(2026, 9, 6)))
            self.assertEqual(result.metrics["totals"]["totalInbound"], 35)
            self.assertEqual(result.metrics["totals"]["aiSessions"], 7)
            self.assertEqual(result.metrics["totals"]["aiResolved"], 7)

    def test_no_monthly_update_preserves_history_exactly(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            files = self._fixtures(folder)
            output = folder / "output.xlsx"
            build_ai_read_data(
                files["call"], files["platform"], files["ai"], files["previous"], output
            )
            self.assertEqual(self._monthly_values(output), self._monthly_values(files["previous"]))

    def test_new_monthly_value_appends_and_drops_earliest(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            files = self._fixtures(folder)
            _create_previous(
                files["previous"], date(2026, 8, 24), monthly_entries=self._sixteen_months()
            )
            output = folder / "output.xlsx"
            build_ai_read_data(
                files["call"], files["platform"], files["ai"], files["previous"], output,
                monthly_ai_month="2026-08", monthly_ai_resolution_rate="75.30%",
            )
            rows = self._monthly_values(output)[1:]
            months = [from_excel(row[0]).strftime("%Y-%m") for row in rows]
            self.assertEqual(len(rows), 16)
            self.assertEqual(months[0], "2025-05")
            self.assertEqual(months[-1], "2026-08")
            self.assertAlmostEqual(rows[-1][1], 0.753)

    def test_existing_monthly_value_is_updated_without_window_change(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            files = self._fixtures(folder)
            months = self._sixteen_months()
            months[-1] = (date(2026, 8, 1), 0.753)
            _create_previous(files["previous"], date(2026, 8, 24), monthly_entries=months)
            output = folder / "output.xlsx"
            build_ai_read_data(
                files["call"], files["platform"], files["ai"], files["previous"], output,
                monthly_ai_month="2026-08", monthly_ai_resolution_rate=0.758,
            )
            rows = self._monthly_values(output)[1:]
            self.assertEqual(len(rows), 16)
            self.assertEqual(from_excel(rows[0][0]).strftime("%Y-%m"), "2025-04")
            self.assertEqual(from_excel(rows[-1][0]).strftime("%Y-%m"), "2026-08")
            self.assertAlmostEqual(rows[-1][1], 0.758)

    def test_invalid_monthly_month_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            files = self._fixtures(folder)
            with self.assertRaisesRegex(WorkbookValidationError, "必须使用YYYY-MM格式"):
                build_ai_read_data(
                    files["call"], files["platform"], files["ai"], files["previous"],
                    folder / "output.xlsx", monthly_ai_month="2026/08",
                    monthly_ai_resolution_rate="75.3%",
                )

    def test_invalid_monthly_rate_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            files = self._fixtures(folder)
            with self.assertRaisesRegex(WorkbookValidationError, "必须在0%到100%之间"):
                build_ai_read_data(
                    files["call"], files["platform"], files["ai"], files["previous"],
                    folder / "output.xlsx", monthly_ai_month="2026-08",
                    monthly_ai_resolution_rate="125%",
                )

    def test_duplicate_months_in_history_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            files = self._fixtures(folder)
            _create_previous(
                files["previous"], date(2026, 8, 24),
                monthly_entries=[(date(2026, 7, 1), 0.7), (date(2026, 7, 1), 0.71)],
            )
            with self.assertRaisesRegex(WorkbookValidationError, "存在重复月份：2026-07"):
                build_ai_read_data(
                    files["call"], files["platform"], files["ai"], files["previous"], folder / "output.xlsx"
                )

    def test_unsorted_months_in_history_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            files = self._fixtures(folder)
            _create_previous(
                files["previous"], date(2026, 8, 24),
                monthly_entries=[(date(2026, 8, 1), 0.7), (date(2026, 7, 1), 0.71)],
            )
            with self.assertRaisesRegex(WorkbookValidationError, "必须按时间升序排列"):
                build_ai_read_data(
                    files["call"], files["platform"], files["ai"], files["previous"], folder / "output.xlsx"
                )


@unittest.skipUnless(HISTORICAL_AVAILABLE, "08.24-08.30历史验收文件在当前环境中不可用")
class HistoricalAIReadDataBuilderTests(unittest.TestCase):
    def test_historical_reference_matches_all_business_checks(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            result = build_ai_read_data(
                HISTORICAL_CALL_DETAIL,
                HISTORICAL_PLATFORM,
                HISTORICAL_AI,
                HISTORICAL_PREVIOUS,
                folder / "AI读取数据表_自动生成.xlsx",
                validation_output=folder / "validation-results.json",
                reference_excel=HISTORICAL_REFERENCE,
            )
            self.assertEqual(result.metrics["totals"]["totalInbound"], 8260)
            self.assertEqual(result.metrics["totals"]["aiSessions"], 1902)
            self.assertEqual(result.metrics["totals"]["aiResolved"], 1431)
            self.assertEqual(result.metrics["historicalDetailCount"], 31296)
            self.assertEqual(result.metrics["currentDetailCount"], 9475)
            self.assertEqual(result.validation["summary"]["dailyMetricChecks"], 84)
            self.assertEqual(result.validation["mismatches"], [])


if __name__ == "__main__":
    unittest.main()
