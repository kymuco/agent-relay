"""Bounded recovery for read-only GitHub evidence acquisition.

No retry of a mutation, Developer turn, CI trigger, or interrupted claim.
Callers still validate the exact response identity and enforce admission.
Diagnostics contain only fixed stage/reason codes, never raw responses,
credentials, URLs or exception text.
"""
import http.client
import json
import ssl
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from relay_logging import LOG

MAX_ATTEMPTS = 3
TIMEOUT = 8
BACKOFF = (1, 2)
MAX_RETRY_AFTER = 5
STAGES = frozenset(("commit_identity", "tree_entries", "branch_head"))
TRANSIENT_HTTP = frozenset((408, 429, 500, 502, 503, 504))


def _retry_after(headers):
    if headers is None:
        return None
    raw = headers.get("Retry-After")
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.isascii() or not raw.isdigit() or len(raw)>6:
        return -1
    return int(raw)


def _pause(delay, permitted):
    # Check the existing generation/claim fence throughout the short wait.
    remaining = delay
    while remaining > 0:
        if not permitted():
            return False
        step = min(0.25, remaining)
        time.sleep(step)
        remaining -= step
    return bool(permitted())


def read_json(request, *, opener, max_bytes, permitted, stage):
    """Retry transport failures of an identical GET, never invalid evidence.

    A 403 is retried only with a short explicit Retry-After and no exhausted
    primary rate-limit budget. Long backoff requests fail closed.
    The existing operation deadline/permission callback remains authoritative.
    """
    url = urlsplit(request.full_url)
    if (stage not in STAGES or request.get_method() != "GET"
            or url.scheme != "https" or url.netloc != "api.github.com"
            or not url.path.startswith("/repos/") or url.fragment
            or type(max_bytes) is not int or not 0 < max_bytes <= 4*1024*1024):
        raise ValueError("verification_read_scope")
    for attempt in range(1, MAX_ATTEMPTS+1):
        if not permitted():
            return None
        reason, status, retry, delay = None, None, False, 0
        try:
            with opener().open(request, timeout=TIMEOUT) as response:
                raw = response.read(max_bytes+1)
        except HTTPError as exc:
            status = exc.code if type(exc.code) is int and 100<=exc.code<=599 else None
            headers = exc.headers
            after = _retry_after(headers)
            exhausted = headers is not None and headers.get("X-RateLimit-Remaining")=="0"
            exc.close()
            reason = "http_error"
            retry = not exhausted and (status in TRANSIENT_HTTP or
                      (status==403 and after is not None and after>=0))
            if after is not None and not 0<=after<=MAX_RETRY_AFTER:
                retry = False
                reason = "retry_after_outside_budget"
            elif after is not None:
                delay = after
        except ssl.SSLCertVerificationError:
            reason = "tls_certificate"
        except URLError as exc:
            if isinstance(exc.reason, ssl.SSLCertVerificationError):
                reason = "tls_certificate"
            else:
                reason, retry = "transport_unavailable", True
        except (OSError, http.client.IncompleteRead, http.client.RemoteDisconnected):
            reason, retry = "transport_unavailable", True
        except (ValueError, TypeError, RecursionError):
            reason = "invalid_transport"
        else:
            if not permitted():
                return None
            if type(raw) is not bytes or len(raw)>max_bytes:
                reason = "response_size_or_type"
            else:
                try:
                    value = json.loads(raw)
                except (ValueError, TypeError, RecursionError):
                    reason = "invalid_json"
                else:
                    if type(value) is dict:
                        if attempt>1:
                            LOG.info("GitHub verification read recovered · %s · attempt %s",stage,attempt)
                        return value if permitted() else None
                    reason = "invalid_payload"
        if not permitted():
            return None
        again = retry and attempt<MAX_ATTEMPTS
        LOG.warning("GitHub verification read · %s · %s · HTTP %s · attempt %s/%s · %s",
                    stage,reason,status if status is not None else "-",attempt,MAX_ATTEMPTS,
                    "retry" if again else "unavailable")
        if not again or not _pause(max(delay, BACKOFF[attempt-1]), permitted):
            return None
    return None


def retry_branch_check(check, *, permitted):
    """Re-observe an exact ref only when the Git read command failed.

    A successful command returning a different head is negative evidence,
    not a network exception. Never retry a scope/origin validation error.
    """
    for attempt in range(1, 3):
        if not permitted():
            return False
        try:
            matched = check()
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            if isinstance(exc, RuntimeError) and str(exc)!="git verification command failed":
                raise
            LOG.warning("GitHub verification read · git_branch · command_unavailable · attempt %s/2",attempt)
            if not permitted():
                return False
            if attempt==2:
                raise
            if not _pause(1, permitted):
                return False
        else:
            if not permitted():
                return False
            if matched is True and attempt>1:
                LOG.info("GitHub verification read recovered · git_branch · attempt %s",attempt)
            return matched is True
    return False
