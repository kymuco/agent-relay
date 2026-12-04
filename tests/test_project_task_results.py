"""NA-09.6d1 exact completion projection; synthetic completion-gate fixtures.

The existing native completion gate is tested separately. Here we exercise
the actual finish transaction with a synthetic admitted checkpoint.
"""
import json
import sqlite3
from unittest import TestCase
from unittest.mock import patch
from mission_continuation import digest
from mission_state import MissionStore
from project_task_results import accept_completed
import test_project_agency_admission as fixture


class TaskResultTests(TestCase):
    def setUp(self):
        self.f=fixture.AtomicAgencyTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.f.g.revise(self.f.oid,dict(base_revision=1,ops=[dict(op="add",key="b",title="B",
            description="Work b",criteria=["Check"],priority=70,depends_on=["a"])]),
            owner=10,policy=self.f.p,message_id=6)
        self.m=self.f.admit()
        self.mid=self.m["mission_id"]

    def view(self):
        return self.f.g.snapshot(self.f.oid,owner=10,policy=self.f.p)

    def states(self):
        return {t["key"]:t["readiness"] for t in self.view()["tasks"]}

    def fixture(self):
        with self.f.k.transaction(write=True) as db:
            raw=db.execute("SELECT grant_body FROM missions WHERE mission_id=?",(self.mid,)).fetchone()[0]
            grant=json.loads(raw)
            req=dict(attempt_id="1"*32,identity=dict(head_sha="a"*40),
                authorized_at=self.f.now,source_status="active")
            db.execute("""INSERT INTO mission_completion_attempts
                (attempt_id,mission_id,chat_id,message_id,mode,request_body,request_sha256,state)
                VALUES (?,?,?,?,?,?,?,'claimed')""",(req["attempt_id"],self.mid,-123,99,"manual",json.dumps(req),digest(req)))
        record=dict(mission_id=self.mid,completed_at=self.f.now,previous_status="active",
            completion_kind="host_admitted_model_assessment",semantic_certification=False,
            execution_authorized=False,merge_authorized=False,project=grant["project"],repository=grant["repository"],
            original_goal=grant["goal"],original_criteria=grant["criteria"],
            authority=dict(original_grant_sha256=digest(grant),owner_user_id=10,chat_id=-123,generation=0),
            evaluation=dict(all_satisfied=True,evaluation_sha256="b"*64,
                criteria=[dict(criterion_id="C01",status="satisfied",reason="Fixture")]))
        return req,record

    def finish(self,req,record):
        with patch.object(self.f.m,"_completion_current",return_value=(self.m,{"checks":{}})), \
                patch("mission_state.completion_record_body",return_value=record):
            return self.f.m.finish_completion(req,self.f.p,idle=True,head="a"*40,observed_at=self.f.now)

    def test_r01_atomic_completion_unlocks_dependency_and_persists_provenance(self):
        req,record=self.fixture()
        out=self.finish(req,record)
        self.assertEqual(out["state"],"completed")
        self.assertEqual(self.states(),{"a":"accepted","b":"ready"})
        a=next(t for t in self.view()["tasks"] if t["key"]=="a")
        self.assertEqual(a["acceptance"]["completion_sha256"],out["completion_sha256"])
        self.assertEqual(a["acceptance"]["mission_id"],self.mid)
        self.assertFalse(a["acceptance"]["semantic_certification"])
        reopened=MissionStore(self.f.j,clock=lambda:self.f.now)
        self.assertEqual(reopened.latest(self.f.p)["status"],"completed")
        self.assertIsNone(self.finish(req,record))
        self.assertEqual(self.view()["revision"],3)
        self.assertEqual(self.f.g.history(self.f.oid,owner=10,policy=self.f.p)["items"][0]["patch"]["result_admission"],a["acceptance"])

    def test_r02_rollback_if_projection_fails(self):
        req,record=self.fixture()
        with patch("project_task_results.accept_completed",side_effect=RuntimeError("fixture")):
            with self.assertRaises(RuntimeError):
                self.finish(req,record)
        self.assertEqual(self.states(),{"a":"ready","b":"blocked"})
        with self.f.k.transaction() as db:
            self.assertEqual(db.execute("SELECT status FROM missions WHERE mission_id=?",(self.mid,)).fetchone()[0],"active")
            self.assertIsNone(db.execute("SELECT 1 FROM mission_completion_records WHERE mission_id=?",(self.mid,)).fetchone())
            self.assertEqual(db.execute("SELECT state FROM mission_completion_attempts WHERE mission_id=?",(self.mid,)).fetchone()[0],"claimed")
        self.assertEqual(self.finish(req,record)["state"],"completed")

    def test_r03_partial_assessment_cannot_accept(self):
        req,record=self.fixture()
        record["evaluation"]["criteria"][0]["status"]="unknown"
        with self.assertRaises(ValueError):
            self.finish(req,record)
        self.assertEqual(self.states()["b"],"blocked")
        self.assertEqual(self.f.m.latest(self.f.p)["status"],"active")

    def test_r04_stale_contract_and_revoked_parent_cannot_project(self):
        req,record=self.fixture()
        self.f.a.revoke(self.f.gid,owner=10,policy=self.f.p,message_id=7)
        with self.assertRaises(ValueError):
            self.finish(req,record)
        self.assertEqual(self.states()["a"],"ready")
        self.assertEqual(self.f.m.latest(self.f.p)["status"],"invalidated")

    def test_r05_terminal_failure_in_planning_but_not_accepted(self):
        self.f.a.revoke(self.f.gid,owner=10,policy=self.f.p,message_id=7)
        with self.f.k.transaction(write=True) as db:
            cp=dict(contract_sha256="c"*64)
            ev=dict(evaluation_sha256="d"*64,criteria=[dict(criterion_id="C01",
                status="unknown",reason="Insufficient evidence")])
            db.execute("""INSERT INTO mission_goal_evaluations
                (mission_id,chat_id,message_id,owner_user_id,request_body,request_sha256,state,
                 claimed_at,ended_at,evaluation_body,evaluation_sha256)
                VALUES (?,?,?,?,?,?,'observed',?,?,?,?)""",(self.mid,-123,91,10,json.dumps(cp),
                    digest(cp),self.f.now,self.f.now,json.dumps(ev),digest(ev)))
        with self.f.k.transaction() as db:
            ctx=self.f.l._context(db,self.f.oid,10,self.f.p)
        result=ctx["task_results"]["items"][0]
        self.assertEqual(result["lifecycle"],"invalidated")
        self.assertIsNone(result["completion_sha256"])
        self.assertEqual(result["assessment"]["criteria"][0]["status"],"unknown")
        self.assertEqual(result["assessment"]["authority"],"none")
        self.assertEqual(self.states(),{"a":"ready","b":"blocked"})
        self.assertIsNone(self.f.g.snapshot(self.f.oid,owner=10,policy=self.f.p)["tasks"][0].get("acceptance"))

    def test_r06_terminal_context_drives_new_plan_signal_and_no_blind_same_retry(self):
        req,record=self.fixture()
        self.finish(req,record)
        gid=self.f.a.start(self.f.oid,10,1,1,owner=10,policy=self.f.p,message_id=8)
        c=self.f.d.preview(gid,owner=10,policy=self.f.p)["candidate"]
        self.assertEqual(c["kind"],"plan")
        with self.f.k.transaction(write=True) as db:
            self.assertIsNotNone(self.f.a.reserve(db,gid,"plan",c["opportunity"],self.f.p))
        next_c=self.f.d.preview(gid,owner=10,policy=self.f.p)["candidate"]
        self.assertEqual(next_c["task_key"],"b")
