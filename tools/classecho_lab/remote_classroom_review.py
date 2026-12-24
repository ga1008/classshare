"""G09. Summarize anonymous, approved two-lesson observations, never infer real signoff."""

import argparse
import csv
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import median

COLUMNS = ["task", "lesson", "method", "order", "seconds", "looks", "management", "rework"]
TASKS = ("计时", "提示", "抽答", "出题", "复习")


def summarize(rows):
    grouped = defaultdict(list)
    for i, row in enumerate(rows, 2):
        try:
            task, lesson, method, order = (row[k] for k in COLUMNS[:4])
            seconds = float(row["seconds"])
            looks, management, rework = (int(row[k]) for k in COLUMNS[5:])
            if (
                set(row) != set(COLUMNS)
                or task not in TASKS
                or lesson not in ("1", "2")
                or order not in ("1", "2")
                or method not in ("手动", "助教")
                or not math.isfinite(seconds)
                or seconds <= 0
                or looks < 0
                or management not in (0, 1)
                or rework not in (0, 1)
            ):
                raise ValueError
        except (ValueError, KeyError, TypeError) as e:
            raise ValueError(f"第 {i} 行格式有误，仅允许匿名观察字段") from e
        grouped[task, method].append((lesson, order, seconds, looks, management, rework))
    report = {}
    for task in TASKS:
        manual, aided = (grouped[task, m] for m in ("手动", "助教"))
        result = report[task] = {"手动次数": len(manual), "助教次数": len(aided), "结论": "样本待补充"}
        if min(len(manual), len(aided)) < 20:
            continue
        orders = [{(x[0], x[1]) for x in group} for group in [manual, aided]]
        if (
            not all(x in ({("1", "1"), ("2", "2")}, {("1", "2"), ("2", "1")}) for x in orders)
            or orders[0] == orders[1]
        ):
            result["结论"] = "待核对两节课的交叉顺序"
            continue
        times, looks = ([median(x[k] for x in group) for group in [manual, aided]] for k in (2, 3))
        management = sum(x[4] for x in aided) / len(aided)
        rework = sum(x[5] for x in aided) / len(aided)
        saved = any(before > 0 and after <= 0.75 * before for before, after in (times, looks))
        ok = (
            saved
            and all(after <= before for before, after in (times, looks))
            and management <= 0.1
            and rework <= 0.05
        )
        result.update(
            {
                "秒数中位数": times,
                "看屏次数中位数": looks,
                "免管理比例": 1 - management,
                "返工比例": rework,
                "结论": "数值达标，待复核教学效果" if ok else "数值未达标",
            }
        )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--csv", type=Path)
    mode.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        rows = [
            dict(
                zip(
                    COLUMNS,
                    ["计时", str(i % 2 + 1), method, str((i + j) % 2 + 1), time, 0, 0, int(i == 0)],
                    strict=True,
                )
            )
            for j, (method, time) in enumerate([("手动", 4), ("助教", 3)])
            for i in range(20)
        ]
        assert summarize(rows)["计时"]["结论"].startswith("数值达标")
        assert summarize(rows[:-1])["计时"]["结论"] == "样本待补充"
        rows[-1]["rework"] = 1
        assert summarize(rows)["计时"]["结论"] == "数值未达标"
        rows[-1]["order"] = "2"
        assert summarize(rows)["计时"]["结论"].startswith("待核对")
        print("PASS synthetic boundary, sample count, zero screen views, rework and crossover")
    else:
        with args.csv.open(encoding="utf-8-sig", newline="") as f:
            print(json.dumps(summarize(csv.DictReader(f)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
