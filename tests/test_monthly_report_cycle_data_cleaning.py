from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.services.monthly_report_cycle_data_cleaning import (
    clean_and_save_kongtong_monthly_data_draft,
)
from app.services.monthly_report_cycle_store import (
    DATA_CLEANING_DATA_FILENAME,
    DATA_CLEANING_METADATA_FILENAME,
    HOT_INTENT_DATA_FILENAME,
    HOT_INTENT_METADATA_FILENAME,
    MonthlyReportCycleStore,
)
from app.services.report_cycle_store import (
    ReportCycleIntegrityError,
    ReportCycleNotConfirmedError,
    ReportCycleNotFoundError,
)
from tests.test_kongtong_monthly_data_cleaner import _build_sources


def _hot_intent_payload() -> dict:
    item = {
        "rank": 1,
        "intentName": "测试意图",
        "hitCount": 2,
        "share": 1.0,
        "previousRank": None,
        "rankChange": "新增",
    }
    return {
        "schemaVersion": "1.0.0",
        "customerId": "kongtong",
        "customerName": "崆峒胜境",
        "reportType": "monthly",
        "reportPeriod": {
            "periodKey": "2026-01",
            "startDate": "2026-01-01",
            "endDate": "2026-01-31",
            "displayText": "2026年1月",
        },
        "hotIntents": {
            "displayMode": "full_list",
            "totalValidIntentCount": 1,
            "totalHitCount": 2,
            "allIntents": [item],
            "top20": [item],
            "top3": [item],
            "displayIntents": [item],
            "longTail": None,
        },
    }


class MonthlyReportCycleDataCleaningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.sources = _build_sources(self.root)
        self.store = MonthlyReportCycleStore(self.root / "monthly-cycles")

    def tearDown(self) -> None:
        self.directory.cleanup()

    def save(self, *, allow_overwrite_confirmed: bool = False):
        return clean_and_save_kongtong_monthly_data_draft(
            *self.sources,
            period_key="2026-01",
            store=self.store,
            allow_overwrite_confirmed=allow_overwrite_confirmed,
        )

    def test_cleaning_result_is_saved_as_independent_draft_artifact(self) -> None:
        record = self.save()
        directory = self.store.cycle_directory("kongtong", "2026-01")

        self.assertEqual(record.status, "draft")
        self.assertEqual(record.metadata["module"], "dataCleaning")
        self.assertIsNone(record.metadata["confirmedAt"])
        self.assertTrue((directory / DATA_CLEANING_DATA_FILENAME).is_file())
        self.assertTrue((directory / DATA_CLEANING_METADATA_FILENAME).is_file())
        self.assertFalse((directory / HOT_INTENT_DATA_FILENAME).exists())
        self.assertEqual(len(record.metadata["sourceFiles"]), 4)
        self.assertEqual(
            {item["role"] for item in record.metadata["sourceFiles"]},
            {"inbound", "outbound", "ai", "im"},
        )

    def test_draft_can_be_loaded_without_confirmation_requirement(self) -> None:
        saved = self.save()

        loaded = self.store.load_data_cleaning(
            "kongtong", "2026-01", require_confirmed=False
        )

        self.assertEqual(loaded.status, "draft")
        self.assertEqual(loaded.data, saved.data)

    def test_require_confirmed_rejects_draft(self) -> None:
        self.save()

        with self.assertRaises(ReportCycleNotConfirmedError):
            self.store.load_data_cleaning("kongtong", "2026-01")

    def test_draft_confirmation_is_persisted_and_reloadable(self) -> None:
        self.save()

        confirmed = self.store.confirm_data_cleaning("kongtong", "2026-01")
        loaded = self.store.load_data_cleaning("kongtong", "2026-01")

        self.assertEqual(confirmed.status, "confirmed")
        self.assertIsNotNone(confirmed.metadata["confirmedAt"])
        self.assertEqual(loaded.metadata, confirmed.metadata)
        self.assertEqual(loaded.data, confirmed.data)

    def test_customer_and_period_are_isolated(self) -> None:
        self.save()

        with self.assertRaises(ReportCycleNotFoundError):
            self.store.load_data_cleaning(
                "lingshan", "2026-01", require_confirmed=False
            )
        with self.assertRaises(ReportCycleNotFoundError):
            self.store.load_data_cleaning(
                "kongtong", "2026-02", require_confirmed=False
            )

    def test_modified_data_is_rejected_by_sha256_check(self) -> None:
        self.save()
        path = (
            self.store.cycle_directory("kongtong", "2026-01")
            / DATA_CLEANING_DATA_FILENAME
        )
        data = json.loads(path.read_text("utf-8"))
        data["data"]["inbound"]["monthly"]["total_calls"] += 1
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

        with self.assertRaisesRegex(ReportCycleIntegrityError, "校验值不一致"):
            self.store.load_data_cleaning(
                "kongtong", "2026-01", require_confirmed=False
            )

    def test_modified_existing_draft_cannot_be_hidden_by_overwrite(self) -> None:
        self.save()
        path = (
            self.store.cycle_directory("kongtong", "2026-01")
            / DATA_CLEANING_DATA_FILENAME
        )
        data = json.loads(path.read_text("utf-8"))
        data["data"]["im"]["monthly"]["total_sessions"] += 1
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

        with self.assertRaisesRegex(ReportCycleIntegrityError, "校验值不一致"):
            self.save()

    def test_metadata_identity_mismatch_is_rejected(self) -> None:
        self.save()
        path = (
            self.store.cycle_directory("kongtong", "2026-01")
            / DATA_CLEANING_METADATA_FILENAME
        )
        metadata = json.loads(path.read_text("utf-8"))
        metadata["periodKey"] = "2026-02"
        path.write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")

        with self.assertRaisesRegex(ReportCycleIntegrityError, "身份不一致"):
            self.store.load_data_cleaning(
                "kongtong", "2026-01", require_confirmed=False
            )

    def test_source_metadata_mismatch_is_rejected(self) -> None:
        self.save()
        path = (
            self.store.cycle_directory("kongtong", "2026-01")
            / DATA_CLEANING_METADATA_FILENAME
        )
        metadata = json.loads(path.read_text("utf-8"))
        metadata["sourceFiles"][0]["sha256"] = "0" * 64
        path.write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")

        with self.assertRaisesRegex(ReportCycleIntegrityError, "源文件metadata"):
            self.store.load_data_cleaning(
                "kongtong", "2026-01", require_confirmed=False
            )

    def test_confirmed_artifact_cannot_be_silently_overwritten(self) -> None:
        self.save()
        confirmed = self.store.confirm_data_cleaning("kongtong", "2026-01")

        with self.assertRaisesRegex(ReportCycleIntegrityError, "禁止无提示覆盖"):
            self.save()

        reloaded = self.store.load_data_cleaning("kongtong", "2026-01")
        self.assertEqual(reloaded.metadata, confirmed.metadata)

    def test_explicit_overwrite_of_confirmed_artifact_returns_to_draft(self) -> None:
        self.save()
        confirmed = self.store.confirm_data_cleaning("kongtong", "2026-01")

        replacement = self.save(allow_overwrite_confirmed=True)

        self.assertEqual(replacement.status, "draft")
        self.assertIsNone(replacement.metadata["confirmedAt"])
        self.assertEqual(
            replacement.metadata["createdAt"], confirmed.metadata["createdAt"]
        )
        with self.assertRaises(ReportCycleNotConfirmedError):
            self.store.load_data_cleaning("kongtong", "2026-01")

    def test_data_cleaning_and_hot_intent_artifacts_coexist(self) -> None:
        cleaning = self.save()
        hot = self.store.save_hot_intent_draft(
            "kongtong", "2026-01", _hot_intent_payload()
        )
        directory = self.store.cycle_directory("kongtong", "2026-01")

        self.assertEqual(cleaning.status, "draft")
        self.assertEqual(hot.status, "draft")
        self.assertTrue((directory / DATA_CLEANING_DATA_FILENAME).is_file())
        self.assertTrue((directory / DATA_CLEANING_METADATA_FILENAME).is_file())
        self.assertTrue((directory / HOT_INTENT_DATA_FILENAME).is_file())
        self.assertTrue((directory / HOT_INTENT_METADATA_FILENAME).is_file())
        self.assertEqual(
            self.store.load_hot_intent(
                "kongtong", "2026-01", require_confirmed=False
            ).data,
            _hot_intent_payload(),
        )


if __name__ == "__main__":
    unittest.main()
