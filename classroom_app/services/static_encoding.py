"""Accept-Encoding parsing and precompressed sidecar selection for static assets."""
from __future__ import annotations

import os
import stat


def accepted_encodings(header: str) -> dict[str, float]:
    """Parse an HTTP Accept-Encoding header into lowercase encoding -> q-value."""
    result: dict[str, float] = {}
    if not header:
        return result
    for raw_item in str(header).split(","):
        item = raw_item.strip()
        if not item:
            continue
        parts = [part.strip() for part in item.split(";")]
        encoding = parts[0].lower()
        if not encoding:
            continue
        q_value = 1.0
        for param in parts[1:]:
            if "=" not in param:
                continue
            key, raw_q = param.split("=", 1)
            if key.strip().lower() != "q":
                continue
            try:
                parsed = float(raw_q.strip())
            except ValueError:
                q_value = 0.0
                break
            if parsed < 0.0 or parsed > 1.0 or parsed != parsed:
                q_value = 0.0
            else:
                q_value = parsed
            break
        result[encoding] = q_value
    return result


def encoding_quality(parsed: dict[str, float], coding: str) -> float:
    if coding == "identity":
        return parsed.get("identity", 0.0 if parsed.get("*") == 0 else 1.0)
    return parsed.get(coding, parsed.get("*", 0.0))


def prefers_coding(parsed: dict[str, float], coding: str) -> bool:
    quality = encoding_quality(parsed, coding)
    return quality > 0 and quality >= parsed.get("identity", 0.0)


def select_precompressed(
    full_path: str,
    original_size: int,
    accept_encoding: str,
) -> tuple[str, str, os.stat_result] | None:
    """Choose the best smaller precompressed sidecar (.br, then .gz) allowed by q>0."""
    parsed = accepted_encodings(accept_encoding)
    if not parsed:
        return None
    candidates: list[tuple[float, int, str, str]] = []
    for priority, (enc, suffix) in enumerate((("br", ".br"), ("gzip", ".gz"))):
        q_value = encoding_quality(parsed, enc)
        if prefers_coding(parsed, enc):
            candidates.append((-q_value, priority, enc, f"{full_path}{suffix}"))
    candidates.sort()
    for _, _, enc, cand_path in candidates:
        try:
            cand_stat = os.stat(cand_path, follow_symlinks=False)
        except OSError:
            continue
        if stat.S_ISREG(cand_stat.st_mode) and cand_stat.st_size < original_size:
            return enc, cand_path, cand_stat
    return None
