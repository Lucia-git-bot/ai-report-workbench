"""Compare saved GPT knowledge matches with deterministic local retrieval.

This script is read-only.  It never invokes an AI provider and never writes report
cycle artifacts.
"""

from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.services.knowledge_candidate_retriever import (  # noqa: E402
    KnowledgeCandidateRetriever,
    LocalRetrievalSettings,
)
from app.services.unknown_issue_processor import (  # noqa: E402
    GroupedIssue,
    IssueDisposition,
    KnowledgeBaseItem,
    SourceUnknownIssue,
)


def _issue(value: dict) -> GroupedIssue:
    rows = tuple(
        SourceUnknownIssue(
            excel_row=int(row["excelRow"]),
            source_order=int(row["sourceOrder"]),
            question=str(row["question"]),
            inquiry_count=Decimal(str(row["inquiryCount"])),
            inquiry_time=row.get("inquiryTime"),
            session_id=str(row.get("sessionId", "")),
        )
        for row in value["sourceRows"]
    )
    return GroupedIssue(
        issue_id=str(value["issueId"]),
        source_rows=rows,
        disposition=IssueDisposition(str(value["disposition"])),
        standard_question=str(value.get("standardQuestion", "")),
        category=str(value.get("category", "")),
        reason=str(value.get("reason", "")),
        manual_confirmation_point=str(value.get("manualConfirmationPoint", "")),
        merged_inquiry_count=Decimal(str(value["mergedInquiryCount"])),
        original_question_count=int(value["originalQuestionCount"]),
        first_seen_order=int(value["firstSeenOrder"]),
        frequency_rank=value.get("frequencyRank"),
    )


def _knowledge(value: dict) -> KnowledgeBaseItem:
    return KnowledgeBaseItem(
        excel_row=int(value["excelRow"]),
        source_order=int(value["sourceOrder"]),
        question=str(value["question"]),
        answer=str(value["answer"]),
        category=value.get("category"),
        keywords=value.get("keywords"),
    )


def _paths(inputs: list[str]) -> list[Path]:
    roots = [Path(value) for value in inputs] if inputs else [PROJECT_ROOT / "data" / "report_cycles"]
    paths: set[Path] = set()
    for root in roots:
        if root.is_file():
            paths.add(root.resolve())
        elif root.is_dir():
            paths.update(path.resolve() for path in root.rglob("unknown-issue.json"))
    return sorted(paths)


def audit(path: Path, *, limit: int) -> dict:
    unknown = json.loads(path.read_text(encoding="utf-8"))["unknownIssues"]
    groups = {
        value["issueId"]: _issue(value)
        for value in unknown["classification"]["allGroups"]
    }
    knowledge = tuple(_knowledge(value) for value in unknown["knowledgeBase"]["items"])
    retriever = KnowledgeCandidateRetriever(LocalRetrievalSettings(limit=limit))
    issues: list[dict] = []
    top1_hits = 0
    top3_hits = 0
    top3_total = 0
    top3_group_hits = 0
    for match in unknown["knowledgeMatches"]:
        old_orders = [
            candidate["knowledgeItem"]["sourceOrder"]
            for candidate in match["candidates"]
            if candidate.get("knowledgeItem") is not None
        ][:3]
        result = retriever.retrieve(groups[match["issueId"]], knowledge)
        ranks = {
            score.item.source_order: rank
            for rank, score in enumerate(result.scores, start=1)
        }
        details = {score.item.source_order: score for score in result.scores}
        old_details = []
        for order in old_orders:
            score = details[order]
            old_details.append(
                {
                    "source_order": order,
                    "local_rank": ranks[order],
                    "in_top_n": ranks[order] <= limit,
                    "total_score": round(score.total_score, 8),
                    "channel_ranks": dict(score.channel_ranks),
                    "channel_scores": {
                        key: round(value, 8)
                        for key, value in score.channel_scores.items()
                    },
                }
            )
        top1_hit = not old_orders or ranks[old_orders[0]] <= limit
        top3_all = all(ranks[order] <= limit for order in old_orders)
        top1_hits += int(top1_hit)
        top3_group_hits += int(top3_all)
        top3_hits += sum(ranks[order] <= limit for order in old_orders)
        top3_total += len(old_orders)
        issues.append(
            {
                "issue_id": match["issueId"],
                "standard_question": groups[match["issueId"]].standard_question,
                "old_top1_source_order": old_orders[0] if old_orders else None,
                "old_top1_local_rank": ranks[old_orders[0]] if old_orders else None,
                "old_top3_all_in_top_n": top3_all,
                "missing_source_orders": [
                    order for order in old_orders if ranks[order] > limit
                ],
                "old_candidates": old_details,
            }
        )
    group_count = len(issues)
    return {
        "path": str(path),
        "period": path.parent.name,
        "limit": limit,
        "issue_count": group_count,
        "top1_hits": top1_hits,
        "top1_recall_at_n": top1_hits / group_count if group_count else 1.0,
        "top3_item_hits": top3_hits,
        "top3_item_total": top3_total,
        "top3_recall_at_n": top3_hits / top3_total if top3_total else 1.0,
        "top3_complete_groups": top3_group_hits,
        "top3_group_recall_at_n": top3_group_hits / group_count if group_count else 1.0,
        "issues": issues,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", help="周期JSON文件或包含周期文件的目录")
    parser.add_argument("--limit", type=int, default=30)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args()
    results = [audit(path, limit=args.limit) for path in _paths(args.paths)]
    if args.as_json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return 0

    total_groups = sum(result["issue_count"] for result in results)
    total_top1 = sum(result["top1_hits"] for result in results)
    total_top3_hits = sum(result["top3_item_hits"] for result in results)
    total_top3 = sum(result["top3_item_total"] for result in results)
    for result in results:
        print(
            f'{result["period"]}: Top1 Recall@{args.limit} '
            f'{result["top1_hits"]}/{result["issue_count"]} '
            f'({result["top1_recall_at_n"]:.2%}), Top3 Recall@{args.limit} '
            f'{result["top3_item_hits"]}/{result["top3_item_total"]} '
            f'({result["top3_recall_at_n"]:.2%})'
        )
        for issue in result["issues"]:
            print(
                f'  {issue["issue_id"]} | {issue["standard_question"]} | '
                f'old_top1={issue["old_top1_source_order"]} '
                f'local_rank={issue["old_top1_local_rank"]} '
                f'top3_all={issue["old_top3_all_in_top_n"]} '
                f'missing={issue["missing_source_orders"]}'
            )
            if issue["missing_source_orders"]:
                for candidate in issue["old_candidates"]:
                    if not candidate["in_top_n"]:
                        print(
                            "    missed "
                            f'source_order={candidate["source_order"]} '
                            f'rank={candidate["local_rank"]} '
                            f'channels={candidate["channel_ranks"]} '
                            f'score={candidate["total_score"]}'
                        )
    print(
        f"OVERALL: Top1 Recall@{args.limit} {total_top1}/{total_groups} "
        f"({total_top1 / total_groups if total_groups else 1:.2%}), "
        f"Top3 Recall@{args.limit} {total_top3_hits}/{total_top3} "
        f"({total_top3_hits / total_top3 if total_top3 else 1:.2%})"
    )
    return 0 if total_top1 == total_groups and total_top3_hits == total_top3 else 2


if __name__ == "__main__":
    raise SystemExit(main())

