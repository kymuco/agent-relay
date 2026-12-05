"""Containment tests. Real profile initialization with fake CWA clients."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock
from agent_relay import AgentRelay
from gateway_isolation import DisabledCWA,isolate_clients,validate_profile
import test_gateway_route_fence as fixture
import test_mission_integration as integration


class IsolationTests(TestCase):
    def test_wrappers_preserve_identity_without_retaining_original(self):
        client=Mock()
        other=Mock()
        a,b,c,d=isolate_clients(client,client,other,None)
        self.assertIs(a,b)
        self.assertIsNot(a,c)
        self.assertIsNone(d)
        self.assertIs(type(a),DisabledCWA)
        with self.assertRaisesRegex(ValueError,"gateway_opaque_cwa_denied"):
            a.send("untrusted")
        client.assert_not_called()
        client.send.assert_not_called()
        self.assertFalse(hasattr(a,"fetch_conversation"))

    def test_all_cwa_purposes_denied_before_transport(self):
        host=Mock()
        host._gateway_cwa_blocked=True
        client=Mock()
        for purpose in ("chat","catchup","mission.goal_evaluation","work#1.developer",
                        "collaboration.dynamic","project.intent","future_unknown"):
            with self.assertRaisesRegex(ValueError,"gateway_opaque_cwa_denied"):
                AgentRelay._cwa_send(host,"untrusted",purpose=purpose,client=client)
        client.send.assert_not_called()
        host.client.send.assert_not_called()

    def test_protected_profile_has_no_original_main_or_image_client(self):
        f=fixture.RouteFenceTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        main,coord,dev,image=Mock(),Mock(),Mock(),Mock()
        app=AgentRelay(f.cfg,f.api,main,coord,dev,image_client=image,gateway_factory=f.factory())
        self.addCleanup(app.shutdown)
        self.assertIs(type(app.client),DisabledCWA)
        self.assertIs(type(app.image_client),DisabledCWA)
        with self.assertRaisesRegex(ValueError,"gateway_opaque_cwa_denied"):
            app._cwa_send("x",purpose="chat")
        for client in (main,coord,dev,image):
            client.send.assert_not_called()

    def test_local_config_rejected_before_profile_start(self):
        f=fixture.RouteFenceTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        for settings in (dict(work_workspace_root="x"),dict(work_local_tests="demo=unittest"),
                dict(work_codex_diagnostics="demo"),dict(work_feedback_projects="demo"),
                dict(work_executor="codex"),dict(work_local_verify=True)):
            with self.assertRaisesRegex(ValueError,"gateway_profile_requires_no_local_execution_or_feedback"):
                validate_profile(replace(f.cfg,**settings))

    def test_unselected_legacy_github_lane_denied(self):
        f=integration.IntegrationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.create()
        f.reserve()
        host=Mock()
        host._gateway_cwa_blocked=True
        host._gateway_runtime=None
        host.missions,host.work=f.store,f.work
        from agent_control import ControlState
        host.control=ControlState(str(f.root/"control.json"))
        host._run_permitted.return_value=True
        host._mission_policy.return_value=f.policy
        host.work_repos={"demo":"owner/repo"}
        host.work_projects={"demo":f.root}
        host.progress=None
        host.config.chat_id=-123
        AgentRelay._run_github_work(host,(f.wid,"demo","CLI"),0,branch=f.branch,
            human_request="CLI",delegation="direct",mission_id=f.mid,fresh_branch=True)
        host._background.run.assert_not_called()
        self.assertEqual(f.work.feedback_snapshot(f.wid)["status"],"failed")

    def test_local_runner_denied_before_cwa_or_subprocess(self):
        host=Mock()
        host._gateway_cwa_blocked=True
        host._run_permitted.return_value=True
        host.work.active.return_value=True
        AgentRelay._run_local_work(host,(1,"demo","task"),0)
        host.work.runner.run.assert_not_called()
        host._cwa_send.assert_not_called()
        host.work.update.assert_called_once_with(1,"failed",0,note="Gateway profile denies local execution")
        self.assertIsNone(AgentRelay._verify_shared_checkpoint(host,{},lambda:True,0))
        self.assertEqual(AgentRelay._test_evidence_projects(host),frozenset())
