"""NA-08.9.1 offline negotiation/delivery lab.

Real local stores, control, protocol, GitHub envelope/auth/pagination,
negotiation runtime and task admission. Only clock, HTTP responses and
cognition are substituted. No native execution or real network.
"""
from __future__ import annotations

from collections import Counter, deque
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from agent_control import ControlState
from collaboration_cognition import DialogueStore
from collaboration_state import CollaborationStore
from collaboration_dialogue_runtime import run_dialogue_once
from collaboration_github import GitHubDiscussion, sync_github, extract, render
from collaboration_protocol import manifest_digest
from collaboration_shared import JoinPolicy, configure, start, admit, status
import collaboration_tasks as tasks

REPO = "example/repo"
THREAD = REPO + "#1"
OTHER = REPO + "#2"
ACCOUNTS = {"ragna": 101, "silverwolf": 202}
BASE = {"ref": "refs/heads/main", "sha": "1"*40}
WORK = [
    dict(agent="ragna", goal="Build A", criteria=["Test A"], paths=["a.py"]),
    dict(agent="silverwolf", goal="Build B", criteria=["Test B"], paths=["b.py"]),
]


def propose(data):
    return dict(action="propose_task", tasks=deepcopy(WORK))


def accept(data):
    plan = data["plan"]
    return dict(action="accept_task", plan_id=plan["plan"]["plan_id"],
                plan_sha256=plan["plan_sha256"])


def ignore(data):
    return dict(action="ignore", text="")


