from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook

from app.services.report_data_builder import (
    DataConsistencyError,
    ReportSchemaValidationError,
    build_report_data_with_checks,
    normalize_new_questions,
    parse_hot_intent_workbook,
    parse_knowledge_base_workbook,
    validate_report_data,
    write_report_data,
)


MAIN_DATA_FILE = Path(
    r"D:\B月报&周报\同仁医院\2026.08.17-08.23\html\AI读取数据表（08.17-08.23）.xlsx"
)
HOT_INTENT_FILE = Path(
    r"D:\B月报&周报\同仁医院\2026.08.17-08.23\html\同仁医院本期热门意图--新.xlsx"
)
KNOWLEDGE_BASE_FILE = Path(
    r"D:\B月报&周报\同仁医院\2026.08.17-08.23\html\同仁医院AI知识库全集.xlsx"
)
HISTORICAL_FILES_AVAILABLE = all(
    path.is_file() for path in (MAIN_DATA_FILE, HOT_INTENT_FILE, KNOWLEDGE_BASE_FILE)
)


def _create_hot_intent_workbook(
    path: Path, *, count: int = 20, summary_total: int | None = None, bad_tail: bool = False
) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Top意图排行"
    total = count
    sheet.append(["标题"])
    sheet.append(
        [f"清洗后总命中次数：{summary_total if summary_total is not None else total}    有效意图数：{count}"]
    )
    sheet.append(["本周排名", "意图名称", "命中次数", "占比", "排名变化"])
    for rank in range(1, count + 1):
        rank_change = "40" if bad_tail and rank == 21 else ("—" if rank <= 20 else None)
        sheet.append([rank, f"意图{rank}", 1, 1 / count, rank_change])
    workbook.save(path)
    workbook.close()


