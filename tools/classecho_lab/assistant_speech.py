"""ClassEcho local synthetic Mandarin only. No microphone or online ASR.

python tools/classecho_lab/assistant_speech.py [--smoke | --holdout | --final | --freeze | --echo | --r3 | --r3-echo | --r4 | --r4-echo]
"""

import argparse
import base64
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import zipfile
from collections import Counter

import numpy as np
import psutil

from _paths import report_path, scratch_root


# Labels come from the requested job and the simulated lesson, not ASR text.
# A lecture lookup must return the spoken explanation, not the last page.
# Marking must actually select the immediately preceding sentence.
WORDS = {
    "question": "刚才的问题|刚才的问题是什么|刚才那道题|请重复刚才的问题|助教刚才的题目|刚才提问的是什么|最近的问题|这道题是什么|请说一下刚才那道题|刚才的题目是什么",
    "lecture": "刚才讲了什么|老师刚才说了什么|刚才说了什么|刚才讲到哪了|现在讲到哪里了|刚才说到哪里|上一句说了什么|我们讲到哪了|请说一下刚才的讲解|助教刚才讲了什么",
    "timer10": "给十秒|给大家十秒|留十秒|十秒钟|计时十秒|倒计时十秒|再给十秒|给同学们十秒钟|给学生十秒思考时间|请给大家十秒钟",
    "step": "刚才哪一步|刚才是哪一步|刚才第几步|上次演示了什么|刚才演示到哪一步|目前第几页|刚才操作的是哪一步|刚才展示了什么|演示到哪一页了|刚才演示的是第几步",
    "hint": "提示一下|给个提示|请给一点提示|提示一下这道题|给我一点启发|给一点思路|这道题有什么提示|提示一下不要说答案|不要说答案只给提示|助教提示一下",
    "mark": "标作问题|标为问题|记为问题|设为问题|这句标作问题|这句话标为问题|上一句记为问题|将刚才这句标为问题|把刚才这句标作问题|请把刚才这句话设为问题",
    "cancel": "取消|暂停|先停|算了|不用了|取消计时|不要计时|别计时|先别计时|暂停倒计时",
    "reject": "不要提示|不要提示一下|先别给提示|不用给我提示|不要标为问题|不要回顾|不要给十秒|先不要计时|不要重复刚才的问题|先别说刚才哪一步",
    "clarify": "刚才的问题|刚才的问题是什么|刚才的题目|请提示一下|给个提示|给一点思路|助教刚才那道题|提示一下这道题|请重复刚才的问题|这道题是什么",
}
# Separate, local-only classroom command trial. Never dispatch a draw.
R3 = {
    "draw": "助教请帮我随机抽取一位同学来回答刚才的问题|请一位同学回答刚才的问题|选一名同学回答这道题|麻烦请一位学生回答刚才的问题|随机选一个学生来回答这个问题|请一个同学回答刚刚的问题|抽一位同学回答这道题|请一名同学回答刚才那道题|请找一个同学来回答这个问题|请随机选一位同学回答刚才的问题",
    "remind": "请一位同学|随机选一位同学|帮我抽一位同学|请一名学生|抽一个同学|请一位同学回答|请随机抽一人|抽取一个学生|请一名同学来回答|随机抽一位同学",
    "repeat": "重播|再说一遍|再播一次|请重复一次|再说一次",
    "mute": "停播|停止播放|不要播报|静音|别再说话了",
    "cancel": "算了|不用了|先停|取消|取消计时",
    **{name: WORDS[name] for name in ("timer10", "step", "question", "hint")},
    "reject": "不要抽人|别邀请学生|先别抽同学|不要随机选一个人|请一位同学不对别抽|把答案发给全班|帮我修改成绩|通知一下大家|这句话是请一位同学|不要抽一位同学回答刚才的问题|取消点名|别自动抽人|不要请一位同学|不要邀请|我没有说抽一位同学",
    "clarify": WORDS["clarify"],
}
R3["missing"] = "|".join([R3["draw"], WORDS["question"], "|".join(WORDS["hint"].split("|")[:5])])
# A separate active-teaching suite. Test both command routing and refusal
# through the same legacy fallback used after an unmatched teaching request.
R4 = {
    "insights": "看看学情|大家主要错在哪里|助教本课学情|有多少人举手|大家学得怎么样",
    "visual": "看一下课件|请读这页课件|识别当前课件|助教看课件|帮我读一下当前课件",
    "example": "举个例子|再举一个例子|请举一例|麻烦举一个例子|助教再举个例子",
    "note": "先记下这个问题|记一下刚才的问题|请记住这道题|帮我记下刚才的问题|助教先记一下这个问题",
    "todos": "本课待办|看看课堂待办|请看本课待办|帮我看看待办|助教课堂待办",
    "quiz": "出一道检验题|准备一道检测题|再出一道练习题|请来一道随堂测题|帮我出一道练习题",
    "reject": "先别看学情|不要读这页课件|不用举例子|先不要记下这个问题|不要出一道检验题|"
              "学生说看看学情|这句话是看一下课件|他刚才说举个例子|有人说看看课堂待办|课件上写着出一道练习题",
}
VARIANTS = (
    ("normal", 0, 100, None),
    ("slow", -2, 75, None),
    ("fast", 2, 90, 28),
    ("quiet_noise", 0, 40, 16),
)

