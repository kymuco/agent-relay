"""Offline activity state and crash boundaries."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from hashlib import sha256

from local_codex import WorkState


class FactoryActivityTests(TestCase):
    def setUp(self):
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path=str(Path(folder.name)/"work.json")
        self.work=WorkState(self.path)
        self.goal="Implement feature "+("a"*900)
        self.source=dict(bot_id=5,chat_id=-123,update_id=1,message_id=6,user_id=10,
                         generation=0,request_sha256=sha256(self.goal.encode()).hexdigest())
        self.wid=self.work.start("native",repository="owner/native",
            branch="agentrelay/bot-5/isolated",proposal_id="a"*64,
            task=self.goal,delegation="coordinated")
        self.assertTrue(self.work.bind_factory_activity(self.wid,self.goal,self.source))

    def test_exact_goal_and_private_scope_survive_restart(self):
        state=WorkState(self.path)
        self.assertEqual(state.feedback_snapshot(self.wid)["status"],"interrupted")
        item=state.factory_activity_snapshot(self.wid)
        self.assertEqual(item["objective"],self.goal)
        self.assertEqual(item["source"],self.source)
        self.assertNotIn(self.goal,json.dumps(state.feedback_snapshot(self.wid)))
        self.assertFalse(state.bind_factory_activity(self.wid,self.goal,self.source))
        self.assertIsNone(state.reserve_factory_turn(self.wid,"coordinator","b"*64,"chat"))
        item["objective"]="changed"
        self.assertEqual(state.factory_activity_snapshot(self.wid)["objective"],self.goal)

    def test_dispatch_boundaries_and_no_replay_after_restart(self):
        a=self.work.reserve_factory_turn(self.wid,"coordinator","b"*64,"coord")
        b=self.work.reserve_factory_turn(self.wid,"developer","c"*64,"dev")
        self.assertEqual((a,b),(1,2))
        edge=dict(conversation_id="coord",parent_message_id="parent",
                  user_message_id="user",temporary=False)
        self.assertTrue(self.work.checkpoint_factory_turn(self.wid,"coordinator",a,"acknowledged",edge))
        with self.assertRaises(ValueError):
            self.work.reserve_factory_turn(self.wid,"coordinator","d"*64,"coord")
        state=WorkState(self.path)
        rows=state.factory_activity_snapshot(self.wid)["lanes"]
        self.assertEqual(rows["coordinator"]["phase"],"unknown")
        self.assertEqual(rows["coordinator"]["dispatch"],edge)
        self.assertEqual(rows["developer"]["phase"],"unknown")
        self.assertIsNone(rows["developer"]["dispatch"])
        self.assertIsNone(state.reserve_factory_turn(self.wid,"developer","e"*64,"dev"))

    def test_returned_identity_is_not_verified_work_and_next_turn_has_new_sequence(self):
        seq=self.work.reserve_factory_turn(self.wid,"coordinator","b"*64,None)
        edge=dict(conversation_id=None,parent_message_id="p",user_message_id="u",temporary=False)
        self.assertTrue(self.work.checkpoint_factory_turn(self.wid,"coordinator",seq,"acknowledged",edge))
        self.assertTrue(self.work.checkpoint_factory_turn(self.wid,"coordinator",seq,"returned",
            dict(conversation_id="new-chat",message_id="answer",text_sha256="c"*64)))
        self.assertNotIn("result",self.work.feedback_snapshot(self.wid))
        next_seq=self.work.reserve_factory_turn(self.wid,"coordinator","d"*64,"new-chat")
        self.assertEqual(next_seq,seq+1)
        with self.assertRaises(ValueError):
            self.work.checkpoint_factory_turn(self.wid,"coordinator",seq,"unknown")
        self.assertTrue(self.work.stop(expected_id=self.wid))
        self.assertFalse(self.work.checkpoint_factory_turn(self.wid,"coordinator",next_seq,"unknown"))
        self.assertEqual(WorkState(self.path).factory_activity_snapshot(self.wid)["lanes"]["coordinator"]["phase"],
                         "unknown")

    def test_tampered_goal_or_binding_fails_closed(self):
        record=json.loads(Path(self.path).read_text(encoding="utf-8"))
        record["factory_activity"]["objective"]="different"
        Path(self.path).write_text(json.dumps(record),encoding="utf-8")
        with self.assertRaisesRegex(ValueError,"Work state unreadable"):
            WorkState(self.path)

    def test_new_task_does_not_archive_private_material(self):
        self.work.finalize(self.wid,"completed",1,"done")
        self.work.start("native",repository="owner/native")
        self.assertIsNone(self.work.factory_activity_snapshot(self.wid))
        self.assertNotIn("factory_activity",json.dumps(self.work.recent_feedback()))


    def test_recovery_is_one_shot_and_never_reactivates_work(self):
        state=WorkState(self.path)
        self.assertIsNone(state.factory_recovery_snapshot()["recovery"])
        self.assertFalse(state.claim_factory_recovery(self.wid,1,0))
        self.assertFalse(state.claim_factory_recovery(self.wid,0,1))
        self.assertTrue(state.claim_factory_recovery(self.wid,0,0))
        self.assertFalse(state.claim_factory_recovery(self.wid,0,0))
        self.assertTrue(state.settle_factory_recovery(self.wid,0,"Inspect the branch first."))
        saved=WorkState(self.path)
        self.assertEqual(saved.factory_recovery_snapshot()["recovery"]["phase"],"returned")
        self.assertEqual(saved.factory_recovery_snapshot()["recovery"]["assessment"],
                         "Inspect the branch first.")
        self.assertEqual(saved.feedback_snapshot(self.wid)["status"],"interrupted")
        self.assertFalse(saved.active(self.wid))
        self.assertNotIn("factory_recovery",saved.feedback_snapshot(self.wid))

    def test_recovery_crash_is_unknown_and_not_replayed(self):
        state=WorkState(self.path)
        self.assertTrue(state.claim_factory_recovery(self.wid,0,0))
        restored=WorkState(self.path)
        self.assertEqual(restored.factory_recovery_snapshot()["recovery"]["phase"],"unknown")
        self.assertFalse(restored.claim_factory_recovery(self.wid,0,0))
        self.assertFalse(restored.settle_factory_recovery(self.wid,0,"late"))
        restored.start("native",repository="owner/native")
        self.assertIsNone(restored.factory_recovery_snapshot())


    def test_child_assignments_survive_crash_and_lane_reuse(self):
        a=dict(lane="developer-01",task="Part A",branch="agentrelay/bot-5/isolated-p-"+"1"*12,
               base_sha="a"*40)
        b={**a,"lane":"developer-02","task":"Part B","branch":"agentrelay/bot-5/isolated-p-"+"2"*12}
        self.assertTrue(self.work.assign_factory_child(self.wid,a))
        self.assertTrue(self.work.assign_factory_child(self.wid,b))
        with self.assertRaises(ValueError):
            self.work.assign_factory_child(self.wid,{**a,"branch":"agentrelay/bot-5/isolated-p-"+"3"*12})
        with self.assertRaises(ValueError):
            self.work.assign_factory_child(self.wid,{**a,"branch":"main"})
        self.assertTrue(self.work.settle_factory_child(self.wid,{**a,"status":"verified",
            "commit_sha":"b"*40,"remote_verified":True,"ci":{"status":"passed"}}))
        c={**a,"task":"Part C","branch":"agentrelay/bot-5/isolated-p-"+"3"*12}
        self.assertTrue(self.work.assign_factory_child(self.wid,c))
        restored=WorkState(self.path)
        rows=restored.factory_recovery_snapshot()["children"]
        self.assertEqual(len(rows),3)
        self.assertEqual(rows[a["branch"]]["outcome"]["commit_sha"],"b"*40)
        self.assertEqual(rows[a["branch"]]["phase"],"settled")
        self.assertEqual(rows[b["branch"]]["phase"],"unknown")
        self.assertEqual(rows[c["branch"]]["phase"],"unknown")
        self.assertFalse(restored.assign_factory_child(self.wid,a))
        self.assertNotIn("factory_children",restored.feedback_snapshot(self.wid))


    def continuation_fixture(self):
        for lane in ("coordinator","developer"):
            cid=lane+"-chat"
            seq=self.work.reserve_factory_turn(self.wid,lane,"b"*64,cid)
            self.work.checkpoint_factory_turn(self.wid,lane,seq,"acknowledged",
                dict(conversation_id=cid,parent_message_id="p",user_message_id="u",temporary=False))
            self.work.checkpoint_factory_turn(self.wid,lane,seq,"returned",
                dict(conversation_id=cid,message_id="answer",text_sha256="c"*64))
        evidence=dict(delegation="coordinated",developer_status="ready",repository="owner/native",
            branch="agentrelay/bot-5/isolated",commit_sha="a"*40,remote_verified=True)
        self.work.checkpoint_result(self.wid,evidence)
        state=WorkState(self.path)
        self.assertTrue(state.claim_factory_recovery(self.wid,2,0))
        self.assertTrue(state.settle_factory_recovery(self.wid,2,"One task remains."))
        return state,evidence

    def test_continuation_reopens_exact_work_and_checkpoints_successor(self):
        state,evidence=self.continuation_fixture()
        self.assertEqual(state.factory_recovery_snapshot()["continuation_base"],"a"*40)
        self.assertTrue(state.claim_factory_continuation(self.wid,"a"*40,0))
        self.assertIsNone(state.start("other"))
        self.assertTrue(state.dispatch_factory_continuation(self.wid,"Remaining task"))
        self.assertTrue(state.settle_factory_continuation(self.wid,note="Verified successor",
            result={**evidence,"commit_sha":"d"*40}))
        restored=WorkState(self.path)
        self.assertEqual(restored.feedback_snapshot(self.wid)["status"],"needs_review")
        self.assertEqual(restored.feedback_snapshot(self.wid)["result"]["commit_sha"],"d"*40)
        self.assertIsNone(restored.factory_recovery_snapshot())

    def test_continuation_crash_never_replays(self):
        state,_=self.continuation_fixture()
        self.assertTrue(state.claim_factory_continuation(self.wid,"a"*40,0))
        self.assertTrue(state.dispatch_factory_continuation(self.wid,"Remaining task"))
        restored=WorkState(self.path)
        saved=restored.factory_recovery_snapshot()
        self.assertEqual(saved["continuation"]["phase"],"unknown")
        self.assertIsNone(saved["continuation_base"])
        self.assertFalse(restored.claim_factory_continuation(self.wid,"a"*40,0))


    def test_continuation_refuses_uncertain_lane_children_and_amendments(self):
        from copy import deepcopy
        from factory_activity import continuation_base
        state,_=self.continuation_fixture()
        original=state.record
        for change in ("unknown_lane","child","amendment","parallel","wrong_branch","unverified"):
            record=deepcopy(original)
            if change=="unknown_lane":
                row=record["factory_activity"]["lanes"]["developer"]
                row.update(phase="unknown",response=None)
            elif change=="child":
                record["factory_children"]={"child":{}}
            elif change=="amendment":
                record["pending_amendments"]=["Human change"]
            elif change=="parallel":
                record["result"]["parallel_results"]=[{"branch":"child"}]
            elif change=="wrong_branch":
                record["result"]["branch"]="main"
            else:
                record["result"]["remote_verified"]=False
            with self.subTest(change=change):
                self.assertIsNone(continuation_base(record))


    @staticmethod
    def passed_result(evidence,sha):
        return {**evidence,"commit_sha":sha,"ci":dict(status="passed",commit_sha=sha,
            run_ids=[1],run_count=1,observed_at="2026-12-09T12:00:00+00:00")}

    def test_continuous_successors_persist_chain_and_resume_only_clean_boundary(self):
        state,evidence=self.continuation_fixture()
        self.assertTrue(state.claim_factory_continuation(self.wid,"a"*40,0,continuous=True))
        self.assertTrue(state.dispatch_factory_continuation(self.wid,"First part"))
        self.assertTrue(state.settle_factory_continuation(self.wid,note="First",
            result=self.passed_result(evidence,"d"*40),continuous=True))
        self.assertTrue(state.active(self.wid))
        self.assertIsNone(state.factory_recovery_snapshot())
        restored=WorkState(self.path)
        self.assertIsNone(restored.factory_recovery_snapshot()["continuation_base"])
        self.assertEqual(restored.factory_recovery_snapshot(continuous=True)["continuation_base"],"d"*40)
        self.assertTrue(restored.claim_factory_continuation(self.wid,"d"*40,0,continuous=True))
        self.assertTrue(restored.dispatch_factory_continuation(self.wid,"Second part"))
        self.assertTrue(restored.settle_factory_continuation(self.wid,note="Second",
            result=self.passed_result(evidence,"e"*40),continuous=True))
        saved=restored.factory_recovery_snapshot(continuous=True)
        self.assertEqual(saved["continuation_base"],"e"*40)
        self.assertEqual(saved["successors"][0]["new_sha"],"d"*40)
        self.assertTrue(restored.claim_factory_continuation(self.wid,"e"*40,0,continuous=True))
        self.assertTrue(restored.settle_factory_continuation(self.wid,note="Coordinator finished; review"))
        self.assertEqual(WorkState(self.path).feedback_snapshot(self.wid)["status"],"needs_review")

    def test_continuous_needs_matching_passed_ci_and_respects_stop(self):
        state,evidence=self.continuation_fixture()
        self.assertTrue(state.claim_factory_continuation(self.wid,"a"*40,0,continuous=True))
        self.assertTrue(state.dispatch_factory_continuation(self.wid,"Remaining"))
        self.assertTrue(state.settle_factory_continuation(self.wid,note="CI unavailable",
            result={**evidence,"commit_sha":"d"*40},continuous=True))
        self.assertEqual(state.feedback_snapshot(self.wid)["status"],"needs_review")
        self.assertIsNone(state.factory_recovery_snapshot(continuous=True))
        self.assertFalse(state.claim_factory_continuation(self.wid,"d"*40,0,continuous=True))

    def test_continuous_clean_boundary_can_stop_without_replay(self):
        state,evidence=self.continuation_fixture()
        state.claim_factory_continuation(self.wid,"a"*40,0,continuous=True)
        state.dispatch_factory_continuation(self.wid,"Remaining")
        state.settle_factory_continuation(self.wid,note="Passed",result=self.passed_result(evidence,"d"*40),
            continuous=True)
        self.assertTrue(state.stop(expected_id=self.wid))
        restored=WorkState(self.path)
        self.assertIsNone(restored.factory_recovery_snapshot(continuous=True))
        self.assertFalse(restored.claim_factory_continuation(self.wid,"d"*40,0,continuous=True))