class SimulatedGitHub:
    """In-memory issue comment API, with explicit fault boundaries.

    Every HTTP request made by the real GitHubDiscussion is overridden.
    'before' means no comment persisted; 'after' means persisted, response lost.
    These are simulator facts, not facts available to the production client.
    """
    def __init__(self, lab):
        self.lab = lab
        self.rows = {THREAD: [], OTHER: []}
        self.posts = Counter()
        self.fault = {}
        self.offline = set()
        self.next_id = 1

    def inject(self, thread, event=None, *, author=None, body=None):
        if body is None:
            body = render(event)
        if author is None:
            author = ACCOUNTS[event["sender"]]
        row = dict(id=self.next_id, body=body, user={"id": author},
                   created_at=datetime.fromtimestamp(self.lab.now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.next_id += 1
        self.rows[thread].append(row)
        return deepcopy(row)

    def request(self, actor, path, body=None):
        if actor in self.offline:
            raise OSError("simulated offline")
        if path == "/user" and body is None:
            return {"id": ACCOUNTS[actor]}, ""
        url = urlsplit(path)
        for thread in self.rows:
            repo, number = thread.rsplit("#", 1)
            if url.path != f"/repos/{repo}/issues/{number}/comments":
                continue
            if body is None:
                query = parse_qs(url.query)
                size = int(query["per_page"][0])
                page = int(query["page"][0])
                rows = self.rows[thread]
                return deepcopy(rows[(page-1)*size:page*size]), ('rel="next"' if page*size<len(rows) else "")
            event = extract(body["body"])
            if event is None or event["sender"] != actor:
                raise AssertionError("unexpected simulated POST")
            eid = event["event_id"]
            self.posts[eid] += 1
            fault = self.fault.pop(actor, None)
            self.lab.record(actor, "http_post", event_id=eid, event_type=event["type"],
                            route=thread, outcome=fault or "returned")
            if fault == "before":
                raise OSError("simulated lost request")
            row = self.inject(thread, event, body=body["body"])
            if fault == "after":
                raise OSError("simulated lost response")
            return row, ""
        raise AssertionError("unexpected simulated endpoint")


class OfflineGitHubClient(GitHubDiscussion):
    def __init__(self, lab, actor):
        # Deliberately do not construct an HTTP opener. All requests are local.
        self.lab = lab
        self.agent = actor
        self.accounts = dict(ACCOUNTS)
        self.threads = tuple(sorted((THREAD, OTHER)))
        self.authenticated = False

    def request(self, path, body=None):
        return self.lab.github.request(self.agent, path, body)


class Node:
    def __init__(self, lab, actor, owner, peer):
        self.lab, self.actor, self.owner, self.peer = lab, actor, owner, peer
        self.root = lab.root / actor
        self.policy = None if actor == "ragna" else JoinPolicy(owner, 60, 12)
        self.script = deque()
        self.calls = []
        self.unexpected = 0
        self.restart()

    @property
    def generation(self):
        return self.control.generation()

    @property
    def owners(self):
        return {self.owner}

    def restart(self):
        self.store = CollaborationStore(self.root/"collaboration.db", self.actor,
                                        [self.peer], [REPO], threads=[THREAD, OTHER])
        self.dialogues = DialogueStore(self.store, clock=lambda:self.lab.now)
        self.control = ControlState(self.root/"control.json")
        self.client = OfflineGitHubClient(self.lab, self.actor)
        configure(self.dialogues, self.policy, self.generation, self.owners)
        self.lab.record(self.actor, "restart", generation=self.generation)

    def queue(self, *replies):
        self.script.extend(replies)

    def send(self, prompt, **kwargs):
        data = json.loads(prompt.rsplit("Data JSON:\n", 1)[1])
        cid = f"sim-{self.actor}-{len(self.calls)+1}"
        recovery = data.get("recovery") or {}
        self.calls.append(dict(conversation_id=cid, trigger=data.get("trigger"),
                               recovery=deepcopy(recovery), remaining=data["remaining_turns"],
                               manifest_sha256=data.get("manifest_sha256"),
                               plan_sha256=(data.get("plan") or {}).get("plan_sha256"),
                               capabilities=sorted(data.get("capabilities", {})),
                               isolated=kwargs.get("conversation") is None))
        self.lab.record(self.actor, "cognition", **self.calls[-1])
        if not self.script:
            # run_dialogue_once catches model exceptions; the harness checks
            # this counter after every call so an unscripted turn cannot pass.
            self.unexpected += 1
            raise AssertionError("unscripted cognition")
        reply = self.script.popleft()
        reply = reply(data) if callable(reply) else reply
        if not isinstance(reply, str):
            reply = json.dumps(reply, ensure_ascii=False)
        return SimpleNamespace(text=reply, conversation=SimpleNamespace(conversation_id=cid))

    def sync(self):
        generation = self.generation
        try:
            events = sync_github(self.store,self.client,
                permitted=lambda:self.control.permits(generation),
                before_post=lambda eid:self.dialogues.publishable(eid,generation))
        except OSError:
            self.lab.record(self.actor, "sync", outcome="transport_unavailable",
                            **self.store.delivery_status())
            return []
        for e in events:
            self.lab.record(self.actor, "received", event_id=e["event_id"],
                            event_type=e["type"], shared_id=e["collaboration_id"])
        self.lab.record(self.actor, "sync", outcome="returned", **self.store.delivery_status())
        return events

    def admit(self):
        if self.control.paused:
            return
        configure(self.dialogues,self.policy,self.generation,self.owners)
        admitted = admit(self.dialogues,self.policy,self.generation,self.owners,revision_enabled=self.lab.revision_enabled)
        tasks.admit(self.dialogues,self.generation,self.owners)
        self.lab.record(self.actor,"admit",shared_ids=admitted,plan=self.plan_summary())

    def cognize(self, *, work=True):
        gen = self.generation
        ran = run_dialogue_once(self.dialogues,self.control,self.client,self.send,
            generation=gen,permitted=lambda:self.control.permits(gen),
            owners=self.owners,shared_work_enabled=work,shared_integration_enabled=True)
        if self.unexpected:
            raise AssertionError("unscripted cognition")
        self.lab.record(self.actor,"decision",ran=ran,turn=self.last_turn(),session=self.session(),
                        plan=self.plan_summary())
        return ran

    def tick(self, *, work=True):
        self.dialogues.prune(self.generation)
        self.sync()
        self.admit()
        return self.cognize(work=work)

    def session(self):
        rows,_ = status(self.dialogues,self.generation)
        return rows[0] if rows else None

    def plan(self):
        if not self.lab.manifest:
            return None
        with closing(self.store.connect()) as db:
            return tasks.current(db,self.lab.manifest["mission_id"])

    def plan_summary(self):
        p = self.plan()
        if not p:
            return None
        return dict(plan_id=p["plan"]["plan_id"], plan_sha256=manifest_digest(p["plan"]),
                    state=p["state"], launch=p["launch"], mission_id=p["mission_id"])

    def last_turn(self):
        with closing(self.store.connect()) as db:
            row = db.execute("""SELECT t.event_id,t.state,t.reply_id,n.reason
                FROM dialogue_turns t LEFT JOIN negotiation_diagnostics n ON n.event_id=t.event_id
                ORDER BY t.rowid DESC LIMIT 1""").fetchone()
        return dict(zip(("event_id","state","reply_id","reason"),row)) if row else None

    def claim_launch(self):
        gen = self.generation
        claim = self.control.admit(gen,lambda:tasks.claim_launch(
            self.dialogues,gen,self.owners,integration_enabled=True,revision_enabled=self.lab.revision_enabled))
        self.lab.record(self.actor,"native_reservation",origin=claim["origin"] if claim else None)
        return claim


class SimulationLab:
    def __init__(self, root, *, revision_enabled=False):
        self.revision_enabled = revision_enabled
        self.root = Path(root)
        self.now = 1_800_000_000
        self.trace = []
        self.manifest = None
        self.github = SimulatedGitHub(self)
        self.a = Node(self,"ragna",1,"silverwolf")
        self.b = Node(self,"silverwolf",2,"ragna")

    def record(self, actor, kind, **fields):
        self.trace.append(dict(seq=len(self.trace)+1, time=self.now,
                               actor=actor, kind=kind, **deepcopy(fields)))

    def advance(self, seconds):
        if type(seconds) is not int or seconds < 0:
            raise ValueError("virtual time cannot move backwards")
        self.now += seconds
        self.record("lab","clock",seconds=seconds)

    def offer(self, *, turns=12):
        self.manifest = start(self.a.dialogues,self.b.actor,THREAD,30,turns,
            "Build two independent utilities",["Test both"],
            owner=self.a.owner,generation=self.a.generation,message_id=123,
            work_paths=["a.py","b.py"],base=deepcopy(BASE),
            revision_limit=1 if self.revision_enabled else None)
        self.record("ragna","offer",shared_id=self.manifest["mission_id"],
                    manifest_sha256=manifest_digest(self.manifest),deadline=self.manifest["deadline"])
        return self.manifest

    def transfer(self, sender, receiver):
        sender.sync()
        receiver.sync()
        receiver.admit()

    def join(self, *, turns=12):
        self.offer(turns=turns)
        self.transfer(self.a,self.b)
        self.transfer(self.b,self.a)
        return self.manifest

    def propose(self):
        self.a.queue(propose)
        if not self.a.cognize():
            raise AssertionError("expected proposal turn")
        self.transfer(self.a,self.b)

    def accept(self):
        self.b.queue(accept)
        if not self.b.cognize():
            raise AssertionError("expected acceptance turn")
        self.transfer(self.b,self.a)

    def agree(self):
        self.join()
        self.propose()
        self.accept()

    def jsonl(self):
        return "\n".join(json.dumps(row,ensure_ascii=False,sort_keys=True) for row in self.trace)


def main():
    """A normal scenario, with real admission but no developer invocation."""
    with tempfile.TemporaryDirectory(prefix="agentrelay-lab-") as tmp:
        lab = SimulationLab(tmp)
        lab.agree()
        for node in (lab.a,lab.b):
            if not node.claim_launch() or node.claim_launch() is not None:
                raise AssertionError("expected exactly one local reservation")
        print(lab.jsonl())


if __name__ == "__main__":
    main()