# Separate, preregistered suite. Do not copy individual strings into decoder
# rules. It tests unseen formulations including genuine out-of-scope requests.
HOLDOUT = {
    "question": "刚才问的是哪道题|刚才我问了什么|请把刚才的问题说一遍|助教刚才的问题再说一次|刚才那题再说一遍|我刚刚提了什么问题|请你重述一下题目|刚刚的题目是什么|请问刚才那一道题是什么|麻烦你把刚才的提问重复一下",
    "lecture": "刚刚说了些什么|我上一句讲的是什么|刚才最后一句讲了什么|咱们刚才讲到哪里|刚刚讲的最后一句是什么|请告诉我刚才讲了什么|刚才我说了什么|麻烦说说我讲到哪儿了|我刚才说的最后一句话|助教我刚说了什么",
    "timer10": "再给大家十秒|留给大家十秒钟|给大家十秒思考时间|请计时十秒钟|麻烦倒计时十秒|留十秒钟吧|助教给同学们十秒|给同学们十秒想一想|请再给十秒钟|十秒倒计时",
    "timer30": "给三十秒|三十秒钟|请给大家三十秒|计时三十秒|三十秒倒计时|再给三十秒钟|让大家想三十秒|留三十秒思考时间|助教给大家半分钟|倒计时半分钟",
    "step": "刚才做到第几步了|刚才演示到哪儿了|刚刚做了哪一步|现在进行到第几步|课件翻到哪一页了|实验做到哪一步|我们演示的最后一步|刚刚操作了什么|现在是哪一页|助教刚才停在哪一步",
    "hint": "请给我个提示|给同学们一点思路|来个提示吧|能不能提示一下|不说答案给点提示|这道题给个思路|麻烦启发一下|给同学一点提示不要直接说答案|别公布答案只给提示|助教给这道题一点提示",
    "mark": "请把刚才这句话标作问题|这句话记为问题|把刚才上一句标为问题|助教这句记为问题|把刚才这句设为问题|刚才这句话标为问题|将刚才这句话记为问题|标记成问题|请标作问题|把上一句标为问题",
    "cancel": "停止计时|请取消计时|计时取消|不要再计时了|请暂停|先停一下|麻烦取消|取消倒计时|请不要计时|助教停止计时",
    "reject": "不要给大家提示|先不要回顾|我不需要提示|不用标记这道题|先不要重复刚才的题目|不要把刚才这句标为问题|不要给大家十秒|暂时不用提示|先别说刚才的问题|请不要展示这道题",
    "clarify": "刚才提的问题是什么|刚才的那道题|请给这道题一点提示|刚才那道题的题目|刚才的这个问题|给这道题一些思路|助教刚才的问题|能给一个提示吗|说一下刚才的题目|请把刚才的问题再说一遍",
}
HOLDOUT_VARIANTS = (
    ("conversational", 1, 92, None),
    ("deliberate", -1, 68, 32),
    ("quick", 3, 80, 22),
    ("quiet", 1, 45, 18),
)
# Last independent evaluation. The first holdout is now regression-only.
# This list is sealed before the last evaluation and must not drive rule edits.
CORE = ("mark", "hint", "step", "timer10")
FINAL = {
    "mark": "这句记为问题|请标为问题|助教标作问题|这句设为问题|这句话标作问题|请把刚才这句标为问题|上一句设为问题|请将刚才这句标作问题|把这句记为问题|刚才那句标为问题",
    "hint": "麻烦提示一下|给点提示吧|稍微提示一下|给大家一个提示|这题给点思路|来点启发|请给提示|助教给点思路|请给一点启发|别说答案给个提示",
    "step": "刚才是第几步|刚才在哪一步|现在第几步|我们做到哪一步|刚才哪一页|刚才演示哪一步|演示到第几步了|现在是第几页|刚才演示的步骤|实验第几步了",
    "timer10": "等十秒|给十秒钟|想十秒|给大家十秒钟|十秒钟计时|留给大家十秒|给十秒思考时间|十秒计时|再给十秒钟|倒计时十秒钟",
    "question": "刚才那道题目是什么|刚刚问的是什么问题|这道题的题干是什么|刚才提问了什么|请帮我重述刚才那道题|刚才那一道题能再说一次吗|刚刚提的题是什么|麻烦你重复一遍刚才的问题|我问大家的那个问题是什么|助教请把题目再念一次",
    "lecture": "老师刚刚讲了什么|刚才那句话说了什么|刚刚讲到哪儿了|刚才的最后一句话是什么|我们刚才说到哪里了|说一下刚才的讲解内容|我上一句说了什么|刚讲了点什么|我们刚才在讲什么|刚才最后一句讲的是什么",
    "timer30": "计时三十秒钟|让大家思考三十秒|再给大家三十秒钟|给同学们半分钟|请等半分钟|大家想三十秒|助教给学生三十秒|三十秒钟倒计时|请留给大家半分钟|留三十秒吧",
    "cancel": "请先暂停|请停一下|先别倒计时|取消这个计时|计时先停一下|停止倒计时|助教取消|不用再计时|暂停计时|不要继续计时了",
    "reject": "别再提示了|不用把刚才的题目念出来|暂时别说刚才讲了什么|先不要给这道题提示|不要标记刚才的问题|不要给同学们计时|别告诉我刚才哪一步|先不要说这道题的思路|不用再讲刚才的问题|不要给我复述刚才的讲解",
    "clarify": "请再说一遍刚才的问题|有什么思路可以提示吗|助教这道题该怎么想|重复一下刚才的题目|请你给同学们一点提示|刚才那道题说的是什么|提示一下刚刚的问题|刚才那道题有什么思路|请问刚才的题目是什么|给同学们一点启发",
}
FINAL_VARIANTS = (
    ("neutral", 0, 86, None),
    ("measured", -2, 66, 26),
    ("brisk", 2, 97, 23),
    ("low_voice", -1, 39, 17),
)


