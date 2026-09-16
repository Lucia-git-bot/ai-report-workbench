from __future__ import annotations

import copy
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from app.services.report_cycle_cleaner import initialize_history_cycle
from app.services.report_cycle_store import ReportCycleStore
from tests.test_hot_intent_api import multipart_body, request
from tests.test_unknown_issue_api import (
    WebAIProvider,
    create_knowledge_workbook,
    create_unknown_workbook,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPORT_DATA = PROJECT_ROOT / "docs" / "report-data.json"
CLIENT = "同仁医院"
START = date(2026, 8, 17)
END = date(2026, 8, 23)


class UnknownIssueCycleApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = ReportCycleStore(self.root / "cycles")
        historical = initialize_history_cycle(REPORT_DATA, store=self.store)
        self.template = copy.deepcopy(historical.cleaned_data)
        self.unknown = self.root / "unknown.xlsx"
        self.knowledge = self.root / "knowledge.xlsx"
        create_unknown_workbook(self.unknown)
        create_knowledge_workbook(self.knowledge)
        self.store_patch = patch("app.api.unknown_issue.cycle_store", self.store)
        self.provider_patch = patch(
            "app.api.unknown_issue.get_ai_provider",
            return_value=(WebAIProvider(), "test-provider"),
        )
        self.store_patch.start()
        self.provider_patch.start()

    def tearDown(self) -> None:
        self.provider_patch.stop()
        self.store_patch.stop()
        self.temp.cleanup()

    def _create_cycle(self, start: date, end: date, *, confirmed: bool = True) -> None:
        cleaned = copy.deepcopy(self.template)
        cleaned["reportPeriod"] = {
            "startDate": start.isoformat(),
            "endDate": end.isoformat(),
            "displayText": f"{start.year}.{start.month}.{start.day}—{end.year}.{end.month}.{end.day}",
        }
        self.store.save_draft(cleaned, source_files=[])
        if confirmed:
            self.store.confirm(CLIENT, start, end)

    def _analyze(self, start: date = START, end: date = END, client: str = CLIENT):
        body, content_type = multipart_body(
            {"client": client, "start_date": start.isoformat(), "end_date": end.isoformat()},
            {
                "unknown_file": ("unknown.xlsx", self.unknown.read_bytes()),
                "knowledge_file": ("knowledge.xlsx", self.knowledge.read_bytes()),
            },
        )
        return request("POST", "/api/v1/unknown-issue/analyze", body=body, content_type=content_type)

    def _post_json(self, path: str, payload: dict):
        return request(
            "POST", path,
            body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            content_type="application/json; charset=utf-8",
        )

    def _review(self, *, retained: bool = True, question: str = "人工编辑后的问题"):
        return self._post_json("/api/v1/unknown-issue/review-final-questions", {
            "client": CLIENT,
            "start_date": START.isoformat(),
            "end_date": END.isoformat(),
            "decisions": [{"issueId": "issue-3", "questionText": question, "retained": retained}],
        })

    def _confirm(self):
        return self._post_json("/api/v1/unknown-issue/confirm", {
            "client": CLIENT, "start_date": START.isoformat(), "end_date": END.isoformat(),
        })

    def _edit_confirmed(self):
        return self._post_json("/api/v1/unknown-issue/edit-confirmed", {
            "client": CLIENT, "start_date": START.isoformat(), "end_date": END.isoformat(),
        })

    def test_cycle_list_only_contains_confirmed_base_cycles_with_module_states(self) -> None:
        self._create_cycle(date(2026, 8, 24), date(2026, 8, 30), confirmed=False)
        status_code, _, body = request("GET", "/api/v1/unknown-issue/report-cycles")
        self.assertEqual(status_code, 200)
        cycles = json.loads(body)["cycles"]
        self.assertEqual(len(cycles), 1)
        self.assertEqual(cycles[0]["cleaned_data_status"], "confirmed")
        self.assertEqual(cycles[0]["unknown_issue_status"], "missing")

    def test_bound_analysis_saves_complete_draft(self) -> None:
        status_code, _, body = self._analyze()
        self.assertEqual(status_code, 200, body.decode("utf-8"))
        payload = json.loads(body)
        self.assertEqual(payload["cycle_binding"]["status"], "draft")
        stored = self.store.load_unknown_issue(CLIENT, START, END, require_confirmed=False)
        self.assertEqual(len(stored.data["unknownIssues"]["source"]["rows"]), 4)
        self.assertEqual(len(stored.data["unknownIssues"]["classification"]["allGroups"]), 4)

    def test_incomplete_review_cannot_be_confirmed(self) -> None:
        self._analyze()
        status_code, _, body = self._post_json("/api/v1/unknown-issue/review-final-questions", {
            "client": CLIENT, "start_date": START.isoformat(), "end_date": END.isoformat(), "decisions": [],
        })
        self.assertEqual(status_code, 409)
        self.assertIn("尚未覆盖全部", json.loads(body)["detail"]["message"])
        self.assertEqual(self._confirm()[0], 409)

    def test_review_edit_confirm_and_reload_without_excel_download(self) -> None:
        self._analyze()
        review_status, _, review_body = self._review(question="编辑后的最终问题")
        self.assertEqual(review_status, 200)
        self.assertEqual(json.loads(review_body)["final_new_questions"][0]["questionText"], "编辑后的最终问题")
        confirm_status, _, confirm_body = self._confirm()
        self.assertEqual(confirm_status, 200)
        confirmed = json.loads(confirm_body)
        self.assertEqual(confirmed["status"], "confirmed")
        self.assertEqual(confirmed["cycle_binding"]["final_new_question_count"], 1)
        get_status, _, get_body = request("GET", f"/api/v1/unknown-issue/cycle/{CLIENT}/{START}/{END}")
        self.assertEqual(get_status, 200)
        self.assertEqual(json.loads(get_body)["status"], "confirmed")

    def test_edit_confirmed_endpoint_returns_draft_and_keeps_final_questions(self) -> None:
        self._analyze()
        self._review(question="首次确认文本")
        self._confirm()
        status_code, _, body = self._edit_confirmed()
        payload = json.loads(body)
        self.assertEqual(status_code, 200)
        self.assertEqual(payload["status"], "draft")
        self.assertIsNone(payload["cycle_binding"]["confirmed_at"])
        self.assertEqual(payload["final_new_questions"][0]["questionText"], "首次确认文本")

    def test_edited_question_requires_and_survives_reconfirmation(self) -> None:
        self._analyze()
        self._review(question="如何办理转院？")
        self._confirm()
        self._edit_confirmed()
        review_status, _, _ = self._review(question="转院怎么办理？")
        self.assertEqual(review_status, 200)
        confirm_status, _, confirm_body = self._confirm()
        confirmed = json.loads(confirm_body)
        self.assertEqual(confirm_status, 200)
        self.assertEqual(confirmed["status"], "confirmed")
        self.assertEqual(confirmed["final_new_questions"][0]["questionText"], "转院怎么办理？")
        self.assertIsNotNone(confirmed["cycle_binding"]["confirmed_at"])

    def test_draft_result_cannot_enter_confirmed_edit_mode(self) -> None:
        self._analyze()
        status_code, _, body = self._edit_confirmed()
        self.assertEqual(status_code, 409)
        self.assertIn("只有已确认", json.loads(body)["detail"]["message"])

    def test_rejecting_all_candidates_can_confirm_with_empty_final_list(self) -> None:
        self._analyze()
        self.assertEqual(self._review(retained=False)[0], 200)
        status_code, _, body = self._confirm()
        self.assertEqual(status_code, 200)
        payload = json.loads(body)
        self.assertEqual(payload["final_new_questions"], [])
        self.assertEqual(payload["cycle_binding"]["final_new_question_count"], 0)

    def test_manual_match_and_custom_question_can_join_candidate_and_confirm(self) -> None:
        status_code, _, body = self._analyze()
        self.assertEqual(status_code, 200)
        analysis = json.loads(body)
        manual = analysis["manual_review"][0]
        decisions = [
            {"issueId": "issue-3", "sourceType": "ai_candidate", "sourceId": "issue-3",
             "questionText": "系统候选", "retained": True},
            {"issueId": manual["issue_id"], "sourceType": "manual_confirm", "sourceId": manual["issue_id"],
             "questionText": "编辑后的部分匹配问题", "retained": True},
            {"issueId": "manual-add-api", "sourceType": "manual_add", "sourceId": "manual-add-api",
             "questionText": "接口自定义问题", "retained": True},
        ]
        review_status, _, review_body = self._post_json(
            "/api/v1/unknown-issue/review-final-questions",
            {"client": CLIENT, "start_date": START.isoformat(), "end_date": END.isoformat(),
             "decisions": decisions},
        )
        self.assertEqual(review_status, 200, review_body.decode("utf-8"))
        reviewed = json.loads(review_body)["final_new_questions"]
        self.assertEqual([item["sourceType"] for item in reviewed], [
            "ai_candidate", "manual_confirm", "manual_add",
        ])
        self.assertEqual(self._confirm()[0], 200)

    def test_api_rejects_duplicate_final_question_text(self) -> None:
        _, _, body = self._analyze()
        manual = json.loads(body)["manual_review"][0]
        status_code, _, error_body = self._post_json(
            "/api/v1/unknown-issue/review-final-questions",
            {"client": CLIENT, "start_date": START.isoformat(), "end_date": END.isoformat(),
             "decisions": [
                 {"issueId": "issue-3", "questionText": "重复问题", "retained": True},
                 {"issueId": manual["issue_id"], "sourceType": "manual_confirm",
                  "sourceId": manual["issue_id"], "questionText": "重复问题", "retained": True},
             ]},
        )
        self.assertEqual(status_code, 409)
        self.assertIn("完全相同", json.loads(error_body)["detail"]["message"])

    def test_reanalysis_clears_old_review_and_confirmation(self) -> None:
        self._analyze()
        self._review()
        self._confirm()
        status_code, _, body = self._analyze()
        payload = json.loads(body)
        self.assertEqual(status_code, 200)
        self.assertEqual(payload["cycle_binding"]["status"], "draft")
        self.assertIsNone(payload["cycle_binding"]["confirmed_at"])
        self.assertIsNone(payload["candidate_reviews"])
        self.assertIsNone(payload["final_new_questions"])

    def test_two_cycles_do_not_share_results(self) -> None:
        other_start, other_end = date(2026, 8, 24), date(2026, 8, 30)
        self._create_cycle(other_start, other_end)
        self._analyze()
        status_code, _, body = request(
            "GET", f"/api/v1/unknown-issue/cycle/{CLIENT}/{other_start}/{other_end}"
        )
        self.assertEqual(status_code, 200)
        self.assertEqual(json.loads(body)["status"], "missing")

    def test_nonexistent_cycle_cannot_receive_analysis(self) -> None:
        status_code, _, body = self._analyze(date(2026, 9, 7), date(2026, 9, 13))
        self.assertEqual(status_code, 404)
        self.assertIn("未找到指定的报告周期", json.loads(body)["detail"]["message"])

    def test_unconfirmed_base_cycle_cannot_receive_analysis(self) -> None:
        start, end = date(2026, 8, 24), date(2026, 8, 30)
        self._create_cycle(start, end, confirmed=False)
        status_code, _, body = self._analyze(start, end)
        self.assertEqual(status_code, 409)
        self.assertIn("请先完成并确认本周期的数据清洗", json.loads(body)["detail"]["message"])


if __name__ == "__main__":
    unittest.main()
