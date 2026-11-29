"""NA-07.6.3.3.1: renewal of a quiescent expired mission without replay."""
import json
import unittest
from contextlib import closing
from dataclasses import replace
from unittest.mock import Mock

import test_mission_second_task as fixture
from agent_control import ControlState
from agent_relay import AgentRelay
from mission_state import MissionStore, MissionRejected, parse_request


class RenewalTests(unittest.TestCase):
    def setUp(self):
        self.f = fixture.SecondTaskTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.store,self.policy,self.mid=self.f.store,self.f.policy,self.f.mid
        self.before=self.store.latest(self.policy)

    def expire(self):
        self.f.now=self.store.latest(self.policy)["expires_at"]+36000
        self.assertEqual(self.store.latest(self.policy)["status"],"expired")

    def renew(self,minutes=1440,owner=10,message=3,policy=None):
        return self.store.renew(self.mid,minutes,owner_user_id=owner,
            message_id=message,policy=policy or self.policy)

    def test_preserve_grant_preview_history_and_budget(self):
        self.expire()
        with closing(self.f.journal._connect()) as db:
            original=db.execute("SELECT grant_body FROM missions WHERE mission_id=?",(self.mid,)).fetchone()[0]
            old_preview=db.execute("SELECT result_body FROM mission_continuation_preview WHERE mission_id=?",(self.mid,)).fetchone()[0]
        m=self.renew()
        self.assertIsNotNone(m)
        self.assertEqual(m["status"],"active")
        self.assertEqual(m["expires_at"],self.f.now+86400)
        self.assertEqual(m["original_expires_at"],self.before["expires_at"])
        for key in ("goal","criteria","integration","work_result","review","used_decisions","used_tasks","used_worker_turns"):
            self.assertEqual(m[key],self.before[key],key)
        p=m["continuation_preview"]["result"]
        previous=self.before["continuation_preview"]["result"]
        self.assertNotEqual(p["proposal_sha256"],previous["proposal_sha256"])
        for key in ("base_sha","event_id","decision","remote_checked_at"):
            self.assertEqual(p[key],previous[key],key)
        with closing(self.f.journal._connect()) as db:
            self.assertEqual(db.execute("SELECT grant_body FROM missions WHERE mission_id=?",(self.mid,)).fetchone()[0],original)
            self.assertEqual(db.execute("SELECT result_body FROM mission_continuation_preview WHERE mission_id=?",(self.mid,)).fetchone()[0],old_preview)
        self.assertIsNone(self.store.reserve_second_task(self.policy,fixture.FACTS))
        self.assertIsNone(self.store.claim_continuation_preview(self.policy))
        self.assertIsNone(self.store.claim_review(self.policy))
        self.assertIsNone(self.store.claim_cognition(self.policy))
        self.assertIsNone(self.store.reserve_dispatch(self.policy,fixture.FACTS))

    def test_restart_and_explicit_second_task(self):
        self.expire()
        self.renew()
        r=MissionStore(self.f.journal,clock=lambda:self.f.now)
        self.assertEqual(r.latest(self.policy)["status"],"active")
        self.assertTrue(r.arm_second_task(self.mid,owner_user_id=10,message_id=4,policy=self.policy))
        m=r.reserve_second_task(self.policy,fixture.FACTS)
        self.assertEqual((m["used_tasks"],m["used_worker_turns"]),(2,2))
        self.assertEqual(m["second_task"]["base_sha"],fixture.HEAD)
        self.assertEqual(m["original_expires_at"],self.before["expires_at"])

    def test_multiple_renewals_no_message_replay(self):
        self.expire()
        first=self.renew(minutes=30)
        self.expire()
        self.assertIsNone(self.renew(message=3))
        second=self.renew(message=4)
        self.assertEqual(second["renewal"]["previous_expires_at"],first["expires_at"])
        self.assertEqual(second["original_expires_at"],self.before["expires_at"])
        self.assertEqual(second["used_decisions"],self.before["used_decisions"])

    def test_wrong_owner_chat_generation_repo_disabled(self):
        self.expire()
        self.assertIsNone(self.renew(owner=11))
        for p in (replace(self.policy,chat_id=-456),replace(self.policy,generation=1),
                  replace(self.policy,projects={"demo":"owner/elsewhere"}),
                  replace(self.policy,execution_enabled=False)):
            self.assertIsNone(self.renew(policy=p))
        self.assertEqual(self.store.latest(self.policy)["status"],"expired")

    def test_live_mission_and_invalid_minutes(self):
        self.assertIsNone(self.renew())
        for minutes in (0,1441,-1,True):
            with self.assertRaises(MissionRejected):
                self.renew(minutes=minutes)

    def test_expired_revocation_blocks_renewal(self):
        self.expire()
        self.assertTrue(self.store.revoke(self.mid,owner_user_id=10,policy=self.policy))
        self.assertIsNone(self.renew())
        self.assertEqual(self.store.latest(self.policy)["status"],"revoked")

    def test_second_task_ready_never_automatically_resumed(self):
        self.assertTrue(self.f.arm())
        self.expire()
        self.assertIsNone(self.renew(message=4))
        self.assertIsNone(self.store.reserve_second_task(self.policy,fixture.FACTS))

    def test_newer_mission_prevents_resurrection(self):
        self.expire()
        other=self.store.create(parse_request("demo 60 10 5 15 | New | tests pass"),
            owner_user_id=10,message_id=8,policy=self.policy)
        self.assertIsNone(self.renew())
        self.assertEqual(self.store.latest(self.policy)["mission_id"],other["mission_id"])

    def test_source_replay_across_commands(self):
        self.expire()
        self.assertIsNone(self.renew(message=1))
        self.assertIsNone(self.renew(message=2))
        self.renew()
        self.assertFalse(self.store.arm_second_task(self.mid,owner_user_id=10,message_id=3,policy=self.policy))

    def test_clock_rollback_after_renewal_invalidates(self):
        self.expire()
        self.renew()
        self.f.now-=1
        self.assertEqual(self.store.latest(self.policy)["status"],"invalidated")

    def test_host_command_no_calls(self):
        self.expire()
        h=Mock()
        h.bot_id=5
        h.bot_username="RagnaBot"
        h.config.chat_id=-123
        h.config.allowed_user_ids=frozenset({10,11})
        h.config.mission_allowed_user_ids=frozenset({10,11})
        h.config.peers=frozenset()
        h.config.peer_bot_ids=frozenset()
        h.config.mission_execution_enabled=True
        h.control=ControlState(str(self.f.root/"control.json"))
        h.missions=self.store
        h._mission_policy.return_value=self.policy
        msg={"chat":{"id":-123,"type":"supergroup"},"message_id":3,
             "from":{"id":10,"is_bot":False},"text":"/mission@RagnaBot renew "+self.mid+" 1440"}
        self.assertTrue(AgentRelay._handle_mission_command(h,msg))
        self.assertEqual(self.store.latest(self.policy)["status"],"active")
        h._background.run.assert_not_called()
        h.work.start.assert_not_called()
        h.mission_cognition.turn.assert_not_called()
