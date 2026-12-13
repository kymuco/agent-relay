"""AR4d.5a: composed transport fault acceptance, no external services.

Use actual AgentRelay.serve, profile lease, SQLite stores and ControlState.
Only the Telegram provider, model output, link clock and selected write
failures are simulated. A clean lease release models a process boundary,
not an OS power cut. No actual GitHub mission execution is claimed.
"""
from dataclasses import replace
import sqlite3
import time
import threading
import traceback
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from agent_control import ControlState
from agent_relay import Cursor
from gateway_cognition import GatewayCognition
import test_gateway_route_fence as fixture


class TransportFaultAcceptanceTests(TestCase):
    def setUp(self):
        self.f = fixture.RouteFenceTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.cfg = replace(self.f.cfg, catchup_mode="off",
            natural_work_enabled=False, action_mode="observe",
            action_observe_read_only_ack=True, mission_allowed_user_ids=frozenset({10}),
            min_interval_seconds=0, telegram_durable_inbox_enabled=True,
            telegram_durable_outbox_enabled=True,
            telegram_independent_polling_enabled=True,
            telegram_control_max_silence_seconds=60)
        self.clock = 1000.0
        self.date = int(time.time())
        self.app = self.start()

    def start(self):
        self.f.api.call.side_effect = None
        self.f.api.call.return_value = {"id":5, "username":"RagnaBot"}
        app = self.f.start(self.cfg,self.f.factory())
        app._gateway_cognition = object.__new__(GatewayCognition)
        app._telegram_control_link.clock = lambda: self.clock
        self.f.api.reset_mock()
        return app

    def update(self,uid,text=None):
        return {"update_id":uid,"message":{"message_id":uid,"date":self.date,
            "chat":{"id":-123,"type":"supergroup"},
            "from":{"id":10,"is_bot":False},
            "text":text if text is not None else "@RagnaBot inspect "+str(uid)}}

    def ack(self,uid,text):
        return {"message_id":uid+10000,"chat":{"id":-123,"type":"supergroup"},
                "from":{"id":5,"is_bot":True},"text":text}

    def state(self,uid):
        row=self.app.telegram_outbox.get(uid,owner=10)
        return row["state"] if row else None

    def queue_answer(self,uid=100):
        with patch.object(GatewayCognition,"main_text",return_value="Saved answer") as model:
            self.assertTrue(self.app._capture_durable_telegram(self.update(uid)))
            self.assertTrue(self.app._drain_durable_telegram())
            model.assert_called_once()
        self.assertEqual(self.state(uid),"queued")

    def restart(self):
        self.assertTrue(self.app.shutdown())
        self.app=self.start()

    def test_live_loop_short_outage_long_outage_and_explicit_recovery(self):
        pages=0
        offsets=[]
        attempts=[]
        snapshots={}
        timeouts=[]
        ticks=[]
        fences=[]
        fence_sites=[]
        provider_read_errors=[]
        original_tick=self.app._observe_work_events
        original_fence=self.app._fence_durable_inbox_failure

        def error_identity(exc):
            # Fixed exception type and SQLite code, no prompt or credential.
            return (type(exc).__name__,getattr(exc,"sqlite_errorname",None))

        def fence(exc):
            fences.append((error_identity(exc),threading.current_thread().name))
            # Retain only source basenames, function names and line numbers;
            # never exception messages, locals, prompts or filesystem roots.
            fence_sites.append([(Path(frame.filename).name,frame.name,frame.lineno)
                for frame in traceback.extract_tb(exc.__traceback__)[-12:]])
            return original_fence(exc)

        def diagnostic():
            link=self.app._telegram_control_link
            return dict(offsets=offsets,snapshots=snapshots,timeouts=timeouts,
                ticks=ticks[-12:],attempt_ids=[uid for uid,_ in attempts],
                fences=fences,fence_sites=fence_sites,
                provider_read_errors=provider_read_errors,
                cursor=self.app.cursor.offset,paused=self.app.control.paused,
                generation=self.app.control.generation(),
                link_last_observed=link.last_observed,
                recovery_required=link.recovery_required)

        def tick():
            ticks.append((self.clock,self.app.control.generation()))
            return original_tick()

        def wait_state(uid, expected):
            # This is a fixture-only observation barrier, not a Telegram
            # failure or a retry of an AgentRelay operation. Do not consume
            # the scripted provider step when a local read is temporarily busy.
            deadline=time.monotonic()+8
            state=None
            while time.monotonic()<deadline:
                try:
                    state=self.state(uid)
                except Exception as exc:
                    provider_read_errors.append((uid,error_identity(exc)))
                    if not (isinstance(exc,sqlite3.OperationalError)
                            and getattr(exc,"sqlite_errorcode",None)==sqlite3.SQLITE_BUSY):
                        timeouts.append(("fixture read failed",uid,error_identity(exc)))
                        raise KeyboardInterrupt() from None
                else:
                    if state==expected:
                        return
                time.sleep(.02)
            # No additional database read after the observation deadline.
            timeouts.append((uid,expected,state))
            raise KeyboardInterrupt()

        def provider(method,*args,**kwargs):
            nonlocal pages
            if method=="getWebhookInfo":
                return {"url":""}
            if method=="sendMessage":
                payload=args[0]
                uid=payload["reply_parameters"]["message_id"]
                text=payload["text"]
                if uid in (100,101,104):
                    attempts.append((uid,text))
                    if uid==100:
                        # Provider accepted or did not accept: deliberately unknown.
                        raise TimeoutError("lost acknowledgement")
                return self.ack(uid,text)
            if method!="getUpdates":
                timeouts.append(("unexpected method",method))
                raise KeyboardInterrupt()
            offsets.append(args[0]["offset"])
            pages+=1
            if pages==1:
                return []  # startup barrier
            if pages==2:
                return [self.update(100)]
            if pages==3:
                wait_state(100,"unknown")
                self.clock+=10
                raise TimeoutError("short outage")
            if pages==4:
                snapshots["short"]=(self.app.control.paused,self.app.control.generation())
                return [self.update(101)]
            if pages==5:
                wait_state(101,"delivered")
                self.clock+=60
                return [self.update(102,"/resume@RagnaBot")]
            if pages==6:
                snapshots["expired"]=(self.app.control.paused,self.app.control.generation())
                return []
            if pages==7:
                snapshots["reconnected"]=(self.app.control.paused,self.app.control.generation())
                return [self.update(103,"/resume@RagnaBot")]
            if pages==8:
                snapshots["resumed"]=(self.app.control.paused,self.app.control.generation())
                return [self.update(104)]
            wait_state(104,"delivered")
            raise KeyboardInterrupt()

        self.f.api.call.side_effect=provider
        with patch.object(GatewayCognition,"main_text",return_value="Saved answer") as model, \
             patch.object(self.app,"_observe_work_events",side_effect=tick), \
             patch.object(self.app,"_fence_durable_inbox_failure",side_effect=fence):
            self.app.serve()
            self.assertEqual(model.call_count,3,diagnostic())
        self.assertEqual(timeouts,[],diagnostic())
        self.assertEqual(offsets,[0,0,101,101,102,103,103,104,105],diagnostic())
        self.assertEqual(snapshots,{"short":(False,0),"expired":(True,1),
                                    "reconnected":(True,1),"resumed":(False,2)})
        self.assertTrue(any(clock==1010 and gen==0 for clock,gen in ticks))
        self.assertEqual(attempts,[(100,"Saved answer"),(101,"Saved answer"),
                                   (104,"Saved answer")])
        self.assertEqual(self.state(100),"unknown")
        self.assertEqual(self.app.telegram_outbox.get(100,owner=10)["text"],"Saved answer")
        self.assertEqual(self.state(101),"delivered")
        self.assertEqual(self.state(104),"delivered")
        self.assertEqual(Cursor(self.app.config.state_file).offset,105)
        saved=ControlState(self.app.config.control_file)
        self.assertFalse(saved.paused)
        self.assertEqual(saved.generation(),2)
        self.assertFalse(saved.permits(0))

    def test_fixture_busy_does_not_consume_scripted_provider_step(self):
        # Force a transient failure of the fixture's observer at each
        # barrier, not a failure of the real Host's storage operation.
        original=self.state
        pending={100,101,104}
        def observe(uid):
            if uid in pending:
                pending.remove(uid)
                exc=sqlite3.OperationalError("fixture observer contention")
                exc.sqlite_errorcode=sqlite3.SQLITE_BUSY
                exc.sqlite_errorname="SQLITE_BUSY"
                raise exc
            return original(uid)
        with patch.object(self,"state",side_effect=observe):
            self.test_live_loop_short_outage_long_outage_and_explicit_recovery()
        self.assertEqual(pending,set())

    def test_recovery_drains_without_long_poll_and_keeps_pause(self):
        calls=[]
        states=[]
        def provider(method,*args,**kwargs):
            if method=="getWebhookInfo":
                return {"url":""}
            if method=="sendMessage":
                return self.ack(args[0]["reply_parameters"]["message_id"],args[0]["text"])
            if method!="getUpdates":
                raise AssertionError("unexpected provider method")
            calls.append((args[0]["offset"],args[0]["timeout"],kwargs["timeout"]))
            states.append((self.app.control.paused,self.app.control.generation()))
            n=len(calls)
            if n==1:
                return []
            if n==2:
                self.clock+=60
                return [self.update(100,"/resume@RagnaBot")]
            if n==3:
                return [self.update(101,"/resume@RagnaBot")]
            if n==4:
                return []
            if n==5:
                return [self.update(102,"/resume@RagnaBot")]
            raise KeyboardInterrupt()

        self.f.api.call.side_effect=provider
        with patch.object(GatewayCognition,"main_text") as model:
            self.app.serve()
            model.assert_not_called()
        self.assertEqual([x[:2] for x in calls],
                         [(0,0),(0,30),(101,0),(102,0),(102,30),(103,30)])
        self.assertEqual([x[2] for x in calls],[15,45,15,15,45,45])
        self.assertEqual(states,[(False,0),(False,0),(True,1),
                                 (True,1),(True,1),(False,2)])
        self.assertEqual(Cursor(self.app.config.state_file).offset,103)
        self.assertFalse(self.app.control.paused)
        self.assertEqual(self.app.control.generation(),2)

    def test_receipt_commit_then_cursor_failure_and_restart(self):
        item=self.update(100)
        with patch.object(self.app.cursor,"advance",side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                self.app._capture_durable_telegram(item)
        self.assertEqual(Cursor(self.app.config.state_file).offset,0)
        self.assertEqual(self.app.telegram_inbox.get(100,owner=10)["state"],"received")
        self.assertTrue(self.app.control.paused)
        self.restart()
        self.f.api.call.side_effect=[[item],[]]
        self.assertEqual(self.app._drain_startup_backlog(self.date),[])
        self.assertEqual(Cursor(self.app.config.state_file).offset,101)
        self.assertEqual(self.app.telegram_inbox.get(100,owner=10)["state"],"received")
        self.assertTrue(self.app.control.paused)
        with patch.object(GatewayCognition,"main_text") as model:
            self.assertFalse(self.app._drain_durable_telegram())
            self.assertFalse(self.app._drain_durable_outbox())
            model.assert_not_called()
        self.assertIsNone(self.app.telegram_outbox.get(100,owner=10))

    def test_enqueued_reply_survives_interrupted_inbox_finish(self):
        self.app._capture_durable_telegram(self.update(100))
        with patch.object(GatewayCognition,"main_text",return_value="Saved answer") as model, \
             patch.object(self.app.telegram_inbox,"finish",side_effect=KeyboardInterrupt()):
            with self.assertRaises(KeyboardInterrupt):
                self.app._drain_durable_telegram()
            model.assert_called_once()
        self.assertEqual(self.state(100),"queued")
        self.assertEqual(self.app.telegram_inbox.get(100,owner=10)["state"],"claimed")
        self.restart()
        self.assertEqual(self.app.telegram_inbox.get(100,owner=10)["state"],"unknown")
        self.assertTrue(self.app._record_control_page([],self.clock))
        self.f.api.call.return_value=self.ack(100,"Saved answer")
        with patch.object(GatewayCognition,"main_text") as model:
            self.assertTrue(self.app._drain_durable_outbox())
            self.assertFalse(self.app._drain_durable_telegram())
            self.assertFalse(self.app._drain_durable_outbox())
            model.assert_not_called()
        self.f.api.call.assert_called_once()
        self.assertEqual(self.state(100),"delivered")

    def test_provider_ack_then_delivery_record_failure_never_replays(self):
        self.queue_answer()
        self.f.api.call.return_value=self.ack(100,"Saved answer")
        with patch.object(self.app.telegram_outbox,"finish",side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                self.app._drain_durable_outbox()
        self.f.api.call.assert_called_once()
        self.assertTrue(self.app.control.paused)
        self.assertTrue(self.app._shutdown.is_set())
        self.assertEqual(self.state(100),"claimed")
        self.restart()
        self.assertEqual(self.state(100),"unknown")
        self.assertEqual(self.app.telegram_outbox.get(100,owner=10)["text"],"Saved answer")
        self.assertTrue(self.app._record_control_page([],self.clock))
        with patch.object(GatewayCognition,"main_text") as model:
            self.assertFalse(self.app._drain_durable_outbox())
            self.assertFalse(self.app._drain_durable_telegram())
            model.assert_not_called()
        self.f.api.call.assert_not_called()
