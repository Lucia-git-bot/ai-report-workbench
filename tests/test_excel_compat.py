from __future__ import annotations

import base64
import tempfile
import unittest
import zlib
from pathlib import Path

from openpyxl import Workbook

from app.services.excel_compat import (
    ExcelCompatibilityError,
    load_excel_workbook,
    require_supported_excel,
)
from app.services.hot_intent_processor import process_period


# A small real BIFF8 workbook generated once with xlwt. Keeping the compressed
# fixture inline means the application and test suite only need the XLS reader.
XLS_FIXTURE = (
    "eNrtWE1oE0EU/mY3aZKSv9a00AolFqxa60G8iNCuLdh6MVQpVkSoqY0iKUkJXiqo1Zqj"
    "IIhQxUuhFy9VL/6gB715ECp6EAQh1ZMIoqDgoc363tuJJppDA1q07LfMmzdv5tt5OzNv"
    "dnafLzQUZu+0LuIX9MBE0Q6grsymKAVKhSio3rZZLeV+SraL/woBP01knRcPQ898PIc8"
    "34swcNvzhCTwltIRTCCRzaTiq4g+8SGp2Idukgo3yBJGi3jVKPKYyHUib0nLRyJ3i+WS"
    "yG5qW1CHsWAlOnfqVXzIaJe6MPi+94TzWizb0YSnvIrPXVZOWy96cyeT4/9mRZsniDn"
    "QvA2kMqlccryAGE3gHL7aceBLKVIfx1376toVyP6t0u6rYr9ieIAp2EdlgecRxHuTawz"
    "18erMzBL6ZbvlkPRA7RrOHg8NfZokNZIsHtTqmaFtiQ3piRSpgRN7U9zIdBr0Qit9qO"
    "eNWwI9WhHoIQmAIMkxRERvkDCI0la+dPPzi32jg9aIWKZkc3deARvZa9g4zwwih6XGI"
    "5Ld7xTGVpEX5K7rRW8VGaPFS3nHYJNW+qelzUWp7aB+dgheWpvK9M2k5z/sv9+Wf2d"
    "tIX1+YPF0bP6VNYt2GqMx4vM1jS7Vpa5fYzywSrnS28UbkS2/bR1+I6p9t/V7LoJlG"
    "TPQeDCcEo+O+lEy9FgxW1VhK2Gbur0SNo/RWYNLzA5rtlGFbVSwnZnxarYh7GbNNquw"
    "zQq2WdG3KWx+gh6jEXe5I9owf6IeLly4cOHChQsXLtYwlBxlnYM7HxG9+tPAp//rLFM"
    "qur9J1iwOIEvXKfow3YMM5TlM1rR+muFVpXupFXJK/wsZw9R7DmmMih/pmtcvfdqp8u"
    "dZMTH650Ko1v6Ltfj5l/v/DrAb1v8="
)


def create_xlsx(path: Path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "问题"
    for row in (
        ("场景名称", "意图名称", "命中次数"),
        ("有效场景", "意图A", 3),
        ("有效场景", "意图B", 5),
        ("有效场景", "意图A", 2),
    ):
        sheet.append(row)
    workbook.save(path)
    workbook.close()


class ExcelCompatibilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.xlsx = self.root / "equivalent.xlsx"
        self.xls = self.root / "equivalent.xls"
        create_xlsx(self.xlsx)
        self.xls.write_bytes(zlib.decompress(base64.b64decode(XLS_FIXTURE)))

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_xlsx_still_loads_with_existing_workbook_interface(self) -> None:
        workbook = load_excel_workbook(self.xlsx)
        try:
            self.assertEqual(workbook.sheetnames, ["问题"])
            self.assertEqual(workbook["问题"]["B2"].value, "意图A")
        finally:
            workbook.close()

    def test_legacy_xls_loads_with_compatible_workbook_interface(self) -> None:
        workbook = load_excel_workbook(self.xls)
        try:
            self.assertEqual(workbook.sheetnames, ["问题"])
            self.assertEqual(workbook["问题"]["C3"].value, 5)
        finally:
            workbook.close()

    def test_equivalent_xls_and_xlsx_produce_identical_business_results(self) -> None:
        xlsx_result = process_period(self.xlsx, period_label="本期")
        xls_result = process_period(self.xls, period_label="本期")
        self.assertEqual(xls_result.total_hit_count, xlsx_result.total_hit_count)
        self.assertEqual(xls_result.intent_count, xlsx_result.intent_count)
        self.assertEqual(
            [(item.rank, item.intent_name, item.hit_count) for item in xls_result.intents],
            [(item.rank, item.intent_name, item.hit_count) for item in xlsx_result.intents],
        )

    def test_frontend_excel_inputs_accept_both_extensions(self) -> None:
        page = (Path(__file__).parents[1] / "app" / "static" / "index.html").read_text(
            encoding="utf-8"
        )
        excel_input_ids = (
            "clean-call-detail-file",
            "clean-service-ai-file",
            "clean-ai-statistics-file",
            "current-file",
            "previous-file",
            "unknown-issue-file",
            "unknown-knowledge-file",
            "report-call-detail-file",
            "report-service-ai-file",
            "report-ai-statistics-file",
            "report-previous-ai-read-file",
            "report-hot-intent-file",
            "report-knowledge-base-file",
        )
        for input_id in excel_input_ids:
            with self.subTest(input_id=input_id):
                self.assertIn(f'id="{input_id}" accept=".xlsx,.xls"', page)

    def test_non_excel_extension_is_rejected_with_clear_message(self) -> None:
        with self.assertRaisesRegex(ExcelCompatibilityError, "仅支持 XLS / XLSX"):
            require_supported_excel(self.root / "not-excel.csv")

    def test_corrupt_xls_is_rejected_with_clear_message(self) -> None:
        corrupt = self.root / "corrupt.xls"
        corrupt.write_bytes(b"not a valid legacy workbook")
        with self.assertRaisesRegex(ExcelCompatibilityError, "无法读取Excel文件"):
            load_excel_workbook(corrupt)


if __name__ == "__main__":
    unittest.main()
