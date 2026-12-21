"""Private extractive minutes. No model grants, raw media, external calls or background copies."""

import json
import re
from collections import Counter, defaultdict, deque
from math import sqrt

from fastapi import HTTPException

from . import classecho_identity as auth

_WORDS = re.compile(r"[a-zA-Z0-9]+|(?=([\u3400-\u9fff]{2}))")
_ACTION = re.compile(r"作业|请大家|截止|提交|负责|决定|安排|下次|待办|完成|deadline|action item", re.I)
_QUESTION = re.compile(r"[？?]|为什么|如何|怎么|是否|请问|什么|谁来")


def _terms(text):
    return Counter((m[1] or m[0]).lower() for m in _WORDS.finditer(text))


class Minutes:
    """Bounded sparse TextRank over time-stratified passages with source anchors."""

    def __init__(self, total):
        self.width = max(1, (total + 255) // 256)
        self.blocks = {}
        self.actions = {}
        self.questions = {}

    def add(self, segment):
        text = " ".join(segment["body"].split())
        if not text:
            return
        seq = segment["seq"]
        key = (seq - 1) // self.width
        pieces = [s.strip() for s in re.split(r"(?<=[。！？?!])", text) if s.strip()]
        for group, match in ((self.actions, _ACTION), (self.questions, _QUESTION)):
            if key not in group and (found := match.search(text)):
                start = max(0, found.start() - 60)
                group[key] = self._item(segment, text[start:], start)
        passage = max(pieces or [text], key=lambda s: min(len(s), 140))
        if key not in self.blocks or len(self.blocks[key]["text"]) < min(len(passage), 140):
            self.blocks[key] = self._item(segment, passage)

    @staticmethod
    def _item(seg, text, offset=0):
        return dict(seq=seg["seq"], start_ms=seg["start_ms"], origin=seg["origin"],
                    text=("…" if offset else "") + text[:180] + ("…" if len(text) > 180 else ""))

    def highlights(self):
        nodes = list(self.blocks.values())
        vectors = [_terms(n["text"]) for n in nodes]
        norms = [sqrt(sum(x*x for x in v.values())) or 1 for v in vectors]
        recent = defaultdict(lambda: deque(maxlen=6))
        graph = [Counter() for _ in nodes]
        for i, vector in enumerate(vectors):
            for term, count in vector.items():
                for j in recent[term]:
                    value = count * vectors[j][term] / (norms[i] * norms[j])
                    graph[i][j] += value
                    graph[j][i] += value
                recent[term].append(i)
        weights = [sum(row.values()) or 1 for row in graph]
        scores = [1.0] * len(nodes)
        for _ in range(10):
            scores = [0.15 + 0.85 * sum(scores[j] * w / weights[j] for j, w in row.items())
                      for row in graph]
        ordered = sorted(range(len(nodes)), key=lambda i: (-scores[i], i))
        selected = []
        # Cover the whole session, including portions without repeated terminology.
        buckets = set()
        for i in ordered:
            bucket = i * 8 // len(nodes)
            if bucket not in buckets and all(nodes[i]["text"] != x["text"] for x in selected):
                selected.append(nodes[i])
                buckets.add(bucket)
        return sorted(selected, key=lambda x: x["seq"])

    def save(self, c, rec, rev):
        data = {"重点摘录": self.highlights(), "问题线索": list(self.questions.values())[:8],
                "待办线索": list(self.actions.values())[-8:]}
        c.execute("INSERT INTO ce_instant_minutes(recording_id,rev,content) VALUES(?,?,?)",
                  (rec, rev, auth.canonical(data)))


def read(c, rec, rev):
    row = c.execute("SELECT content FROM ce_instant_minutes WHERE recording_id=? AND rev=?",
                    (rec, rev)).fetchone()
    return json.loads(row["content"]) if row else None


def upload(c, device, rid, rec, kind=None, cmd=None, rev=None):
    """Never return text, even to a shared device that uploaded the original."""
    from . import classecho_evidence as evidence
    from . import classecho_instant as instant

    if not instant.available():
        raise HTTPException(403, "临时课堂未开放")
    instant.owned(c, device, rid, write=bool(kind))
    if kind:
        return evidence.mutate(c, device, rec, kind, cmd, upload_run=rid)
    item = evidence._get(c, device, rec, upload_run=rid)
    if rev and item["current_rev"] != rev:
        raise HTTPException(409, "修订已更新")
    version = evidence._version(c, rec, item["current_rev"])
    return {k: version[k] for k in ("rev", "sealed", "digest", "watermark")}
