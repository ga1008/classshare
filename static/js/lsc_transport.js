/**
 * LanShare Optimal Transport & LSC-v2 Bidirectional Browser Codec (static/js/lsc_transport.js)
 *
 * Implements:
 * - Bounded LSC2 wire frame encoder/decoder (ULEB128, PlainCRC32, TLV extensions, zip-bomb guards).
 * - Codec 0 (RAW), Codec 1 (Raw DEFLATE via native C++ DecompressionStream/CompressionStream or JS),
 *   Codec 2 (Raw DEFLATE + 32 KiB preset dictionary via compact RFC 1951 JS inflateRawWithDict).
 * - Transform 0 (Identity), 1 (ByteExact TokenStream), 2 (SchemaColumnar), 4 (Versioned StateDelta).
 * - Pure-JS SHA-256 fallback (for plain HTTP LAN origins where WebCrypto crypto.subtle is unavailable)
 *   + Dual-hash content-aware client image pre-compressor preserving anti-plagiarism original_sha256.
 * - KAT self-verification and Fail-Open fetch wrapper.
 */

export const LSC2_MEDIA_TYPE = 'application/x-lanshare-lsc; v=2';

export const FMT = { OPAQUE: 0, HTML: 1, CSS: 2, JS: 3, JSON: 4 };
export const TF = { IDENTITY: 0, TOKEN_STREAM: 1, SCHEMA_COLUMNAR: 2, TEMPLATE_SLOT: 3, STATE_DELTA: 4 };
export const CODEC = { RAW: 0, DEFLATE: 1, DEFLATE_DICT: 2 };
export const COL = { UVARINT: 1, DELTA_ZIGZAG: 3, ENUM_BITPACK: 4, BOOL_BITMAP: 5, LOCAL_DICT: 7, UTF8_LEN: 9, FLOAT64: 11 };
export const TLV = {
  MANIFEST_HASH: 1, DICTIONARY_ID: 2, VOCABULARY_ID: 3, SCHEMA_ID: 4,
  TEMPLATE_ID: 5, FINAL_LEN: 6, FINAL_CRC32: 7, BASE_VERSION: 8,
  TARGET_VERSION: 9, STREAM_ID: 10, EQUIVALENCE: 11,
};
export const DELTA_OP = { NO_CHANGE: 0, SNAPSHOT: 1, PATCH: 2, RESYNC: 3 };

export const DEFAULT_LIMITS = {
  maxFrameBytes: 512 * 1024,
  maxExtBytes: 4096,
  maxPlainBytes: 2 * 1024 * 1024,
  maxOutputBytes: 4 * 1024 * 1024,
  maxRows: 10000,
  maxStringBytes: 256 * 1024,
};

const KNOWN_TLV = new Set([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]);
const TEXT_ENCODER = new TextEncoder();
const TEXT_DECODER = new TextDecoder('utf-8', { fatal: true });

// ---------------------------------------------------------------------------
// IEEE CRC32
// ---------------------------------------------------------------------------
const CRC_TABLE = new Uint32Array(256);
for (let i = 0; i < 256; i++) {
  let c = i;
  for (let k = 0; k < 8; k++) c = (c & 1) ? (0xEDB88320 ^ (c >>> 1)) : (c >>> 1);
  CRC_TABLE[i] = c >>> 0;
}

export function crc32(bytes) {
  let crc = 0xFFFFFFFF;
  for (let i = 0; i < bytes.length; i++) {
    crc = CRC_TABLE[(crc ^ bytes[i]) & 0xFF] ^ (crc >>> 8);
  }
  return (crc ^ 0xFFFFFFFF) >>> 0;
}

// ---------------------------------------------------------------------------
// SHA-256 (WebCrypto primary + compact pure-JS FIPS 180-4 fallback for HTTP)
// ---------------------------------------------------------------------------
const SHA256_K = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
]);

