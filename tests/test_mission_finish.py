import copy
import json
import sqlite3
import unittest
from contextlib import closing
from dataclasses import replace
from unittest.mock import patch

from mission_continuation import digest
from mission_finish import AUTO_COMPLETION, initialize_completion, completion_report
from mission_state import MissionStore
import test_mission_completion as fixture


class DurableCompletionTests(unittest.TestCase):
    def setUp(self):
        # Reuse the technical-gate fixture's synthetic, already-normalized
        # observations. Only the evidence projection is mocked; all lifecycle,
        # claim, source, SQLite migration and completion writes are real.
        fixture.CompletionTests.setUp(self)
        self.store.clock=lambda:self.now
        self.mid=self.m["mission_id"]
        original=self.store._with_cognition
        def projected(db,row):
            m=original(db,row)
            if m and m["mission_id"]==self.mid:
                for key in ("task_ledger","project_snapshots","goal_evaluation",
                            "goal_evaluation_used_decisions","used_decisions"):
                    m[key]=copy.deepcopy(self.m[key])
            return m
        patcher=patch.object(self.store,"_with_cognition",side_effect=projected)
        patcher.start()
        self.addCleanup(patcher.stop)

    def claim(self,message=98761,**kw):
        return self.store.claim_completion(self.policy,idle=kw.get("idle",True),
            mode="manual",mission_id=kw.get("mid",self.mid),
            owner_user_id=kw.get("owner",self.m["owner_user_id"]),message_id=message)

    def finish(self,req,**kw):
        return self.store.finish_completion(req,kw.get("policy",self.policy),
            idle=kw.get("idle",True),head=kw.get("head",req["identity"]["head_sha"]),
            observed_at=kw.get("at",self.now),permitted=kw.get("permitted",True))

    def grant_bytes(self):
        with closing(self.store.journal._connect()) as db:
            return db.execute("SELECT grant_body FROM missions WHERE mission_id=?",(self.mid,)).fetchone()[0]

    def test_manual_atomic_completion_and_reopen(self):
        original=self.grant_bytes()
        self.assertIsNone(self.store.claim_completion(self.policy,idle=True,mode="automatic"))
        req=self.claim()
        self.assertIsNotNone(req)
        self.assertIsNone(self.claim(message=98762))
        self.assertTrue(self.store.completion_claim_live(req,self.policy,idle=True))
        out=self.finish(req)
        self.assertEqual(out["state"],"completed")
        m=self.store.latest(self.policy)
        self.assertEqual(m["status"],"completed")
        self.assertEqual(m["completion_attempt"]["state"],"completed")
        self.assertEqual(self.grant_bytes(),original)
        r=m["completion"]
        self.assertEqual(r["completion_sha256"],digest({k:v for k,v in r.items() if k!="completion_sha256"}))
        self.assertEqual(r["completion_sha256"],out["completion_sha256"])
        self.assertEqual(r["authority"]["original_grant_sha256"],digest(json.loads(original)))
        self.assertEqual(r["budget"]["used_tasks"],3)
        self.assertFalse(r["execution_authorized"])
        self.assertFalse(r["semantic_certification"])
        self.assertIn("Mission Completion · completed",completion_report(m))
        reopened=MissionStore(self.store.journal,clock=lambda:self.now)
        after=reopened.latest(self.policy)
        self.assertEqual(after["status"],"completed")
        self.assertEqual(after["completion"],r)
        self.assertIsNone(self.finish(req))
        self.assertIsNone(self.claim(message=98763))

    def test_expired_owner_completion_does_not_reactivate(self):
        self.now=self.m["expires_at"]+10
        self.assertEqual(self.store.latest(self.policy)["status"],"expired")
        original=self.grant_bytes()
        req=self.claim()
        self.assertIsNotNone(req)
        self.assertEqual(req["source_status"],"expired")
        self.assertEqual(self.store.latest(self.policy)["status"],"expired")
        self.assertEqual(self.finish(req)["state"],"completed")
        r=self.store.latest(self.policy)["completion"]
        self.assertEqual(r["previous_status"],"expired")
        self.assertEqual(r["original_expires_at"],self.m["expires_at"])
        self.assertEqual(self.grant_bytes(),original)

    def test_wrong_owner_id_busy_and_remote_mismatch(self):
        self.assertIsNone(self.claim(owner=-1))
        self.assertIsNone(self.claim(mid="0"*32))
        self.assertIsNone(self.claim(idle=False))
        req=self.claim()
        self.assertEqual(self.finish(req,head="f"*40)["reason"],"remote_head_mismatch")
        self.assertEqual(self.store.latest(self.policy)["status"],"active")
        self.assertIsNone(self.claim()) # same Telegram source never replayed
        self.assertIsNotNone(self.claim(message=98762))

    def test_generation_change_and_revocation(self):
        req=self.claim()
        p=replace(self.policy,generation=self.policy.generation+1)
        self.assertEqual(self.finish(req,policy=p)["state"],"blocked")
        self.assertIsNone(self.store.latest(p).get("completion"))

    def test_interrupted_claim_never_replayed(self):
        req=self.claim()
        self.store.recover_completion()
        self.assertEqual(self.store.latest(self.policy)["completion_attempt"]["state"],"interrupted")
        self.assertIsNone(self.finish(req))
        self.assertIsNone(self.claim())
        self.assertIsNotNone(self.claim(message=98762))

    def test_stale_remote_observation_and_deadline(self):
        req=self.claim()
        stamp=self.now
        self.now+=16
        self.assertEqual(self.finish(req,at=stamp)["reason"],"remote_observation_stale")
        req=self.claim(message=98762)
        self.now=req["deadline"]
        self.assertEqual(self.finish(req)["reason"],"grant_or_checkpoint_changed")
        self.assertIsNone(self.store.latest(self.policy).get("completion"))

    def test_automatic_requires_explicit_original_policy(self):
        self.assertIsNone(self.store.claim_completion(self.policy,idle=True,mode="automatic"))
        # Model an opt-in grant as if created with the new command; the old
        # grant is not modified by the real application.
        with closing(self.store.journal._connect()) as db,db:
            grant=json.loads(self.grant_bytes())
            grant["completion_policy"]=dict(AUTO_COMPLETION)
            db.execute("UPDATE missions SET grant_body=? WHERE mission_id=?",(json.dumps(grant),self.mid))
        req=self.store.claim_completion(self.policy,idle=True,mode="automatic")
        self.assertIsNotNone(req)
        self.assertEqual(req["message_id"],self.m["message_id"])
        self.assertEqual(req["deadline"],min(self.now+120,self.m["expires_at"]))
        self.assertEqual(self.finish(req,head=None)["reason"],"remote_head_unavailable")
        self.assertIsNone(self.store.claim_completion(self.policy,idle=True,mode="automatic"))


