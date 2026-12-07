"""Offline bounded developer loop, real mission and gateway journals."""
from dataclasses import asdict
from contextlib import closing
import json
from unittest import TestCase
from unittest.mock import Mock
from capability_gateway import parse_request
from collaboration_protocol import manifest_digest
from github_gateway_read import FileFact,Preflight,oid
from github_gateway_mutation import Submission,MutationResult
from mission_gateway_loop import DeveloperLoop,proposal,ProposalRejected
import test_mission_gateway as fixture


class DeveloperLoopTests(TestCase):
    def make_mission(self):
        f=fixture.MissionGatewayTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        return f

    def setUp(self):
        self.f=self.make_mission()
        self.b=self.f.claim(enabled=True)
        self.loop=DeveloperLoop(self.f.bridge)
        self.adapter=Mock()
        self.blob=oid("blob",b"old\n")
        self.calls=[]
        def preflight(g,raw,facts,*,permitted):
            req=parse_request(raw)
            self.assertTrue(permitted())
            self.calls.append(req)
            return Preflight(manifest_digest(asdict(req)),"R_fixture",None,None,
                (FileFact(req.path,self.blob,"old\n"),))
        def execute(g,raw,facts,*,permitted,begin_submission):
            req=parse_request(raw)
            self.calls.append(req)
            create=req.operation=="create_branch"
            s=Submission(g.digest(),req.request_id,manifest_digest(asdict(req)),req.operation,
                "R_fixture",None if create else "REF_fixture",None if create else g.base_sha,
                self.b.base_tree if create else "d"*40,"1"*64)
            if not begin_submission(s):
                return MutationResult("not_submitted",s,"host_reservation_denied")
            return MutationResult("observed",s,"matching_mutation_response",
                g.base_sha if create else "e"*40,s.expected_tree,"REF_fixture",True)
        self.adapter.preflight.side_effect=preflight
        self.adapter.execute.side_effect=execute

    def run_loop(self,model,**kw):
        return self.loop.run(self.b,self.adapter,model,lambda:self.f.policy,enabled=kw.get("enabled",True))

    def test_read_replace_host_owns_sha_and_single_commit(self):
        def model(prompt):
            context=json.loads(prompt.split("Data JSON:\n",1)[1])
            self.assertEqual(context["paths"],["a.py"])
            if not context["observations"]:
                return '{"action":"read_file","path":"a.py"}'
            self.assertEqual(context["observations"][0]["text"],"old\n")
            return '{"action":"commit_files","edits":[{"path":"a.py","mode":"replace","text":"new\\n"}]}'
        result=self.run_loop(model)
        self.assertEqual((result.state,result.proposals,result.commit_sha),("commit_observed",2,"e"*40))
        self.assertFalse(result.execution_verified)
        self.assertEqual([x.operation for x in self.calls],["read_file","create_branch","commit_files"])
        self.assertEqual(self.calls[-1].edits[0].expected_blob,self.blob)
        self.assertTrue(all(x.expected_sha==self.b.grant.base_sha for x in self.calls))
        self.assertIsNone(self.run_loop(model))
        with closing(self.f.store.journal._connect()) as db:
            row=db.execute("SELECT used,result FROM mission_gateway_loops").fetchone()
            self.assertEqual(row[0],2)
            self.assertNotIn(b"old",row[1])

    def test_invalid_or_widened_proposal_no_transport(self):
        result=self.run_loop(lambda _:'{"action":"commit_files","edits":[{"path":"other.py","mode":"create","text":"x"}]}')
        self.assertEqual(result.reason,"edit_scope_or_missing_read")
        self.assertEqual(result.proposals,1)
        self.assertEqual(self.adapter.mock_calls,[])

    def test_sec02f6_format_recovery_uses_same_budget_and_exact_parser(self):
        replies=iter(('raw private rejected text',
                      '{"action":"read_file"}',
                      '{"action":"read_file","path":"a.py"}',
                      '{"action":"commit_files","edits":[{"path":"a.py","mode":"replace","text":"new"}]}'))
        prompts=[]
        def model(prompt):
            prompts.append(json.loads(prompt.split("Data JSON:\n",1)[1]))
            return next(replies)
        r=self.run_loop(model)
        self.assertEqual((r.state,r.proposals,r.format_failures),("commit_observed",4,2))
        self.assertEqual(r.last_proposal_error,"proposal_shape")
        self.assertEqual([p["remaining_proposals"] for p in prompts],[10,9,8,7])
        self.assertNotIn("format_recovery",prompts[0])
        self.assertEqual(prompts[1]["format_recovery"]["reason"],"proposal_json")
        self.assertEqual(prompts[2]["format_recovery"]["reason"],"proposal_shape")
        self.assertNotIn("format_recovery",prompts[3])
        self.assertNotIn("raw private rejected text",str(prompts))
        self.assertEqual([x.operation for x in self.calls],["read_file","create_branch","commit_files"])
        with closing(self.f.store.journal._connect()) as db:
            used,raw=db.execute("SELECT used,result FROM mission_gateway_loops").fetchone()
            self.assertEqual(used,4)
            self.assertEqual(json.loads(raw)["format_failures"],2)
            self.assertNotIn(b"raw private rejected text",raw)

    def test_sec02f6_repeated_invalid_json_stops_after_three_paid_attempts(self):
        model=Mock(return_value="not JSON")
        r=self.run_loop(model)
        self.assertEqual((r.state,r.reason,r.proposals,r.format_failures),
                         ("blocked","invalid_proposal",3,3))
        self.assertEqual(model.call_count,3)
        self.assertEqual(self.adapter.mock_calls,[])
        self.assertIsNone(self.run_loop(model))
        self.assertEqual(model.call_count,3)

    def test_sec02f6_authority_violation_after_repair_is_terminal(self):
        model=Mock(side_effect=["bad JSON",'{"action":"read_file","path":"other.py"}'])
        r=self.run_loop(model)
        self.assertEqual((r.reason,r.proposals,r.format_failures),("read_scope_denied",2,1))
        self.assertEqual(self.adapter.mock_calls,[])
        self.assertEqual(model.call_count,2)

    def test_sec02f6_extra_fields_and_duplicate_keys_are_not_repairable(self):
        for raw in ('{"action":"stop","grant":{}}','{"action":"stop","action":"stop"}',
                    '{"action":"read_file","path":"../a.py"}','{"action":"create_branch"}'):
            with self.subTest(raw=raw),self.assertRaises(ProposalRejected) as raised:
                proposal(raw)
            self.assertNotIn(str(raised.exception),("proposal_json","proposal_shape"))

    def test_sec02f6_revocation_on_repair_prevents_operation(self):
        replies=iter(["bad JSON",'{"action":"read_file","path":"a.py"}'])
        def model(prompt):
            reply=next(replies)
            if "format_recovery" in prompt:
                self.f.host.control.stop()
            return reply
        r=self.run_loop(model)
        self.assertEqual((r.state,r.reason,r.proposals),("blocked","authority_changed",2))
        self.assertEqual(self.adapter.mock_calls,[])

    def test_sec02f7_cached_reads_do_not_reserve_or_repeat_transport(self):
        read='{"action":"read_file","path":"a.py"}'
        edit='{"action":"commit_files","edits":[{"path":"a.py","mode":"replace","text":"new"}]}'
        replies=iter([read,read,read,edit])
        contexts=[]
        def model(prompt):
            contexts.append(json.loads(prompt.split("Data JSON:\n",1)[1]))
            return next(replies)
        r=self.run_loop(model)
        self.assertEqual((r.state,r.proposals,r.read_cache_hits),("commit_observed",4,2))
        self.assertEqual([x.operation for x in self.calls],["read_file","create_branch","commit_files"])
        self.assertEqual(self.adapter.preflight.call_count,1)
        self.assertEqual(self.calls[-1].edits[0].expected_blob,self.blob)
        self.assertEqual([p["remaining_proposals"] for p in contexts],[10,9,8,7])
        self.assertNotIn("observation_reuse",contexts[1])
        for ctx,remaining in zip(contexts[2:],[1,0]):
            self.assertEqual(ctx["observations"],contexts[1]["observations"])
            self.assertEqual(ctx["observation_reuse"]["reason"],"read_cache_hit")
            self.assertEqual(ctx["observation_reuse"]["remaining_reuses"],remaining)
        with closing(self.f.store.journal._connect()) as db:
            used,raw=db.execute("SELECT used,result FROM mission_gateway_loops").fetchone()
            self.assertEqual(used,4)
            self.assertEqual(json.loads(raw)["read_cache_hits"],2)
            self.assertNotIn(b"old",raw)
        self.assertEqual(len(self.f.ledger.status(self.b.mission_id)),3)

    def test_sec02f7_repeated_read_budget_is_terminal(self):
        model=Mock(return_value='{"action":"read_file","path":"a.py"}')
        r=self.run_loop(model)
        self.assertEqual((r.reason,r.proposals,r.read_cache_hits),("read_repeat_budget",4,2))
        self.assertEqual(model.call_count,4)
        self.assertEqual(self.adapter.preflight.call_count,1)
        self.adapter.execute.assert_not_called()
        self.assertEqual(len(self.f.ledger.status(self.b.mission_id)),1)
        self.assertIsNone(self.run_loop(model))
        self.assertEqual(model.call_count,4)

    def test_sec02f7_outside_scope_after_observation_is_terminal(self):
        model=Mock(side_effect=['{"action":"read_file","path":"a.py"}',
                                '{"action":"read_file","path":"other.py"}'])
        r=self.run_loop(model)
        self.assertEqual((r.reason,r.last_proposal_error,r.proposals,r.read_cache_hits),
                         ("read_scope_denied","read_scope_denied",2,0))
        self.assertEqual(self.adapter.preflight.call_count,1)
        self.adapter.execute.assert_not_called()

    def test_sec02f7_revoked_authority_denies_cache_reuse(self):
        read='{"action":"read_file","path":"a.py"}'
        turns=[]
        def model(prompt):
            turns.append(prompt)
            if len(turns)==2:
                self.f.host.control.stop()
            return read
        r=self.run_loop(model)
        self.assertEqual((r.reason,r.proposals,r.read_cache_hits),("authority_changed",2,0))
        self.assertEqual(self.adapter.preflight.call_count,1)
        self.adapter.execute.assert_not_called()
        self.assertEqual(len(turns),2)

    def test_sec02f7_reuse_and_format_recovery_share_durable_budget(self):
        read='{"action":"read_file","path":"a.py"}'
        model=Mock(side_effect=[read,read,"bad JSON",read,"bad JSON",'{"action":"stop"}'])
        r=self.run_loop(model)
        self.assertEqual((r.state,r.proposals,r.read_cache_hits,r.format_failures),("stopped",6,2,2))
        self.assertEqual(self.adapter.preflight.call_count,1)
        self.adapter.execute.assert_not_called()
        with closing(self.f.store.journal._connect()) as db:
            self.assertEqual(db.execute("SELECT used FROM mission_gateway_loops").fetchone()[0],6)

    def test_replace_without_read_blocked(self):
        r=self.run_loop(lambda _:'{"action":"commit_files","edits":[{"path":"a.py","mode":"replace","text":"x"}]}')
        self.assertEqual(r.reason,"edit_scope_or_missing_read")
        self.assertEqual(self.calls,[])

    def test_duplicate_keys_and_authority_fields_rejected(self):
        for raw in ('{"action":"stop","action":"stop"}','{"action":"stop","grant":{}}',
                    '{"action":"read_file","path":"../a.py"}','{"action":"create_branch"}'):
            with self.subTest(raw=raw),self.assertRaises(ProposalRejected):
                proposal(raw)

    def test_stop_during_proposal_no_operation(self):
        def model(_):
            self.f.host.control.stop()
            return '{"action":"read_file","path":"a.py"}'
        r=self.run_loop(model)
        self.assertEqual((r.state,r.reason,r.proposals),("blocked","authority_changed",1))
        self.assertEqual(self.calls,[])

    def test_interrupted_loop_cannot_resume(self):
        self.assertIsNotNone(self.loop._start(self.b,self.f.policy))
        self.assertEqual(self.loop.recover(),1)
        model=Mock()
        self.assertIsNone(self.run_loop(model))
        model.assert_not_called()

    def test_uncertain_branch_creation_never_commits(self):
        def uncertain(g,raw,facts,*,permitted,begin_submission):
            req=parse_request(raw)
            s=Submission(g.digest(),req.request_id,manifest_digest(asdict(req)),req.operation,
                "R_fixture",None,None,self.b.base_tree,"1"*64)
            self.assertTrue(begin_submission(s))
            return MutationResult("uncertain",s,"mutation_unconfirmed")
        self.adapter.execute.side_effect=uncertain
        r=self.run_loop(lambda _:'{"action":"commit_files","edits":[{"path":"a.py","mode":"create","text":"x"}]}')
        self.assertEqual(r.state,"uncertain")
        self.assertEqual(self.adapter.execute.call_count,1)

    def test_wrong_pinned_tree_denies_before_submission(self):
        def bad(g,raw,facts,*,permitted,begin_submission):
            req=parse_request(raw)
            s=Submission(g.digest(),req.request_id,manifest_digest(asdict(req)),req.operation,
                "R_fixture",None,None,"0"*40,"1"*64)
            self.assertFalse(begin_submission(s))
            return MutationResult("not_submitted",s,"host_reservation_denied")
        self.adapter.execute.side_effect=bad
        r=self.run_loop(lambda _:'{"action":"commit_files","edits":[{"path":"a.py","mode":"create","text":"x"}]}')
        self.assertEqual(r.state,"blocked")
        self.assertEqual(self.f.ledger.status(self.b.mission_id)[0]["state"],"not_submitted")


    def _protected_transport(self):
        from gateway_cwa import GatewayCwaTransport, BrowserlessHTTPClient
        client=object.__new__(BrowserlessHTTPClient)
        return GatewayCwaTransport(client,self.f.store.journal,self.f.host.control),client

    def _protected_send(self, replies, calls, *, before_ack=lambda:None):
        from types import SimpleNamespace
        from uuid import uuid4
        def send(client,prompt,**kw):
            calls.append(prompt)
            self.assertEqual((kw["model"],kw["reasoning_effort"],kw["temporary"],kw["conversation"]),
                             ("gpt-6-2-thinking","high",True,None))
            parent,user,cid,aid=(uuid4().hex for _ in range(4))
            before_ack()
            kw["on_dispatch_identity"](dict(conversation_id=None,parent_message_id=parent,
                user_message_id=user,temporary=True))
            raw=next(replies)
            kw["on_token"](raw)
            kw["on_event"](dict(type="raw_sse_done"))
            return SimpleNamespace(text=raw,submitted_user_message_id=user,
                request=SimpleNamespace(requested_model="gpt-6-2-thinking",sent_model="gpt-6-2-thinking",
                    observed_model="gpt-6-2-thinking",requested_reasoning_effort="high",
                    sent_reasoning_effort="extended",observed_reasoning_effort="extended",
                    temporary=True,is_continuation=False,conversation_id=cid,parent_message_id=parent,
                    has_media=False,handoff_recovery_mode=None),
                conversation=SimpleNamespace(conversation_id=cid,message_id=aid,finish_reason="stop"))
        return send

    def test_protected_cwa_binds_each_paid_developer_step(self):
        from unittest.mock import patch
        from gateway_cwa import BrowserlessHTTPClient
        from cognitive_response_contract import canonical,sha
        transport,client=self._protected_transport()
        replies=iter(('{"action":"read_file","path":"a.py"}',
                      '<escape>{"action":"commit_files","edits":[{"path":"a.py","mode":"replace","text":"new"}]}</escape>'))
        calls=[]
        with patch.object(BrowserlessHTTPClient,"send",self._protected_send(replies,calls)):
            result=self.run_loop(transport)
            self.assertIsNone(self.run_loop(transport))
            # Same binding/step cannot reserve a second transport attempt.
            with self.assertRaises(ValueError):
                transport.developer_turn("different prompt",binding=self.b,step=1,live=lambda:True)
        self.assertEqual((result.state,result.proposals),("commit_observed",2))
        self.assertEqual(len(calls),2)
        self.assertEqual([x.operation for x in self.calls],["read_file","create_branch","commit_files"])
        with closing(self.f.store.journal._connect()) as db:
            rows=db.execute("SELECT id,intent,receipt FROM gateway_cwa_turns ORDER BY rowid").fetchall()
        self.assertEqual(len(rows),2)
        for step,(tid,intent,receipt) in enumerate(rows,1):
            basis=sha(canonical(dict(binding=asdict(self.b),step=step)))
            self.assertEqual(tid,"developer-"+basis)
            self.assertEqual(json.loads(intent)["snapshot_sha256"],basis)
            self.assertEqual(json.loads(intent)["generation"],self.b.grant.generation)
            self.assertIsNotNone(receipt)

    def test_protected_cwa_stop_resume_during_preparation_denies_ack(self):
        from unittest.mock import patch
        from gateway_cwa import BrowserlessHTTPClient
        transport,client=self._protected_transport()
        calls=[]
        def revoke():
            self.f.host.control.stop()
            self.f.host.control.resume()
        with patch.object(BrowserlessHTTPClient,"send",self._protected_send(
                iter(('{"action":"read_file","path":"a.py"}',)),calls,before_ack=revoke)):
            result=self.run_loop(transport)
        self.assertEqual((result.state,result.proposals),("blocked",1))
        self.assertEqual(len(calls),1)
        self.assertEqual(self.calls,[])
        with closing(self.f.store.journal._connect()) as db:
            self.assertEqual(db.execute("SELECT ack,receipt FROM gateway_cwa_turns").fetchone(),(None,None))
