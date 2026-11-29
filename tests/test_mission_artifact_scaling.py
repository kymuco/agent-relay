"""NA-07.6.3.4.4.4.1: scale Host-owned mission artifact accumulation."""
import json
import unittest
from unittest.mock import patch

from agent_relay import AgentRelay
from artifact_registry import (MAX_MISSION_ARTIFACTS, artifact_records, artifact_url,
    merge_mission_required, merge_required, parse_artifact_requests, register_artifacts,
    result_artifacts, withhold_artifacts)
from github_work import DeveloperReport, parse_developer
from work_card_views import render_work_card, render_work_journal, work_keyboard
from work_feedback import result_record
import test_mission_autonomous_dispatch as fixture
import test_mission_second_task as values


REPO=values.REPO
SHA=values.NEXT
TREE="f"*40


def req(path,required=True):
    return dict(source="github_repository",path=path,required=required,delivery="link")


def requests(n,offset=0):
    return [req(f"files/file{i}.py") for i in range(offset,offset+n)]


def entries(items):
    return {r["path"]:dict(path=r["path"],sha="d"*40,mode="100644",type="blob",size=120)
            for r in items if r["source"]=="github_repository"}


def resolve(items,sha=SHA,*,aggregate=True,present=None):
    with patch("feedback_loop.read_commit_identity",return_value=dict(sha=sha,tree=TREE,parents=[])), \
         patch("artifact_registry._tree_entries",return_value=entries(items if present is None else present)):
        return register_artifacts(items,REPO,sha,enabled=True,verified_final=True,
            permitted=lambda:True,mission_aggregate=aggregate)


