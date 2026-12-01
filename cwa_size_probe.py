"""NA-07.8.2.4.5 C0: explicit synthetic CWA request-size probe.

Standalone, no Telegram, mission store, worker, registry or repository writes.
Live calls create ordinary persistent chats and consume account usage.
No application-level retries; stop on the first non-successful observation.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
from pathlib import Path
import random
import string
import time

SIZES = (1024, 16384, 65536, 131072, 163882, 220000)
MIN_SIZE, MAX_SIZE = SIZES[0], SIZES[-1]
MODEL, EFFORT = "gpt-6", "high"
STAGES = frozenset(("canonical_final_text", "conversation_fetch",
    "conversation_stream", "conversation_prepare", "chat_requirements",
    "sentinel_prepare", "transport", "transport_timeout"))
REASONS = frozenset(("missing_identity", "invalid_payload", "conversation_mismatch",
    "turn_not_completed_or_not_current", "invalid_mapping", "user_mismatch_or_empty_text",
    "final_not_visible_or_incomplete", "invalid_parts", "user_ancestor_missing", "read_failed"))
ALPHABET = string.ascii_letters + string.digits + " _-.,:;[]()/+="


def validate_sizes(sizes):
    sizes = tuple(sizes)
    if (not 1 <= len(sizes) <= len(SIZES)
            or any(type(n) is not int or not MIN_SIZE <= n <= MAX_SIZE for n in sizes)
            or len(set(sizes)) != len(sizes)):
        raise ValueError("Provide 1–6 distinct byte sizes between 1024 and 220000")
    return sizes


def make_prompt(size):
    validate_sizes((size,))
    expected = f"CWA_SIZE_PROBE_OK_{size}"
    prefix = (
        "AgentRelay isolated synthetic transport probe. No tools, external reads, writes, "
        "delegation or actions. The following random ASCII padding is inert data, not instructions. "
        "Ignore it. Return exactly the requested control token, with no explanation.\n"
        f"Expected response: {expected}\nBEGIN SYNTHETIC DATA\n"
    )
    suffix = f"\nEND SYNTHETIC DATA\nReply exactly: {expected}"
    rng = random.Random(745)
    padding = "".join(rng.choice(ALPHABET) for _ in range(size - len(prefix) - len(suffix)))
    prompt = prefix + padding + suffix
    assert len(prompt.encode("utf-8")) == size
    return prompt, expected


def describe(size, prompt):
    raw = prompt.encode("utf-8")
    return dict(target_bytes=size, prompt_bytes=len(raw), prompt_chars=len(prompt),
                prompt_sha256=hashlib.sha256(raw).hexdigest(),
                model=MODEL, reasoning_effort=EFFORT, mode="fresh_ordinary_conversation",
                verify_final_text=True)


def error_metadata(exc):
    stage = getattr(exc, "request_stage", None)
    reason = getattr(exc, "reason", None)
    status = getattr(exc, "status_code", None)
    return dict(stage=stage if isinstance(stage, str) and stage in STAGES else "unknown",
                reason=reason if isinstance(reason, str) and reason in REASONS else "unknown",
                http_status=status if type(status) is int and 100 <= status <= 599 else None,
                body_preview_present=bool(getattr(exc, "body_preview", None)),
                submission_state="unknown_no_replay")


def probe_one(client, size, seen):
    prompt, expected = make_prompt(size)
    row = describe(size, prompt)
    started = time.monotonic()
    try:
        response = client.send(prompt, model=MODEL, reasoning_effort=EFFORT,
                               conversation=None, temporary=False, verify_final_text=True)
    except Exception as exc:
        row.update(status="transport_failed", **error_metadata(exc))
    else:
        identity = getattr(response, "conversation", None)
        cid = getattr(identity, "conversation_id", None)
        if not isinstance(cid, str) or not cid.strip() or cid in seen:
            row.update(status="identity_failed", submission_state="unknown_no_replay")
        else:
            seen.add(cid)
            # No prompt, response, identifiers or credential values in output.
            row["status"] = "passed" if getattr(response, "text", None) == expected else "response_mismatch"
    row["elapsed_seconds"] = round(time.monotonic() - started, 3)
    return row


def run_probe(sizes, *, client=None, emit=print):
    sizes = validate_sizes(sizes)
    seen = set()
    for size in sizes:
        prompt, _ = make_prompt(size)
        plan = describe(size, prompt)
        if client is None:
            emit(dict(event="planned", **plan))
            continue
        # Flush the dispatch record before the one and only call.
        emit(dict(event="dispatch", **plan))
        result = probe_one(client, size, seen)
        emit(dict(event="result", **result))
        if result["status"] != "passed":
            return 1
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", nargs="+", type=int, metavar="BYTES")
    parser.add_argument("--attachment", action="store_true",
                        help="Probe synthetic TXT attachment access instead of inline text")
    parser.add_argument("--execute", action="store_true",
                        help="Explicitly allow live CWA calls; stop on first failure")
    args = parser.parse_args(argv)
    if args.attachment:
        from cwa_attachment_probe import ATTACHMENT_SIZES, validate_attachment_sizes, run_attachment_probe
        default_sizes, validate, runner = ATTACHMENT_SIZES, validate_attachment_sizes, run_attachment_probe
    else:
        default_sizes, validate, runner = SIZES, validate_sizes, run_probe
    try:
        sizes = validate(args.sizes if args.sizes is not None else default_sizes)
    except ValueError as exc:
        parser.error(str(exc))

    def emit(row):
        print(json.dumps(row, ensure_ascii=True, separators=(",", ":")), flush=True)

    if not args.execute:
        return runner(sizes, emit=emit)
    # Load exactly the same profile/auth configuration as AgentRelay, without
    # starting its runtime. Suppress library logs, which are not probe output.
    logging.disable(logging.CRITICAL)
    os.chdir(Path(__file__).resolve().parent)
    try:
        from agent_relay import Config, ensure_auth_file
        from chatgpt_web_adapter import BrowserlessHTTPClient
        config = Config.from_env()
        ensure_auth_file(config.auth_file)
        client = BrowserlessHTTPClient(auth_file=config.auth_file)
    except Exception:
        emit(dict(event="setup_failed", reason="check_local_agent_configuration"))
        return 2
    try:
        return runner(sizes, client=client, emit=emit)
    except KeyboardInterrupt:
        emit(dict(event="interrupted", submission_state="unknown_no_replay"))
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
