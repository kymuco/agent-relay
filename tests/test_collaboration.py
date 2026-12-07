"""NA-08.1: real loopback HTTP and independent SQLite ledgers, no model."""
import tempfile
import threading
from pathlib import Path
from unittest import TestCase
from urllib.error import HTTPError

from collaboration_protocol import ProtocolError, advance, proposal, make_event, new_id
from collaboration_state import CollaborationStore
from collaboration_transport import MailboxClient, sync_once
from mailbox_server import Mailbox, make_server
from collaboration_runtime import command


class CollaborationTests(TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.tokens={"ragna":"r"*40,"yuki":"y"*40,"other":"o"*40}
        self.repo="example/repo"
        self.mail=Mailbox(self.root/"mail.db",self.tokens)
        self.server=make_server(("127.0.0.1",0),self.mail)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        url=f"http://127.0.0.1:{self.server.server_port}"
        self.clients={k:MailboxClient(url,v) for k,v in self.tokens.items()}
        self.a=self.store("ragna","yuki")
        self.b=self.store("yuki","ragna")

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)

    def store(self,agent,peer):
        return CollaborationStore(self.root/(agent+".db"),agent,[peer],[self.repo])

    def create(self):
        return self.a.propose("yuki",self.repo,"a"*40,"Review exact commit",["Correctness"])

    def sync(self,store):
        return sync_once(store,self.clients[store.agent])

    def exchange(self):
        self.sync(self.a)
        self.sync(self.b)

    def test_factory_notes_round_trip_without_starting_commitment(self):
        sent=self.a.say("yuki",self.repo,"I will implement A; can you handle B?",factory=True)
        self.exchange()
        self.assertEqual(self.b.factory_context(self.repo)["messages"][0]["event_id"],sent["event_id"])
        self.b.say("ragna",self.repo,"My own active goal permits B.",factory=True)
        self.sync(self.b)
        self.sync(self.a)
        self.assertEqual([m["delivery"] for m in self.a.factory_context(self.repo)["messages"]],
                         ["sent","received"])
        self.assertEqual(self.a.recent(),[])
        self.assertEqual(self.b.recent(),[])
        self.assertEqual(self.a.factory_context("other/repo"),{})
        self.assertEqual(self.a.factory_context(self.repo)["peers"],["yuki"])
        cursor=self.a.factory_context(self.repo)["received_cursor"]
        self.assertGreater(cursor,0)
        self.a.say("yuki",self.repo,"New outbound note",factory=True)
        self.assertEqual(self.a.factory_context(self.repo)["received_cursor"],cursor)
        self.assertEqual(self.a.factory_context(self.repo)["messages"][-1]["delivery"],"queued")

    def test_full_commitment_round_trip(self):
        e=self.create()
        cid=e["commitment_id"]
        self.exchange()
        self.assertEqual(self.b.get(cid)["state"],"proposed")
        with self.assertRaisesRegex(ProtocolError,"transition_denied"):
            self.a.transition(cid,"accepted")
        self.b.transition(cid,"accepted")
        self.b.transition(cid,"working")
        self.b.transition(cid,"delivered",{"summary":"Review findings"})
        for _ in range(3):
            self.sync(self.b)
            self.sync(self.a)
        self.assertEqual(self.a.get(cid)["state"],"delivered")
        self.a.transition(cid,"reviewed",{"verdict":"accept","summary":"Received"})
        self.a.transition(cid,"completed")
        self.exchange()
        self.exchange()
        self.assertEqual(self.a.get(cid),self.b.get(cid))
        self.assertEqual(self.b.get(cid)["state"],"completed")

    def test_redelivery_ack_and_restart(self):
        event=self.create()
        self.clients["ragna"].send(event)
        self.clients["ragna"].send(event)
        self.assertEqual(len(self.clients["yuki"].inbox()),1)
        self.assertEqual(self.b.receive(event),"applied")
        self.b=self.store("yuki","ragna")
        self.assertEqual(self.b.receive(event),"duplicate")
        self.clients["yuki"].ack([event["event_id"]])
        self.clients["yuki"].ack([event["event_id"]])
        self.sync(self.a)
        self.assertEqual(self.a.pending(),[])
        self.assertEqual(self.clients["yuki"].inbox(),[])
        self.assertEqual(self.b.get(event["commitment_id"])["state"],"proposed")
        self.assertEqual(Mailbox(self.root/"mail.db",self.tokens).put("ragna",event),"duplicate")

    def test_authenticated_sender_and_recipient_isolation(self):
        e=self.create()
        with self.assertRaises(HTTPError):
            self.clients["other"].send(e)
        self.clients["ragna"].send(e)
        self.assertEqual(self.clients["other"].inbox(),[])
        with self.assertRaises(HTTPError):
            self.clients["other"].ack([e["event_id"]])
        self.assertEqual(len(self.clients["yuki"].inbox()),1)
        with self.assertRaises(HTTPError):
            self.clients["ragna"].send({**e,"payload":{**e["payload"],"goal":"changed"}})

    def test_policy_rejection_and_no_native_actions(self):
        with self.assertRaises(ProtocolError):
            self.a.propose("yuki","other/repo","a"*40,"Review",["test"])
        e=proposal("other","yuki",self.repo,"a"*40,"Review",["test"])
        self.clients["other"].send(e)
        self.assertEqual(self.sync(self.b),[])
        self.assertIsNone(self.b.get(e["commitment_id"]))
        self.assertEqual(self.clients["yuki"].inbox(),[])
        self.assertEqual(self.b.receive(e),"duplicate")

    def test_revision_and_causality(self):
        e=self.create()
        c=advance(None,e)
        with self.assertRaises(ProtocolError):
            advance(c,make_event("accepted","yuki","ragna",collaboration_id=c["collaboration_id"],
                commitment_id=c["commitment_id"],previous=new_id()))
        for kind,sender,recipient,payload in [
            ("accepted","yuki","ragna",{}),("working","yuki","ragna",{}),
            ("delivered","yuki","ragna",{"summary":"findings"}),
            ("reviewed","ragna","yuki",{"verdict":"revise","summary":"clarify"}),
            ("working","yuki","ragna",{}),("cancelled","yuki","ragna",{"summary":"stopped"})]:
            c=advance(c,make_event(kind,sender,recipient,collaboration_id=c["collaboration_id"],
                commitment_id=c["commitment_id"],previous=c["last_event_id"],payload=payload))
        self.assertEqual(c["state"],"cancelled")

    def test_stop_and_command(self):
        text=command(self.a,"propose",f"yuki {self.repo} {'a'*40} | Review | Correctness")
        self.assertIn("outbox",text)
        self.assertEqual(sync_once(self.a,self.clients["ragna"],permitted=lambda:False),[])
        self.assertEqual(self.clients["yuki"].inbox(),[])
        self.assertIn("proposed",command(self.a,"status",""))
        with self.assertRaises(ProtocolError):
            MailboxClient("http://example.com","x"*40)
