"""Transport fault injection at the real Host control/cursor boundary.

No Telegram, CWA, GitHub or other live calls. Only provider replies and a
failed disk operation are simulated. The existing no-replay semantics for
opaque model submissions are deliberately not changed.
"""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from agent_relay import AgentRelay, Cursor
from agent_control import ControlState
import test_agent_control as fixture


class TelegramReliabilityTests(unittest.TestCase):
    config = fixture.ControlTests.config
    msg = fixture.ControlTests.msg

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cfg = self.config(folder.name)
        self.api, self.cwa = Mock(), Mock()
        self.api.call.return_value = {"id": 5, "username": "MyBot"}
        with patch("builtins.print"):
            self.app = AgentRelay(self.cfg, self.api, self.cwa)
        self.stop = {"update_id": 12, "message": self.msg("/stop@MyBot", 7)}

    def test_failed_durable_stop_does_not_consume_update(self):
        with patch.object(self.app.control, "stop", side_effect=OSError("disk fault")):
            with self.assertRaises(OSError):
                self.app.process_update(self.stop)
        self.assertEqual(Cursor(self.cfg.state_file).offset, 0)
        self.assertTrue(self.app._shutdown.is_set())
        self.cwa.send.assert_not_called()

    def test_stop_ack_failure_does_not_undo_stop_or_replay(self):
        self.api.call.side_effect = TimeoutError("response uncertain")
        self.app.process_update(self.stop)
        self.assertTrue(ControlState(self.cfg.control_file).paused)
        self.assertEqual(Cursor(self.cfg.state_file).offset, 13)
        self.app.process_update(self.stop)
        sends = [c for c in self.api.call.call_args_list if c.args[0] == "sendMessage"]
        self.assertEqual(len(sends), 1)
        self.cwa.send.assert_not_called()

    def test_live_poll_persists_stop_before_cursor(self):
        self.api.call.side_effect = [{"url": ""}, [], [self.stop], KeyboardInterrupt()]
        observed = []
        advance = self.app.cursor.advance
        def record(offset):
            observed.append((offset, ControlState(self.cfg.control_file).paused))
            advance(offset)
        with patch.object(self.app.cursor, "advance", side_effect=record):
            # sendMessage should not consume the next getUpdates response.
            def call(method, *args, **kwargs):
                if method == "sendMessage":
                    return {"message_id": 8}
                if method == "getWebhookInfo":
                    return {"url": ""}
                return next_poll()
            replies = iter([[], [self.stop], KeyboardInterrupt()])
            def next_poll():
                value = next(replies)
                if isinstance(value, BaseException):
                    raise value
                return value
            self.api.call.side_effect = call
            self.app.serve()
        self.assertEqual(observed, [(13, True)])
        self.cwa.send.assert_not_called()

    def test_startup_stop_failure_preserves_cursor(self):
        self.api.call.side_effect = [[self.stop]]
        with patch.object(self.app.control, "stop", side_effect=OSError("disk fault")):
            with self.assertRaises(OSError):
                self.app._drain_startup_backlog(20060)
        self.assertEqual(Cursor(self.cfg.state_file).offset, 0)
        self.cwa.send.assert_not_called()

    def test_scheduler_and_poll_failures_have_distinct_safe_diagnostics(self):
        self.api.call.side_effect = [{"url": ""}, [], TimeoutError("private sentinel"), KeyboardInterrupt()]
        with patch.object(self.app, "_observe_work_events",
                          side_effect=[ValueError("private sentinel"), None, None]), \
             patch("agent_relay.time.sleep"), self.assertLogs("agentrelay", level="WARNING") as logs:
            self.app.serve()
        output = "\n".join(logs.output)
        self.assertIn("phase=scheduler", output)
        self.assertIn("phase=telegram_poll", output)
        self.assertNotIn("private sentinel", output)
        self.cwa.send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
