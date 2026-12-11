"""Isolated LSC-v2 Optimal Transport Live Experiment Router.

Mounted ONLY when LANSHARE_LSC_EXPERIMENT_ENABLED=1 (never active in production or default tests).
Uses 100% synthetic in-memory/temp data — NEVER reads or writes production PostgreSQL or /lanshare/data.

Covers all 6 standard Web formats (HTML, CSS, JS, JSON, PNG, JPG), both directions
(Server -> Client and Client -> Server), Legacy vs Optimal side-by-side comparison,
KAT bidirectional handshake, WebSocket stateful delta push, and Fail-Open fallback verification.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
from pathlib import Path
import random
import threading
import time
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, Response
from PIL import Image, ImageDraw

from ..config import BASE_DIR, STATIC_DIR
from ..frontend_assets import asset_url
from ..services.lsc_transport_service import (
    CODEC_DEFLATE,
    CODEC_DEFLATE_DICT,
    CODEC_RAW,
    DEFAULT_LIMITS,
    DELTA_OP_NO_CHANGE,
    DELTA_OP_SNAPSHOT,
    DOMAIN_DICT_ID,
    FMT_HTML,
    FMT_JSON,
    LSC2_MEDIA_TYPE,
    LscProtocolError,
    SCHEMA_SUBMISSIONS_V1,
    SCHEMA_UPLINK_ANSWERS_V1,
    TF_SCHEMA_COLUMNAR,
    TF_STATE_DELTA,
    TF_TOKEN_STREAM,
    TLV_SCHEMA_ID,
    TLV_TARGET_VERSION,
    VersionedStateStream,
    decode_lsc2_frame,
    encode_lsc2_frame,
    encode_schema_columnar,
    encode_state_delta_payload,
    encode_uleb128,
    get_public_manifest,
    inspect_uploaded_image,
    preferred_lsc2_codec,
)

router = APIRouter(include_in_schema=False)


async def _read_body(request: Request, limit: int) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        if len(chunk) > limit - len(body):
            raise HTTPException(413, "Experiment payload exceeds its size limit")
        body.extend(chunk)
    return bytes(body)


# ---------------------------------------------------------------------------
# Deterministic Synthetic Dataset & Pre-Rendered Image Fixtures (Zero Prod Data)
# ---------------------------------------------------------------------------
def _generate_synthetic_submissions(n_students: int = 60, seed: int = 20261210) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    surnames = list("王李张刘陈杨黄赵周吴徐孙马朱胡郭何高林罗郑梁谢宋唐")
    givens = list("思宇梓涵浩然雨桐欣怡佳琪俊杰宇航诗涵明轩瑾瑜皓轩志泽博涛晓博雪梅建辉晋鹏")
    rare_names = ["张䶮", "李𪚥", "王𠮷", "赵🧪"]
    feedbacks = [
        "代码结构清晰，边界条件处理完整，时间复杂度 O(N log N) 达标。",
        "已完成核心实验要求，但未补充异常输入单元测试，请注意内存释放。",
        "SQL 索引设计与事务隔离级别分析准确，实验报告图表规范。",
        "存在一处空指针边界遗漏，建议补充断言后重新自检。",
    ]
    rows: list[dict[str, Any]] = []
    sub_id = 8400
    base_ts = 1765260000
    for i in range(n_students):
        sname = rare_names[i] if i < len(rare_names) else (rng.choice(surnames) + rng.choice(givens) + rng.choice(givens))
        submitted = rng.random() < 0.68
        if submitted:
            sub_id += rng.randint(1, 3)
            is_graded = rng.random() < 0.75
            is_late = rng.random() < 0.12
            status = "graded" if is_graded else "submitted"
            score = round(rng.uniform(68.0, 99.0), 1) if is_graded else None
            sub_at = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(base_ts + i * 47 + rng.randint(0, 25)))
            fcount = rng.randint(1, 3)
            att = [{"ext": ".py", "count": 1, "supported": True}]
            if fcount > 1:
                att.append({"ext": ".webp", "count": fcount - 1, "supported": True})
            rows.append({
                "id": sub_id,
                "student_pk_id": 2001 + i,
                "student_name": sname,
                "student_id_number": str(202400800101 + i),
                "assignment_id": "hw_2026_alg_lab04",
                "status": status,
                "score": score,
                "submitted_at": sub_at,
                "file_count": fcount,
                "submitted_by_role": "student",
                "submission_channel": rng.choice(["web", "web", "web", "miniapp"]),
                "resubmission_allowed": False,
                "is_absence_score": False,
                "is_late_submission": is_late,
                "late_by_seconds": rng.randint(60, 3600) if is_late else 0,
                "late_penalty_points": 5 if is_late else 0,
                "has_unsupported_ai_attachments": False,
                "feedback_preview": rng.choice(feedbacks) if is_graded else None,
                "attachment_type_summary": att,
            })
        else:
            rows.append({
                "id": None,
                "student_pk_id": 2001 + i,
                "student_name": sname,
                "student_id_number": str(202400800101 + i),
                "assignment_id": "hw_2026_alg_lab04",
                "status": "unsubmitted",
                "score": None,
                "submitted_at": None,
                "file_count": 0,
                "submitted_by_role": None,
                "submission_channel": None,
                "resubmission_allowed": False,
                "is_absence_score": False,
                "is_late_submission": False,
                "late_by_seconds": 0,
                "late_penalty_points": 0,
                "has_unsupported_ai_attachments": False,
                "feedback_preview": None,
                "attachment_type_summary": [],
            })
    return rows


def _build_media_fixtures() -> dict[str, dict[str, tuple[bytes, str]]]:
    """Pre-generate PNG/JPG and modern AVIF/WebP variants ONCE at startup (0 ms runtime CPU!)."""
    fixtures: dict[str, dict[str, tuple[bytes, str]]] = {}

    # 1. Crisp 1280x800 Code & Formula Homework Screenshot (PNG vs WebP-Lossless)
    code_img = Image.new("RGB", (1280, 800), (24, 26, 31))
    draw = ImageDraw.Draw(code_img)
    for line_i in range(38):
        y = 16 + line_i * 20
        draw.text((16, y), f"{line_i + 1:02d}  def solve_dp(n: int, weights: list[int]) -> tuple[int, float]:", fill=(220, 226, 238))
        draw.text((580, y), f"# H(X|K) = sum(p_i * log2(1/p_i))  row={line_i}", fill=(110, 198, 135))
        draw.line([(12, y + 17), (1260, y + 17)], fill=(38, 42, 52), width=1)
    png_b = io.BytesIO()
    code_img.save(png_b, format="PNG", optimize=True)
    webp_ll_b = io.BytesIO()
    code_img.save(webp_ll_b, format="WEBP", lossless=True, method=4)
    fixtures["code_screenshot"] = {
        "legacy": (png_b.getvalue(), "image/png"),
        "webp": (webp_ll_b.getvalue(), "image/webp"),
        "avif": (webp_ll_b.getvalue(), "image/webp"),  # Lossless WebP is superior to lossy AVIF for crisp text!
    }

    # 2. High-Res Classroom Lecture Photo (1536x1024 JPG q=92 vs responsive WebP q=80 & AVIF q=68)
    photo = Image.new("RGB", (1536, 1024), (28, 36, 54))
    px = photo.load()
    rng = random.Random(20261210)
    # Generate smooth sky/classroom gradient + textured elements (realistic high-frequency photo entropy)
    for y in range(1024):
        r_base = int(35 + (y / 1024) * 95)
        g_base = int(55 + (y / 1024) * 110)
        b_base = int(95 + (1.0 - y / 1024) * 120)
        for x in range(0, 1536, 4):
            jitter = rng.randint(-6, 6)
            r = max(0, min(255, r_base + int((x / 1536) * 40) + jitter))
            g = max(0, min(255, g_base + jitter))
            b = max(0, min(255, b_base - int((x / 1536) * 30) + jitter))
            px[x, y] = (r, g, b)
            px[x + 1, y] = (r, g, b)
            px[x + 2, y] = (r, g, b)
            px[x + 3, y] = (r, g, b)
    pdraw = ImageDraw.Draw(photo)
    pdraw.rectangle([140, 140, 1396, 820], fill=(238, 242, 246), outline=(45, 55, 72), width=6)
    for row in range(14):
        pdraw.text((200, 190 + row * 42), f"Lecture Slide {row + 1}: Dynamic Programming & LSC-v2 State Delta Sync", fill=(25, 34, 48))
    jpg_b = io.BytesIO()
    photo.save(jpg_b, format="JPEG", quality=92, optimize=True)
    photo_1280 = photo.resize((1280, 853), Image.Resampling.BICUBIC)
    webp_q80_b = io.BytesIO()
    photo_1280.save(webp_q80_b, format="WEBP", quality=80, method=4)
    avif_b = io.BytesIO()
    try:
        photo_1280.save(avif_b, format="AVIF", quality=64, speed=6)
        avif_entry = (avif_b.getvalue(), "image/avif")
    except Exception:
        avif_entry = (webp_q80_b.getvalue(), "image/webp")
    fixtures["lecture_photo"] = {
        "legacy": (jpg_b.getvalue(), "image/jpeg"),
        "webp": (webp_q80_b.getvalue(), "image/webp"),
        "avif": avif_entry,
    }

    # 3. Real Brand PNG (lanshare.png if present in image, else synthetic RGBA UI illustration)
    brand_path = BASE_DIR / "lanshare.png"
    if brand_path.is_file():
        brand_raw = brand_path.read_bytes()
        brand_img = Image.open(io.BytesIO(brand_raw))
    else:
        brand_img = Image.new("RGBA", (1536, 1024), (20, 45, 72, 255))
        bdraw = ImageDraw.Draw(brand_img)
        bdraw.rounded_rectangle([120, 120, 1416, 904], radius=48, fill=(245, 249, 255, 230))
        buf0 = io.BytesIO()
        brand_img.save(buf0, format="PNG")
        brand_raw = buf0.getvalue()
    brand_webp_b = io.BytesIO()
    brand_img.save(brand_webp_b, format="WEBP", quality=80, method=4)
    brand_avif_b = io.BytesIO()
    try:
        brand_img.save(brand_avif_b, format="AVIF", quality=68, speed=6)
        brand_avif_entry = (brand_avif_b.getvalue(), "image/avif")
    except Exception:
        brand_avif_entry = (brand_webp_b.getvalue(), "image/webp")
    fixtures["brand_png"] = {
        "legacy": (brand_raw, "image/png"),
        "webp": (brand_webp_b.getvalue(), "image/webp"),
        "avif": brand_avif_entry,
    }
    return fixtures


def _build_ssr_html_payloads() -> tuple[str, str, list[dict[str, Any]]]:
    sessions = [
        {
            "id": 300 + i,
            "week_index": (i // 2) + 1,
            "weekday": (i % 5) + 1,
            "session_date": f"2026-10-{(i % 28) + 1:02d}",
            "title": f"第 {i + 1} 讲：算法设计与复杂度分析专题（{i + 1}）",
            "content": "掌握分治策略、动态规划状态转移方程与摊还复杂度证明方法，完成随堂编程练习。",
            "location": "信息楼 B-402",
            "material_count": 2,
            "status": "normal",
        }
        for i in range(16)
    ]
    assignments = [
        {
            "id": f"hw_2026_{i + 1:02d}",
            "title": f"实验作业 {i + 1}：数据结构与图论核心算法实现",
            "status": "graded" if i < 8 else "submitted",
            "score": 92.5 if i < 8 else None,
            "due_at": f"2026-12-{(i % 20) + 5:02d} 23:59:00",
            "feedback": "时间复杂度与空间复杂度均符合要求，边界用例全部通过。" if i < 8 else "",
        }
        for i in range(12)
    ]
    app_cfg = {
        "classroom": {"id": 42, "course_name": "算法设计与分析", "class_name": "计科2401-2402合班"},
        "sessions": sessions,
        "assignments": assignments,
        "rareUsers": ["张䶮", "李𪚥", "王𠮷", "赵🧪"],
    }
    css_mat = asset_url("css/lq/materials.css")
    css_btn = asset_url("css/lq/components/button.css")
    js_layer = asset_url("js/lq/layer.js")

    # Legacy SSR: full duplicate inline APP_CONFIG + full SSR DOM cards
    cards_html = "\n".join(
        f'''<article class="cw-session-card lq-surface" data-lq-component="card" data-session-id="{s["id"]}">
          <h3>第{s["week_index"]}周 · {s["title"]}</h3>
          <p>{s["content"]} ({s["session_date"]} @ {s["location"]})</p>
          <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass">查看材料 ({s["material_count"]})</button>
        </article>'''
        for s in sessions
    )
    assign_html = "\n".join(
        f'''<article class="cw-assignment-card lq-surface" data-lq-component="card" data-assignment-id="{a["id"]}">
          <h4>{a["title"]}</h4><span>状态：{a["status"]} · 截止：{a["due_at"]}</span>
          <p>{a["feedback"]}</p>
        </article>'''
        for a in assignments
    )
    legacy_html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8"><title>课堂实验页（旧版双重 SSR）</title>
<link rel="stylesheet" href="{css_mat}"><link rel="stylesheet" href="{css_btn}">
<script>window.APP_CONFIG = {json.dumps(app_cfg, ensure_ascii=False, indent=2)};</script>
</head><body><main class="classroom-workspace-v2"><h1>{app_cfg["classroom"]["course_name"]}</h1>
<section id="sessions">{cards_html}</section><section id="assignments">{assign_html}</section>
</main><script type="module" src="{js_layer}"></script></body></html>"""

    # Optimal SSR: Deduplicated single compact JSON payload + streaming preload scanner preserved!
    dedup_html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8"><title>课堂实验页（优化去重 SSR）</title>