class MissionArtifactScalingTests(unittest.TestCase):
    def test_developer_and_ordinary_revision_limits_unchanged(self):
        obj=dict(status="ready",repository=REPO,branch="task",commit_sha=SHA,summary="done",
                 artifacts=requests(6))
        for fn in (lambda:parse_artifact_requests(requests(6)),
                   lambda:parse_developer(json.dumps(obj),expected_repo=REPO),
                   lambda:merge_required(requests(5),requests(1,5)),
                   lambda:merge_mission_required([],requests(6)),
                   lambda:resolve(requests(6),aggregate=False)):
            with self.assertRaises(ValueError):
                fn()

    def test_six_required_and_dedup_no_downgrade(self):
        prior=requests(5)
        current=[req(prior[0]["path"],False),req("transactions.py")]
        merged=merge_mission_required(prior,current)
        self.assertEqual(len(merged),6)
        self.assertTrue(all(x["required"] for x in merged))
        self.assertEqual({x["path"] for x in merged},
                         {x["path"] for x in prior}|{"transactions.py"})
        self.assertEqual(prior,requests(5))

    def test_accumulate_thirty_reports_and_fail_closed_overflow(self):
        merged=[]
        for i in range(30):
            merged=merge_mission_required(merged,requests(5,i*5))
        self.assertEqual(len(merged),MAX_MISSION_ARTIFACTS)
        self.assertEqual(len({r["path"] for r in merged}),MAX_MISSION_ARTIFACTS)
        with self.assertRaises(ValueError):
            merge_mission_required(merged,requests(1,MAX_MISSION_ARTIFACTS))

    def test_no_inherit_local_actions_or_optional(self):
        for old in ([req("optional.py",False)],
                    [dict(source="github_actions",name="build",required=True,delivery="link")],
                    [dict(source="local_runner",name="report.txt",required=True,delivery="retain")]):
            with self.subTest(old=old),self.assertRaises(ValueError):
                merge_mission_required(old,[])
        with self.assertRaises(ValueError):
            merge_mission_required([req("../secret")],[])

    def test_every_locator_observed_at_new_sha_no_stale_evidence(self):
        old=resolve(requests(5),values.HEAD)
        merged=merge_mission_required(requests(5),requests(1,5))
        now=resolve(merged,present=merged[:-1])
        self.assertEqual(len(now),6)
        self.assertTrue(all(a["commit_sha"]==SHA for a in now))
        self.assertEqual(now[-1]["reason"],"not_found")
        self.assertIsNone(artifact_url(now[-1]))
        self.assertEqual(artifact_records(old+now,REPO,SHA),[])
        self.assertEqual(artifact_records(now,REPO,values.HEAD),[])
        self.assertEqual(artifact_records(now+[now[0]],REPO,SHA),[])
        self.assertEqual(len(withhold_artifacts(now)),6)
        self.assertTrue(all(a["status"]=="unavailable" for a in withhold_artifacts(now)))

    def test_maximum_persisted_result_and_compact_card_full_journal(self):
        items=requests(MAX_MISSION_ARTIFACTS)
        records=resolve(items)
        result=result_record(dict(developer_status="ready",repository=REPO,branch="task",
            commit_sha=SHA,remote_verified=True,artifacts=records),0)
        self.assertEqual(result_artifacts(result),records)
        self.assertEqual(len(artifact_records(records,REPO,SHA)),MAX_MISSION_ARTIFACTS)
        self.assertEqual(artifact_records(records+[records[0]],REPO,SHA),[])
        card=dict(work_id=1,phase="completed",project="demo",result=result)
        html=render_work_card(card)
        self.assertIn("Всего: 150",html)
        self.assertNotIn("file149.py",html)
        keyboard=work_keyboard(1,False,result,phase="completed")["inline_keyboard"]
        self.assertEqual(sum(b.get("text","").startswith("📎") for row in keyboard for b in row),10)
        journal=render_work_journal(card).decode()
        self.assertIn(artifact_url(records[-1]),journal)
        self.assertIn(artifact_url(records[0]),journal)

    def test_host_continuation_six_required_bound_to_terminal_event(self):
        f=fixture.AutonomousDispatchTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.f.complete()
        m=f.reserve()
        t=m["second_task"]
        work=f.work
        wid=work.start(m["project"],repository=REPO,branch=t["branch"],
            proposal_id=t["proposal_sha256"],task=t["task"],delegation="direct",mission_id=m["mission_id"])
        self.assertTrue(f.store.bind_second_task(m["mission_id"],t["branch"],wid))
        prior={"result":{"artifacts":resolve(requests(5),values.HEAD)}}
        h=f.host()
        h.artifact_projects={"demo"}
        fresh=requests(1,5)
        h._background.run.return_value=DeveloperReport("ready",REPO,t["branch"],SHA,
            "report",{"route":"none","reason":"fixture"},fresh)
        with patch("agent_relay.verify_remote_branch",return_value=True), \
             patch("agent_relay.read_commit_identity",return_value=dict(sha=SHA,tree=TREE,parents=[values.HEAD])), \
             patch("feedback_loop.read_commit_identity",return_value=dict(sha=SHA,tree=TREE,parents=[values.HEAD])), \
             patch("artifact_registry._tree_entries",return_value=entries(requests(6))):
            AgentRelay._run_github_work(h,(wid,"demo",t["task"]),0,branch=t["branch"],
                delegation="direct",mission_id=m["mission_id"],continuation_base=values.HEAD,
                predecessor=prior,human_request="CLI")
        h._background.run.assert_called_once()
        snap=work.feedback_snapshot(wid)
        self.assertEqual(snap["status"],"completed")
        self.assertEqual(len(snap["result"]["artifacts"]),6)
        f.store.finish_second_task(m["mission_id"],work_status="completed")
        self.assertEqual(f.store.collect_results(lambda _:None),1)
        final=f.store.latest(f.policy)
        self.assertEqual(final["integration"]["head_sha"],SHA)
        self.assertEqual(len(final["second_task"]["result"]["result"]["artifacts"]),6)
        self.assertEqual(final["used_tasks"],2)
