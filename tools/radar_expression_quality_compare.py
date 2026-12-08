"""Compare a locked course cohort with offline, deidentified rubric decisions.

Run from the repository root with python -m tools.radar_expression_quality_compare.
Inputs are local JSON. This tool neither connects to a database nor publishes scores.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from tools.radar_expression_quality import CHANNELS, RUBRIC_VERSION, score_enrollment, score_work


def keyed(rows, key):
    result = {}
    for row in rows:
        value = row[key]
        if not isinstance(value, str) or not value or value in result:
            raise ValueError(f"Missing or duplicated {key}: {value!r}")
        result[value] = row
    return result


def compare(index, decisions, independence):
    enrollments = keyed(index["enrollments"], "enrollment_id")
    works = keyed(index["works"], "work_id")
    reviews = keyed(decisions, "work_id")
    links = keyed(independence, "work_id")
    if works.keys() != reviews.keys() or not links.keys() <= works.keys():
        raise ValueError("The review set must match the extracted works")
    by_enrollment = defaultdict(list)
    distribution = defaultdict(Counter)
    for work_id, work in works.items():
        review = reviews[work_id]
        if work["enrollment_id"] not in enrollments or work["channel"] not in CHANNELS:
            raise ValueError(f"Invalid work scope: {work_id}")
        if review["channel"] != work["channel"]:
            raise ValueError(f"Review channel differs: {work_id}")
        tier = score_work(review)
        distribution[work["channel"]]["unrated" if tier is None else str(tier)] += 1
        by_enrollment[work["enrollment_id"]].append(work_id)

    results = []
    for enrollment_id, enrollment in sorted(enrollments.items()):
        ids = sorted(by_enrollment[enrollment_id])
        if not ids or len(ids) != enrollment["published_count"]:
            raise ValueError(f"Published count differs: {enrollment_id}")
        rated = [i for i in ids if score_work(reviews[i]) is not None]
        if len(rated) >= 2 and not set(rated) <= links.keys():
            raise ValueError(f"Verify independence for all rated works in {enrollment_id}")
        equivalents = {}
        items = []
        for i in ids:
            unit = works[i]
            link = links.get(i)
            independent = None
            if link:
                if not str(link.get("reason") or "").strip():
                    raise ValueError(f"Missing independence rationale: {i}")
                independent = link["independent_id"]
            elif i in rated:
                independent = unit["occasion_id"]
            if i in rated and independent:
                for key in ("occasion_id", "text_equivalence"):
                    equivalent = unit.get(key)
                    if equivalent and equivalents.setdefault((key, equivalent), independent) != independent:
                        raise ValueError(f"One contribution credited on two occasions: {enrollment_id}")
            items.append(dict(reviews[i], enrollment_id=enrollment_id, independent_id=independent))
        outcome = score_enrollment(items)
        old = enrollment["old_score"]
        if type(old) is not int or not 0 <= old <= 100:
            raise ValueError(f"Invalid old reference in locked cohort: {enrollment_id}")
        results.append({
            "enrollment_id": enrollment_id, "course_id": enrollment["course_id"],
            "course_name": enrollment["course_name"], "old_score": old, **outcome,
            "difference": None if outcome["score"] is None else outcome["score"] - old,
            "works": [{"work_id": i, "channel": works[i]["channel"], "tier": score_work(reviews[i]),
                       "indicator": reviews[i]["indicator"]} for i in ids],
        })
    return {"version": RUBRIC_VERSION, "enrollments": results, "channel_tiers": dict(distribution)}


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def enrollment_table(result):
    labels = {"ai": "AI", "group": "小组", "reply": "研讨"}
    states = {"repeated_demonstration": "可比较", "provisional": "待补充独立作品",
              "no_assessable_work": "现有作品无法定档"}
    rows = sorted(result["enrollments"], key=lambda row: (row["course_id"], row["enrollment_id"]))
    lines = [
        "# 互动表达试评分逐条对照", "",
        f"共 {len(rows)} 条选课。编号仅用于本次核对。作品列列出每件作品的渠道及观察档，"
        "“待核”表示该件不足以定档。同一话题、重复内容及独立性未能核实的作品不能提供第二次证明。", "",
        "| 教学班 | 课程 | 选课编号 | 旧参考分 | 新试评分 | 差值 | 最高单件观察档 | 独立可定档作品数 | 状态 | 各件作品 |",
        "|---:|---|---|---:|---:|---:|---:|---:|---|---|",
    ]
    for row in rows:
        def value(key):
            return "—" if row[key] is None else str(row[key])
        works = "、".join(labels[work["channel"]] + ("待核" if work["tier"] is None else str(work["tier"]))
                         for work in row["works"])
        lines.append(f"| {row['course_id']} | {row['course_name']} | {row['enrollment_id']} | "
                     f"{row['old_score']} | {value('score')} | {value('difference')} | "
                     f"{value('highest_observed')} | {row['independent_count']} | "
                     f"{states[row['state']]} | {works} |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--reviews", type=Path, nargs="+", required=True,
                        help="Lists of blind primary or adjudicated decisions, one per work")
    parser.add_argument("--independence", type=Path, required=True,
                        help="Reviewed work_id, independent_id (nullable) and reason")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--table", type=Path, help="Markdown table of every selected enrollment")
    args = parser.parse_args()
    result = compare(read(args.index), [row for path in args.reviews for row in read(path)],
                     read(args.independence))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    if args.table:
        args.table.write_text(enrollment_table(result), encoding="utf8")


if __name__ == "__main__":
    main()
