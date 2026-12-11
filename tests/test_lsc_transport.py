"""Isolated unit & Python<->JS cross-language tests for LSC-v2 optimal transport."""
from __future__ import annotations

import base64
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from fastapi.testclient import TestClient

from classroom_app.services.lsc_transport_service import (
    CODEC_DEFLATE,
    CODEC_DEFLATE_DICT,
    CODEC_RAW,
    DELTA_OP_NO_CHANGE,
    DELTA_OP_PATCH,
    DELTA_OP_SNAPSHOT,
    DOMAIN_DICT_ID,
    FMT_HTML,
    FMT_JSON,
    FMT_OPAQUE,
    LscLimits,
    LscProtocolError,
    SCHEMA_SUBMISSIONS_V1,
    SCHEMA_UPLINK_ANSWERS_V1,
    TF_IDENTITY,
    TF_SCHEMA_COLUMNAR,
    TF_STATE_DELTA,
    TF_TOKEN_STREAM,
    TLV_SCHEMA_ID,
    VersionedStateStream,
    decode_lsc2_frame,
    encode_lsc2_frame,
    encode_schema_columnar,
    encode_token_stream,
    encode_uleb128,
    get_public_manifest,
)

ROOT = Path(__file__).resolve().parents[1]


class LscTransportUnitTests(unittest.TestCase):
    def test_minimal_golden_vector_matches_spec(self):
        frame = encode_lsc2_frame(
            fmt_id=FMT_OPAQUE,
            transform_id=TF_IDENTITY,
            codec_id=CODEC_RAW,
            plain=b"abc",
        )
        self.assertEqual("4c 53 43 32 00 00 00 00 00 03 03 35 24 41 c2 61 62 63", frame.hex(" "))
        decoded = decode_lsc2_frame(frame)
        self.assertEqual(b"abc", decoded["bytes"])

    def test_zip_bomb_and_malformed_frames_rejected_before_allocation(self):
        bomb_frame = encode_lsc2_frame(
            fmt_id=FMT_OPAQUE,
            transform_id=TF_IDENTITY,
            codec_id=CODEC_DEFLATE,
            plain=b"\x00" * (256 * 1024),
        )
        strict_limits = LscLimits(max_plain_bytes=16 * 1024)
        with self.assertRaises(LscProtocolError):
            decode_lsc2_frame(bomb_frame, limits=strict_limits)

        valid = encode_lsc2_frame(
            fmt_id=FMT_OPAQUE,
            transform_id=TF_IDENTITY,
            codec_id=CODEC_RAW,
            plain=b"hello",
        )
        # Trailing garbage rejected
        with self.assertRaises(LscProtocolError):
            decode_lsc2_frame(valid + b"\x00")
        # CRC bitflip rejected
        flipped = bytearray(valid)
        flipped[12] ^= 0xFF
        with self.assertRaises(LscProtocolError):
            decode_lsc2_frame(bytes(flipped))

    def test_token_stream_unicode_bijection_including_ext_b_zwj_and_pua(self):
        sample = '学生张䶮、李𪚥、王𠮷提交🧪👨‍👩‍👧‍👦作业\uE000\uE123 data-lq-component="button"\x00'
        plain = encode_token_stream(sample)
        frame = encode_lsc2_frame(
            fmt_id=FMT_HTML,
            transform_id=TF_TOKEN_STREAM,
            codec_id=CODEC_DEFLATE_DICT,
            plain=plain,
            dict_id=DOMAIN_DICT_ID,
        )
        decoded = decode_lsc2_frame(frame)
        self.assertEqual(sample, decoded["text"])

    def test_state_stream_snapshot_no_change_patch_and_resync(self):
        stream = VersionedStateStream("test-stream", schema_id=101, pk_field="student_pk_id")
        rows = [
            {
                "id": 1001 if i < 2 else None,
                "student_pk_id": 100 + i,
                "student_name": ["张䶮", "李𪚥", "王𠮷", "赵🧪"][i],
                "student_id_number": f"20240080010{i}",
                "assignment_id": "hw1",
                "status": "graded" if i < 2 else "unsubmitted",
                "score": 95.0 if i == 0 else (88.5 if i == 1 else None),
                "submitted_at": "2026-12-10 08:00:00" if i < 2 else None,
                "file_count": 2 if i < 2 else 0,
                "submitted_by_role": "student" if i < 2 else None,
                "submission_channel": "web" if i < 2 else None,
                "resubmission_allowed": False,
                "is_absence_score": False,
                "is_late_submission": i == 1,
                "late_by_seconds": 120 if i == 1 else 0,
                "late_penalty_points": 5 if i == 1 else 0,
                "has_unsupported_ai_attachments": False,
                "feedback_preview": "通过" if i == 0 else None,
                "attachment_type_summary": [{"ext": ".py", "count": 1, "supported": True}] if i < 2 else [],
            }
            for i in range(4)
        ]
        v1 = stream.seed(rows, meta={"total": 4})
        snap_frame, snap_ver, op = stream.encode_sync_frame(since_version=None, codec_id=CODEC_DEFLATE_DICT)
        self.assertEqual(DELTA_OP_SNAPSHOT, op)
        self.assertEqual(v1, snap_ver)
        dec_snap = decode_lsc2_frame(snap_frame)["delta_payload"]
        self.assertEqual(rows, dec_snap["rows"])

        nc_frame, nc_ver, nc_op = stream.encode_sync_frame(since_version=v1)
        self.assertEqual(DELTA_OP_NO_CHANGE, nc_op)
        self.assertLessEqual(len(nc_frame), 36)

        changed = dict(rows[2])
        changed["status"] = "submitted"
        changed["file_count"] = 1
        v2 = stream.apply_mutation([changed])
        patch_frame, patch_ver, patch_op = stream.encode_sync_frame(since_version=v1)
        self.assertEqual(DELTA_OP_PATCH, patch_op)
        self.assertEqual(v2, patch_ver)
        dec_patch = decode_lsc2_frame(patch_frame)["delta_payload"]
        self.assertEqual([changed], dec_patch["rows"])

    def test_cross_language_python_to_js_and_js_to_python_with_preset_dict(self):
        manifest = get_public_manifest()
        rows = [
            {
                "id": 501,
                "student_pk_id": 2001,
                "student_name": "张䶮",
                "student_id_number": "202400800101",
                "assignment_id": "hw_2026_alg_lab04",
                "status": "graded",
                "score": 95.0,
                "submitted_at": "2026-12-10 08:30:00",
                "file_count": 2,
                "submitted_by_role": "student",
                "submission_channel": "web",
                "resubmission_allowed": False,
                "is_absence_score": False,
                "is_late_submission": False,
                "late_by_seconds": 0,
                "late_penalty_points": 0,
                "has_unsupported_ai_attachments": False,
                "feedback_preview": "代码结构清晰，边界条件处理完整，时间复杂度 O(N log N) 达标。",
                "attachment_type_summary": [{"ext": ".py", "count": 1, "supported": True}],
            },
            {
                "id": None,
                "student_pk_id": 2002,
                "student_name": "李𪚥🧪",
                "student_id_number": "202400800102",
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
            },
        ]
        # Encode with Codec 2 (Python zlib Raw DEFLATE + Preset Domain Dictionary)
        py_frame = encode_lsc2_frame(
            fmt_id=FMT_JSON,
            transform_id=TF_SCHEMA_COLUMNAR,
            codec_id=CODEC_DEFLATE_DICT,
            plain=encode_schema_columnar(rows, SCHEMA_SUBMISSIONS_V1),
            tlvs=[(TLV_SCHEMA_ID, encode_uleb128(101), True)],
            dict_id=DOMAIN_DICT_ID,
        )

        # Decode in Node.js using actual static/js/lsc_transport.js pure-JS inflateRawWithDict,
        # AND encode an uplink frame in JS for Python to decode!
        td = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="lsc-crosslang-")))
        inp = td / "in.json"
        outp = td / "out.json"
        inp.write_text(json.dumps({
            "manifest": manifest,
            "pyFrameB64": base64.b64encode(py_frame).decode("ascii"),
        }), encoding="utf-8")
        driver = td / "driver.mjs"
        transport_url = (ROOT / "static/js/lsc_transport.js").as_uri()
        driver.write_text(f"""
import {{ readFileSync, writeFileSync }} from 'node:fs';
import {{
  CODEC, FMT, TF, TLV, base64ToBytes, decodeLsc2Frame,
  encodeLsc2Frame, encodeSchemaColumnar, encodeULEB128, sha256HexSync,
}} from '{transport_url}';

const req = JSON.parse(readFileSync(process.argv[2], 'utf-8'));
const m = {{
  dictBytes: base64ToBytes(req.manifest.dictionary.data_b64),
  vocabList: req.manifest.vocabulary.tokens_b64.map(base64ToBytes),
  schemas: req.manifest.schemas,
}};
const dec = await decodeLsc2Frame(base64ToBytes(req.pyFrameB64), m);

// Now JS encodes Schema 103 uplink frame for Python to decode
const upRows = [
  {{ question_id: 1, kind: 'code', answer_text: '王𠮷/赵🧪/\\uE000', confidence: 92, flagged: false, elapsed_ms: 850 }},
  {{ question_id: 2, kind: 'essay', answer_text: '张䶮/李𪚥👨‍👩‍👧‍👦', confidence: 88, flagged: true, elapsed_ms: 1900 }},
];
const jsFrame = await encodeLsc2Frame({{
  fmtId: FMT.JSON,
  transformId: TF.SCHEMA_COLUMNAR,
  codecId: CODEC.DEFLATE,
  plain: encodeSchemaColumnar(upRows, m.schemas['103']),
  tlvs: [[TLV.SCHEMA_ID, encodeULEB128(103), true]],
}});
writeFileSync(process.argv[3], JSON.stringify({{
  jsDecodedRows: dec.rows,
  jsShaAbc: sha256HexSync(new TextEncoder().encode('abc')),
  jsFrameB64: Buffer.from(jsFrame).toString('base64'),
  expectedUpRows: upRows,
}}));
""", encoding="utf-8")
        subprocess.run(["node", str(driver), str(inp), str(outp)], cwd=str(ROOT), check=True)
        res = json.loads(outp.read_text(encoding="utf-8"))

        # Verify Python -> JS (pure-JS inflateRawWithDict!) matches semantically
        self.assertEqual(rows, res["jsDecodedRows"])
        # Verify pure-JS SHA-256 matches FIPS 180-4 test vector for "abc"
        self.assertEqual("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad", res["jsShaAbc"])
        # Verify JS -> Python decode matches exactly
        py_dec_js = decode_lsc2_frame(base64.b64decode(res["jsFrameB64"]))
        self.assertEqual(res["expectedUpRows"], py_dec_js["rows"])

    def test_precompressed_static_and_experiment_router_endpoints(self):
        from fastapi import FastAPI
        from classroom_app.app import CacheControlStaticFiles
        from classroom_app.routers.lsc_experiment import router as exp_router

        td = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="lsc-static-test-")))
        sample_js = ("export const hello = 'lanshare-lsc-v2';\n" * 80).encode("utf-8")
        (td / "sample.js").write_bytes(sample_js)
        import gzip
        (td / "sample.js.gz").write_bytes(gzip.compress(sample_js, compresslevel=9, mtime=0))
        # Brotli encoding of sample_js, valid with and without an HTTPX decoder.
        (td / "sample.js.br").write_bytes(bytes.fromhex(
            "1b7f0cf88dd462ad30eea5274bf5ed49514d0ba61a8109859ca59003fb062fd631"
            "499f00727a2f280e56b423410020b529af3400"
        ))

        mini = FastAPI()
        mini.mount("/static", CacheControlStaticFiles(directory=str(td)), name="static")
        mini.include_router(exp_router)

        with TestClient(mini) as client:
            r_br = client.get("/static/sample.js", headers={"Accept-Encoding": "gzip, br"})
            self.assertEqual(200, r_br.status_code)
            self.assertEqual("br", r_br.headers.get("content-encoding"))
            self.assertEqual("br", r_br.headers.get("x-lsc-static-precompressed"))
            self.assertIn("javascript", r_br.headers.get("content-type", ""))

            r_leg = client.get("/static/sample.js?lsc_mode=legacy", headers={"Accept-Encoding": "gzip, br"})
            self.assertEqual(200, r_leg.status_code)
            self.assertIsNone(r_leg.headers.get("x-lsc-static-precompressed"))
            self.assertEqual(sample_js, r_leg.content)

            r_health = client.get("/api/lsc-exp/health")
            self.assertEqual(200, r_health.status_code)
            self.assertTrue(r_health.json()["ok"])


if __name__ == "__main__":
    unittest.main()
