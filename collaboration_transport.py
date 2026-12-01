"""Bounded HTTP delivery with durable local receipt before acknowledgement."""
from __future__ import annotations

from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler

from collaboration_protocol import ProtocolError, MAX_EVENT_BYTES, MAX_BATCH, encode, decode, validate


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


class MailboxClient:
    def __init__(self,url,token):
        p=urlsplit(url)
        if (p.scheme not in ("https","http") or not p.hostname or p.username or p.password
                or p.query or p.fragment or p.path not in ("","/")
                or (p.scheme=="http" and p.hostname not in ("127.0.0.1","localhost","::1"))
                or not isinstance(token,str) or not 32<=len(token)<=256
                or not token.isascii() or any(ord(c)<=32 or ord(c)>=127 for c in token)):
            raise ProtocolError("mailbox_configuration")
        self.url=url.rstrip("/")
        self.token=token
        self.opener=build_opener(NoRedirect())

    def request(self,path,body=None):
        request=Request(self.url+path,data=None if body is None else encode(body),
            headers={"Authorization":"Bearer "+self.token,"Content-Type":"application/json"})
        with self.opener.open(request,timeout=5) as response:
            raw=response.read(MAX_EVENT_BYTES*MAX_BATCH+4097)
        if len(raw)>MAX_EVENT_BYTES*MAX_BATCH+4096:
            raise ProtocolError("mailbox_response_size")
        return decode(raw)

    def send(self,event):
        result=self.request("/v1/events",event)
        if result not in ({"status":"stored"},{"status":"duplicate"}):
            raise ProtocolError("mailbox_send_response")

    def inbox(self):
        result=self.request("/v1/inbox")
        if not isinstance(result,dict) or set(result)!={"events"} or not isinstance(result["events"],list) or len(result["events"])>MAX_BATCH:
            raise ProtocolError("mailbox_inbox_response")
        return [validate(e) for e in result["events"]]

    def ack(self,ids):
        if self.request("/v1/ack",{"event_ids":ids})!={"status":"acked"}:
            raise ProtocolError("mailbox_ack_response")


def sync_once(store,client,*,permitted=lambda:True):
    """At-least-once transport, local dedup. No cognition or native work."""
    if not permitted():
        return []
    for event in store.pending():
        if not permitted():
            return []
        client.send(event)
        store.mark_sent(event["event_id"])
    if not permitted():
        return []
    events=client.inbox()
    receipts=[]
    applied=[]
    for event in events:
        if not permitted():
            break
        outcome=store.receive(event)
        receipts.append(event["event_id"])
        if outcome=="applied":
            applied.append(event)
    if receipts and permitted():
        client.ack(receipts)
    return applied
