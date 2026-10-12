from __future__ import annotations

import json
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import load_workbook

from app.services.hospital_retrieval_review import (
    COLUMN_DATE,
    COLUMN_NOTE,
    COLUMN_ORDERS,
    COLUMN_REVIEWER,
    COLUMN_STATUS,
    CANDIDATE_HEADERS,
    INCLUSION_MATCHED,
    KNOWLEDGE_HEADERS,
    REVIEW_HEADERS,
    SHEET_CANDIDATES,
    SHEET_INSTRUCTIONS,
    SHEET_KNOWLEDGE,
    SHEET_REVIEW,
    SHEET_SNAPSHOTS,
    SNAPSHOT_HEADERS,
    STATUS_COMPLETE,
    STATUS_NONE,
    STATUS_PARTIAL,
    STATUS_UNKNOWN,
    CycleSnapshot,
    MatchedCandidate,
    ReviewIssue,
    ReviewPlan,
    allocate_by_cycle,
    build_indexes,
    build_plan,
    count_manual_annotations,
    evaluate,
    evaluation_markdown,
    load_snapshot_manifest,
    overwrite_guard,
    read_annotations,
    retrieve_for_issue,
    select_cycle_matched,
    select_extra_issues,
    snapshot_id,
    write_review_workbook,
    write_snapshot_manifest,
)
from app.services.unknown_issue_processor import (
    GroupedIssue,
    IssueDisposition,
    KnowledgeBaseItem,
    SourceUnknownIssue,
)


def item(order: int, question: str, answer: str = "答案") -> KnowledgeBaseItem:
    return KnowledgeBaseItem(
        excel_row=order + 2,
        source_order=order,
        question=question,
        answer=answer,
    )


def group(
    issue_id: str,
    standard_question: str,
    *,
    category: str = "其他便民服务",
    original: str = "",
    disposition: IssueDisposition = IssueDisposition.HIGH_FREQUENCY,
    inquiry_count: str = "3",
    first_seen_order: int = 0,
) -> GroupedIssue:
    rows = (
        SourceUnknownIssue(
            excel_row=2,
            source_order=0,
            question=original or standard_question,
            inquiry_count=Decimal(inquiry_count),
            inquiry_time=None,
            session_id="s1",
        ),
    )
    return GroupedIssue(
        issue_id=issue_id,
        source_rows=rows,
        disposition=disposition,
        standard_question=standard_question,
        category=category,
        reason="",
        manual_confirmation_point="",
        merged_inquiry_count=Decimal(inquiry_count),
        original_question_count=1,
        first_seen_order=first_seen_order,
    )


def synthetic_snapshot(filler_count: int = 37) -> CycleSnapshot:
    items = (
        item(0, "预约挂号流程说明"),
        item(1, "检查报告领取时间"),
        item(2, "检查报告领取地点"),
    ) + tuple(
        item(order, f"无关条目{order}", f"无关答案{order}")
        for order in range(3, 3 + filler_count)
    )
    groups = {
        "issue-1": group("issue-1", "预约挂号流程说明"),
        "issue-2": group("issue-2", "检查报告领取"),
        "issue-3": group("issue-3", "完全无重叠的咨询事项"),
        "issue-4": group("issue-4", "门诊开药需要带什么"),
        "issue-5": group("issue-5", "AABBCC查询事项"),
    }
    return CycleSnapshot(
        period="2026-01-01_2026-01-07",
        snapshot_id=snapshot_id("2026-01-01_2026-01-07", items),
        client="同仁医院",
        start_date="2026-01-01",
        end_date="2026-01-07",
        cycle_status="confirmed",
        confirmed_at="2026-01-08T00:00:00Z",
        content_sha256="c" * 64,
        items=items,
        groups=groups,
        old_ai_reference={"issue-3": {"ai_candidates": (1,)}},
        matched_issue_ids=frozenset({"issue-1", "issue-2", "issue-3"}),
        source_files=(),
    )


