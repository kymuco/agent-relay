"""C0.2 offline coverage; never calls the real adapter or network."""
import hashlib
import json
from pathlib import Path
import re
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from cwa_attachment_probe import (ATTACHMENT_SIZES, LABELS, PROMPT, FILENAME,
    make_attachment, validate_attachment_sizes, attachment_plan, check_markers, run_attachment_probe)
from cwa_size_probe import main


def reply(cid, obj):
    return SimpleNamespace(conversation=SimpleNamespace(conversation_id=cid),
                           text=json.dumps(obj))


def extract(path):
    return {key.decode(): value.decode() for key, value in
            re.findall(rb"^MARKER_([A-E])=([0-9a-f]{32})$", path.read_bytes(), re.M)}


class AttachmentProbeTests(unittest.TestCase):
    def test_exact_bytes_and_distributed_unique_markers(self):
        for n in ATTACHMENT_SIZES:
            data, expected = make_attachment(n)
            self.assertEqual(len(data), n)
            self.assertEqual(len(set(expected.values())), 5)
            for key, offset in zip(LABELS, (0, n//4, n//2, 3*n//4, n-42)):
                marker = f"MARKER_{key}={expected[key]}\n".encode()
                self.assertEqual(data.index(marker), offset)
                self.assertEqual(data.count(marker), 1)
                self.assertNotIn(expected[key], PROMPT)
        self.assertNotEqual(make_attachment(1024)[1], make_attachment(1024)[1])

    def test_size_validation(self):
        for bad in ([], [1023], [1048577], [True], [1024,1024], list(range(1024,1031))):
            with self.assertRaises(ValueError):
                validate_attachment_sizes(bad)

    def test_dry_run_metadata_and_cli(self):
        rows=[]
        self.assertEqual(run_attachment_probe([1024], emit=rows.append), 0)
        self.assertEqual(rows[0]["event"], "planned")
        self.assertEqual(rows[0]["attachment_bytes"], 1024)
        self.assertEqual(rows[0]["prompt_bytes"], len(PROMPT.encode()))
        self.assertEqual(rows[0]["transport"], "attachment")
        with patch("builtins.print") as out:
            self.assertEqual(main(["--attachment", "--sizes", "1048576"]), 0)
            self.assertEqual(json.loads(out.call_args.args[0])["attachment_bytes"], 1048576)

    def test_attachment_read_and_cleanup(self):
        client=Mock()
        paths=[]
        expected_rows=[]
        def send(prompt, **kwargs):
            self.assertEqual(prompt, PROMPT)
            path, = kwargs.pop("media")
            self.assertIsInstance(path, Path)
            self.assertEqual(path.name, FILENAME)
            self.assertEqual(kwargs, dict(model="gpt-6", reasoning_effort="high",
                conversation=None, temporary=False, verify_final_text=True))
            paths.append(path)
            values=extract(path)
            self.assertEqual(set(values),set(LABELS))
            expected_rows.append((len(path.read_bytes()),hashlib.sha256(path.read_bytes()).hexdigest(),values))
            return reply(str(len(paths)),values)
        client.send.side_effect=send
        rows=[]
        self.assertEqual(run_attachment_probe([1024,65536], client=client, emit=rows.append),0)
        self.assertEqual(client.send.call_count,2)
        for i,(size,sha,values) in enumerate(expected_rows):
            result=rows[2*i+1]
            self.assertEqual(result["attachment_bytes"],size)
            self.assertEqual(result["attachment_sha256"],sha)
            self.assertEqual(result["markers_matched"],5)
            self.assertEqual(result["status"],"passed")
            for value in values.values():
                self.assertNotIn(value,repr(rows))
        self.assertTrue(all(not p.exists() for p in paths))

    def test_wrong_missing_duplicate_and_malformed_marker_response(self):
        _, expected=make_attachment(1024)
        bad={**expected,"C":None,"E":"wrong"}
        result=check_markers(json.dumps(bad),expected)
        self.assertEqual(result["status"],"marker_mismatch")
        self.assertEqual(result["markers_matched"],3)
        self.assertEqual(result["missing_or_wrong"],["C","E"])
        for text in ("not json", "[]", "{}", '{"A":"x","A":"y"}', "x"*8193):
            self.assertEqual(check_markers(text,expected)["status"],"response_format_failed")
        client=Mock(return_value=None)
        client.send.return_value=reply("fresh",bad)
        rows=[]
        self.assertEqual(run_attachment_probe([1024,65536],client=client,emit=rows.append),1)
        self.assertEqual(client.send.call_count,1)

    def test_known_complete_wrappers_and_presentation_whitespace(self):
        _, expected = make_attachment(1024)
        raw = json.dumps(expected, indent=2)
        for text, wrappers in (
            (raw, []),
            ("\x60\x60\x60json\n" + raw + "\n\x60\x60\x60", ["markdown_fence"]),
            ("<escape>" + raw + "</escape>", ["escape"]),
            ('<CodeBlock language="json" id="abc">' + raw + "</CodeBlock>", ["codeblock"]),
            ("\ufeff<escape>\x60\x60\x60json\n" + raw + "\n\x60\x60\x60</escape>",
             ["bom", "escape", "markdown_fence"]),
        ):
            with self.subTest(wrappers=wrappers):
                result = check_markers(text, expected)
                self.assertEqual(result["status"], "passed")
                self.assertEqual(result["markers_matched"], 5)
                self.assertEqual(result["wrappers"], wrappers)
                self.assertEqual(result["response_format"], "normalized_json" if wrappers else "strict_json")
                self.assertEqual(result["response_sha256"], hashlib.sha256(text.encode()).hexdigest())
                self.assertEqual(result["response_chars"], len(text))
                self.assertEqual(result["response_bytes"], len(text.encode()))
        decorated = raw.replace("\n  ", "\\\n&#x20; ").replace("\n}", "\\\n}")
        result = check_markers(decorated, expected)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["html_spaces_normalized"], 5)
        self.assertEqual(result["markdown_breaks_normalized"], 6)
        self.assertEqual(result["raw_format_reason"], "invalid_json")
        self.assertIsNone(result["format_reason"])

    def test_normalization_does_not_repair_data_or_ignore_prose(self):
        _, expected = make_attachment(1024)
        raw = json.dumps(expected)
        for text in ("Here is the JSON: " + raw, raw + "\nDone",
                     "<unknown>" + raw + "</unknown>", "<escape>" + raw,
                     "<escape>" * 4 + raw + "</escape>" * 4,
                     raw.replace('"A"', '"&#x41;"'), raw.replace('"A"', '"A" , "A"')):
            result = check_markers(text, expected)
            self.assertEqual(result["status"], "response_format_failed")
            self.assertIsNone(result["markers_matched"])
            self.assertIsNone(result["missing_or_wrong"])
        changed = dict(expected, A=expected["A"] + "&#x20;")
        result = check_markers("<escape>" + json.dumps(changed) + "</escape>", expected)
        self.assertEqual(result["status"], "marker_mismatch")
        self.assertEqual(result["markers_matched"], 4)
        self.assertEqual(result["html_spaces_normalized"], 0)
        self.assertEqual(result["missing_or_wrong"], ["A"])
        duplicate = '{"A":"x","A":"y"}'
        self.assertEqual(check_markers(duplicate, expected)["format_reason"], "duplicate_key")
        self.assertEqual(check_markers("<escape>" + duplicate + "</escape>", expected)["format_reason"], "duplicate_key")
        self.assertEqual(check_markers("{}", expected)["format_reason"], "unexpected_keys")
        self.assertEqual(check_markers("[]", expected)["format_reason"], "not_object")
        self.assertEqual(check_markers(" ", expected)["format_reason"], "empty_response")
        self.assertEqual(check_markers("x" * 8193, expected)["format_reason"], "response_too_large")
        self.assertEqual(check_markers("\ud800", expected)["format_reason"], "invalid_unicode")
        for value in expected.values():
            self.assertNotIn(value, repr(result))

    def test_wrapped_live_reply_passes_without_resend(self):
        client = Mock()
        def send(prompt, **kwargs):
            values = extract(kwargs["media"][0])
            return SimpleNamespace(conversation=SimpleNamespace(conversation_id="fresh"),
                                   text="<escape>" + json.dumps(values) + "</escape>")
        client.send.side_effect = send
        rows = []
        self.assertEqual(run_attachment_probe([1024], client=client, emit=rows.append), 0)
        self.assertEqual(client.send.call_count, 1)
        self.assertEqual(rows[-1]["response_format"], "normalized_json")
        self.assertEqual(rows[-1]["markers_matched"], 5)

    def test_ambiguous_transport_failure_and_cleanup(self):
        client=Mock()
        paths=[]
        def send(prompt, **kwargs):
            paths.extend(kwargs["media"])
            exc=RuntimeError("PRIVATE RESPONSE")
            exc.request_stage="conversation_stream"
            exc.status_code=200
            exc.body_preview="PRIVATE BODY"
            raise exc
        client.send.side_effect=send
        rows=[]
        self.assertEqual(run_attachment_probe([1024,65536],client=client,emit=rows.append),1)
        self.assertEqual(client.send.call_count,1)
        self.assertEqual(rows[-1]["status"],"transport_failed")
        self.assertEqual(rows[-1]["submission_state"],"unknown_no_replay")
        self.assertNotIn("PRIVATE",repr(rows))
        self.assertTrue(all(not p.exists() for p in paths))

    def test_reused_identity_stops(self):
        client=Mock()
        client.send.side_effect=lambda prompt,**kw: reply("PRIVATE_ID",extract(kw["media"][0]))
        rows=[]
        self.assertEqual(run_attachment_probe([1024,2048,4096],client=client,emit=rows.append),1)
        self.assertEqual(client.send.call_count,2)
        self.assertEqual(rows[-1]["status"],"identity_failed")
        self.assertNotIn("PRIVATE_ID",repr(rows))


if __name__=="__main__":
    unittest.main()
