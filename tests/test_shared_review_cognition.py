"""Shared review and goal receipts on real local stores with controlled transport."""
from contextlib import closing
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
import json

from agent_control import ControlState
from collaboration_cognition import DialogueStore
from collaboration_integration import review_peer,get_op
from collaboration_completion import assess
from collaboration_protocol import encode
from collaboration_cognitive_runtime import route_allowed
from shared_review_cognition import Scope
from test_execution_evidence import normalize_rows
import test_collaboration_completion as fixture


class SharedReviewCognitionTests(TestCase):
    def setup_scope(self):
        f=fixture.CompletionTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        lane=DialogueStore(f.a,clock=lambda:f.now,durable=True)
        plan=dict(plan_id=f.pid,tasks=[
            dict(agent="ragna",goal="Build A",criteria=["Test A"],paths=["a.py"]),
            dict(agent="yuki",goal="Build B",criteria=["Test B"],paths=["b.py"])])
        local=dict(status="completed",head_sha="1"*40,branch="own")
        peer=dict(status="completed",head_sha="2"*40,branch="peer")
        with closing(f.a.connect()) as db,db:
            db.execute("""INSERT INTO shared_plans(id,shared_id,body,state,result,peer_result)
                          VALUES (?,?,?,'accepted',?,?)""",
                       (f.pid,f.m["mission_id"],encode(plan),encode(local),encode(peer)))
            sid,owner,deadline=db.execute("SELECT id,owner,deadline FROM dialogues").fetchone()
        cfg=SimpleNamespace(cwa_collaboration_cognition_mode="durable-high",
            collaboration_cognition_enabled=True,collaboration_shared_work=True,
            collaboration_shared_integration=True,mission_allowed_user_ids={1})
        host=SimpleNamespace(config=cfg,_shutdown=Event(),
            control=ControlState(Path(f.tmp.name)/"shared-control.json"),
            _mission_policy=lambda generation:None)
        sc=Scope(host,lane,0,{1},(f.pid,plan,f.m,local,peer,sid,owner,deadline))
        return f,sc

    def transport(self,sc,decision,*,lose=False):
        calls=[]
        def send(prompt,**params):
            self.assertEqual(len(params["media"]),1)
            self.assertTrue(Path(params["media"][0]).is_file())
            params["on_dispatch_identity"](dict(conversation_id=None,parent_message_id="root",
                user_message_id="user",temporary=False))
            with closing(sc.lane.store.connect()) as db:
                ack,receipt=db.execute("SELECT ack,receipt FROM project_cognitive_responses").fetchone()
                self.assertIsInstance(ack,bytes)
                self.assertIsNone(receipt)
            calls.append(prompt)
            if lose:
                raise OSError("synthetic lost response")
            return SimpleNamespace(text=json.dumps(decision),submitted_user_message_id="user",
                conversation=SimpleNamespace(conversation_id="fresh-review",message_id="assistant",finish_reason="stop"),
                request=SimpleNamespace(requested_model="gpt-6-2-thinking",sent_model="gpt-6-2-thinking",
                    observed_model="gpt-6-2-thinking",requested_reasoning_effort="high",
                    sent_reasoning_effort="extended",observed_reasoning_effort="extended",
                    conversation_id="fresh-review",parent_message_id="root",temporary=False,
                    is_continuation=False,has_media=True,handoff_recovery_mode=None))
        sc.host._cwa_send=send
        return calls

    def review(self,f,sc):
        git=Mock()
        git.permitted.return_value=True
        git.repo=f.repo
        git.client.accounts={"ragna":1,"yuki":2}
        plan,peer=sc.candidate[1],sc.candidate[4]
        base="agentrelay/shared-base-"+f.m["mission_id"]
        git.ref.side_effect=lambda branch:peer["head_sha"] if branch=="peer" else f.m["base"]["sha"]
        git.prs.return_value=[dict(number=2,state="open",user={"id":2},
            head=dict(ref="peer",sha=peer["head_sha"],repo={"full_name":f.repo}),
            base=dict(ref=base,sha=f.m["base"]["sha"],repo={"full_name":f.repo}))]
        reviews=[]
        git.reviews.side_effect=lambda number:list(reviews)
        def post(path,body):
            reviews.append(dict(user={"id":1},commit_id=body["commit_id"],state="COMMENTED",body=body["body"]))
            return {}
        git.post.side_effect=post
        git.blob.return_value="def b(): return 2"
        item=dict(head=peer["head_sha"],branch="peer",task=plan["tasks"][1],
                  original={},final={"b.py":["blob","100644","3"*40]})
        return git,lambda:review_peer(git,f.a,f.pid,f.m,plan,item,2,sc.host._cwa_send,
                                     object(),set(),cognition=sc)

    def goal(self,f,sc,fresh=lambda:True):
        git=Mock()
        git.permitted.return_value=True
        git.blob.return_value="source"
        execution=dict(commit_sha=f.cp["head_sha"],workspace_id="workspace",preset="unittest",
                       status="passed",exit_code=0,tests_run=2)
        rows=[dict(test_id="test_a",outcome="passed"),dict(test_id="test_b",outcome="passed")]
        execution["test_details"]=normalize_rows(rows,execution)
        source=dict(reviews={},files={"a.py":None})
        return lambda:assess(f.a,f.pid,f.m,f.cp,source,git,execution,
            sc.host._cwa_send,object(),set(),cognition=sc,fresh=fresh)

    def test_review_receipt_resumes_once_before_publication(self):
        f,sc=self.setup_scope()
        decision=dict(verdict="approve",summary="Inspection fixture")
        calls=self.transport(sc,decision)
        git,run=self.review(f,sc)
        with patch.object(Scope,"settle",side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                run()
        self.assertEqual(get_op(f.a,f.pid,"review_model"),("claimed",None))
        git.post.assert_not_called()
        self.assertEqual(run(),decision)
        self.assertEqual(run(),decision)
        self.assertEqual(len(calls),1)
        self.assertEqual(git.post.call_count,1)

    def test_review_changed_head_blocks_saved_receipt(self):
        f,sc=self.setup_scope()
        calls=self.transport(sc,dict(verdict="approve",summary="Old head"))
        git,run=self.review(f,sc)
        with patch.object(Scope,"settle",side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                run()
        git.ref.side_effect=lambda branch:"9"*40
        with self.assertRaises(ValueError):
            run()
        git.post.assert_not_called()
        self.assertEqual(len(calls),1)

    def test_shared_goal_reuses_receipt_without_issuing_vote(self):
        f,sc=self.setup_scope()
        decision=dict(criteria=[dict(criterion_id=f"C{i:02d}",status="satisfied",reason="Fixture") for i in (1,2)])
        calls=self.transport(sc,decision)
        run=self.goal(f,sc)
        with patch.object(Scope,"settle",side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                run()
        self.assertEqual(run()["verdict"],"approve")
        self.assertEqual(len(calls),1)
        self.assertEqual(f.a.pending(),[])
        with closing(f.a.connect()) as db:
            self.assertEqual(db.execute("SELECT local_vote FROM shared_completion").fetchone(),(None,))

    def test_revoked_owner_denies_saved_goal(self):
        f,sc=self.setup_scope()
        calls=self.transport(sc,dict(criteria=[dict(criterion_id=f"C{i:02d}",status="satisfied",reason="Fixture") for i in (1,2)]))
        run=self.goal(f,sc)
        with patch.object(Scope,"settle",side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                run()
        sc.host.config.mission_allowed_user_ids=set()
        with self.assertRaises(ValueError):
            run()
        self.assertEqual(len(calls),1)
        self.assertEqual(f.a.pending(),[])

    def test_uncertain_review_send_not_repeated(self):
        f,sc=self.setup_scope()
        calls=self.transport(sc,dict(verdict="approve",summary="Fixture"),lose=True)
        git,run=self.review(f,sc)
        with self.assertRaises(OSError):
            run()
        with self.assertRaises(ValueError):
            run()
        self.assertEqual(len(calls),1)
        git.post.assert_not_called()

    def test_native_attachment_route_is_exact(self):
        from chatgpt_web_adapter import BrowserlessHTTPClient
        f,sc=self.setup_scope()
        host=sc.host
        client=object.__new__(BrowserlessHTTPClient)
        host._collaboration_cwa_client=client
        host.config.model="gpt-6-2-thinking"
        host.config.effort="high"
        params=dict(conversation=None,temporary=False,verify_final_text=True,
                    on_dispatch_identity=lambda _:None,media=[Path("peer_review.txt")])
        self.assertTrue(route_allowed(host,"collaboration.peer_review",client,params))
        self.assertFalse(route_allowed(host,"collaboration.shared_goal",client,params))
        self.assertFalse(route_allowed(host,"collaboration.dialogue",client,params))
        host._gateway_cwa_blocked=True
        self.assertFalse(route_allowed(host,"collaboration.peer_review",client,params))
