"""NA-07.6.3.4.2: non-destructive ledger migration and general schema."""
import json
import sqlite3
import unittest
from contextlib import closing
from unittest.mock import Mock

import test_mission_accumulated as fixture
import test_mission_second_task as second
from agent_relay import AgentRelay
from mission_ledger import ledger_counts, ledger_status, read_task_ledger
from mission_state import MissionStore


class TaskLedgerTests(unittest.TestCase):
    def setUp(self):
        self.f=fixture.AccumulatedTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.store,self.policy,self.mid=self.f.store,self.f.policy,self.f.mid
        self.journal=self.f.f.journal

    def latest(self):
        return self.store.latest(self.policy)

    def complete(self):
        self.f.complete(renew=True)
        m=self.f.claim()
        self.assertTrue(self.f.finish(m))
        return self.latest()

    def test_existing_first_task_no_second_charge(self):
        m=self.latest()
        tasks=m["task_ledger"]
        self.assertEqual(ledger_counts(tasks),dict(entries=1,tasks=1,worker_turns=1))
        first=tasks[0]
        self.assertEqual(first["task_id"],self.mid+":1")
        self.assertEqual(first["decision"],second.FIRST)
        self.assertEqual(first["base_sha"],second.BASE)
        self.assertIsNone(first["reserved_at"])
        self.assertIsNone(first["depends_on_task_no"])
        self.assertEqual(first["result"],m["work_result"])
        self.assertEqual(first["review"]["decision"],m["review"]["decision"])
        self.assertTrue(self.f.f.arm())
        tasks=self.latest()["task_ledger"]
        self.assertEqual(ledger_counts(tasks),dict(entries=2,tasks=1,worker_turns=1))
        self.assertEqual(tasks[1]["state"],"ready")
        self.assertFalse(tasks[1]["task_charged"])
        self.assertIsNone(tasks[1]["work_id"])

    def test_second_reservation_binding_and_restart(self):
        self.f.f.reserve()
        t=self.latest()["task_ledger"][1]
        self.assertEqual(t["state"],"bound")
        self.assertEqual(t["depends_on_task_no"],1)
        self.assertEqual(t["base_sha"],second.HEAD)
        self.assertEqual(t["worker_attempts"],[{"turn_no":2,"state":"reserved"}])
        self.assertEqual(t["work_id"],self.f.f.wid2)
        restarted=MissionStore(self.journal,clock=lambda:self.f.f.now)
        restarted.recover_second_tasks(enabled=True)
        t=restarted.latest(self.policy)["task_ledger"][1]
        self.assertEqual(t["state"],"interrupted")
        self.assertTrue(t["task_charged"])
        self.assertIsNone(t["result"])
        self.assertIsNone(restarted.reserve_second_task(self.policy,second.FACTS))

    def test_non_destructive_migration_with_renewal_and_observed_review(self):
        before=self.complete()
        names=("missions","mission_dispatch","mission_results","mission_reviews",
               "mission_second_task","mission_worker_turns","mission_lineage",
               "mission_continuation_preview","mission_renewals","mission_accumulated_reviews")
        with closing(self.journal._connect()) as db,db:
            original={n:db.execute("SELECT * FROM "+n).fetchall() for n in names}
            # Simulate the exact previous schema, leaving all historical facts.
            db.execute("DROP VIEW mission_task_ledger")
            db.execute("DROP VIEW mission_task_attempt_ledger")
            db.execute("DROP TABLE mission_native_task_attempts")
            db.execute("DROP TABLE mission_native_tasks")
        for _ in range(2):
            restarted=MissionStore(self.journal,clock=lambda:self.f.f.now)
            m=restarted.latest(self.policy)
            self.assertEqual(m,before)
            with closing(self.journal._connect()) as db:
                self.assertEqual({n:db.execute("SELECT * FROM "+n).fetchall() for n in names},original)
        first,last=before["task_ledger"]
        self.assertEqual(last["source"],"legacy_second")
        self.assertEqual(last["proposal_sha256"],before["second_task"]["proposal_sha256"])
        self.assertEqual(last["result"],before["second_task"]["result"])
        self.assertEqual(last["lineage"]["parent_sha"],first["result"]["commit_sha"])
        self.assertEqual(last["lineage"]["commit_sha"],second.NEXT)
        self.assertEqual(last["review"]["event_id"],last["event_id"])
        self.assertEqual(last["review"]["decision"],fixture.FINISH)
        self.assertEqual(ledger_counts(before["task_ledger"]),dict(entries=2,tasks=2,worker_turns=2))

    def test_unverified_result_is_not_certified(self):
        m=self.f.complete(verified=False)
        last=m["task_ledger"][1]
        self.assertEqual(last["result"]["lineage_status"],"unverified")
        self.assertIsNone(last["lineage"])
        self.assertFalse(last["result"]["goal_evaluated"])
        self.assertFalse(self.f.arm())

    def test_snapshot_read_is_mission_scoped(self):
        self.complete()
        with closing(self.journal._connect()) as db:
            self.assertEqual(read_task_ledger(db,"0"*32),[])
            self.assertEqual(len(read_task_ledger(db,self.mid)),2)

    def test_general_native_schema_and_attempts_without_dispatch(self):
        m=self.complete()
        branch=m["integration"]["branch"]
        # Schema-only fixtures: NOT admitted tasks, no Host route writes these.
        with closing(self.journal._connect()) as db,db:
            for n in range(3,9):
                db.execute("""INSERT INTO mission_native_tasks
                    (mission_id,task_no,depends_on_task_no,branch,proposal_sha256,base_sha,decision_body,state)
                    VALUES (?,?,?,?,?,?,?,'ready')""",
                    (self.mid,n,n-1,branch,f"{n:064x}",second.NEXT,json.dumps(second.REPAIR)))
            db.execute("INSERT INTO mission_native_task_attempts VALUES (?,3,3,'reserved')",(self.mid,))
            db.execute("INSERT INTO mission_native_task_attempts VALUES (?,3,4,'interrupted')",(self.mid,))
            db.execute("UPDATE mission_native_tasks SET state='reserved',reserved_at=1 WHERE mission_id=? AND task_no=3",(self.mid,))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO mission_native_task_attempts VALUES (?,4,4,'reserved')",(self.mid,))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("""INSERT INTO mission_native_tasks
                    (mission_id,task_no,depends_on_task_no,branch,proposal_sha256,base_sha,decision_body,state)
                    VALUES (?,9,2,?,?,?,?, 'ready')""",
                    (self.mid,branch,"f"*64,second.NEXT,json.dumps(second.REPAIR)))
        current=self.latest()
        tasks=current["task_ledger"]
        self.assertEqual([t["task_no"] for t in tasks],list(range(1,9)))
        self.assertEqual(tasks[2]["source"],"native")
        self.assertEqual(tasks[2]["depends_on_task_no"],2)
        self.assertEqual([a["turn_no"] for a in tasks[2]["worker_attempts"]],[3,4])
        self.assertEqual(ledger_counts(tasks),dict(entries=8,tasks=3,worker_turns=4))
        self.assertEqual(current["used_tasks"],2)
        self.assertEqual(current["used_worker_turns"],2)
        self.assertIn("Task 6 ·",ledger_status(tasks,1))
        self.assertNotIn("Task 7 ·",ledger_status(tasks,1))
        self.assertIn("Task 7 ·",ledger_status(tasks,2))
        self.assertIn("1..2",ledger_status(tasks,3))
        self.assertIsNone(self.store.reserve_second_task(self.policy,second.FACTS))
        self.assertIsNone(self.store.reserve_dispatch(self.policy,second.FACTS))

    def test_ledger_command_is_read_only(self):
        m=self.complete()
        h=self.f.f.host()
        h.bot_id=5
        h.bot_username="RagnaBot"
        h.config.chat_id=-123
        h.config.allowed_user_ids=frozenset({10,11})
        h.config.mission_allowed_user_ids=frozenset({10,11})
        h.config.peers=frozenset()
        h.config.peer_bot_ids=frozenset()
        h.config.mission_execution_enabled=True
        h.missions=self.store
        h._mission_policy.return_value=self.policy
        h.api=Mock()
        msg={"chat":{"id":-123,"type":"supergroup"},"message_id":99,
             "from":{"id":10,"is_bot":False},"text":"/mission@RagnaBot ledger"}
        self.assertTrue(AgentRelay._handle_mission_command(h,msg))
        reply=h.api.call.call_args.args[1]["text"]
        self.assertIn("Task Ledger",reply)
        self.assertIn(second.NEXT,reply)
        self.assertIn("propose_finish",reply)
        self.assertEqual(self.latest(),m)
        h._background.run.assert_not_called()
        h.mission_cognition.turn.assert_not_called()

    def test_expired_mission_history_remains_readable(self):
        before=self.complete()
        self.f.f.now=before["expires_at"]+1
        m=self.latest()
        self.assertEqual(m["status"],"expired")
        self.assertEqual(m["task_ledger"],before["task_ledger"])
        self.assertIn(second.NEXT,ledger_status(m["task_ledger"]))
