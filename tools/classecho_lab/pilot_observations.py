"""Aggregate consenting classroom observations locally. No identities or text fields."""
import argparse
import csv
import json
import re
from collections import Counter
from pathlib import Path
from statistics import median

COLUMNS = "课次,方式,任务,耗时毫秒,看屏次数,打开管理,返工,转人工,结果,安全异常".split(",")
MODES = ("手动", "助教")
TASKS = ("抽答", "提示", "回顾", "计时", "检验")
RESULTS = ("完成", "未完成", "口头", "未送达", "已展示", "跳过", "已口答")
INCIDENTS = ("无", "越权", "错班", "错人", "重复", "误记", "录音损坏", "误播", "错误投屏", "抢焦点")


def parse(source):
    rows = csv.reader(source, strict=True)
    if next(rows, None) != COLUMNS:
        raise ValueError("请使用原始十列表头，不要添加身份或备注列")
    for line, row in enumerate(rows, 2):
        if not row:
            continue
        if line > 10001 or len(row) != len(COLUMNS):
            raise ValueError(f"第 {line} 行超出行数或列数限制")
        lesson, mode, task, duration, looks, opened, redo, fallback, outcome, risk = row
        if not (lesson in ("1", "2") and mode in MODES and task in TASKS and risk in INCIDENTS
                and outcome in (RESULTS[1:] if task == "抽答" else RESULTS[:2])
                and all(v in ("0", "1") for v in (opened, redo, fallback))
                and re.fullmatch("[1-9][0-9]{0,6}", duration) and int(duration) <= 7_200_000
                and re.fullmatch("[0-9]{1,3}", looks) and (mode == "助教" or fallback == "0")):
            raise ValueError(f"第 {line} 行含未定义选项或无效数值")
        yield (lesson, mode, task, int(duration), int(looks), int(opened), int(redo), int(fallback), outcome, risk)


def evaluate(source):
    rows = list(parse(source))
    risks = Counter(r[9] for r in rows if r[9] != "无")
    order = {n: [r[1] for r in rows if r[0] == n] for n in ("1", "2")}
    blocks = {n: [m for i, m in enumerate(v) if i == 0 or m != v[i-1]] for n, v in order.items()}
    crossover = len(blocks["1"]) == 2 and blocks["1"] == blocks["2"][::-1]
    report = {"安全异常": dict(risks), "两节交换顺序": crossover, "任务": {}}
    for task in TASKS:
        pair = {}
        for mode in MODES:
            cases = [r for r in rows if r[2] == task and r[1] == mode]
            n = len(cases)
            pair[mode] = {"样本": n}
            if not n:
                continue
            outcomes = Counter(r[8] for r in cases)
            pair[mode].update({
                "覆盖两节": len({r[0] for r in cases}) == 2,
                "耗时中位毫秒": median(r[3] for r in cases),
                "看屏中位次数": median(r[4] for r in cases),
                "免开管理比例": sum(not r[5] for r in cases) / n,
                "返工比例": sum(r[6] for r in cases) / n,
                "转人工次数": sum(r[7] for r in cases),
                "结果": dict(outcomes),
            })
            if task == "抽答":
                shown = sum(outcomes[k] for k in ("已展示", "跳过", "已口答"))
                invited = shown + outcomes["未送达"]
                pair[mode].update({"提醒次数": invited, "展示次数": shown,
                                   "展示比例": shown / invited if invited else None,
                                   "已展示中确认口答比例": outcomes["已口答"] / shown if shown else None})
        a, b = (pair[m] for m in MODES)
        if not (a["样本"] or b["样本"]):
            continue
        if risks:
            result = "暂停试点"
        elif not crossover or not all(d["样本"] >= 20 and d["覆盖两节"] for d in (a, b)):
            result = "继续采样"
        else:
            t, g = "耗时中位毫秒", "看屏中位次数"
            better = (b[t] <= .75 * a[t] and b[g] <= a[g] or
                      a[g] > 0 and b[g] <= .75 * a[g] and b[t] <= a[t])
            ok = (better and b["免开管理比例"] >= .9 and b["返工比例"] <= .05 and
                  not b["转人工次数"] and not b["结果"].get("未完成"))
            result = "达到操作目标" if ok else "需复盘"
        report["任务"][task] = {**pair, "观察": result}
    report["后续"] = "暂停试点" if risks else "仅供人工复核" if rows else "尚未采样"
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("observations", type=Path)
    args = parser.parse_args()
    try:
        with args.observations.open(encoding="utf-8-sig", newline="") as stream:
            print(json.dumps(evaluate(stream), ensure_ascii=False, indent=2))
    except (UnicodeError, csv.Error, OSError):
        parser.error("请检查文件路径及 UTF-8 CSV 格式")
    except ValueError as error:
        parser.error(str(error))
