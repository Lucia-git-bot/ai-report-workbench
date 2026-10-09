from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from app.services.kongtong_monthly_data_cleaner import clean_kongtong_monthly_data
from app.services.kongtong_unknown_issue_stage_a import KNOWLEDGE_SHEET_NAME
from app.services.monthly_report_cycle_store import MonthlyReportCycleStore
from tests.test_hot_intent_api import multipart_body, request
from tests.test_monthly_report_cycle_hot_intent import build_cleaning_sources


def _write_unknown(path: Path, rows: list[list[object]]) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "未知问题"
    sheet.append(["问题名称", "询问次数", "询问时间", "sessionid"])
    for row in rows:
        sheet.append(row)
    workbook.save(path)
    workbook.close()


def _write_knowledge(path: Path, rows: list[list[object]]) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = KNOWLEDGE_SHEET_NAME
    sheet.append(["序号", "意图名称(必填)", "分支名称（必填）", "问题示例", "回复答案"])
    for row in rows:
        sheet.append(row)
    workbook.save(path)
    workbook.close()


@dataclass(frozen=True)
class FakeUsage:
    stage: str
    input_tokens: int = 12
    output_tokens: int = 4
    total_tokens: int = 16
    cost: float | None = None
    attempt_count: int = 1


class FakeSemanticProvider:
    """Rule-based scenic semantic provider; never touches the network."""

    def __init__(self) -> None:
        self.calls = 0
        self.usage_records: list[FakeUsage] = []

    def normalize_questions(self, items):
        self.calls += 1
        self.usage_records.append(FakeUsage("景区语义第一遍-标准化"))
        return {
            "items": [
                {
                    "source_order": item["source_order"],
                    "is_valid": True,
                    "extracted_question": item["question_text"],
                    "preliminary_standard_question": item["question_text"].rstrip("？?") + "？",
                    "preliminary_category": "景区服务",
                    "reason": "存在明确景区业务意图",
                }
                for item in items
            ]
        }

    def repair_normalization(self, items, previous_output, validation_error):
        raise AssertionError("fake provider should not need repair")

    def merge_questions(self, items):
        self.calls += 1
        self.usage_records.append(FakeUsage("景区语义第二遍-跨批归并"))
        return {
            "groups": [
                {
                    "source_orders": [item["source_order"]],
                    "standard_question": item["preliminary_standard_question"],
                    "category": item["preliminary_category"],
                    "merge_reason": "单一问法",
                }
                for item in items
            ]
        }

    def repair_merge(self, items, previous_output, validation_error):
        raise AssertionError("fake provider should not need repair")


class FakeCoverageProvider:
    def __init__(self, *, status: str = "未覆盖") -> None:
        self.status = status
        self.calls = 0
        self.usage_records: list[FakeUsage] = []

    def judge_coverage(self, items):
        self.calls += 1
        self.usage_records.append(FakeUsage("景区未知问题阶段A-答案覆盖判断"))
        judgments = []
        for entry in items:
            if self.status == "完整覆盖":
                candidate = entry["candidates"][0] if entry["candidates"] else None
                judgments.append(
                    {
                        "group_id": entry["group"]["group_id"],
                        "coverage_status": "完整覆盖",
                        "matched_knowledge_ids": [candidate["knowledge_id"]] if candidate else [],
                        "answer_summary": "知识库已有答案",
                        "covered_part": "全部核心问题",
                        "missing_part": "",
                        "judgment_reason": "答案完整",
                        "suggested_action": "不新增",
                    }
                )
                continue
            judgments.append(
                {
                    "group_id": entry["group"]["group_id"],
                    "coverage_status": "未覆盖",
                    "matched_knowledge_ids": [],
                    "answer_summary": "",
                    "covered_part": "",
                    "missing_part": "",
                    "judgment_reason": "知识库没有对应答案",
                    "suggested_action": "建议新增FAQ",
                }
            )
        return {"judgments": judgments}

    def repair_coverage(self, items, previous_output, validation_error):
        raise AssertionError("fake provider should not need repair")


