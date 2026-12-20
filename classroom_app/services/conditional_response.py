"""Conditional (ETag / 304) responses for hot JSON read endpoints.

Two entry points, on purpose:

* ``payload_etag`` hashes the exact payload that will be sent, so a
  "not modified" answer can never disagree with the body. It is the safe
  default when the caller has already built the payload.
* ``token_etag`` hashes a caller-supplied version token, for endpoints that can
  derive one from an indexed aggregate instead of serializing every row.

Routes that return a Pydantic-validated dict should use ``apply_etag_headers``
plus ``not_modified`` so FastAPI still validates the 200 body; routes without a
response model can use ``conditional_json`` and skip the second serialization.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from fastapi import Request, Response
from fastapi.responses import JSONResponse


PRIVATE_NO_STORE = "private, no-store"
CLOCK_FIELDS = frozenset({"server_now", "remaining_seconds"})

PRIVATE_CONDITIONAL_HEADERS = {
    "Cache-Control": "private, no-cache",
    "Vary": "Accept, Accept-Encoding",
}


def _digest(value: bytes) -> str:
    return hashlib.blake2b(value, digest_size=12).hexdigest()


def payload_etag(payload: Any) -> str:
    """Weak validator derived from the exact JSON bytes the client will receive."""
    serialized = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), default=str
    ).encode("utf-8")
    return f'W/"{_digest(serialized)}"'


def token_etag(token: str) -> str:
    """Weak validator derived from a cheap, monotonic version token."""
    return f'W/"{_digest(str(token).encode("utf-8"))}"'


def payload_etag_ignoring(payload: Any, *, ignore: dict[str, frozenset[str]]) -> str:
    """Hash a payload after dropping volatile sub-keys from named objects.

    Endpoints that embed a server clock (``server_now``, ``remaining_seconds``)
    change on every request. Hashing them makes the validator rotate every
    second and the 304 branch unreachable; the clock still ships in the body,
    the client just keeps counting locally until the next full response.
    """
    if not ignore or not isinstance(payload, dict):
        return payload_etag(payload)
    reduced = dict(payload)
    for field, keys in ignore.items():
        value = reduced.get(field)
        if isinstance(value, dict):
            reduced[field] = {key: item for key, item in value.items() if key not in keys}
    return payload_etag(reduced)


def _strip_weak(validator: str) -> str:
    value = validator.strip()
    return value[2:] if value[:2].upper() == "W/" else value


def if_none_match_matches(request: Request, etag: str) -> bool:
    """RFC 7232 If-None-Match matching, including lists and the ``*`` wildcard.

    A plain string comparison silently misses ``W/"x", "y"`` lists and weak
    validators, which is how a conditional path quietly degrades into a full
    response.
    """
    return matches_etag(",".join(request.headers.getlist("if-none-match")), etag)


def matches_etag(header: str, etag: str) -> bool:
    if not header:
        return False
    wanted = _strip_weak(etag)
    for candidate in str(header).split(","):
        value = candidate.strip()
        if not value:
            continue
        if value == "*" or _strip_weak(value) == wanted:
            return True
    return False


def not_modified(etag: str, *, cache_control: str = "private, no-cache") -> Response:
    headers = {**PRIVATE_CONDITIONAL_HEADERS, "Cache-Control": cache_control, "ETag": etag}
    return Response(status_code=304, headers=headers)


def apply_etag_headers(response: Response, etag: str, *, cache_control: str = "private, no-cache") -> None:
    """Attach the validator to an already-constructed response (200 path)."""
    response.headers["ETag"] = etag
    for name, value in PRIVATE_CONDITIONAL_HEADERS.items():
        response.headers[name] = value
    response.headers["Cache-Control"] = cache_control


def conditional_json(request: Request, payload: Any, *, cache_control: str = "private, no-cache") -> Response:
    """Full conditional response for routes without a Pydantic response model."""
    etag = payload_etag(payload)
    if if_none_match_matches(request, etag):
        return not_modified(etag, cache_control=cache_control)
    headers = {**PRIVATE_CONDITIONAL_HEADERS, "Cache-Control": cache_control, "ETag": etag}
    return JSONResponse(payload, headers=headers)


def classroom_snapshot_response(request: Request, user: dict, snapshot: dict) -> Response:
    """Only call after current classroom access and visibility have been checked."""
    scope = [request.url.path, user["role"], str(user["id"]), user.get("session_id")]
    view = _digest(json.dumps(scope, separators=(",", ":")).encode())
    payload = {"status": "ok", "snapshot": snapshot, "view": view}
    etag = payload_etag(payload)
    headers = {"Cache-Control": PRIVATE_NO_STORE, "Vary": "Cookie, Authorization, Accept-Encoding", "ETag": etag}
    validators = ",".join(request.headers.getlist("if-none-match"))
    if "*" not in validators and matches_etag(validators, etag):
        return Response(status_code=304, headers=headers)
    return JSONResponse(payload, headers=headers)


def conditional_detail(request: Request, response: Response, payload: dict, *, assignment_clock: bool = False):
    ignore = {"assignment": CLOCK_FIELDS} if assignment_clock else {}
    etag = payload_etag_ignoring(payload, ignore=ignore)
    if if_none_match_matches(request, etag):
        return not_modified(etag, cache_control=PRIVATE_NO_STORE)
    apply_etag_headers(response, etag, cache_control=PRIVATE_NO_STORE)
    return payload
