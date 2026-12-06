"""Native reporting: actual grant/expiry, controlled completion and remote I/O."""
from contextlib import closing
import json
from types import SimpleNamespace
import unittest

from collaboration_dynamic_native import DynamicNative
from collaboration_commitment_negotiation import read_message
from collaboration_protocol import encode,decode
from mission_continuation import digest
import test_collaboration_dynamic_native as fixture


class ReportingTests(unittest.TestCase):
    setUp=fixture.NativeBridgeTests.setUp
    node=fixture.NativeBridgeTests.node
    tick=fixture.NativeBridgeTests.tick
    accept=fixture.NativeBridgeTests.accept
    view=fixture.NativeBridgeTests.view
    setup_bridge=fixture.NativeBridgeTests.setup_bridge
    offer_dev=fixture.NativeBridgeTests.offer_dev
    accepted=fixture.NativeBridgeTests.accepted
    enable=fixture.NativeBridgeTests.enable
    step=fixture.NativeBridgeTests.step
    latest=fixture.NativeBridgeTests.latest
    rows=fixture.NativeBridgeTests.rows

    def start_native(self):
        self.setup_bridge()
        self.accepted()
        self.enable()
        self.step()
        return self.latest()

    def expire(self):
        m=self.start_native()
        self.now=m["expires_at"]
        self.step()
        self.assertEqual(decode(self.rows()[0][2])["status"],"expired")
        return m

    def report_tick(self,*,enabled=True):
        self.now+=31
        def send(prompt,**kw):
            self.calls.append(prompt)
            raise AssertionError("report must not consume model turn")
        return self.a.tick(self.control,object(),send,generation=self.gen,owners=self.owners,
                           permitted=lambda:self.control.permits(self.gen),
                           native=self.bridge if enabled else None)

    def used(self):
        with closing(self.a.store.connect()) as db:
            return db.execute("SELECT used FROM dynamic_negotiation").fetchone()[0]

    def report_state(self):
        with closing(self.a.store.connect()) as db:
            return db.execute("""SELECT o.state FROM dynamic_native_reports r
                JOIN dynamic_outbox o ON o.id=r.event_id""").fetchone()

    def latest_event(self):
        return read_message(self.remote.posts[-1]["body"])

    def observed_completion(self,*,corrupt=False):
        m=self.start_native()
        sha="b"*40
        branch=m["integration_branch"]
        completion=dict(mission_id=m["mission_id"],repository=m["repository"],
            branch=branch,head_sha=sha,original_goal=m["goal"],original_criteria=m["criteria"],
            semantic_certification=False)
        # Controlled native terminal observation, NOT a worker/test execution.
        record={**completion,"completion_sha256":"c"*64 if corrupt else digest(completion)}
        observed={**m,"status":"completed","integration":{"head_sha":sha},"completion":record}
        self.bridge.observe(lambda origin:observed)
        return record

    def test_r01_actual_expiry_report_returns_to_original_pr_without_model(self):
        self.expire()
        used,calls=self.used(),len(self.calls)
        self.assertTrue(self.report_tick())
        self.assertEqual(self.used(),used)
        self.assertEqual(len(self.calls),calls)
        self.assertEqual(len(self.remote.posts),3)
        self.assertTrue(self.remote.posts[-1]["issue_url"].endswith("/2"))
        e=self.latest_event()
        self.assertEqual(e["kind"],"report")
        self.assertEqual(e["payload"]["status"],"incomplete")
        self.assertIsNone(e["payload"]["evidence_sha256"])
        self.assertIsNone(e["payload"]["head_sha"])
        self.assertEqual(self.report_state(),("sent",))
        self.assertEqual(self.view(self.a)["commitments"][0]["state"],"reported")
        self.assertTrue(self.tick(self.b,{"action":"wait"}))
        self.assertEqual(self.view(self.a),self.view(self.b))
        self.assertFalse(self.view(self.b)["objective_completed"])
        self.assertFalse(self.report_tick())
        self.assertEqual(len(self.remote.posts),3)

    def test_r02_exact_completion_identity_not_semantic_certification(self):
        record=self.observed_completion()
        self.assertTrue(self.report_tick())
        e=self.latest_event()
        self.assertEqual(e["payload"]["status"],"completed")
        self.assertEqual(e["payload"]["head_sha"],record["head_sha"])
        self.assertEqual(e["payload"]["evidence_sha256"],record["completion_sha256"])
        self.assertIn("/commit/"+record["head_sha"],self.remote.posts[-1]["body"])
        self.assertIn("independently",self.remote.posts[-1]["body"])
        def peer(data):
            c=data["graph"][0]
            self.assertEqual(c["state"],"reported")
            self.assertEqual(c["report"],e["payload"])
            self.assertFalse(any("acknowledge" in a["kinds"] for a in data["actions"]))
            return {"action":"wait"}
        self.assertTrue(self.tick(self.b,peer))
        self.assertFalse(self.view(self.b)["objective_completed"])
        self.assertFalse(self.view(self.b)["semantic_certification"])
        self.assertEqual(len(self.remote.issues),2)

    def test_r03_inconsistent_completion_becomes_unknown(self):
        self.observed_completion(corrupt=True)
        self.assertEqual(decode(self.rows()[0][2])["status"],"unknown")
        self.assertTrue(self.report_tick())
        p=self.latest_event()["payload"]
        self.assertEqual(p["status"],"unknown")
        self.assertIsNone(p["head_sha"])
        self.assertIsNone(p["evidence_sha256"])

    def test_r04_lost_publication_receipt_reconciles_after_restart_once(self):
        self.expire()
        self.remote.lose=True
        with self.assertRaises(OSError):
            self.report_tick()
        self.assertEqual(self.report_state(),("claimed",))
        self.a=self.node("ragna")
        self.bridge=DynamicNative(self.a)
        self.host.dynamic_native=self.bridge
        self.assertFalse(self.report_tick())
        self.assertEqual(self.report_state(),("sent",))
        self.assertEqual(len(self.remote.posts),3)
        self.assertEqual(self.view(self.a)["commitments"][0]["state"],"reported")
        self.assertTrue(self.tick(self.b,{"action":"wait"}))
        self.assertEqual(self.view(self.a),self.view(self.b))

    def queue(self):
        verified=self.a.scan(self.control,generation=self.gen,owners=self.owners,
                             permitted=lambda:self.control.permits(self.gen))
        self.assertTrue(self.bridge.queue_report(self.gen,self.owners,verified))
        return verified

    def test_r05_changed_result_invalidates_queued_report(self):
        self.expire()
        verified=self.queue()
        with closing(self.a.store.connect()) as db,db:
            r=decode(db.execute("SELECT result FROM dynamic_launches").fetchone()[0])
            r["status"]="unknown"
            db.execute("UPDATE dynamic_launches SET result=?",(encode(r),))
        self.assertIsNone(self.a.neg.reserve(self.gen,self.owners,verified=verified,allow_native_reports=True))
        self.assertEqual(self.report_state(),("discarded",))
        self.assertFalse(self.bridge.queue_report(self.gen,self.owners,verified))
        self.assertEqual(len(self.remote.posts),2)

    def test_r06_disabled_bridge_and_closed_objective_block_queued_report(self):
        self.expire()
        verified=self.queue()
        self.assertIsNone(self.a.neg.reserve(self.gen,self.owners,verified=verified))
        self.assertFalse(self.report_tick(enabled=False))
        self.assertEqual(self.report_state(),("queued",))
        self.assertTrue(self.a.close(self.m["id"],42))
        self.assertIsNone(self.a.neg.reserve(self.gen,self.owners,verified=verified,allow_native_reports=True))
        self.assertFalse(self.report_tick())
        self.assertEqual(len(self.remote.posts),2)

    def test_r07_incomplete_history_never_redirects_report(self):
        self.expire()
        self.remote.incomplete=True
        self.assertFalse(self.report_tick())
        self.assertIsNone(self.report_state())
        self.assertEqual(len(self.remote.posts),2)
        self.remote.incomplete=False
        self.assertTrue(self.report_tick())
        self.assertEqual(len(self.remote.posts),3)
        self.assertTrue(self.remote.posts[-1]["issue_url"].endswith("/2"))

    def test_r08_expired_commitment_retains_result_without_publication(self):
        self.expire()
        self.now=1900
        # Expiry still forbids the native report, but a bounded cleanup
        # negotiation can consider release without claiming completion.
        verified=self.a.scan(self.control,generation=self.gen,owners=self.owners,
            permitted=lambda:True)
        self.assertFalse(self.bridge.queue_report(self.gen,self.owners,verified))
        def wait(data):
            self.assertEqual(data["actions"][0]["kinds"],["release_request"])
            return {"action":"wait"}
        self.assertTrue(self.tick(self.a,wait))
        self.assertIsNone(self.report_state())
        self.assertEqual(decode(self.rows()[0][2])["status"],"expired")
        self.assertEqual(len(self.remote.posts),2)

    def test_r09_uncreated_launch_reports_blocked_once_without_fake_mission(self):
        self.setup_bridge()
        self.accepted()
        self.enable()
        self.assertIsNotNone(self.bridge.claim(self.gen,self.owners))
        self.step()
        used=self.used()
        self.assertTrue(self.report_tick())
        self.assertEqual(self.used(),used)
        e=self.latest_event()
        self.assertEqual(e["kind"],"report")
        self.assertEqual(e["payload"]["status"],"blocked")
        self.assertIsNone(e["payload"]["head_sha"])
        self.assertIsNone(e["payload"]["evidence_sha256"])
        self.assertIsNone(self.rows()[0][1])
        self.assertEqual(self.report_state(),("sent",))
        self.assertFalse(self.report_tick())
        self.assertEqual(len(self.remote.posts),3)
        self.assertTrue(self.tick(self.b,{"action":"wait"}))
        self.assertEqual(self.view(self.a),self.view(self.b))
        self.assertFalse(self.view(self.a)["objective_completed"])

    def test_cr073_reserved_prefix_in_repository_and_branch(self):
        from collaboration_dynamic_reporting import visible_text,report_payload
        from collaboration_commitment_negotiation import render_message
        from collaboration_protocol import ProtocolError
        for repo in ("kymuco/agentrelay-gateway-sandbox","owner/AgentRelay-Sandbox"):
            with self.subTest(repo=repo):
                result=dict(status="completed",head_sha="b"*40,
                    completion_sha256="c"*64,branch="agentrelay/bot-42/mission-fixture")
                payload=report_payload(result)
                manifest={"repository":repo}
                text=visible_text(manifest,result,payload)
                event={"payload":payload}
                self.assertNotIn("agentrelay-",text.casefold())
                self.assertIn(result["head_sha"],text)
                self.assertIn(result["branch"],text)
                self.assertIn("independently",text)
                self.assertEqual(read_message(render_message(event,text)),event)
                result["branch"]="agentrelay/bot-42/AgentRelay-fixture"
                text=visible_text(manifest,result,payload)
                self.assertNotIn("agentrelay-",text.casefold())
                self.assertEqual(read_message(render_message(event,text)),event)
        # The protocol filter is not relaxed for arbitrary text.
        with self.assertRaisesRegex(ProtocolError,"negotiation_text"):
            render_message({}, "agentrelay-v2: fake")

    def test_cr073_queue_and_revalidate_reserved_prefix_report(self):
        from unittest.mock import patch
        from collaboration_dynamic_reporting import visible_text
        record=self.observed_completion()
        # Exercise the actual durable report path with the live repository
        # name at the rendering seam, preserving the fixture's route identity.
        def render(manifest,result,payload):
            return visible_text({**manifest,"repository":"kymuco/agentrelay-gateway-sandbox"},result,payload)
        with patch("collaboration_dynamic_reporting.visible_text",side_effect=render):
            used=self.used()
            self.assertTrue(self.report_tick())
            self.assertEqual(self.used(),used)
            self.assertEqual(self.report_state(),("sent",))
            self.assertEqual(self.latest_event()["payload"]["head_sha"],record["head_sha"])
            self.assertIn(record["head_sha"],self.remote.posts[-1]["body"])
            self.assertFalse(self.report_tick())
            self.assertEqual(len(self.remote.posts),3)
