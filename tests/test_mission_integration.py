"""NA-07.6.1 mission integration identity and first checkpoint."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from agent_events import EventJournal
from agent_control import ControlState
from mission_state import MissionStore, MissionPolicy, MissionRejected, parse_request
from mission_admission import AdmissionFacts
from local_codex import WorkState
from github_work import remote_branch_absent, remote_default_base, developer_prompt
from agent_relay import AgentRelay


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.journal = EventJournal(self.root / "events.sqlite3", "bot-5")
        self.store = MissionStore(self.journal, clock=lambda: 10000)
        self.policy = MissionPolicy(frozenset({10}), {"demo":"owner/repo"}, -123, 0, True)
        self.request = parse_request("demo 60 10 3 12 | CLI | tests pass")
        self.facts = AdmissionFacts(True, False, {"status":"idle"})
        self.work = WorkState(str(self.root / "work.json"), event_journal=self.journal)

    def create(self, integrate=True):
        m = self.store.create(self.request,owner_user_id=10,message_id=1,policy=self.policy,
            arm_cognition=True,admission_preview=True,execution_grant=True,
            arm_review=True,integration=integrate)
        self.mid = m["mission_id"]
        return m

    def reserve(self):
        self.store.claim_cognition(self.policy)
        self.store.finish_cognition(self.mid,self.policy,decision={
            "action":"propose_task","reason":"First","task":"Implement CLI"})
        m = self.store.reserve_dispatch(self.policy,self.facts)
        self.branch = m["dispatch"]["branch"]
        self.wid = self.work.start("demo",repository="owner/repo",branch=self.branch,mission_id=self.mid)
        self.store.bind_dispatch(self.mid,self.branch,self.wid)
        return m

    def complete(self,status="completed",verified=True):
        if self.store.latest(self.policy).get("base_required"):
            self.assertTrue(self.store.pin_initial_base(self.mid,self.wid,self.policy,
                base_ref="refs/heads/main",base_sha="b"*40,base_tree="c"*40))
            self.assertTrue(self.store.begin_worker_turn(self.mid,self.wid,self.policy))
            self.store.record_worker_return(self.mid)
            if verified:
                self.assertTrue(self.store.record_lineage(self.mid,self.wid,self.policy,
                    branch=self.branch,identity={"sha":"a"*40,"tree":"d"*40,"parents":["b"*40]}))
        result = {"developer_status":"ready","remote_verified":verified,
                  "repository":"owner/repo","branch":self.branch,"commit_sha":"a"*40}
        self.work.finalize(self.wid,status,1,"done",result=result)
        self.store.finish_dispatch(self.mid,work_status=status)
        self.store.collect_results(self.work.feedback_snapshot)

    def test_branch_identity_reserved_once_and_checkpoint(self):
        m = self.create()
        branch = "agentrelay/bot-5/mission-"+self.mid
        self.assertEqual(m["integration"]["branch"],branch)
        self.assertEqual(m["integration"]["state"],"planned")
        self.assertIsNone(m["integration"]["head_sha"])
        reserved = self.reserve()
        self.assertEqual(reserved["dispatch"]["branch"],branch)
        self.assertEqual(reserved["integration"]["state"],"reserved")
        self.complete()
        m = self.store.latest(self.policy)
        self.assertEqual(m["integration"]["head_sha"],"a"*40)
        self.assertEqual(m["integration"]["event_id"],m["work_result"]["event_id"])
        self.assertEqual(m["integration"]["work_id"],self.wid)
        self.assertEqual(m["integration"]["state"],"observed_head")
        self.assertFalse(m["integration"]["continuation_enabled"])
        self.assertEqual(m["integration"]["initial_base_sha"],"b"*40)
        self.assertEqual(m["integration"]["lineage_state"],"verified")
        self.assertIsNone(self.store.reserve_dispatch(self.policy,self.facts))
        self.assertEqual(self.store.collect_results(self.work.feedback_snapshot),0)
        restarted = MissionStore(self.journal,clock=lambda:10000)
        self.assertEqual(restarted.latest(self.policy)["integration"],m["integration"])

    def test_existing_mode_not_promoted(self):
        self.create(False)
        m = self.reserve()
        self.assertNotIn("integration",m)
        self.complete()
        self.assertNotIn("integration",self.store.latest(self.policy))

    def test_unverified_result_not_head(self):
        self.create()
        self.reserve()
        self.complete("failed",False)
        i = self.store.latest(self.policy)["integration"]
        self.assertEqual(i["state"],"unverified")
        self.assertIsNone(i["head_sha"])

    def test_needs_review_keeps_observed_sha_not_accepted(self):
        self.create()
        self.reserve()
        self.complete("needs_review")
        i = self.store.latest(self.policy)["integration"]
        self.assertEqual(i["state"],"needs_review")
        self.assertEqual(i["head_sha"],"a"*40)
        self.assertFalse(i["continuation_enabled"])

    def test_integration_requires_review(self):
        with self.assertRaises(MissionRejected):
            self.store.create(self.request,owner_user_id=10,message_id=1,policy=self.policy,
                              arm_cognition=True,admission_preview=True,execution_grant=True,
                              integration=True)

    def test_restart_after_reservation_does_not_replay(self):
        self.create()
        self.reserve()
        restarted = MissionStore(self.journal,clock=lambda:10000)
        restarted.recover_dispatch()
        m = restarted.latest(self.policy)
        self.assertEqual(m["dispatch"]["state"],"interrupted")
        self.assertIsNone(m["integration"]["head_sha"])
        self.assertIsNone(restarted.reserve_dispatch(self.policy,self.facts))

    def test_remote_absence_fails_closed(self):
        branch = "agentrelay/bot-5/mission-"+ "b"*32
        origin = Mock(returncode=0,stdout="https://github.com/owner/repo.git\n")
        with patch("github_work.subprocess.run",side_effect=[origin,Mock(returncode=0,stdout="")]) as run:
            self.assertTrue(remote_branch_absent(self.root,"owner/repo",branch))
            self.assertEqual(run.call_args.args[0][-3:],["--heads","origin","refs/heads/"+branch])
        with patch("github_work.subprocess.run",side_effect=[origin,Mock(returncode=0,stdout="a"*40+"\trefs/heads/"+branch)]):
            self.assertFalse(remote_branch_absent(self.root,"owner/repo",branch))
        with patch("github_work.subprocess.run",side_effect=[origin,Mock(returncode=1,stdout="")]):
            with self.assertRaises(RuntimeError):
                remote_branch_absent(self.root,"owner/repo",branch)
        with patch("github_work.subprocess.run",side_effect=[origin,Mock(returncode=0,stdout="malformed")]):
            with self.assertRaises(ValueError):
                remote_branch_absent(self.root,"owner/repo",branch)
        with patch("github_work.subprocess.run",return_value=Mock(returncode=0,stdout="https://github.com/other/repo")):
            with self.assertRaises(ValueError):
                remote_branch_absent(self.root,"owner/repo",branch)

    def test_fresh_developer_prompt_does_not_adopt(self):
        p = developer_prompt("CLI",repo="owner/repo",work_id=1,branch="agentrelay/bot-5/mission-x",fresh_branch=True)
        self.assertIn("If this branch already exists, return blocked",p)
        self.assertNotIn("continue it without replacing",p)
        old = developer_prompt("CLI",repo="owner/repo",work_id=1)
        self.assertIn("continue it without replacing",old)

    def test_host_dispatch_passes_exact_mission_branch(self):
        m = self.create()
        self.store.claim_cognition(self.policy)
        self.store.finish_cognition(self.mid,self.policy,decision={
            "action":"propose_task","reason":"First","task":"Implement CLI"})
        host = Mock()
        host.config.mission_execution_enabled = True
        host.control = ControlState(str(self.root/"control.json"))
        host._shutdown.is_set.return_value = False
        host._run_permitted.return_value = True
        host._mission_policy.return_value = self.policy
        host.missions,host.work = self.store,self.work
        host.progress = None
        import threading
        host._native_worker_lock = threading.Lock()
        host._start_managed_thread.side_effect = lambda t:(t.start(),t.join(5))
        def complete(payload,generation,**kw):
            self.work.finalize(payload[0],"completed",1,"done")
        host._run_github_work.side_effect = complete
        AgentRelay._tick_mission_dispatch(host)
        AgentRelay._tick_mission_dispatch(host)
        self.assertEqual(host._run_github_work.call_count,1)
        self.assertEqual(host._run_github_work.call_args.kwargs["branch"],m["integration"]["branch"])
        self.assertTrue(host._run_github_work.call_args.kwargs["fresh_branch"])

    def test_host_existing_branch_blocks_before_developer(self):
        self.create()
        self.reserve()
        host = Mock()
        host.missions,host.work = self.store,self.work
        host._run_permitted.return_value = True
        host._mission_policy.return_value = self.policy
        host.work_repos = {"demo":"owner/repo"}
        host.work_projects = {"demo":self.root}
        host._verification_capabilities.return_value = {}
        host.progress = None
        host.config.chat_id = -123
        with patch("agent_relay.remote_branch_absent",return_value=False):
            AgentRelay._run_github_work(host,(self.wid,"demo","CLI"),0,branch=self.branch,
                human_request="CLI",delegation="direct",mission_id=self.mid,fresh_branch=True)
        self.assertEqual(self.work.feedback_snapshot(self.wid)["status"],"failed")
        host._background.run.assert_not_called()
        self.assertEqual(self.store.latest(self.policy)["worker_turns"][0]["state"],"reserved")


    def test_pin_once_before_invocation_and_lineage_once(self):
        self.create()
        self.reserve()
        self.assertFalse(self.store.begin_worker_turn(self.mid,self.wid,self.policy))
        self.assertFalse(self.store.pin_initial_base(self.mid,self.wid+1,self.policy,
            base_ref="refs/heads/main",base_sha="b"*40,base_tree="c"*40))
        self.assertTrue(self.store.pin_initial_base(self.mid,self.wid,self.policy,
            base_ref="refs/heads/main",base_sha="b"*40,base_tree="c"*40))
        self.assertFalse(self.store.pin_initial_base(self.mid,self.wid,self.policy,
            base_ref="refs/heads/main",base_sha="e"*40,base_tree="f"*40))
        self.assertTrue(self.store.begin_worker_turn(self.mid,self.wid,self.policy))
        self.assertFalse(self.store.record_lineage(self.mid,self.wid,self.policy,branch=self.branch,
            identity={"sha":"a"*40,"tree":"d"*40,"parents":["b"*40]}))
        self.store.record_worker_return(self.mid)
        for identity in (
            {"sha":"a"*40,"tree":"d"*40,"parents":["e"*40]},
            {"sha":"a"*40,"tree":"d"*40,"parents":["b"*40,"e"*40]},
            {"sha":"a"*40,"tree":"c"*40,"parents":["b"*40]},
            {"sha":"b"*40,"tree":"d"*40,"parents":["b"*40]},
        ):
            self.assertFalse(self.store.record_lineage(self.mid,self.wid,self.policy,
                branch=self.branch,identity=identity))
        good = {"sha":"a"*40,"tree":"d"*40,"parents":["b"*40]}
        self.assertFalse(self.store.record_lineage(self.mid,self.wid,self.policy,branch="other",identity=good))
        self.assertTrue(self.store.record_lineage(self.mid,self.wid,self.policy,branch=self.branch,identity=good))
        self.assertFalse(self.store.record_lineage(self.mid,self.wid,self.policy,branch=self.branch,identity=good))
        self.work.finalize(self.wid,"completed",1,"done",result={
            "developer_status":"ready","remote_verified":True,
            "repository":"owner/repo","branch":self.branch,"commit_sha":"a"*40})
        self.store.finish_dispatch(self.mid,work_status="completed")
        self.store.collect_results(self.work.feedback_snapshot)
        m = self.store.latest(self.policy)
        self.assertEqual(m["work_result"]["lineage_status"],"verified")
        self.assertEqual(m["integration"]["lineage"][0]["parent_sha"],"b"*40)
        self.assertEqual(m["integration"]["lineage_state"],"verified")

    def test_terminal_sha_without_lineage_cannot_advance(self):
        self.create()
        self.reserve()
        self.work.finalize(self.wid,"completed",1,"done",result={
            "developer_status":"ready","remote_verified":True,
            "repository":"owner/repo","branch":self.branch,"commit_sha":"a"*40})
        self.store.finish_dispatch(self.mid,work_status="completed")
        self.store.collect_results(self.work.feedback_snapshot)
        m = self.store.latest(self.policy)
        self.assertEqual(m["work_result"]["lineage_status"],"unverified")
        self.assertEqual(m["integration"]["state"],"unverified")
        self.assertIsNone(m["integration"]["head_sha"])

    def test_legacy_grant_not_retroactively_pinned(self):
        import json
        from contextlib import closing
        self.create()
        # Simulate the exact older schema: no base_required or worker_authority key.
        with closing(self.journal._connect()) as db, db:
            grant = json.loads(db.execute("SELECT grant_body FROM missions WHERE mission_id=?",(self.mid,)).fetchone()[0])
            del grant["base_required"]
            del grant["worker_authority"]
            db.execute("UPDATE missions SET grant_body=? WHERE mission_id=?",(json.dumps(grant),self.mid))
        self.reserve()
        self.assertFalse(self.store.pin_initial_base(self.mid,self.wid,self.policy,
            base_ref="refs/heads/main",base_sha="b"*40,base_tree="c"*40))
        self.complete()
        m = self.store.latest(self.policy)
        self.assertIsNone(m["integration"]["initial_base_sha"])
        self.assertEqual(m["integration"]["lineage_state"],"legacy_unpinned")
        self.assertEqual(m["integration"]["head_sha"],"a"*40)

    def test_default_ref_is_remote_not_local(self):
        origin = Mock(returncode=0,stdout="https://github.com/owner/repo.git\n")
        with patch("github_work.subprocess.run",side_effect=[
            origin,Mock(returncode=0,stdout="ref: refs/heads/trunk\tHEAD\n"+"b"*40+"\tHEAD\n")
        ]) as run:
            self.assertEqual(remote_default_base(self.root,"owner/repo"),("refs/heads/trunk","b"*40))
            self.assertEqual(run.call_args.args[0][-4:],["ls-remote","--symref","origin","HEAD"])
        for raw in ("", "b"*40+"\tHEAD", "ref: refs/heads/main\tHEAD\nbad\tHEAD",
                    "ref: refs/heads/main\tHEAD\n"+"b"*40+"\tHEAD\nextra"):
            with patch("github_work.subprocess.run",side_effect=[origin,Mock(returncode=0,stdout=raw)]):
                with self.assertRaises(ValueError):
                    remote_default_base(self.root,"owner/repo")

    def test_prompt_pins_exact_parent(self):
        p = developer_prompt("CLI",repo="owner/repo",work_id=1,branch="agentrelay/mission-x",
                             fresh_branch=True,pinned_base_sha="b"*40)
        self.assertIn("sole parent",p)
        self.assertIn('"pinned_base_sha": "'+"b"*40+'"',p)
        with self.assertRaises(ValueError):
            developer_prompt("CLI",repo="owner/repo",work_id=1,pinned_base_sha="b"*40)

    def test_host_rejects_wrong_parent_before_checkpoint_or_tests(self):
        self.create()
        self.reserve()
        host = Mock()
        host.missions,host.work = self.store,self.work
        host.control = ControlState(str(self.root/"control.json"))
        host._run_permitted.return_value = True
        host._mission_policy.return_value = self.policy
        host.work_repos = {"demo":"owner/repo"}
        host.work_projects = {"demo":self.root}
        host._verification_capabilities.return_value = {}
        host.progress = None
        host.config.chat_id = -123
        host.config.work_max_rounds = 3
        host._background.run.return_value = Mock(status="ready",branch=self.branch,commit_sha="a"*40)
        with patch("agent_relay.remote_branch_absent",return_value=True), \
             patch("agent_relay.remote_default_base",return_value=("refs/heads/main","b"*40)), \
             patch("agent_relay.read_commit_identity",side_effect=[
                 {"sha":"b"*40,"tree":"c"*40,"parents":[]},
                 {"sha":"a"*40,"tree":"d"*40,"parents":["e"*40]}]), \
             patch("agent_relay.verify_remote_branch",return_value=True), \
             patch("agent_relay.run_local_tests") as tests:
            AgentRelay._run_github_work(host,(self.wid,"demo","CLI"),0,branch=self.branch,
                human_request="CLI",delegation="direct",mission_id=self.mid,fresh_branch=True)
        self.assertEqual(host._background.run.call_args.kwargs["pinned_base_sha"],"b"*40)
        self.assertEqual(self.work.feedback_snapshot(self.wid)["status"],"failed")
        self.assertNotIn("result",self.work.feedback_snapshot(self.wid))
        tests.assert_not_called()
        self.assertEqual(self.store.latest(self.policy)["integration"]["lineage"],[])