class CompletionMigrationTests(unittest.TestCase):
    def test_legacy_schema_and_rows_preserved(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("""CREATE TABLE missions (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, mission_id TEXT NOT NULL UNIQUE,
                chat_id INTEGER NOT NULL,message_id INTEGER NOT NULL,grant_body TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('active','revoked','expired','invalidated')),
                ended_at INTEGER,end_reason TEXT,UNIQUE(chat_id,message_id))""")
            db.execute("CREATE UNIQUE INDEX one_active_mission ON missions(status) WHERE status='active'")
            db.execute("INSERT INTO missions VALUES (7,'a',1,2,'grant','active',NULL,NULL)")
            db.execute("INSERT INTO missions VALUES (11,'b',1,3,'other','expired',10,'deadline_reached')")
            before=db.execute("SELECT * FROM missions ORDER BY seq").fetchall()
            initialize_completion(db)
            self.assertEqual(db.execute("SELECT * FROM missions ORDER BY seq").fetchall(),before)
            initialize_completion(db)
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO missions(mission_id,chat_id,message_id,grant_body,status) VALUES ('c',1,4,'new','active')")
            db.execute("UPDATE missions SET status='completed' WHERE mission_id='a'")
            db.execute("INSERT INTO missions(mission_id,chat_id,message_id,grant_body,status) VALUES ('c',1,4,'new','active')")
            self.assertGreater(db.execute("SELECT seq FROM missions WHERE mission_id='c'").fetchone()[0],11)
