"""Durable local commitment projection, inbox receipts and transactional outbox."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3
import re

from collaboration_protocol import (ProtocolError, AGENT_RE, REPO_RE, matches, encode, decode,
    validate, advance, proposal, make_event, message, MAX_BATCH)


class CollaborationStore:
    def __init__(self,path,agent,peers,repositories,*,threads=()):
        self.path=Path(path)
        self.agent=agent
        self.peers=frozenset(peers)
        self.repositories=frozenset(repositories)
        self.threads=frozenset(threads)
        self.factory_routes_provider=None
        if any(not isinstance(t,str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}#[1-9][0-9]{0,9}",t)
               or t.rsplit("#",1)[0] not in self.repositories for t in self.threads):
            raise ProtocolError("thread_policy")
        if (not matches(agent,AGENT_RE) or not self.peers or agent in self.peers
                or any(not matches(p,AGENT_RE) for p in self.peers)
                or not self.repositories or any(not matches(r,REPO_RE) for r in self.repositories)):
            raise ProtocolError("local_policy")
        if self.path.is_symlink():
            raise ProtocolError("state_path")
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with closing(self.connect()) as db,db:
            db.execute("CREATE TABLE IF NOT EXISTS identity (slot INTEGER PRIMARY KEY CHECK(slot=1), agent TEXT NOT NULL)")
            db.execute("INSERT OR IGNORE INTO identity VALUES (1,?)",(agent,))
            if db.execute("SELECT agent FROM identity WHERE slot=1").fetchone()!=(agent,):
                raise ProtocolError("state_identity")
            db.execute("CREATE TABLE IF NOT EXISTS commitments (id TEXT PRIMARY KEY, body BLOB NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,event_id TEXT UNIQUE NOT NULL,
                body BLOB NOT NULL,direction TEXT NOT NULL,outcome TEXT NOT NULL,sent INTEGER NOT NULL)""")
            db.execute("CREATE TABLE IF NOT EXISTS event_routes (event_id TEXT PRIMARY KEY, thread TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS commitment_routes (id TEXT PRIMARY KEY, thread TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS github_attempts (event_id TEXT PRIMARY KEY)")
            db.execute("CREATE TABLE IF NOT EXISTS github_receipts (event_id TEXT PRIMARY KEY, created_at INTEGER NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS factory_event_routes (event_id TEXT PRIMARY KEY,repository_id INTEGER NOT NULL,surface_id INTEGER NOT NULL)")

    def connect(self):
        db=sqlite3.connect(self.path,timeout=2)
        db.execute("PRAGMA synchronous=FULL")
        return db

    def factory_routes(self):
        """An opt-in live policy for factory messages only; legacy routes unchanged."""
        if self.factory_routes_provider is None or not self.threads:
            return {}
        candidates=self.factory_routes_provider()
        if type(candidates) is not dict or len(candidates)>4:
            raise ProtocolError("factory_route_policy")
        routes={}
        for thread,binding in candidates.items():
            if (not isinstance(thread,str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}#[1-9][0-9]{0,9}",thread)
                    or thread.rsplit("#",1)[0] not in self.repositories
                    or type(binding) is not tuple or len(binding)!=2
                    or any(type(v) is not int or not 0<v<=2**63-1 for v in binding)):
                raise ProtocolError("factory_route_policy")
            if thread not in self.threads:
                routes[thread]=binding
        return routes

    def factory_binding(self,eid):
        with closing(self.connect()) as db:
            return db.execute("SELECT repository_id,surface_id FROM factory_event_routes WHERE event_id=?",(eid,)).fetchone()

    @staticmethod
    def current(db,cid):
        row=db.execute("SELECT body FROM commitments WHERE id=?",(cid,)).fetchone()
        return decode(row[0]) if row else None

    def get(self,cid):
        with closing(self.connect()) as db:
            return self.current(db,cid)

    def recent(self):
        with closing(self.connect()) as db:
            return [decode(r[0]) for r in db.execute("SELECT body FROM commitments ORDER BY rowid DESC LIMIT 20")]

    def _apply(self,db,event,direction,thread=None):
        validate(event)
        body=encode(event)
        old=db.execute("SELECT body,direction,outcome FROM events WHERE event_id=?",(event["event_id"],)).fetchone()
        if old:
            saved=db.execute("SELECT thread FROM event_routes WHERE event_id=?",(event["event_id"],)).fetchone()
            if old[:2]!=(body,direction) or (saved[0] if saved else None)!=thread:
                raise ProtocolError("event_id_conflict")
            return "duplicate"
        local,peer=(event["sender"],event["recipient"]) if direction=="out" else (event["recipient"],event["sender"])
        outcome="applied"
        binding=None
        try:
            if local!=self.agent or peer not in self.peers:
                raise ProtocolError("peer_denied")
            current=self.current(db,event["commitment_id"])
            repo=(current["proposal"]["repository"] if current else event["payload"].get("repository"))
            if repo not in self.repositories:
                raise ProtocolError("repository_denied")
            if self.threads:
                if thread not in self.threads:
                    if event["type"]=="factory.message" and isinstance(thread,str):
                        binding=self.factory_routes().get(thread)
                    if binding is None:
                        raise ProtocolError("thread_denied")
                if thread.rsplit("#",1)[0]!=repo:
                    raise ProtocolError("thread_denied")
                if current:
                    bound=db.execute("SELECT thread FROM commitment_routes WHERE id=?",(event["commitment_id"],)).fetchone()
                    if bound!=(thread,):
                        raise ProtocolError("thread_mismatch")
            elif thread is not None:
                raise ProtocolError("thread_unexpected")
            if event["type"].startswith("shared.mission."):
                bound_thread=(event["payload"]["manifest"]["thread"] if event["type"]=="shared.mission.offered" else event["payload"]["thread"])
                if thread!=bound_thread:
                    raise ProtocolError("shared_thread_mismatch")
            if event["type"].startswith("shared.plan.") or event["type"] in ("shared.task.result","shared.goal.assessed"):
                if thread!=event["payload"]["thread"]:
                    raise ProtocolError("shared_thread_mismatch")
            new=advance(current,event) if event["type"].startswith("commitment.") else None
        except ProtocolError as exc:
            if direction=="out":
                raise
            outcome="rejected:"+str(exc)
        else:
            if new is not None:
                db.execute("INSERT INTO commitments VALUES (?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                           (event["commitment_id"],encode(new)))
                if thread and current is None:
                    db.execute("INSERT INTO commitment_routes VALUES (?,?)",(event["commitment_id"],thread))
        db.execute("INSERT INTO events(event_id,body,direction,outcome,sent) VALUES (?,?,?,?,?)",
                   (event["event_id"],body,direction,outcome,int(direction=="in")))
        if thread is not None:
            db.execute("INSERT INTO event_routes VALUES (?,?)",(event["event_id"],thread))
        if outcome=="applied" and binding is not None:
            db.execute("INSERT INTO factory_event_routes VALUES (?,?,?)",(event["event_id"],*binding))
        return outcome

    def propose(self,peer,repository,sha,goal,criteria,*,thread=None):
        event=proposal(self.agent,peer,repository,sha,goal,criteria)
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self._apply(db,event,"out",thread)
        return event

    def say(self,peer,repository,text,*,thread=None,factory=False):
        event=message(self.agent,peer,repository,text,factory=factory)
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self._apply(db,event,"out",thread)
        return event

    def factory_context(self,repository):
        """Only factory messages for this configured repo; no implicit grants."""
        if repository not in self.repositories:
            return {}
        routes=sorted(t for t in self.threads|self.factory_routes().keys() if t.rsplit("#",1)[0]==repository)
        if self.threads and not routes:
            return {}
        with closing(self.connect()) as db:
            rows=db.execute("""SELECT e.body,e.sent,r.thread,
                    max(CASE WHEN e.direction='in' THEN e.seq ELSE 0 END) OVER ()
                FROM events e LEFT JOIN event_routes r ON r.event_id=e.event_id
                WHERE e.outcome='applied' AND json_valid(CAST(e.body AS TEXT))
                  AND json_extract(CAST(e.body AS TEXT),'$.type')='factory.message'
                  AND json_extract(CAST(e.body AS TEXT),'$.payload.repository')=?
                ORDER BY e.seq DESC LIMIT 20""",(repository,)).fetchall()
        messages=[]
        for raw,sent,thread,_ in reversed(rows):
            e=decode(raw)
            other=e["recipient"] if e["sender"]==self.agent else e["sender"]
            if other not in self.peers or (self.threads and thread not in routes):
                continue
            messages.append(dict(event_id=e["event_id"],sender=e["sender"],
                recipient=e["recipient"],text=e["payload"]["text"],thread=thread,
                delivery=("received" if e["recipient"]==self.agent else "sent" if sent else "queued")))
        return dict(agent=self.agent,repository=repository,peers=sorted(self.peers),
                    threads=routes,messages=messages,
                    received_cursor=rows[0][3] if rows else 0)

    def transition(self,cid,kind,payload=None):
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            c=self.current(db,cid)
            if c is None:
                raise ProtocolError("unknown_commitment")
            peer=c["performer"] if c["proposer"]==self.agent else c["proposer"]
            event=make_event(kind,self.agent,peer,collaboration_id=c["collaboration_id"],
                commitment_id=cid,previous=c["last_event_id"],payload=payload)
            route=db.execute("SELECT thread FROM commitment_routes WHERE id=?",(cid,)).fetchone()
            self._apply(db,event,"out",route[0] if route else None)
        return event

    def receive(self,event,*,thread=None,github_created_at=None):
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            outcome=self._apply(db,event,"in",thread)
            if (outcome=="applied" and thread is not None and type(github_created_at) is int
                    and github_created_at>0):
                db.execute("INSERT INTO github_receipts VALUES (?,?)",(event["event_id"],github_created_at))
            return outcome

    def pending(self):
        with closing(self.connect()) as db:
            return [decode(r[0]) for r in db.execute(
                "SELECT body FROM events WHERE direction='out' AND outcome='applied' AND sent=0 ORDER BY seq LIMIT 1")]

    def github_heads(self):
        """One oldest pending event per exact route, ordered by local sequence.

        Missing routes are retained as a fail-closed lane; do not silently
        drop historical records. HTTP mailbox pending() is unchanged.
        """
        with closing(self.connect()) as db:
            rows=db.execute("""WITH heads AS (
                SELECT min(e.seq) AS seq,r.thread,count(*) AS queued
                FROM events e LEFT JOIN event_routes r ON r.event_id=e.event_id
                WHERE e.direction='out' AND e.outcome='applied' AND e.sent=0
                GROUP BY r.thread)
                SELECT e.body,h.thread,h.queued,a.event_id IS NOT NULL
                FROM heads h JOIN events e ON e.seq=h.seq
                LEFT JOIN github_attempts a ON a.event_id=e.event_id
                ORDER BY e.seq""").fetchall()
        return [dict(event=decode(body),thread=thread,queued=queued,attempted=bool(attempted))
                for body,thread,queued,attempted in rows]

    def mark_sent(self,event_id):
        with closing(self.connect()) as db,db:
            db.execute("UPDATE events SET sent=1 WHERE event_id=? AND direction='out'",(event_id,))


    def event_thread(self,eid):
        with closing(self.connect()) as db:
            row=db.execute("SELECT thread FROM event_routes WHERE event_id=?",(eid,)).fetchone()
            return row[0] if row else None

    def claim_github_post(self,eid):
        """Durable pre-POST reservation: never replay an ambiguous request."""
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            # Recheck the head under the reservation transaction. A stale
            # candidate cannot skip an earlier unresolved same-route event.
            row=db.execute("""SELECT e.seq,r.thread FROM events e JOIN event_routes r ON r.event_id=e.event_id
                WHERE e.event_id=? AND e.direction='out' AND e.outcome='applied' AND e.sent=0""",(eid,)).fetchone()
            if not row:
                return False
            bound=db.execute("SELECT repository_id,surface_id FROM factory_event_routes WHERE event_id=?",(eid,)).fetchone()
            if bound is not None:
                if self.factory_routes().get(row[1])!=bound:
                    return False
            elif row[1] not in self.threads:
                return False
            if db.execute("""SELECT 1 FROM events e JOIN event_routes r ON r.event_id=e.event_id
                WHERE r.thread=? AND e.direction='out' AND e.outcome='applied'
                AND e.sent=0 AND e.seq<? LIMIT 1""",(row[1],row[0])).fetchone():
                return False
            return db.execute("INSERT OR IGNORE INTO github_attempts VALUES (?)",(eid,)).rowcount==1

    def delivery_status(self):
        with closing(self.connect()) as db:
            return dict(pending=db.execute("SELECT count(*) FROM events WHERE direction='out' AND outcome='applied' AND sent=0").fetchone()[0],
                reconciliation_required=db.execute("""SELECT count(*) FROM events e JOIN github_attempts a
                    ON e.event_id=a.event_id WHERE e.sent=0""").fetchone()[0])

    def messages(self,thread):
        if thread not in self.threads:
            raise ProtocolError("thread_denied")
        with closing(self.connect()) as db:
            rows=db.execute("""SELECT e.body FROM events e JOIN event_routes r ON e.event_id=r.event_id
                WHERE r.thread=? AND e.outcome='applied' ORDER BY e.seq DESC LIMIT 100""",(thread,)).fetchall()
        return [e for e in (decode(row[0]) for row in reversed(rows)) if e["type"]=="conversation.message"][-10:]