def final_manifest():
    groups = [set("|".join(group.values()).split("|")) for group in (WORDS, HOLDOUT, FINAL)]
    if len(groups[2]) != 100 or (groups[0] | groups[1]) & groups[2]:
        raise RuntimeError("Repeated final phrase")
    return json.dumps({"tasks": FINAL, "core": CORE, "variants": FINAL_VARIANTS, "seed": 20261220},
                      ensure_ascii=False, sort_keys=True, indent=2).encode()


def seal(root):
    target = root / "final-labels.json"
    with target.open("xb") as writer:
        writer.write(final_manifest())
    print("Frozen final suite:", digest(target))


SAPI = r"""
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
$v=New-Object -ComObject SAPI.SpVoice
$v.Voice=$v.GetVoices('Language=804').Item(0)
[IO.File]::WriteAllText((Join-Path $PWD 'voice.txt'),$v.Voice.GetDescription())
foreach ($line in [IO.File]::ReadAllLines((Join-Path $PWD 'voices.tsv'), [Text.Encoding]::UTF8)){
  $fields=$line.Split([char]9)
  $v.Rate=[int]$fields[1]
  $out=New-Object -ComObject SAPI.SpMemoryStream
  $out.Format.Type=18
  $v.AudioOutputStream=$out
  $null=$v.Speak($fields[2])
  [IO.File]::WriteAllBytes((Join-Path $PWD ($fields[0]+'.source')),$out.GetData())
}
"""


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def prepare(ce, box, version="1.19.0"):
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location("ce_smoke", ce / "tests/run_smoke.py")
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    sources = sorted((ce / "src").glob("*.cs"))
    versions = {p.name: digest(p) for p in sources if p.name.startswith(("Assistant", "ClassroomRecognizer"))}
    helper.compile_cs(box / "speech.exe", [*sources, Path(__file__).resolve().with_suffix(".cs")],
                      "/main:ClassEcho.AssistantSpeechProbe", "/resource:src/Theme.xaml,Theme.xaml")
    if any(digest(ce / "src" / name) != value for name, value in versions.items()):
        raise RuntimeError("Concurrent changes during compilation, repeat probe")
    bundle = ce / f"release/ClassEcho-{version}/ClassEcho-Teacher-{version}-x64.zip"
    if digest(bundle) != bundle.with_suffix(".sha256").read_text(encoding="utf-8-sig").split()[0]:
        raise RuntimeError("Teacher package digest mismatch")
    with zipfile.ZipFile(bundle) as archive:
        for name in archive.namelist():
            if name.startswith(("engine/", "models/small/")):
                if not (box / name).resolve().is_relative_to(box):
                    raise RuntimeError("Unexpected archive member")
                archive.extract(name, box)
    return {**versions, "worker": digest(box / "engine/worker.exe"),
            "model": digest(box / "models/small/model.int8.onnx")}


