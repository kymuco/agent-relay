import unittest
from unittest.mock import Mock
from collaboration_protocol import manifest_digest, ProtocolError
from collaboration_revision import follows, valid_revision, verify_result
from collaboration_integration import review_identity, review_body

BASE="1"*40
OLD="2"*40
NEW="3"*40
MID="a"*32
MID2="b"*32
BR="agentrelay/bot-12/mission-"+MID
BR2="agentrelay/bot-12/mission-"+MID2


class RevisionTests(unittest.TestCase):
    def setup_case(self):
        m=dict(revision_limit=1,mission_id="c"*32,initiator="ragna",participant="yuki",base={"sha":BASE})
        plan={"plan_id":"d"*32}
        ident=review_identity(m,plan,{"head":OLD},1,"yuki")
        decision={"verdict":"revise","summary":"Fix boundary"}
        r=dict(previous_mission_id=MID,previous_branch=BR,previous_head=OLD,pr=1,
               review_sha256=manifest_digest(dict(identity=ident,decision=decision)))
        old=dict(mission_id=MID,branch=BR,head_sha=OLD,status="completed")
        new=dict(mission_id=MID2,branch=BR2,head_sha=NEW,status="completed",revision=r)
        git=Mock()
        git.client.accounts={"ragna":11,"yuki":22}
        git.repo="example/repo"
        git.ref.return_value=OLD
        repo={"full_name":git.repo}
        git.prs.return_value=[dict(number=1,state="open",user={"id":11},head=dict(ref=BR,sha=OLD,repo=repo),
                                   base=dict(ref="agentrelay/shared-base-"+m["mission_id"],sha=BASE,repo=repo))]
        git.reviews.return_value=[dict(user={"id":22},commit_id=OLD,state="COMMENTED",body=review_body(ident,decision))]
        git.commit.return_value=("4"*40,[OLD])
        return git,m,plan,old,new

    def test_one_supersession_only(self):
        _,_,_,old,new=self.setup_case()
        self.assertTrue(valid_revision(new["revision"]))
        self.assertTrue(follows(old,new))
        self.assertFalse(follows(new,new))
        self.assertFalse(follows(old,dict(new,branch="agentrelay/bot-99/mission-"+MID2)))
        self.assertFalse(follows(old,dict(new,revision=dict(new["revision"],previous_head=BASE))))

    def test_authenticated_review_and_direct_parent(self):
        git,m,plan,old,new=self.setup_case()
        verify_result(git,m,plan,"ragna",new)
        git.commit.return_value=("4"*40,[BASE])
        with self.assertRaises(ProtocolError):
            verify_result(git,m,plan,"ragna",new)
        git.commit.return_value=("4"*40,[OLD])
        git.reviews.return_value[0]["user"]["id"]=11
        with self.assertRaises(ProtocolError):
            verify_result(git,m,plan,"ragna",new)

    def test_no_retroactive_authority(self):
        git,m,plan,old,new=self.setup_case()
        del m["revision_limit"]
        with self.assertRaises(ProtocolError):
            verify_result(git,m,plan,"ragna",new)