def synthetic_plan(filler_count: int = 37) -> ReviewPlan:
    snapshot = synthetic_snapshot(filler_count)
    issues = (
        ReviewIssue(
            period=snapshot.period,
            snapshot_id=snapshot.snapshot_id,
            issue_id="issue-1",
            inclusion=INCLUSION_MATCHED,
            standard_question="预约挂号流程说明",
            category="其他便民服务",
            original_questions=("预约挂号流程说明",),
            inquiry_count="3",
            disposition=IssueDisposition.HIGH_FREQUENCY.value,
            old_ai_status="旧AI已给出候选",
            old_ai_reference_orders=(0,),
        ),
        ReviewIssue(
            period=snapshot.period,
            snapshot_id=snapshot.snapshot_id,
            issue_id="issue-2",
            inclusion=INCLUSION_MATCHED,
            standard_question="检查报告领取",
            category="其他便民服务",
            original_questions=("检查报告领取",),
            inquiry_count="2",
            disposition=IssueDisposition.HIGH_FREQUENCY.value,
            old_ai_status="旧AI判为部分匹配",
            old_ai_reference_orders=(1, 2),
        ),
        ReviewIssue(
            period=snapshot.period,
            snapshot_id=snapshot.snapshot_id,
            issue_id="issue-3",
            inclusion=INCLUSION_MATCHED,
            standard_question="完全无重叠的咨询事项",
            category="其他便民服务",
            original_questions=("完全无重叠的咨询事项",),
            inquiry_count="1",
            disposition=IssueDisposition.HIGH_FREQUENCY.value,
            old_ai_status="旧AI已给出候选",
            old_ai_reference_orders=(1,),
        ),
        ReviewIssue(
            period=snapshot.period,
            snapshot_id=snapshot.snapshot_id,
            issue_id="issue-4",
            inclusion=INCLUSION_MATCHED,
            standard_question="门诊开药需要带什么",
            category="其他便民服务",
            original_questions=("门诊开药需要带什么",),
            inquiry_count="1",
            disposition=IssueDisposition.HIGH_FREQUENCY.value,
            old_ai_status="旧AI已给出候选",
            old_ai_reference_orders=(),
        ),
        ReviewIssue(
            period=snapshot.period,
            snapshot_id=snapshot.snapshot_id,
            issue_id="issue-5",
            inclusion=INCLUSION_MATCHED,
            standard_question="AABBCC查询事项",
            category="其他便民服务",
            original_questions=("AABBCC查询事项",),
            inquiry_count="1",
            disposition=IssueDisposition.HIGH_FREQUENCY.value,
            old_ai_status="旧AI已给出候选",
            old_ai_reference_orders=(39,),
        ),
    )
    return ReviewPlan(snapshots=(snapshot,), issues=issues, rank_sizes=(16, 30, 50))


def _cycle_payload() -> dict:
    payload = {
        "schemaVersion": "1.0.0",
        "client": "同仁医院",
        "reportPeriod": {"startDate": "2026-01-01", "endDate": "2026-01-07"},
        "unknownIssues": {
            "knowledgeBase": {
                "sheetName": "Sheet1",
                "questionField": "问题",
                "answerField": "答案",
                "items": [
                    {
                        "excelRow": 2,
                        "sourceOrder": 0,
                        "question": "预约挂号流程说明",
                        "answer": "通过公众号预约。",
                        "category": None,
                        "keywords": None,
                    },
                    {
                        "excelRow": 3,
                        "sourceOrder": 1,
                        "question": "检查报告领取时间",
                        "answer": "两小时后自助打印。",
                        "category": None,
                        "keywords": None,
                    },
                ],
            },
            "classification": {
                "allGroups": [
                    {
                        "issueId": "issue-1",
                        "sourceOrders": [0],
                        "sourceRows": [
                            {
                                "excelRow": 2,
                                "sourceOrder": 0,
                                "question": "怎么预约挂号",
                                "inquiryCount": 3,
                            }
                        ],
                        "disposition": IssueDisposition.HIGH_FREQUENCY.value,
                        "standardQuestion": "预约挂号流程说明",
                        "category": "其他便民服务",
                        "reason": "",
                        "manualConfirmationPoint": "",
                        "mergedInquiryCount": 3,
                        "originalQuestionCount": 1,
                        "firstSeenOrder": 0,
                        "frequencyRank": 1,
                    },
                    {
                        "issueId": "issue-9",
                        "sourceOrders": [1],
                        "sourceRows": [
                            {
                                "excelRow": 3,
                                "sourceOrder": 1,
                                "question": "这个疑问能帮我确认下吗",
                                "inquiryCount": 1,
                            }
                        ],
                        "disposition": IssueDisposition.MANUAL_REVIEW.value,
                        "standardQuestion": "需要人工确认的咨询",
                        "category": "其他便民服务",
                        "reason": "",
                        "manualConfirmationPoint": "",
                        "mergedInquiryCount": 1,
                        "originalQuestionCount": 1,
                        "firstSeenOrder": 1,
                    },
                ]
            },
            "knowledgeMatches": [
                {
                    "issueId": "issue-1",
                    "classification": "匹配成功",
                    "recommendedAction": "",
                    "matchRate": 90,
                    "candidates": [
                        {
                            "knowledgeItem": {"sourceOrder": 0, "question": "预约挂号流程说明"},
                            "matchRate": 90,
                        }
                    ],
                }
            ],
            "manualReview": [],
        },
    }
    return payload


