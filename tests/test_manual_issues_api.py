from __future__ import annotations

import asyncio
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock
from urllib.parse import quote, unquote

from fastapi import HTTPException

from app.api import manual_issues
from app.api.manual_issues import (
    ManualQuestionsRequest,
    ManualQuestionUpdateRequest,
    add_manual_questions,
    confirm_manual_questions,
    delete_manual_question,
    list_cycles,
    load_manual_questions,
    update_manual_question,
)
from app.services.manual_new_questions_store import ManualNewQuestionsStore
from app.services.report_cycle_store import ReportCycleStore


CLIENT = "同仁医院"
BASE = f"/api/v1/manual-issues/{quote(CLIENT)}/2026-09-21/2026-09-27"
OTHER = f"/api/v1/manual-issues/{quote(CLIENT)}/2026-09-14/2026-09-20"
PREFIX = "/api/v1/manual-issues"


class _Response:
    def __init__(self, status_code: int, payload: dict) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = json.dumps(payload, ensure_ascii=False)

    def json(self) -> dict:
        return self._payload


class _DirectApiClient:
    """Minimal stand-in for TestClient.

    The local Starlette build requires ``httpx2`` for ``fastapi.testclient``,
    which is not installed, so the tests call the async route handlers directly
    and map HTTPException to a response object.
    """

    @staticmethod
    def _parts(url: str) -> list[str]:
        rest = url[len(PREFIX) :].strip("/")
        return [unquote(part) for part in rest.split("/")] if rest else []

    def _dispatch(self, factory) -> _Response:
        try:
            return _Response(200, asyncio.run(factory()))
        except HTTPException as exc:
            return _Response(exc.status_code, {"detail": exc.detail})

    def get(self, url: str, json: dict | None = None) -> _Response:
        parts = self._parts(url)
        if parts == ["cycles"]:
            return self._dispatch(lambda: list_cycles())
        client, start, end = parts
        return self._dispatch(lambda: load_manual_questions(client, start, end))

    def post(self, url: str, json: dict | None = None) -> _Response:
        parts = self._parts(url)
        if parts and parts[-1] == "confirm":
            client, start, end = parts
            return self._dispatch(lambda: confirm_manual_questions(client, start, end))
        client, start, end = parts
        request = ManualQuestionsRequest(**(json or {}))
        return self._dispatch(
            lambda: add_manual_questions(client, start, end, request)
        )

    def patch(self, url: str, json: dict | None = None) -> _Response:
        client, start, end, item_id = self._parts(url)
        request = ManualQuestionUpdateRequest(**(json or {}))
        return self._dispatch(
            lambda: update_manual_question(client, start, end, item_id, request)
        )

    def delete(self, url: str, json: dict | None = None) -> _Response:
        client, start, end, item_id = self._parts(url)
        return self._dispatch(
            lambda: delete_manual_question(client, start, end, item_id)
        )


class ManualIssuesApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        temp_cycle_store = ReportCycleStore(self.root)
        temp_manual_store = ManualNewQuestionsStore(temp_cycle_store)
        # 测试不造真实周期数据：跳过「周期必须存在」的校验（仅测试内生效）。
        temp_manual_store._require_cycle = lambda *args, **kwargs: None  # type: ignore[method-assign]
        self._patchers = [
            mock.patch.object(manual_issues, "cycle_store", temp_cycle_store),
            mock.patch.object(manual_issues, "manual_store", temp_manual_store),
            mock.patch.object(manual_issues, "_require_cycle", lambda *args, **kwargs: None),
        ]
        for patcher in self._patchers:
            patcher.start()
        self.client = _DirectApiClient()

    def tearDown(self) -> None:
        for patcher in reversed(self._patchers):
            patcher.stop()
        self._tmp.cleanup()

    def test_add_read_edit_delete_flow(self) -> None:
        created = self.client.post(
            BASE, json={"questions": "问题一\n问题二\n问题三"}
        )
        self.assertEqual(created.status_code, 200, created.text)
        payload = created.json()
        self.assertEqual(payload["addedCount"], 3)
        self.assertEqual(payload["count"], 3)

        reloaded = self.client.get(BASE)
        self.assertEqual(reloaded.status_code, 200)
        items = reloaded.json()["items"]
        self.assertEqual([item["questionText"] for item in items], ["问题一", "问题二", "问题三"])

        updated = self.client.patch(
            f"{BASE}/{items[0]['itemId']}", json={"questionText": "问题一（改）"}
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["items"][0]["questionText"], "问题一（改）")

        deleted = self.client.delete(f"{BASE}/{items[1]['itemId']}")
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual(
            [item["questionText"] for item in deleted.json()["items"]],
            ["问题一（改）", "问题三"],
        )

    def test_duplicate_questions_are_not_saved_twice(self) -> None:
        self.client.post(BASE, json={"questions": "重复问题"})
        second = self.client.post(BASE, json={"questions": "重复问题\n新问题"})
        payload = second.json()
        self.assertEqual(payload["addedCount"], 1)
        self.assertEqual(payload["duplicates"], ["重复问题"])
        self.assertEqual(payload["count"], 2)

    def test_periods_do_not_mix(self) -> None:
        self.client.post(BASE, json={"questions": "本期问题"})
        other = self.client.get(OTHER)
        self.assertEqual(other.status_code, 200)
        self.assertEqual(other.json()["count"], 0)
        self.assertEqual(self.client.get(BASE).json()["count"], 1)

    def test_empty_input_is_rejected(self) -> None:
        response = self.client.post(BASE, json={"questions": "   \n# 注释\n"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"]["code"], "EMPTY_QUESTIONS")

    def test_cycles_endpoint_works_without_cycles(self) -> None:
        response = self.client.get("/api/v1/manual-issues/cycles")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["cycles"], [])

    def test_flow_never_calls_an_ai_provider(self) -> None:
        with mock.patch(
            "app.services.unknown_issue_ai_provider.OpenAICompatibleChatClient.complete_json",
            side_effect=AssertionError("手动新增问题流程不应调用AI"),
        ):
            created = self.client.post(BASE, json={"questions": "只走本地存储"})
            self.assertEqual(created.status_code, 200, created.text)
            self.assertEqual(self.client.get(BASE).json()["count"], 1)
            self.assertEqual(
                self.client.delete(f"{BASE}/{created.json()['items'][0]['itemId']}").status_code,
                200,
            )


    def test_manual_issues_router_is_wired_into_the_app(self) -> None:
        import app.main as main_module
        from app.api.manual_issues import router as manual_router

        self.assertEqual(manual_router.prefix, "/manual-issues")
        router_paths = {route.path for route in manual_router.routes}
        # 该环境里 route.path 已经带上 router 前缀，因此按后缀断言更稳。
        self.assertTrue(
            any(path.endswith("/cycles") for path in router_paths), router_paths
        )
        self.assertTrue(
            any(
                path.endswith("/{client}/{start_date}/{end_date}")
                for path in router_paths
            ),
            router_paths,
        )
        self.assertTrue(
            any(
                path.endswith("/{client}/{start_date}/{end_date}/{item_id}")
                for path in router_paths
            ),
            router_paths,
        )
        # app.main 能导入且挂着该 router，说明 main.py 的注册行生效。
        self.assertTrue(hasattr(main_module, "manual_issues_router"))
        self.assertIs(main_module.manual_issues_router, manual_router)


    def test_save_without_new_input_confirms_existing_items(self) -> None:
        first = self.client.post(BASE, json={"questions": "甲\n乙"})
        self.assertEqual(first.status_code, 200, first.text)
        self.assertTrue(first.json()["confirmed"])

        # 已有保存内容时，空输入＝「确认保存」，不再报必填错误
        empty_save = self.client.post(BASE, json={"questions": ""})
        self.assertEqual(empty_save.status_code, 200, empty_save.text)
        payload = empty_save.json()
        self.assertEqual(payload["addedCount"], 0)
        self.assertEqual(payload["duplicates"], [])
        self.assertTrue(payload["confirmed"])
        self.assertIn("已确认保存", payload["message"])
        self.assertEqual(payload["count"], 2)

    def test_save_without_input_and_without_items_is_rejected(self) -> None:
        response = self.client.post(OTHER, json={"questions": ""})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"]["code"], "EMPTY_QUESTIONS")

    def test_edit_clears_confirmation_until_saved_again(self) -> None:
        created = self.client.post(BASE, json={"questions": "甲"})
        item_id = created.json()["items"][0]["itemId"]
        updated = self.client.patch(
            f"{BASE}/{item_id}", json={"questionText": "甲（改）"}
        )
        self.assertFalse(updated.json()["confirmed"])
        reconfirmed = self.client.post(BASE, json={"questions": ""})
        self.assertTrue(reconfirmed.json()["confirmed"])


    def test_confirm_endpoint_marks_existing_items_without_new_input(self) -> None:
        created = self.client.post(BASE, json={"questions": "甲\n乙\n丙"})
        self.assertEqual(created.json()["count"], 3)

        confirmed = self.client.post(f"{BASE}/confirm", json={})
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        payload = confirmed.json()
        self.assertEqual(payload["count"], 3)
        self.assertEqual(payload["addedCount"], 0)
        self.assertTrue(payload["confirmed"])
        self.assertIn("已确认保存", payload["message"])

        # 再次确认：不新增、不重复
        again = self.client.post(f"{BASE}/confirm", json={})
        self.assertEqual(again.json()["count"], 3)
        self.assertTrue(again.json()["confirmed"])

        reloaded = self.client.get(BASE)
        self.assertTrue(reloaded.json()["confirmed"])
        self.assertEqual(reloaded.json()["count"], 3)

    def test_confirm_endpoint_requires_saved_items(self) -> None:
        response = self.client.post(f"{OTHER}/confirm", json={})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()["detail"]["code"], "MANUAL_QUESTIONS_NOT_FOUND"
        )


if __name__ == "__main__":
    unittest.main()
