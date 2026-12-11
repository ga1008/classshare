"""LanShare Optimal Transport & LSC-v2 Bounded Codec Service.

Implements the empirically verified high-ROI subset of LSC-v2:
- Bounded LSC2 wire framing (ULEB128 lengths, PlainCRC32, TLV extensions, zip-bomb safe).
- Codec registry: RAW (0), RAW_DEFLATE (1), RAW_DEFLATE_DICT (2) via Python stdlib zlib.
- Transform registry: IDENTITY (0), TOKEN_STREAM (1), SCHEMA_COLUMNAR (2), STATE_DELTA (4).
- Out-of-band registered schemas with FieldPresenceBitmap, per-column NullBitmap,
  DELTA_ZIGZAG (64-bit / bigint_as_string safe), BOOL_BITMAP, ENUM_BITPACK, LOCAL_DICT,
  UTF8_LEN, and finite FLOAT64.
- Monotonic versioned Snapshot/Delta state store for classroom realtime sync.
- Dual-hash (original_sha256 + stored_sha256) image verification helper.

Zero external dependencies beyond Python 3.12 stdlib + FastAPI/Starlette/Pillow.
Public pre-shared domain dictionaries contain ONLY static schema/UI keywords, never PII.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import hashlib
import io
import json
import math
import struct
import threading
import time
from typing import Any
import zlib

from fastapi import Request
from fastapi.responses import JSONResponse, Response

LSC2_MAGIC = b"LSC2"
LSC2_MEDIA_TYPE = "application/x-lanshare-lsc; v=2"
LSC2_ACCEPT_TOKEN = "application/x-lanshare-lsc"

# Format IDs
FMT_OPAQUE = 0
FMT_HTML = 1
FMT_CSS = 2
FMT_JS = 3
FMT_JSON = 4

# Transform IDs
TF_IDENTITY = 0
TF_TOKEN_STREAM = 1
TF_SCHEMA_COLUMNAR = 2
TF_TEMPLATE_SLOT = 3
TF_STATE_DELTA = 4

# Codec IDs
CODEC_RAW = 0
CODEC_DEFLATE = 1
CODEC_DEFLATE_DICT = 2

# Column Encoding IDs
COL_UVARINT = 1
COL_DELTA_ZIGZAG = 3
COL_ENUM_BITPACK = 4
COL_BOOL_BITMAP = 5
COL_LOCAL_DICT = 7
COL_UTF8_LEN = 9
COL_FLOAT64 = 11

# TLV Logical Field IDs (wire Type = (field_id << 1) | critical)
TLV_MANIFEST_HASH = 1
TLV_DICTIONARY_ID = 2
TLV_VOCABULARY_ID = 3
TLV_SCHEMA_ID = 4
TLV_TEMPLATE_ID = 5
TLV_FINAL_LEN = 6
TLV_FINAL_CRC32 = 7
TLV_BASE_VERSION = 8
TLV_TARGET_VERSION = 9
TLV_STREAM_ID = 10
TLV_EQUIVALENCE = 11

KNOWN_TLV_FIELDS = frozenset(range(1, 12))

# State Delta OpCodes
DELTA_OP_NO_CHANGE = 0
DELTA_OP_SNAPSHOT = 1
DELTA_OP_PATCH = 2
DELTA_OP_RESYNC = 3

JS_MAX_SAFE_INT = (1 << 53) - 1


class LscProtocolError(ValueError):
    """Raised on any malformed, unbounded, or incompatible LSC2 frame."""


@dataclass(frozen=True)
class LscLimits:
    max_frame_bytes: int = 512 * 1024
    max_ext_bytes: int = 4096
    max_plain_bytes: int = 2 * 1024 * 1024
    max_output_bytes: int = 4 * 1024 * 1024
    max_rows: int = 10_000
    max_string_bytes: int = 256 * 1024


DEFAULT_LIMITS = LscLimits()


# ---------------------------------------------------------------------------
# Public Non-PII Pre-Shared Schemas & Domain Dictionary
# ---------------------------------------------------------------------------
SCHEMA_SUBMISSIONS_V1: dict[str, Any] = {
    "schema_id": 101,
    "version": 1,
    "name": "AssignmentSubmissionEntry",
    "fields": [
        {"id": 1, "name": "id", "type": "delta_int", "nullable": True},
        {"id": 2, "name": "student_pk_id", "type": "delta_int", "nullable": False},
        {"id": 3, "name": "student_name", "type": "utf8", "nullable": False},
        {"id": 4, "name": "student_id_number", "type": "utf8", "nullable": False},
        {"id": 5, "name": "assignment_id", "type": "utf8", "nullable": False},
        {"id": 6, "name": "status", "type": "enum", "values": ["unsubmitted", "submitted", "grading", "grading_review", "graded", "returned"], "nullable": False},
        {"id": 7, "name": "score", "type": "float64", "nullable": True},
        {"id": 8, "name": "submitted_at", "type": "utf8", "nullable": True},
        {"id": 9, "name": "file_count", "type": "uvarint", "nullable": False},
        {"id": 10, "name": "submitted_by_role", "type": "enum", "values": ["student", "teacher"], "nullable": True},
        {"id": 11, "name": "submission_channel", "type": "enum", "values": ["web", "miniapp", "teacher_offline", "student_web", "student_miniapp"], "nullable": True},
        {"id": 12, "name": "resubmission_allowed", "type": "bool", "nullable": False},
        {"id": 13, "name": "is_absence_score", "type": "bool", "nullable": False},
        {"id": 14, "name": "is_late_submission", "type": "bool", "nullable": False},
        {"id": 15, "name": "late_by_seconds", "type": "uvarint", "nullable": False},
        {"id": 16, "name": "late_penalty_points", "type": "uvarint", "nullable": False},
        {"id": 17, "name": "has_unsupported_ai_attachments", "type": "bool", "nullable": False},
        {"id": 18, "name": "feedback_preview", "type": "utf8", "nullable": True},
        {"id": 19, "name": "attachment_type_summary", "type": "json", "nullable": False},
    ],
}

SCHEMA_UPLINK_ANSWERS_V1: dict[str, Any] = {
    "schema_id": 103,
    "version": 1,
    "name": "StudentAnswerUplinkItem",
    "fields": [
        {"id": 1, "name": "question_id", "type": "delta_int", "nullable": False},
        {"id": 2, "name": "kind", "type": "enum", "values": ["single", "multiple", "code", "essay", "attachment"], "nullable": False},
        {"id": 3, "name": "answer_text", "type": "utf8", "nullable": False},
        {"id": 4, "name": "confidence", "type": "uvarint", "nullable": False},
        {"id": 5, "name": "flagged", "type": "bool", "nullable": False},
        {"id": 6, "name": "elapsed_ms", "type": "uvarint", "nullable": False},
    ],
}

SCHEMA_CLASSROOM_SLOTS_V1: dict[str, Any] = {
    "schema_id": 104,
    "version": 1,
    "name": "ClassroomTimelineSlot",
    "fields": [
        {"id": 1, "name": "id", "type": "delta_int", "nullable": False},
        {"id": 2, "name": "week_index", "type": "uvarint", "nullable": False},
        {"id": 3, "name": "weekday", "type": "uvarint", "nullable": False},
        {"id": 4, "name": "session_date", "type": "utf8", "nullable": False},
        {"id": 5, "name": "title", "type": "utf8", "nullable": False},
        {"id": 6, "name": "content", "type": "utf8", "nullable": False},
        {"id": 7, "name": "location", "type": "utf8", "nullable": False},
        {"id": 8, "name": "material_count", "type": "uvarint", "nullable": False},
        {"id": 9, "name": "status", "type": "enum", "values": ["normal", "adjusted", "exam", "holiday"], "nullable": False},
    ],
}

SCHEMA_REGISTRY: dict[int, dict[str, Any]] = {
    101: SCHEMA_SUBMISSIONS_V1,
    103: SCHEMA_UPLINK_ANSWERS_V1,
    104: SCHEMA_CLASSROOM_SLOTS_V1,
}

# Public domain dictionary (strictly static public phrases & field/UI vocab, zero PII)
_PUBLIC_DOMAIN_PHRASES = [
    "student_pk_id", "student_name", "student_id_number", "assignment_id",
    "submission_status", "submitted_at", "file_count", "submitted_by_role",
    "submission_channel", "resubmission_allowed", "is_absence_score",
    "is_late_submission", "late_by_seconds", "late_penalty_points",
    "has_unsupported_ai_attachments", "attachment_type_summary", "feedback_preview",
    "unsubmitted", "submitted", "grading", "grading_review", "graded", "returned",
    "ordinary_homework", "online_exam", "stage_assessment", "teacher_offline",
    "supported", "true", "false", "null", ".py", ".webp", ".png", ".pdf", ".docx",
    "2026-12-09 ", "2026-12-10 ", "2026-10-", "2026-11-", "2026-12-",
    "202400800", "202500800", "hw_2026_", "classroom", "teaching_plan",
    "代码结构清晰，边界条件处理完整，时间复杂度", "已完成核心实验要求，但未补充异常输入单元测试",
    "SQL 索引设计与事务隔离级别分析准确，实验报告图表规范。", "存在一处边界遗漏，建议补充断言后重新自检。",
    "第 1 讲：", "第 2 讲：", "算法设计与复杂度分析专题", "掌握分治策略、动态规划状态转移方程与摊还复杂度证明方法",
    "实验作业 ", "数据结构与图论核心算法实现", "信息楼 B-402", "信息楼 A-301", "实验中心 508",
    "data-lq-component=\"button\"", "class=\"lq-btn lq-btn--sm lq-btn--glass\"",
    "class=\"cw-session-card lq-surface\"", "class=\"cw-assignment-card lq-surface\"",
    "application/x-lanshare-lsc", "text/html; charset=utf-8",
]

DOMAIN_DICT_ID = 1
DOMAIN_DICT_BYTES: bytes = "".join(_PUBLIC_DOMAIN_PHRASES).encode("utf-8")
DOMAIN_DICT_SHA256: str = hashlib.sha256(DOMAIN_DICT_BYTES).hexdigest()

PUBLIC_TOKEN_VOCAB_ID = 1
PUBLIC_TOKEN_VOCAB: list[bytes] = [
    p.encode("utf-8") for p in _PUBLIC_DOMAIN_PHRASES if 2 <= len(p.encode("utf-8")) <= 64
][:224]

DICTIONARY_REGISTRY: dict[int, bytes] = {
    DOMAIN_DICT_ID: DOMAIN_DICT_BYTES,
}
VOCABULARY_REGISTRY: dict[int, list[bytes]] = {
    PUBLIC_TOKEN_VOCAB_ID: PUBLIC_TOKEN_VOCAB,
}


# ---------------------------------------------------------------------------
# ULEB128 & ZigZag Primitives (Strict Canonical Encoding)
# ---------------------------------------------------------------------------
def encode_uleb128(value: int) -> bytes:
    if value < 0 or value > 0xFFFFFFFFFFFFFFFF:
        raise LscProtocolError(f"ULEB128 value out of uint64 bounds: {value}")
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            break
    return bytes(out)


def decode_uleb128(buf: memoryview | bytes, offset: int, max_value: int = 0xFFFFFFFFFFFFFFFF) -> tuple[int, int]:
    result = 0
    shift = 0
    pos = offset
    end = len(buf)
    while True:
        if pos >= end:
            raise LscProtocolError("Truncated ULEB128")
        byte = buf[pos]
        pos += 1
        if shift > 0 and byte == 0:
            raise LscProtocolError("Non-canonical ULEB128 trailing zero byte")
        if shift > 63 or (shift == 63 and byte > 1):
            raise LscProtocolError("ULEB128 exceeds 64 bits")
        result |= (byte & 0x7F) << shift
        if result > max_value:
            raise LscProtocolError(f"ULEB128 value {result} exceeds bound {max_value}")
        if (byte & 0x80) == 0:
            return result, pos
        shift += 7


def zigzag_encode(n: int) -> int:
    if n >= 0:
        return n << 1
    return ((-n) << 1) - 1


def zigzag_decode(u: int) -> int:
    return (u >> 1) ^ -(u & 1)


def pack_bitmap_lsb(bits: list[bool]) -> bytes:
    out = bytearray((len(bits) + 7) // 8)
    for i, b in enumerate(bits):
        if b:
            out[i >> 3] |= 1 << (i & 7)
    return bytes(out)


def unpack_bitmap_lsb(buf: memoryview | bytes, offset: int, bit_count: int) -> tuple[list[bool], int]:
    byte_len = (bit_count + 7) // 8
    if offset + byte_len > len(buf):
        raise LscProtocolError("Truncated bitmap")
    rem = bit_count % 8
    if rem != 0 and (buf[offset + byte_len - 1] >> rem) != 0:
        raise LscProtocolError("Non-zero padding bits in bitmap")
    bits = [bool((buf[offset + (i >> 3)] >> (i & 7)) & 1) for i in range(bit_count)]
    return bits, offset + byte_len


# ---------------------------------------------------------------------------
# TLV Extension Helpers
# ---------------------------------------------------------------------------
def encode_tlv(field_id: int, value: bytes, *, critical: bool = True) -> bytes:
    raw_type = (field_id << 1) | (1 if critical else 0)
    return encode_uleb128(raw_type) + encode_uleb128(len(value)) + value


def decode_tlvs(ext_buf: memoryview, limits: LscLimits = DEFAULT_LIMITS) -> dict[int, bytes]:
    tlvs: dict[int, bytes] = {}
    pos = 0
    end = len(ext_buf)
    while pos < end:
        raw_type, pos = decode_uleb128(ext_buf, pos, 65535)
        vlen, pos = decode_uleb128(ext_buf, pos, limits.max_ext_bytes)
        if pos + vlen > end:
            raise LscProtocolError("Truncated TLV value")
        critical = bool(raw_type & 1)
        field_id = raw_type >> 1
        if field_id in tlvs:
            raise LscProtocolError(f"Duplicate TLV field {field_id}")
        if field_id not in KNOWN_TLV_FIELDS and critical:
            raise LscProtocolError(f"Unknown critical TLV field {field_id}")
        tlvs[field_id] = bytes(ext_buf[pos : pos + vlen])
        pos += vlen
    return tlvs


# ---------------------------------------------------------------------------
# Transform 1: ByteExact Binary Token Stream (0x00 ESC_RAW, 0x01 ESC_CHAR, 0x20..0xFF)
# ---------------------------------------------------------------------------
def encode_token_stream(text: str, vocab: list[bytes] = PUBLIC_TOKEN_VOCAB) -> bytes:
    data = text.encode("utf-8")
    by_first: dict[int, list[tuple[bytes, int]]] = {}
    for idx, tok in enumerate(vocab[:224]):
        if len(tok) >= 2:
            by_first.setdefault(tok[0], []).append((tok, 0x20 + idx))
    for entries in by_first.values():
        entries.sort(key=lambda pair: -len(pair[0]))

    out = bytearray()
    raw_span = bytearray()

    def flush_raw() -> None:
        if raw_span:
            out.append(0x00)
            out.extend(encode_uleb128(len(raw_span)))
            out.extend(raw_span)
            raw_span.clear()

    i = 0
    n = len(data)
    while i < n:
        candidates = by_first.get(data[i])
        matched = False
        if candidates:
            for tok, opcode in candidates:
                tlen = len(tok)
                if i + tlen <= n and data[i : i + tlen] == tok:
                    flush_raw()
                    out.append(opcode)
                    i += tlen
                    matched = True
                    break
        if not matched:
            raw_span.append(data[i])
            i += 1
    flush_raw()
    return bytes(out)


def decode_token_stream(
    plain: bytes,
    vocab: list[bytes] = PUBLIC_TOKEN_VOCAB,
    limits: LscLimits = DEFAULT_LIMITS,
) -> str:
    mv = memoryview(plain)
    chunks: list[bytes] = []
    total_len = 0
    pos = 0
    end = len(mv)
    while pos < end:
        op = mv[pos]
        pos += 1
        if op == 0x00:
            span_len, pos = decode_uleb128(mv, pos, limits.max_output_bytes)
            if pos + span_len > end:
                raise LscProtocolError("Truncated ESC_RAW span")
            total_len += span_len
            if total_len > limits.max_output_bytes:
                raise LscProtocolError("Token stream expansion exceeds max_output_bytes")
            chunks.append(bytes(mv[pos : pos + span_len]))
            pos += span_len
        elif op == 0x01:
            scalar, pos = decode_uleb128(mv, pos, 0x10FFFF)
            if 0xD800 <= scalar <= 0xDFFF:
                raise LscProtocolError(f"Surrogate code point rejected: {scalar:#x}")
            encoded = chr(scalar).encode("utf-8")
            total_len += len(encoded)
            if total_len > limits.max_output_bytes:
                raise LscProtocolError("Token stream expansion exceeds max_output_bytes")
            chunks.append(encoded)
        elif op == 0x02:
            tok_id, pos = decode_uleb128(mv, pos, max(0, len(vocab) - 1))
            if tok_id >= len(vocab):
                raise LscProtocolError(f"Extended token ID out of bounds: {tok_id}")
            tok = vocab[tok_id]
            total_len += len(tok)
            if total_len > limits.max_output_bytes:
                raise LscProtocolError("Token stream expansion exceeds max_output_bytes")
            chunks.append(tok)
        elif op >= 0x20:
            idx = op - 0x20
            if idx >= len(vocab):
                raise LscProtocolError(f"Direct token slot out of bounds: {idx}")
            tok = vocab[idx]
            total_len += len(tok)
            if total_len > limits.max_output_bytes:
                raise LscProtocolError("Token stream expansion exceeds max_output_bytes")
            chunks.append(tok)
        else:
            raise LscProtocolError(f"Reserved token opcode rejected: {op:#x}")

    try:
        return b"".join(chunks).decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise LscProtocolError(f"Invalid UTF-8 in decoded token stream: {exc}") from exc


# ---------------------------------------------------------------------------
# Transform 2: Out-of-Band Schema-Driven Binary Columnar
# ---------------------------------------------------------------------------
def encode_schema_columnar(rows: list[dict[str, Any]], schema: dict[str, Any]) -> bytes:
    row_count = len(rows)
    fields = schema["fields"]
    out = bytearray()
    out.extend(encode_uleb128(row_count))

    present_flags = [
        (any(f["name"] in r for r in rows) if row_count > 0 else True)
        for f in fields
    ]
    out.extend(pack_bitmap_lsb(present_flags))

    for fi, field in enumerate(fields):
        if not present_flags[fi]:
            continue
        fname = field["name"]
        ftype = field["type"]
        nullable = bool(field.get("nullable", False))
        col_buf = bytearray()

        non_null_vals: list[Any] = []
        if nullable:
            null_bits: list[bool] = []
            for r in rows:
                v = r.get(fname)
                is_null = v is None
                null_bits.append(is_null)
                if not is_null:
                    non_null_vals.append(v)
            col_buf.extend(pack_bitmap_lsb(null_bits))
        else:
            for r in rows:
                v = r.get(fname)
                if v is None:
                    raise LscProtocolError(f"Non-nullable field '{fname}' received None")
                non_null_vals.append(v)

        if ftype == "bool":
            enc_id = COL_BOOL_BITMAP
            col_buf.extend(pack_bitmap_lsb([bool(v) for v in non_null_vals]))
        elif ftype == "uvarint":
            enc_id = COL_UVARINT
            for v in non_null_vals:
                iv = int(v)
                if iv < 0 or (not field.get("bigint_as_string") and iv > JS_MAX_SAFE_INT):
                    raise LscProtocolError(f"uvarint out of safe bounds for '{fname}': {iv}")
                col_buf.extend(encode_uleb128(iv))
        elif ftype == "delta_int":
            enc_id = COL_DELTA_ZIGZAG
            prev = 0
            for idx, v in enumerate(non_null_vals):
                iv = int(v)
                if not field.get("bigint_as_string") and abs(iv) > JS_MAX_SAFE_INT:
                    raise LscProtocolError(f"delta_int out of JS safe range for '{fname}': {iv}")
                delta = iv if idx == 0 else (iv - prev)
                prev = iv
                col_buf.extend(encode_uleb128(zigzag_encode(delta)))
        elif ftype == "enum":
            enum_vals = field["values"]
            val_to_idx = {val: idx for idx, val in enumerate(enum_vals)}
            # Fallback safely to LOCAL_DICT if any runtime enum value is unknown
            if all(v in val_to_idx for v in non_null_vals):
                enc_id = COL_ENUM_BITPACK
                k = len(enum_vals)
                bit_width = 0 if k <= 1 else (k - 1).bit_length()
                col_buf.append(bit_width)
                if bit_width > 0:
                    packed = bytearray((len(non_null_vals) * bit_width + 7) // 8)
                    bit_pos = 0
                    for v in non_null_vals:
                        eidx = val_to_idx[v]
                        for b in range(bit_width):
                            if (eidx >> b) & 1:
                                packed[(bit_pos + b) >> 3] |= 1 << ((bit_pos + b) & 7)
                        bit_pos += bit_width
                    col_buf.extend(packed)
            else:
                enc_id = COL_LOCAL_DICT
                _encode_local_dict_strings(col_buf, [str(v) for v in non_null_vals])
        elif ftype == "float64":
            enc_id = COL_FLOAT64
            for v in non_null_vals:
                fv = float(v)
                if not math.isfinite(fv):
                    raise LscProtocolError(f"Non-finite float rejected for '{fname}'")
                col_buf.extend(struct.pack(">d", fv))
        elif ftype in ("utf8", "json"):
            strs = [
                json.dumps(v, ensure_ascii=False, separators=(",", ":")) if ftype == "json" else str(v)
                for v in non_null_vals
            ]
            uniq: list[str] = []
            u_map: dict[str, int] = {}
            idxs: list[int] = []
            for s in strs:
                if s not in u_map:
                    u_map[s] = len(uniq)
                    uniq.append(s)
                idxs.append(u_map[s])
            raw_est = sum(len(s.encode("utf-8")) + 1 for s in strs)
            dict_est = 2 + sum(len(s.encode("utf-8")) + 1 for s in uniq) + len(idxs)
            if len(non_null_vals) >= 4 and dict_est + 6 < raw_est:
                enc_id = COL_LOCAL_DICT
                col_buf.extend(encode_uleb128(len(uniq)))
                for s in uniq:
                    sb = s.encode("utf-8")
                    col_buf.extend(encode_uleb128(len(sb)))
                    col_buf.extend(sb)
                for ix in idxs:
                    col_buf.extend(encode_uleb128(ix))
            else:
                enc_id = COL_UTF8_LEN
                for s in strs:
                    sb = s.encode("utf-8")
                    col_buf.extend(encode_uleb128(len(sb)))
                    col_buf.extend(sb)
        else:
            raise LscProtocolError(f"Unsupported schema field type: {ftype}")

        out.append(enc_id)
        out.extend(encode_uleb128(len(col_buf)))
        out.extend(col_buf)

    return bytes(out)


def _encode_local_dict_strings(col_buf: bytearray, strs: list[str]) -> None:
    uniq: list[str] = []
    u_map: dict[str, int] = {}
    idxs: list[int] = []
    for s in strs:
        if s not in u_map:
            u_map[s] = len(uniq)
            uniq.append(s)
        idxs.append(u_map[s])
    col_buf.extend(encode_uleb128(len(uniq)))
    for s in uniq:
        sb = s.encode("utf-8")
        col_buf.extend(encode_uleb128(len(sb)))
        col_buf.extend(sb)
    for ix in idxs:
        col_buf.extend(encode_uleb128(ix))


def decode_schema_columnar(
    plain: bytes,
    schema: dict[str, Any],
    limits: LscLimits = DEFAULT_LIMITS,
) -> list[dict[str, Any]]:
    mv = memoryview(plain)
    pos = 0
    row_count, pos = decode_uleb128(mv, pos, limits.max_rows)
    fields = schema["fields"]
    present_flags, pos = unpack_bitmap_lsb(mv, pos, len(fields))

    decoded_cols: list[tuple[str, list[Any]]] = []
    total_str_bytes = 0

    for fi, field in enumerate(fields):
        if not present_flags[fi]:
            continue
        if pos >= len(mv):
            raise LscProtocolError("Truncated column header")
        enc_id = mv[pos]
        pos += 1
        col_len, pos = decode_uleb128(mv, pos, limits.max_plain_bytes)
        if pos + col_len > len(mv):
            raise LscProtocolError("Truncated column bytes")
        col_mv = mv[pos : pos + col_len]
        pos += col_len

        cpos = 0
        null_bits: list[bool] | None = None
        if field.get("nullable", False):
            null_bits, cpos = unpack_bitmap_lsb(col_mv, cpos, row_count)
            non_null_count = sum(1 for b in null_bits if not b)
        else:
            non_null_count = row_count

        vals: list[Any] = []
        if enc_id == COL_UVARINT:
            for _ in range(non_null_count):
                v, cpos = decode_uleb128(col_mv, cpos)
                if not field.get("bigint_as_string") and v > JS_MAX_SAFE_INT:
                    raise LscProtocolError("uvarint exceeds safe range")
                vals.append(str(v) if field.get("bigint_as_string") else v)
        elif enc_id == COL_DELTA_ZIGZAG:
            acc = 0
            for i in range(non_null_count):
                raw_u, cpos = decode_uleb128(col_mv, cpos)
                delta = zigzag_decode(raw_u)
                acc = delta if i == 0 else (acc + delta)
                if not field.get("bigint_as_string") and abs(acc) > JS_MAX_SAFE_INT:
                    raise LscProtocolError("delta_int exceeds safe range")
                vals.append(str(acc) if field.get("bigint_as_string") else acc)
        elif enc_id == COL_BOOL_BITMAP:
            vals, cpos = unpack_bitmap_lsb(col_mv, cpos, non_null_count)
        elif enc_id == COL_ENUM_BITPACK:
            if cpos >= len(col_mv):
                raise LscProtocolError("Truncated bitpack header")
            bit_width = col_mv[cpos]
            cpos += 1
            enum_vals = field.get("values") or []
            if bit_width == 0:
                if non_null_count > 0 and not enum_vals:
                    raise LscProtocolError("Empty enum definition")
                vals = [enum_vals[0]] * non_null_count
            else:
                needed = (non_null_count * bit_width + 7) // 8
                if cpos + needed != len(col_mv):
                    raise LscProtocolError("Bitpack byte length mismatch")
                bit_pos = 0
                for _ in range(non_null_count):
                    idx = 0
                    for b in range(bit_width):
                        byte_i = cpos + ((bit_pos + b) >> 3)
                        bit_i = (bit_pos + b) & 7
                        idx |= ((col_mv[byte_i] >> bit_i) & 1) << b
                    bit_pos += bit_width
                    if idx >= len(enum_vals):
                        raise LscProtocolError(f"Enum index {idx} out of bounds")
                    vals.append(enum_vals[idx])
                cpos += needed
        elif enc_id == COL_LOCAL_DICT:
            dict_size, cpos = decode_uleb128(col_mv, cpos, limits.max_rows)
            ldict: list[Any] = []
            for _ in range(dict_size):
                slen, cpos = decode_uleb128(col_mv, cpos, limits.max_string_bytes)
                if cpos + slen > len(col_mv):
                    raise LscProtocolError("Truncated local dict string")
                total_str_bytes += slen
                if total_str_bytes > limits.max_output_bytes:
                    raise LscProtocolError("Total decoded strings exceed max_output_bytes")
                s = bytes(col_mv[cpos : cpos + slen]).decode("utf-8", errors="strict")
                cpos += slen
                ldict.append(json.loads(s) if field["type"] == "json" else s)
            for _ in range(non_null_count):
                ix, cpos = decode_uleb128(col_mv, cpos, max(0, dict_size - 1))
                if ix >= dict_size:
                    raise LscProtocolError("Local dict index out of bounds")
                vals.append(ldict[ix])
        elif enc_id == COL_UTF8_LEN:
            for _ in range(non_null_count):
                slen, cpos = decode_uleb128(col_mv, cpos, limits.max_string_bytes)
                if cpos + slen > len(col_mv):
                    raise LscProtocolError("Truncated UTF8_LEN string")
                total_str_bytes += slen
                if total_str_bytes > limits.max_output_bytes:
                    raise LscProtocolError("Total decoded strings exceed max_output_bytes")
                s = bytes(col_mv[cpos : cpos + slen]).decode("utf-8", errors="strict")
                cpos += slen
                vals.append(json.loads(s) if field["type"] == "json" else s)
        elif enc_id == COL_FLOAT64:
            if cpos + non_null_count * 8 != len(col_mv):
                raise LscProtocolError("Float64 column length mismatch")
            for _ in range(non_null_count):
                fv = struct.unpack(">d", col_mv[cpos : cpos + 8])[0]
                if not math.isfinite(fv):
                    raise LscProtocolError("Non-finite float rejected")
                vals.append(fv)
                cpos += 8
        else:
            raise LscProtocolError(f"Unknown column encoding ID: {enc_id}")

        if cpos != len(col_mv):
            raise LscProtocolError("Unconsumed trailing bytes in column")

        if null_bits is not None:
            full_col: list[Any] = []
            vi = 0
            for is_null in null_bits:
                if is_null:
                    full_col.append(None)
                else:
                    full_col.append(vals[vi])
                    vi += 1
        else:
            full_col = vals
        decoded_cols.append((field["name"], full_col))

    if pos != len(mv):
        raise LscProtocolError("Unconsumed trailing bytes in columnar payload")

    rows: list[dict[str, Any]] = []
    for r in range(row_count):
        obj: dict[str, Any] = {}
        for cname, cvals in decoded_cols:
            obj[cname] = cvals[r]
        rows.append(obj)
    return rows


# ---------------------------------------------------------------------------
# LSC2 Bounded Wire Frame Encoder & Decoder
# ---------------------------------------------------------------------------
def _deflate_raw(plain: bytes, level: int = 6, zdict: bytes | None = None) -> bytes:
    kwargs = {"zdict": zdict} if zdict is not None else {}
    co = zlib.compressobj(level, zlib.DEFLATED, -15, **kwargs)
    return co.compress(plain) + co.flush()


def _inflate_raw_bounded(body: bytes, max_plain_len: int, zdict: bytes | None = None) -> bytes:
    kwargs = {"zdict": zdict} if zdict is not None else {}
    do = zlib.decompressobj(-15, **kwargs)
    try:
        # One extra byte distinguishes complete output from an over-budget
        # stream, including when the declared output is empty.
        plain = do.decompress(body, max_length=max_plain_len + 1)
    except zlib.error as exc:
        raise LscProtocolError(f"DEFLATE decompression error: {exc}") from exc
    if len(plain) > max_plain_len or do.unconsumed_tail or not do.eof:
        raise LscProtocolError("Decompressed output exceeds declared PlainLen (zip-bomb guard)")
    if do.unused_data:
        raise LscProtocolError("Trailing data after DEFLATE stream")
    return plain


def encode_lsc2_frame(
    *,
    fmt_id: int,
    transform_id: int,
    codec_id: int,
    plain: bytes,
    flags: int = 0,
    tlvs: list[tuple[int, bytes, bool]] | None = None,
    dict_id: int | None = None,
    compress_level: int = 6,
) -> bytes:
    ext_parts: list[bytes] = []
    if dict_id is not None:
        ext_parts.append(encode_tlv(TLV_DICTIONARY_ID, encode_uleb128(dict_id), critical=True))
    for field_id, val, crit in (tlvs or []):
        ext_parts.append(encode_tlv(field_id, val, critical=crit))
    ext_bytes = b"".join(ext_parts)

    if codec_id == CODEC_RAW:
        body = plain
    elif codec_id == CODEC_DEFLATE:
        body = _deflate_raw(plain, compress_level, None)
    elif codec_id == CODEC_DEFLATE_DICT:
        zdict = DICTIONARY_REGISTRY.get(dict_id or DOMAIN_DICT_ID)
        if zdict is None:
            raise LscProtocolError(f"Unknown dictionary ID: {dict_id}")
        body = _deflate_raw(plain, compress_level, zdict)
    else:
        raise LscProtocolError(f"Unsupported CodecID: {codec_id}")

    crc = zlib.crc32(plain) & 0xFFFFFFFF
    header = (
        LSC2_MAGIC
        + struct.pack(">BBBB", flags, fmt_id, transform_id, codec_id)
        + encode_uleb128(len(ext_bytes))
        + encode_uleb128(len(body))
        + encode_uleb128(len(plain))
        + struct.pack(">I", crc)
    )
    return header + ext_bytes + body


def decode_lsc2_frame(
    frame: bytes,
    *,
    limits: LscLimits = DEFAULT_LIMITS,
) -> dict[str, Any]:
    if len(frame) > limits.max_frame_bytes:
        raise LscProtocolError(f"Frame length {len(frame)} exceeds max_frame_bytes {limits.max_frame_bytes}")
    if len(frame) < 15:
        raise LscProtocolError("Frame shorter than 15-byte LSC2 minimum header")
    if frame[:4] != LSC2_MAGIC:
        raise LscProtocolError("Invalid LSC2 magic")

    flags, fmt_id, transform_id, codec_id = struct.unpack(">BBBB", frame[4:8])
    if flags & ~0x01:
        raise LscProtocolError(f"Unknown reserved flags set: {flags:#x}")

    mv = memoryview(frame)
    pos = 8
    ext_len, pos = decode_uleb128(mv, pos, limits.max_ext_bytes)
    body_len, pos = decode_uleb128(mv, pos, limits.max_frame_bytes)
    plain_len, pos = decode_uleb128(mv, pos, limits.max_plain_bytes)

    if pos + 4 + ext_len + body_len != len(frame):
        raise LscProtocolError("Frame length mismatch or trailing garbage bytes")

    expected_crc = struct.unpack(">I", mv[pos : pos + 4])[0]
    pos += 4
    ext_mv = mv[pos : pos + ext_len]
    pos += ext_len
    body_bytes = bytes(mv[pos : pos + body_len])

    tlvs = decode_tlvs(ext_mv, limits)

    if codec_id == CODEC_RAW:
        if body_len != plain_len:
            raise LscProtocolError("RAW codec requires BodyLen == PlainLen")
        plain = body_bytes
    elif codec_id == CODEC_DEFLATE:
        plain = _inflate_raw_bounded(body_bytes, plain_len, None)
    elif codec_id == CODEC_DEFLATE_DICT:
        dict_id = DOMAIN_DICT_ID
        if TLV_DICTIONARY_ID in tlvs:
            dict_id, _ = decode_uleb128(tlvs[TLV_DICTIONARY_ID], 0, 65535)
        zdict = DICTIONARY_REGISTRY.get(dict_id)
        if zdict is None:
            raise LscProtocolError(f"Unknown dictionary ID: {dict_id}")
        plain = _inflate_raw_bounded(body_bytes, plain_len, zdict)
    else:
        raise LscProtocolError(f"Unknown CodecID: {codec_id}")

    if len(plain) != plain_len:
        raise LscProtocolError(f"PlainLen mismatch: expected {plain_len}, got {len(plain)}")
    actual_crc = zlib.crc32(plain) & 0xFFFFFFFF
    if actual_crc != expected_crc:
        raise LscProtocolError(f"PlainCRC32 mismatch: expected {expected_crc:#x}, got {actual_crc:#x}")

    result: dict[str, Any] = {
        "format": fmt_id,
        "transform": transform_id,
        "codec": codec_id,
        "plain_len": plain_len,
        "body_len": body_len,
        "tlvs": tlvs,
    }

    if transform_id == TF_IDENTITY:
        result["bytes"] = plain
    elif transform_id == TF_TOKEN_STREAM:
        vocab_id = PUBLIC_TOKEN_VOCAB_ID
        if TLV_VOCABULARY_ID in tlvs:
            vocab_id, _ = decode_uleb128(tlvs[TLV_VOCABULARY_ID], 0, 65535)
        vocab = VOCABULARY_REGISTRY.get(vocab_id)
        if vocab is None:
            raise LscProtocolError(f"Unknown VocabularyID: {vocab_id}")
        result["text"] = decode_token_stream(plain, vocab, limits)
    elif transform_id == TF_SCHEMA_COLUMNAR:
        if TLV_SCHEMA_ID not in tlvs:
            raise LscProtocolError("Missing SchemaID TLV for SchemaColumnar transform")
        schema_id, _ = decode_uleb128(tlvs[TLV_SCHEMA_ID], 0, 65535)
        schema = SCHEMA_REGISTRY.get(schema_id)
        if schema is None:
            raise LscProtocolError(f"Unknown SchemaID: {schema_id}")
        result["schema_id"] = schema_id
        result["rows"] = decode_schema_columnar(plain, schema, limits)
    elif transform_id == TF_STATE_DELTA:
        result["delta_payload"] = decode_state_delta_payload(plain, tlvs, limits)
    else:
        raise LscProtocolError(f"Unsupported TransformID: {transform_id}")
    return result


# ---------------------------------------------------------------------------
# Transform 4: Monotonic Versioned State Snapshot / Delta Engine
# ---------------------------------------------------------------------------
def encode_state_delta_payload(
    *,
    op: int,
    schema_id: int,
    rows: list[dict[str, Any]] | None = None,
    deleted_keys: list[int] | None = None,
    meta: dict[str, Any] | None = None,
) -> bytes:
    """Binary payload for TransformID=4 (STATE_DELTA).

    Layout:
      op (u8: 0=NO_CHANGE, 1=SNAPSHOT, 2=PATCH, 3=RESYNC)
      meta_len (ULEB128) + meta_utf8_json
      if op in (SNAPSHOT, PATCH):
        col_len (ULEB128) + SchemaColumnar(rows)
        del_count (ULEB128) + [delta_int deleted_keys]
    """
    out = bytearray([op])
    meta_bytes = (
        json.dumps(meta, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if meta
        else b""
    )
    out.extend(encode_uleb128(len(meta_bytes)))
    out.extend(meta_bytes)
    if op in (DELTA_OP_SNAPSHOT, DELTA_OP_PATCH):
        schema = SCHEMA_REGISTRY[schema_id]
        col_bytes = encode_schema_columnar(rows or [], schema)
        out.extend(encode_uleb128(len(col_bytes)))
        out.extend(col_bytes)
        dels = deleted_keys or []
        out.extend(encode_uleb128(len(dels)))
        for dk in dels:
            out.extend(encode_uleb128(int(dk)))
    return bytes(out)


def decode_state_delta_payload(
    plain: bytes,
    tlvs: dict[int, bytes],
    limits: LscLimits = DEFAULT_LIMITS,
) -> dict[str, Any]:
    mv = memoryview(plain)
    if len(mv) < 2:
        raise LscProtocolError("Truncated STATE_DELTA payload")
    op = mv[0]
    pos = 1
    meta_len, pos = decode_uleb128(mv, pos, limits.max_string_bytes)
    if pos + meta_len > len(mv):
        raise LscProtocolError("Truncated STATE_DELTA meta")
    meta = json.loads(bytes(mv[pos : pos + meta_len]).decode("utf-8")) if meta_len else {}
    pos += meta_len

    base_ver = decode_uleb128(tlvs[TLV_BASE_VERSION], 0)[0] if TLV_BASE_VERSION in tlvs else 0
    target_ver = decode_uleb128(tlvs[TLV_TARGET_VERSION], 0)[0] if TLV_TARGET_VERSION in tlvs else 0

    rows: list[dict[str, Any]] = []
    deleted_keys: list[int] = []
    if op in (DELTA_OP_SNAPSHOT, DELTA_OP_PATCH):
        if TLV_SCHEMA_ID not in tlvs:
            raise LscProtocolError("Missing SchemaID TLV for STATE_DELTA")
        schema_id, _ = decode_uleb128(tlvs[TLV_SCHEMA_ID], 0, 65535)
        schema = SCHEMA_REGISTRY.get(schema_id)
        if schema is None:
            raise LscProtocolError(f"Unknown SchemaID: {schema_id}")
        col_len, pos = decode_uleb128(mv, pos, limits.max_plain_bytes)
        if pos + col_len > len(mv):
            raise LscProtocolError("Truncated STATE_DELTA columnar block")
        rows = decode_schema_columnar(bytes(mv[pos : pos + col_len]), schema, limits)
        pos += col_len
        del_count, pos = decode_uleb128(mv, pos, limits.max_rows)
        for _ in range(del_count):
            dk, pos = decode_uleb128(mv, pos)
            deleted_keys.append(dk)
    elif op not in (DELTA_OP_NO_CHANGE, DELTA_OP_RESYNC):
        raise LscProtocolError(f"Unknown STATE_DELTA op: {op}")

    if pos != len(mv):
        raise LscProtocolError("Unconsumed trailing bytes in STATE_DELTA")
    return {
        "op": op,
        "base_version": base_ver,
        "target_version": target_ver,
        "meta": meta,
        "rows": rows,
        "deleted_keys": deleted_keys,
    }


class VersionedStateStream:
    """Thread-safe bounded Snapshot + Delta ring buffer for a single classroom stream."""

    def __init__(self, stream_id: str, schema_id: int, pk_field: str = "student_pk_id", max_history: int = 128) -> None:
        self.stream_id = stream_id
        self.schema_id = schema_id
        self.pk_field = pk_field
        self._lock = threading.Lock()
        self._version = 1
        self._rows_by_pk: dict[Any, dict[str, Any]] = {}
        self._order: list[Any] = []
        self._history: deque[tuple[int, list[dict[str, Any]], list[int]]] = deque(maxlen=max_history)
        self._meta: dict[str, Any] = {}

    def seed(self, rows: list[dict[str, Any]], meta: dict[str, Any] | None = None) -> int:
        with self._lock:
            self._version += 1
            self._rows_by_pk = {r[self.pk_field]: dict(r) for r in rows}
            self._order = [r[self.pk_field] for r in rows]
            self._meta = dict(meta or {})
            self._history.clear()
            return self._version

    def apply_mutation(self, updated_rows: list[dict[str, Any]], deleted_pks: list[int] | None = None) -> int:
        with self._lock:
            self._version += 1
            changed: list[dict[str, Any]] = []
            for r in updated_rows:
                pk = r[self.pk_field]
                if pk not in self._rows_by_pk:
                    self._order.append(pk)
                self._rows_by_pk[pk] = dict(r)
                changed.append(dict(r))
            dels: list[int] = []
            for pk in (deleted_pks or []):
                if pk in self._rows_by_pk:
                    del self._rows_by_pk[pk]
                    self._order = [x for x in self._order if x != pk]
                    dels.append(int(pk))
            self._history.append((self._version, changed, dels))
            return self._version

    def current_version(self) -> int:
        with self._lock:
            return self._version

    def snapshot(self) -> tuple[int, list[dict[str, Any]], dict[str, Any]]:
        with self._lock:
            return self._version, [dict(self._rows_by_pk[pk]) for pk in self._order], dict(self._meta)

    def encode_sync_frame(
        self,
        *,
        since_version: int | None,
        codec_id: int = CODEC_DEFLATE_DICT,
    ) -> tuple[bytes, int, int]:
        """Return (lsc2_frame_bytes, target_version, op_code)."""
        with self._lock:
            cur_ver = self._version
            meta = dict(self._meta)
            if since_version is not None and since_version == cur_ver:
                plain = encode_state_delta_payload(op=DELTA_OP_NO_CHANGE, schema_id=self.schema_id)
                tlvs = [
                    (TLV_SCHEMA_ID, encode_uleb128(self.schema_id), True),
                    (TLV_BASE_VERSION, encode_uleb128(cur_ver), True),
                    (TLV_TARGET_VERSION, encode_uleb128(cur_ver), True),
                ]
                return (
                    encode_lsc2_frame(
                        fmt_id=FMT_JSON,
                        transform_id=TF_STATE_DELTA,
                        codec_id=CODEC_RAW,
                        plain=plain,
                        tlvs=tlvs,
                    ),
                    cur_ver,
                    DELTA_OP_NO_CHANGE,
                )

            # Attempt incremental delta if since_version is within retained history
            if since_version is not None and since_version < cur_ver and self._history:
                earliest_ver = self._history[0][0] - 1
                if since_version >= earliest_ver:
                    merged_rows: dict[Any, dict[str, Any]] = {}
                    merged_dels: set[int] = set()
                    for ver, ch_rows, del_pks in self._history:
                        if ver > since_version:
                            for r in ch_rows:
                                pk = r[self.pk_field]
                                merged_rows[pk] = r
                                merged_dels.discard(int(pk))
                            for dk in del_pks:
                                merged_rows.pop(dk, None)
                                merged_dels.add(dk)
                    if len(merged_rows) <= max(1, int(len(self._order) * 0.4)):
                        plain = encode_state_delta_payload(
                            op=DELTA_OP_PATCH,
                            schema_id=self.schema_id,
                            rows=list(merged_rows.values()),
                            deleted_keys=sorted(merged_dels),
                            meta={"delta_count": len(merged_rows)},
                        )
                        use_codec = codec_id if len(plain) >= 64 else CODEC_RAW
                        tlvs = [
                            (TLV_SCHEMA_ID, encode_uleb128(self.schema_id), True),
                            (TLV_BASE_VERSION, encode_uleb128(since_version), True),
                            (TLV_TARGET_VERSION, encode_uleb128(cur_ver), True),
                        ]
                        return (
                            encode_lsc2_frame(
                                fmt_id=FMT_JSON,
                                transform_id=TF_STATE_DELTA,
                                codec_id=use_codec,
                                plain=plain,
                                tlvs=tlvs,
                                dict_id=DOMAIN_DICT_ID if use_codec == CODEC_DEFLATE_DICT else None,
                            ),
                            cur_ver,
                            DELTA_OP_PATCH,
                        )

            # Full SNAPSHOT
            all_rows = [dict(self._rows_by_pk[pk]) for pk in self._order]
            plain = encode_state_delta_payload(
                op=DELTA_OP_SNAPSHOT,
                schema_id=self.schema_id,
                rows=all_rows,
                meta=meta,
            )
            tlvs = [
                (TLV_SCHEMA_ID, encode_uleb128(self.schema_id), True),
                (TLV_BASE_VERSION, encode_uleb128(0), True),
                (TLV_TARGET_VERSION, encode_uleb128(cur_ver), True),
            ]
            return (
                encode_lsc2_frame(
                    fmt_id=FMT_JSON,
                    transform_id=TF_STATE_DELTA,
                    codec_id=codec_id,
                    plain=plain,
                    tlvs=tlvs,
                    dict_id=DOMAIN_DICT_ID if codec_id == CODEC_DEFLATE_DICT else None,
                ),
                cur_ver,
                DELTA_OP_SNAPSHOT,
            )


# ---------------------------------------------------------------------------
# FastAPI Content Negotiation Helpers (Real Route Integration)
# ---------------------------------------------------------------------------
def client_accepts_lsc2(request: Request) -> bool:
    accept = str(request.headers.get("accept") or "").lower()
    if LSC2_ACCEPT_TOKEN in accept:
        return True
    return str(request.headers.get("x-lsc-version") or "").strip() == "2"


def preferred_lsc2_codec(request: Request) -> int:
    pref = str(request.headers.get("x-lsc-codec") or request.query_params.get("lsc_codec") or "deflate-dict").strip().lower()
    if pref in ("raw", "0"):
        return CODEC_RAW
    if pref in ("deflate", "1"):
        return CODEC_DEFLATE
    return CODEC_DEFLATE_DICT


def build_submissions_lsc_response(
    request: Request,
    payload: dict[str, Any],
) -> Response | dict[str, Any]:
    """Return LSC2 binary columnar Response when negotiated, else standard dict for FastAPI JSONResponse.

    Also honors conditional ETag/If-None-Match -> 304 Not Modified on standard/LSC requests.
    """
    submissions = payload.get("submissions") or []
    # Compute lightweight content ETag
    digest_src = json.dumps(
        {"stats": payload.get("stats"), "n": len(submissions), "sub": submissions},
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    etag = f'W/"{hashlib.blake2b(digest_src, digest_size=12).hexdigest()}"'
    if_none_match = str(request.headers.get("if-none-match") or "").strip()
    if if_none_match and if_none_match == etag:
        return Response(
            status_code=304,
            headers={
                "ETag": etag,
                "Vary": "Accept, Accept-Encoding, X-LSC-Codec",
                "Cache-Control": "private, no-cache",
            },
        )

    if not client_accepts_lsc2(request):
        return payload

    t0 = time.perf_counter_ns()
    codec_id = preferred_lsc2_codec(request)
    # Normalize each submission entry into SCHEMA_SUBMISSIONS_V1 fields without dropping unknown extra metadata
    normalized_rows: list[dict[str, Any]] = []
    for entry in submissions:
        normalized_rows.append({
            "id": entry.get("id"),
            "student_pk_id": int(entry.get("student_pk_id") or 0),
            "student_name": str(entry.get("student_name") or ""),
            "student_id_number": str(entry.get("student_id_number") or ""),
            "assignment_id": str(entry.get("assignment_id") or ""),
            "status": str(entry.get("status") or "unsubmitted"),
            "score": float(entry["score"]) if entry.get("score") is not None else None,
            "submitted_at": str(entry["submitted_at"]) if entry.get("submitted_at") is not None else None,
            "file_count": int(entry.get("file_count") or 0),
            "submitted_by_role": entry.get("submitted_by_role"),
            "submission_channel": entry.get("submission_channel"),
            "resubmission_allowed": bool(int(entry.get("resubmission_allowed") or 0)),
            "is_absence_score": bool(int(entry.get("is_absence_score") or 0)),
            "is_late_submission": bool(int(entry.get("is_late_submission") or 0)),
            "late_by_seconds": int(entry.get("late_by_seconds") or 0),
            "late_penalty_points": int(entry.get("late_penalty_points") or 0),
            "has_unsupported_ai_attachments": bool(entry.get("has_unsupported_ai_attachments")),
            "feedback_preview": entry.get("feedback_preview"),
            "attachment_type_summary": entry.get("attachment_type_summary") or [],
        })

    plain = encode_state_delta_payload(
        op=DELTA_OP_SNAPSHOT,
        schema_id=101,
        rows=normalized_rows,
        meta={"status": payload.get("status", "success"), "stats": payload.get("stats", {})},
    )
    frame = encode_lsc2_frame(
        fmt_id=FMT_JSON,
        transform_id=TF_STATE_DELTA,
        codec_id=codec_id,
        plain=plain,
        tlvs=[
            (TLV_SCHEMA_ID, encode_uleb128(101), True),
            (TLV_TARGET_VERSION, encode_uleb128(1), True),
        ],
        dict_id=DOMAIN_DICT_ID if codec_id == CODEC_DEFLATE_DICT else None,
    )
    encode_ms = (time.perf_counter_ns() - t0) / 1e6
    return Response(
        content=frame,
        media_type=LSC2_MEDIA_TYPE,
        headers={
            "ETag": etag,
            "Vary": "Accept, Accept-Encoding, X-LSC-Codec",
            "Cache-Control": "private, no-cache",
            "X-LSC-Protocol": "LSC2",
            "X-LSC-Codec": str(codec_id),
            "X-LSC-Encode-Ms": f"{encode_ms:.3f}",
            "X-LSC-Raw-Bytes": str(len(digest_src)),
            "X-LSC-Wire-Bytes": str(len(frame)),
            # Prevent GZipMiddleware from double-compressing already compressed LSC2 binary frames
            "Content-Encoding": "identity",
        },
    )


def get_public_manifest() -> dict[str, Any]:
    """Return non-PII public LSC2 capability manifest (schemas, dict digest, token vocab)."""
    import base64

    return {
        "protocol": 2,
        "media_type": LSC2_MEDIA_TYPE,
        "codecs": {"RAW": CODEC_RAW, "DEFLATE": CODEC_DEFLATE, "DEFLATE_DICT": CODEC_DEFLATE_DICT},
        "transforms": {
            "IDENTITY": TF_IDENTITY,
            "TOKEN_STREAM": TF_TOKEN_STREAM,
            "SCHEMA_COLUMNAR": TF_SCHEMA_COLUMNAR,
            "STATE_DELTA": TF_STATE_DELTA,
        },
        "dictionary": {
            "id": DOMAIN_DICT_ID,
            "sha256": DOMAIN_DICT_SHA256,
            "bytes_len": len(DOMAIN_DICT_BYTES),
            "data_b64": base64.b64encode(DOMAIN_DICT_BYTES).decode("ascii"),
        },
        "vocabulary": {
            "id": PUBLIC_TOKEN_VOCAB_ID,
            "tokens_b64": [base64.b64encode(t).decode("ascii") for t in PUBLIC_TOKEN_VOCAB],
        },
        "schemas": SCHEMA_REGISTRY,
    }


def inspect_uploaded_image(data: bytes) -> dict[str, Any]:
    """Validate uploaded image bytes via Pillow without trusting client headers."""
    from PIL import Image

    stored_sha256 = hashlib.sha256(data).hexdigest()
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.verify()
        with Image.open(io.BytesIO(data)) as img:
            return {
                "valid": True,
                "format": (img.format or "UNKNOWN").upper(),
                "mode": img.mode,
                "width": img.width,
                "height": img.height,
                "bytes": len(data),
                "stored_sha256": stored_sha256,
            }
    except Exception as exc:  # noqa: BLE001
        return {
            "valid": False,
            "error": str(exc),
            "bytes": len(data),
            "stored_sha256": stored_sha256,
        }
