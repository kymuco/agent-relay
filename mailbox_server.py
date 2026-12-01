"""Neutral durable mailbox. Run behind an HTTPS reverse proxy for remote clients."""
from __future__ import annotations

import argparse
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import sqlite3

from collaboration_protocol import (AGENT_RE, ID_RE, MAX_EVENT_BYTES, MAX_BATCH,
    ProtocolError, matches, encode, decode, validate)

MAX_PENDING=1000


def validate_tokens(tokens):
    if (not isinstance(tokens,dict) or len(tokens)<2
            or any(not matches(k,AGENT_RE) or not isinstance(v,str) or len(v)<32
                   or len(v)>256 or not v.isascii() or any(ord(c)<=32 or ord(c)>=127 for c in v)
                   for k,v in tokens.items()) or len(set(tokens.values()))!=len(tokens)):
        raise ValueError("Provide distinct high-entropy ASCII tokens per agent")
    return dict(tokens)


class Mailbox:
    def __init__(self,path,tokens):
        self.path=Path(path)
        self.tokens=validate_tokens(tokens)
        if self.path.is_symlink():
            raise ValueError("Mailbox path must not be a symlink")
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with closing(self.connect()) as db,db:
            db.execute("""CREATE TABLE IF NOT EXISTS mailbox (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,event_id TEXT UNIQUE NOT NULL,
                recipient TEXT NOT NULL,body BLOB NOT NULL,acked INTEGER NOT NULL DEFAULT 0)""")
            db.execute("CREATE INDEX IF NOT EXISTS inbox_idx ON mailbox(recipient,acked,seq)")

    def connect(self):
        db=sqlite3.connect(self.path,timeout=2)
        db.execute("PRAGMA synchronous=FULL")
        return db

    def authenticate(self,header):
        if not isinstance(header,str) or not header.startswith("Bearer ") or len(header)>263:
            return None
        token=header[7:]
        if not token.isascii():
            return None
        return next((agent for agent,secret in self.tokens.items() if secrets.compare_digest(token,secret)),None)

    def put(self,agent,event):
        validate(event)
        if event["sender"]!=agent or event["recipient"] not in self.tokens:
            raise ProtocolError("sender_or_recipient_denied")
        body=encode(event)
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            old=db.execute("SELECT body FROM mailbox WHERE event_id=?",(event["event_id"],)).fetchone()
            if old:
                if old[0]!=body:
                    raise ProtocolError("event_id_conflict")
                return "duplicate"
            if db.execute("SELECT count(*) FROM mailbox WHERE recipient=? AND acked=0",
                          (event["recipient"],)).fetchone()[0]>=MAX_PENDING:
                raise ProtocolError("inbox_full")
            db.execute("INSERT INTO mailbox(event_id,recipient,body) VALUES (?,?,?)",
                       (event["event_id"],event["recipient"],body))
        return "stored"

    def inbox(self,agent):
        with closing(self.connect()) as db:
            return [decode(r[0]) for r in db.execute(
                "SELECT body FROM mailbox WHERE recipient=? AND acked=0 ORDER BY seq LIMIT ?",
                (agent,MAX_BATCH))]

    def ack(self,agent,ids):
        if (not isinstance(ids,list) or not 1<=len(ids)<=MAX_BATCH
                or any(not matches(i,ID_RE) for i in ids) or len(set(ids))!=len(ids)):
            raise ProtocolError("ack_ids")
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            for eid in ids:
                if db.execute("SELECT recipient FROM mailbox WHERE event_id=?",(eid,)).fetchone()!=(agent,):
                    raise ProtocolError("ack_denied")
            db.executemany("UPDATE mailbox SET acked=1 WHERE event_id=? AND recipient=?",((i,agent) for i in ids))


def make_server(address,mailbox):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(5)
        def log_message(self,*args):
            pass
        def reply(self,status,obj):
            raw=encode(obj)
            self.send_response(status)
            self.send_header("Content-Type","application/json; charset=utf-8")
            self.send_header("Content-Length",str(len(raw)))
            self.send_header("Cache-Control","no-store")
            self.end_headers()
            self.wfile.write(raw)
        def handle_request(self):
            agent=mailbox.authenticate(self.headers.get("Authorization"))
            if agent is None:
                self.reply(401,{"error":"unauthorized"})
                return
            try:
                if self.command=="GET" and self.path=="/v1/inbox":
                    self.reply(200,{"events":mailbox.inbox(agent)})
                    return
                if self.command!="POST" or self.path not in ("/v1/events","/v1/ack"):
                    self.reply(404,{"error":"not_found"})
                    return
                length=int(self.headers.get("Content-Length","0"))
                if self.headers.get("Transfer-Encoding") or not 1<=length<=MAX_EVENT_BYTES:
                    self.reply(413,{"error":"body_size"})
                    return
                raw=self.rfile.read(length)
                if len(raw)!=length:
                    raise ProtocolError("incomplete_body")
                obj=decode(raw)
                if self.path=="/v1/events":
                    self.reply(200,{"status":mailbox.put(agent,obj)})
                else:
                    if not isinstance(obj,dict) or set(obj)!={"event_ids"}:
                        raise ProtocolError("ack_fields")
                    mailbox.ack(agent,obj["event_ids"])
                    self.reply(200,{"status":"acked"})
            except (ValueError,UnicodeError,RecursionError):
                self.reply(400,{"error":"request_rejected"})
            except sqlite3.Error:
                self.reply(503,{"error":"storage_unavailable"})
        do_GET=do_POST=handle_request
    return ThreadingHTTPServer(address,Handler)


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--host",default="127.0.0.1")
    p.add_argument("--port",type=int,default=8765)
    p.add_argument("--db",default=".runtime/mailbox.sqlite3")
    args=p.parse_args(argv)
    if args.host not in ("127.0.0.1","localhost","::1"):
        p.error("Bind to loopback; publish using an HTTPS reverse proxy")
    tokens=decode(os.environ.get("AGENTRELAY_MAILBOX_TOKENS","{}"))
    with make_server((args.host,args.port),Mailbox(args.db,tokens)) as server:
        print("Mailbox listening locally; Ctrl+C to stop.",flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__=="__main__":
    main()
