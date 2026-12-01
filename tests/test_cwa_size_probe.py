"""Offline regression tests; no account, CWA, Telegram or network needed."""
import hashlib
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from cwa_size_probe import SIZES, make_prompt, validate_sizes, run_probe, probe_one


def response(cid, text):
    return SimpleNamespace(conversation=SimpleNamespace(conversation_id=cid), text=text)


class SizeProbeTests(unittest.TestCase):
    def test_exact_reproducible_byte_sizes(self):
        for n in SIZES:
            prompt, token = make_prompt(n)
            self.assertEqual(len(prompt.encode("utf-8")), n)
            self.assertEqual(make_prompt(n), (prompt, token))
            self.assertTrue(prompt.endswith("Reply exactly: " + token))
            self.assertTrue(prompt.isascii())
        for sizes in ([], [0], [220001], [True], [1024, 1024], list(range(1024, 1031))):
            with self.assertRaises(ValueError):
                validate_sizes(sizes)

    def test_dry_run_is_local_and_reports_hash(self):
        rows = []
        self.assertEqual(run_probe(SIZES, emit=rows.append), 0)
        self.assertEqual(len(rows), 6)
        for n, row in zip(SIZES, rows):
            self.assertEqual(row["event"], "planned")
            self.assertEqual(row["prompt_bytes"], n)
            self.assertEqual(row["prompt_sha256"], hashlib.sha256(make_prompt(n)[0].encode()).hexdigest())

    def test_live_exact_parameters_and_fresh_conversations(self):
        client = Mock()
        client.send.side_effect = [response(str(n), make_prompt(n)[1]) for n in SIZES]
        rows = []
        self.assertEqual(run_probe(SIZES, client=client, emit=rows.append), 0)
        self.assertEqual(client.send.call_count, 6)
        self.assertEqual(len(rows), 12)
        for n, call in zip(SIZES, client.send.call_args_list):
            self.assertEqual(call.args, (make_prompt(n)[0],))
            self.assertEqual(call.kwargs, dict(model="gpt-6", reasoning_effort="high",
                conversation=None, temporary=False, verify_final_text=True))
        self.assertTrue(all(r["status"] == "passed" for r in rows if r["event"] == "result"))

    def test_ambiguous_stream_failure_stops_without_retry_or_leak(self):
        client = Mock()
        exc = RuntimeError("PRIVATE EXCEPTION")
        exc.request_stage = "conversation_stream"
        exc.status_code = 200
        exc.reason = "PRIVATE REASON"
        exc.body_preview = "PRIVATE BODY"
        client.send.side_effect = exc
        rows = []
        self.assertEqual(run_probe(SIZES, client=client, emit=rows.append), 1)
        self.assertEqual(client.send.call_count, 1)
        self.assertEqual(rows[-1]["stage"], "conversation_stream")
        self.assertEqual(rows[-1]["http_status"], 200)
        self.assertEqual(rows[-1]["submission_state"], "unknown_no_replay")
        self.assertTrue(rows[-1]["body_preview_present"])
        self.assertNotIn("PRIVATE", repr(rows))

    def test_canonical_failure_distinguished(self):
        client = Mock()
        exc = RuntimeError()
        exc.request_stage = "canonical_final_text"
        exc.reason = "read_failed"
        client.send.side_effect = exc
        row = probe_one(client, 1024, set())
        self.assertEqual(row["status"], "transport_failed")
        self.assertEqual(row["stage"], "canonical_final_text")
        self.assertEqual(row["reason"], "read_failed")

    def test_missing_or_reused_identity_and_response_mismatch_stop(self):
        for cid in (None, "", " "):
            client = Mock()
            client.send.return_value = response(cid, make_prompt(1024)[1])
            self.assertEqual(probe_one(client, 1024, set())["status"], "identity_failed")
        client = Mock()
        client.send.side_effect = [response("PRIVATE_ID", make_prompt(n)[1]) for n in SIZES]
        rows = []
        self.assertEqual(run_probe(SIZES, client=client, emit=rows.append), 1)
        self.assertEqual(client.send.call_count, 2)
        self.assertEqual(rows[-1]["status"], "identity_failed")
        self.assertNotIn("PRIVATE_ID", repr(rows))
        client = Mock()
        client.send.return_value = response("fresh", "PRIVATE RESPONSE")
        rows = []
        self.assertEqual(run_probe(SIZES, client=client, emit=rows.append), 1)
        self.assertEqual(client.send.call_count, 1)
        self.assertEqual(rows[-1]["status"], "response_mismatch")
        self.assertNotIn("PRIVATE RESPONSE", repr(rows))


if __name__ == "__main__":
    unittest.main()
