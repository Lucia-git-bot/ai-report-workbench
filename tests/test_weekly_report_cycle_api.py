from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import quote

from app.services.report_cycle_weekly_report import CycleWeeklyReportError
from app.services.report_cycle_weekly_report import generate_weekly_report_from_cycle as real_generate
from app.services.knowledge_base_snapshot_store import KnowledgeBaseSnapshotStore
from tests import test_report_cycle_weekly_report as cycle_report_fixtures
from tests.test_unknown_issue_processor import create_knowledge_workbook
from tests.test_weekly_report_api import multipart_body, request


class WeeklyReportCycleApiTests(unittest.TestCase):
    def _payload(self) -> bytes:
        return json.dumps({
            "client": "同仁医院",
            "start_date": "2026-08-24",
            "end_date": "2026-08-30",
        }, ensure_ascii=False).encode("utf-8")

    def test_generate_from_cycle_needs_no_uploaded_workbooks_and_keeps_result_actions(self) -> None:
        def fake_generate(client, start, end, output_path, **kwargs):
            Path(output_path).write_text("<html>周期周报</html>", encoding="utf-8")
            report_data_path = Path(kwargs["output_report_data"])
            report_data_path.write_text("{}", encoding="utf-8")
            return SimpleNamespace(
                report_data={"basicInfo": {"reportPeriod": {
                    "startDate": start.isoformat(), "endDate": end.isoformat(),
                    "displayText": "2026.8.24—2026.8.30",
                }}},
                report_data_path=report_data_path,
                html_result=SimpleNamespace(checks=(1, 2)),
            )

        with patch("app.api.weekly_report.generate_weekly_report_from_cycle", side_effect=fake_generate):
            status_code, _, body = request(
                "POST", "/api/v1/weekly-report/generate-from-cycle",
                body=self._payload(), content_type="application/json; charset=utf-8",
            )
        self.assertEqual(status_code, 200)
        payload = json.loads(body)
        self.assertEqual(payload["source_mode"], "confirmed-cycle")
        self.assertEqual(payload["client"], "同仁医院")
        self.assertEqual(request("GET", payload["open_url"])[0], 200)
        self.assertEqual(request("GET", payload["download_url"])[0], 200)

    def test_report_cycle_list_returns_real_module_states_newest_first(self) -> None:
        record = SimpleNamespace(cleaned_data={
            "client": "同仁医院",
            "reportPeriod": {
                "startDate": "2026-08-24",
                "endDate": "2026-08-30",
                "displayText": "2026.08.24—2026.08.30",
            },
        })
        with (
            patch("app.api.weekly_report.cycle_store.list_cycles", return_value=[record]) as list_cycles,
            patch("app.api.weekly_report.cycle_store.module_statuses", return_value={
                "cleanedData": "confirmed",
                "hotIntent": "draft",
                "unknownIssue": "missing",
            }),
        ):
            status_code, _, body = request("GET", "/api/v1/weekly-report/report-cycles")
        self.assertEqual(status_code, 200)
        list_cycles.assert_called_once_with(require_confirmed=False)
        cycle = json.loads(body)["cycles"][0]
        self.assertEqual(cycle["client"], "同仁医院")
        self.assertEqual(cycle["cleaned_data_status"], "confirmed")
        self.assertEqual(cycle["hot_intent_status"], "draft")
        self.assertEqual(cycle["unknown_issue_status"], "missing")
        self.assertFalse(cycle["ready"])

    def test_report_cycle_list_marks_all_confirmed_cycle_ready(self) -> None:
        record = SimpleNamespace(cleaned_data={
            "client": "同仁医院",
            "reportPeriod": {
                "startDate": "2026-08-24", "endDate": "2026-08-30",
                "displayText": "2026.08.24—2026.08.30",
            },
        })
        with (
            patch("app.api.weekly_report.cycle_store.list_cycles", return_value=[record]),
            patch("app.api.weekly_report.cycle_store.module_statuses", return_value={
                "cleanedData": "confirmed", "hotIntent": "confirmed", "unknownIssue": "confirmed",
            }),
            patch("app.api.weekly_report._knowledge_status", return_value={
                "status": "confirmed",
                "message": "已绑定知识库快照，共2条。",
                "snapshotId": "kb-test",
                "itemCount": 2,
            }),
        ):
            status_code, _, body = request("GET", "/api/v1/weekly-report/report-cycles")
        self.assertEqual(status_code, 200)
        self.assertTrue(json.loads(body)["cycles"][0]["ready"])

    def test_report_cycle_is_not_ready_without_knowledge_snapshot(self) -> None:
        record = SimpleNamespace(cleaned_data={
            "client": "同仁医院",
            "reportPeriod": {
                "startDate": "2026-08-24", "endDate": "2026-08-30",
                "displayText": "2026.08.24—2026.08.30",
            },
        })
        with (
            patch("app.api.weekly_report.cycle_store.list_cycles", return_value=[record]),
            patch("app.api.weekly_report.cycle_store.module_statuses", return_value={
                "cleanedData": "confirmed", "hotIntent": "confirmed", "unknownIssue": "confirmed",
            }),
            patch("app.api.weekly_report._knowledge_status", return_value={
                "status": "missing",
                "message": "尚未找到可用知识库快照。",
                "snapshotId": None,
                "itemCount": None,
            }),
        ):
            status_code, _, body = request("GET", "/api/v1/weekly-report/report-cycles")
        cycle = json.loads(body)["cycles"][0]
        self.assertEqual(status_code, 200)
        self.assertEqual(cycle["knowledge_base_status"], "missing")
        self.assertFalse(cycle["ready"])

    def test_confirmed_historical_cycle_generates_opens_and_downloads_real_html(self) -> None:
        fixture = cycle_report_fixtures.ReportCycleWeeklyReportTests(
            methodName="test_three_confirmed_modules_build_canonical_report_data"
        )
        fixture.setUp()
        try:
            fixture._ready()
            captured = {}

            def generate_with_isolated_store(client, start, end, output_path, **kwargs):
                result = real_generate(
                    client, start, end, output_path, store=fixture.store, **kwargs
                )
                captured["report_data"] = result.report_data
                return result

            payload = json.dumps({
                "client": fixture.client,
                "start_date": fixture.start.isoformat(),
                "end_date": fixture.end.isoformat(),
            }, ensure_ascii=False).encode("utf-8")
            with (
                patch("app.api.weekly_report.cycle_store", fixture.store),
                patch("app.api.weekly_report.generate_weekly_report_from_cycle", side_effect=generate_with_isolated_store),
            ):
                list_status, _, list_body = request("GET", "/api/v1/weekly-report/report-cycles")
                status_code, _, body = request(
                    "POST", "/api/v1/weekly-report/generate-from-cycle",
                    body=payload, content_type="application/json; charset=utf-8",
                )
            self.assertEqual(list_status, 200)
            self.assertTrue(json.loads(list_body)["cycles"][0]["ready"])
            self.assertEqual(status_code, 200)
            response = json.loads(body)
            self.assertEqual(request("GET", response["open_url"])[0], 200)
            self.assertEqual(request("GET", response["download_url"])[0], 200)
            actual = captured["report_data"]
            for field in (
                "callOverview", "answerWithin20Seconds", "aiAutoResolution",
                "hotIntents", "newQuestions",
            ):
                self.assertEqual(actual[field], fixture.expected[field])
            self.assertEqual(
                len(actual["knowledgeBase"]["items"]),
                len(fixture.expected["knowledgeBase"]["items"]),
            )
        finally:
            fixture.tearDown()

    def test_manual_only_cycle_is_ready_and_generates_through_api(self) -> None:
        from app.services.manual_new_questions_store import ManualNewQuestionsStore

        fixture = cycle_report_fixtures.ReportCycleWeeklyReportTests(
            methodName="test_confirmed_manual_questions_generate_without_ai_unknown_issue"
        )
        fixture.setUp()
        try:
            fixture._save_hot()
            ManualNewQuestionsStore(fixture.store).add(
                fixture.client,
                fixture.start,
                fixture.end,
                ["手动问题一", "手动问题二", "手动问题三"],
            )
            knowledge_source = fixture.root / "manual-knowledge.xlsx"
            create_knowledge_workbook(
                knowledge_source,
                rows=[["陪诊服务如何申请？", "请通过院内服务台咨询。"]],
            )
            knowledge_store = KnowledgeBaseSnapshotStore(fixture.store)
            snapshot = knowledge_store.save_workbook(
                fixture.client, knowledge_source
            )
            knowledge_store.bind(
                fixture.client, fixture.start, fixture.end, snapshot.snapshot_id
            )

            def generate_with_isolated_store(client, start, end, output_path, **kwargs):
                return real_generate(
                    client, start, end, output_path, store=fixture.store, **kwargs
                )

            payload = json.dumps({
                "client": fixture.client,
                "start_date": fixture.start.isoformat(),
                "end_date": fixture.end.isoformat(),
            }, ensure_ascii=False).encode("utf-8")
            with (
                patch("app.api.weekly_report.cycle_store", fixture.store),
                patch(
                    "app.api.weekly_report.generate_weekly_report_from_cycle",
                    side_effect=generate_with_isolated_store,
                ),
            ):
                list_status, _, list_body = request(
                    "GET", "/api/v1/weekly-report/report-cycles"
                )
                status_code, _, body = request(
                    "POST",
                    "/api/v1/weekly-report/generate-from-cycle",
                    body=payload,
                    content_type="application/json; charset=utf-8",
                )

            cycle = json.loads(list_body)["cycles"][0]
            self.assertEqual(list_status, 200)
            self.assertTrue(cycle["ready"])
            self.assertEqual(cycle["unknown_issue_status"], "confirmed")
            self.assertEqual(cycle["knowledge_base_status"], "confirmed")
            self.assertEqual(status_code, 200)
            response = json.loads(body)
            self.assertEqual(request("GET", response["open_url"])[0], 200)
            self.assertEqual(request("GET", response["download_url"])[0], 200)
        finally:
            fixture.tearDown()

    def test_knowledge_snapshot_upload_binds_selected_cycle(self) -> None:
        fixture = cycle_report_fixtures.ReportCycleWeeklyReportTests(
            methodName="test_three_confirmed_modules_build_canonical_report_data"
        )
        fixture.setUp()
        try:
            fixture._ready()
            source = fixture.root / "uploaded-knowledge.xlsx"
            create_knowledge_workbook(
                source,
                rows=[["问题一", "答案一"], ["问题二", "答案二"]],
            )
            body, content_type = multipart_body(
                {"knowledge_base_file": (source.name, source.read_bytes())},
                {
                    "client": fixture.client,
                    "start_date": fixture.start.isoformat(),
                    "end_date": fixture.end.isoformat(),
                },
            )
            with patch("app.api.weekly_report.cycle_store", fixture.store):
                status_code, _, response_body = request(
                    "POST",
                    "/api/v1/weekly-report/knowledge-base/upload",
                    body=body,
                    content_type=content_type,
                )
            self.assertEqual(status_code, 200)
            payload = json.loads(response_body)
            self.assertEqual(payload["item_count"], 2)
            snapshot = KnowledgeBaseSnapshotStore(fixture.store).resolve_for_cycle(
                fixture.client, fixture.start, fixture.end
            )
            self.assertEqual(snapshot.snapshot_id, payload["snapshot_id"])
            self.assertEqual(snapshot.item_count, 2)
        finally:
            fixture.tearDown()

    def test_knowledge_snapshot_query_reads_uploaded_snapshot(self) -> None:
        fixture = cycle_report_fixtures.ReportCycleWeeklyReportTests(
            methodName="test_three_confirmed_modules_build_canonical_report_data"
        )
        fixture.setUp()
        try:
            fixture._ready()
            source = fixture.root / "query-knowledge.xlsx"
            create_knowledge_workbook(
                source,
                rows=[["问题一", "答案一"], ["问题二", "答案二"]],
            )
            body, content_type = multipart_body(
                {"knowledge_base_file": (source.name, source.read_bytes())},
                {
                    "client": fixture.client,
                    "start_date": fixture.start.isoformat(),
                    "end_date": fixture.end.isoformat(),
                },
            )
            with patch("app.api.weekly_report.cycle_store", fixture.store):
                upload_status, _, upload_body = request(
                    "POST",
                    "/api/v1/weekly-report/knowledge-base/upload",
                    body=body,
                    content_type=content_type,
                )
                query_status, _, query_body = request(
                    "GET",
                    "/api/v1/weekly-report/knowledge-base"
                    f"?client={quote(fixture.client)}"
                    f"&start_date={fixture.start.isoformat()}"
                    f"&end_date={fixture.end.isoformat()}",
                )

            self.assertEqual(upload_status, 200)
            self.assertEqual(query_status, 200)
            uploaded = json.loads(upload_body)
            queried = json.loads(query_body)
            self.assertEqual(queried["status"], "confirmed")
            self.assertEqual(queried["snapshot_id"], uploaded["snapshot_id"])
            self.assertEqual(queried["item_count"], 2)
        finally:
            fixture.tearDown()

    def test_module_readiness_error_is_returned_verbatim(self) -> None:
        with patch(
            "app.api.weekly_report.generate_weekly_report_from_cycle",
            side_effect=CycleWeeklyReportError("当前周期未知问题仍待人工审核。"),
        ):
            status_code, _, body = request(
                "POST", "/api/v1/weekly-report/generate-from-cycle",
                body=self._payload(), content_type="application/json; charset=utf-8",
            )
        self.assertEqual(status_code, 409)
        self.assertEqual(
            json.loads(body)["detail"]["message"], "当前周期未知问题仍待人工审核。"
        )


if __name__ == "__main__":
    unittest.main()
