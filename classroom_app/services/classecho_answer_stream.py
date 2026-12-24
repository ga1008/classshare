"""Bounded, sentence-level lesson protocol. Never forward raw model events."""

import asyncio
import json
from contextlib import suppress

from fastapi import HTTPException
from starlette.responses import StreamingResponse


MEDIA = "application/x-ndjson"
INSTRUCTIONS = """
本次是教师同意外放的课堂回答。逐行输出一至三个独立的 JSON 对象，每句一行，句末立即换行。
每行沿用上述五个键，next_action 必须为 none。每句须复用所引证据的具体术语。不要数组、Markdown、编号、寒暄或思考过程。
先用一小句直接回应问题，再按需补充观察点或追问，不重复。每句适合朗读，建议 12 到 22 字。
除 hint 问句外，可用 kind=guide 给一句有依据的引导陈述，以句号结束，clarification 为空串。
每句都必须独立满足原有的依据、隐私与防泄题要求，不说姓名、成绩、答案或指令。
若需澄清只输出一行 clarification。若要求原文只输出一行 excerpt 或 clarification。
"""


def _object(fields):
    data = dict(fields)
    if len(data) != len(fields):
        raise ValueError()
    return data


async def read_answer(response, validate, release):
    """Parse complete model records across arbitrary upstream frame boundaries."""
    pending = ""
    parts = []
    seen = set()
    refs = []
    size = 0
    complete = False

    async def accept(line):
        item = validate(json.loads(line, object_pairs_hook=_object))
        text = item["text"]
        if (len(parts) >= 3 or text in seen or item["next_action"] != "none"
                or parts and (item["kind"] not in ("guide", "hint") or parts[0]["kind"] not in ("guide", "hint"))
                or item["kind"] != "excerpt" and (len(text) > 52 or sum(map(len, seen)) + len(text) > 140)):
            raise ValueError()
        for ref in item["evidence_refs"]:
            if ref not in refs:
                refs.append(ref)
        if len(refs) > 3:
            raise ValueError()
        seen.add(text)
        parts.append(item)
        await release(item)

    async for frame in response.aiter_lines():
        size += len(frame) + 1
        if size > 131072 or len(frame) > 32768:
            raise ValueError()
        if not frame.strip():
            continue
        event = json.loads(frame)
        if not isinstance(event, dict) or complete:
            raise ValueError()
        kind = event.get("event")
        if kind in ("meta", "queue_keepalive", "thinking_delta", "thinking_end"):
            continue
        if kind == "done":
            meta = event.get("execution_metadata") or {}
            if event.get("complete") is not True or meta.get("finish_reason") not in (None, "stop"):
                raise ValueError()
            complete = True
            continue
        if kind != "answer_delta" or not isinstance(event.get("delta"), str):
            raise ValueError()
        pending += event["delta"]
        if len(pending) > 4096:
            raise ValueError()
        while "\n" in pending:
            line, pending = pending.split("\n", 1)
            if line.strip():
                await accept(line)
        # A complete final object can arrive before the next newline or done.
        if pending.rstrip().endswith("}"):
            await accept(pending)
            pending = ""
    if not complete or pending.strip() or not parts:
        raise ValueError()
    return {**parts[0], "text": "".join(p["text"] for p in parts), "evidence_refs": refs}


def response_for(run):
    # Three authorized sentences plus exactly one terminal event. No socket,
    # DB connection or unbounded producer survives a disconnected classroom.
    async def events():
        frames = asyncio.Queue(maxsize=4)

        async def produce():
            try:
                result = await run(frames)
                frames.put_nowait({"event": "done", "result": result})
            except asyncio.CancelledError:
                # A cancelled producer must not strand a connected reader.
                frames.put_nowait({"event": "error", "status": 409})
                raise
            except HTTPException as exc:
                frames.put_nowait({"event": "error", "status": exc.status_code})
            except Exception:
                frames.put_nowait({"event": "error", "status": 503})

        worker = asyncio.create_task(produce())
        try:
            while True:
                frame = await frames.get()
                yield (json.dumps(frame, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
                if frame["event"] != "sentence":
                    break
        finally:
            if not worker.done():
                worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker

    return StreamingResponse(events(), media_type=MEDIA, headers={
        "X-Accel-Buffering": "no", "Cache-Control": "no-store, no-transform",
        "Content-Encoding": "identity", "Vary": "Accept",
    })
