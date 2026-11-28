"""NA-07.6.3.1: bounded, structured local test failure observations.

Process output is untrusted. Never store arbitrary exception messages, tracebacks,
source lines, absolute paths, parameter reprs or raw stdout/stderr. A matching
test header/exception label is a hint, not proof of the failure's root cause.
"""
from __future__ import annotations

import re
from typing import Any

from local_execution import execution_record
from local_diagnostics import bounded_excerpt

MAX_FAILURES = 8
_MAX_ID = 180
_ID = r"[A-Za-z_][A-Za-z0-9_]*"
_DOTTED = _ID + r"(?:\." + _ID + r")*"
_PYTEST = r"(?:[A-Za-z_][A-Za-z0-9_-]*/)*[A-Za-z_][A-Za-z0-9_-]*\.py(?:::" + _ID + r")+"
_TEST_ID = re.compile(r"(?:" + _DOTTED + "|" + _PYTEST + r")\Z")
_UNIT = re.compile(r"^(FAIL|ERROR): " + _ID + r" \((" + _DOTTED + r")\)(?:\s|$)")
_PY = re.compile(r"^(FAILED|ERROR) (" + _PYTEST + r")(?:\[[^\r\n]*?\])?(?: - (.*))?$")
_EXCEPTIONS = frozenset({
    "AssertionError", "TypeError", "ValueError", "RuntimeError", "IndexError",
    "KeyError", "AttributeError", "ZeroDivisionError", "OverflowError",
    "ImportError", "ModuleNotFoundError", "FileNotFoundError", "PermissionError",
    "TimeoutError", "NotImplementedError", "NameError", "SyntaxError",
    "OSError", "RecursionError", "MemoryError", "FloatingPointError",
})
_EXCEPTION = re.compile(r"^(" + "|".join(sorted(_EXCEPTIONS)) + r")(?::(?: |$)|$)")
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_NUMBER = r"[-+]?(?:\d{1,20}(?:\.\d{0,20})?|\.\d{1,20})(?:[eE][-+]?\d{1,4})?"
_NUMERIC = re.compile(r"^AssertionError: " + _NUMBER + r" != " + _NUMBER + r"(?:\s|$)")
_CAPTURES = frozenset({"parsed", "unparsed", "not_captured"})
_FAILURE_STATUSES = frozenset({"failed","no_tests","timeout","output_limit","unavailable"})


def _exception(line: str) -> tuple[str,str]:
    match = _EXCEPTION.match(line)
    if not match:
        return "", ""
    name = match.group(1)
    detail = "numeric_comparison" if _NUMERIC.match(line) else (
        "assertion" if name == "AssertionError" else "exception")
    return name, detail


def _parse_output(text: str, preset: str) -> list[dict]:
    # Redact known env secrets before selecting even identifiers; omit paths,
    # arbitrary strings, test parameter values and assertion operands entirely.
    text = bounded_excerpt(_ANSI.sub("",text[-4000:]))
    found = []
    current = None
    for line in text.splitlines():
        if preset == "unittest":
            match = _UNIT.match(line)
            if match:
                current = {"test_id":match.group(2),
                           "kind":"failure" if match.group(1) == "FAIL" else "error",
                           "exception":"","detail":""}
                found.append(current)
                continue
            if line.startswith("===") or line.startswith("Ran "):
                current = None
            if current is not None:
                name,detail = _exception(line)
                if name:
                    current.update(exception=name,detail=detail)
        else:
            match = _PY.match(line)
            if match:
                name,detail = _exception(match.group(3) or "")
                found.append({"test_id":match.group(2),
                              "kind":"failure" if match.group(1) == "FAILED" else "error",
                              "exception":name,"detail":detail})
    unique = []
    for item in found:
        if _valid_item(item) and item not in unique:
            unique.append(item)
        if len(unique) >= MAX_FAILURES:
            break
    return unique


def _valid_item(item: Any) -> bool:
    if not isinstance(item,dict) or set(item) != {"test_id","kind","exception","detail"}:
        return False
    test_id,kind,name,detail = (item[k] for k in ("test_id","kind","exception","detail"))
    if (not all(isinstance(v,str) for v in (test_id,kind,name,detail))
            or len(test_id) > _MAX_ID or not _TEST_ID.fullmatch(test_id)
            or kind not in ("failure","error")):
        return False
    # Do not retain an identifier containing any currently known secret value.
    if bounded_excerpt(test_id) != test_id:
        return False
    return ((name == "" and detail == "")
            or (name == "AssertionError" and detail in ("assertion","numeric_comparison"))
            or (name in _EXCEPTIONS - {"AssertionError"} and detail == "exception"))


def failure_evidence_record(data: Any, execution: Any, workspace: Any, sha: str) -> dict | None:
    observed = execution_record(execution,workspace,sha)
    if (not observed or observed["status"] not in _FAILURE_STATUSES
            or not isinstance(data,dict) or data.get("source") != "local_runner_output"):
        return None
    identity = ("commit_sha","workspace_id","preset","status","observed_at","exit_code","tests_run")
    if any(data.get(k) != observed[k] or k not in data for k in identity):
        return None
    capture,failures = data.get("capture"),data.get("failures")
    if (not isinstance(capture,str) or capture not in _CAPTURES
            or not isinstance(failures,list) or len(failures) > MAX_FAILURES
            or bool(failures) != (capture == "parsed")
            or any(not _valid_item(v) for v in failures)):
        return None
    # Rebuild from allowlisted fields, even on history/event re-normalization.
    return {"source":"local_runner_output",**{k:observed[k] for k in identity},
            "capture":capture,"failures":[dict(v) for v in failures]}


def build_failure_evidence(execution: Any, workspace: Any, sha: str, output: str) -> dict | None:
    observed = execution_record(execution,workspace,sha)
    if not observed or observed["status"] not in _FAILURE_STATUSES:
        return None
    text = output if isinstance(output,str) else ""
    failures = _parse_output(text,observed["preset"]) if text else []
    data = {"source":"local_runner_output",
            **{k:observed[k] for k in ("commit_sha","workspace_id","preset","status",
                                     "observed_at","exit_code","tests_run")},
            "capture":"parsed" if failures else "unparsed" if text else "not_captured",
            "failures":failures}
    return failure_evidence_record(data,observed,workspace,sha)
