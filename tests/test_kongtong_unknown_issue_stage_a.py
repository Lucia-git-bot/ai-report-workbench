from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook, load_workbook

from app.services.kongtong_unknown_issue_stage_a import (
    KNOWLEDGE_SHEET_NAME,
    KongtongUnknownIssueInputValidationError,
    prepare_kongtong_unknown_issue_stage_a,
)


REAL_UNKNOWN_FILE = Path(
    r"D:\B月报&周报\崆峒胜境\9月\export-unknown-issue (17).xlsx"
)
REAL_KNOWLEDGE_FILE = Path(r"D:\B月报&周报\崆峒胜境\崆峒胜境知识库全集.xlsx")
REAL_FILES_AVAILABLE = REAL_UNKNOWN_FILE.exists() and REAL_KNOWLEDGE_FILE.exists()


def _add_unknown_sheet(
    workbook: Workbook,
    title: str,
    rows: list[list[object]],
    headers: list[str] | None = None,
) -> None:
    sheet = workbook.create_sheet(title)
    sheet.append(headers or ["问题名称", "询问次数", "询问时间", "sessionid"])
    for row in rows:
        sheet.append(row)


def _write_unknown(
    path: Path,
    rows: list[list[object]],
    *,
    title: str = "未知问题",
    headers: list[str] | None = None,
) -> None:
    workbook = Workbook()
    workbook.remove(workbook.active)
    _add_unknown_sheet(workbook, title, rows, headers)
    workbook.save(path)
    workbook.close()


def _write_knowledge(
    path: Path,
    rows: list[list[object]],
    *,
    headers: list[str] | None = None,
) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = KNOWLEDGE_SHEET_NAME
    sheet.append(
        headers
        or ["序号", "意图名称(必填)", "分支名称（必填）", "问题示例", "回复答案"]
    )
    for row in rows:
        sheet.append(row)
    workbook.save(path)
    workbook.close()


def _base_files(root: Path) -> tuple[Path, Path]:
    unknown = root / "export-unknown-issue.xlsx"
    knowledge = root / "knowledge.xlsx"
    _write_unknown(
        unknown,
        [
            ["景区几点关门", 3, "2026-08-01 05:35", "s-1"],
            ["景区几点关门", 3, datetime(2026, 8, 2, 6, 30), "s-2"],
            ["几点闭园", 2, "2026/08/03 07:45:10", "s-3"],
        ],
    )
    _write_knowledge(
        knowledge,
        [
            [1, "开放时间", "景区开放时间", '["几点开门", "几点关门"]', "每日开放时间见公告。"],
            [2, None, "购票渠道", "门票在哪里购买", "可通过官方渠道购票。"],
            [3, "交通", "停车场位置", None, "停车场位于游客中心附近。"],
        ],
    )
    return unknown, knowledge