class FakeStageBProvider:
    def __init__(self) -> None:
        self.calls = 0

    def recheck_candidates(self, items):
        self.calls += 1
        return {
            "reviews": [
                {
                    "group_id": item["group_id"],
                    "review_status": "未覆盖",
                    "matched_knowledge_ids": [],
                    "gap_question": item["standard_question"],
                    "faq_suitability": "适合沉淀",
                    "review_reason": "复核后仍无答案",
                }
                for item in items
            ]
        }

    def repair_recheck(self, items, previous_output, validation_error):
        return self.recheck_candidates(items)

    def merge_final_gaps(self, items):
        self.calls += 1
        return {
            "final_groups": [
                {
                    "source_stage_a_group_ids": [item["group_id"]],
                    "category": "景区服务",
                    "natural_question": item["gap_question"],
                    "merge_reason": "不同问题分别保留",
                }
                for item in items
            ]
        }

    def repair_merge(self, items, previous_output, validation_error):
        return self.merge_final_gaps(items)

class MonthlyUnknownIssueApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.store = MonthlyReportCycleStore(self.root / "monthly-cycles")
        self.patches = [
            patch(
                "app.api.monthly_unknown_issue.monthly_unknown_issue_store", self.store
            ),
            patch(
                "app.api.monthly_unknown_issue.get_scenic_semantic_provider",
                lambda: FakeSemanticProvider(),
            ),
            patch(
                "app.api.monthly_unknown_issue.get_scenic_coverage_provider",
                lambda: FakeCoverageProvider(),
            ),
            patch(
                "app.api.monthly_unknown_issue.get_scenic_stage_b_provider",
                lambda: FakeStageBProvider(),
            ),
        ]
        for item in self.patches:
            item.start()
        self.unknown = self.root / "unknown.xlsx"
        self.knowledge = self.root / "knowledge.xlsx"
        _write_unknown(
            self.unknown,
            [
                ["景区可以带宠物吗", 4, datetime(2026, 8, 3, 9, 30), "s-1"],
                ["景区可以带宠物吗", 4, "2026-08-04 10:00", "s-2"],
                ["停车怎么收费", 2, "2026/08/05 11:00", "s-3"],
            ],
        )
        _write_knowledge(
            self.knowledge,
            [
                [1, "开放时间", "景区开放时间", '["几点开门"]', "每日开放时间见公告。"],
                [2, "交通停车", "停车场位置", None, "停车场位于游客中心附近。"],
            ],
        )

    def tearDown(self) -> None:
        for item in self.patches:
            item.stop()
        self.directory.cleanup()

    def confirm_cleaning(self, period_key: str = "2026-08") -> None:
        sources = build_cleaning_sources(self.root, period_key)
        payload = clean_kongtong_monthly_data(*sources, period_key=period_key)
        self.store.save_data_cleaning_draft("kongtong", period_key, payload)
        self.store.confirm_data_cleaning("kongtong", period_key)

    def _analyze(self, *, period_key: str = "2026-08", path: str = "/api/v1/monthly-unknown-issue/stage-a/analyze"):
        body, content_type = multipart_body(
            {"customer_id": "kongtong", "period_key": period_key},
            {
                "unknown_issue_file": ("unknown.xlsx", self.unknown.read_bytes()),
                "knowledge_base_file": ("knowledge.xlsx", self.knowledge.read_bytes()),
            },
        )
        return request("POST", path, body=body, content_type=content_type)

    def _post_json(self, path: str, payload: dict):
        return request(
            "POST", path, body=json.dumps(payload).encode("utf-8"),
            content_type="application/json",
        )

    def _status(self, *, period_key: str = "2026-08"):
        return request("GET", f"/api/v1/monthly-unknown-issue/kongtong/{period_key}")

    def test_stage_a_runs_without_confirmed_data_cleaning(self) -> None:
        """Data cleaning is a parallel upstream module, never a prerequisite."""

        status_code, _, body = self._analyze()
        payload = json.loads(body)

        self.assertEqual(status_code, 200, body.decode("utf-8"))
        self.assertEqual(payload["stage_a_status"], "draft")

    def test_stage_a_generates_draft_with_thirteen_columns(self) -> None:
        self.confirm_cleaning()
        status_code, _, body = self._analyze()
        payload = json.loads(body)

        self.assertEqual(status_code, 200, body.decode("utf-8"))
        self.assertEqual(payload["stage_a_status"], "draft")
        self.assertEqual(payload["item_count"], 2)
        self.assertEqual(len(payload["review_columns"]), 13)
        self.assertEqual(
            payload["review_columns"],
            [
                "序号", "分类", "AI归纳后的标准问题", "代表性原始未知问题",
                "合并总频次", "合并问法数", "知识库匹配结果",
                "匹配到的知识库问题", "知识库答案摘要", "已覆盖部分",
                "仍缺失部分", "判断理由", "建议处理方式",
            ],
        )
        first = payload["review_rows"][0]
        self.assertEqual(first["standard_question"], "景区可以带宠物吗？")
        self.assertEqual(first["total_frequency"], 4)
        # Exact duplicate rows collapse into one question with the maximum frequency.
        self.assertEqual(first["merged_question_count"], 1)
        self.assertEqual(first["coverage_status"], "未覆盖")
        self.assertEqual(first["suggested_action"], "建议新增FAQ")

    def test_stage_a_rejects_second_run_after_confirmation(self) -> None:
        self.confirm_cleaning()
        self._analyze()
        self._post_json(
            "/api/v1/monthly-unknown-issue/stage-a/confirm",
            {"customer_id": "kongtong", "period_key": "2026-08"},
        )

        status_code, _, body = self._analyze()

        self.assertEqual(status_code, 409, body.decode("utf-8"))
        self.assertEqual(json.loads(body)["detail"]["code"], "STAGE_A_ALREADY_CONFIRMED")

    def test_stage_b_requires_confirmed_stage_a(self) -> None:
        self.confirm_cleaning()
        self._analyze()

        status_code, _, body = self._post_json(
            "/api/v1/monthly-unknown-issue/stage-b/run",
            {"customer_id": "kongtong", "period_key": "2026-08"},
        )

        self.assertEqual(status_code, 409, body.decode("utf-8"))
        self.assertEqual(json.loads(body)["detail"]["code"], "STAGE_A_NOT_CONFIRMED")

    def test_confirmed_stage_a_runs_stage_b_and_returns_four_columns(self) -> None:
        self.confirm_cleaning()
        self._analyze()
        self._post_json(
            "/api/v1/monthly-unknown-issue/stage-a/confirm",
            {"customer_id": "kongtong", "period_key": "2026-08"},
        )

        status_code, _, body = self._post_json(
            "/api/v1/monthly-unknown-issue/stage-b/run",
            {"customer_id": "kongtong", "period_key": "2026-08"},
        )
        payload = json.loads(body)

        self.assertEqual(status_code, 200, body.decode("utf-8"))
        self.assertEqual(payload["final_status"], "draft")
        self.assertEqual(payload["item_count"], 2)
        self.assertEqual(payload["rows"][0]["current_status"], "待景区补充答案")
        self.assertEqual(payload["rows"][0]["category"], "景区服务")
        self.assertIn("natural_question", payload["rows"][0])
        self.assertNotIn("reply_answer", payload["rows"][0])

    def test_final_confirmation_is_read_only_and_cannot_be_overwritten(self) -> None:
        self.confirm_cleaning()
        self._analyze()
        self._post_json(
            "/api/v1/monthly-unknown-issue/stage-a/confirm",
            {"customer_id": "kongtong", "period_key": "2026-08"},
        )
        self._post_json(
            "/api/v1/monthly-unknown-issue/stage-b/run",
            {"customer_id": "kongtong", "period_key": "2026-08"},
        )
        status_code, _, body = self._post_json(
            "/api/v1/monthly-unknown-issue/final/confirm",
            {"customer_id": "kongtong", "period_key": "2026-08"},
        )
        self.assertEqual(status_code, 200, body.decode("utf-8"))
        self.assertEqual(json.loads(body)["final_status"], "confirmed")

        repeat_code, _, repeat_body = self._post_json(
            "/api/v1/monthly-unknown-issue/stage-b/run",
            {"customer_id": "kongtong", "period_key": "2026-08"},
        )

        self.assertEqual(repeat_code, 409, repeat_body.decode("utf-8"))
        self.assertEqual(
            json.loads(repeat_body)["detail"]["code"], "FINAL_ALREADY_CONFIRMED"
        )

    def test_status_restores_confirmed_state_after_refresh(self) -> None:
        self.confirm_cleaning()
        self._analyze()
        self._post_json(
            "/api/v1/monthly-unknown-issue/stage-a/confirm",
            {"customer_id": "kongtong", "period_key": "2026-08"},
        )
        self._post_json(
            "/api/v1/monthly-unknown-issue/stage-b/run",
            {"customer_id": "kongtong", "period_key": "2026-08"},
        )
        self._post_json(
            "/api/v1/monthly-unknown-issue/final/confirm",
            {"customer_id": "kongtong", "period_key": "2026-08"},
        )

        status_code, _, body = self._status()
        payload = json.loads(body)

        self.assertEqual(status_code, 200, body.decode("utf-8"))
        self.assertEqual(payload["stage_a_status"], "confirmed")
        self.assertEqual(payload["final_status"], "confirmed")
        self.assertTrue(payload["data_cleaning_confirmed"])
        self.assertEqual(payload["next_action"], "completed")
        self.assertTrue(payload["stage_a_confirmed_at"])
        self.assertTrue(payload["final_confirmed_at"])
        self.assertEqual(payload["period_display"], "2026年08月")
        self.assertEqual(len(payload["stage_a"]["review_rows"]), 2)
        self.assertEqual(len(payload["final"]["rows"]), 2)

    def test_status_reports_missing_artifacts_for_clean_month(self) -> None:
        status_code, _, body = self._status()
        payload = json.loads(body)

        self.assertEqual(status_code, 200, body.decode("utf-8"))
        self.assertEqual(payload["stage_a_status"], "missing")
        self.assertEqual(payload["final_status"], "missing")
        self.assertFalse(payload["data_cleaning_confirmed"])
        self.assertEqual(payload["next_action"], "run_stage_a")

    def test_unsupported_customer_is_rejected(self) -> None:
        code, _, status_body = request(
            "GET", "/api/v1/monthly-unknown-issue/tongren-hospital/2026-08"
        )
        self.assertEqual(code, 400, status_body.decode("utf-8"))
        self.assertEqual(
            json.loads(status_body)["detail"]["code"],
            "UNSUPPORTED_UNKNOWN_ISSUE_WORKFLOW",
        )
        analyze_code, _, analyze_body = self._analyze(period_key="2026-8")
        self.assertEqual(analyze_code, 400, analyze_body.decode("utf-8"))
        self.assertEqual(
            json.loads(analyze_body)["detail"]["code"], "INVALID_PERIOD_KEY"
        )

    def test_stage_a_review_excel_can_be_downloaded(self) -> None:
        self.confirm_cleaning()
        self._analyze()

        status_code, headers, body = request(
            "GET", "/api/v1/monthly-unknown-issue/stage-a/download/kongtong/2026-08"
        )

        self.assertEqual(status_code, 200, headers)
        self.assertIn("spreadsheetml", headers.get("content-type", ""))
        output = self.root / "stage-a.xlsx"
        output.write_bytes(body)
        workbook = load_workbook(output)
        try:
            sheet = workbook["知识库匹配审核"]
            self.assertEqual(sheet.max_column, 13)
            self.assertEqual(sheet.cell(row=1, column=1).value, "序号")
            self.assertEqual(sheet.cell(row=1, column=13).value, "建议处理方式")
            self.assertEqual(sheet.max_row, 3)
        finally:
            workbook.close()

    def test_final_excel_keeps_reply_answer_blank(self) -> None:
        self.confirm_cleaning()
        self._analyze()
        self._post_json(
            "/api/v1/monthly-unknown-issue/stage-a/confirm",
            {"customer_id": "kongtong", "period_key": "2026-08"},
        )
        self._post_json(
            "/api/v1/monthly-unknown-issue/stage-b/run",
            {"customer_id": "kongtong", "period_key": "2026-08"},
        )

        status_code, headers, body = request(
            "GET", "/api/v1/monthly-unknown-issue/final/download/kongtong/2026-08"
        )

        self.assertEqual(status_code, 200, headers)
        self.assertIn("spreadsheetml", headers.get("content-type", ""))
        output = self.root / "final.xlsx"
        output.write_bytes(body)
        workbook = load_workbook(output)
        try:
            sheet = workbook["知识库未覆盖问题"]
            self.assertEqual(sheet.max_column, 4)
            self.assertEqual(
                [sheet.cell(row=1, column=index).value for index in range(1, 5)],
                ["序号", "分类", "游客自然问法", "回复答案"],
            )
            for row in range(2, sheet.max_row + 1):
                self.assertIsNone(sheet.cell(row=row, column=4).value)
        finally:
            workbook.close()

    def test_download_requires_existing_artifact(self) -> None:
        status_code, _, body = request(
            "GET", "/api/v1/monthly-unknown-issue/final/download/kongtong/2026-08"
        )

        self.assertEqual(status_code, 404, body.decode("utf-8"))
        self.assertEqual(json.loads(body)["detail"]["code"], "FINAL_NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
