"""Rate limits are evidence availability, not failed development."""
import unittest
from email.message import Message
from unittest.mock import patch
from urllib.error import HTTPError

from github_ci import observe_ci, ci_record, ci_label

SHA = 'a' * 40
BRANCH = 'agentrelay/work-1'
REPO = 'owner/repo'
NOW = 1780000000


def error(code=403, remaining='0', reset=str(NOW + 2), retry_after=None):
    headers = Message()
    for key, value in [('X-RateLimit-Remaining', remaining),
                       ('X-RateLimit-Reset', reset), ('Retry-After', retry_after)]:
        if value is not None:
            headers[key] = value
    return HTTPError('https://api.github.com', code, 'private provider text', headers, None)


def success():
    return {'total_count': 1, 'workflow_runs': [dict(id=1, status='completed',
        conclusion='success', head_sha=SHA, head_branch=BRANCH)]}


class RateLimitTests(unittest.TestCase):
    def observe(self, responses, *, budget=0, stop_at=None):
        elapsed = [0.0]
        with patch('github_ci._get', side_effect=responses) as get, \
             patch('github_ci.time.monotonic', side_effect=lambda: elapsed[0]), \
             patch('github_ci.time.time', side_effect=lambda: NOW + elapsed[0]), \
             patch('github_ci.time.sleep', side_effect=lambda s: elapsed.__setitem__(0, elapsed[0] + s)):
            result = observe_ci(REPO, BRANCH, SHA, wait_seconds=budget,
                permitted=lambda: stop_at is None or elapsed[0] < stop_at)
        return result, get.call_count, elapsed[0]

    def test_exhaustion_persists_without_false_failure(self):
        result, calls, elapsed = self.observe([error(reset=str(NOW + 3600))], budget=180)
        self.assertEqual((result['status'], calls, elapsed), ('unavailable', 1, 0))
        self.assertEqual(result.get('unavailable_reason'), 'rate_limit_exhausted')
        self.assertEqual(result.get('retry_not_before'), NOW + 3601)
        self.assertEqual(ci_record(result, SHA), result)
        self.assertIn('лимит', ci_label(result, SHA))
        self.assertNotIn('private provider text', str(result))

    def test_short_reset_reobserves_exact_ci_once(self):
        result, calls, elapsed = self.observe([error(), success()], budget=10)
        self.assertEqual((result['status'], calls, elapsed), ('passed', 2, 3))
        self.assertNotIn('unavailable_reason', result)

    def test_second_rate_limit_does_not_loop(self):
        result, calls, elapsed = self.observe([error(), error(reset=str(NOW + 5))], budget=20)
        self.assertEqual((result['status'], calls, elapsed), ('unavailable', 2, 3))
        self.assertEqual(result.get('retry_not_before'), NOW + 6)

    def test_stop_during_wait_prevents_retry(self):
        result, calls, elapsed = self.observe([error()], budget=10, stop_at=1)
        self.assertIsNone(result)
        self.assertEqual((calls, elapsed), (1, 1))

    def test_unknown_past_or_conflicting_reset_never_retries(self):
        for exc in (error(reset=None), error(reset='secret'), error(reset=str(NOW - 1)),
                    error(retry_after='60'), error(retry_after='invalid')):
            with self.subTest(exc=exc.headers):
                result, calls, elapsed = self.observe([exc], budget=10)
                self.assertEqual((result['status'], calls, elapsed), ('unavailable', 1, 0))
                self.assertEqual(result.get('unavailable_reason'), 'rate_limit_exhausted')

    def test_non_limit_http_errors_stay_generic(self):
        for exc in (error(401), error(403, remaining='10'), error(500)):
            result, calls, _ = self.observe([exc], budget=10)
            self.assertEqual((result['status'], calls), ('unavailable', 1))
            self.assertNotIn('unavailable_reason', result)

    def test_diagnostics_cannot_be_attached_to_success_or_malformed(self):
        result, _, _ = self.observe([success()])
        self.assertIsNone(ci_record(dict(result, unavailable_reason='rate_limit_exhausted', retry_not_before=NOW), SHA))
        blocked, _, _ = self.observe([error()])
        for invalid in (True, 'secret', -1, 10**12):
            self.assertIsNone(ci_record(dict(blocked, retry_not_before=invalid), SHA))
        self.assertIsNone(ci_record(dict(blocked, unavailable_reason='arbitrary text'), SHA))


if __name__ == '__main__':
    unittest.main()
