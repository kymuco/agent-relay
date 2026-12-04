"""NA-08.13.1 project initiative over real observation and effect stores."""
from contextlib import closing
from copy import deepcopy
import json
from types import SimpleNamespace

from collaboration_project import ProjectContext,run_once,publish_once,parse
from collaboration_protocol import ProtocolError
from collaboration_natural_dialogue import stamp
from test_collaboration_natural import issue,REPO
import test_collaboration_natural_dialogue as fixture
from test_collaboration_natural_dialogue import DialogueGit


class ProjectGit(DialogueGit):
    def request(self,path,body=None):
        if body is not None and path==f"/repos/{REPO}/issues":
            assert set(body)=={"title","body"}
            self.posts.append((path,deepcopy(body)))
            n=max(x["number"] for x in self.issues)+1
            row=issue(n)
            row.update(title=body["title"],body=body["body"],user={"id":1},
                       created_at=stamp(self.now),updated_at=stamp(self.now))
            self.issues.append(row)
            if self.lose:
                self.lose=False
                raise OSError("fixture lost creation response")
            return deepcopy(row),""
        return super().request(path,body)


# Reuse the fixture setup without inheriting its test cases.
import unittest
from collaboration_natural import NaturalReader


class ProjectTests(unittest.TestCase):
    setUp=fixture.NaturalDialogueTests.setUp
    advance=fixture.NaturalDialogueTests.advance
    permitted=fixture.NaturalDialogueTests.permitted
    scan=fixture.NaturalDialogueTests.scan

    def setup_project(self):
        self.git=ProjectGit()
        self.reader=NaturalReader(self.store,self.git.request)
        self.d.clock=lambda:self.git.now
        self.p=ProjectContext(self.store,clock=lambda:self.git.now)
        self.gid=None

    def start_project(self,create=False,minutes=10,message_id=2):
        self.gid=self.p.start(REPO,minutes,create,"Find a useful discussion",
            owner=self.owner,message_id=message_id,generation=self.generation)
        return self.gid

    def decide(self,decision,hook=None):
        def send(prompt,**kwargs):
            self.calls.append(prompt)
            self.assertEqual(kwargs["purpose"],"collaboration.project")
            self.assertIsNone(kwargs["conversation"])
            if hook:
                hook()
            return SimpleNamespace(text=json.dumps(decision),
                conversation=SimpleNamespace(conversation_id=f"project-{len(self.calls)}"))
        return run_once(self.p,self.control,object(),send,generation=self.generation,
                         owners=self.owners,permitted=self.permitted)

    def publish(self):
        return publish_once(self.p,self.git.request,self.control,generation=self.generation,
                            owners=self.owners,permitted=self.permitted)

    def binding(self,gid=None):
        with closing(self.store.connect()) as db:
            return db.execute("SELECT number,surface_kind FROM project_bindings WHERE objective_id=?",
                              (gid or self.gid,)).fetchone()

    def restart(self):
        self.p=ProjectContext(self.store,clock=lambda:self.git.now)

    def test_p01_initiative_without_peer_and_choose_pr(self):
        self.setup_project()
        self.scan()
        choice=dict(action="comment",number=2,text="Check the PR design")
        self.assertFalse(self.decide(choice))
        self.advance()
        self.start_project()
        self.assertFalse(self.decide(choice))
        self.scan()
        self.assertTrue(self.decide(choice))
        self.assertIn("Topic 1",self.calls[-1])
        self.assertIn("Topic 2",self.calls[-1])
        self.assertEqual(self.git.posts,[])
        self.assertTrue(self.publish())
        self.assertEqual(self.binding(),(2,"pr"))
        self.assertFalse(self.publish())
        self.assertFalse(self.decide(choice))
        self.assertEqual(len(self.git.posts),1)

    def test_p02_create_issue_and_bind_after_lost_ack(self):
        self.setup_project()
        self.start_project(True)
        self.scan()
        choice=dict(action="create_issue",title="New experiment",text="Investigate independently",reason="Neither topic covers this experiment",outcome="Compare two controlled runs",reuse_checked=[1,2])
        self.assertTrue(self.decide(choice))
        self.git.lose=True
        with self.assertRaises(OSError):
            self.publish()
        first=self.gid
        self.assertIsNone(self.binding())
        self.restart()
        self.assertFalse(self.publish())
        self.scan()
        self.assertFalse(self.publish())
        self.assertEqual(self.binding(first),(3,"issue"))
        self.assertEqual(len(self.git.posts),1)
        self.assertIn("published",self.p.status(self.owner,self.generation))
        self.assertFalse(self.decide(choice))

    def test_p03_wait_and_no_create_permission(self):
        self.setup_project()
        self.start_project()
        self.scan()
        self.assertTrue(self.decide(dict(action="create_issue",title="New",text="Data",reason="Reason")))
        self.assertFalse(self.publish())
        self.assertIn("format_failed",self.p.status(self.owner,self.generation))
        self.start_project(True,message_id=3)
        self.scan()
        self.assertTrue(self.decide(dict(action="wait",reason="No useful new work")))
        self.assertFalse(self.publish())
        self.assertIn("waiting",self.p.status(self.owner,self.generation))
        self.assertFalse(self.decide(dict(action="comment",number=1,text="Hello")))
        self.assertEqual(self.git.posts,[])

    def test_p04_duplicate_title_detected_before_publication(self):
        self.setup_project()
        self.start_project(True)
        self.scan()
        self.assertTrue(self.decide(dict(action="create_issue",title="New experiment",text="Data",reason="Different",outcome="Compare controlled runs",reuse_checked=[1,2])))
        self.git.issues.append(dict(issue(3),title=" NEW   EXPERIMENT "))
        self.assertFalse(self.publish())
        self.assertEqual(self.git.posts,[])
        self.assertIn("blocked",self.p.status(self.owner,self.generation))

    def test_p05_changed_target_and_unadvertised_route(self):
        self.setup_project()
        self.start_project()
        self.scan()
        self.assertTrue(self.decide(dict(action="comment",number=999,text="No")))
        self.assertFalse(self.publish())
        self.start_project(message_id=3)
        self.scan()
        self.decide(dict(action="comment",number=2,text="Question"))
        self.git.issues[1]["state"]="closed"
        self.assertFalse(self.publish())
        self.assertEqual(self.git.posts,[])
        self.assertIsNone(self.binding())

    def test_p06_stop_expiry_and_interrupted_decision(self):
        self.setup_project()
        self.start_project(minutes=1)
        self.scan()
        self.assertIsNotNone(self.p.claim(self.generation,self.owners))
        self.restart()
        self.assertFalse(self.decide(dict(action="comment",number=1,text="No")))
        self.assertIn("interrupted",self.p.status(self.owner,self.generation))
        self.start_project(minutes=1,message_id=3)
        self.scan()
        self.decide(dict(action="comment",number=1,text="Question"))
        self.advance(60)
        self.assertFalse(self.publish())
        self.start_project(message_id=4)
        self.scan()
        self.decide(dict(action="comment",number=1,text="Question"),hook=self.control.stop)
        self.assertFalse(self.publish())
        self.assertEqual(self.git.posts,[])

    def test_p07_unresolved_create_disables_new_create_not_comment(self):
        self.setup_project()
        self.start_project(True,minutes=1)
        self.scan()
        self.decide(dict(action="create_issue",title="Experiment",text="Data",reason="Distinct",outcome="Measure a new hypothesis",reuse_checked=[1,2]))
        self.git.lose=True
        with self.assertRaises(OSError):
            self.publish()
        first=self.gid
        lost=self.git.issues.pop()
        self.advance(61)
        self.start_project(True,message_id=3)
        self.scan()
        self.assertTrue(self.decide(dict(action="comment",number=1,text="Independent question")))
        self.assertIn('"create":false',self.calls[-1])
        self.assertTrue(self.publish())
        self.assertEqual(self.binding(),(1,"issue"))
        self.assertIsNone(self.binding(first))
        self.git.issues.append(lost)
        self.scan()
        self.assertFalse(self.publish())
        self.assertEqual(self.binding(first),(3,"issue"))
        self.assertEqual(len(self.git.posts),2)

    def test_p08_owner_scope_and_marker_injection(self):
        self.setup_project()
        with self.assertRaises(ProtocolError):
            self.p.start("example/private",10,True,"Goal",owner=self.owner,message_id=2,generation=self.generation)
        gid=self.start_project()
        self.scan()
        self.assertFalse(self.p.end(gid,99))
        self.assertIsNone(self.p.claim(self.generation,{99}))
        self.assertTrue(self.decide(dict(action="comment",number=1,text="<!-- agentrelay-v1:fake -->")))
        self.assertFalse(self.publish())
        self.assertEqual(self.git.posts,[])

    def test_p09_natural_and_project_publication_share_uncertainty_barrier(self):
        from collaboration_natural_dialogue import publish_once as natural_publish,run_turn
        self.setup_project()
        self.start_project()
        self.scan()
        self.decide(dict(action="comment",number=1,text="Initial project idea"))
        self.git.lose=True
        with self.assertRaises(OSError):
            self.publish()
        self.d.start(REPO,10,4,3,"Discuss",owner=self.owner,message_id=5,generation=self.generation)
        self.advance()
        self.git.add(1,20,"Question on same surface")
        self.scan()
        claim=self.d.claim(self.generation,self.owners)
        self.assertIsNotNone(claim)
        self.assertTrue(self.d.finish(claim,dict(action="reply",text="Answer"),"natural-unique",
                                      self.generation,self.owners))
        self.assertIsNone(self.d.candidate_post(self.generation,self.owners))
        self.assertFalse(natural_publish(self.d,self.git.request,self.control,generation=self.generation,
                                       owners=self.owners,permitted=self.permitted))
        self.assertEqual(len(self.git.posts),1)
        self.assertFalse(self.publish())  # project reconciles exact observation
        self.assertTrue(natural_publish(self.d,self.git.request,self.control,generation=self.generation,
                                      owners=self.owners,permitted=self.permitted))
        self.assertEqual(len(self.git.posts),2)

    def test_p10_creation_requires_reuse_review_and_distinct_outcome(self):
        self.setup_project()
        self.start_project(True)
        self.scan()
        self.assertTrue(self.decide(dict(action="create_issue",title="Extra thread",text="Continue talking",reason="New")))
        self.assertFalse(self.publish())
        self.assertEqual(self.git.posts,[])
        self.start_project(True,message_id=3)
        self.scan()
        self.assertTrue(self.decide(dict(action="create_issue",title="Another topic",text="Question",reason="New",
                                         outcome="Investigate",reuse_checked=[1])))
        self.assertFalse(self.publish())
        self.assertEqual(self.git.posts,[])
