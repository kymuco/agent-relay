"""Cross-lane slot persistence and actual Host routing without external I/O."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
import threading

from agent_control import ControlState
from agent_relay import AgentRelay
from collaboration_state import CollaborationStore
from collaboration_lane_attention import LANES, select


class LaneAttentionTests(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.store=self.open_store()

    def open_store(self):
        return CollaborationStore(self.root/"collab.db","ragna",["wolfie"],["example/repo"],
                                  threads=["example/repo#1"])

    def test_l01_fair_and_durable_across_restart(self):
        self.assertEqual([select(self.store,LANES) for _ in range(3)],list(LANES[:3]))
        reopened=self.open_store()
        self.assertEqual(select(reopened,LANES),"natural")
        self.assertEqual([select(reopened,LANES) for _ in range(12)],list(LANES)*3)

    def test_l02_disabled_lanes_and_invalid_input(self):
        self.assertIsNone(select(self.store,[]))
        self.assertEqual([select(self.store,["project","natural"]) for _ in range(4)],
                         ["project","natural"]*2)
        with self.assertRaises(ValueError):
            select(self.store,["unknown"])
        self.assertEqual(select(self.store,LANES),"shared")

    def host(self,enabled=True):
        h=object.__new__(AgentRelay)
        h.config=SimpleNamespace(cwa_decision_mode="legacy",collaboration_transport="github",collaboration_cognition_enabled=True,
            collaboration_cross_lane_attention=enabled,collaboration_shared_revision=False,
            collaboration_shared_work=False,collaboration_shared_integration=False,
            mission_execution_enabled=False,mission_allowed_user_ids={42},conversation_id="main",chat_id=1)
        h.control=ControlState(self.root/"control.json")
        h._shutdown=threading.Event()
        h.collaboration=self.store
        h._collaboration_thread=None
        h._collaboration_next_poll=0
        h._shared_join_policy=None
        h.dialogues=Mock()
        h.natural_dialogue=Mock()
        h.project_context=Mock()
        h.dynamic_negotiation=Mock()
        h.dynamic_negotiation.tick.return_value=True
        h.dynamic_native=None
        h.collaboration_client=Mock()
        h._collaboration_registry=None
        h._collaboration_cwa_client=Mock()
        h._natural_post_request=Mock()
        h._cwa_send=Mock()
        h.api=Mock()
        h._tick_colab_native_bridge=Mock()
        h._tick_shared_work=Mock()
        h._start_managed_thread=lambda t:t.run()
        return h

    def exercise(self,h,*,sync_failure=False,rounds=4):
        calls=[]
        def mark(lane,result=True):
            def f(*args,**kwargs):
                calls.append(lane)
                return result
            return f
        h.dynamic_negotiation.tick.side_effect=mark("dynamic")
        with patch("collaboration_github.sync_github",side_effect=OSError("offline") if sync_failure else None,
                   return_value=[]), patch("collaboration_shared.configure"),patch("collaboration_shared.admit"), \
             patch("collaboration_tasks.admit"), \
             patch("collaboration_dialogue_runtime.run_dialogue_once",side_effect=mark("shared")), \
             patch("collaboration_project.publish_once",side_effect=mark("project")), \
             patch("collaboration_natural_dialogue.publish_once",side_effect=mark("natural")):
            for _ in range(rounds):
                h._collaboration_next_poll=0
                h._tick_collaboration()
        return calls

    def test_l03_host_routes_one_lane_even_with_continuous_dynamic_progress(self):
        h=self.host()
        self.assertEqual(self.exercise(h,rounds=8),list(LANES)*2)
        self.assertEqual(h._tick_shared_work.call_count,4)

    def test_l04_legacy_order_unchanged_by_default(self):
        self.assertEqual(self.exercise(self.host(False),rounds=2),["shared","dynamic"]*2)

    def test_l05_failed_shared_transport_does_not_starve_other_lanes(self):
        self.assertEqual(self.exercise(self.host(),sync_failure=True),["dynamic","project","natural"])

    def test_l08_dynamic_decision_mode_forwarding(self):
        for mode in ("legacy", "temporary-instant"):
            with self.subTest(mode=mode):
                h = self.host(False)
                h.config.cwa_decision_mode = mode
                self.assertEqual(self.exercise(h, rounds=1),
                                 ["shared", "dynamic"])
                h.dynamic_negotiation.tick.assert_called_once()
                kwargs = h.dynamic_negotiation.tick.call_args.kwargs
                if mode == "legacy":
                    self.assertNotIn("temporary_decisions", kwargs)
                else:
                    self.assertIs(kwargs["temporary_decisions"], True)

    def test_l06_stop_prevents_selection_and_external_turns(self):
        h=self.host()
        h.control.stop()
        self.assertEqual(self.exercise(h),[])
        h.control.resume()
        self.assertEqual(self.exercise(h,rounds=1),["shared"])

    def test_l07_busy_native_slot_preserves_initiative_claim(self):
        h=self.host()
        h.config.mission_execution_enabled=True
        h.missions=Mock()
        h.missions.latest.return_value={"status":"active"}
        h._mission_policy=Mock()
        with patch("collaboration_initiative.observe_local_missions"), \
             patch("collaboration_initiative.claim_launch") as claim:
            AgentRelay._tick_colab_native_bridge(h,h.dialogues,h.control.generation())
            claim.assert_not_called()
