from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook, load_workbook

from scripts.generate_unknown_issue_report import (
    OUTPUT_HEADERS,
    SHEET_FINAL_CANDIDATES,
    SHEET_HIGH_FREQUENCY,
    SHEET_KNOWLEDGE_MATCH,
    SHEET_MANUAL_REVIEW,
    main,
)


def create_unknown(path: Path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "未知问题"
    sheet.append(["问题名称", "询问次数", "询问时间", "sessionid"])
    sheet.append(["问题A", 2, None, "a"])
    sheet.append(["待确认B", 1, None, "b"])
    sheet.append(["无效C", 1, None, "c"])
    workbook.save(path)
    workbook.close()


def create_knowledge(path: Path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "知识库"
    sheet.append(["意图名称", "回复答案"])
    sheet.append(["FAQ A", "答复A"])
    workbook.save(path)
    workbook.close()


class GenerateUnknownIssueReportTests(unittest.TestCase):
    def test_cli_replay_generates_four_formatted_sheets(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            unknown = temp / "unknown.xlsx"
            knowledge = temp / "knowledge.xlsx"
            replay = temp / "replay.json"
            output = temp / "result.xlsx"
            create_unknown(unknown)
            create_knowledge(knowledge)
            replay.write_text(
                json.dumps(
                    {
                        "groups": [
                            {
                                "question_contains_any": ["问题A"],
                                "disposition": "高频疑似新增问题",
                                "standard_question": "标准问题A？",
                                "category": "测试类别",
                                "reason": "具有复用价值"
                            },
                            {
                                "question_contains_any": ["待确认B"],
                                "disposition": "需人工确认",
                                "standard_question": "标准问题B？",
                                "category": "测试类别",
                                "reason": "术语不明确",
                                "manual_confirmation_point": "确认真实含义"
                            },
                            {
                                "remaining": True,
                                "disposition": "直接删除"
                            }
                        ],
                        "matches": {
                            "标准问题A？": [
                                {
                                    "knowledge_contains": "FAQ A",
                                    "intent_score": 30,
                                    "answer_score": 40,
                                    "condition_score": 20,
                                    "category_score": 10,
                                    "answer_summary": "完整回答",
                                    "reason": "完全覆盖"
                                }
                            ]
                        },
                        "new_faq_reviews": {}
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            exit_code = main(
                [
                    str(unknown),
                    str(knowledge),
                    "--ai-replay",
                    str(replay),
                    "--output",
                    str(output),
                ]
            )
            self.assertEqual(exit_code, 0)
            self.assertTrue(output.exists())

            workbook = load_workbook(output, data_only=False)
            try:
                self.assertEqual(
                    workbook.sheetnames,
                    [
                        SHEET_HIGH_FREQUENCY,
                        SHEET_KNOWLEDGE_MATCH,
                        SHEET_MANUAL_REVIEW,
                        SHEET_FINAL_CANDIDATES,
                    ],
                )
                for sheet in workbook.worksheets:
                    self.assertEqual(
                        tuple(cell.value for cell in sheet[1]), OUTPUT_HEADERS
                    )
                    self.assertEqual(sheet.freeze_panes, "A2")
                    self.assertEqual(sheet.auto_filter.ref, f"A1:J{sheet.max_row}")
                    self.assertFalse(sheet.sheet_view.showGridLines)

                high = workbook[SHEET_HIGH_FREQUENCY]
                self.assertEqual(high["A2"].value, "问题A")
                self.assertEqual(high["B2"].value, "标准问题A？")
                self.assertEqual(high["D2"].value, 2)
                self.assertEqual(high["F2"].value, "FAQ A")
                self.assertEqual(high["H2"].value, 1)
                self.assertEqual(high["H2"].number_format, "0%")

                manual = workbook[SHEET_MANUAL_REVIEW]
                self.assertEqual(manual["B2"].value, "标准问题B？")
                self.assertIn("确认真实含义", manual["I2"].value)
                self.assertEqual(manual["J2"].value, "人工确认")
                self.assertEqual(workbook[SHEET_FINAL_CANDIDATES].max_row, 1)
            finally:
                workbook.close()


if __name__ == "__main__":
    unittest.main()