<link rel="stylesheet" href="{css_mat}"><link rel="stylesheet" href="{css_btn}">
<script id="ls-page-data" type="application/json">{json.dumps(app_cfg, ensure_ascii=False, separators=(",", ":"))}</script>
</head><body><main class="classroom-workspace-v2"><h1>{app_cfg["classroom"]["course_name"]}</h1>
<section id="sessions" data-hydrate="ls-page-data"></section><section id="assignments" data-hydrate="ls-page-data"></section>
</main><script type="module">
const d=JSON.parse(document.getElementById('ls-page-data').textContent);
function add(parent, tag, text) {{
    const element=document.createElement(tag);
    if (text !== undefined) element.textContent=text;
    parent.append(element);
    return element;
}}
function card(section, kind, id) {{
    const el=add(document.getElementById(section), 'article');
    el.className='cw-'+kind+'-card lq-surface';
    el.dataset.lqComponent='card';
    el.setAttribute('data-'+kind+'-id', id);
    return el;
}}
for (const s of d.sessions) {{
    const el=card('sessions','session',s.id);
    add(el,'h3',`第${{s.week_index}}周 · ${{s.title}}`);
    add(el,'p',`${{s.content}} (${{s.session_date}} @ ${{s.location}})`);
    const button=add(el,'button',`查看材料 (${{s.material_count}})`);
    button.dataset.lqComponent='button';
    button.type='button';
    button.className='lq-btn lq-btn--sm lq-btn--glass';
}}
for (const a of d.assignments) {{
    const el=card('assignments','assignment',a.id);
    add(el,'h4',a.title);
    add(el,'span',`状态：${{a.status}} · 截止：${{a.due_at}}`);
    add(el,'p',a.feedback);
}}
</script><script type="module" src="{js_layer}"></script></body></html>"""
    return legacy_html, dedup_html, sessions


class _ExperimentState:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._initialized = False
        self.stream = VersionedStateStream("classroom-42-submissions", schema_id=101, pk_field="student_pk_id")
        self.media: dict[str, dict[str, tuple[bytes, str]]] = {}
        self.legacy_html: str = ""
        self.dedup_html: str = ""
        self.slot_sessions: list[dict[str, Any]] = []
        self.uploaded_original_hashes: set[str] = set()
        self.ws_clients: set[WebSocket] = set()

    def ensure_ready(self) -> None:
        if self._initialized:
            return
        with self._lock:
            if self._initialized:
                return
            rows = _generate_synthetic_submissions(60, seed=20261210)
            self.stream.seed(rows, meta={"assignment_id": "hw_2026_alg_lab04", "total_students": len(rows)})
            self.media = _build_media_fixtures()
            self.legacy_html, self.dedup_html, self.slot_sessions = _build_ssr_html_payloads()
            self._initialized = True


_STATE = _ExperimentState()


# ---------------------------------------------------------------------------
# Experiment Endpoints
# ---------------------------------------------------------------------------
@router.get("/api/lsc-exp/health")
async def lsc_exp_health():
    _STATE.ensure_ready()
    rss_kb = 0
    try:
        for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                rss_kb = int(line.split()[1])
                break
    except Exception:
        pass
    return {
        "ok": True,
        "isolated": True,
        "experiment_enabled": True,
        "rss_mib": round(rss_kb / 1024.0, 2),
        "stream_version": _STATE.stream.current_version(),
        "assets": {
            "css_materials": asset_url("css/lq/materials.css"),
            "css_button": asset_url("css/lq/components/button.css"),
            "css_workspace": asset_url("css/classroom_workspace.css"),
            "js_layer": asset_url("js/lq/layer.js"),
            "js_lsc_transport": asset_url("js/lsc_transport.js"),
        },
        "media_sizes": {
            k: {variant: len(val[0]) for variant, val in v.items()}
            for k, v in _STATE.media.items()
        },
    }


@router.get("/lsc-bench", response_class=HTMLResponse)
async def lsc_bench_page(request: Request):
    _STATE.ensure_ready()
    tpl_path = Path(__file__).resolve().with_name("lsc_bench.html")
    html = tpl_path.read_text(encoding="utf-8")
    replacements = {
        "{{CSS_MATERIALS}}": asset_url("css/lq/materials.css"),
        "{{CSS_BUTTON}}": asset_url("css/lq/components/button.css"),
        "{{CSS_WORKSPACE}}": asset_url("css/classroom_workspace.css"),
        "{{JS_LAYER}}": asset_url("js/lq/layer.js"),
        "{{JS_LSC_TRANSPORT}}": asset_url("js/lsc_transport.js"),
    }
    for k, v in replacements.items():
        html = html.replace(k, v)
    return HTMLResponse(content=html, headers={"Cache-Control": "private, no-store"})


@router.get("/api/lsc-exp/manifest")
async def lsc_exp_manifest():
    _STATE.ensure_ready()
    return JSONResponse(
        content=get_public_manifest(),
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.post("/api/lsc-exp/kat-handshake")
async def lsc_exp_kat_handshake(request: Request):
    body = await _read_body(request, DEFAULT_LIMITS.max_frame_bytes)
    t0 = time.perf_counter_ns()
    try:
        decoded = decode_lsc2_frame(body)
    except LscProtocolError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid LSC2 KAT frame: {exc}") from exc
    decode_ms = (time.perf_counter_ns() - t0) / 1e6
    return {
        "verified": True,
        "protocol": "LSC2",
        "wire_bytes": len(body),
        "decode_ms": round(decode_ms, 4),
        "transform": decoded["transform"],
        "echo_text": decoded.get("text"),
        "echo_rows_count": len(decoded.get("rows") or []),
    }


@router.get("/lsc-bench/html")
async def lsc_bench_html(request: Request, mode: str = "optimal"):
    _STATE.ensure_ready()
    mode_norm = mode.strip().lower()
    if mode_norm == "legacy":
        return HTMLResponse(
            content=_STATE.legacy_html,
            headers={"Cache-Control": "private, no-store", "X-LSC-Mode": "legacy"},
        )
    if mode_norm == "slot":
        t0 = time.perf_counter_ns()
        plain = encode_schema_columnar(_STATE.slot_sessions, {
            "schema_id": 104,
            "fields": get_public_manifest()["schemas"][104]["fields"],
        })
        frame = encode_lsc2_frame(
            fmt_id=FMT_HTML,
            transform_id=TF_SCHEMA_COLUMNAR,
            codec_id=CODEC_DEFLATE_DICT,
            plain=plain,
            tlvs=[(TLV_SCHEMA_ID, encode_uleb128(104), True)],
            dict_id=DOMAIN_DICT_ID,
        )
        enc_ms = (time.perf_counter_ns() - t0) / 1e6
        return Response(
            content=frame,
            media_type=LSC2_MEDIA_TYPE,
            headers={
                "Content-Encoding": "identity",
                "Cache-Control": "private, no-store",
                "X-LSC-Mode": "slot",
                "X-LSC-Encode-Ms": f"{enc_ms:.3f}",
            },
        )
    # Optimal dedup SSR + ETag/304
    etag = f'W/"{hashlib.blake2b(_STATE.dedup_html.encode("utf-8"), digest_size=10).hexdigest()}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "private, no-cache"})
    return HTMLResponse(
        content=_STATE.dedup_html,
        headers={"ETag": etag, "Cache-Control": "private, no-cache", "X-LSC-Mode": "optimal-dedup"},
    )


@router.get("/api/lsc-exp/submissions")
async def lsc_exp_submissions(
    request: Request,
    mode: str = "lsc2-dict",
    since_version: int | None = None,
):
    """Side-by-side comparison endpoint on identical 60-student realistic dataset."""
    _STATE.ensure_ready()
    mode_norm = mode.strip().lower()
    ver, rows, meta = _STATE.stream.snapshot()
    etag = f'W/"sub-v{ver}"'
    if request.headers.get("accept", "").strip().lower() == "application/json" and mode_norm != "etag":
        mode_norm = "legacy"

    if mode_norm == "legacy":
        t0 = time.perf_counter_ns()
        body_bytes = json.dumps(
            {"status": "success", "version": ver, "meta": meta, "submissions": rows},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        enc_ms = (time.perf_counter_ns() - t0) / 1e6
        return Response(
            content=body_bytes,
            media_type="application/json",
            headers={
                "Cache-Control": "private, no-store",
                "X-LSC-Mode": "legacy-json-gzip6",
                "X-LSC-Encode-Ms": f"{enc_ms:.3f}",
            },
        )

    if mode_norm == "etag":
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag": etag, "X-LSC-Mode": "etag-304"})
        body_bytes = json.dumps(
            {"status": "success", "version": ver, "meta": meta, "submissions": rows},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        return Response(
            content=body_bytes,
            media_type="application/json",
            headers={"ETag": etag, "Cache-Control": "private, no-cache", "X-LSC-Mode": "etag-200"},
        )

    if mode_norm == "delta":
        t0 = time.perf_counter_ns()
        codec_id = preferred_lsc2_codec(request)
        frame, target_ver, op_code = _STATE.stream.encode_sync_frame(
            since_version=since_version,
            codec_id=codec_id,
        )
        enc_ms = (time.perf_counter_ns() - t0) / 1e6
        return Response(
            content=frame,
            media_type=LSC2_MEDIA_TYPE,
            headers={
                "Content-Encoding": "identity",
                "ETag": f'W/"sub-v{target_ver}"',
                "Cache-Control": "private, no-store",
                "X-LSC-Mode": f"lsc2-delta-op{op_code}",
                "X-LSC-Version": str(target_ver),
                "X-LSC-Encode-Ms": f"{enc_ms:.3f}",
            },
        )

    # Stateless LSC2 SchemaColumnar (deflate or deflate-dict)
    t0 = time.perf_counter_ns()
    codec_id = CODEC_DEFLATE if mode_norm == "lsc2-deflate" else CODEC_DEFLATE_DICT
    plain = encode_state_delta_payload(
        op=DELTA_OP_SNAPSHOT,
        schema_id=101,
        rows=rows,
        meta=meta,
    )
    frame = encode_lsc2_frame(
        fmt_id=FMT_JSON,
        transform_id=TF_STATE_DELTA,
        codec_id=codec_id,
        plain=plain,
        tlvs=[
            (TLV_SCHEMA_ID, encode_uleb128(101), True),
            (TLV_TARGET_VERSION, encode_uleb128(ver), True),
        ],
        dict_id=DOMAIN_DICT_ID if codec_id == CODEC_DEFLATE_DICT else None,
    )
    enc_ms = (time.perf_counter_ns() - t0) / 1e6
    return Response(
        content=frame,
        media_type=LSC2_MEDIA_TYPE,
        headers={
            "Content-Encoding": "identity",
            "ETag": etag,
            "Cache-Control": "private, no-store",
            "X-LSC-Mode": mode_norm,
            "X-LSC-Version": str(ver),
            "X-LSC-Encode-Ms": f"{enc_ms:.3f}",
        },
    )


@router.post("/api/lsc-exp/submissions/mutate")
async def lsc_exp_mutate_submissions(count: int = 1):
    """Mutate 1..5 synthetic student rows to generate authentic Delta frames."""
    _STATE.ensure_ready()
    ver, rows, _ = _STATE.stream.snapshot()
    k = max(1, min(int(count), 10))
    rng = random.Random(ver * 31 + k)
    picked = rng.sample(rows, k)
    updated: list[dict[str, Any]] = []
    now_str = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
    for row in picked:
        nr = dict(row)
        nr["status"] = "graded"
        nr["score"] = round(rng.uniform(80.0, 99.5), 1)
        nr["submitted_at"] = now_str
        nr["file_count"] = max(1, int(nr.get("file_count") or 0))
        nr["submitted_by_role"] = "student"
        nr["submission_channel"] = "web"
        updated.append(nr)
    new_ver = _STATE.stream.apply_mutation(updated)
    # Broadcast delta to any connected WebSocket subscribers
    if _STATE.ws_clients:
        frame, _, _ = _STATE.stream.encode_sync_frame(since_version=ver, codec_id=CODEC_DEFLATE_DICT)
        dead: list[WebSocket] = []
        for ws in list(_STATE.ws_clients):
            try:
                await ws.send_bytes(frame)
            except Exception:
                dead.append(ws)
        for ws in dead:
            _STATE.ws_clients.discard(ws)
    return {"ok": True, "old_version": ver, "new_version": new_ver, "changed_count": len(updated)}


@router.websocket("/ws/lsc-exp/stream")
async def lsc_exp_ws_stream(websocket: WebSocket):
    _STATE.ensure_ready()
    await websocket.accept()
    _STATE.ws_clients.add(websocket)
    try:
        # Immediately send binary LSC2 SNAPSHOT
        snap_frame, cur_ver, _ = _STATE.stream.encode_sync_frame(since_version=None, codec_id=CODEC_DEFLATE_DICT)
        await websocket.send_bytes(snap_frame)
        while True:
            msg = await websocket.receive_text()
            if msg == "ping":
                await websocket.send_text("pong")
            elif msg.startswith("sync:"):
                since = int(msg.split(":", 1)[1])
                frame, _, _ = _STATE.stream.encode_sync_frame(since_version=since, codec_id=CODEC_DEFLATE_DICT)
                await websocket.send_bytes(frame)
    except WebSocketDisconnect:
        pass
    finally:
        _STATE.ws_clients.discard(websocket)


@router.get("/api/lsc-exp/media/{kind}")
async def lsc_exp_media(request: Request, kind: str, mode: str = "optimal"):
    _STATE.ensure_ready()
    item = _STATE.media.get(kind)
    if not item:
        raise HTTPException(status_code=404, detail="Unknown media fixture")
    if mode.strip().lower() == "legacy":
        data, media_type = item["legacy"]
        variant = "legacy"
    else:
        accept = str(request.headers.get("accept") or "").lower()
        if "image/avif" in accept and kind != "code_screenshot":
            data, media_type = item["avif"]
            variant = "avif"
        else:
            data, media_type = item["webp"]
            variant = "webp"
    return Response(
        content=data,
        media_type=media_type,
        headers={
            "Content-Encoding": "identity",
            "Cache-Control": "public, max-age=3600",
            "Vary": "Accept",
            "X-LSC-Media-Variant": variant,
            "X-LSC-Wire-Bytes": str(len(data)),
        },
    )


@router.post("/api/lsc-exp/uplink/json")
async def lsc_exp_uplink_json(request: Request):
    """Bidirectional Client -> Server structured JSON upload (Legacy JSON vs LSC2 Binary Columnar)."""
    ct = str(request.headers.get("content-type") or "").lower()
    is_lsc = "application/x-lanshare-lsc" in ct
    raw_body = await _read_body(request, DEFAULT_LIMITS.max_frame_bytes if is_lsc else DEFAULT_LIMITS.max_plain_bytes)
    t0 = time.perf_counter_ns()
    if is_lsc:
        try:
            decoded = decode_lsc2_frame(raw_body)
        except LscProtocolError as exc:
            raise HTTPException(status_code=400, detail=f"LSC2 decode rejected: {exc}") from exc
        rows = decoded.get("rows") or []
        decode_ms = (time.perf_counter_ns() - t0) / 1e6
        protocol = "LSC2"
    else:
        try:
            data = json.loads(raw_body.decode("utf-8"))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid JSON: {exc}") from exc
        rows = data.get("answers") if isinstance(data, dict) else data
        if not isinstance(rows, list) or len(rows) > DEFAULT_LIMITS.max_rows or not all(isinstance(row, dict) for row in rows):
            raise HTTPException(status_code=400, detail="Expected a bounded list of answer records")
        decode_ms = (time.perf_counter_ns() - t0) / 1e6
        protocol = "LEGACY_JSON"

    # Canonical semantic digest so client can assert 100% lossless bidirectional round-trip
    semantic_digest = hashlib.sha256(
        json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        "ok": True,
        "protocol": protocol,
        "received_wire_bytes": len(raw_body),
        "row_count": len(rows),
        "server_decode_ms": round(decode_ms, 4),
        "semantic_sha256": semantic_digest,
        "sample_first_answer": rows[0].get("answer_text") if rows and isinstance(rows[0], dict) else None,
    }


@router.post("/api/lsc-exp/uplink/image")
async def lsc_exp_uplink_image(
    request: Request,
    file: UploadFile = File(...),
    original_sha256: str = Form(default=""),
    mode: str = Form(default="optimal"),
    reset_guard: str = Form(default="0"),
):
    """Bidirectional Client -> Server image upload + dual-hash anti-plagiarism verification."""
    _STATE.ensure_ready()
    t0 = time.perf_counter_ns()
    max_bytes = 10 * 1024 * 1024
    if file.size is not None and file.size > max_bytes:
        raise HTTPException(413, "Experiment image exceeds 10 MiB")
    data = await file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HTTPException(413, "Experiment image exceeds 10 MiB")
    info = inspect_uploaded_image(data)
    if not info["valid"]:
        raise HTTPException(status_code=400, detail=f"Invalid image payload: {info.get('error')}")

    orig_hash = original_sha256.strip().lower() or info["stored_sha256"]
    if reset_guard == "1":
        _STATE.uploaded_original_hashes.clear()
    is_duplicate = orig_hash in _STATE.uploaded_original_hashes
    _STATE.uploaded_original_hashes.add(orig_hash)
    server_ms = (time.perf_counter_ns() - t0) / 1e6
    return {
        "ok": True,
        "mode": mode,
        "received_bytes": info["bytes"],
        "format": info["format"],
        "width": info["width"],
        "height": info["height"],
        "original_sha256": orig_hash,
        "stored_sha256": info["stored_sha256"],
        "duplicate_detected_by_original_hash": is_duplicate,
        "server_verify_ms": round(server_ms, 3),
    }


@router.get("/api/lsc-exp/corrupt-frame")
async def lsc_exp_corrupt_frame(request: Request):
    """Deliberately return a corrupted LSC2 frame when LSC2 is requested, and valid JSON on fallback."""
    accept = str(request.headers.get("accept") or "").lower()
    if "application/x-lanshare-lsc" in accept:
        # Valid header + flipped CRC byte so client MUST detect corruption and Fail-Open to standard JSON!
        bad = bytearray(b"LSC2\x00\x04\x00\x00\x00\x02\x02\xDE\xAD\xBE\xEF{}")
        return Response(content=bytes(bad), media_type=LSC2_MEDIA_TYPE, headers={"Content-Encoding": "identity"})
    return {"status": "recovered_via_fail_open", "ok": True}