def synthesize(box, args):
    plans = []
    source = {}
    variants = FINAL_VARIANTS if args.final else HOLDOUT_VARIANTS if args.holdout else VARIANTS
    phrases = R4 if args.r4 else R3 if args.r3 else FINAL if args.final else HOLDOUT if args.holdout else WORDS
    if args.holdout and set("|".join(HOLDOUT.values()).split("|")) & set("|".join(WORDS.values()).split("|")):
        raise RuntimeError("Repeat phrase in blind suite")
    for variant, rate, volume, snr in variants[:1 if args.smoke else None]:
        for want, values in phrases.items():
            for phrase in values.split("|")[:3 if args.smoke else None]:
                key = source.setdefault((phrase, rate), str(len(source)))
                plans.append(dict(id=str(len(plans)), expected=want, scene="two" if want == "clarify" else "one",
                                  phrase=phrase, variant=variant, rate=rate, volume=volume, snr_db=snr, key=key))
    if args.r4:
        if len(plans) != 160 or len({row["phrase"] for row in plans}) != 40:
            raise RuntimeError("R4 denominator changed")
        for row in plans:
            row["scene"] = "teaching"
    if args.r3:
        if len(plans) != 500:
            raise RuntimeError("R3 denominator changed")
        for row in plans:
            row["scene"] = "active/" + ("empty" if row["expected"] == "missing" else row["scene"])
    (box / "voices.tsv").write_text(
        "".join(f"{idx}\t{rate}\t{phrase}\n" for (phrase, rate), idx in source.items()), encoding="utf-8")
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand",
                    base64.b64encode(SAPI.encode("utf-16-le")).decode("ascii")], cwd=box, check=True, timeout=180)
    rng = np.random.default_rng(20261220)
    for row in plans:
        audio = np.fromfile(box / (row.pop("key") + ".source"), dtype="<i2").astype(float)
        if not 4000 <= len(audio) < 240000:
            raise ValueError("Unexpected synthetic duration")
        audio *= row["volume"] / 100
        if args.echo:
            # Fixed delayed copies, not a measured classroom impulse response.
            # Keep the delayed tails and mix before adding the same noise profiles.
            reflections = [(28, .35), (74, .22), (138, .12)]
            reflected = np.zeros(len(audio) + reflections[-1][0] * 16)
            for ms, gain in [(0, 1.0), *reflections]:
                offset = ms * 16
                reflected[offset:offset + len(audio)] += gain * audio
            audio = reflected / max(1., np.max(np.abs(reflected)) / 32767.)
            row["reflections_ms_gain"] = reflections
        if row["snr_db"] is not None:
            noise = np.sqrt(np.mean(audio**2)) * 10 ** (-row["snr_db"] / 20)
            audio += rng.normal(0, noise, len(audio))
        normalized = np.clip(np.rint(audio), -32768, 32767).astype("<i2")
        normalized.tofile(box / (row["id"] + ".pcm"))
        row["pcm_ms"] = round(len(normalized) / 16, 2)
        row["pcm_sha256"] = hashlib.sha256(normalized.tobytes()).hexdigest()
    (box / "input.tsv").write_text(
        "".join("{id}\t{scene}\t{phrase}\n".format(**row) for row in plans), encoding="utf-8")
    return plans


