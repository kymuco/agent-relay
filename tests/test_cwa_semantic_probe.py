"""C1.1 uses a real fixture ledger and a fake CWA client, no network."""
import copy
import hashlib
import json
from pathlib import Path
import sqlite3
from contextlib import closing
import unittest
from unittest.mock import Mock, patch

import test_mission_goal_state as fixture
from mission_goal_evaluation import build_contract, contract_bytes, goal_prompt
from cwa_semantic_probe import ProbeBlocked, open_read_only, read_snapshot, prepare, run_probe


class SemanticProbeTests(unittest.TestCase):
    setUp=fixture.GoalStateTests.setUp
    arm=fixture.GoalStateTests.arm
    response=fixture.GoalStateTests.response

    def exhausted(self):
        self.assertTrue(self.arm())
        first=self.store.claim_goal_evaluation(self.policy)
        self.assertTrue(self.store.finish_goal_evaluation(first["mission_id"],
            first["goal_evaluation"]["request"],self.policy,reason="transport_failed"))
        self.assertTrue(self.store.arm_goal_retry(first["mission_id"],
            owner_user_id=first["owner_user_id"],message_id=98801,policy=self.policy))
        second=self.store.claim_goal_evaluation(self.policy)
        self.assertTrue(self.store.finish_goal_evaluation(second["mission_id"],
            second["goal_evaluation"]["request"],self.policy,reason="transport_failed"))
        self.store.clock=lambda:second["expires_at"]+1
        expired=self.store.latest(self.policy)
        self.assertEqual(expired["status"],"expired")
        return expired

    def test_read_only_snapshot_and_identity(self):
        m=self.exhausted()
        path=self.store.journal.path
        before=path.read_bytes()
        got=read_snapshot(path,m["mission_id"],self.store.journal.agent_id)
        self.assertEqual(got,m)
        self.assertEqual(path.read_bytes(),before)
        with closing(open_read_only(path)) as db:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("UPDATE missions SET status='active'")
        with self.assertRaisesRegex(ProbeBlocked,"journal_identity_mismatch"):
            read_snapshot(path,m["mission_id"],"wrong")
        with self.assertRaisesRegex(ProbeBlocked,"mission_not_found"):
            read_snapshot(path,"0"*32,self.store.journal.agent_id)
        self.assertEqual(path.read_bytes(),before)

    def test_plan_and_strict_scope(self):
        m=self.exhausted()
        c=build_contract(m)
        before=copy.deepcopy(m)
        rows=[]
        self.assertEqual(run_probe(m,c["contract_sha256"],emit=rows.append),0)
        self.assertEqual(rows[0]["event"],"planned")
        self.assertFalse(rows[0]["production_admissible"])
        self.assertEqual(rows[0]["attachment_sha256"],hashlib.sha256(contract_bytes(c)).hexdigest())
        self.assertEqual(m,before)
        for change in (dict(status="active"),dict(goal_evaluation_history=[]),
                       dict(goal_evaluation_used_decisions=1)):
            with self.assertRaisesRegex(ProbeBlocked,"not_exhausted_transport_failure"):
                prepare({**m,**change},c["contract_sha256"])
        with self.assertRaisesRegex(ProbeBlocked,"contract_identity_mismatch"):
            prepare(m,"0"*64)
        with patch("cwa_semantic_probe.MAX_GOAL_ATTACHMENT_BYTES",1):
            with self.assertRaisesRegex(ProbeBlocked,"transport_limit"):
                prepare(m,c["contract_sha256"])

    def test_single_send_and_local_report_no_production_write(self):
        m=self.exhausted()
        c=build_contract(m)
        before=copy.deepcopy(m)
        db=self.store.journal.path
        db_before=db.read_bytes()
        client=Mock()
        paths=[]
        def send(prompt,**kw):
            path,=kw.pop("media")
            paths.append(path)
            self.assertEqual(path.read_bytes(),contract_bytes(c))
            self.assertEqual(prompt,goal_prompt(m,contract=c,attachment=True))
            self.assertEqual(kw,dict(model="gpt-6",reasoning_effort="high",
                conversation=None,temporary=False,verify_final_text=True))
            return Mock(text=self.response(m),conversation=Mock(conversation_id="fresh"))
        client.send.side_effect=send
        rows=[]
        self.assertEqual(run_probe(m,c["contract_sha256"],client=client,emit=rows.append),0)
        self.assertEqual(client.send.call_count,1)
        self.assertTrue(all(not path.exists() for path in paths))
        self.assertEqual(rows[-1]["status"],"structural_pass")
        self.assertEqual(rows[-1]["semantic_verdict"],"manual_review_required")
        self.assertFalse(rows[-1]["production_admissible"])
        self.assertEqual(rows[-1]["counts"]["unknown"],len(c["criteria"]))
        self.assertEqual(m,before)
        self.assertEqual(db.read_bytes(),db_before)

    def test_invalid_response_and_ambiguous_transport_never_replay(self):
        m=self.exhausted()
        sha=build_contract(m)["contract_sha256"]
        for cid,text,status in (("fresh","not json","assessment_rejected"),
                                ("existing",self.response(m),"identity_failed")):
            client=Mock()
            client.send.return_value=Mock(text=text,conversation=Mock(conversation_id=cid))
            rows=[]
            self.assertEqual(run_probe(m,sha,client=client,forbidden_ids={"existing"},emit=rows.append),1)
            self.assertEqual(rows[-1]["status"],status)
            self.assertEqual(client.send.call_count,1)
        client=Mock()
        exc=RuntimeError("PRIVATE BODY")
        exc.request_stage="conversation_stream"
        exc.status_code=200
        client.send.side_effect=exc
        rows=[]
        self.assertEqual(run_probe(m,sha,client=client,emit=rows.append),1)
        self.assertEqual(rows[-1]["status"],"transport_failed")
        self.assertEqual(rows[-1]["submission_state"],"unknown_no_replay")
        self.assertEqual(client.send.call_count,1)
        self.assertNotIn("PRIVATE BODY",repr(rows))


if __name__=="__main__":
    unittest.main()
