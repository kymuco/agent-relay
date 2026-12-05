"""SEC-02e1: actual profile restarts with mocked transports, no external writes."""
from contextlib import closing
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock
from agent_relay import AgentRelay
from gateway_runtime import GatewayRuntime
from gateway_route_fence import route_required
import test_agent_profile as fixture


class RouteFenceTests(TestCase):
    def setUp(self):
        self.f=fixture.ProfilesTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.cfg=self.f.config()
        self.api=Mock()
        self.api.call.return_value={"id":5,"username":"RagnaBot"}

    def factory(self,projects=None):
        def build(host):
            bridge=Mock(store=host.missions)
            loop=Mock(bridge=bridge)
            return GatewayRuntime(bridge,loop,Mock(),Mock(),
                projects if projects is not None else {"demo":("owner/sandbox",55)})
        return build

    def start(self,cfg=None,factory=None):
        app=AgentRelay(cfg or self.cfg,self.api,Mock(),Mock(),Mock(),gateway_factory=factory)
        self.addCleanup(app.shutdown)
        return app

    def test_restart_same_configuration_or_fail_closed(self):
        app=self.start(factory=self.factory())
        self.assertTrue(route_required(app,"demo","owner/sandbox"))
        self.assertTrue(route_required(app,"renamed","OWNER/SANDBOX"))
        self.assertFalse(route_required(app,"other","other/repo"))
        app.shutdown()
        with self.assertRaisesRegex(ValueError,"gateway_route_required_on_restart"):
            self.start()
        with self.assertRaisesRegex(ValueError,"gateway_route_required_on_restart"):
            self.start(replace(self.cfg,work_enabled=False,natural_work_enabled=False,work_live_progress=False))
        restored=self.start(factory=self.factory())
        self.assertTrue(restored._gateway_runtime.selects("demo"))

    def test_cannot_change_repository_identity_after_activation(self):
        app=self.start(factory=self.factory())
        app.shutdown()
        with self.assertRaisesRegex(ValueError,"gateway_route_downgrade_or_scope_change"):
            self.start(factory=self.factory({"demo":("owner/sandbox",56)}))

    def test_alias_change_cannot_silently_downgrade(self):
        app=self.start(factory=self.factory())
        app.shutdown()
        cfg=replace(self.cfg,work_projects="other="+str(self.f.root),work_repos="other=owner/sandbox")
        with self.assertRaisesRegex(ValueError,"gateway_route_downgrade_or_scope_change"):
            self.start(cfg,self.factory({"other":("owner/sandbox",55)}))

    def test_existing_prototype_activity_requires_gateway(self):
        app=self.start()
        with closing(app.events._connect()) as db,db:
            db.execute("CREATE TABLE gateway_authorities(body BLOB NOT NULL)")
            from collaboration_protocol import encode
            db.execute("INSERT INTO gateway_authorities VALUES (?)",
                (encode(dict(repository="owner/sandbox",repository_id=55)),))
        app.shutdown()
        with self.assertRaisesRegex(ValueError,"gateway_route_required_on_restart"):
            self.start()
        with self.assertRaisesRegex(ValueError,"gateway_history_scope_mismatch"):
            self.start(factory=self.factory({"demo":("owner/sandbox",56)}))
        self.assertTrue(self.start(factory=self.factory())._gateway_runtime.selects("demo"))

    def test_legacy_without_gateway_history_remains_compatible(self):
        app=self.start()
        self.assertFalse(route_required(app,"demo","owner/sandbox"))
        app.shutdown()
        self.assertIsNone(self.start()._gateway_runtime)

    def test_corrupt_fence_does_not_restore_legacy(self):
        app=self.start(factory=self.factory())
        with closing(app.events._connect()) as db,db:
            db.execute("UPDATE gateway_route_fence SET digest=?",("0"*64,))
        app.shutdown()
        with self.assertRaisesRegex(ValueError,"gateway_route_fence_invalid"):
            self.start()
        with self.assertRaisesRegex(ValueError,"gateway_route_fence_invalid"):
            self.start(factory=self.factory())
