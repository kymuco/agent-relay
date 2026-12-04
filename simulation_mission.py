"""NA-08.9.5.1: shared mission integration/completion lab.

Only the external native mission observation, HTTP service and cognition/test
observations are fixtures. Production integration/revision/completion ticks,
blob identity checks, result exchange and admission are exercised unchanged.
"""
from __future__ import annotations

import base64
from collections import Counter, deque
from contextlib import closing
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import parse_qs, unquote, urlsplit

import collaboration_tasks as tasks
import collaboration_integration as integration
import collaboration_completion as completion
from collaboration_protocol import encode, decode, manifest_digest, new_id
from test_execution_evidence import normalize_rows
from simulation_lab import SimulationLab, SimulatedGitHub, REPO, ACCOUNTS, BASE


class MissionGitHub(SimulatedGitHub):
    """Small strict GitHub fixture; no actual Git repository or network."""
    def __init__(self, lab):
        super().__init__(lab)
        self.blobs = {}
        self.trees = {}
        self.commits = {}
        self.refs = {"main": BASE["sha"]}
        self.pulls = {}
        self.review_rows = {}
        self.effects = Counter()
        self.lose_result_ref = False
        self.base_tree = self.make_tree({})
        self.commits[BASE["sha"]] = dict(sha=BASE["sha"],
            tree={"sha":self.base_tree},parents=[])

    def blob(self,text):
        raw=text.encode("utf-8")
        sha=hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()
        self.blobs[sha]=dict(sha=sha,encoding="base64",size=len(raw),
                             content=base64.b64encode(raw).decode("ascii"))
        return sha

    def make_tree(self, entries):
        # Synthetic object identity for tree/commit; blob hashes are real.
        sha=hashlib.sha1(encode(dict(kind="fixture_tree",entries=entries))).hexdigest()
        self.trees[sha]=deepcopy(entries)
        return sha

    def make_commit(self,tree,parents,message):
        sha=hashlib.sha1(encode(dict(kind="fixture_commit",tree=tree,
                                     parents=parents,message=message))).hexdigest()
        self.commits[sha]=dict(sha=sha,tree={"sha":tree},parents=[{"sha":p} for p in parents])
        return sha

    def worker_commit(self,origin,branch,text):
        parent=origin["base"]["sha"]
        entries=deepcopy(self.trees[self.commits[parent]["tree"]["sha"]])
        path,=origin["paths"]
        entries[path]=dict(path=path,mode="100644",type="blob",sha=self.blob(text))
        sha=self.make_commit(self.make_tree(entries),[parent],branch)
        if branch in self.refs:
            raise AssertionError("fixture branch already exists")
        self.refs[branch]=sha
        return sha

    def effect(self,actor,kind,key):
        self.effects[(actor,kind,key)]+=1
        self.lab.record(actor,"git_effect",effect=kind,identity=key)

    def request(self,actor,path,body=None):
        prefix="/repos/"+REPO
        url=urlsplit(path)
        if not url.path.startswith(prefix+"/") or "/issues/" in url.path:
            return super().request(actor,path,body)
        if actor in self.offline:
            raise OSError("simulated offline")
        route=unquote(url.path[len(prefix):])
        query=parse_qs(url.query)
        if body is None:
            if route.startswith("/git/ref/heads/"):
                branch=route[len("/git/ref/heads/"):]
                if branch not in self.refs:
                    raise HTTPError(path,404,"not found",{},io.BytesIO())
                value=dict(ref="refs/heads/"+branch,object=dict(type="commit",sha=self.refs[branch]))
            elif route.startswith("/git/commits/"):
                value=self.commits[route.rsplit("/",1)[1]]
            elif route.startswith("/git/trees/"):
                sha=route.rsplit("/",1)[1]
                value=dict(sha=sha,truncated=False,tree=list(self.trees[sha].values()))
            elif route.startswith("/git/blobs/"):
                value=self.blobs[route.rsplit("/",1)[1]]
            elif route=="/pulls":
                branch=query["head"][0].split(":",1)[1]
                base=query["base"][0]
                value=[p for p in self.pulls.values() if p["head"]["ref"]==branch and p["base"]["ref"]==base]
            elif route.startswith("/pulls/") and route.endswith("/reviews"):
                value=self.review_rows[int(route.split("/")[2])]
            else:
                raise AssertionError("unexpected Git fixture read: "+route)
            return deepcopy(value),""
        if route=="/git/refs":
            branch=body["ref"].removeprefix("refs/heads/")
            if branch in self.refs or not branch.startswith(("agentrelay/shared-base-","agentrelay/shared-result-")):
                raise AssertionError("unexpected ref creation")
            if body["sha"] not in self.commits:
                raise AssertionError("unknown commit")
            self.refs[branch]=body["sha"]
            self.effect(actor,"ref",branch)
            if branch.startswith("agentrelay/shared-result-") and self.lose_result_ref:
                self.lose_result_ref=False
                raise OSError("simulated result ref response lost")
            value=dict(ref=body["ref"],object=dict(type="commit",sha=body["sha"]))
        elif route=="/pulls":
            branch,base=body["head"],body["base"]
            if not base.startswith("agentrelay/shared-base-") or branch not in self.refs:
                raise AssertionError("unexpected PR")
            repo=dict(full_name=REPO)
            number=len(self.pulls)+1
            value=dict(number=number,state="open",user={"id":ACCOUNTS[actor]},
                       head=dict(ref=branch,sha=self.refs[branch],repo=repo),
                       base=dict(ref=base,sha=self.refs[base],repo=repo))
            self.pulls[number]=deepcopy(value)
            self.review_rows[number]=[]
            self.effect(actor,"pr",branch)
        elif route.startswith("/pulls/") and route.endswith("/reviews"):
            number=int(route.split("/")[2])
            if body["event"]!="COMMENT" or body["commit_id"]!=self.pulls[number]["head"]["sha"]:
                raise AssertionError("unexpected review")
            value=dict(user={"id":ACCOUNTS[actor]},commit_id=body["commit_id"],
                       state="COMMENTED",body=body["body"])
            self.review_rows[number].append(deepcopy(value))
            self.effect(actor,"review",body["commit_id"])
        elif route=="/git/trees":
            entries=deepcopy(self.trees[body["base_tree"]])
            for entry in body["tree"]:
                if entry["sha"] is None:
                    del entries[entry["path"]]
                else:
                    entries[entry["path"]]=deepcopy(entry)
            sha=self.make_tree(entries)
            value=dict(sha=sha)
            self.effect(actor,"tree",sha)
        elif route=="/git/commits":
            sha=self.make_commit(body["tree"],body["parents"],body["message"])
            value=dict(sha=sha)
            self.effect(actor,"commit",sha)
        else:
            raise AssertionError("unexpected Git fixture write: "+route)
        return deepcopy(value),""


