"""NA-08.9.1: offline multi-node scenarios. Known gaps are characterization,
not acceptance of the desired future liveness property.
"""
import base64
from contextlib import closing
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from collaboration_protocol import encode, decode, message, ProtocolError, manifest_digest
from collaboration_cognition import prompt_for
import collaboration_tasks as tasks
from simulation_lab import SimulationLab, THREAD, OTHER, REPO, ACCOUNTS, WORK, propose, accept, ignore


class SimulationTests(unittest.TestCase):
    def lab(self):
        tmp = tempfile.TemporaryDirectory(prefix="agentrelay-scenario-")
        self.addCleanup(tmp.cleanup)
        return SimulationLab(Path(tmp.name))

    def test_n01_exact_agreement_and_one_reservation_per_node(self):
        lab = self.lab()
        lab.agree()
        a,b = lab.a,lab.b
        self.assertEqual(a.plan()["state"],"accepted")
        self.assertEqual(b.plan()["state"],"accepted")
        self.assertEqual(a.plan()["plan"],b.plan()["plan"])
        for node,path in ((a,"a.py"),(b,"b.py")):
            claim = node.claim_launch()
            self.assertEqual(claim["origin"]["paths"],[path])
            self.assertEqual(claim["origin"]["manifest_sha256"],manifest_digest(lab.manifest))
            self.assertEqual(claim["origin"]["actor"],node.actor)
            self.assertIsNone(node.claim_launch())
        self.assertNotEqual(a.store.path,b.store.path)
        self.assertTrue(all(c["isolated"] for n in (a,b) for c in n.calls))
        self.assertIn("native_reservation",lab.jsonl())

    def test_n02_invalid_then_valid_recovery(self):
        lab = self.lab()
        lab.join()
        a,b = lab.a,lab.b
        a.queue("not JSON",propose)
        self.assertTrue(a.cognize())
        self.assertEqual(a.last_turn()["state"],"format_failed")
        self.assertEqual(a.store.pending(),[])
        self.assertTrue(a.cognize())
        self.assertEqual(a.last_turn()["state"],"propose_task")
        self.assertEqual(a.calls[1]["recovery"]["attempt"],1)
        self.assertEqual(a.calls[0]["manifest_sha256"],a.calls[1]["manifest_sha256"])
        self.assertEqual(a.calls[0]["remaining"]-1,a.calls[1]["remaining"])
        self.assertEqual(a.calls[0]["capabilities"],a.calls[1]["capabilities"])
        self.assertNotEqual(a.calls[0]["conversation_id"],a.calls[1]["conversation_id"])
        lab.transfer(a,b)
        lab.accept()
        self.assertEqual(a.session()["used"],2)
        self.assertIsNotNone(a.claim_launch())

    def test_n03_bounded_invalid_and_actionable_ignore(self):
        for reply in ("bad JSON",ignore):
            with self.subTest(reply=str(reply)):
                lab = self.lab()
                lab.join()
                a = lab.a
                a.queue(reply,reply,reply)
                for _ in range(3):
                    self.assertTrue(a.cognize())
                self.assertFalse(a.cognize())
                self.assertEqual(a.session()["used"],3)
                self.assertIn("Recovery: blocked",a.session()["diagnostics"])
                self.assertIsNone(a.claim_launch())
                self.assertEqual(a.store.pending(),[])

    def test_n03_original_budget_is_a_hard_ceiling(self):
        lab = self.lab()
        lab.join(turns=1)
        a = lab.a
        a.queue("invalid")
        self.assertTrue(a.cognize())
        self.assertFalse(a.cognize())
        self.assertEqual(a.session()["used"],1)
        self.assertEqual(a.session()["state"],"exhausted")

    def test_n04_restart_pending_and_claimed(self):
        for claimed in (False,True):
            with self.subTest(claimed=claimed):
                lab = self.lab()
                lab.join()
                a = lab.a
                a.queue("bad")
                self.assertTrue(a.cognize())
                if claimed:
                    self.assertIsNotNone(a.dialogues.claim(a.generation,owners=a.owners,
                        shared_work_enabled=True,shared_integration_enabled=True))
                a.restart()
                if claimed:
                    self.assertFalse(a.cognize())
                    self.assertIn("interrupted",a.session()["diagnostics"])
                    self.assertEqual(a.store.pending(),[])
                else:
                    a.queue(propose)
                    self.assertTrue(a.cognize())
                    self.assertEqual(a.store.pending()[0]["type"],"shared.plan.proposed")

    def test_n05_duplicate_spoof_wrong_recipient_tampered_manifest(self):
        lab = self.lab()
        m = lab.offer()
        a,b = lab.a,lab.b
        e = a.store.pending()[0]
        lab.github.inject(THREAD,e,author=ACCOUNTS[b.actor])
        wrong = message(a.actor,"another",REPO,"wrong recipient")
        lab.github.inject(THREAD,wrong)
        tampered = deepcopy(e)
        tampered["payload"]["manifest"]["goal"] = "different"
        raw = base64.urlsafe_b64encode(encode(tampered)).decode("ascii")
        lab.github.inject(THREAD,author=ACCOUNTS[a.actor],body="fake\n\n<!-- agentrelay-v1:"+raw+" -->")
        self.assertEqual(b.sync(),[])
        b.admit()
        self.assertIsNone(b.session())
        lab.transfer(a,b)
        joined, = b.store.pending()
        self.assertEqual(joined["type"],"shared.mission.joined")
        lab.github.inject(THREAD,e)  # same event ID, separate comment ID
        self.assertEqual(b.sync(),[])  # also publishes the pending join
        b.admit()
        self.assertEqual(b.session()["id"],m["mission_id"])
        self.assertEqual(b.store.delivery_status()["pending"],0)
        self.assertEqual(lab.github.posts[joined["event_id"]],1)
        with closing(b.store.connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM shared_sessions").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT count(*) FROM events WHERE direction='out'").fetchone()[0],1)
        lab.transfer(b,a)
        self.assertEqual(lab.github.posts[joined["event_id"]],1)
        lab.propose()
        plan_event = a.plan()["plan"]
        lab.accept()
        self.assertEqual(a.plan()["plan"],plan_event)
        self.assertIsNotNone(b.claim_launch())
        self.assertIsNone(b.claim_launch())

    def test_n06_stop_and_expiry_during_cognition(self):
        for stop in (True,False):
            with self.subTest(stop=stop):
                lab = self.lab()
                lab.join()
                a = lab.a
                def interrupted(data):
                    if stop:
                        a.control.stop()
                    else:
                        lab.advance(1801)
                    return propose(data)
                a.queue(interrupted)
                self.assertTrue(a.cognize())
                self.assertEqual(a.last_turn()["state"],"discarded")
                self.assertEqual(a.store.pending(),[])
                self.assertIsNone(a.claim_launch())
                self.assertFalse(a.cognize())

    def test_n07_wrong_digest_and_outside_paths(self):
        lab = self.lab()
        lab.join()
        a,b = lab.a,lab.b
        def bad_paths(data):
            d = propose(data)
            d["tasks"][1]["paths"] = ["outside.py"]
            return d
        a.queue(bad_paths,propose)
        self.assertTrue(a.cognize())
        self.assertEqual(a.last_turn()["state"],"plan_rejected_by_host")
        self.assertIsNone(a.claim_launch())
        self.assertTrue(a.cognize())
        lab.transfer(a,b)
        def bad_digest(data):
            d = accept(data)
            d["plan_sha256"] = "0"*64
            return d
        b.queue(bad_digest)
        self.assertTrue(b.cognize())
        self.assertEqual(b.last_turn()["state"],"plan_rejected_by_host")
        self.assertIsNone(b.claim_launch())
        self.assertIsNone(a.claim_launch())
        self.assertEqual(b.store.pending(),[])

    def test_n08_blocked_and_waiting_projection_preserves_lock(self):
        lab = self.lab()
        lab.join()
        a,b = lab.a,lab.b
        a.queue(ignore,ignore,ignore)
        b.queue(ignore)
        for _ in range(3):
            self.assertTrue(a.cognize())
        self.assertTrue(b.cognize())
        for _ in range(2):
            lab.advance(10)
            self.assertFalse(a.tick())
            self.assertFalse(b.tick())
        # Local dialogue locks remain until explicit closure or expiry;
        # negotiation projection distinguishes the actual local situation.
        self.assertEqual(a.session()["state"],"active")
        self.assertEqual(b.session()["state"],"active")
        self.assertEqual(a.session()["negotiation"]["state"],"blocked")
        self.assertEqual(b.session()["negotiation"]["reason"],"awaiting_plan")
        self.assertEqual(a.session()["negotiation"]["deadline"],lab.manifest["deadline"])
        self.assertIn("Recovery: blocked",a.session()["diagnostics"])
        with self.assertRaisesRegex(ProtocolError,"shared_dialogue_busy"):
            from collaboration_shared import start
            start(a.dialogues,b.actor,THREAD,10,4,"New objective",["Check"],
                  owner=a.owner,generation=a.generation,message_id=124)

    def test_n08_peer_offline_until_expiry(self):
        lab = self.lab()
        lab.offer()
        lab.github.offline.add(lab.b.actor)
        lab.a.sync()
        self.assertEqual(lab.b.sync(),[])
        self.assertFalse(lab.a.cognize())
        self.assertEqual(lab.a.session()["state"],"awaiting_join")
        self.assertEqual(lab.a.session()["negotiation"]["reason"],"awaiting_join")
        self.assertEqual(lab.a.session()["negotiation"]["deadline"],lab.manifest["deadline"])
        lab.advance(1801)
        self.assertFalse(lab.a.cognize())
        self.assertEqual(lab.a.session()["state"],"expired")
        self.assertEqual(lab.a.session()["negotiation"]["state"],"expired")

    def test_n08_quiet_wake_advances_plan_after_restart(self):
        lab=self.lab()
        lab.join()
        a,b=lab.a,lab.b
        a.queue(dict(action="reply",text="Discussing the plan"))
        self.assertTrue(a.cognize())
        self.assertEqual(a.session()["negotiation"]["reason"],"thread_outbox_pending")
        lab.transfer(a,b)
        self.assertFalse(a.cognize())  # arm timer only after delivery
        due=a.session()["negotiation"]["next_check_at"]
        self.assertEqual(due,lab.now+60)
        lab.advance(30)
        a.restart()
        self.assertFalse(a.cognize())
        self.assertEqual(a.session()["negotiation"]["next_check_at"],due)
        lab.advance(30)
        a.queue(propose)
        self.assertTrue(a.cognize())
        self.assertEqual(a.calls[-1]["trigger"],"negotiation_quiet_wake")
        self.assertEqual(a.session()["used"],2)
        self.assertEqual(a.session()["negotiation"]["wakes"],1)
        lab.transfer(a,b)
        lab.accept()
        self.assertEqual(a.session()["negotiation"]["state"],"handed_off")
        self.assertIsNotNone(a.claim_launch())
        self.assertIsNone(a.claim_launch())
        self.assertFalse(a.cognize())

    def test_n08_quiet_wake_once_even_if_prose_continues(self):
        lab=self.lab()
        lab.join()
        a=lab.a
        a.queue(dict(action="reply",text="Discuss"),dict(action="reply",text="More discussion"))
        self.assertTrue(a.cognize())
        a.sync()
        self.assertFalse(a.cognize())
        lab.advance(60)
        self.assertTrue(a.cognize())
        a.sync()
        lab.advance(300)
        a.restart()
        self.assertFalse(a.cognize())
        self.assertEqual(a.session()["negotiation"]["reason"],"quiet_wake_exhausted")
        self.assertEqual(a.session()["used"],2)

    def test_n08_quiet_wake_not_armed_for_ambiguous_delivery_or_stop(self):
        lab=self.lab()
        lab.join()
        a=lab.a
        a.queue(dict(action="reply",text="Discuss"))
        self.assertTrue(a.cognize())
        lab.github.fault[a.actor]="before"
        a.sync()
        self.assertFalse(a.cognize())
        self.assertEqual(a.session()["negotiation"]["state"],"reconciliation_required")
        lab.advance(120)
        self.assertFalse(a.cognize())
        a.control.stop()
        self.assertFalse(a.cognize())
        self.assertEqual(a.session()["negotiation"]["state"],"revoked")
        self.assertEqual(len(a.calls),1)

    def test_n08_quiet_wake_does_not_override_budget_or_expiry(self):
        for turns,delay in ((1,60),(12,1801)):
            with self.subTest(turns=turns):
                lab=self.lab()
                lab.join(turns=turns)
                a=lab.a
                a.queue(dict(action="reply",text="Discuss"))
                self.assertTrue(a.cognize())
                a.sync()
                self.assertFalse(a.cognize())
                lab.advance(delay)
                self.assertFalse(a.cognize())
                self.assertEqual(a.session()["used"],1)
                self.assertEqual(a.session()["negotiation"]["state"],"blocked" if turns==1 else "expired")

    def test_n08_quiet_wake_claim_interrupted_never_replayed(self):
        lab=self.lab()
        lab.join()
        a=lab.a
        a.queue(dict(action="reply",text="Discuss"))
        self.assertTrue(a.cognize())
        a.sync()
        self.assertFalse(a.cognize())
        lab.advance(60)
        claim=a.dialogues.claim(a.generation,owners=a.owners,shared_work_enabled=True,
                                 shared_integration_enabled=True)
        self.assertEqual(claim["trigger"],"negotiation_quiet_wake")
        a.restart()
        self.assertFalse(a.cognize())
        self.assertEqual(a.session()["negotiation"]["reason"],"interrupted")
        self.assertEqual(a.session()["negotiation"]["wakes"],1)

    def test_n09_independent_route_progress_and_same_route_fifo(self):
        lab = self.lab()
        a,b = lab.a,lab.b
        first = a.store.say(a.peer,REPO,"first",thread=THREAD)
        dependent = a.store.say(a.peer,REPO,"same route",thread=THREAD)
        later = a.store.say(a.peer,REPO,"independent",thread=OTHER)
        last = a.store.say(a.peer,REPO,"independent next",thread=OTHER)
        lab.github.fault[a.actor] = "before"
        a.sync()
        a.restart()
        self.assertFalse(a.store.claim_github_post(dependent["event_id"]))
        from collaboration_runtime import command
        diagnostic=command(a.store,"status","")
        self.assertIn(f"Lane {THREAD} · reconciliation_required · queued=2 · head={first['event_id']}",diagnostic)
        self.assertIn(f"Lane {OTHER} · queued · queued=2 · head={later['event_id']}",diagnostic)
        a.sync()
        self.assertEqual(lab.github.posts[later["event_id"]],1)
        self.assertEqual(lab.github.posts[last["event_id"]],0)
        self.assertEqual(b.sync(),[later])
        a.sync()
        self.assertEqual(b.sync(),[last])
        for _ in range(3):
            lab.advance(10)
            a.sync()
        self.assertEqual(lab.github.posts[first["event_id"]],1)
        self.assertEqual(lab.github.posts[dependent["event_id"]],0)
        self.assertEqual(a.store.delivery_status(),dict(pending=2,reconciliation_required=1))
        self.assertEqual(a.store.pending()[0],first)
        # A delayed remote observation resolves the ambiguous head.
        # This is injected transport evidence, not an authorized retry.
        lab.github.inject(THREAD,first)
        a.sync()
        self.assertEqual(lab.github.posts[dependent["event_id"]],0)
        self.assertEqual(b.sync(),[first])
        a.sync()
        self.assertEqual(b.sync(),[dependent])
        self.assertEqual(lab.github.posts[first["event_id"]],1)
        self.assertEqual(lab.github.posts[dependent["event_id"]],1)
        self.assertEqual(a.store.delivery_status(),dict(pending=0,reconciliation_required=0))

    def test_n09_two_uncertain_heads_reconcile_in_one_scan(self):
        lab = self.lab()
        a,b = lab.a,lab.b
        first = a.store.say(a.peer,REPO,"first",thread=THREAD)
        second = a.store.say(a.peer,REPO,"second",thread=OTHER)
        lab.github.fault[a.actor] = "before"
        a.sync()
        lab.github.fault[a.actor] = "before"
        a.sync()
        a.restart()
        self.assertEqual(a.store.delivery_status(),dict(pending=2,reconciliation_required=2))
        lab.github.inject(THREAD,first)
        lab.github.inject(OTHER,second)
        a.sync()
        self.assertEqual(a.store.delivery_status(),dict(pending=0,reconciliation_required=0))
        self.assertEqual(lab.github.posts[first["event_id"]],1)
        self.assertEqual(lab.github.posts[second["event_id"]],1)
        self.assertEqual({e["event_id"] for e in b.sync()},{first["event_id"],second["event_id"]})
        self.assertEqual(b.sync(),[])

    def test_n09_wrong_route_observation_cannot_unlock_head(self):
        lab = self.lab()
        a = lab.a
        first = a.store.say(a.peer,REPO,"first",thread=THREAD)
        second = a.store.say(a.peer,REPO,"second",thread=OTHER)
        lab.github.fault[a.actor] = "before"
        a.sync()
        lab.github.inject(OTHER,first)
        with self.assertRaisesRegex(ProtocolError,"github_outgoing_identity_conflict"):
            a.sync()
        self.assertEqual(a.store.delivery_status(),dict(pending=2,reconciliation_required=1))
        self.assertEqual(lab.github.posts[first["event_id"]],1)
        self.assertEqual(lab.github.posts[second["event_id"]],0)

    def test_n09_denied_head_cannot_skip_same_thread_or_bypass_stop(self):
        lab = self.lab()
        a = lab.a
        first = a.store.say(a.peer,REPO,"first",thread=THREAD)
        dependent = a.store.say(a.peer,REPO,"same route",thread=THREAD)
        other = a.store.say(a.peer,REPO,"other",thread=OTHER)
        from collaboration_github import sync_github
        gen=a.generation
        sync_github(a.store,a.client,permitted=lambda:a.control.permits(gen),
                    before_post=lambda eid:eid!=first["event_id"])
        self.assertEqual(lab.github.posts[other["event_id"]],1)
        self.assertEqual(lab.github.posts[first["event_id"]],0)
        self.assertEqual(lab.github.posts[dependent["event_id"]],0)
        a.control.stop()
        a.sync()
        self.assertEqual(lab.github.posts[first["event_id"]],0)
        self.assertEqual(lab.github.posts[dependent["event_id"]],0)
        self.assertEqual(a.store.delivery_status(),dict(pending=2,reconciliation_required=0))

    def test_n10_response_loss_reconciles_without_repost(self):
        lab = self.lab()
        a,b = lab.a,lab.b
        e = a.store.say(a.peer,REPO,"delivered",thread=THREAD)
        lab.github.fault[a.actor] = "after"
        a.sync()
        self.assertEqual(a.store.delivery_status()["reconciliation_required"],1)
        a.restart()
        self.assertEqual(b.sync(),[e])
        a.sync()
        self.assertEqual(a.store.delivery_status()["pending"],0)
        self.assertEqual(lab.github.posts[e["event_id"]],1)
        self.assertEqual(b.sync(),[])

    def test_n11_reservation_restart_and_exact_origin_reconciliation(self):
        lab = self.lab()
        lab.agree()
        a = lab.a
        claim = a.claim_launch()
        a.restart()
        self.assertIsNone(a.claim_launch())
        def observe(value):
            tasks.observe(a.dialogues,lambda origin:value,a.generation,a.owners)
        observe(None)
        self.assertEqual(a.plan()["launch"],"claimed")
        self.assertIsNone(a.plan()["mission_id"])
        # Controlled native observation, not a real NA-07 execution.
        fixture = dict(shared_origin=deepcopy(claim["origin"]),owner_user_id=a.owner,
                       mission_id="1"*32,repository=REPO,status="active")
        wrong = deepcopy(fixture)
        wrong["shared_origin"]["paths"] = ["wrong.py"]
        observe(wrong)
        self.assertEqual(a.plan()["launch"],"claimed")
        observe(fixture)
        observe(fixture)
        self.assertEqual(a.plan()["launch"],"launched")
        self.assertEqual(a.plan()["mission_id"],fixture["mission_id"])
        self.assertIsNone(a.plan()["result"])
        self.assertIsNone(a.claim_launch())

    def test_n12_stale_repair_fixture_after_accepted_plan(self):
        lab = self.lab()
        lab.join()
        a = lab.a
        a.queue("bad",propose)
        self.assertTrue(a.cognize())
        with closing(a.store.connect()) as db:
            old = db.execute("SELECT * FROM negotiation_recovery").fetchone()
        self.assertTrue(a.cognize())
        lab.transfer(a,lab.b)
        lab.accept()
        self.assertEqual(a.plan()["state"],"accepted")
        first = a.claim_launch()
        self.assertIsNotNone(first)
        # Deliberate stale-state fault injection. This is not a normal
        # transition, and does not authorize an effect.
        with closing(a.store.connect()) as db,db:
            db.execute("INSERT OR REPLACE INTO negotiation_recovery VALUES (?,?,?,?,?,?)",old)
        a.restart()
        self.assertFalse(a.cognize())
        self.assertEqual(a.plan()["state"],"accepted")
        self.assertIn("recovery_context_changed",a.session()["diagnostics"])
        self.assertIsNone(a.claim_launch())

    def test_n13_prompt_projection_is_pure(self):
        lab = self.lab()
        lab.join()
        b = lab.b
        b.queue(ignore)
        self.assertTrue(b.cognize())  # consume initial trigger without plan
        lab.propose()
        claim = b.dialogues.claim(b.generation,owners=b.owners,
            shared_work_enabled=True,shared_integration_enabled=True)
        self.assertEqual(claim["trigger"],"shared.plan.proposed")
        self.assertIn("accept_task",claim["capabilities"])
        before = encode(claim)
        first = prompt_for(claim,b.actor)
        second = prompt_for(claim,b.actor)
        self.assertEqual(encode(claim),before)
        self.assertEqual(first,second)
        import json
        data = json.loads(first.rsplit("Data JSON:\n",1)[1])
        self.assertEqual(data["plan"]["plan_sha256"],manifest_digest(claim["plan"]["plan"]))
        self.assertNotIn("plan_sha256",claim["plan"])

    def test_n13_participant_recovery_exact_plan_after_restart(self):
        for initial in (True,False):
            for bad_digest in (True,False):
                with self.subTest(initial=initial,bad_digest=bad_digest):
                    lab = self.lab()
                    lab.join()
                    a,b = lab.a,lab.b
                    if not initial:
                        b.queue(ignore)
                        self.assertTrue(b.cognize())
                    lab.propose()
                    def wrong(data):
                        d = accept(data)
                        d["plan_sha256"] = "0"*64
                        return d
                    before_used = b.session()["used"]
                    expected = deepcopy(b.plan())
                    b.queue(wrong if bad_digest else "bad JSON")
                    self.assertTrue(b.cognize())
                    failed = b.last_turn()
                    self.assertEqual(failed["state"],"plan_rejected_by_host" if bad_digest else "format_failed")
                    self.assertEqual(b.plan(),expected)
                    self.assertIsNone(b.claim_launch())
                    self.assertIsNone(a.claim_launch())
                    with closing(b.store.connect()) as db:
                        snapshot,state = db.execute("SELECT snapshot,state FROM negotiation_recovery").fetchone()
                    self.assertEqual(state,"pending")
                    self.assertEqual(decode(snapshot)["plan"],expected)
                    self.assertEqual(decode(snapshot)["trigger_id"],failed["event_id"])
                    b.restart()
                    b.queue(accept)
                    self.assertTrue(b.cognize())
                    call = b.calls[-1]
                    self.assertEqual(call["recovery"]["root_id"],failed["event_id"])
                    self.assertEqual(call["recovery"]["attempt"],1)
                    self.assertEqual(call["plan_sha256"],manifest_digest(expected["plan"]))
                    self.assertEqual(b.session()["used"],before_used+2)
                    self.assertEqual(b.last_turn()["state"],"accept_task")
                    self.assertIn("Recovery: done",b.session()["diagnostics"])
                    self.assertIsNone(b.claim_launch())  # acceptance not yet published
                    lab.transfer(b,a)
                    self.assertEqual(a.plan()["plan"],expected["plan"])
                    self.assertEqual(b.plan()["plan"],expected["plan"])
                    for node in (a,b):
                        self.assertEqual(node.plan()["state"],"accepted")
                        self.assertIsNotNone(node.claim_launch())
                        self.assertIsNone(node.claim_launch())
                        self.assertFalse(node.cognize())

    def test_n13_recovery_denied_when_current_plan_context_changes(self):
        lab = self.lab()
        lab.join()
        b = lab.b
        b.queue(ignore)
        self.assertTrue(b.cognize())
        lab.propose()
        b.queue("bad JSON")
        self.assertTrue(b.cognize())
        # Simulate current work policy being disabled. No other event remains
        # unconsumed; this must not run the pending correction.
        self.assertFalse(b.cognize(work=False))
        self.assertIn("recovery_context_changed",b.session()["diagnostics"])
        self.assertEqual(b.plan()["state"],"proposed")
        self.assertIsNone(b.claim_launch())
        self.assertFalse(b.cognize())
