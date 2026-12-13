"""Separate GPT-6 High developer chat and Ragna-work coordinator tests."""
from __future__ import annotations
import json
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from queue import Queue
from unittest.mock import Mock, patch

from agent_relay import AgentRelay, Config
from github_work import (
    BackgroundDeveloper, ChatRegistry, parse_developer, parse_repositories,
    parse_coordinator, verify_remote_branch, checkout_verified_commit,
    _github_origin_matches,
)
from local_codex import CodexResult


def response(text, cid):
    return Mock(text=text, conversation=Mock(conversation_id=cid))


class GitHubWorkTests(unittest.TestCase):
    def config(self, directory, *, verify=False):
        return Config("secret", -123, "main-ragna-chat", "auth.json",
                      frozenset(), allowed_user_ids=frozenset({10}),
                      state_file=str(Path(directory) / "cursor.json"),
                      control_file=str(Path(directory) / "control.json"),
                      media_enabled=False, min_interval_seconds=0,
                      work_enabled=True, work_allowed_user_ids=frozenset({10}),
                      work_projects="demo=" + str(Path(directory).resolve()),
                      work_repos="demo=owner/demo", work_executor="github",
                      work_chat_state_file=str(Path(directory) / "chats.json"),
                      work_state_file=str(Path(directory) / "work.json"),
                      work_local_verify=verify)

    def app(self, folder, *, verify=False):
        api, main, coordinator, developer = Mock(), Mock(), Mock(), Mock()
        api.call.return_value = {"id": 5, "username": "MyBot"}
        app = AgentRelay(self.config(folder, verify=verify),
                         api, main, coordinator, developer)
        return app, api, main, coordinator, developer

    def message(self, body):
        return {"chat": {"id": -123, "type": "supergroup"},
                "message_id": 19, "from": {"id": 10, "is_bot": False},
                "text": body}

    def test_explicit_gpt6_high_even_if_sender_omits_model(self):
        with tempfile.TemporaryDirectory() as folder:
            app, api, main, coordinator, developer = self.app(folder)
            main.send.return_value.text = "hello"
            app._cwa_send("secret prompt", purpose="chat", conversation="main-ragna-chat")
            self.assertEqual(main.send.call_args.kwargs["model"], "gpt-6")
            self.assertEqual(main.send.call_args.kwargs["reasoning_effort"], "high")
            app._cwa_send("other", purpose="catchup", model="bad", reasoning_effort="low")
            self.assertEqual(main.send.call_args.kwargs["model"], "gpt-6")
            self.assertEqual(main.send.call_args.kwargs["reasoning_effort"], "high")

    def test_config_defaults_and_wrong_model_rejected(self):
        self.assertEqual(Config("s", -123, "c", "a", frozenset()).model, "gpt-6")
        self.assertEqual(Config("s", -123, "c", "a", frozenset()).effort, "high")
        import os
        config = {
            "TELEGRAM_BOT_TOKEN": "x", "TELEGRAM_CHAT_ID": "-123",
            "ALLOWED_USER_IDS": "10", "CWA_CONVERSATION_ID": "c",
        }
        with patch("agent_relay.load_dotenv"), patch.dict(os.environ, config, clear=True):
            cfg = Config.from_env()
            self.assertEqual((cfg.model, cfg.effort), ("gpt-6", "high"))
            os.environ["CWA_MODEL"] = "gpt-6-instant"
            with self.assertRaisesRegex(ValueError, "pinned"):
                Config.from_env()
            os.environ["CWA_MODEL"] = "gpt-6"
            os.environ["CWA_REASONING_EFFORT"] = "medium"
            with self.assertRaisesRegex(ValueError, "pinned"):
                Config.from_env()

    def test_chat_registry_persists_two_separate_conversations(self):
        with tempfile.TemporaryDirectory() as folder:
            file = str(Path(folder) / "work-chats.json")
            store = ChatRegistry(file)
            self.assertIsNone(store.get("developer"))
            store.remember("developer", "dev-abc")
            store.remember("coordinator", "ragna-work-abc")
            self.assertEqual(ChatRegistry(file).get("developer"), "dev-abc")
            self.assertEqual(ChatRegistry(file).get("coordinator"), "ragna-work-abc")
            with self.assertRaisesRegex(ValueError, "changed"):
                store.remember("developer", "unexpected-new-chat")

    def test_both_new_chats_create_on_gpt6_high_then_resume(self):
        with tempfile.TemporaryDirectory() as folder:
            c, d = Mock(), Mock()
            c.send.side_effect = [
                response('{"action":"delegate","instruction":"make branch"}', "coord-1"),
                response('{"action":"finish","message":"Review the diff."}', "coord-1"),
                response('{"action":"delegate","instruction":"next task"}', "coord-1"),
            ]
            d.send.side_effect = [
                response('{"status":"ready","repository":"owner/demo",'
                         '"branch":"agentrelay/work-1","commit_sha":"' + "a"*40 +
                         '","summary":"Committed."}', "dev-1"),
                response('{"status":"blocked","repository":"owner/demo",'
                         '"branch":"","commit_sha":"","summary":"No auth."}', "dev-1"),
            ]
            registry = ChatRegistry(str(Path(folder)/"chats.json"))
            def send(prompt, *, client, **kwargs):
                self.assertEqual(kwargs["model"], "gpt-6")
                self.assertEqual(kwargs["reasoning_effort"], "high")
                return client.send(prompt, **kwargs)
            worker = BackgroundDeveloper(c, d, registry, send)
            report = worker.run(work_id=1, project="demo", repo="owner/demo",
                                task="test", permitted=lambda: True)
            self.assertEqual(report.status, "ready")
            self.assertNotIn("conversation", c.send.call_args.kwargs)
            self.assertNotIn("conversation", d.send.call_args.kwargs)
            review = worker.review(work_id=1, project="demo", repo="owner/demo",
                                   task="test", report="confirmed", permitted=lambda: True)
            self.assertEqual(review, "Review the diff.")
            worker.run(work_id=2, project="demo", repo="owner/demo",
                       task="new", permitted=lambda: True)
            self.assertEqual(c.send.call_args.kwargs["conversation"], "coord-1")
            self.assertEqual(d.send.call_args.kwargs["conversation"], "dev-1")
            self.assertEqual(ChatRegistry(str(Path(folder)/"chats.json")).ids,
                             {"coordinator": "coord-1", "developer": "dev-1"})

    def test_task_branch_identity_is_exact_not_existing_branch(self):
        with tempfile.TemporaryDirectory() as folder:
            coordinator, developer = Mock(), Mock()
            coordinator.send.return_value = response(
                '{"action":"delegate","instruction":"Fix code"}', 'coord-1')
            developer.send.return_value = response(
                '{"status":"ready","repository":"owner/demo",'
                '"branch":"main","commit_sha":"' + 'a'*40 + '"'
                ',"summary":"Existing branch is not a new commit"}', 'dev-1')
            store = ChatRegistry(str(Path(folder) / 'chats.json'))
            runner = BackgroundDeveloper(
                coordinator, developer, store,
                lambda prompt, *, client, **kwargs: client.send(prompt, **kwargs))
            with self.assertRaisesRegex(ValueError, 'different branch'):
                runner.run(work_id=3, project='demo', repo='owner/demo',
                           task='Fix', permitted=lambda: True)
            self.assertIn('agentrelay/work-3', developer.send.call_args.args[0])

    def test_cwa_changed_conversation_id_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            coordinator, developer = Mock(), Mock()
            registry = ChatRegistry(str(Path(folder) / 'chats.json'))
            registry.remember('coordinator', 'coord-original')
            coordinator.send.return_value = response(
                '{"action":"delegate","instruction":"do work"}', 'unexpected-conversation')
            worker = BackgroundDeveloper(
                coordinator, developer, registry,
                lambda prompt, *, client, **kwargs: client.send(prompt, **kwargs))
            with self.assertRaisesRegex(ValueError, 'different conversation ID'):
                worker.run(work_id=1, project='demo', repo='owner/demo',
                           task='fix', permitted=lambda: True)
            self.assertEqual(registry.get('coordinator'), 'coord-original')
            developer.send.assert_not_called()

    def test_native_developer_reuses_known_json_presentation_envelopes(self):
        report = {"status": "ready", "repository": "owner/demo",
                  "branch": "feat/fix", "commit_sha": "a" * 40,
                  "summary": "Preserve literal <escape>text</escape> and &amp;."}
        body = json.dumps(report)
        fence = chr(96) * 3
        for value in (body, "\ufeff " + body,
                      "<escape>" + body + "</escape>",
                      fence + "json\n" + body + "\n" + fence,
                      '<CodeBlock language="json" id="12345">' + body + "</CodeBlock>",
                      "<escape>" + fence + "json\n" + body + "\n" + fence + "</escape>"):
            with self.subTest(value=value[:40]):
                result = parse_developer(value, expected_repo="owner/demo",
                                         expected_branch="feat/fix")
                self.assertEqual(result.summary, report["summary"])
                self.assertEqual(result.commit_sha, report["commit_sha"])
        duplicate = body[:-1] + ', "status": "blocked"}'
        for value in ("prefix " + body, body + " trailing",
                      "<escape>" + body + body + "</escape>",
                      "<escape>" + duplicate + "</escape>",
                      "<escape>" + body.replace("owner/demo", "other/repo") + "</escape>"):
            with self.subTest(value=value[:40]), self.assertRaises(ValueError):
                parse_developer(value, expected_repo="owner/demo",
                                expected_branch="feat/fix")

    def test_strict_worker_evidence_prevents_untrusted_repo_or_fake_sha(self):
        good = json.dumps({"status":"ready","repository":"owner/demo",
                           "branch":"feat/fix", "commit_sha":"a"*40,
                           "summary":"One commit"})
        self.assertEqual(parse_developer(good, expected_repo="owner/demo").status, "ready")
        for raw in (
            good.replace("owner/demo", "evil/repo"),
            good.replace("a"*40, "bad"),
            good.replace("feat/fix", "--upload-pack=oops"),
            good[:-1] + ', "command":"rm"}',
            '{"status":"blocked","repository":"owner/demo","branch":"feat/x",'
            '"commit_sha":"","summary":"blocked"}',
        ):
            with self.assertRaises(ValueError):
                parse_developer(raw, expected_repo="owner/demo")
        with self.assertRaises(ValueError):
            parse_repositories("demo=untrusted")
        self.assertEqual(parse_repositories("demo=owner/demo"), {"demo":"owner/demo"})

    def test_remote_origin_is_checked_before_branch_verification(self):
        self.assertTrue(_github_origin_matches("https://github.com/owner/demo.git", "owner/demo"))
        self.assertTrue(_github_origin_matches("git@github.com:owner/demo.git", "owner/demo"))
        self.assertFalse(_github_origin_matches("https://github.com/evil/demo.git", "owner/demo"))
        with tempfile.TemporaryDirectory() as folder:
            with patch("github_work.subprocess.run") as run:
                run.side_effect = [Mock(returncode=0, stdout="https://github.com/owner/demo.git\n"),
                                   Mock(returncode=0, stdout="a"*40 + "\trefs/heads/feat/x\n")]
                self.assertTrue(verify_remote_branch(Path(folder), "owner/demo", "feat/x", "a"*40))
                self.assertEqual(run.call_count, 2)
                self.assertEqual(run.call_args.args[0][-2:],
                                 ["origin", "refs/heads/feat/x"])

    def test_background_work_does_not_block_main_chat(self):
        with tempfile.TemporaryDirectory() as folder:
            app, api, main, coordinator, developer = self.app(folder)
            entered, release = threading.Event(), threading.Event()
            coordinator.send.side_effect = [
                response('{"action":"delegate","instruction":"create branch"}', "coord-1"),
                response('{"action":"finish","message":"Verified commit; inspect it."}', "coord-1"),
            ]
            def work_send(*args, **kwargs):
                entered.set()
                release.wait(3)
                return response('{"status":"ready","repository":"owner/demo",'
                                '"branch":"agentrelay/work-1","commit_sha":"' + "a"*40 +
                                '","summary":"Committed."}', "dev-1")
            developer.send.side_effect = work_send
            with patch("agent_relay.verify_remote_branch", return_value=True) as verified:
                q = Queue()
                self.assertTrue(app._handle_work_command(self.message(
                    "/work@MyBot start demo Create a branch"), q))
                self.assertTrue(entered.wait(2))
                self.assertTrue(q.empty())  # did not occupy normal CWA queue
                main.send.return_value = response("I can still chat.", "main-ragna-chat")
                answer = app._cwa_send("ordinary chat", purpose="chat",
                                       conversation="main-ragna-chat")
                self.assertEqual(answer.text, "I can still chat.")
                self.assertFalse(release.is_set())
                release.set()
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and app.work.active(1):
                    time.sleep(0.02)
                self.assertEqual(app.work.record["status"], "completed")
                verified.assert_called_once()
            self.assertEqual(main.send.call_args.kwargs["model"], "gpt-6")
            self.assertEqual(coordinator.send.call_args.kwargs["reasoning_effort"], "high")
            self.assertEqual(developer.send.call_args.kwargs["model"], "gpt-6")

    def test_stop_during_worker_prevents_check_or_response(self):
        with tempfile.TemporaryDirectory() as folder:
            app, api, main, coordinator, developer = self.app(folder)
            entered, release = threading.Event(), threading.Event()
            coordinator.send.return_value = response(
                '{"action":"delegate","instruction":"do work"}', "coord-1")
            def pending(*args, **kwargs):
                entered.set()
                release.wait(3)
                return response('{"status":"ready","repository":"owner/demo",'
                                '"branch":"agentrelay/work-1","commit_sha":"' + "a"*40 +
                                '","summary":"Done"}', "dev-1")
            developer.send.side_effect = pending
            q = Queue()
            with patch("agent_relay.verify_remote_branch") as verify:
                app._handle_work_command(self.message("/work@MyBot start demo Work"), q)
                self.assertTrue(entered.wait(2))
                app._handle_work_command(self.message("/work@MyBot stop"), q)
                release.set()
                time.sleep(0.15)
                verify.assert_not_called()
                self.assertEqual(app.work.record["status"], "stopped")

    def test_legacy_automatic_local_verification_is_retired(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, "retired"):
                self.app(folder, verify=True)


