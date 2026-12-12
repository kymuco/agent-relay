"""AR4b: explicit private activity reads, actual project journals.

Only Telegram transport is mocked. No CWA, GitHub effects or scheduler.
"""
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock,patch

from agent_control import ControlState
from agent_relay import AgentRelay,Config
from agent_events import EventJournal
from project_activity_view import activity_view
import test_project_agency_admission as basic
import test_project_gateway_lifecycle as lifecycle
import test_unified_assessment as unified


class PrivateActivityTests(TestCase):
    setUp=basic.AtomicAgencyTests.setUp
    admit=basic.AtomicAgencyTests.admit
    candidate=basic.AtomicAgencyTests.candidate

    def host(self,enabled=True):
        h=object.__new__(AgentRelay)
        h.bot_username="RagnaBot"
        h.bot_id=5
        h.config=SimpleNamespace(chat_id=-123,allowed_user_ids={10,11},
            mission_allowed_user_ids={10,11},project_private_activity_enabled=enabled)
        h.control=ControlState(str(self.j.path.parent/"control.json"))
        h.events=self.j
        h.project_kernel=self.k
        h.project_opportunities=self.d
        h._mission_policy=lambda generation=None:replace(self.p,
            generation=h.control.generation() if generation is None else generation)
        h.api=Mock()
        h.client=Mock()
        h.work=Mock()
        h.cursor=Mock(offset=0)
        h._consume_project_intent=Mock(return_value=False)
        h._capture_natural_project=Mock(return_value=False)
        return h

    def message(self,text="/activity",owner=10,chat=10,kind="private",**kw):
        return dict(text=text,chat=dict(id=chat,type=kind),message_id=101,
            **{"from":dict(id=owner,is_bot=False)},**kw)

    def snapshot(self):
        with self.k.transaction() as db:
            return tuple(db.iterdump())

    def test_private_read_without_digest_uses_actual_journal(self):
        h=self.host()
        before=self.snapshot()
        self.assertTrue(h._handle_project_command(self.message()))
        h.api.call.assert_called_once()
        method,payload=h.api.call.call_args.args
        self.assertEqual((method,payload["chat_id"]),("sendMessage",10))
        self.assertTrue(payload["protect_content"])
        self.assertTrue(payload["link_preview_options"]["is_disabled"])
        self.assertNotIn("parse_mode",payload)
        self.assertIn("Goal",payload["text"])
        self.assertIn("не начата",payload["text"])
        self.assertNotIn(self.gid,payload["text"])
        self.assertEqual(self.snapshot(),before)
        h.client.send.assert_not_called()
        h.work.start.assert_not_called()

    def test_direct_process_update_private_works_while_paused(self):
        h=self.host()
        h.control.stop()
        h.process_update(dict(update_id=1,message=self.message()),preadvanced=True)
        h.api.call.assert_called_once()
        self.assertEqual(h.api.call.call_args.args[1]["chat_id"],10)
        self.assertIn("остановлена",h.api.call.call_args.args[1]["text"].lower())
        h.client.send.assert_not_called()
        h.work.start.assert_not_called()

    def test_disabled_group_peer_forward_and_mismatched_destination_never_send(self):
        for enabled,m in [
            (False,self.message()),
            (True,self.message(chat=-123,kind="supergroup")),
            (True,self.message(chat=11)),
            (True,self.message(owner=99,chat=99)),
            (True,{**self.message(),"from":{"id":10,"is_bot":True}}),
            (True,self.message(forward_origin={"type":"user"})),
            (True,self.message(via_bot={"id":55})),
            (True,self.message(sender_chat={"id":-123})),
            (True,self.message(external_reply={"origin":{}})),
            (True,self.message(owner=True,chat=True)),
        ]:
            with self.subTest(enabled=enabled,m=m):
                h=self.host(enabled)
                self.assertTrue(h._handle_project_command(m))
                h.api.call.assert_not_called()
                h.client.send.assert_not_called()
                h.work.start.assert_not_called()

    def test_same_group_different_owner_cannot_read_other_objective(self):
        h=self.host()
        self.assertTrue(h._handle_project_command(self.message(owner=11,chat=11)))
        h.api.call.assert_called_once()
        payload=h.api.call.call_args.args[1]
        self.assertEqual(payload["chat_id"],11)
        self.assertNotIn("Goal",payload["text"])
        self.assertNotIn(self.gid,payload["text"])

    def test_exact_alias_filters_without_fuzzy_or_stale_repo(self):
        h=self.host()
        for text in ("/activity nonexistent","/activity dem"):
            self.assertTrue(h._handle_project_command(self.message(text)))
            self.assertNotIn("Goal",h.api.call.call_args.args[1]["text"])
        self.assertTrue(h._handle_project_command(self.message("/activity demo")))
        self.assertIn("Goal",h.api.call.call_args.args[1]["text"])
        self.p=replace(self.p,projects={"demo":"owner/changed"})
        h._handle_project_command(self.message("/activity demo"))
        self.assertNotIn("Goal",h.api.call.call_args.args[1]["text"])

    def test_other_real_profile_journal_is_never_used(self):
        h=self.host()
        h.events=EventJournal(self.j.path.parent/"other.sqlite3","bot-6")
        h._handle_project_command(self.message())
        self.assertFalse(any("Goal" in str(c) for c in h.api.call.call_args_list))
        h.client.send.assert_not_called()

    def test_project_command_does_not_become_private_control(self):
        h=self.host()
        self.assertTrue(h._handle_project_command(self.message(
            "/project@RagnaBot agency-revoke "+self.gid)))
        h.api.call.assert_not_called()
        self.assertEqual(self.a.show(self.gid,owner=10,policy=self.p)["state"],"live")

    def test_default_is_off(self):
        self.assertFalse(Config("token",-123,"conversation","auth",frozenset()).project_private_activity_enabled)


class AssessmentFailureTests(TestCase):
    defer_review=True
    make_loop=lifecycle.AgencyRemoteLifecycleTests.make_loop
    setUp=unified.UnifiedAssessmentTests.setUp
    claim=unified.UnifiedAssessmentTests.claim
    assess=unified.UnifiedAssessmentTests.assess
    task=unified.UnifiedAssessmentTests.task

    def test_failed_assessment_not_never_assessed(self):
        self.assess(evidence_ids=["RF99"])
        self.store.settle_agency_mission(self.policy,idle=True)
        f=self.f.agency.f
        r=activity_view(f.d,f.gid,owner=10,policy=self.policy,
                        agent_id=f.j.agent_id)["latest_verified_result"]
        self.assertEqual(r["assessment"],"failed")
        self.assertEqual(r["acceptance"],"not_accepted")
        self.assertEqual(r["verification"],"passed")
