from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from openpyxl import Workbook, load_workbook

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


def _create_previous(path: Path, start: date) -> None:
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
    monthly.append([45748, 0.567])
    detail = workbook.create_sheet("通话详单")
    detail.append(CALL_DETAIL_HEADERS)
    detail.append(
        _call_row("history-1", date(start.year, start.month, 1), call_type="呼入", called="x", source="--")
    )
    detail.append(
        _call_row("history-2", date(start.year, start.month, 2), call_type="呼入", called="x", source="--")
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

    def test_cross_month_period_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            files = self._fixtures(folder, start=date(2026, 8, 29))
            with self.assertRaisesRegex(
                WorkbookValidationError, "当前版本尚未配置跨月通话明细滚动规则"
            ):
                build_ai_read_data(
                    files["call"],
                    files["platform"],
                    files["ai"],
                    files["previous"],
                    folder / "output.xlsx",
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