class RevisionLifecycleTests(unittest.TestCase):
    def test_exact_grant_and_result_exchange(self):
        import tempfile
        from pathlib import Path
        from contextlib import closing
        from collaboration_state import CollaborationStore
        from collaboration_cognition import DialogueStore
        from collaboration_shared import start, configure, admit as join, JoinPolicy
        from collaboration_tasks import (admit, claim_launch, launch_result, observe,
                                         current, origin_for)
        from collaboration_revision import queue

        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            repo="example/repo"
            thread=repo+"#1"
            now=[1000]
            a=CollaborationStore(root/"a.db","ragna",["yuki"],[repo],threads=[thread])
            b=CollaborationStore(root/"b.db","yuki",["ragna"],[repo],threads=[thread])
            da=DialogueStore(a,clock=lambda:now[0])
            db=DialogueStore(b,clock=lambda:now[0])
            policy=JoinPolicy(2,60,12)
            configure(da,None,0,{1})
            configure(db,policy,0,{2})

            def move(src,dst):
                e,=src.pending()
                dst.receive(e,thread=thread,github_created_at=now[0])
                src.mark_sent(e["event_id"])
                return e

            m=start(da,"yuki",thread,45,12,"Build two utilities",["Test both"],
                    owner=1,generation=0,message_id=123,work_paths=["a.py","b.py"],
                    base={"ref":"refs/heads/main","sha":BASE},revision_limit=1)
            move(a,b)
            join(db,policy,0,{2},revision_enabled=True)
            move(b,a)
            join(da,None,0,{1},revision_enabled=True)
            c=da.claim(0,shared_work_enabled=True,shared_integration_enabled=True)
            tasks=[dict(agent="ragna",goal="Build A",criteria=["Test A"],paths=["a.py"]),
                   dict(agent="yuki",goal="Build B",criteria=["Test B"],paths=["b.py"])]
            da.finish(c,{"action":"propose_task","tasks":tasks},conversation_id="a1")
            event=move(a,b)
            plan=event["payload"]["plan"]
            pid=plan["plan_id"]
            admit(db,0,{2})
            c=db.claim(0,shared_work_enabled=True,shared_integration_enabled=True)
            db.finish(c,{"action":"accept_task","plan_id":pid,
                         "plan_sha256":manifest_digest(plan)},conversation_id="b1")
            move(b,a)
            admit(da,0,{1})
            original=claim_launch(da,0,{1},integration_enabled=True,revision_enabled=True)
            self.assertEqual(original["origin"],origin_for(m,plan,"ragna"))
            launch_result(da,original,"launched",MID)

            def terminal(origin,mid,head,branch):
                return dict(shared_origin=origin,owner_user_id=1,repository=repo,
                            mission_id=mid,status="completed",integration={"head_sha":head},
                            integration_branch=branch,completion={"completion_sha256":"f"*64})

            first=terminal(original["origin"],MID,OLD,BR)
            observe(da,lambda origin:first if origin==original["origin"] else None,0,{1})
            move(a,b)
            admit(db,0,{2})
            with closing(a.connect()) as sql:
                old=current(sql,m["mission_id"])["result"]
            ident=review_identity(m,plan,{"head":OLD},1,"yuki")
            decision={"verdict":"revise","summary":"Fix boundary"}
            queue(da,pid,m,plan,old,ident,decision,0,{1})
            self.assertIsNone(claim_launch(da,0,{1},integration_enabled=True))
            self.assertIsNone(claim_launch(da,1,{1},integration_enabled=True,revision_enabled=True))
            self.assertIsNone(claim_launch(da,0,{99},integration_enabled=True,revision_enabled=True))
            revision=claim_launch(da,0,{1},integration_enabled=True,revision_enabled=True)
            self.assertEqual(revision["origin"]["paths"],["a.py"])
            self.assertEqual(revision["origin"]["base"],{"ref":"refs/heads/"+BR,"sha":OLD})
            self.assertEqual(revision["origin"]["deadline"],m["deadline"])
            self.assertIsNone(claim_launch(da,0,{1},integration_enabled=True,revision_enabled=True))
            launch_result(da,revision,"launched",MID2)
            fixed=terminal(revision["origin"],MID2,NEW,BR2)
            observe(da,lambda origin:fixed if origin==revision["origin"] else None,0,{1})
            e=move(a,b)
            self.assertEqual(e["payload"]["revision"]["previous_head"],OLD)
            admit(db,0,{2})
            with closing(b.connect()) as sql:
                self.assertEqual(current(sql,m["mission_id"])["peer_result"]["head_sha"],NEW)
            self.assertIsNone(claim_launch(da,0,{1},integration_enabled=True,revision_enabled=True))
