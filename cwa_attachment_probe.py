"""C0.2: synthetic TXT attachment transport and distributed marker read probe.

No mission data or state, no automatic resend, no claim of full-file comprehension.
The short prompt never contains the random control values. Each file is fresh.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import random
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


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("Duplicate key")
        obj[key] = value
    return obj


def check_markers(text, expected):
    # Strict bounded JSON; no raw response in output. Distinguish format from
    # access failures, but neither is proof that attachment processing failed.
    if not isinstance(text, str) or len(text) > 8192:
        return dict(status="response_format_failed", markers_matched=0, missing_or_wrong=list(LABELS))
    try:
        obj = json.loads(text, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        return dict(status="response_format_failed", markers_matched=0, missing_or_wrong=list(LABELS))
    if not isinstance(obj, dict) or set(obj) != set(LABELS):
        return dict(status="response_format_failed", markers_matched=0, missing_or_wrong=list(LABELS))
    bad = [key for key in LABELS if not isinstance(obj[key], str) or obj[key] != expected[key]]
    return dict(status="passed" if not bad else "marker_mismatch",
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