export function sha256HexSync(data) {
  const bytes = data instanceof Uint8Array ? data : new Uint8Array(data);
  const len = bytes.length;
  const totalLen = ((len + 9 + 63) >> 6) << 6;
  const buf = new Uint8Array(totalLen);
  buf.set(bytes);
  buf[len] = 0x80;
  const bitLenHi = Math.floor((len * 8) / 0x100000000);
  const bitLenLo = (len * 8) >>> 0;
  const dv = new DataView(buf.buffer);
  dv.setUint32(totalLen - 8, bitLenHi, false);
  dv.setUint32(totalLen - 4, bitLenLo, false);

  let h0 = 0x6a09e667, h1 = 0xbb67ae85, h2 = 0x3c6ef372, h3 = 0xa54ff53a;
  let h4 = 0x510e527f, h5 = 0x9b05688c, h6 = 0x1f83d9ab, h7 = 0x5be0cd19;
  const w = new Uint32Array(64);

  for (let off = 0; off < totalLen; off += 64) {
    for (let i = 0; i < 16; i++) w[i] = dv.getUint32(off + i * 4, false);
    for (let i = 16; i < 64; i++) {
      const s0 = ((w[i - 15] >>> 7) | (w[i - 15] << 25)) ^ ((w[i - 15] >>> 18) | (w[i - 15] << 14)) ^ (w[i - 15] >>> 3);
      const s1 = ((w[i - 2] >>> 17) | (w[i - 2] << 15)) ^ ((w[i - 2] >>> 19) | (w[i - 2] << 13)) ^ (w[i - 2] >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
    }
    let a = h0, b = h1, c = h2, d = h3, e = h4, f = h5, g = h6, h = h7;
    for (let i = 0; i < 64; i++) {
      const S1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
      const ch = (e & f) ^ (~e & g);
      const t1 = (h + S1 + ch + SHA256_K[i] + w[i]) >>> 0;
      const S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
      const maj = (a & b) ^ (a & c) ^ (b & c);
      const t2 = (S0 + maj) >>> 0;
      h = g; g = f; f = e; e = (d + t1) >>> 0;
      d = c; c = b; b = a; a = (t1 + t2) >>> 0;
    }
    h0 = (h0 + a) >>> 0; h1 = (h1 + b) >>> 0; h2 = (h2 + c) >>> 0; h3 = (h3 + d) >>> 0;
    h4 = (h4 + e) >>> 0; h5 = (h5 + f) >>> 0; h6 = (h6 + g) >>> 0; h7 = (h7 + h) >>> 0;
  }
  return [h0, h1, h2, h3, h4, h5, h6, h7].map((v) => v.toString(16).padStart(8, '0')).join('');
}

export async function sha256Hex(arrayBuffer) {
  if (typeof crypto !== 'undefined' && crypto.subtle?.digest) {
    try {
      const digest = await crypto.subtle.digest('SHA-256', arrayBuffer);
      return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('');
    } catch {
      // Fallback on restricted contexts
    }
  }
  return sha256HexSync(new Uint8Array(arrayBuffer));
}

// ---------------------------------------------------------------------------
// ULEB128, ZigZag & Bitmap Primitives
// ---------------------------------------------------------------------------
export function encodeULEB128(value) {
  let v = typeof value === 'bigint' ? value : BigInt(value);
  if (v < 0n || v > 0xFFFFFFFFFFFFFFFFn) throw new RangeError('ULEB128 out of range');
  const out = [];
  while (true) {
    const b = Number(v & 0x7Fn);
    v >>= 7n;
    if (v > 0n) out.push(b | 0x80);
    else { out.push(b); break; }
  }
  return Uint8Array.from(out);
}

export function decodeULEB128(buf, offset, maxValue = 0x7FFFFFFF) {
  let result = 0n;
  let shift = 0n;
  let pos = offset;
  const maxBig = BigInt(maxValue);
  while (true) {
    if (pos >= buf.length) throw new Error('Truncated ULEB128');
    const b = buf[pos++];
    if (shift > 0n && b === 0) throw new Error('Non-canonical ULEB128');
    if (shift > 63n || (shift === 63n && b > 1)) throw new Error('ULEB128 exceeds 64 bits');
    result |= BigInt(b & 0x7F) << shift;
    if (result > maxBig) throw new Error(`ULEB128 exceeds limit ${maxValue}`);
    if ((b & 0x80) === 0) return [Number(result), pos];
    shift += 7n;
  }
}

export function decodeULEB128Big(buf, offset) {
  let result = 0n;
  let shift = 0n;
  let pos = offset;
  while (true) {
    if (pos >= buf.length) throw new Error('Truncated ULEB128Big');
    const b = buf[pos++];
    if (shift > 0n && b === 0) throw new Error('Non-canonical ULEB128Big');
    if (shift > 63n || (shift === 63n && b > 1)) throw new Error('ULEB128 exceeds 64 bits');
    result |= BigInt(b & 0x7F) << shift;
    if ((b & 0x80) === 0) return [result, pos];
    shift += 7n;
  }
}

function zigzagEncodeBig(n) {
  return n >= 0n ? (n << 1n) : (((-n) << 1n) - 1n);
}

function zigzagDecodeBig(u) {
  return (u >> 1n) ^ (-(u & 1n));
}

function packBitmapLsb(bits) {
  const out = new Uint8Array(Math.ceil(bits.length / 8));
  for (let i = 0; i < bits.length; i++) {
    if (bits[i]) out[i >> 3] |= (1 << (i & 7));
  }
  return out;
}

function unpackBitmapLsb(buf, offset, bitCount) {
  const byteLen = Math.ceil(bitCount / 8);
  if (offset + byteLen > buf.length) throw new Error('Truncated bitmap');
  const rem = bitCount % 8;
  if (rem !== 0 && (buf[offset + byteLen - 1] >>> rem) !== 0) {
    throw new Error('Non-zero padding bits in bitmap');
  }
  const bits = new Array(bitCount);
  for (let i = 0; i < bitCount; i++) {
    bits[i] = ((buf[offset + (i >> 3)] >>> (i & 7)) & 1) === 1;
  }
  return [bits, offset + byteLen];
}

function concatBytes(parts) {
  let total = 0;
  for (const p of parts) total += p.length;
  const out = new Uint8Array(total);
  let off = 0;
  for (const p of parts) {
    out.set(p, off);
    off += p.length;
  }
  return out;
}

export function base64ToBytes(b64) {
  if (typeof Buffer !== 'undefined') return new Uint8Array(Buffer.from(b64, 'base64'));
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

// ---------------------------------------------------------------------------
// Compact RFC 1951 Pure-JS Inflate with Preset Dictionary & Bounded Output
// ---------------------------------------------------------------------------
const LEN_BASE = new Uint16Array([
  3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31,
  35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258,
]);
const LEN_EXTRA = new Uint8Array([
  0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2,
  3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0,
]);
const DIST_BASE = new Uint16Array([
  1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193,
  257, 385, 513, 769, 1025, 1537, 2049, 3073, 4097, 6145, 8193, 12289, 16385, 24577,
]);
const DIST_EXTRA = new Uint8Array([
  0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6,
  7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13,
]);
const CL_ORDER = new Uint8Array([16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15]);

function buildHuffTree(lengths, maxSym) {
  const counts = new Uint16Array(16);
  let maxBits = 0;
  for (let i = 0; i < maxSym; i++) {
    const l = lengths[i];
    if (l > 0) {
      counts[l]++;
      if (l > maxBits) maxBits = l;
    }
  }
  const offsets = new Uint16Array(16);
  let total = 0;
  for (let b = 1; b <= maxBits; b++) {
    offsets[b] = total;
    total += counts[b];
  }
  const syms = new Uint16Array(total);
  const nextOff = new Uint16Array(offsets);
  for (let s = 0; s < maxSym; s++) {
    const l = lengths[s];
    if (l > 0) syms[nextOff[l]++] = s;
  }
  return { counts, syms, maxBits };
}

const FIXED_LIT_TREE = (() => {
  const lens = new Uint8Array(288);
  lens.fill(8, 0, 144);
  lens.fill(9, 144, 256);
  lens.fill(7, 256, 280);
  lens.fill(8, 280, 288);
  return buildHuffTree(lens, 288);
})();

const FIXED_DIST_TREE = (() => {
  const lens = new Uint8Array(32);
  lens.fill(5, 0, 32);
  return buildHuffTree(lens, 32);
})();

export function inflateRawWithDict(input, dictBytes = null, maxOutputLength = DEFAULT_LIMITS.maxPlainBytes) {
  const src = input instanceof Uint8Array ? input : new Uint8Array(input);
  let bytePos = 0;
  let bitBuf = 0;
  let bitCnt = 0;

  function readBits(n) {
    while (bitCnt < n) {
      if (bytePos >= src.length) throw new Error('Unexpected EOF in DEFLATE stream');
      bitBuf |= src[bytePos++] << bitCnt;
      bitCnt += 8;
    }
    const val = bitBuf & ((1 << n) - 1);
    bitBuf >>>= n;
    bitCnt -= n;
    return val;
  }

  function decodeSym(tree) {
    let code = 0;
    let first = 0;
    let index = 0;
    for (let len = 1; len <= tree.maxBits; len++) {
      code = (code << 1) | readBits(1);
      const count = tree.counts[len];
      if (code - count < first) {
        return tree.syms[index + (code - first)];
      }
      index += count;
      first = (first + count) << 1;
    }
    throw new Error('Invalid Huffman symbol in DEFLATE stream');
  }

  // Keep dictionary tail (up to 32768 bytes) at the start of work buffer so back-references work cleanly
  const dictLen = dictBytes ? Math.min(dictBytes.length, 32768) : 0;
  let cap = dictLen + Math.min(Math.max(src.length * 4, 1024), maxOutputLength);
  let out = new Uint8Array(cap);
  if (dictLen > 0) {
    out.set(dictBytes.subarray(dictBytes.length - dictLen), 0);
  }
  let outPos = dictLen;
  const maxPos = dictLen + maxOutputLength;

  function ensureCap(extra) {
    if (outPos + extra > maxPos) {
      throw new Error(`Inflate output exceeds maxOutputLength (${maxOutputLength})`);
    }
    if (outPos + extra > out.length) {
      const nextCap = Math.min(maxPos, Math.max(out.length * 2, outPos + extra));
      const grown = new Uint8Array(nextCap);
      grown.set(out.subarray(0, outPos), 0);
      out = grown;
    }
  }

  let bfinal = 0;
  while (!bfinal) {
    bfinal = readBits(1);
    const btype = readBits(2);
    if (btype === 0) {
      // Stored block: align to byte boundary
      bitBuf = 0;
      bitCnt = 0;
      if (bytePos + 4 > src.length) throw new Error('Truncated stored block header');
      const len = src[bytePos] | (src[bytePos + 1] << 8);
      const nlen = src[bytePos + 2] | (src[bytePos + 3] << 8);
      bytePos += 4;
      if ((len ^ 0xFFFF) !== nlen) throw new Error('Corrupt stored block NLEN');
      if (bytePos + len > src.length) throw new Error('Truncated stored block data');
      ensureCap(len);
      out.set(src.subarray(bytePos, bytePos + len), outPos);
      bytePos += len;
      outPos += len;
    } else if (btype === 1 || btype === 2) {
      let litTree = FIXED_LIT_TREE;
      let distTree = FIXED_DIST_TREE;
      if (btype === 2) {
        const hlit = readBits(5) + 257;
        const hdist = readBits(5) + 1;
        const hclen = readBits(4) + 4;
        const clLens = new Uint8Array(19);
        for (let i = 0; i < hclen; i++) clLens[CL_ORDER[i]] = readBits(3);
        const clTree = buildHuffTree(clLens, 19);
        const allLens = new Uint8Array(hlit + hdist);
        let idx = 0;
        while (idx < allLens.length) {
          const sym = decodeSym(clTree);
          if (sym < 16) {
            allLens[idx++] = sym;
          } else if (sym === 16) {
            if (idx === 0) throw new Error('Invalid RLE repeat at index 0');
            const rep = readBits(2) + 3;
            const prev = allLens[idx - 1];
            if (idx + rep > allLens.length) throw new Error('Code length repeat overflow');
            allLens.fill(prev, idx, idx + rep);
            idx += rep;
          } else if (sym === 17) {
            const rep = readBits(3) + 3;
            if (idx + rep > allLens.length) throw new Error('Code length zero repeat overflow');
            idx += rep;
          } else if (sym === 18) {
            const rep = readBits(7) + 11;
            if (idx + rep > allLens.length) throw new Error('Code length zero repeat overflow');
            idx += rep;
          } else {
            throw new Error('Invalid code length symbol');
          }
        }
        litTree = buildHuffTree(allLens.subarray(0, hlit), hlit);
        distTree = buildHuffTree(allLens.subarray(hlit), hdist);
      }

      while (true) {
        const sym = decodeSym(litTree);
        if (sym < 256) {
          ensureCap(1);
          out[outPos++] = sym;
        } else if (sym === 256) {
          break;
        } else {
          const lenIdx = sym - 257;
          if (lenIdx >= LEN_BASE.length) throw new Error('Invalid length symbol');
          const matchLen = LEN_BASE[lenIdx] + (LEN_EXTRA[lenIdx] ? readBits(LEN_EXTRA[lenIdx]) : 0);
          const distSym = decodeSym(distTree);
          if (distSym >= DIST_BASE.length) throw new Error('Invalid distance symbol');
          const dist = DIST_BASE[distSym] + (DIST_EXTRA[distSym] ? readBits(DIST_EXTRA[distSym]) : 0);
          if (dist > outPos) throw new Error(`Invalid back-reference distance ${dist} > ${outPos}`);
          ensureCap(matchLen);
          let copyFrom = outPos - dist;
          for (let k = 0; k < matchLen; k++) {
            out[outPos++] = out[copyFrom++];
          }
        }
      }
    } else {
      throw new Error('Invalid DEFLATE block type 3');
    }
  }
  return out.subarray(dictLen, outPos);
}

async function nativeDeflateRaw(bytes) {
  if (typeof CompressionStream !== 'undefined') {
    const cs = new CompressionStream('deflate-raw');
    const writer = cs.writable.getWriter();
    writer.write(bytes);
    writer.close();
    const resp = new Response(cs.readable);
    return new Uint8Array(await resp.arrayBuffer());
  }
  // Node.js fallback for tests
  const zlibMod = await import('node:zlib');
  return new Uint8Array(zlibMod.deflateRawSync(bytes, { level: 6 }));
}

async function nativeInflateRawBounded(body, plainLen) {
  // Always enforce maxOutputLength via JS inflate when dict is used or DecompressionStream lacks strict bound,
  // or use DecompressionStream for speed when trusted/checked with stream reader cap.
  if (typeof DecompressionStream !== 'undefined') {
    const ds = new DecompressionStream('deflate-raw');
    const writer = ds.writable.getWriter();
    writer.write(body).catch(() => {});
    writer.close().catch(() => {});
    const reader = ds.readable.getReader();
    const chunks = [];
    let total = 0;
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      total += value.byteLength;
      if (total > plainLen) {
        await reader.cancel();
        throw new Error('Decompressed output exceeds declared PlainLen (zip-bomb guard)');
      }
      chunks.push(value);
    }
    return concatBytes(chunks);
  }
  return inflateRawWithDict(body, null, plainLen);
}

// ---------------------------------------------------------------------------
// Transform 1: TokenStream Encoder & Decoder
// ---------------------------------------------------------------------------
export function encodeTokenStream(text, vocabList) {
  const data = TEXT_ENCODER.encode(text);
  const byFirst = new Map();
  const limit = Math.min(vocabList.length, 224);
  for (let i = 0; i < limit; i++) {
    const tok = vocabList[i];
    if (tok.length >= 2) {
      const fb = tok[0];
      if (!byFirst.has(fb)) byFirst.set(fb, []);
      byFirst.get(fb).push([tok, 0x20 + i]);
    }
  }
  for (const list of byFirst.values()) list.sort((a, b) => b[0].length - a[0].length);

  const out = [];
  const raw = [];
  function flushRaw() {
    if (raw.length > 0) {
      out.push(0x00, ...encodeULEB128(raw.length), ...raw);
      raw.length = 0;
    }
  }
  let i = 0;
  while (i < data.length) {
    const cands = byFirst.get(data[i]);
    let matched = false;
    if (cands) {
      for (const [tok, op] of cands) {
        if (i + tok.length <= data.length) {
          let eq = true;
          for (let j = 0; j < tok.length; j++) {
            if (data[i + j] !== tok[j]) { eq = false; break; }
          }
          if (eq) {
            flushRaw();
            out.push(op);
            i += tok.length;
            matched = true;
            break;
          }
        }
      }
    }
    if (!matched) raw.push(data[i++]);
  }
  flushRaw();
  return Uint8Array.from(out);
}

export function decodeTokenStream(plain, vocabList, limits = DEFAULT_LIMITS) {
  const chunks = [];
  let totalLen = 0;
  let pos = 0;
  while (pos < plain.length) {
    const op = plain[pos++];
    if (op === 0x00) {
      const [spanLen, np] = decodeULEB128(plain, pos, limits.maxOutputBytes);
      pos = np;
      if (pos + spanLen > plain.length) throw new Error('Truncated ESC_RAW');
      totalLen += spanLen;
      if (totalLen > limits.maxOutputBytes) throw new Error('Token expansion exceeds maxOutputBytes');
      chunks.push(plain.subarray(pos, pos + spanLen));
      pos += spanLen;
    } else if (op === 0x01) {
      const [scalar, np] = decodeULEB128(plain, pos, 0x10FFFF);
      pos = np;
      if (scalar >= 0xD800 && scalar <= 0xDFFF) throw new Error('Surrogate scalar rejected');
      const b = TEXT_ENCODER.encode(String.fromCodePoint(scalar));
      totalLen += b.length;
      if (totalLen > limits.maxOutputBytes) throw new Error('Token expansion exceeds maxOutputBytes');
      chunks.push(b);
    } else if (op === 0x02) {
      const [tid, np] = decodeULEB128(plain, pos, Math.max(0, vocabList.length - 1));
      pos = np;
      if (tid >= vocabList.length) throw new Error('Extended token ID out of range');
      const b = vocabList[tid];
      totalLen += b.length;
      if (totalLen > limits.maxOutputBytes) throw new Error('Token expansion exceeds maxOutputBytes');
      chunks.push(b);
    } else if (op >= 0x20) {
      const idx = op - 0x20;
      if (idx >= vocabList.length) throw new Error(`Direct token slot out of range: ${idx}`);
      const b = vocabList[idx];
      totalLen += b.length;
      if (totalLen > limits.maxOutputBytes) throw new Error('Token expansion exceeds maxOutputBytes');
      chunks.push(b);
    } else {
      throw new Error(`Reserved token opcode rejected: ${op}`);
    }
  }
  return TEXT_DECODER.decode(concatBytes(chunks));
}

// ---------------------------------------------------------------------------
// Transform 2: Schema-Driven Binary Columnar Encoder & Decoder
// ---------------------------------------------------------------------------
export function encodeSchemaColumnar(rows, schema) {
  const rowCount = rows.length;
  const fields = schema.fields;
  const parts = [encodeULEB128(rowCount)];

  const presentFlags = fields.map((f) => (rowCount > 0 ? rows.some((r) => Object.prototype.hasOwnProperty.call(r, f.name)) : true));
  parts.push(packBitmapLsb(presentFlags));

  for (let fi = 0; fi < fields.length; fi++) {
    if (!presentFlags[fi]) continue;
    const field = fields[fi];
    const fname = field.name;
    const colParts = [];
    const nonNull = [];

    if (field.nullable) {
      const nullBits = new Array(rowCount);
      for (let r = 0; r < rowCount; r++) {
        const v = rows[r][fname];
        const isNull = v === null || v === undefined;
        nullBits[r] = isNull;
        if (!isNull) nonNull.push(v);
      }
      colParts.push(packBitmapLsb(nullBits));
    } else {
      for (let r = 0; r < rowCount; r++) {
        const v = rows[r][fname];
        if (v === null || v === undefined) throw new Error(`Non-nullable field ${fname} got null`);
        nonNull.push(v);
      }
    }

    let encId;
    if (field.type === 'bool') {
      encId = COL.BOOL_BITMAP;
      colParts.push(packBitmapLsb(nonNull.map(Boolean)));
    } else if (field.type === 'uvarint') {
      encId = COL.UVARINT;
      for (const v of nonNull) colParts.push(encodeULEB128(BigInt(v)));
    } else if (field.type === 'delta_int') {
      encId = COL.DELTA_ZIGZAG;
      let prev = 0n;
      for (let i = 0; i < nonNull.length; i++) {
        const cur = BigInt(nonNull[i]);
        const delta = i === 0 ? cur : (cur - prev);
        prev = cur;
        colParts.push(encodeULEB128(zigzagEncodeBig(delta)));
      }
    } else if (field.type === 'enum') {
      const eVals = field.values;
      const vMap = new Map(eVals.map((v, i) => [v, i]));
      if (nonNull.every((v) => vMap.has(v))) {
        encId = COL.ENUM_BITPACK;
        const k = eVals.length;
        const bw = k <= 1 ? 0 : Math.ceil(Math.log2(k));
        colParts.push(Uint8Array.of(bw));
        if (bw > 0) {
          const packed = new Uint8Array(Math.ceil((nonNull.length * bw) / 8));
          let bp = 0;
          for (const v of nonNull) {
            const ix = vMap.get(v);
            for (let b = 0; b < bw; b++) {
              if ((ix >>> b) & 1) packed[(bp + b) >> 3] |= (1 << ((bp + b) & 7));
            }
            bp += bw;
          }
          colParts.push(packed);
        }
      } else {
        encId = COL.UTF8_LEN;
        for (const v of nonNull) {
          const sb = TEXT_ENCODER.encode(String(v));
          colParts.push(encodeULEB128(sb.length), sb);
        }
      }
    } else if (field.type === 'float64') {
      encId = COL.FLOAT64;
      const fb = new Uint8Array(nonNull.length * 8);
      const dv = new DataView(fb.buffer);
      for (let i = 0; i < nonNull.length; i++) {
        const num = Number(nonNull[i]);
        if (!Number.isFinite(num)) throw new Error(`Non-finite float in ${fname}`);
        dv.setFloat64(i * 8, num, false);
      }
      colParts.push(fb);
    } else if (field.type === 'utf8' || field.type === 'json') {
      const strs = nonNull.map((v) => (field.type === 'json' ? JSON.stringify(v) : String(v)));
      const uniq = [];
      const uMap = new Map();
      const idxs = [];
      for (const s of strs) {
        if (!uMap.has(s)) { uMap.set(s, uniq.length); uniq.push(s); }
        idxs.push(uMap.get(s));
      }
      const rawEst = strs.reduce((acc, s) => acc + s.length + 1, 0);
      const dictEst = 2 + uniq.reduce((acc, s) => acc + s.length + 1, 0) + idxs.length;
      if (nonNull.length >= 4 && dictEst + 6 < rawEst) {
        encId = COL.LOCAL_DICT;
        colParts.push(encodeULEB128(uniq.length));
        for (const s of uniq) {
          const sb = TEXT_ENCODER.encode(s);
          colParts.push(encodeULEB128(sb.length), sb);
        }
        for (const ix of idxs) colParts.push(encodeULEB128(ix));
      } else {
        encId = COL.UTF8_LEN;
        for (const s of strs) {
          const sb = TEXT_ENCODER.encode(s);
          colParts.push(encodeULEB128(sb.length), sb);
        }
      }
    } else {
      throw new Error(`Unsupported schema type: ${field.type}`);
    }

    const colBytes = concatBytes(colParts);
    parts.push(Uint8Array.of(encId), encodeULEB128(colBytes.length), colBytes);
  }
  return concatBytes(parts);
}

export function decodeSchemaColumnar(plain, schema, limits = DEFAULT_LIMITS) {
  let pos = 0;
  const [rowCount, p1] = decodeULEB128(plain, pos, limits.maxRows);
  pos = p1;
  const fields = schema.fields;
  const [presentFlags, p2] = unpackBitmapLsb(plain, pos, fields.length);
  pos = p2;

  const decodedCols = [];
  let totalStrBytes = 0;

  for (let fi = 0; fi < fields.length; fi++) {
    if (!presentFlags[fi]) continue;
    const field = fields[fi];
    if (pos >= plain.length) throw new Error('Truncated column header');
    const encId = plain[pos++];
    const [colLen, p3] = decodeULEB128(plain, pos, limits.maxPlainBytes);
    pos = p3;
    if (pos + colLen > plain.length) throw new Error('Truncated column payload');
    const colBuf = plain.subarray(pos, pos + colLen);
    pos += colLen;

    let cpos = 0;
    let nullBits = null;
    let nonNullCount = rowCount;
    if (field.nullable) {
      const [nb, np] = unpackBitmapLsb(colBuf, cpos, rowCount);
      nullBits = nb;
      cpos = np;
      nonNullCount = 0;
      for (let r = 0; r < rowCount; r++) if (!nullBits[r]) nonNullCount++;
    }

    const vals = new Array(nonNullCount);
    if (encId === COL.UVARINT) {
      for (let i = 0; i < nonNullCount; i++) {
        const [v, np] = decodeULEB128Big(colBuf, cpos);
        cpos = np;
        if (field.bigint_as_string) vals[i] = v.toString();
        else {
          if (v > BigInt(Number.MAX_SAFE_INTEGER)) throw new Error('Unsafe JS integer');
          vals[i] = Number(v);
        }
      }
    } else if (encId === COL.DELTA_ZIGZAG) {
      let acc = 0n;
      for (let i = 0; i < nonNullCount; i++) {
        const [u, np] = decodeULEB128Big(colBuf, cpos);
        cpos = np;
        const delta = zigzagDecodeBig(u);
        acc = i === 0 ? delta : (acc + delta);
        if (field.bigint_as_string) vals[i] = acc.toString();
        else {
          if (acc > BigInt(Number.MAX_SAFE_INTEGER) || acc < BigInt(Number.MIN_SAFE_INTEGER)) {
            throw new Error('Unsafe JS integer in delta_int');
          }
          vals[i] = Number(acc);
        }
      }
    } else if (encId === COL.BOOL_BITMAP) {
      const [bits, np] = unpackBitmapLsb(colBuf, cpos, nonNullCount);
      for (let i = 0; i < nonNullCount; i++) vals[i] = bits[i];
      cpos = np;
    } else if (encId === COL.ENUM_BITPACK) {
      if (cpos >= colBuf.length) throw new Error('Truncated bitpack header');
      const bw = colBuf[cpos++];
      const eVals = field.values || [];
      if (bw === 0) {
        if (nonNullCount > 0 && eVals.length === 0) throw new Error('Empty enum values');
        for (let i = 0; i < nonNullCount; i++) vals[i] = eVals[0];
      } else {
        const needed = Math.ceil((nonNullCount * bw) / 8);
        if (cpos + needed !== colBuf.length) throw new Error('Bitpack length mismatch');
        let bp = 0;
        for (let i = 0; i < nonNullCount; i++) {
          let ix = 0;
          for (let b = 0; b < bw; b++) {
            ix |= ((colBuf[cpos + ((bp + b) >> 3)] >>> ((bp + b) & 7)) & 1) << b;
          }
          bp += bw;
          if (ix >= eVals.length) throw new Error(`Enum index out of bounds: ${ix}`);
          vals[i] = eVals[ix];
        }
        cpos += needed;
      }
    } else if (encId === COL.LOCAL_DICT) {
      const [dictSize, np0] = decodeULEB128(colBuf, cpos, limits.maxRows);
      cpos = np0;
      const ldict = new Array(dictSize);
      for (let d = 0; d < dictSize; d++) {
        const [slen, np1] = decodeULEB128(colBuf, cpos, limits.maxStringBytes);
        cpos = np1;
        if (cpos + slen > colBuf.length) throw new Error('Truncated local dict string');
        totalStrBytes += slen;
        if (totalStrBytes > limits.maxOutputBytes) throw new Error('Decoded string total exceeds limit');
        const s = TEXT_DECODER.decode(colBuf.subarray(cpos, cpos + slen));
        cpos += slen;
        ldict[d] = field.type === 'json' ? JSON.parse(s) : s;
      }
      for (let i = 0; i < nonNullCount; i++) {
        const [ix, np2] = decodeULEB128(colBuf, cpos, Math.max(0, dictSize - 1));
        cpos = np2;
        if (ix >= dictSize) throw new Error('Local dict index out of bounds');
        vals[i] = ldict[ix];
      }
    } else if (encId === COL.UTF8_LEN) {
      for (let i = 0; i < nonNullCount; i++) {
        const [slen, np1] = decodeULEB128(colBuf, cpos, limits.maxStringBytes);
        cpos = np1;
        if (cpos + slen > colBuf.length) throw new Error('Truncated UTF8_LEN string');
        totalStrBytes += slen;
        if (totalStrBytes > limits.maxOutputBytes) throw new Error('Decoded string total exceeds limit');
        const s = TEXT_DECODER.decode(colBuf.subarray(cpos, cpos + slen));
        cpos += slen;
        vals[i] = field.type === 'json' ? JSON.parse(s) : s;
      }
    } else if (encId === COL.FLOAT64) {
      if (cpos + nonNullCount * 8 !== colBuf.length) throw new Error('Float64 column length mismatch');
      const dv = new DataView(colBuf.buffer, colBuf.byteOffset + cpos, nonNullCount * 8);
      for (let i = 0; i < nonNullCount; i++) {
        const num = dv.getFloat64(i * 8, false);
        if (!Number.isFinite(num)) throw new Error('Non-finite float rejected');
        vals[i] = num;
      }
      cpos += nonNullCount * 8;
    } else {
      throw new Error(`Unknown column encoding: ${encId}`);
    }

    if (cpos !== colBuf.length) throw new Error('Trailing bytes in column');

    const fullCol = new Array(rowCount);
    if (nullBits) {
      let vi = 0;
      for (let r = 0; r < rowCount; r++) fullCol[r] = nullBits[r] ? null : vals[vi++];
    } else {
      for (let r = 0; r < rowCount; r++) fullCol[r] = vals[r];
    }
    decodedCols.push([field.name, fullCol]);
  }

  if (pos !== plain.length) throw new Error('Trailing bytes in columnar payload');

  const rows = new Array(rowCount);
  for (let r = 0; r < rowCount; r++) {
    const obj = {};
    for (let c = 0; c < decodedCols.length; c++) {
      Object.defineProperty(obj, decodedCols[c][0], {
        value: decodedCols[c][1][r],
        writable: true,
        enumerable: true,
        configurable: true,
      });
    }
    rows[r] = obj;
  }
  return rows;
}

// ---------------------------------------------------------------------------
// LSC2 Frame Encoder & Decoder + State Delta
// ---------------------------------------------------------------------------
export function encodeTlv(fieldId, valueBytes, critical = true) {
  const rawType = (fieldId << 1) | (critical ? 1 : 0);
  return concatBytes([encodeULEB128(rawType), encodeULEB128(valueBytes.length), valueBytes]);
}

export async function encodeLsc2Frame({ fmtId, transformId, codecId, plain, flags = 0, tlvs = [] }) {
  const extBytes = tlvs.length ? concatBytes(tlvs.map(([fid, val, crit = true]) => encodeTlv(fid, val, crit))) : new Uint8Array(0);
  let body;
  if (codecId === CODEC.RAW) {
    body = plain;
  } else if (codecId === CODEC.DEFLATE) {
    body = await nativeDeflateRaw(plain);
  } else {
    throw new Error(`Client encoder supports RAW (0) and DEFLATE (1), got ${codecId}`);
  }
  const crc = crc32(plain);
  const crcBytes = new Uint8Array(4);
  new DataView(crcBytes.buffer).setUint32(0, crc, false);
  return concatBytes([
    Uint8Array.of(0x4C, 0x53, 0x43, 0x32, flags, fmtId, transformId, codecId),
    encodeULEB128(extBytes.length),
    encodeULEB128(body.length),
    encodeULEB128(plain.length),
    crcBytes,
    extBytes,
    body,
  ]);
}

export async function decodeLsc2Frame(frameInput, manifest = {}, limits = DEFAULT_LIMITS) {
  const frame = frameInput instanceof Uint8Array ? frameInput : new Uint8Array(frameInput);
  if (frame.length > limits.maxFrameBytes) throw new Error('Frame exceeds maxFrameBytes');
  if (frame.length < 15) throw new Error('Frame shorter than 15-byte LSC2 minimum header');
  if (frame[0] !== 0x4C || frame[1] !== 0x53 || frame[2] !== 0x43 || frame[3] !== 0x32) {
    throw new Error('Bad LSC2 magic');
  }
  const flags = frame[4];
  if ((flags & ~0x01) !== 0) throw new Error(`Unknown LSC2 flags: ${flags}`);
  const fmtId = frame[5];
  const transformId = frame[6];
  const codecId = frame[7];

  let pos = 8;
  const [extLen, p1] = decodeULEB128(frame, pos, limits.maxExtBytes);
  const [bodyLen, p2] = decodeULEB128(frame, p1, limits.maxFrameBytes);
  const [plainLen, p3] = decodeULEB128(frame, p2, limits.maxPlainBytes);
  pos = p3;
  if (pos + 4 + extLen + bodyLen !== frame.length) {
    throw new Error('Frame length mismatch or trailing garbage');
  }
  const expectedCrc = new DataView(frame.buffer, frame.byteOffset + pos, 4).getUint32(0, false);
  pos += 4;
  const extBuf = frame.subarray(pos, pos + extLen);
  pos += extLen;
  const bodyBuf = frame.subarray(pos, pos + bodyLen);

  const tlvs = new Map();
  let epos = 0;
  while (epos < extBuf.length) {
    const [rawType, ep1] = decodeULEB128(extBuf, epos, 65535);
    const [vLen, ep2] = decodeULEB128(extBuf, ep1, limits.maxExtBytes);
    if (ep2 + vLen > extBuf.length) throw new Error('Truncated TLV');
    const critical = (rawType & 1) === 1;
    const fieldId = rawType >>> 1;
    if (tlvs.has(fieldId)) throw new Error(`Duplicate TLV field ${fieldId}`);
    if (!KNOWN_TLV.has(fieldId) && critical) throw new Error(`Unknown critical TLV ${fieldId}`);
    tlvs.set(fieldId, extBuf.subarray(ep2, ep2 + vLen));
    epos = ep2 + vLen;
  }

  let plain;
  if (codecId === CODEC.RAW) {
    if (bodyLen !== plainLen) throw new Error('RAW codec bodyLen != plainLen');
    plain = bodyBuf;
  } else if (codecId === CODEC.DEFLATE) {
    plain = await nativeInflateRawBounded(bodyBuf, plainLen);
  } else if (codecId === CODEC.DEFLATE_DICT) {
    const dictBytes = manifest.dictBytes;
    if (!dictBytes) throw new Error('Missing preset dictionary for CodecID 2');
    plain = inflateRawWithDict(bodyBuf, dictBytes, plainLen);
  } else {
    throw new Error(`Unsupported CodecID: ${codecId}`);
  }

  if (plain.length !== plainLen) throw new Error(`PlainLen mismatch: ${plain.length} != ${plainLen}`);
  if (crc32(plain) !== expectedCrc) throw new Error('PlainCRC32 mismatch');

  const out = { fmtId, transformId, codecId, plainLen, bodyLen, wireLen: frame.length, tlvs };

  if (transformId === TF.IDENTITY) {
    out.bytes = plain;
  } else if (transformId === TF.TOKEN_STREAM) {
    out.text = decodeTokenStream(plain, manifest.vocabList || [], limits);
  } else if (transformId === TF.SCHEMA_COLUMNAR) {
    const sidBuf = tlvs.get(TLV.SCHEMA_ID);
    if (!sidBuf) throw new Error('Missing SchemaID TLV');
    const [schemaId] = decodeULEB128(sidBuf, 0, 65535);
    const schema = manifest.schemas?.[String(schemaId)] || manifest.schemas?.[schemaId];
    if (!schema) throw new Error(`Unknown SchemaID: ${schemaId}`);
    out.schemaId = schemaId;
    out.rows = decodeSchemaColumnar(plain, schema, limits);
  } else if (transformId === TF.STATE_DELTA) {
    out.delta = decodeStateDelta(plain, tlvs, manifest, limits);
  } else {
    throw new Error(`Unsupported TransformID: ${transformId}`);
  }
  return out;
}

function decodeStateDelta(plain, tlvs, manifest, limits) {
  if (plain.length < 2) throw new Error('Truncated STATE_DELTA payload');
  const op = plain[0];
  let pos = 1;
  const [metaLen, p1] = decodeULEB128(plain, pos, limits.maxStringBytes);
  pos = p1;
  if (pos + metaLen > plain.length) throw new Error('Truncated STATE_DELTA meta');
  const meta = metaLen ? JSON.parse(TEXT_DECODER.decode(plain.subarray(pos, pos + metaLen))) : {};
  pos += metaLen;

  const baseVer = tlvs.has(TLV.BASE_VERSION) ? decodeULEB128(tlvs.get(TLV.BASE_VERSION), 0)[0] : 0;
  const targetVer = tlvs.has(TLV.TARGET_VERSION) ? decodeULEB128(tlvs.get(TLV.TARGET_VERSION), 0)[0] : 0;

  let rows = [];
  const deletedKeys = [];
  if (op === DELTA_OP.SNAPSHOT || op === DELTA_OP.PATCH) {
    const sidBuf = tlvs.get(TLV.SCHEMA_ID);
    if (!sidBuf) throw new Error('Missing SchemaID TLV for STATE_DELTA');
    const [schemaId] = decodeULEB128(sidBuf, 0, 65535);
    const schema = manifest.schemas?.[String(schemaId)] || manifest.schemas?.[schemaId];
    if (!schema) throw new Error(`Unknown SchemaID: ${schemaId}`);
    const [colLen, p2] = decodeULEB128(plain, pos, limits.maxPlainBytes);
    pos = p2;
    if (pos + colLen > plain.length) throw new Error('Truncated STATE_DELTA columnar block');
    rows = decodeSchemaColumnar(plain.subarray(pos, pos + colLen), schema, limits);
    pos += colLen;
    const [delCount, p3] = decodeULEB128(plain, pos, limits.maxRows);
    pos = p3;
    for (let i = 0; i < delCount; i++) {
      const [dk, np] = decodeULEB128(plain, pos);
      deletedKeys.push(dk);
      pos = np;
    }
  } else if (op !== DELTA_OP.NO_CHANGE && op !== DELTA_OP.RESYNC) {
    throw new Error(`Unknown STATE_DELTA op: ${op}`);
  }
  if (pos !== plain.length) throw new Error('Trailing bytes in STATE_DELTA');
  return { op, baseVersion: baseVer, targetVersion: targetVer, meta, rows, deletedKeys };
}

// ---------------------------------------------------------------------------
// High-Level Client Manager (Manifest Cache + KAT + StateDelta + Image Pre-Compression)
// ---------------------------------------------------------------------------
export class LscClient {
  constructor({ manifestUrl = '/api/lsc-exp/manifest' } = {}) {
    this.manifestUrl = manifestUrl;
    this.manifest = null;
    this.katPassed = false;
    this.disabled = false;
    this.streams = new Map();
  }

  async init() {
    if (this.manifest && this.katPassed) return this.manifest;
    const resp = await fetch(this.manifestUrl, { headers: { Accept: 'application/json' } });
    if (!resp.ok) throw new Error(`Manifest fetch failed: ${resp.status}`);
    const raw = await resp.json();
    const dictBytes = base64ToBytes(raw.dictionary.data_b64);
    const actualHash = await sha256Hex(dictBytes);
    if (actualHash !== raw.dictionary.sha256) {
      throw new Error(`Dictionary SHA-256 mismatch: expected ${raw.dictionary.sha256}, got ${actualHash}`);
    }
    const vocabList = (raw.vocabulary?.tokens_b64 || []).map(base64ToBytes);
    this.manifest = {
      raw,
      dictId: raw.dictionary.id,
      dictBytes,
      vocabList,
      schemas: raw.schemas,
    };
    await this.runLocalKat();
    this.katPassed = true;
    return this.manifest;
  }

  async runLocalKat() {
    // 1. Minimal golden vector check (spec §5.6)
    const golden = Uint8Array.from([0x4c, 0x53, 0x43, 0x32, 0x00, 0x00, 0x00, 0x00, 0x00, 0x03, 0x03, 0x35, 0x24, 0x41, 0xc2, 0x61, 0x62, 0x63]);
    const dec0 = await decodeLsc2Frame(golden, this.manifest);
    if (TEXT_DECODER.decode(dec0.bytes) !== 'abc') throw new Error('KAT golden vector failed');

    // 2. TokenStream round-trip with rare CJK Ext-B, ZWJ Emoji & literal PUA
    const sample = '学生张䶮、李𪚥、王𠮷提交了🧪👨‍👩‍👧‍👦作业\uE000\uE105 data-lq-component="button"';
    const tokPlain = encodeTokenStream(sample, this.manifest.vocabList);
    const tokFrame = await encodeLsc2Frame({ fmtId: FMT.HTML, transformId: TF.TOKEN_STREAM, codecId: CODEC.DEFLATE, plain: tokPlain });
    const dec1 = await decodeLsc2Frame(tokFrame, this.manifest);
    if (dec1.text !== sample) throw new Error('KAT TokenStream Unicode round-trip failed');

    // 3. SchemaColumnar bidirectional round-trip with nullable fields & rare names
    const schema = this.manifest.schemas['103'];
    const sampleRows = [
      { question_id: 1, kind: 'code', answer_text: '张䶮 def f(): return "𪚥🧪\uE000"', confidence: 95, flagged: false, elapsed_ms: 1200 },
      { question_id: 2, kind: 'essay', answer_text: '王𠮷 算法时间复杂度 O(N log N)', confidence: 88, flagged: true, elapsed_ms: 4320 },
    ];
    const colPlain = encodeSchemaColumnar(sampleRows, schema);
    const colFrame = await encodeLsc2Frame({
      fmtId: FMT.JSON,
      transformId: TF.SCHEMA_COLUMNAR,
      codecId: CODEC.DEFLATE,
      plain: colPlain,
      tlvs: [[TLV.SCHEMA_ID, encodeULEB128(103), true]],
    });
    const dec2 = await decodeLsc2Frame(colFrame, this.manifest);
    if (JSON.stringify(dec2.rows) !== JSON.stringify(sampleRows)) throw new Error('KAT SchemaColumnar round-trip failed');
    return true;
  }

  async fetchLscJson(url, { codec = 'deflate-dict', fallbackUrl = null } = {}) {
    if (!this.disabled) {
      try {
        await this.init();
        const t0 = performance.now();
        const resp = await fetch(url, {
          headers: {
            Accept: `${LSC2_MEDIA_TYPE}, application/json;q=0.9`,
            'X-LSC-Version': '2',
            'X-LSC-Codec': codec,
          },
        });
        const ct = (resp.headers.get('content-type') || '').toLowerCase();
        if (resp.ok && ct.includes('application/x-lanshare-lsc')) {
          const buf = new Uint8Array(await resp.arrayBuffer());
          const tDec0 = performance.now();
          const decoded = await decodeLsc2Frame(buf, this.manifest);
          const decodeMs = performance.now() - tDec0;
          return {
            protocol: 'LSC2',
            wireBytes: buf.byteLength,
            totalMs: performance.now() - t0,
            decodeMs,
            serverEncodeMs: Number(resp.headers.get('x-lsc-encode-ms') || 0),
            decoded,
          };
        }
        if (resp.ok) {
          const data = await resp.json();
          return { protocol: 'JSON_FALLBACK', totalMs: performance.now() - t0, decodeMs: 0, data };
        }
        if (resp.status === 401 || resp.status === 403) {
          return Promise.reject(new Error(`HTTP ${resp.status}`));
        }
        throw new Error(`HTTP ${resp.status}`);
      } catch (err) {
        // Fail-Open single retry to standard JSON!
        const retryUrl = fallbackUrl || url;
        const resp = await fetch(retryUrl, { headers: { Accept: 'application/json' } });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const data = await resp.json();
        return { protocol: 'FAIL_OPEN_JSON', fallbackReason: err.message, data };
      }
    }
    const resp = await fetch(fallbackUrl || url, { headers: { Accept: 'application/json' } });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    return { protocol: 'JSON_ONLY', data: await resp.json() };
  }

  async sendLscColumnar(url, rows, schemaId = 103) {
    await this.init();
    const schema = this.manifest.schemas[String(schemaId)];
    const tEnc0 = performance.now();
    const plain = encodeSchemaColumnar(rows, schema);
    const frame = await encodeLsc2Frame({
      fmtId: FMT.JSON,
      transformId: TF.SCHEMA_COLUMNAR,
      codecId: CODEC.DEFLATE,
      plain,
      tlvs: [[TLV.SCHEMA_ID, encodeULEB128(schemaId), true]],
    });
    const encodeMs = performance.now() - tEnc0;
    const tNet0 = performance.now();
    const resp = await fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': LSC2_MEDIA_TYPE,
        Accept: 'application/json',
      },
      body: frame,
    });
    const receipt = await resp.json();
    return {
      ok: resp.ok,
      encodeMs,
      networkMs: performance.now() - tNet0,
      wireBytes: frame.byteLength,
      receipt,
    };
  }

  applyStateDelta(streamId, delta, pkField = 'student_pk_id') {
    let state = this.streams.get(streamId) || { version: 0, rowsByPk: new Map(), order: [], meta: {} };
    if (delta.op === DELTA_OP.NO_CHANGE) {
      return { changed: false, version: state.version, rowCount: state.order.length, state };
    }
    if (delta.op === DELTA_OP.SNAPSHOT) {
      const rowsByPk = new Map();
      const order = [];
      for (const r of delta.rows) {
        rowsByPk.set(r[pkField], r);
        order.push(r[pkField]);
      }
      state = { version: delta.targetVersion, rowsByPk, order, meta: delta.meta || {} };
      this.streams.set(streamId, state);
      return { changed: true, op: 'SNAPSHOT', version: state.version, rowCount: order.length, state };
    }
    if (delta.op === DELTA_OP.PATCH) {
      if (delta.baseVersion !== state.version) {
        return { changed: false, needsResync: true, expectedBase: state.version, gotBase: delta.baseVersion };
      }
      // Atomic copy-on-write patch
      const nextMap = new Map(state.rowsByPk);
      const nextOrder = state.order.slice();
      for (const r of delta.rows) {
        const pk = r[pkField];
        if (!nextMap.has(pk)) nextOrder.push(pk);
        nextMap.set(pk, r);
      }
      for (const dk of delta.deletedKeys) {
        if (nextMap.delete(dk)) {
          const ix = nextOrder.indexOf(dk);
          if (ix >= 0) nextOrder.splice(ix, 1);
        }
      }
      state = { version: delta.targetVersion, rowsByPk: nextMap, order: nextOrder, meta: { ...state.meta, ...(delta.meta || {}) } };
      this.streams.set(streamId, state);
      return { changed: true, op: 'PATCH', version: state.version, rowCount: nextOrder.length, state };
    }
    return { changed: false, needsResync: true };
  }
}