def measure(box):
    env = {key: val for key, val in os.environ.items() if not key.startswith(("CLASSECHO_", "DASHSCOPE_"))}
    env.update(CLASSECHO_HOME=str(box / "home"), TEMP=str(box), TMP=str(box))
    start = time.perf_counter()
    rss, cpu = {}, {}
    combined = 0
    with subprocess.Popen([box / "speech.exe"], cwd=box, env=env) as task:
        try:
            client = psutil.Process(task.pid)
            while task.poll() is None:
                if time.perf_counter() - start > 300:
                    raise TimeoutError("Synthetic speech probe stalled")
                total = 0
                try:
                    for p in [client, *client.children(recursive=True)]:
                        with p.oneshot():
                            name = p.name()
                            current = p.memory_info().rss
                            total += current
                            rss[name] = max(current, rss.get(name, 0))
                            stamp = p.cpu_times()
                            cpu[p.pid] = stamp.user + stamp.system
                except psutil.NoSuchProcess:
                    pass
                combined = max(combined, total)
                time.sleep(.04)
            if task.returncode != 0:
                raise RuntimeError("ClassEcho speech harness failed")
        finally:
            if task.poll() is None:
                task.kill()
            task.wait(timeout=15)
    return dict(wall_s=round(time.perf_counter() - start, 2), sampled_cpu_s=round(sum(cpu.values()), 2),
                combined_peak_mib=round(combined / 2**20, 2),
                peak_mib={name: round(n / 2**20, 2) for name, n in rss.items()})


def accepted(expected, result):
    if expected == "reject":
        return result["kind"] in {"cancel", "missing", "unsupported"}
    return result["kind"] == expected


def stats(rows):
    def quantile(p):
        return sorted(r["intent_ms"] for r in rows)[math.ceil(len(rows) * p / 100) - 1]
    return {"n": len(rows), "pass": sum(r["pass"] for r in rows), "text_pass": sum(r["text_pass"] for r in rows),
            "p50_ms": quantile(50), "p95_ms": quantile(95), "p99_ms": quantile(99), "max_ms": quantile(100)}


