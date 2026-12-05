"""Existing Host verification pipeline, simulated transport."""
from unittest.mock import Mock,patch
from unittest import TestCase
from agent_relay import AgentRelay
from agent_control import ControlState
from github_work import DeveloperReport
from gateway_runtime import GatewayRuntime,RoutedResult
from mission_gateway_loop import LoopResult
import test_mission_integration as integration
import test_mission_gateway as shared


class GatewayRuntimeTests(TestCase):
    def setUp(self):
        self.f=shared.MissionGatewayTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.loop=Mock(bridge=self.f.bridge)
        self.route=GatewayRuntime(self.f.bridge,self.loop,Mock(),Mock(),{"demo":(self.f.policy.projects["demo"],55)})

    def execute(self):
        return self.route.execute(project="demo",repository=self.f.policy.projects["demo"],
            mission_id=self.f.mid,work_id=self.f.wid,branch=self.f.branch,base_sha="b"*40,
            policy_reader=lambda:self.f.policy)

    def test_real_binding_and_blocked_result(self):
        self.loop.run.return_value=LoopResult("stopped","model_stop",1)
        result=self.execute()
        self.assertEqual(result.report.status,"blocked")
        self.assertEqual(result.reason,"model_stop")
        self.assertIn("model_stop",result.report.summary)
        self.assertFalse(self.f.store.begin_worker_turn(self.f.mid,self.f.wid,self.f.policy))
        self.loop.run.assert_called_once()
        with self.assertRaisesRegex(ValueError,"gateway_binding_denied"):
            self.execute()

    def test_sec02f6_unknown_loop_reason_never_exposes_provider_text(self):
        self.loop.run.return_value=LoopResult("blocked","private provider data",1)
        r=self.execute()
        self.assertEqual(r.reason,"loop_result_unavailable")
        self.assertNotIn("private provider data",r.report.summary)

    def test_sec02f7_read_repeat_budget_is_public_safe_reason(self):
        self.loop.run.return_value=LoopResult("blocked","read_repeat_budget",4,read_cache_hits=2)
        r=self.execute()
        self.assertEqual(r.reason,"read_repeat_budget")
        self.assertIn("read_repeat_budget",r.report.summary)

    def test_unbacked_commit_cannot_enter_verification(self):
        self.loop.run.return_value=LoopResult("commit_observed","matching_response_only",1,"e"*40,"d"*40)
        with self.assertRaisesRegex(ValueError,"gateway_receipt_mismatch"):
            self.execute()


class GatewayWorkerRouteTests(TestCase):
    def setUp(self):
        self.f=integration.IntegrationTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.f.create()
        self.f.reserve()
        self.host=Mock()
        self.host.missions,self.host.work=self.f.store,self.f.work
        self.host.control=ControlState(str(self.f.root/"control.json"))
        self.host._run_permitted.return_value=True
        self.host._mission_policy.return_value=self.f.policy
        self.host.work_repos={"demo":"owner/repo"}
        self.host.work_projects={"demo":self.f.root}
        self.host._verification_capabilities.return_value={"cloud_ci":True}
        self.host.progress=None
        self.host.config.chat_id=-123
        self.host.config.work_max_rounds=3
        self.host.config.work_ci_verify=True
        bridge=Mock()
        loop=Mock(bridge=bridge)
        self.host._gateway_runtime=GatewayRuntime(bridge,loop,Mock(),Mock(),{"demo":("owner/repo",55)})

    def run_worker(self,**kw):
        args=dict(branch=self.f.branch,human_request="CLI",delegation="direct",
            mission_id=self.f.mid,fresh_branch=True)
        args.update(kw)
        AgentRelay._run_github_work(self.host,(self.f.wid,"demo","CLI"),0,**args)

    def test_selected_route_denial_never_falls_back(self):
        with patch("agent_relay.remote_branch_absent",return_value=True), \
             patch("agent_relay.remote_default_base",return_value=("refs/heads/main","b"*40)), \
             patch("agent_relay.read_commit_identity",return_value={"sha":"b"*40,"tree":"c"*40}), \
             patch.object(GatewayRuntime,"execute",side_effect=ValueError("gateway_binding_denied")) as route:
            self.run_worker()
        route.assert_called_once()
        self.host._background.run.assert_not_called()
        self.assertEqual(self.f.work.feedback_snapshot(self.f.wid)["status"],"failed")

    def test_sec02f6_safe_reason_reaches_work_status_without_fallback(self):
        result=RoutedResult(DeveloperReport("blocked","owner/repo","","","Gateway stopped"),
                            reason="invalid_proposal")
        with (
            patch("agent_relay.remote_branch_absent",return_value=True),
            patch("agent_relay.remote_default_base",return_value=("refs/heads/main","b"*40)),
            patch("agent_relay.read_commit_identity",return_value={"sha":"b"*40,"tree":"c"*40}),
            patch.object(GatewayRuntime,"execute",return_value=result),
        ):
            self.run_worker()
        self.host._background.run.assert_not_called()
        snap=self.f.work.feedback_snapshot(self.f.wid)
        self.assertEqual(snap["status"],"failed")

    def test_gateway_tree_mismatch_cannot_reach_lineage_or_ci(self):
        result=RoutedResult(DeveloperReport("ready","owner/repo",self.f.branch,"a"*40,"Gateway receipt",
            verification=dict(route="cloud",reason="CI only")),"d"*40)
        with patch("agent_relay.remote_branch_absent",return_value=True), \
             patch("agent_relay.remote_default_base",return_value=("refs/heads/main","b"*40)), \
             patch("agent_relay.read_commit_identity",side_effect=[
                 {"sha":"b"*40,"tree":"c"*40},{"sha":"a"*40,"tree":"e"*40,"parents":["b"*40]}]), \
             patch("agent_relay.verify_remote_branch",return_value=True), \
             patch.object(GatewayRuntime,"execute",return_value=result), \
             patch("agent_relay.observe_ci") as ci:
            self.run_worker()
        self.host._background.run.assert_not_called()
        ci.assert_not_called()
        self.assertEqual(self.f.store.latest(self.f.policy)["integration"]["lineage"],[])
        self.assertEqual(self.f.work.feedback_snapshot(self.f.wid)["status"],"failed")

    def test_unsupported_selected_project_has_no_legacy_fallback(self):
        self.run_worker(delegation="coordinated")
        self.host._background.run.assert_not_called()
        self.assertEqual(self.f.work.feedback_snapshot(self.f.wid)["status"],"failed")
