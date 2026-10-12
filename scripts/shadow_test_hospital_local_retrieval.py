"""Shadow test: Tongren local candidate retrieval on real historical runs.

The script is read-only with respect to production data and never calls an AI
provider.  It rebuilds, for every stored 同仁医院 unknown-issue cycle:

* the knowledge-base snapshot that the run actually used
  (``unknownIssues.knowledgeBase.items``), and
* the grouped issues that went through knowledge matching
  (``classification.allGroups`` + ``sourceRows``),

then runs the local retriever and measures whether the FAQ that the production
run selected is inside Top 16 / Top 30.

Label quality is reported explicitly.  The stored payloads contain NO human
confirmed "correct FAQ id"; the available references are AI-produced
(``knowledgeMatches[].candidates`` and ``manualReview[].possibleMatch``).
Their count is therefore a *candidate coverage* metric, not a correctness
metric, and the report says so.

Usage::

    .venv\\Scripts\\python.exe scripts\\shadow_test_hospital_local_retrieval.py
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.services.hospital_knowledge_candidate_retriever import (  # noqa: E402
    HospitalKnowledgeIndex,
    HospitalRetrievalSettings,
)
from app.services.unknown_issue_processor import (  # noqa: E402
    GroupedIssue,
    IssueDisposition,
    KnowledgeBaseItem,
    SourceUnknownIssue,
)

DEFAULT_ROOT = PROJECT_ROOT / "data" / "report_cycles"
DEFAULT_CLIENT_DIR = "同仁医院-9efac606c4"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "work" / "local-retrieval-shadow"
DEFAULT_RANK_SIZES = (16, 30)

LABEL_KINDS = ("ai_primary", "ai_candidate_any", "manual_partial")

LABEL_NOTES = {
    "ai_primary": "生产运行中 AI 评分排序第 1 的 FAQ（非人工正确性标签）",
    "ai_candidate_any": "生产运行中 AI 列出的任一候选 FAQ（非人工正确性标签）",
    "manual_partial": "生产运行中进入“需人工确认”的 possibleMatch FAQ（非人工正确性标签）",
}


def _load_cycles(root: Path, client_dir: str) -> list[tuple[str, Path]]:
    base = root / client_dir
    if not base.is_dir():
        raise SystemExit(f"未找到客户目录：{base}")
    cycles: list[tuple[str, Path]] = []
    for directory in sorted(base.iterdir()):
        payload = directory / "unknown-issue.json"
        if directory.is_dir() and payload.is_file():
            cycles.append((directory.name, payload))
    if not cycles:
        raise SystemExit(f"{base} 下没有 unknown-issue.json")
    return cycles


def _knowledge_items(unknown: Mapping[str, Any]) -> tuple[KnowledgeBaseItem, ...]:
    items = []
    for raw in unknown["knowledgeBase"]["items"]:
        items.append(
            KnowledgeBaseItem(
                excel_row=int(raw.get("excelRow") or 0),
                source_order=int(raw.get("sourceOrder") or 0),
                question=str(raw.get("question") or ""),
                answer=str(raw.get("answer") or ""),
                category=(raw.get("category") or None),
                keywords=(raw.get("keywords") or None),
            )
        )
    return tuple(items)


def _grouped_issues(unknown: Mapping[str, Any]) -> dict[str, GroupedIssue]:
    issues: dict[str, GroupedIssue] = {}
    for raw in unknown["classification"]["allGroups"]:
        rows = tuple(
            SourceUnknownIssue(
                excel_row=int(row.get("excelRow") or 0),
                source_order=int(row.get("sourceOrder") or 0),
                question=str(row.get("question") or ""),
                inquiry_count=Decimal(str(row.get("inquiryCount") or 0)),
                inquiry_time=row.get("inquiryTime"),
                session_id=row.get("sessionId"),
            )
            for row in (raw.get("sourceRows") or [])
        )
        issues[str(raw["issueId"])] = GroupedIssue(
            issue_id=str(raw["issueId"]),
            source_rows=rows,
            disposition=IssueDisposition(raw["disposition"]),
            standard_question=str(raw.get("standardQuestion") or ""),
            category=str(raw.get("category") or ""),
            reason=str(raw.get("reason") or ""),
            manual_confirmation_point=str(raw.get("manualConfirmationPoint") or ""),
            merged_inquiry_count=Decimal(str(raw.get("mergedInquiryCount") or 0)),
            original_question_count=int(raw.get("originalQuestionCount") or len(rows)),
            first_seen_order=int(raw.get("firstSeenOrder") or 0),
            frequency_rank=raw.get("frequencyRank"),
        )
    return issues


def _order_of(candidate: Mapping[str, Any] | None) -> int | None:
    if not isinstance(candidate, Mapping):
        return None
    item = candidate.get("knowledgeItem")
    if not isinstance(item, Mapping):
        return None
    order = item.get("sourceOrder")
    return int(order) if order is not None else None


def _labels(unknown: Mapping[str, Any]) -> dict[str, dict[str, list[int]]]:
    """Weak (AI-produced) reference labels per issue id."""

    labels: dict[str, dict[str, list[int]]] = {}
    for match in unknown.get("knowledgeMatches") or []:
        issue_id = str(match.get("issueId") or "")
        candidates = [
            order
            for order in (_order_of(candidate) for candidate in match.get("candidates") or [])
            if order is not None
        ]
        if not candidates:
            continue
        entry = labels.setdefault(issue_id, {})
        entry["ai_primary"] = [candidates[0]]
        entry["ai_candidate_any"] = sorted(set(candidates))
    for item in unknown.get("manualReview") or []:
        issue_id = str(item.get("issueId") or "")
        order = _order_of(item.get("possibleMatch"))
        if order is None:
            continue
        entry = labels.setdefault(issue_id, {})
        entry["manual_partial"] = [order]
    return labels


def _question_of(items: Mapping[int, KnowledgeBaseItem], order: int) -> str:
    item = items.get(order)
    return item.question if item is not None else ""


def _miss_reason(
    *,
    rank: int | None,
    score: float,
    question_rank: int | None,
    answer_rank: int | None,
    keyword_rank: int | None,
    alias_rank: int | None,
    item_count: int,
) -> tuple[str, str]:
    """Mechanism-level reason for a missed reference FAQ (not a business guess)."""

    if rank is None or score <= 0:
        return (
            "ZERO_HIT",
            "本地零命中：查询与该 FAQ 的问题/答案/关键词/别名没有任何字符 n-gram 重叠，"
            f"该条本地得分为 0（知识库共 {item_count} 条，其名次只是零分条目之间的稳定排序位置"
            f"：第 {rank} 位）。",
        )
    if rank > 30:
        if not question_rank and answer_rank:
            detail = (
                f"命中但排名第 {rank} 位（答案通道第 {answer_rank} 名，问题通道未命中）："
                "FAQ 标准问法与患者问法措辞差异大，主要靠答案正文命中。"
            )
        elif question_rank:
            detail = (
                f"命中但排名第 {rank} 位（问题通道第 {question_rank} 名）："
                "与多条 FAQ 共享通用词，被更高重叠的条目挤出 Top30。"
            )
        elif question_rank or keyword_rank or alias_rank:
            detail = (
                f"命中但排名第 {rank} 位（关键词通道第 {keyword_rank}、别名通道第 {alias_rank}，"
                f"本地得分 {score:.4f}）：仅有弱通道命中。"
            )
        else:
            detail = (
                f"命中但排名第 {rank} 位（本地得分 {score:.4f}）："
                "未进入任何 BM25 通道前 160 名，仅靠问题整体字符重合度（包含关系/相似度）取得弱分。"
            )
        return ("RANKED_OUTSIDE_30", detail)
    if rank > 16:
        return (
            "RANKED_17_TO_30",
            f"命中但在 Top16 之外、Top30 之内（第 {rank} 位），需要 Top30 才能召回。",
        )
    return ("UNEXPECTED", f"排名第 {rank} 位，未按预期进入候选。")


def _recall(counts: Mapping[str, Mapping[str, int]]) -> dict[str, dict[str, float]]:
    result: dict[str, dict[str, float]] = {}
    for kind, buckets in counts.items():
        total = buckets.get("total", 0)
        result[kind] = {
            "samples": total,
            "top16_hits": buckets.get("top16", 0),
            "top30_hits": buckets.get("top30", 0),
            "recall@16": round(buckets.get("top16", 0) / total, 4) if total else 0.0,
            "recall@30": round(buckets.get("top30", 0) / total, 4) if total else 0.0,
        }
    return result


def run_shadow_test(
    root: Path,
    client_dir: str,
    settings: HospitalRetrievalSettings,
    rank_sizes: Sequence[int],
) -> dict[str, Any]:
    cycles_report: list[dict[str, Any]] = []
    totals: dict[str, dict[str, int]] = {
        kind: {"total": 0, "top16": 0, "top30": 0} for kind in LABEL_KINDS
    }
    miss_summary: dict[str, list[dict[str, Any]]] = {}
    all_misses: list[dict[str, Any]] = []
    retrieval_times: list[float] = []
    indexed_records = 0
    evaluated_issues = 0

    for period, payload_path in _load_cycles(root, client_dir):
        payload = json.loads(payload_path.read_text(encoding="utf-8"))
        unknown = payload["unknownIssues"]
        items = _knowledge_items(unknown)
        items_by_order = {item.source_order: item for item in items}
        groups = _grouped_issues(unknown)
        labels = _labels(unknown)
        indexed_records += len(items)

        index_started = time.perf_counter()
        index = HospitalKnowledgeIndex(items, settings=settings)
        index_build_ms = (time.perf_counter() - index_started) * 1000.0

        counts: dict[str, dict[str, int]] = {
            kind: {"total": 0, "top16": 0, "top30": 0} for kind in LABEL_KINDS
        }
        cycle_cases: list[dict[str, Any]] = []
        cycle_times: list[float] = []

        for issue_id, kinds in sorted(labels.items()):
            issue = groups.get(issue_id)
            if issue is None:
                continue
            result = index.retrieve(issue)
            cycle_times.append(result.elapsed_ms)
            retrieval_times.append(result.elapsed_ms)
            evaluated_issues += 1

            for kind, orders in kinds.items():
                if kind not in counts:
                    continue
                # For the "any listed FAQ" label one hit is enough; for the other
                # labels the reference is a single FAQ.
                reference_orders = orders if kind == "ai_candidate_any" else orders[:1]
                if kind == "ai_candidate_any":
                    # Keep the best-ranked listed FAQ as the representative case so a
                    # "miss" really means none of the listed FAQs was recalled.
                    reference_orders = [
                        min(
                            reference_orders,
                            key=lambda order: (
                                result.rank_of(order) is None,
                                result.rank_of(order) or 10**9,
                            ),
                        )
                    ]
                # ai_candidate_any counts as recalled when ANY listed FAQ is inside the rank.
                hits16 = any(result.contains(order, 16) for order in reference_orders)
                hits30 = any(result.contains(order, 30) for order in reference_orders)
                counts[kind]["total"] += 1
                counts[kind]["top16"] += int(hits16)
                counts[kind]["top30"] += int(hits30)
                totals[kind]["total"] += 1
                totals[kind]["top16"] += int(hits16)
                totals[kind]["top30"] += int(hits30)

                # Record one case per reference FAQ with its true rank so both the
                # Top16 and Top30 miss lists can be derived without duplication.
                for order in reference_orders:
                    rank = result.rank_of(order)
                    top1 = result.candidates[0] if result.candidates else None
                    question_rank = None
                    answer_rank = None
                    keyword_rank = None
                    alias_rank = None
                    score = 0.0
                    matched_terms: tuple[str, ...] = ()
                    entry = result.candidate_for(order)
                    if entry is not None:
                        question_rank = entry.channel_ranks.get("question")
                        answer_rank = entry.channel_ranks.get("answer")
                        keyword_rank = entry.channel_ranks.get("keywords")
                        alias_rank = entry.channel_ranks.get("alias_1")
                        score = entry.score
                        matched_terms = entry.matched_terms
                    if rank is not None and rank <= 16:
                        reason_code, reason_text = (
                            "HIT_TOP16",
                            f"命中第 {rank} 位（Top16 内）。",
                        )
                    else:
                        reason_code, reason_text = _miss_reason(
                            rank=rank,
                            score=score,
                            question_rank=question_rank,
                            answer_rank=answer_rank,
                            keyword_rank=keyword_rank,
                            alias_rank=alias_rank,
                            item_count=len(items),
                        )
                    cycle_cases.append({
                        "period": period,
                        "issue_id": issue_id,
                        "standard_question": issue.standard_question,
                        "original_questions": list(issue.original_questions),
                        "label_kind": kind,
                        "label_source_order": order,
                        "label_excel_row": items_by_order[order].excel_row
                        if order in items_by_order
                        else None,
                        "label_question": _question_of(items_by_order, order),
                        "label_rank": rank,
                        "label_score": round(score, 4),
                        "label_matched_terms": list(matched_terms),
                        "question_channel_rank": question_rank,
                        "answer_channel_rank": answer_rank,
                        "top1_source_order": top1.source_order if top1 else None,
                        "top1_question": top1.item.question if top1 else "",
                        "top1_score": round(top1.score, 4) if top1 else None,
                        "top1_evidence": top1.evidence_text() if top1 else "",
                        "reason_code": reason_code,
                        "reason": reason_text,
                    })

        def _is_miss(case: Mapping[str, Any], size: int) -> bool:
            rank = case["label_rank"]
            return rank is None or rank > size

        cycle_misses = [case for case in cycle_cases if _is_miss(case, 30)]
        for case in cycle_cases:
            if _is_miss(case, 30):
                all_misses.append(case)
                miss_summary.setdefault(case["reason_code"], []).append(case)

        cycles_report.append(
            {
                "period": period,
                "knowledge_items_indexed": len(items),
                "groups_total": len(groups),
                "groups_with_label": len(labels),
                "evaluated_issues": len(labels),
                "index_build_ms": round(index_build_ms, 3),
                "retrieval_ms": {
                    "mean": round(statistics.fmean(cycle_times), 3) if cycle_times else 0.0,
                    "max": round(max(cycle_times), 3) if cycle_times else 0.0,
                    "total": round(sum(cycle_times), 3),
                },
                "recall": _recall(counts),
                "misses_top16": [case for case in cycle_cases if _is_miss(case, 16)],
                "misses_top30": cycle_misses,
            }
        )

    return {
        "label_disclaimer": (
            "历史产物中没有人工确认的正确 FAQ 编号；本报告使用生产运行里 AI 选出的 FAQ 作为参考标签，"
            "因此只能说明“本地候选是否覆盖当前生产链路所选 FAQ”，不能作为正确召回率。"
        ),
        "label_notes": LABEL_NOTES,
        "rank_sizes": list(rank_sizes),
        "totals": {
            "cycles": len(cycles_report),
            "knowledge_items_indexed": indexed_records,
            "evaluated_issues": evaluated_issues,
            "recall": _recall(totals),
            "retrieval_ms": {
                "mean": round(statistics.fmean(retrieval_times), 3)
                if retrieval_times
                else 0.0,
                "median": round(statistics.median(retrieval_times), 3)
                if retrieval_times
                else 0.0,
                "max": round(max(retrieval_times), 3) if retrieval_times else 0.0,
                "total": round(sum(retrieval_times), 3),
            },
            "misses": len(all_misses),
            "miss_reason_note": (
                "原因由检索内部证据推导（零命中 / 排名超界 / 仅答案通道命中），"
                "业务层为何措辞不一致仍需人工确认。"
            ),
        },
        "miss_summary": [
            {
                "reason_code": code,
                "count": len(entries),
                "examples": [entry["label_question"] for entry in entries[:3]],
            }
            for code, entries in sorted(
                miss_summary.items(), key=lambda pair: -len(pair[1])
            )
        ],
        "cycles": cycles_report,
    }


def _markdown(report: Mapping[str, Any]) -> str:
    lines: list[str] = []
    lines.append("# 同仁医院本地候选检索影子测试")
    lines.append("")
    lines.append(f"> {report['label_disclaimer']}")
    lines.append("")
    lines.append("## 总体")
    lines.append("")
    totals = report["totals"]
    lines.append(f"- 周期数：{totals['cycles']}")
    lines.append(f"- 参与索引的知识库记录数（各周期求和）：{totals['knowledge_items_indexed']}")
    lines.append(f"- 可评估问题样本数：{totals['evaluated_issues']}")
    lines.append(
        f"- 单条问题检索耗时（ms）：均值 {totals['retrieval_ms']['mean']} / "
        f"中位 {totals['retrieval_ms']['median']} / 最大 {totals['retrieval_ms']['max']}"
    )
    lines.append(f"- Top30 之外漏召回案例数：{totals['misses']}")
    lines.append("")
    lines.append("| 参考标签 | 样本数 | Top16 命中 | Top30 命中 | Top16 覆盖率 | Top30 覆盖率 |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for kind, stats in totals["recall"].items():
        lines.append(
            f"| {kind} | {stats['samples']} | {stats['top16_hits']} | {stats['top30_hits']} | "
            f"{stats['recall@16']:.2%} | {stats['recall@30']:.2%} |"
        )
    lines.append("")
    lines.append("## 各周期")
    lines.append("")
    lines.append("| 周期 | 知识库条数 | 分组数 | 评估样本 | 建索引(ms) | 单条检索均值(ms) | Top16 | Top30 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for cycle in report["cycles"]:
        recall = cycle["recall"]["ai_primary"]
        lines.append(
            f"| {cycle['period']} | {cycle['knowledge_items_indexed']} | {cycle['groups_total']} | "
            f"{cycle['evaluated_issues']} | {cycle['index_build_ms']} | {cycle['retrieval_ms']['mean']} | "
            f"{recall['recall@16']:.2%} | {recall['recall@30']:.2%} |"
        )
    lines.append("")
    lines.append("## 漏召回原因分布（Top30 之外）")
    lines.append("")
    for item in report["miss_summary"]:
        lines.append(f"- {item['reason_code']}：{item['count']} 例")
    lines.append("")
    lines.append("## 漏召回明细（Top30 之外）")
    lines.append("")
    lines.append("| 周期 | 标准问法 | 标签 | 参考FAQ | 排名 | 原因 |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for cycle in report["cycles"]:
        for miss in cycle["misses_top30"]:
            question = miss["label_question"].replace("|", "/")[:60]
            reason = miss["reason"].replace("|", "/")
            lines.append(
                f"| {miss['period']} | {miss['standard_question'][:40]} | {miss['label_kind']} | "
                f"{question} | {miss['label_rank']} | {reason} |"
            )
    lines.append("")
    lines.append("## 仅落在 Top17–Top30 的案例（Top16 漏召、Top30 可召）")
    lines.append("")
    lines.append("| 周期 | 标准问法 | 标签 | 参考FAQ | 排名 | 原因 |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for cycle in report["cycles"]:
        for miss in cycle["misses_top16"]:
            if miss["label_rank"] is None or miss["label_rank"] > 30:
                continue
            question = miss["label_question"].replace("|", "/")[:60]
            reason = miss["reason"].replace("|", "/")
            lines.append(
                f"| {miss['period']} | {miss['standard_question'][:40]} | {miss['label_kind']} | "
                f"{question} | {miss['label_rank']} | {reason} |"
            )
    lines.append("")
    return "\n".join(lines)


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Tongren local retrieval shadow test")
    parser.add_argument("--root", default=str(DEFAULT_ROOT))
    parser.add_argument("--client-dir", default=DEFAULT_CLIENT_DIR)
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR))
    parser.add_argument("--ranks", default=",".join(str(size) for size in DEFAULT_RANK_SIZES))
    args = parser.parse_args(list(argv) if argv is not None else None)

    rank_sizes = tuple(int(value) for value in args.ranks.split(",") if value.strip())
    settings = HospitalRetrievalSettings(rank_sizes=rank_sizes)
    report = run_shadow_test(Path(args.root), args.client_dir, settings, rank_sizes)

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (output_dir / "report.md").write_text(_markdown(report), encoding="utf-8")

    totals = report["totals"]
    print(
        "cycles={cycles} items={items} samples={samples} misses={misses}".format(
            cycles=totals["cycles"],
            items=totals["knowledge_items_indexed"],
            samples=totals["evaluated_issues"],
            misses=totals["misses"],
        )
    )
    for kind, stats in totals["recall"].items():
        print(
            "{kind}: samples={samples} top16={r16:.2%} top30={r30:.2%}".format(
                kind=kind,
                samples=stats["samples"],
                r16=stats["recall@16"],
                r30=stats["recall@30"],
            )
        )
    print(f"report: {output_dir / 'report.json'}")
    print(f"markdown: {output_dir / 'report.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