class KongtongUnknownIssueStageATests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.unknown, self.knowledge = _base_files(self.root)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def prepare(self) -> dict:
        return prepare_kongtong_unknown_issue_stage_a(
            self.unknown, self.knowledge, period_key="2026-08"
        )

    def test_builds_stage_a_schema_without_semantic_merging(self) -> None:
        result = self.prepare()

        self.assertEqual(result["schema_version"], "1.0.0")
        self.assertEqual(result["customer_id"], "kongtong")
        self.assertEqual(result["report_type"], "monthly")
        self.assertEqual(result["period_key"], "2026-08")
        self.assertEqual(result["validation"], {"status": "valid", "warnings": [], "errors": []})
        self.assertEqual([item["question_text"] for item in result["unknown_questions"]], ["景区几点关门", "几点闭园"])

    def test_exact_duplicates_use_maximum_frequency_and_keep_provenance(self) -> None:
        question = self.prepare()["unknown_questions"][0]

        self.assertEqual(question["effective_frequency"], 3)
        self.assertEqual(question["duplicate_row_count"], 2)
        self.assertEqual(question["session_ids"], ["s-1", "s-2"])
        self.assertEqual(question["source_excel_rows"], [2, 3])
        self.assertEqual(
            question["asked_times"],
            ["2026-08-01T05:35:00", "2026-08-02T06:30:00"],
        )
        statistics = self.prepare()["statistics"]
        self.assertEqual(statistics["source_frequency_total"], 8)
        self.assertEqual(statistics["effective_frequency_total"], 5)
        self.assertEqual(statistics["exact_duplicate_group_count"], 1)
        self.assertEqual(statistics["removed_duplicate_row_count"], 1)

    def test_unknown_sheet_priority_is_export_then_unknown_then_header_fallback(self) -> None:
        workbook = Workbook()
        workbook.remove(workbook.active)
        rows = [["fallback", 1, "2026-08-01 01:00", "f"]]
        _add_unknown_sheet(workbook, "字段回退", rows)
        _add_unknown_sheet(workbook, "未知问题", [["unknown", 1, "2026-08-01 01:00", "u"]])
        _add_unknown_sheet(
            workbook,
            "export-unknown-issue",
            [["export", 1, "2026-08-01 01:00", "e"]],
        )
        workbook.save(self.unknown)
        workbook.close()

        result = self.prepare()
        self.assertEqual(result["source_files"][0]["sheet_name"], "export-unknown-issue")
        self.assertEqual(result["unknown_questions"][0]["question_text"], "export")

        workbook = load_workbook(self.unknown)
        del workbook["export-unknown-issue"]
        del workbook["未知问题"]
        workbook.save(self.unknown)
        workbook.close()
        fallback = self.prepare()
        self.assertEqual(fallback["source_files"][0]["sheet_name"], "字段回退")

    def test_period_key_and_cross_month_rows_are_rejected(self) -> None:
        with self.assertRaisesRegex(KongtongUnknownIssueInputValidationError, "YYYY-MM"):
            prepare_kongtong_unknown_issue_stage_a(
                self.unknown, self.knowledge, period_key="2026-8"
            )

        _write_unknown(
            self.unknown,
            [["跨月问题", 1, "2026-09-01 00:00", "s"]],
        )
        with self.assertRaises(KongtongUnknownIssueInputValidationError) as caught:
            self.prepare()
        self.assertEqual(caught.exception.errors[0]["code"], "DATE_OUTSIDE_PERIOD")

    def test_empty_question_is_rejected(self) -> None:
        _write_unknown(self.unknown, [[None, 1, "2026-08-01 00:00", "s"]])
        with self.assertRaises(KongtongUnknownIssueInputValidationError) as caught:
            self.prepare()
        self.assertEqual(caught.exception.errors[0]["code"], "EMPTY_QUESTION")

    def test_invalid_inquiry_count_is_rejected(self) -> None:
        for value in (-1, 1.5, "abc", None):
            with self.subTest(value=value):
                _write_unknown(
                    self.unknown,
                    [["问题", value, "2026-08-01 00:00", "s"]],
                )
                with self.assertRaises(KongtongUnknownIssueInputValidationError) as caught:
                    self.prepare()
                self.assertEqual(
                    caught.exception.errors[0]["code"], "INVALID_NONNEGATIVE_INTEGER"
                )

    def test_unparseable_inquiry_time_is_rejected(self) -> None:
        _write_unknown(self.unknown, [["问题", 1, "不是时间", "s"]])
        with self.assertRaises(KongtongUnknownIssueInputValidationError) as caught:
            self.prepare()
        self.assertEqual(caught.exception.errors[0]["code"], "INVALID_INQUIRY_TIME")

    def test_knowledge_mapping_json_plain_text_empty_and_optional_category(self) -> None:
        result = self.prepare()
        items = result["knowledge_base"]

        self.assertEqual(items[0]["faq_question"], "景区开放时间")
        self.assertEqual(items[0]["knowledge_id"], 1)
        self.assertEqual(items[0]["source_knowledge_id"], 1)
        self.assertEqual(items[0]["faq_answer"], "每日开放时间见公告。")
        self.assertEqual(items[0]["category_reference"], "开放时间")
        self.assertEqual(items[0]["similar_questions"], ["几点开门", "几点关门"])
        self.assertIsNone(items[1]["category_reference"])
        self.assertEqual(items[1]["similar_questions"], ["门票在哪里购买"])
        self.assertEqual(items[2]["similar_questions"], [])

    def test_empty_faq_question_or_answer_is_rejected(self) -> None:
        for row, expected_code in (
            ([1, None, None, None, "答案"], "EMPTY_FAQ_QUESTION"),
            ([1, None, "问题", None, None], "EMPTY_FAQ_ANSWER"),
        ):
            with self.subTest(expected_code=expected_code):
                _write_knowledge(self.knowledge, [row])
                with self.assertRaises(KongtongUnknownIssueInputValidationError) as caught:
                    self.prepare()
                self.assertEqual(caught.exception.errors[0]["code"], expected_code)

    def test_damaged_similar_question_json_produces_warning_and_is_preserved(self) -> None:
        _write_knowledge(
            self.knowledge,
            [[1, None, "开放时间", '["几点开门"', "答案"]],
        )
        result = self.prepare()

        self.assertEqual(result["knowledge_base"][0]["similar_questions"], ['["几点开门"'])
        self.assertEqual(
            result["validation"]["warnings"][0]["code"],
            "DAMAGED_SIMILAR_QUESTIONS_JSON",
        )

    def test_source_metadata_contains_only_file_identity_and_sha256(self) -> None:
        result = self.prepare()

        self.assertEqual(
            [item["role"] for item in result["source_files"]],
            ["unknown_questions", "knowledge_base"],
        )
        self.assertEqual(
            result["source_files"][0]["sha256"],
            hashlib.sha256(self.unknown.read_bytes()).hexdigest(),
        )
        self.assertNotIn(str(self.root), str(result["source_files"]))

    @unittest.skipUnless(REAL_FILES_AVAILABLE, "崆峒真实8月样本在当前环境不可用")
    def test_real_august_sources_match_independently_calculated_baseline(self) -> None:
        result = prepare_kongtong_unknown_issue_stage_a(
            REAL_UNKNOWN_FILE, REAL_KNOWLEDGE_FILE, period_key="2026-08"
        )

        unknown_book = load_workbook(REAL_UNKNOWN_FILE, read_only=True, data_only=True)
        unknown_sheet = unknown_book["未知问题"]
        headers = [cell.value for cell in next(unknown_sheet.iter_rows(min_row=1, max_row=1))]
        question_index = headers.index("问题名称")
        count_index = headers.index("询问次数")
        groups: OrderedDict[str, dict[str, int]] = OrderedDict()
        raw_count = 0
        for values in unknown_sheet.iter_rows(min_row=2, values_only=True):
            raw_count += 1
            question = str(values[question_index]).strip()
            frequency = int(values[count_index])
            state = groups.setdefault(question, {"count": 0, "maximum": 0})
            state["count"] += 1
            state["maximum"] = max(state["maximum"], frequency)
        unknown_book.close()

        knowledge_book = load_workbook(REAL_KNOWLEDGE_FILE, read_only=True, data_only=True)
        knowledge_sheet = knowledge_book[KNOWLEDGE_SHEET_NAME]
        knowledge_headers = [
            cell.value for cell in next(knowledge_sheet.iter_rows(min_row=1, max_row=1))
        ]
        example_index = knowledge_headers.index("问题示例")
        independent_similar_count = 0
        independent_knowledge_count = 0
        for values in knowledge_sheet.iter_rows(min_row=2, values_only=True):
            independent_knowledge_count += 1
            value = values[example_index]
            if value is None or not str(value).strip():
                continue
            text = str(value).strip()
            try:
                decoded = json.loads(text)
            except json.JSONDecodeError:
                independent_similar_count += 1
            else:
                independent_similar_count += len(decoded) if isinstance(decoded, list) else 1
        knowledge_book.close()

        stats = result["statistics"]
        self.assertEqual(stats["source_row_count"], raw_count)
        self.assertEqual(stats["unique_exact_question_count"], len(groups))
        self.assertEqual(
            stats["exact_duplicate_group_count"],
            sum(1 for state in groups.values() if state["count"] > 1),
        )
        self.assertEqual(
            stats["removed_duplicate_row_count"], raw_count - len(groups)
        )
        self.assertEqual(
            stats["effective_frequency_total"],
            sum(state["maximum"] for state in groups.values()),
        )
        self.assertEqual(stats["knowledge_base_count"], independent_knowledge_count)
        self.assertEqual(stats["similar_question_count"], independent_similar_count)
        self.assertEqual(
            [item["knowledge_id"] for item in result["knowledge_base"]],
            list(range(1, independent_knowledge_count + 1)),
        )


if __name__ == "__main__":
    unittest.main()
