"""Durable local commitment projection, inbox receipts and transactional outbox."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3

from collaboration_protocol import (ProtocolError, AGENT_RE, REPO_RE, matches, encode, decode,
    validate, advance, proposal, make_event, MAX_BATCH)


class CollaborationStore:
    def __init__(self,path,agent,peers,repositories):
        self.path=Path(path)
        self.agent=agent
        self.peers=frozenset(peers)
        self.repositories=frozenset(repositories)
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

    def connect(self):
        db=sqlite3.connect(self.path,timeout=2)
        db.execute("PRAGMA synchronous=FULL")
        return db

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

    def _apply(self,db,event,direction):
        validate(event)
        body=encode(event)
        old=db.execute("SELECT body,direction,outcome FROM events WHERE event_id=?",(event["event_id"],)).fetchone()
        if old:
            if old[:2]!=(body,direction):
                raise ProtocolError("event_id_conflict")
            return "duplicate"
        local,peer=(event["sender"],event["recipient"]) if direction=="out" else (event["recipient"],event["sender"])
        outcome="applied"
        try:
            if local!=self.agent or peer not in self.peers:
                raise ProtocolError("peer_denied")
            current=self.current(db,event["commitment_id"])
            repo=(current["proposal"]["repository"] if current else event["payload"].get("repository"))
            if repo not in self.repositories:
                raise ProtocolError("repository_denied")
            new=advance(current,event)
        except ProtocolError as exc:
            if direction=="out":
                raise
            outcome="rejected:"+str(exc)
        else:
            db.execute("INSERT INTO commitments VALUES (?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                       (event["commitment_id"],encode(new)))
        db.execute("INSERT INTO events(event_id,body,direction,outcome,sent) VALUES (?,?,?,?,?)",
                   (event["event_id"],body,direction,outcome,int(direction=="in")))
        return outcome

    def propose(self,peer,repository,sha,goal,criteria):
        event=proposal(self.agent,peer,repository,sha,goal,criteria)
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self._apply(db,event,"out")
        return event

    def transition(self,cid,kind,payload=None):
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            c=self.current(db,cid)
            if c is None:
                raise ProtocolError("unknown_commitment")
            peer=c["performer"] if c["proposer"]==self.agent else c["proposer"]
            event=make_event(kind,self.agent,peer,collaboration_id=c["collaboration_id"],
                commitment_id=cid,previous=c["last_event_id"],payload=payload)
            self._apply(db,event,"out")
        return event

    def receive(self,event):
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            return self._apply(db,event,"in")

    def pending(self):
        with closing(self.connect()) as db:
            return [decode(r[0]) for r in db.execute(
                "SELECT body FROM events WHERE direction='out' AND sent=0 ORDER BY seq LIMIT 1")]

    def mark_sent(self,event_id):
        with closing(self.connect()) as db,db:
            db.execute("UPDATE events SET sent=1 WHERE event_id=? AND direction='out'",(event_id,))