// ---------------------------------------------------------------------------
// Dual-Hash Content-Aware Client Image Pre-Compressor
// ---------------------------------------------------------------------------
export async function prepareImageForUpload(fileOrBlob, { kind = 'photo', maxSide = 1600, quality = 0.80 } = {}) {
  const t0 = performance.now();
  const origBuf = await fileOrBlob.arrayBuffer();
  const originalSha256 = await sha256Hex(origBuf);
  const origBytes = origBuf.byteLength;

  if (typeof createImageBitmap !== 'function' || typeof document === 'undefined') {
    return {
      blob: fileOrBlob,
      originalSha256,
      transcodedSha256: originalSha256,
      origBytes,
      outBytes: origBytes,
      transcoded: false,
      mime: fileOrBlob.type || 'application/octet-stream',
      encodeMs: performance.now() - t0,
    };
  }

  const bitmap = await createImageBitmap(fileOrBlob);
  try {
    // Screenshots keep full resolution so small code/formula text is never blurred;
    // Camera photos scale longest edge to maxSide (default 1600px).
    let targetW = bitmap.width;
    let targetH = bitmap.height;
    if (kind === 'photo' && Math.max(targetW, targetH) > maxSide) {
      const scale = maxSide / Math.max(targetW, targetH);
      targetW = Math.max(1, Math.round(targetW * scale));
      targetH = Math.max(1, Math.round(targetH * scale));
    }

    const canvas = document.createElement('canvas');
    canvas.width = targetW;
    canvas.height = targetH;
    const ctx = canvas.getContext('2d');
    ctx.drawImage(bitmap, 0, 0, targetW, targetH);

    // Screenshot uses high-fidelity WebP (q=0.95) to keep text sharp; photo uses q=0.80
    const targetQ = kind === 'screenshot' ? 0.95 : quality;
    const candidate = await new Promise((resolve) => canvas.toBlob(resolve, 'image/webp', targetQ));

    // Safety guard: never upload a transcoded file if it failed, isn't WebP, or is larger than original!
    if (!candidate || candidate.type !== 'image/webp' || candidate.size >= origBytes) {
      return {
        blob: fileOrBlob,
        originalSha256,
        transcodedSha256: originalSha256,
        origBytes,
        outBytes: origBytes,
        width: bitmap.width,
        height: bitmap.height,
        transcoded: false,
        mime: fileOrBlob.type || 'image/png',
        encodeMs: performance.now() - t0,
      };
    }

    const outBuf = await candidate.arrayBuffer();
    const transcodedSha256 = await sha256Hex(outBuf);
    return {
      blob: candidate,
      originalSha256,
      transcodedSha256,
      origBytes,
      outBytes: candidate.size,
      width: targetW,
      height: targetH,
      transcoded: true,
      mime: 'image/webp',
      encodeMs: performance.now() - t0,
    };
  } finally {
    bitmap.close();
  }
}