class SnapshotIdentityTests(unittest.TestCase):
    def test_snapshot_id_is_stable_and_content_sensitive(self) -> None:
        items = (item(0, "预约挂号流程说明"), item(1, "检查报告领取时间"))
        self.assertEqual(
            snapshot_id("2026-01-01_2026-01-07", items),
            snapshot_id("2026-01-01_2026-01-07", items),
        )
        changed = (item(0, "预约挂号流程说明"), item(1, "检查报告领取地点"))
        self.assertNotEqual(
            snapshot_id("2026-01-01_2026-01-07", items),
            snapshot_id("2026-01-01_2026-01-07", changed),
        )


class BuildPlanTests(unittest.TestCase):
    def test_plan_contains_matched_and_extra_issues(self) -> None:
        with TemporaryDirectory() as tmp:
            base = Path(tmp) / "同仁医院-test"
            cycle = base / "2026-01-01_2026-01-07"
            cycle.mkdir(parents=True)
            (cycle / "unknown-issue.json").write_text(
                json.dumps(_cycle_payload(), ensure_ascii=False), encoding="utf-8"
            )
            (cycle / "unknown-issue-metadata.json").write_text(
                json.dumps(
                    {
                        "client": "同仁医院",
                        "status": "confirmed",
                        "confirmedAt": "2026-01-08T00:00:00Z",
                        "reportPeriod": {
                            "startDate": "2026-01-01",
                            "endDate": "2026-01-07",
                        },
                        "sourceFiles": [
                            {"role": "AI知识库源数据", "fileName": "kb.xlsx", "sha256": "b" * 64}
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            plan = build_plan(
                Path(tmp),
                "同仁医院-test",
                matched_total=1,
                extra_per_category=1,
            )

        self.assertEqual(len(plan.snapshots), 1)
        self.assertEqual(len(plan.issues), 2)
        matched = [issue for issue in plan.issues if issue.inclusion == INCLUSION_MATCHED]
        extra = [issue for issue in plan.issues if issue.inclusion != INCLUSION_MATCHED]
        self.assertEqual(len(matched), 1)
        self.assertEqual(len(extra), 1)
        self.assertEqual(extra[0].issue_id, "issue-9")
        self.assertIn("需人工确认", extra[0].inclusion)
        self.assertIn("第1轮", extra[0].selection_note)
        self.assertTrue(plan.snapshots[0].snapshot_id.startswith("tongren-2026-01-01_2026-01-07-"))
        self.assertTrue(any("低价值问题样本不足" in note for note in plan.selection_notes))
        self.assertTrue(any("直接删除样本不足" in note for note in plan.selection_notes))


class SamplingRuleTests(unittest.TestCase):
    def test_allocate_by_cycle_uses_largest_remainder(self) -> None:
        allocation = allocate_by_cycle(
            {"a": 20, "b": 16, "c": 18, "d": 2, "e": 2, "f": 0}, 40
        )
        self.assertEqual(sum(allocation.values()), 40)
        self.assertEqual(allocation["a"], 14)
        self.assertEqual(allocation["c"], 13)
        self.assertEqual(allocation["b"], 11)
        self.assertEqual(allocation["d"], 1)
        self.assertEqual(allocation["e"], 1)
        self.assertEqual(allocation["f"], 0)
        self.assertEqual(allocate_by_cycle({"a": 3}, 10), {"a": 3})
        self.assertEqual(allocate_by_cycle({}, 10), {})

    def test_select_cycle_matched_prefers_partial_then_volume(self) -> None:
        def candidate(
            issue_id: str, volume: str, *, partial: bool, order: int
        ) -> MatchedCandidate:
            return MatchedCandidate(
                issue_id=issue_id,
                standard_question=f"问法{issue_id}",
                category="其他便民服务",
                original_questions=(f"问法{issue_id}",),
                inquiry_count=volume,
                merged_inquiry_count=Decimal(volume),
                first_seen_order=order,
                disposition=IssueDisposition.HIGH_FREQUENCY.value,
                old_ai_status="旧AI已给出候选",
                old_ai_reference_orders=(1,),
                has_partial_reference=partial,
            )

        candidates = (
            candidate("i1", "1", partial=True, order=1),
            candidate("i2", "50", partial=False, order=2),
            candidate("i3", "30", partial=False, order=3),
        )
        picked = select_cycle_matched(candidates, 2)
        self.assertEqual([item.issue_id for item in picked], ["i1", "i2"])
        self.assertEqual(select_cycle_matched(candidates, 0), [])
        self.assertEqual(len(select_cycle_matched(candidates, 9)), 3)

    def _snapshot(self, period: str, counts: dict) -> CycleSnapshot:
        groups = {}
        index = 0
        for disposition, count in counts.items():
            for _ in range(count):
                index += 1
                issue_id = f"{period}-issue-{index}"
                groups[issue_id] = group(
                    issue_id,
                    f"{period} 咨询 {index}",
                    disposition=disposition,
                    inquiry_count=str(count),
                    first_seen_order=index,
                )
        items = ()
        return CycleSnapshot(
            period=period,
            snapshot_id=snapshot_id(period, items),
            client="同仁医院",
            start_date=None,
            end_date=None,
            cycle_status="confirmed",
            confirmed_at=None,
            content_sha256="c" * 64,
            items=items,
            groups=groups,
            old_ai_reference={},
            matched_issue_ids=frozenset(),
            source_files=(),
        )

    def test_extra_selection_takes_one_per_cycle_per_category(self) -> None:
        snapshots = (
            self._snapshot(
                "P1",
                {
                    IssueDisposition.MANUAL_REVIEW: 2,
                    IssueDisposition.LOW_VALUE: 1,
                    IssueDisposition.DELETE: 1,
                },
            ),
            self._snapshot(
                "P2",
                {
                    IssueDisposition.MANUAL_REVIEW: 1,
                    IssueDisposition.LOW_VALUE: 1,
                    IssueDisposition.DELETE: 1,
                },
            ),
        )
        issues, notes = select_extra_issues(snapshots, 2)

        self.assertEqual(len(issues), 6)
        self.assertEqual(notes, [])
        for disposition in (
            IssueDisposition.MANUAL_REVIEW,
            IssueDisposition.LOW_VALUE,
            IssueDisposition.DELETE,
        ):
            picked = [item for item in issues if item.disposition == disposition.value]
            self.assertEqual(len(picked), 2)
            self.assertEqual({item.period for item in picked}, {"P1", "P2"})
            self.assertTrue(all("第1轮" in item.selection_note for item in picked))

    def test_extra_selection_fills_from_other_cycles_and_reports_shortfall(self) -> None:
        snapshots = (
            self._snapshot(
                "P1",
                {IssueDisposition.MANUAL_REVIEW: 1, IssueDisposition.DELETE: 1},
            ),
            self._snapshot(
                "P2",
                {IssueDisposition.MANUAL_REVIEW: 2},
            ),
        )
        issues, notes = select_extra_issues(snapshots, 3)

        manual = [
            item
            for item in issues
            if item.disposition == IssueDisposition.MANUAL_REVIEW.value
        ]
        self.assertEqual(len(manual), 3)
        rounds = sorted(
            int(item.selection_note.split("第")[1].split("轮")[0]) for item in manual
        )
        self.assertEqual(rounds, [1, 1, 2])
        self.assertTrue(
            any("从其余周期同类问题继续补充" in item.selection_note for item in manual)
        )
        delete = [
            item for item in issues if item.disposition == IssueDisposition.DELETE.value
        ]
        self.assertEqual(len(delete), 1)
        self.assertTrue(any("直接删除样本不足" in note for note in notes))
        self.assertTrue(any("低价值问题样本不足" in note for note in notes))


class WorkbookTests(unittest.TestCase):
    def test_workbook_contains_expected_sheets_and_blank_manual_columns(self) -> None:
        plan = synthetic_plan()
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "annotation.xlsx"
            write_review_workbook(path, plan)
            workbook = load_workbook(path, read_only=True, data_only=True)
            try:
                self.assertEqual(
                    workbook.sheetnames,
                    [
                        SHEET_INSTRUCTIONS,
                        SHEET_REVIEW,
                        SHEET_CANDIDATES,
                        SHEET_KNOWLEDGE,
                        SHEET_SNAPSHOTS,
                    ],
                )
                review = workbook[SHEET_REVIEW]
                header = [cell.value for cell in next(review.iter_rows(max_row=1))]
                self.assertEqual(tuple(header), REVIEW_HEADERS)
                manual_positions = [REVIEW_HEADERS.index(name) for name in (
                    COLUMN_STATUS, COLUMN_ORDERS, COLUMN_NOTE, COLUMN_REVIEWER, COLUMN_DATE
                )]
                rows = list(review.iter_rows(min_row=2, values_only=True))
                self.assertEqual(len(rows), len(plan.issues))
                for row in rows:
                    for position in manual_positions:
                        self.assertIn(row[position], (None, ""))
                knowledge = workbook[SHEET_KNOWLEDGE]
                self.assertEqual(
                    tuple(cell.value for cell in next(knowledge.iter_rows(max_row=1))),
                    KNOWLEDGE_HEADERS,
                )
                self.assertEqual(knowledge.max_row - 1, len(plan.snapshots[0].items))
                candidates = workbook[SHEET_CANDIDATES]
                self.assertEqual(
                    tuple(cell.value for cell in next(candidates.iter_rows(max_row=1))),
                    CANDIDATE_HEADERS,
                )
                snapshots = workbook[SHEET_SNAPSHOTS]
                self.assertEqual(
                    tuple(cell.value for cell in next(snapshots.iter_rows(max_row=1))),
                    SNAPSHOT_HEADERS,
                )
            finally:
                workbook.close()

            annotations, warnings = read_annotations(path)
            self.assertEqual(warnings, [])
            self.assertEqual(len(annotations), len(plan.issues))
            for entry in annotations.values():
                self.assertEqual(entry["status"], "")

    def test_filled_manual_columns_are_parsed(self) -> None:
        plan = synthetic_plan()
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "annotation.xlsx"
            write_review_workbook(path, plan)
            workbook = load_workbook(path)
            sheet = workbook[SHEET_REVIEW]
            status_column = REVIEW_HEADERS.index(COLUMN_STATUS) + 1
            orders_column = REVIEW_HEADERS.index(COLUMN_ORDERS) + 1
            note_column = REVIEW_HEADERS.index(COLUMN_NOTE) + 1
            sheet.cell(row=2, column=status_column, value=STATUS_COMPLETE)
            sheet.cell(row=2, column=orders_column, value="0")
            sheet.cell(row=2, column=note_column, value="首条人工标注")
            sheet.cell(row=3, column=status_column, value=STATUS_PARTIAL)
            sheet.cell(row=3, column=orders_column, value="1、2")
            sheet.cell(row=4, column=status_column, value=STATUS_NONE)
            workbook.save(path)
            workbook.close()

            annotations, warnings = read_annotations(path)

        self.assertEqual(warnings, [])
        first = annotations[(plan.issues[0].period, plan.issues[0].issue_id)]
        self.assertEqual(first["status"], STATUS_COMPLETE)
        self.assertEqual(first["orders"], (0,))
        self.assertEqual(first["note"], "首条人工标注")
        second = annotations[(plan.issues[1].period, plan.issues[1].issue_id)]
        self.assertEqual(second["orders"], (1, 2))
        third = annotations[(plan.issues[2].period, plan.issues[2].issue_id)]
        self.assertEqual(third["status"], STATUS_NONE)
        self.assertEqual(third["orders"], ())


class ManifestTests(unittest.TestCase):
    def test_manifest_round_trip_keeps_items_and_issues(self) -> None:
        plan = synthetic_plan()
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "snapshots.json"
            write_snapshot_manifest(path, plan)
            reloaded = load_snapshot_manifest(path)
            self.assertEqual(len(reloaded.snapshots), 1)
            self.assertEqual(
                len(reloaded.snapshots[0].items), len(plan.snapshots[0].items)
            )
            self.assertEqual(reloaded.snapshots[0].snapshot_id, plan.snapshots[0].snapshot_id)
            self.assertEqual(len(reloaded.issues), len(plan.issues))
            # Retrieval must work from the manifest alone (no live cycle data).
            issue = reloaded.issues[0]
            result = retrieve_for_issue(reloaded, issue, build_indexes(reloaded))
            self.assertTrue(result.candidates)


class OverwriteGuardTests(unittest.TestCase):
    def test_missing_target_is_allowed(self) -> None:
        with TemporaryDirectory() as tmp:
            allowed, message = overwrite_guard(Path(tmp) / "annotation.xlsx")
        self.assertTrue(allowed)
        self.assertIn("不存在", message)

    def test_blank_workbook_can_be_overwritten(self) -> None:
        plan = synthetic_plan()
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "annotation.xlsx"
            write_review_workbook(path, plan)
            self.assertEqual(count_manual_annotations(path), 0)
            allowed, message = overwrite_guard(path)
        self.assertTrue(allowed)
        self.assertIn("没有人工填写内容", message)

    def test_filled_workbook_is_protected_unless_forced(self) -> None:
        plan = synthetic_plan()
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "annotation.xlsx"
            write_review_workbook(path, plan)
            workbook = load_workbook(path)
            sheet = workbook[SHEET_REVIEW]
            sheet.cell(
                row=2,
                column=REVIEW_HEADERS.index(COLUMN_NOTE) + 1,
                value="只填备注也算人工输入",
            )
            workbook.save(path)
            workbook.close()

            self.assertEqual(count_manual_annotations(path), 1)
            allowed, message = overwrite_guard(path)
            forced_allowed, forced_message = overwrite_guard(path, force=True)

        self.assertFalse(allowed)
        self.assertIn("已停止生成", message)
        self.assertTrue(forced_allowed)
        self.assertIn("备份", forced_message)

    def test_status_or_orders_also_count_as_manual_input(self) -> None:
        plan = synthetic_plan()
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "annotation.xlsx"
            write_review_workbook(path, plan)
            workbook = load_workbook(path)
            sheet = workbook[SHEET_REVIEW]
            sheet.cell(
                row=2, column=REVIEW_HEADERS.index(COLUMN_STATUS) + 1, value=STATUS_NONE
            )
            sheet.cell(row=3, column=REVIEW_HEADERS.index(COLUMN_ORDERS) + 1, value="0,1")
            workbook.save(path)
            workbook.close()
            self.assertEqual(count_manual_annotations(path), 2)
            allowed, _ = overwrite_guard(path)
        self.assertFalse(allowed)


class EvaluateTests(unittest.TestCase):
    def _annotations(self, plan: ReviewPlan) -> dict:
        return {
            (plan.issues[0].period, "issue-1"): {"status": STATUS_COMPLETE, "orders": (0,)},
            (plan.issues[0].period, "issue-2"): {"status": STATUS_PARTIAL, "orders": (1, 2)},
            (plan.issues[0].period, "issue-3"): {"status": STATUS_NONE, "orders": ()},
            (plan.issues[0].period, "issue-4"): {"status": STATUS_UNKNOWN, "orders": ()},
            (plan.issues[0].period, "issue-5"): {"status": STATUS_COMPLETE, "orders": (35,)},
        }

    def test_metrics_follow_human_labels(self) -> None:
        plan = synthetic_plan()
        report = evaluate(plan, self._annotations(plan), rank_sizes=(16, 30, 50))

        self.assertEqual(report["status"], "已完成标注")
        counts = report["counts"]
        self.assertEqual(counts["rows"], 5)
        self.assertEqual(counts["labeled"], 5)
        self.assertEqual(counts["byStatus"][STATUS_UNKNOWN], 1)
        self.assertEqual(counts["uncoveredWithOldReferenceInTop50"], 1)
        # denominator excludes 未覆盖 and 无法判断
        self.assertEqual(counts["recallDenominator"], 3)
        self.assertEqual(report["issueRecall"]["16"]["hits"], 2)
        self.assertEqual(report["issueRecall"]["30"]["hits"], 2)
        self.assertEqual(report["issueRecall"]["50"]["hits"], 3)
        self.assertEqual(report["statusRecall"][STATUS_COMPLETE]["denominator"], 2)
        self.assertEqual(report["statusRecall"][STATUS_COMPLETE]["hits"]["16"], 1)
        self.assertEqual(report["statusRecall"][STATUS_PARTIAL]["hits"]["16"], 1)
        # confirmed FAQ level: 0, 1, 2, 35
        self.assertEqual(report["faqRecall"]["16"]["confirmedFaqTotal"], 4)
        self.assertEqual(report["faqRecall"]["16"]["hits"], 3)
        self.assertEqual(report["faqRecall"]["50"]["hits"], 4)
        self.assertEqual(report["misses"], [])
        self.assertGreaterEqual(report["channelContribution"].get("question", 0), 3)
        self.assertEqual(report["channelContribution"].get("weak_only"), 1)

    def test_issue_5_hits_top50_only(self) -> None:
        plan = synthetic_plan()
        report = evaluate(plan, self._annotations(plan), rank_sizes=(16, 30, 50))
        self.assertEqual(report["issueRecall"]["50"]["hits"] - report["issueRecall"]["30"]["hits"], 1)

    def test_unlabeled_report_says_pending(self) -> None:
        plan = synthetic_plan()
        report = evaluate(plan, {}, rank_sizes=(16, 30, 50))
        self.assertEqual(report["status"], "待标注")
        self.assertEqual(report["counts"]["labeled"], 0)
        self.assertIsNone(report["issueRecall"]["16"])
        self.assertEqual(report["statusRecall"], {})
        markdown = evaluation_markdown(report)
        self.assertIn("待标注", markdown)
        self.assertNotIn("%", markdown)

    def test_unknown_order_is_reported_and_excluded(self) -> None:
        plan = synthetic_plan()
        annotations = {
            (plan.issues[0].period, "issue-1"): {"status": STATUS_COMPLETE, "orders": (999,)}
        }
        report = evaluate(plan, annotations, rank_sizes=(16, 30, 50))
        self.assertTrue(any("999" in message for message in report["validation"]))
        self.assertEqual(report["counts"]["recallDenominator"], 0)
        self.assertIsNone(report["issueRecall"]["16"]["recall"])

    def test_markdown_lists_misses_when_present(self) -> None:
        plan = synthetic_plan(filler_count=60)
        annotations = self._annotations(plan)
        annotations[(plan.issues[0].period, "issue-1")] = {
            "status": STATUS_COMPLETE,
            "orders": (55,),
        }
        report = evaluate(plan, annotations, rank_sizes=(16, 30, 50))
        markdown = evaluation_markdown(report)
        self.assertIn("真正漏召回", markdown)
        self.assertTrue(report["misses"])
        self.assertIn(report["misses"][0]["reasonCode"], {"ZERO_HIT", "RANKED_OUTSIDE_50"})


if __name__ == "__main__":
    unittest.main()
