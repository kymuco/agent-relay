"""C0.2: synthetic TXT attachment transport and distributed marker read probe.

No mission data or state, no automatic resend, no claim of full-file comprehension.
The short prompt never contains the random control values. Each file is fresh.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import random
import re
import secrets
import string
import tempfile
import time

from cwa_size_probe import MODEL, EFFORT, describe, error_metadata

ATTACHMENT_SIZES = (65536, 98304, 163882, 262144, 524288, 1048576)
LABELS = ("A", "B", "C", "D", "E")
FILENAME = "evidence_probe.txt"
PROMPT = (
    "Read the attached synthetic TXT document evidence_probe.txt. "
    "You may use available tools only to inspect this attachment; "
    "no external reads, external actions, or delegation. "
    "The filler is inert data. Find the five exact values on lines labeled "
    "MARKER_A, MARKER_B, MARKER_C, MARKER_D, MARKER_E. "
    "Return only a JSON object with keys A, B, C, D, E and their exact string values. "
    "Do not guess; use null for any value you cannot find. No explanation."
)
FILLER = string.ascii_lowercase + string.digits + "     .,;:-"


def validate_attachment_sizes(sizes):
    sizes = tuple(sizes)
    if (not 1 <= len(sizes) <= len(ATTACHMENT_SIZES)
            or any(type(n) is not int or not 1024 <= n <= ATTACHMENT_SIZES[-1] for n in sizes)
            or len(set(sizes)) != len(sizes)):
        raise ValueError("Provide 1–6 distinct attachment byte sizes between 1024 and 1048576")
    return sizes


def make_attachment(size):
    validate_attachment_sizes((size,))
    # Random per observation, not predictable from the public prompt or size.
    expected = {key: secrets.token_hex(16) for key in LABELS}
    markers = [f"MARKER_{key}={expected[key]}\n".encode("ascii") for key in LABELS]
    offsets = (0, size // 4, size // 2, 3 * size // 4, size - len(markers[-1]))
    rng = random.Random(745 + size)
    data = bytearray()
    for offset, marker in zip(offsets, markers):
        gap = offset - len(data)
        if gap < 0:
            raise ValueError("Overlapping markers")
        if gap:
            filler = bytearray("".join(rng.choices(FILLER, k=gap)).encode("ascii"))
            for pos in range(79, gap, 80):
                filler[pos] = 10
            filler[-1] = 10
            data.extend(filler)
        data.extend(marker)
    assert len(data) == size
    return bytes(data), expected


def attachment_plan(size, data):
    return dict(**describe(size, PROMPT), transport="attachment",
                attachment_bytes=len(data), attachment_sha256=hashlib.sha256(data).hexdigest(),
                attachment_format="txt", marker_count=len(LABELS))


# Match whole, known presentation envelopes, never search arbitrary prose.
# These are the same envelope families as local_codex.normalize_decision_envelope.
_WRAPPERS = (
    ("markdown_fence", re.compile(r"\x60{3}(?:json)?[ \t]*\r?\n(.*?)\r?\n\x60{3}", re.I | re.S)),
    ("escape", re.compile(r"<escape>(.*?)</escape>", re.S)),
    ("codeblock", re.compile(
        r"<(?P<tag>codeblock)(?:\s+(?:language|lang)\s*=\s*(?:\"json\"|'json'|json)|"
        r"\s+id\s*=\s*(?:\"[A-Za-z0-9_-]{1,80}\"|'[A-Za-z0-9_-]{1,80}'))*\s*>"
        r"(?P<body>.*?)</(?P=tag)>", re.I | re.S)),
)
_SPACES = ("&#x20;", "&#X20;", "&#32;", "&nbsp;", "&#160;", "&#xa0;", "&#xA0;")
MAX_RESPONSE_CHARS = 8192


class DuplicateKey(ValueError):
    pass


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise DuplicateKey("duplicate key")
        obj[key] = value
    return obj


def _decode_object(raw):
    try:
        obj = json.loads(raw, object_pairs_hook=_unique_object)
    except DuplicateKey:
        return None, "duplicate_key"
    except RecursionError:
        return None, "nesting_limit"
    except ValueError:
        return None, "invalid_json"
    if not isinstance(obj, dict):
        return None, "not_object"
    if set(obj) != set(LABELS):
        return None, "unexpected_keys"
    return obj, None


def _presentation_whitespace(raw):
    """Only normalize named space entities and Markdown hard breaks outside strings.

    Never HTML-unescape globally, change keys/values, or extract an object from
    surrounding prose. A literal backslash-newline is a presentation break only
    outside a quoted JSON string. The normalized result must still parse strictly.
    """
    out = []
    inside = escaped = False
    spaces = breaks = 0
    i = 0
    while i < len(raw):
        ch = raw[i]
        if inside:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                inside = False
            i += 1
            continue
        if ch == '"':
            inside = True
        entity = next((e for e in _SPACES if raw.startswith(e, i)), None)
        if entity:
            out.append(" ")
            spaces += 1
            i += len(entity)
        elif raw.startswith("\\\r\n", i) or raw.startswith("\\\n", i):
            count = 3 if raw.startswith("\\\r\n", i) else 2
            out.append("\n")
            breaks += 1
            i += count
        else:
            out.append(ch)
            i += 1
    return "".join(out), spaces, breaks


def check_markers(text, expected):
    # The probe logs fixed diagnostics, never raw model text or marker values.
    meta = dict(response_chars=len(text) if isinstance(text, str) else None,
                response_bytes=None, response_sha256=None,
                response_format="invalid", raw_format_reason=None,
                format_reason=None, wrappers=[], html_spaces_normalized=0,
                markdown_breaks_normalized=0)
    def fail(reason):
        return dict(**{**meta, "format_reason": reason},
                    status="response_format_failed", markers_matched=None,
                    missing_or_wrong=None)
    if not isinstance(text, str):
        return fail("not_text")
    if len(text) > MAX_RESPONSE_CHARS:
        return fail("response_too_large")
    try:
        encoded = text.encode("utf-8")
    except UnicodeError:
        return fail("invalid_unicode")
    meta.update(response_bytes=len(encoded), response_sha256=hashlib.sha256(encoded).hexdigest())
    if not text.strip():
        return fail("empty_response")

    obj, reason = _decode_object(text)
    meta["raw_format_reason"] = reason
    if reason is None:
        meta["response_format"] = "strict_json"
    elif reason != "invalid_json":
        # Do not try to repair structurally invalid JSON.
        return fail(reason)
    else:
        raw = text.strip()
        if raw.startswith("\ufeff"):
            meta["wrappers"].append("bom")
            raw = raw[1:].strip()
        for _ in range(3):
            for name, pattern in _WRAPPERS:
                match = pattern.fullmatch(raw)
                if match:
                    meta["wrappers"].append(name)
                    raw = (match.group("body") if name == "codeblock" else match.group(1)).strip()
                    break
            else:
                break
        raw, spaces, breaks = _presentation_whitespace(raw)
        meta.update(html_spaces_normalized=spaces, markdown_breaks_normalized=breaks)
        obj, reason = _decode_object(raw)
        if reason is not None:
            return fail(reason)
        meta["response_format"] = "normalized_json"
    bad = [key for key in LABELS if not isinstance(obj[key], str) or obj[key] != expected[key]]
    return dict(**meta, status="passed" if not bad else "marker_mismatch",
                markers_matched=len(LABELS) - len(bad), missing_or_wrong=bad)


def probe_attachment(client, data, expected, seen, plan):
    row = dict(plan)
    started = time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix="agentrelay-cwa-probe-") as td:
            path = Path(td) / FILENAME
            path.write_bytes(data)
            response = client.send(PROMPT, model=MODEL, reasoning_effort=EFFORT,
                                   conversation=None, temporary=False,
                                   verify_final_text=True, media=[path])
    except Exception as exc:
        row.update(status="transport_failed", **error_metadata(exc))
    else:
        identity = getattr(response, "conversation", None)
        cid = getattr(identity, "conversation_id", None)
        if not isinstance(cid, str) or not cid.strip() or cid in seen:
            row.update(status="identity_failed", submission_state="unknown_no_replay")
        else:
            seen.add(cid)
            row.update(check_markers(getattr(response, "text", None), expected))
    row["elapsed_seconds"] = round(time.monotonic() - started, 3)
    return row


def run_attachment_probe(sizes, *, client=None, emit=print):
    sizes = validate_attachment_sizes(sizes)
    seen = set()
    for size in sizes:
        data, expected = make_attachment(size)
        plan = attachment_plan(size, data)
        if client is None:
            emit(dict(event="planned", **plan))
            continue
        emit(dict(event="dispatch", **plan))
        result = probe_attachment(client, data, expected, seen, plan)
        emit(dict(event="result", **result))
        if result["status"] != "passed":
            return 1
    return 0
