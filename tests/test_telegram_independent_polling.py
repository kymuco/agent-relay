"""AR4d.4a: actual Host, controlled long polling and scheduler faults.

No real provider, GitHub, or autonomous operation. Barriers establish
ordering rather than relying on simulated wall-clock speedups.
"""
from dataclasses import replace
from threading import Event, current_thread
import time
from unittest import TestCase
from unittest.mock import patch

from agent_relay import AgentRelay, Cursor
import test_gateway_route_fence as fixture


class IndependentPollingTests(TestCase):
    def setUp(self):
        self.f=fixture.RouteFenceTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.cfg=replace(self.f.cfg, catchup_mode="off",
            natural_work_enabled=False, action_mode="observe",
            action_observe_read_only_ack=True, mission_allowed_user_ids=frozenset({10}),
            min_interval_seconds=0, telegram_durable_inbox_enabled=True,
            telegram_durable_outbox_enabled=True, telegram_independent_polling_enabled=True)
        self.app=self.f.start(self.cfg,self.f.factory())
        self.now=int(time.time())

    def stop(self,uid=100):
        return {"update_id":uid,"message":{"message_id":7,"date":self.now,
            "chat":{"id":-123,"type":"supergroup"},
            "from":{"id":10,"is_bot":False},"text":"/stop@RagnaBot"}}

    def install_poll(self, live):
        calls=[]
        def api(method,*args,**kwargs):
            if method=="getWebhookInfo":
                return {"url":""}
            if method=="getUpdates":
                calls.append(args[0]["offset"])
                if len(calls)==1:
                    return []
                return live(args[0],len(calls)-1)
            if method=="sendMessage":
                return {"message_id":8}
            self.fail("Unexpected provider method")
        self.f.api.call.side_effect=api
        return calls

    def test_scheduler_advances_while_long_poll_is_blocked(self):
        entered, advanced = Event(), Event()
        observed=[]
        def live(params,count):
            if count==1:
                entered.set()
                observed.append(advanced.wait(5))
                return [self.stop()]
            raise KeyboardInterrupt()
        calls=self.install_poll(live)
        def tick():
            if entered.is_set():
                advanced.set()
        with patch.object(self.app,"_observe_work_events",side_effect=tick):
            self.app.serve()
        self.assertEqual(observed,[True])
        self.assertTrue(self.app.control.paused)
        self.assertEqual(calls[:3],[0,0,101])

    def test_poll_failure_does_not_block_scheduler_or_consume_cursor(self):
        failed, advanced=Event(),Event()
        observed=[]
        def live(params,count):
            if count==1:
                failed.set()
                raise TimeoutError("private fixture")
            if count==2:
                observed.append(advanced.is_set())
                return [self.stop()]
            raise KeyboardInterrupt()
        calls=self.install_poll(live)
        def tick():
            if failed.is_set():
                advanced.set()
        with patch.object(self.app,"_observe_work_events",side_effect=tick), \
             self.assertLogs("agentrelay",level="WARNING") as logs:
            self.app.serve()
        self.assertEqual(observed,[True])
        self.assertEqual(calls[:4],[0,0,0,101])
        self.assertTrue(self.app.control.paused)
        output=" ".join(logs.output)
        self.assertIn("phase=telegram_poll",output)
        self.assertNotIn("private fixture",output)

    def test_unexpected_scheduler_error_pauses_admission_but_control_survives(self):
        failed=Event()
        def tick():
            failed.set()
            raise ValueError("private fixture")
        def live(params,count):
            if count==1:
                if not failed.wait(5):
                    raise KeyboardInterrupt()
                return [self.stop()]
            raise KeyboardInterrupt()
        self.install_poll(live)
        with patch.object(self.app,"_observe_work_events",side_effect=tick), \
             self.assertLogs("agentrelay",level="WARNING") as logs:
            self.app.serve()
        self.assertTrue(self.app.control.paused)
        self.assertEqual(Cursor(self.app.config.state_file).offset,101)
        output=" ".join(logs.output)
        self.assertIn("phase=scheduler",output)
        self.assertNotIn("private fixture",output)

    def test_poller_never_requests_next_page_before_cursor_commit(self):
        committed=Event()
        advance=self.app.cursor.advance
        observed=[]
        def live(params,count):
            if count==1:
                return [self.stop()]
            observed.append((committed.is_set(),params["offset"]))
            raise KeyboardInterrupt()
        self.install_poll(live)
        def checked(offset):
            self.assertTrue(self.app.control.paused)
            self.assertIs(current_thread(),owner_thread)
            advance(offset)
            committed.set()
        owner_thread=current_thread()
        with patch.object(self.app.cursor,"advance",side_effect=checked):
            self.app.serve()
        self.assertEqual(observed,[(True,101)])

    def test_requires_protected_durable_transport(self):
        self.assertTrue(self.app.shutdown())
        with self.assertRaisesRegex(ValueError,"[Pp]olling"):
            self.f.start(replace(self.cfg,telegram_durable_outbox_enabled=False),
                         self.f.factory())