class MissionLab(SimulationLab):
    def __init__(self,root):
        super().__init__(root,revision_enabled=True)
        self.github=MissionGitHub(self)
        self.native={}
        self.model_scripts={n.actor:deque() for n in (self.a,self.b)}
        self.model_calls=[]
        self.test_calls=[]
        self.test_outcomes={}
        self.stop_on_verify=set()

    def produce(self,node,claim,*,text=None,status="completed"):
        """Supply a labeled native observation after a real reservation."""
        if not claim:
            raise AssertionError("missing native reservation")
        origin=claim["origin"]
        key=manifest_digest(origin)
        if key in self.native:
            raise AssertionError("duplicate fixture worker")
        mid=new_id()
        branch=f"agentrelay/bot-{node.owner}/mission-{mid}"
        if text is None:
            text="def utility():\n    return 2\n"
        sha=self.github.worker_commit(origin,branch,text) if status=="completed" else None
        result=dict(shared_origin=deepcopy(origin),owner_user_id=node.owner,
                    repository=REPO,mission_id=mid,status=status,
                    integration={"head_sha":sha} if sha else None,
                    integration_branch=branch if sha else None,
                    completion={"completion_sha256":manifest_digest({"fixture":mid,"head":sha})} if sha else None)
        self.native[key]=result
        tasks.launch_result(node.dialogues,claim,"launched",mid)
        self.record(node.actor,"native_fixture",mission_id=mid,origin_sha256=key,
                    head_sha=sha,status=status)
        self.observe(node)
        return result

    def observe(self,node):
        tasks.observe(node.dialogues,lambda origin:self.native.get(manifest_digest(origin)),
                      node.generation,node.owners)

    def produce_both(self):
        self.agree()
        for node in (self.a,self.b):
            self.produce(node,node.claim_launch())
        self.transfer(self.a,self.b)
        self.transfer(self.b,self.a)

    def queue_model(self,node,purpose,reply):
        self.model_scripts[node.actor].append((purpose,reply))

    def sender(self,node):
        def send(prompt,**kwargs):
            purpose=kwargs["purpose"]
            scripts=self.model_scripts[node.actor]
            if not scripts or scripts[0][0]!=purpose:
                # AssertionError is intentionally not caught by production ticks.
                raise AssertionError("unscripted mission cognition: "+purpose)
            _,reply=scripts.popleft()
            raw=Path(kwargs["media"][0]).read_bytes()
            data=decode(raw)
            cid=f"mission-fixture-{node.actor}-{len(self.model_calls)+1}"
            self.model_calls.append(dict(actor=node.actor,purpose=purpose,
                evidence_sha256=hashlib.sha256(raw).hexdigest(),conversation_id=cid))
            self.record(node.actor,"mission_cognition_fixture",purpose=purpose,
                        evidence_sha256=hashlib.sha256(raw).hexdigest(),conversation_id=cid)
            if kwargs["conversation"] is not None:
                raise AssertionError("mission cognition not isolated")
            if callable(reply):
                reply=reply(data)
            if isinstance(reply,Exception):
                raise reply
            return SimpleNamespace(text=json.dumps(reply),
                    conversation=SimpleNamespace(conversation_id=cid))
        return send

    def verify(self,node,cp,live):
        self.test_calls.append((node.actor,cp["head_sha"]))
        self.record(node.actor,"unittest_fixture",head_sha=cp["head_sha"])
        if node.actor in self.stop_on_verify:
            node.control.stop()
            return None
        outcome=self.test_outcomes.get(node.actor,"passed")
        rows=[dict(test_id="fixture.test_a",outcome="passed"),
              dict(test_id="fixture.test_b",outcome=outcome)]
        failed=outcome=="failed"
        execution=dict(commit_sha=cp["head_sha"],workspace_id="fixture-"+node.actor,
                       preset="unittest",status="failed" if failed else "passed",
                       exit_code=1 if failed else 0,tests_run=2)
        return {**execution,"test_details":normalize_rows(rows,execution)}

    def integration_tick(self,node):
        gen=node.generation
        integration.tick(node.dialogues,node.client,gen,node.owners,
            permitted=lambda:node.control.permits(gen),send=self.sender(node),
            cwa_client=node.client,revision_enabled=True)
        self.record(node.actor,"integration_status",status=integration.status(node.dialogues))

    def completion_tick(self,node):
        gen=node.generation
        result=completion.tick(node.dialogues,node.client,gen,node.owners,
            permitted=lambda:node.control.permits(gen),verify=lambda cp,live:self.verify(node,cp,live),
            send=self.sender(node),cwa_client=node.client)
        self.record(node.actor,"completion_status",status=completion.status(node.dialogues))
        return result

    def pump_integration(self,rounds=4):
        for _ in range(rounds):
            self.integration_tick(self.a)
            self.integration_tick(self.b)
            self.advance(1)

    def pump_completion(self,rounds=4):
        for _ in range(rounds):
            for node in (self.a,self.b):
                self.completion_tick(node)
                self.transfer(node,self.b if node is self.a else self.a)
            self.advance(1)

    def result(self,node):
        with closing(node.store.connect()) as db:
            row=db.execute("SELECT state,completion FROM shared_completion").fetchone()
        return (row[0],decode(row[1]) if row[1] else None) if row else (None,None)

    def review(self,node,verdict="approve"):
        self.queue_model(node,"collaboration.peer_review",
                         dict(verdict=verdict,summary="Controlled fixture review"))

    def goal(self,node,status="satisfied"):
        self.queue_model(node,"collaboration.shared_goal",lambda data:
            dict(criteria=[dict(criterion_id=f"C{i:02d}",status=status,reason="Controlled fixture assessment")
                           for i,_ in enumerate(data["manifest"]["criteria"],1)]))

    @property
    def result_branch(self):
        return "agentrelay/shared-result-"+self.manifest["mission_id"]


def main():
    with tempfile.TemporaryDirectory(prefix="agentrelay-mission-lab-") as tmp:
        lab=MissionLab(tmp)
        lab.produce_both()
        for node in (lab.a,lab.b):
            lab.review(node)
            lab.goal(node)
        lab.pump_integration()
        lab.pump_completion()
        a,b=lab.result(lab.a),lab.result(lab.b)
        if a[0]!="completed" or a!=b:
            raise AssertionError("fixture completion not established")
        print(lab.jsonl())


if __name__=="__main__":
    main()