@unittest.skipUnless(HISTORICAL_FILES_AVAILABLE, "历史周报测试文件在当前环境中不可用")
class HistoricalReportDataBuilderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.result = build_report_data_with_checks(
            MAIN_DATA_FILE,
            HOT_INTENT_FILE,
            KNOWLEDGE_BASE_FILE,
            new_questions=None,
        )
        cls.data = cls.result.data

    def test_historical_period_and_call_totals(self) -> None:
        period = self.data["basicInfo"]["reportPeriod"]
        self.assertEqual(period["startDate"], "2026-08-17")
        self.assertEqual(period["endDate"], "2026-08-23")
        summary = self.data["callOverview"]["summary"]
        self.assertEqual(summary["totalInboundCalls"], 8407)
        self.assertEqual(summary["switchboardExternalInboundCalls"], 6546)
        self.assertEqual(summary["inbound400Calls"], 1861)
        self.assertEqual(summary["serviceCenterInboundCalls"], 4270)
        self.assertEqual(summary["manualInboundCalls"], 2703)
        self.assertEqual(summary["outboundCalls"], 374)

    def test_historical_rates_are_recalculated(self) -> None:
        within20 = self.data["answerWithin20Seconds"]
        self.assertEqual(within20["within20SecondsCalls"], 1607)
        self.assertEqual(within20["denominatorManualCalls"], 2703)
        self.assertAlmostEqual(within20["currentRate"], 1607 / 2703, places=12)
        ai = self.data["aiAutoResolution"]
        self.assertEqual(ai["aiSessions"], 2076)
        self.assertEqual(ai["fullyResolvedSessions"], 1567)
        self.assertAlmostEqual(ai["currentRate"], 1567 / 2076, places=12)

    def test_historical_intent_reconciliation(self) -> None:
        intents = self.data["hotIntents"]
        self.assertEqual(intents["totalHitCount"], 886)
        self.assertEqual(intents["totalValidIntentCount"], 104)
        self.assertEqual(len(intents["top20"]), 20)
        self.assertEqual(intents["top20"][0]["intentName"], "服务-预约挂号")
        self.assertEqual(sum(item["hitCount"] for item in intents["top20"]), 693)
        self.assertEqual(intents["longTail"]["intentCount"], 84)
        self.assertEqual(intents["longTail"]["hitCount"], 193)
        self.assertEqual(len(intents["longTail"]["items"]), 84)
        self.assertEqual(intents["longTail"]["items"][0]["rank"], 21)
        self.assertEqual(intents["longTail"]["items"][-1]["rank"], 104)

    def test_historical_knowledge_base_reads_merged_answers_by_raw_row(self) -> None:
        knowledge = self.data["knowledgeBase"]
        self.assertEqual(knowledge["totalEntries"], 482)
        self.assertEqual(knowledge["newEntryCount"], 0)
        self.assertEqual(knowledge["adjustedEntryCount"], 0)
        self.assertIsNotNone(knowledge["items"][46]["originalAnswer"])
        for item in knowledge["items"][47:54]:
            self.assertIsNone(item["originalAnswer"])
        self.assertIsNone(knowledge["items"][405]["sequenceNumber"])

    def test_empty_new_questions_and_all_required_checks(self) -> None:
        self.assertEqual(self.data["newQuestions"], [])
        check_codes = {check.code for check in self.result.checks}
        self.assertTrue(
            {
                "date-range-aligned",
                "within-20s-recalculated",
                "ai-resolution-recalculated",
                "hot-intent-top20",
                "hot-intent-total-reconciled",
                "knowledge-base-count",
                "html-not-used",
                "schema-valid",
            }.issubset(check_codes)
        )

    def test_write_report_data_outputs_valid_json(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "report-data.json"
            result = write_report_data(
                MAIN_DATA_FILE,
                HOT_INTENT_FILE,
                KNOWLEDGE_BASE_FILE,
                output,
                ["第一条新增问题", "第二条新增问题"],
            )
            loaded = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(loaded, result.data)
            self.assertEqual(loaded["newQuestions"], ["第一条新增问题", "第二条新增问题"])
            validate_report_data(loaded)


class ReportDataValidationUnitTests(unittest.TestCase):
    def test_new_questions_are_external_and_empty_lines_are_removed(self) -> None:
        self.assertEqual(normalize_new_questions(None), [])
        self.assertEqual(
            normalize_new_questions("问题一\n\n  问题二  \n"),
            ["问题一", "问题二"],
        )

    def test_schema_validation_rejects_unknown_fields(self) -> None:
        sample = json.loads(
            (Path(__file__).resolve().parents[1] / "docs" / "report-data.json").read_text(
                encoding="utf-8"
            )
        )
        invalid = copy.deepcopy(sample)
        invalid["unexpectedField"] = True
        with self.assertRaisesRegex(ReportSchemaValidationError, "未定义字段"):
            validate_report_data(invalid)

    def test_hot_intent_total_conflict_stops_generation(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "hot.xlsx"
            _create_hot_intent_workbook(path, summary_total=21)
            with self.assertRaisesRegex(DataConsistencyError, "命中次数合计不一致"):
                parse_hot_intent_workbook(path)

    def test_tail_rank_change_is_not_recalculated_or_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "hot-tail.xlsx"
            _create_hot_intent_workbook(path, count=21, bad_tail=True)
            with self.assertRaisesRegex(DataConsistencyError, "排名变化必须为空"):
                parse_hot_intent_workbook(path)

    def test_knowledge_status_and_remark_flags(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "knowledge.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "知识库"
            sheet.append(["序号", "意图名称", "回复答案", "状态", "备注"])
            sheet.append([1, "问题A", "答案A", "本期新增", None])
            sheet.append([2, "问题B", "答案B", None, "需要调整措辞"])
            sheet.append([3, "问题C", "答案C", None, None])
            workbook.save(path)
            workbook.close()

            result = parse_knowledge_base_workbook(path)
            self.assertEqual(result["totalEntries"], 3)
            self.assertEqual(result["newEntryCount"], 1)
            self.assertEqual(result["adjustedEntryCount"], 1)
            self.assertTrue(result["items"][0]["isNew"])
            self.assertTrue(result["items"][1]["isAdjusted"])
            self.assertFalse(result["items"][2]["isNew"])

    def test_knowledge_change_marker_recognizes_semantics_without_dates(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "knowledge-change-marker.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "知识库"
            sheet.append(["序号", "意图名称", "回复答案", "变更标记"])
            markers = [
                "9.9新增",
                "本周新增",
                "新增FAQ",
                "9.9调整",
                "答案调整",
                "本周新增、答案调整",
                None,
            ]
            for index, marker in enumerate(markers, start=1):
                sheet.append([index, f"问题{index}", f"答案{index}", marker])
            workbook.save(path)
            workbook.close()

            result = parse_knowledge_base_workbook(path)

        self.assertEqual(result["newEntryCount"], 4)
        self.assertEqual(result["adjustedEntryCount"], 3)
        self.assertEqual(
            [(item["isNew"], item["isAdjusted"]) for item in result["items"]],
            [
                (True, False),
                (True, False),
                (True, False),
                (False, True),
                (False, True),
                (True, True),
                (False, False),
            ],
        )
        self.assertEqual(
            [item["originalQuestion"] for item in result["items"]],
            [f"问题{index}" for index in range(1, 8)],
        )
        self.assertEqual(
            [item["originalAnswer"] for item in result["items"]],
            [f"答案{index}" for index in range(1, 8)],
        )

    def test_knowledge_d_column_new_and_adjust_markers_are_counted(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "knowledge-d-column.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "同仁医院知识库"
            sheet.append(["序号", "意图名称", "回复答案", "新增/调整"])
            rows = [
                [1, "问题1", "答案1", "10.20新增"],
                [2, "问题2", "答案2", "新增"],
                [3, "问题3", "答案3", "调整"],
                [4, "问题4", "答案4", None],
            ]
            for row in rows:
                sheet.append(row)
            workbook.save(path)
            workbook.close()

            result = parse_knowledge_base_workbook(path)

        self.assertEqual(result["totalEntries"], 4)
        self.assertEqual(result["newEntryCount"], 2)
        self.assertEqual(result["adjustedEntryCount"], 1)
        self.assertEqual(
            [(item["isNew"], item["isAdjusted"]) for item in result["items"]],
            [(True, False), (True, False), (False, True), (False, False)],
        )

    def test_knowledge_merged_answer_is_not_filled_down(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "knowledge-merged-answer.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "知识库"
            sheet.append(["序号", "意图名称", "回复答案", "新增/调整"])
            sheet.append([1, "问题1", "合并答案", None])
            sheet.append([2, "问题2", None, None])
            sheet.append([3, "问题3", None, None])
            sheet.merge_cells("C2:C4")
            workbook.save(path)
            workbook.close()

            result = parse_knowledge_base_workbook(path)

        self.assertEqual(result["totalEntries"], 3)
        self.assertEqual(
            [item["originalAnswer"] for item in result["items"]],
            ["合并答案", None, None],
        )


if __name__ == "__main__":
    unittest.main()
