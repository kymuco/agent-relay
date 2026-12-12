"""AR4d.4b: bounded control-link silence, no automatic resumption.

Real Host and persistent ControlState; injected monotonic clock and
controlled provider only. Checkpoints are not a hard real-time watchdog.
"""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

from agent_control import ControlState
from agent_relay import Cursor
import test_gateway_route_fence as fixture


class ControlLinkPolicyTests(TestCase):
    def setUp(self):
        self.f = fixture.RouteFenceTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.cfg = replace(self.f.cfg, catchup_mode="off",
            natural_work_enabled=False, action_mode="observe",
            action_observe_read_only_ack=True,
            mission_allowed_user_ids=frozenset({10}),
            min_interval_seconds=0, telegram_durable_inbox_enabled=True,
            telegram_durable_outbox_enabled=True,
            telegram_independent_polling_enabled=True,
            telegram_control_max_silence_seconds=60)
        self.app = self.f.start(self.cfg,self.f.factory())
        self.now = 1000.0
        self.app._telegram_control_link.clock = lambda: self.now

    def control(self,uid,command):
        return {"update_id":uid,"message":{"message_id":uid,"date":20000,
            "chat":{"id":-123,"type":"supergroup"},
            "from":{"id":10,"is_bot":False},"text":command+"@RagnaBot"}}

    def observe(self,page=(),at=None):
        return self.app._record_control_page(list(page),self.now if at is None else at)

    def test_short_silence_keeps_generation_and_expiry_durably_pauses(self):
        self.assertTrue(self.observe())
        gen = self.app.control.generation()
        self.now += 59
        self.assertTrue(self.app._check_control_link())
        self.assertEqual(self.app.control.generation(),gen)
        self.now += 1
        self.assertFalse(self.app._check_control_link())
        saved = ControlState(self.app.config.control_file)
        self.assertTrue(saved.paused)
        self.assertGreater(saved.generation(),gen)
        self.assertFalse(self.app._run_permitted(gen))
        self.assertFalse(self.app._shutdown.is_set())
        self.assertFalse(self.app._check_control_link())
        self.assertEqual(saved.generation(),self.app.control.generation())

    def test_recovery_requires_empty_page_and_new_owner_resume(self):
        self.observe()
        self.now += 60
        self.assertFalse(self.app._check_control_link())
        self.app.process_update(self.control(100,"/resume"))
        self.assertTrue(self.app.control.paused)
        self.assertEqual(Cursor(self.app.config.state_file).offset,101)
        self.assertFalse(self.observe([self.control(100,"/resume")]))
        self.assertTrue(self.app.control.paused)
        self.assertTrue(self.observe())
        self.assertTrue(self.app.control.paused)
        self.app.process_update(self.control(101,"/resume"))
        self.assertFalse(self.app.control.paused)
        self.assertTrue(self.app._check_control_link())

    def test_late_page_cannot_hide_expired_link(self):
        self.observe()
        self.now += 61
        self.assertTrue(self.observe())
        self.assertTrue(self.app.control.paused)
        self.assertTrue(self.app._check_control_link())

    def test_old_buffered_page_is_not_fresh_evidence(self):
        self.observe()
        self.now += 61
        self.assertFalse(self.observe(at=1000))
        self.assertTrue(self.app.control.paused)
        self.assertFalse(self.app._check_control_link())

    def test_clock_rollback_fails_closed(self):
        self.observe()
        self.now -= 1
        self.assertFalse(self.app._check_control_link())
        self.assertTrue(self.app.control.paused)

    def test_startup_historical_resume_cannot_clear_pause(self):
        self.app.control.stop()
        self.f.api.call.side_effect = [[self.control(100,"/resume")], []]
        self.app._drain_startup_backlog(20001)
        self.assertTrue(self.app.control.paused)
        self.assertTrue(self.app._check_control_link())
        self.assertEqual(self.app.cursor.offset,101)

    def test_failed_durable_pause_fences_host(self):
        self.observe()
        self.now += 60
        with patch.object(self.app.control,"stop",side_effect=OSError("disk")):
            self.assertFalse(self.app._check_control_link())
        self.assertTrue(self.app._shutdown.is_set())
        self.assertFalse(self.app._run_permitted(0))

    def test_policy_requires_explicit_supported_bounds_and_transport(self):
        self.assertTrue(self.app.shutdown())
        for changes in (dict(telegram_control_max_silence_seconds=59),
                        dict(telegram_control_max_silence_seconds=601),
                        dict(telegram_control_max_silence_seconds=True),
                        dict(telegram_independent_polling_enabled=False)):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError,"[Cc]ontrol link"):
                self.f.start(replace(self.cfg,**changes),self.f.factory())