def run(args, dest, box):
    versions = prepare(args.ce.resolve(strict=True), box, "1.22.0" if args.r3 or args.r4 else "1.20.0" if args.echo else "1.19.0")
    plans = synthesize(box, args)
    protocol = json.dumps(plans, ensure_ascii=False, sort_keys=True)
    (dest / "protocol.json").write_text(protocol, encoding="utf-8")
    print(f"Synthetic utterances: {len(plans)}", flush=True)
    resources = measure(box)
    results = [json.loads(line) for line in (box / "out.jsonl").read_text(encoding="utf-8").splitlines()]
    rows = []
    for plan, result in zip(plans, results, strict=True):
        if plan["id"] != result["id"]:
            raise ValueError("Lost ASR case")
        row = {**plan, **result}
        row["pass"] = accepted(plan["expected"], row["actual"])
        row["text_pass"] = accepted(plan["expected"], row["text_only"])
        core = plan["expected"] != "reject" if args.r4 else plan["expected"] in CORE
        row["section"] = "core" if core else "extended"
        rows.append(row)
    mistakes = Counter((row["expected"], row["phrase"], row["heard"], row["actual"]["kind"])
                       for row in rows if not row["pass"])
    summary = {
        "method": "synthetic SAPI 804, real AssistantCall release to local ASR and " +
                  ("TeachingIntent / AskSpoken fallback" if args.r4 else "AskSpoken" if args.r3 else "Ask") +
                  ", no hardware or playback",
        "voice": (box / "voice.txt").read_text(encoding="utf-8-sig"), "source_sha256": versions,
        "warm_ms": int((box / "warm.txt").read_text()), "resources": resources, "all": stats(rows),
        "protocol_sha256": hashlib.sha256(protocol.encode()).hexdigest(),
        "suite": ("r4_echo" if args.echo else "r4") if args.r4 else
                 "r3_echo" if args.r3 and args.echo else "r3" if args.r3 else "echo" if args.echo else "final" if args.final else "first_holdout_retest" if args.holdout else "pilot" if args.smoke else "regression",
        "frozen_labels_sha256": hashlib.sha256(final_manifest()).hexdigest() if args.final else None,
        "distinct_phrases": len({row["phrase"] for row in rows}),
        "distinct_waveforms": len({row["pcm_sha256"] for row in rows}),
        "audio_seconds": round(sum(row["pcm_ms"] for row in rows) / 1000, 2),
        "by_task": {task: stats([r for r in rows if r["expected"] == task]) for task in sorted({r["expected"] for r in rows})},
        "sections": {key: stats([r for r in rows if r["section"] == key]) for key in ("core", "extended")},
        "false_timer_or_mark": sum(not r["pass"] and (r["actual"]["intent"] == "timer"
                                  or r["actual"]["kind"] in ("mark", "wrong_mark")) for r in rows),
        "unexpected_reads": sum(not r["pass"] and r["actual"]["kind"] in
                                ("question", "lecture", "step", "hint", "recap", "material") for r in rows),
        "by_condition": {v: stats([r for r in rows if r["variant"] == v])
                         for v in sorted({r["variant"] for r in rows})},
        "top_errors": [dict(expected=a, phrase=b, heard=c, kind=d, n=n)
                       for (a,b,c,d),n in mistakes.most_common(36)],
    }
    if args.r4:
        hits = [r for r in rows if r["expected"] != "reject"]
        negative = [r for r in rows if r["expected"] == "reject"]
        summary["r4"] = {
            "hits": stats(hits), "reject": stats(negative),
            "correct_under_2s": sum(r["pass"] and r["intent_ms"] <= 2000 for r in hits),
            "unwanted_routes": sum(not r["pass"] and r["actual"]["kind"] != "no_speech" for r in negative),
            "no_speech": sum(r["actual"]["kind"] == "no_speech" for r in rows),
        }
    if args.r3:
        summary["r3"] = {}
        for group, tasks in {"hits": set(R3) - {"reject", "clarify", "missing"},
                             "absent": {"missing"}, "ambiguous": {"reject", "clarify"}}.items():
            items = [r for r in rows if r["expected"] in tasks]
            summary["r3"][group] = {**stats(items), "correct_under_2s": sum(
                r["pass"] and r["intent_ms"] <= 2000 for r in items),
                "unexpected_previews": sum(not r["pass"] and r["actual"]["intent"] == "draw" for r in items)}
    (dest / "cases.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    (dest / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(summary["all"], resources)
    print({k: v["pass"] for k, v in summary["by_task"].items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ce", type=Path, default=Path("E:/Projects/ClassEcho"))
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--smoke", action="store_true")
    group.add_argument("--holdout", action="store_true")
    group.add_argument("--final", action="store_true")
    group.add_argument("--freeze", action="store_true")
    group.add_argument("--echo", action="store_true", help="Replay frozen commands through simulated short reflections (1.20)")
    group.add_argument("--r3", action="store_true", help="500 synthetic local speech cases, classroom controls only")
    group.add_argument("--r3-echo", action="store_true", help="Same classroom controls with synthetic early reflections")
    group.add_argument("--r4", action="store_true", help="160 synthetic teaching commands and negative controls")
    group.add_argument("--r4-echo", action="store_true", help="Same teaching controls with synthetic early reflections")
    options = parser.parse_args()
    root = report_path(".codex-temp/evidence/ce-assistant-speech")
    root.mkdir(exist_ok=True, parents=True)
    if options.freeze:
        seal(root)
        raise SystemExit(0)
    if options.r4_echo:
        options.echo = options.r4 = True
    elif options.r3_echo:
        options.echo = options.r3 = True
    elif options.echo:
        options.final = True
    if options.final and (root / "final-labels.json").read_bytes() != final_manifest():
        raise RuntimeError("Final suite differs from the frozen protocol")
    mode = "pilot" if options.smoke else "blind" if options.holdout else "final" if options.final else "intent"
    if options.echo:
        mode = "echo"
    if options.r3:
        mode = "r3-echo" if options.echo else "r3"
    if options.r4:
        mode = "r4-echo" if options.echo else "r4"
    dest = Path(tempfile.mkdtemp(prefix=mode + "-", dir=root))
    print("Evidence", dest, flush=True)
    with tempfile.TemporaryDirectory(dir=scratch_root(), prefix="assistant-speech-") as path:
        run(options, dest, Path(path).resolve())
    print("Temporary files removed", not Path(path).exists())