class NativeChatActivityTests(unittest.TestCase):
    def worker(self,folder,responses,*,enabled=True,login="kymuco"):
        coord,dev=Mock(),Mock()
        coord.send.return_value=response(responses[0],"coord-activity")
        if len(responses)>1:
            dev.send.return_value=response(responses[1],"dev-activity")
        registry=ChatRegistry(str(Path(folder)/"chats.json"))
        worker=BackgroundDeveloper(coord,dev,registry,
            lambda prompt,*,client,**kw:client.send(prompt,**kw),
            native_activity=enabled,github_login=login)
        return worker,coord,dev

    def test_coordinator_can_use_native_chat_without_developer(self):
        with tempfile.TemporaryDirectory() as folder:
            worker,coord,dev=self.worker(folder,[
                '{"action":"report","message":"Reviewed PR #3; two issues found."}'])
            result=worker.run(work_id=1,project="demo",repo="owner/demo",task="Review PR #3",
                              branch="agentrelay/work-1",human_request="Review PR #3",permitted=lambda:True)
            self.assertEqual((result.status,result.branch,result.commit_sha),
                             ("activity","",""))
            self.assertIn("Reviewed PR #3",result.summary)
            self.assertIn("Use your own available native chat tools",coord.send.call_args.args[0])
            self.assertIn("authenticated login is kymuco",coord.send.call_args.args[0])
            dev.send.assert_not_called()

    def test_developer_can_report_non_code_without_fabricating_commit(self):
        with tempfile.TemporaryDirectory() as folder:
            worker,coord,dev=self.worker(folder,[
                '{"action":"delegate","instruction":"Review PR #3"}',
                '{"status":"activity","repository":"owner/demo","summary":"Review posted in PR #3."}'])
            result=worker.run(work_id=1,project="demo",repo="owner/demo",task="Review PR #3",
                              branch="agentrelay/work-1",human_request="Review PR #3",permitted=lambda:True)
            self.assertEqual((result.status,result.branch,result.commit_sha),("activity","",""))
            self.assertIsNone(result.verification)
            self.assertIn("Do not create a branch or commit merely",dev.send.call_args.args[0])

    def test_activity_contract_fail_closed_on_legacy_or_code_claims(self):
        raw='{"status":"activity","repository":"owner/demo","summary":"Reviewed."}'
        with self.assertRaises(ValueError):
            parse_developer(raw,expected_repo="owner/demo")
        with self.assertRaises(ValueError):
            parse_developer(raw,expected_repo="owner/other",native_activity=True)
        with self.assertRaises(ValueError):
            parse_developer(raw,expected_repo="owner/demo",native_activity=True,feedback_sha="a"*40)
        data=json.loads(raw)
        for key,value in (("commit_sha","a"*40),("branch","agentrelay/work-1"),
                          ("verification",{}),("artifacts",[])):
            with self.assertRaises(ValueError):
                parse_developer(json.dumps({**data,key:value}),expected_repo="owner/demo",native_activity=True)
        with self.assertRaises(ValueError):
            parse_coordinator('{"action":"report","message":"reviewed"}',first=True)
        with self.assertRaises(ValueError):
            parse_coordinator('{"action":"report","message":"reviewed"}',first=False,
                              continuous=False,native_activity=True)
        with tempfile.TemporaryDirectory() as folder:
            worker,coord,dev=self.worker(folder,['{"action":"report","message":"done"}'],login="")
            with self.assertRaises(ValueError):
                worker.run(work_id=1,project="demo",repo="owner/demo",task="Review",permitted=lambda:True)
            dev.send.assert_not_called()

    def test_code_continuation_does_not_advertise_activity(self):
        with tempfile.TemporaryDirectory() as folder:
            worker,coord,dev=self.worker(folder,['{"action":"report","message":"done"}'])
            with self.assertRaises(ValueError):
                worker.run(work_id=1,project="demo",repo="owner/demo",task="Continue code",
                           previous_sha="a"*40,permitted=lambda:True)
            self.assertIn("Do not use your own tools or GitHub in this turn",coord.send.call_args.args[0])
            dev.send.assert_not_called()

    def test_activity_does_not_become_verified_commit_in_state(self):
        from work_feedback import result_record
        record=result_record({"developer_status":"activity","repository":"owner/demo",
                              "developer_summary":"Reviewed PR #3", "branch":"",
                              "commit_sha":"","remote_verified":True},0)
        self.assertFalse(record["remote_verified"])
        self.assertEqual(record["developer_status"],"activity")
        self.assertEqual(record["developer_summary"],"Reviewed PR #3")



    def test_followup_native_reports_checkpoint_before_next_decision(self):
        with tempfile.TemporaryDirectory() as folder:
            worker,coord,dev=self.worker(folder,['{"action":"report","message":"Issue created."}'])
            coord.send.side_effect=[
                response('{"action":"report","message":"Issue created."}',"coord-activity"),
                response('{"action":"delegate","instruction":"Implement the fix"}',"coord-activity")]
            recorded=[]
            result=worker.next_step(work_id=1,project="demo",repo="owner/demo",task="Fix bug",
                report="Prior review",permitted=lambda:True,allow_parallel=False,
                on_activity=lambda summary:recorded.append(summary) or True)
            self.assertEqual(result,("delegate","Implement the fix"))
            self.assertEqual(recorded,["Issue created."])
            self.assertIn("Use your own available native chat tools",coord.send.call_args.args[0])
            self.assertIn("Issue created.",coord.send.call_args.args[0])
            self.assertIn("reported_only",coord.send.call_args.args[0])
            dev.send.assert_not_called()

    def test_native_reports_continue_past_previous_limits_and_keep_context_bounded(self):
        with tempfile.TemporaryDirectory() as folder:
            worker,coord,dev=self.worker(folder,['{"action":"report","message":"unused"}'])
            coord.send.side_effect=[response(json.dumps({"action":"report","message":str(i%10)}),
                                            "coord-activity") for i in range(12)]+[
                response('{"action":"finish","message":"Review complete"}',"coord-activity")]
            reports=[]
            decision=worker.next_step(work_id=1,project="demo",repo="owner/demo",task="Review",
                report="original evidence",permitted=lambda:True,on_activity=lambda s:reports.append(s) or True)
            self.assertEqual(decision,("finish","Review complete"))
            self.assertEqual(len(reports),12)
            self.assertEqual(coord.send.call_count,13)
            prompt=coord.send.call_args.args[0]
            self.assertIn("original evidence",prompt)
            self.assertLess(len(prompt),12000)
            dev.send.assert_not_called()

    def test_native_reports_stop_on_checkpoint_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            worker,coord,dev=self.worker(folder,['{"action":"report","message":"done"}'])
            decision=worker.next_step(work_id=1,project="demo",repo="owner/demo",task="Review",
                report="",permitted=lambda:True,on_activity=lambda s:False)
            self.assertEqual(decision[0],"wait")
            self.assertEqual(coord.send.call_count,1)

    def test_native_activity_history_retains_more_than_eight_reports(self):
        from work_feedback import result_record
        reports=[{"summary":str(i)} for i in range(20)]
        result=result_record({"developer_status":"activity","native_activity_reports":reports},0)
        self.assertEqual([x["summary"] for x in result["native_activity_reports"]],
                         [str(i) for i in range(20)])
        self.assertEqual(result_record(result,0),result)

    def test_followup_native_activity_then_code_preserves_scope(self):
        with tempfile.TemporaryDirectory() as folder:
            worker,coord,dev=self.worker(folder,[
                '{"action":"report","message":"Review done"}',
                json.dumps(dict(status="ready",repository="owner/demo",branch="agentrelay/work-1",
                                commit_sha="a"*40,summary="Implemented"))])
            report=worker.activity_followup(work_id=1,repo="owner/demo",branch="agentrelay/work-1",
                task="Review and fix",human_request="Review and fix",instruction="Implement fix",
                observed={"summary":"Review done"},verification_capabilities={},permitted=lambda:True)
            self.assertEqual(report.commit_sha,"a"*40)
            self.assertIn("Review done",dev.send.call_args.args[0])
            self.assertIn("Review and fix",dev.send.call_args.args[0])
            coord.send.assert_not_called()
            with self.assertRaises(ValueError):
                worker.activity_followup(work_id=1,repo="owner/demo",branch="agentrelay/work-1",
                    task="Expanded scope",human_request="Review and fix",instruction="Implement fix",
                    observed={},verification_capabilities={},permitted=lambda:True)
            self.assertEqual(dev.send.call_count,1)

    def test_native_activity_reports_persist_but_never_upgrade_evidence(self):
        from work_feedback import result_record
        data=dict(developer_status="ready",repository="owner/demo",branch="agentrelay/work-1",
                  commit_sha="a"*40,remote_verified=True,
                  native_activity_reports=[dict(summary="Issue created",verification="verified"),
                                           dict(summary="Issue created"),dict(summary="Review posted")])
        record=result_record(data,0)
        self.assertTrue(record["remote_verified"])
        self.assertEqual(record["native_activity_reports"],[
            dict(summary="Issue created",verification="reported_only"),
            dict(summary="Review posted",verification="reported_only")])
        self.assertEqual(result_record(record,0),record)



    def test_initial_parallel_is_chosen_before_main_developer(self):
        from github_work import DeveloperReport
        raw='{"action":"delegate_parallel","instructions":["A","B","C"]}'
        with tempfile.TemporaryDirectory() as folder:
            worker,coord,dev=self.worker(folder,[raw])
            worker.parallel_clients={f"developer-{i:02d}":Mock() for i in range(1,5)}
            callback=Mock(return_value=DeveloperReport("ready","owner/demo","agentrelay/work-1","a"*40,"Integrated"))
            result=worker.run(work_id=1,project="demo",repo="owner/demo",task="Implement feature",
                branch="agentrelay/work-1",human_request="Implement feature",permitted=lambda:True,
                initial_parallel=callback)
            callback.assert_called_once_with(["A","B","C"])
            self.assertEqual(result.commit_sha,"a"*40)
            self.assertIn("no preliminary code commit is needed",coord.send.call_args.args[0])
            dev.send.assert_not_called()
        with self.assertRaises(ValueError):
            parse_coordinator(raw,first=True)
        with self.assertRaises(ValueError):
            parse_coordinator(raw,first=True,parallel_slots=2)

    def test_initial_parallel_integration_preserves_original_scope_and_base(self):
        with tempfile.TemporaryDirectory() as folder:
            worker,coord,dev=self.worker(folder,[
                '{"action":"delegate","instruction":"Integrate independent changes"}',
                json.dumps(dict(status="ready",repository="owner/demo",branch="agentrelay/work-1",
                                commit_sha="b"*40,summary="Integrated"))])
            batch=[dict(status="verified",remote_verified=True,commit_sha="c"*40,branch="child-a")]
            kwargs=dict(work_id=1,project="demo",repo="owner/demo",branch="agentrelay/work-1",
                        base_sha="a"*40,task="Implement feature",human_request="Implement feature",
                        batch=batch,verification_capabilities={},permitted=lambda:True)
            result=worker.integrate_initial_parallel(**kwargs)
            self.assertEqual(result.commit_sha,"b"*40)
            prompt=dev.send.call_args.args[0]
            self.assertIn("a"*40,prompt)
            self.assertIn("c"*40,prompt)
            self.assertIn("Create only the exact named branch",prompt)
            self.assertIn("Do not treat a child report as proof of integration",prompt)
            self.assertEqual(worker.integrate_initial_parallel(**{**kwargs,"batch":[
                dict(status="unknown",remote_verified=False)]}).status,"blocked")
            self.assertEqual(worker.integrate_initial_parallel(**{**kwargs,"can_continue":lambda:False}).status,"blocked")
            self.assertEqual(dev.send.call_count,1)

    def test_initial_parallel_cannot_finish_without_integration(self):
        with tempfile.TemporaryDirectory() as folder:
            worker,coord,dev=self.worker(folder,['{"action":"finish","message":"Done"}'])
            result=worker.integrate_initial_parallel(work_id=1,project="demo",repo="owner/demo",
                branch="agentrelay/work-1",base_sha="a"*40,task="Implement feature",
                human_request="Implement feature",batch=[dict(status="verified",remote_verified=True)],
                verification_capabilities={},permitted=lambda:True)
            self.assertEqual(result.status,"blocked")
            dev.send.assert_not_called()



    def test_parallel_scheduler_validates_free_lanes_and_active_tasks(self):
        from github_work import parse_parallel_schedule
        free=["developer-01","developer-03"]
        active=["Active task"]
        good={"action":"assign","assignments":[{"lane":"developer-03","instruction":"New task"}]}
        self.assertEqual(parse_parallel_schedule(json.dumps(good),free,active),
                         ("assign",[("developer-03","New task")]))
        for bad in [
            {"action":"finish","message":"Done"},
            {"action":"assign","assignments":[{"lane":"developer-02","instruction":"New task"}]},
            {"action":"assign","assignments":[{"lane":"developer-01","instruction":"Active task"}]},
            {"action":"assign","assignments":[{"lane":"developer-01","instruction":"A"},
                                              {"lane":"developer-01","instruction":"B"}]}]:
            with self.assertRaises(ValueError):
                parse_parallel_schedule(json.dumps(bad),free,active)
        self.assertEqual(parse_parallel_schedule('{"action":"drain"}',free,active),("drain",[]))

    def test_streaming_parallel_reuses_free_lane_before_other_finishes(self):
        import re
        from threading import Event
        from test_feedback_loop import ci_for, identity_for, route as verification_route
        with tempfile.TemporaryDirectory() as folder:
            worker,coord,dev=self.worker(folder,['{"action":"drain"}'])
            a,b=Mock(),Mock()
            worker.parallel_clients={"developer-01":a,"developer-02":b}
            release=Event()
            b_started=Event()
            completed=[]
            assignments=[]
            settlements=[]
            base="a"*40
            def child(prompt,cid,sha):
                branch=re.search(r"create EXACTLY this isolated work branch: ([^ .]+)",prompt).group(1)
                self.assertIn(branch,{x["branch"] for x in assignments})
                return response(json.dumps(dict(status="ready",repository="owner/demo",branch=branch,
                    commit_sha=sha,summary="Implemented",verification=verification_route())),cid)
            def first_lane(prompt,**kw):
                if a.send.call_count==1:
                    self.assertTrue(b_started.wait(5))
                    return child(prompt,"lane-a","b"*40)
                self.assertFalse(release.is_set())
                release.set()
                return child(prompt,"lane-a","d"*40)
            def second_lane(prompt,**kw):
                b_started.set()
                self.assertTrue(release.wait(5))
                return child(prompt,"lane-b","c"*40)
            a.send.side_effect=first_lane
            b.send.side_effect=second_lane
            def schedule(prompt,**kw):
                if coord.send.call_count==1:
                    self.assertEqual(len(completed),1)
                    self.assertEqual(completed[0]["lane"],"developer-01")
                    self.assertIn("developer-02",prompt)
                    return response('{"action":"assign","assignments":[{"lane":"developer-01","instruction":"Independent followup"}]}',"coord-activity")
                return response('{"action":"drain"}',"coord-activity")
            coord.send.side_effect=schedule
            with patch("github_work.remote_branch_absent",return_value=True), \
                 patch("github_work.verify_remote_branch",return_value=True), \
                 patch("feedback_loop.read_commit_identity",side_effect=lambda repo,sha,**kw:identity_for(sha,base)), \
                 patch("github_ci.observe_ci",side_effect=lambda repo,branch,sha,**kw:ci_for(sha,"passed")):
                results=worker.parallel_work(work_id=1,project="demo",repo="owner/demo",
                    branch="agentrelay/work-1",base_sha=base,authorized_task="Implement feature",
                    human_request="Implement feature",instructions=["A","B"],workdir=Path(folder),
                    ci_wait=0,permitted=lambda:True,on_result=lambda row:completed.append(row) or True,
                    on_assignment=lambda row:assignments.append(row) or True,
                    on_settlement=lambda row:settlements.append(row) or True)
            self.assertEqual(len(assignments),3)
            self.assertEqual(settlements,completed)
            self.assertEqual({x["branch"] for x in assignments},{x["branch"] for x in completed})
            self.assertEqual(len(results),3)
            self.assertEqual(len(completed),3)
            self.assertEqual({r["commit_sha"] for r in results},{"b"*40,"c"*40,"d"*40})
            self.assertEqual(a.send.call_count,2)
            self.assertEqual(b.send.call_count,1)
            self.assertEqual(a.send.call_args.kwargs["conversation"],"lane-a")
            self.assertEqual(len({r["branch"] for r in results}),3)
            self.assertTrue(all(r["status"]=="verified" for r in results))
            dev.send.assert_not_called()

    def test_parallel_assignment_checkpoint_failure_never_dispatches_worker(self):
        with tempfile.TemporaryDirectory() as folder:
            worker,coord,dev=self.worker(folder,['{"action":"drain"}'])
            a,b=Mock(),Mock()
            worker.parallel_clients={"developer-01":a,"developer-02":b}
            assign=Mock(return_value=False)
            settle=Mock()
            with self.assertRaisesRegex(RuntimeError,"dynamic parallel scheduling interrupted"):
                worker.parallel_work(work_id=1,project="demo",repo="owner/demo",
                    branch="agentrelay/work-1",base_sha="a"*40,authorized_task="Implement feature",
                    human_request="Implement feature",instructions=["A","B"],workdir=Path(folder),
                    ci_wait=0,permitted=lambda:True,on_result=Mock(),
                    on_assignment=assign,on_settlement=settle)
            assign.assert_called_once()
            settle.assert_not_called()
            a.send.assert_not_called()
            b.send.assert_not_called()
            coord.send.assert_not_called()

    def test_child_ref_observation_distinguishes_absence_from_failed_read(self):
        from github_work import observe_child_heads
        from subprocess import TimeoutExpired
        repo="owner/demo"
        names=["agentrelay/work-p-"+"1"*12,"agentrelay/work-p-"+"2"*12]
        origin=Mock(returncode=0,stdout="https://github.com/owner/demo.git")
        # The fixture models exact git output; no actual network commands.
        one=Mock(returncode=0,stdout="a"*40+"\trefs/heads/"+names[0]+"\n")
        with patch("github_work.subprocess.run",side_effect=[origin,one]) as run:
            rows=observe_child_heads(Path("."),repo,names)
        self.assertEqual(rows[names[0]],dict(status="present",head="a"*40))
        self.assertEqual(rows[names[1]],dict(status="absent_at_check",head=None))
        self.assertIn("refs/heads/"+names[1],run.call_args.args[0])
        for bad in (TimeoutExpired("git",30),Mock(returncode=1,stdout=""),
                    Mock(returncode=0,stdout="a"*40+"\trefs/heads/main")):
            with patch("github_work.subprocess.run",side_effect=[origin,bad]):
                rows=observe_child_heads(Path("."),repo,names)
            self.assertTrue(all(row==dict(status="unavailable",head=None) for row in rows.values()))

    def test_parallel_history_does_not_drop_older_children(self):
        from work_feedback import result_record
        rows=[dict(lane="developer-01",branch=f"branch-{i}",status="blocked") for i in range(20)]
        record=result_record({"parallel_results":rows},0)
        self.assertEqual(len(record["parallel_results"]),20)
        self.assertEqual(record["parallel_results"][0]["branch"],"branch-0")



    def test_wait_peer_wakes_on_new_native_mention_during_turn(self):
        with tempfile.TemporaryDirectory() as folder:
            worker,coord,dev=self.worker(folder,['{"action":"wait_peer","message":"Waiting for review"}'])
            old=dict(repository="owner/demo",repository_id=1,cursor=4,mentions=[])
            new=dict(repository="owner/demo",repository_id=1,cursor=5,mentions=[
                dict(observation_seq=5,authority="none",dispatch_allowed=False,text_excerpt="@kymuco Review ready")])
            worker.attention_context=Mock(side_effect=[old,new,new])
            coord.send.side_effect=[response('{"action":"wait_peer","message":"Waiting for review"}',"coord-activity"),
                                    response('{"action":"finish","message":"Review read"}',"coord-activity")]
            waiting=Mock(return_value=True)
            with patch("github_work.sleep") as sleep:
                result=worker.next_step(work_id=1,project="demo",repo="owner/demo",task="Review",
                    report="original goal",permitted=lambda:True,on_wait=waiting,
                    on_activity=lambda summary:True)
            self.assertEqual(result,("finish","Review read"))
            self.assertEqual([c.args for c in waiting.call_args_list],
                             [(True,"Waiting for review"),(False,"Waiting for review")])
            self.assertIn("@kymuco Review ready",coord.send.call_args.args[0])
            sleep.assert_not_called()
            dev.send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
