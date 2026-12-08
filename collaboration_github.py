"""GitHub issue/PR discussion transport for NA-08.1.1.

No new issue, PR, code write, model invocation or execution grant. Only
explicitly configured existing threads and authenticated account IDs.
"""
from __future__ import annotations

import base64
from copy import copy
from datetime import datetime, timezone
import html
import re
from urllib.request import Request, build_opener
from collaboration_transport import NoRedirect
from collaboration_protocol import (ProtocolError, AGENT_RE, matches, encode, decode,
                                    validate, MAX_EVENT_BYTES)

API="https://api.github.com"
MARKER=re.compile(r"\n\n<!-- agentrelay-v1:([A-Za-z0-9_-]+={0,2}) -->\s*\Z")
PAGE_SIZE=30
MAX_PAGES=34
MAX_RESPONSE_BYTES=8*1024*1024
LOGIN_RE=re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}")


def parse_logins(raw,accounts):
    """Explicit actor-to-login map; names alone are not identity evidence."""
    if not isinstance(raw,str):
        raise ProtocolError("github_logins")
    result={}
    for entry in raw.split(","):
        agent,sep,login=entry.strip().partition("=")
        if not sep or agent not in accounts or agent in result or not matches(login,LOGIN_RE):
            raise ProtocolError("github_logins")
        result[agent]=login
    if set(result)!=set(accounts) or len({v.casefold() for v in result.values()})!=len(result):
        raise ProtocolError("github_logins")
    return result


def render(event,*,mention_login=None):
    validate(event)
    p=event["payload"]
    if event["type"] in ("conversation.message","factory.message"):
        visible=("Factory coordination: " if event["type"]=="factory.message" else "")+p["text"]
    elif event["type"]=="shared.mission.offered":
        m=p["manifest"]
        visible="Shared mission: "+m["goal"]+"\n\n"+"\n".join("- "+x for x in m["criteria"])+"\n\nManifest SHA-256: "+p["manifest_sha256"]
    elif event["type"]=="shared.mission.joined":
        visible="Joined shared mission "+event["collaboration_id"]+" · manifest "+p["manifest_sha256"]
    elif event["type"]=="shared.plan.proposed":
        visible="Proposed division of work:\n\n"+"\n\n".join(t["agent"]+": "+t["goal"]+"\nFiles: "+", ".join(t["paths"]) for t in p["plan"]["tasks"])
    elif event["type"].startswith("shared.plan."):
        visible=event["type"]+" · "+p["plan_id"]+(" · "+p["reason"] if "reason" in p else "")
    elif event["type"]=="shared.goal.assessed":
        visible="Shared goal assessment · "+p["verdict"]+" · "+p["head_sha"]+"\n\n"+"\n".join(str(i+1)+". "+v["status"]+" — "+v["reason"] for i,v in enumerate(p["criteria"]))
    elif event["type"]=="shared.task.result":
        visible="Local mission "+p["status"]+" · "+p["mission_id"]+(" · "+p["head_sha"] if p["head_sha"] else "")
    elif event["type"]=="commitment.proposed":
        visible=p["goal"]+"\n\nCommit: "+p["commit_sha"]+"\n\n"+"\n".join("- "+x for x in p["criteria"])
    else:
        visible=event["type"]+(" — "+p["summary"] if "summary" in p else "")
    # The authoritative machine payload is not inferred from visible prose.
    # Escape HTML, prevent accidental GitHub mentions and preserve Markdown.
    visible=html.escape(visible,quote=False).replace("@","&#64;")
    hidden=base64.urlsafe_b64encode(encode(event)).decode("ascii")
    prefix=""
    if mention_login is not None:
        if event["type"]!="factory.message" or not matches(mention_login,LOGIN_RE):
            raise ProtocolError("github_mention_scope")
        # The only raw @ is Host-generated, outside the model-controlled prose.
        prefix="@"+mention_login+" — "
    return f'**{event["sender"]} → {event["recipient"]}**\n\n{prefix}{visible}\n\n<!-- agentrelay-v1:{hidden} -->'


def extract(body):
    if not isinstance(body,str) or len(body)>65536:
        return None
    m=MARKER.search(body)
    if not m:
        return None
    try:
        raw=base64.b64decode(m.group(1),altchars=b"-_",validate=True)
        if len(raw)>MAX_EVENT_BYTES:
            return None
        return validate(decode(raw))
    except (ValueError,UnicodeError,RecursionError):
        return None


def parse_accounts(raw):
    result={}
    if not isinstance(raw,str):
        raise ProtocolError("github_accounts")
    for pair in raw.split(","):
        agent,sep,value=pair.strip().partition("=")
        if not sep or not matches(agent,AGENT_RE) or agent in result or not re.fullmatch(r"[1-9][0-9]{0,18}",value):
            raise ProtocolError("github_accounts")
        result[agent]=int(value)
    if len(set(result.values()))!=len(result):
        raise ProtocolError("github_accounts")
    return result


class GitHubDiscussion:
    def __init__(self,token,agent,accounts,threads):
        if (not isinstance(token,str) or not 20<=len(token)<=256 or not token.isascii()
                or any(ord(c)<=32 or ord(c)>=127 for c in token)
                or agent not in accounts or not threads
                or any(not matches(k,AGENT_RE) or type(v) is not int or v<=0 for k,v in accounts.items())
                or len(set(accounts.values()))!=len(accounts)):
            raise ProtocolError("github_configuration")
        self.token=token
        self.agent=agent
        self.accounts=dict(accounts)
        self.threads=tuple(sorted(threads))
        if any(not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}#[1-9][0-9]{0,9}",t)
               for t in self.threads):
            raise ProtocolError("github_threads")
        self.opener=build_opener(NoRedirect())
        self.authenticated=False
        self.factory_logins={}
        self.factory_mention_repositories=frozenset()

    def request(self,path,body=None):
        req=Request(API+path,data=None if body is None else encode(body),headers={
            "Authorization":"Bearer "+self.token,"Accept":"application/vnd.github+json",
            "X-GitHub-Api-Version":"2022-11-28","Content-Type":"application/json",
            "User-Agent":"AgentRelay-Collaboration"})
        with self.opener.open(req,timeout=10) as response:
            raw=response.read(MAX_RESPONSE_BYTES+1)
            link=response.headers.get("Link","")
        if len(raw)>MAX_RESPONSE_BYTES:
            raise ProtocolError("github_response_size")
        return decode(raw),link

    def authenticate(self):
        if not self.authenticated:
            data,_=self.request("/user")
            if not isinstance(data,dict) or type(data.get("id")) is not int or data["id"]!=self.accounts[self.agent]:
                raise ProtocolError("github_identity_mismatch")
            self.authenticated=True

    def path(self,thread):
        if thread not in self.threads:
            raise ProtocolError("thread_denied")
        repo,number=thread.rsplit("#",1)
        return f"/repos/{repo}/issues/{number}/comments"

    def comments(self,thread):
        self.authenticate()
        path=self.path(thread)
        rows=[]
        for page in range(1,MAX_PAGES+1):
            data,link=self.request(f"{path}?per_page={PAGE_SIZE}&page={page}")
            if not isinstance(data,list) or len(data)>PAGE_SIZE:
                raise ProtocolError("github_comments_shape")
            if any(not isinstance(c,dict) or type(c.get("id")) is not int for c in data):
                raise ProtocolError("github_comment_identity")
            rows.extend(data)
            if 'rel="next"' not in link and len(data)<PAGE_SIZE:
                break
            if 'rel="next"' not in link:
                # A full last page is followed by an empty page for completeness.
                continue
        else:
            raise ProtocolError("github_thread_scan_limit")
        # GitHub issue comments are ordered by ascending ID/creation. Repeated
        # IDs from an unstable pagination window cause a fail-closed rescan.
        ids=[c["id"] for c in rows]
        if len(ids)!=len(set(ids)):
            raise ProtocolError("github_unstable_scan")
        return sorted(rows,key=lambda c:c["id"])

    def event(self,comment):
        event=extract(comment.get("body"))
        user=comment.get("user")
        if not event or not isinstance(user,dict) or type(user.get("id")) is not int:
            return None
        if self.accounts.get(event["sender"])!=user["id"]:
            return None
        return event

    def factory_mention(self,event):
        """Resolve the configured recipient against its immutable numeric ID."""
        if (event["type"]!="factory.message" or not self.factory_logins
                or event["payload"]["repository"] not in self.factory_mention_repositories):
            return None
        self.authenticate()
        login=self.factory_logins.get(event["recipient"])
        if not matches(login,LOGIN_RE) or event["recipient"]==self.agent:
            raise ProtocolError("github_mention_recipient")
        row,_=self.request("/users/"+login)
        if (not isinstance(row,dict) or type(row.get("id")) is not int
                or row["id"]!=self.accounts.get(event["recipient"])
                or not isinstance(row.get("login"),str)
                or row["login"].casefold()!=login.casefold()):
            raise ProtocolError("github_mention_identity")
        return login

    def post(self,thread,event,*,mention_login=None):
        self.authenticate()
        if event["sender"]!=self.agent:
            raise ProtocolError("github_sender")
        if mention_login is not None:
            if (event["type"]!="factory.message"
                    or event["payload"]["repository"] not in self.factory_mention_repositories
                    or mention_login!=self.factory_logins.get(event["recipient"])):
                raise ProtocolError("github_mention_scope")
        else:
            mention_login=self.factory_mention(event)
        data,_=self.request(self.path(thread),{"body":render(event,mention_login=mention_login)})
        if not isinstance(data,dict) or self.event(data)!=event or type(data.get("id")) is not int:
            raise ProtocolError("github_post_unconfirmed")


def comment_created_at(comment):
    value=comment.get('created_at')
    if not isinstance(value,str):
        return None
    try:
        return int(datetime.strptime(value,'%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc).timestamp())
    except (ValueError,OverflowError,OSError):
        return None


def verify_factory_route(client,thread,binding):
    """Verify exact live repository and open surface before dynamic effects."""
    from collaboration_natural import surface,positive
    repo,number=thread.rsplit("#",1)
    meta,_=client.request(f"/repos/{repo}")
    if (not isinstance(meta,dict) or not positive(meta.get("id"))
            or meta["id"]!=binding[0] or str(meta.get("full_name","")).casefold()!=repo.casefold()):
        raise ProtocolError("factory_repository_changed")
    row,_=client.request(f"/repos/{repo}/issues/{number}")
    item=surface(repo,row)
    if (item["number"]!=int(number) or item["remote_id"]!=binding[1]
            or item["state"]!="open"):
        raise ProtocolError("factory_surface_changed")


def sync_github(store,client,*,permitted=lambda:True,before_post=None):
    """Reconcile exact per-thread FIFO heads, then attempt at most one new POST.

    Ambiguous attempts remain durable and are never blindly replayed. Only
    another configured thread can bypass an unresolved head. All configured
    threads must scan successfully before a new publication; global identity
    and conflicting outgoing event observations still fail closed.
    """
    if not permitted():
        return []
    client.authenticate()
    if (set(client.threads)!=store.threads or client.agent!=store.agent
            or set(client.accounts)!={store.agent,*store.peers}):
        raise ProtocolError("github_policy_mismatch")
    applied=[]
    dynamic=store.factory_routes()
    # Keep the original client and its fixed policy immutable; only this sync
    # can address the independently checked contextual candidates.
    if dynamic:
        client=copy(client)
        client.threads=tuple(sorted(store.threads|dynamic.keys()))
    heads=[]
    for head in store.github_heads():
        thread=head["thread"]
        bound=store.factory_binding(head["event"]["event_id"])
        if bound is not None:
            if dynamic.get(thread)!=bound:
                continue  # retained, no silent fallback or replay
        elif thread not in store.threads:
            raise ProtocolError("github_route_unavailable")
        heads.append(head)
    by_id={h["event"]["event_id"]:h for h in heads}
    found=set()
    scanned=set()
    for thread in client.threads:
        if not permitted():
            return applied
        if thread in dynamic:
            try:
                verify_factory_route(client,thread,dynamic[thread])
                if not permitted():
                    return applied
                comments=client.comments(thread)
            except (OSError,ValueError):
                continue  # one unavailable contextual route cannot block fixed routes
        else:
            comments=client.comments(thread)
        scanned.add(thread)
        for comment in comments:
            if not permitted():
                return applied
            event=client.event(comment)
            if not event or (thread in dynamic and event["type"]!="factory.message"):
                continue
            eid=event["event_id"]
            if eid in by_id:
                head=by_id[eid]
                if event!=head["event"] or thread!=head["thread"]:
                    raise ProtocolError("github_outgoing_identity_conflict")
                found.add(eid)
            if event["recipient"]!=store.agent or event["sender"] not in store.peers:
                continue
            try:
                outcome=store.receive(event,thread=thread,github_created_at=comment_created_at(comment))
            except ProtocolError:
                # An edited or transplanted already-recorded event cannot
                # replace the durable original. Ignore the conflicting copy.
                continue
            if outcome=="applied":
                applied.append(event)
    for head in heads:
        if not permitted():
            return applied
        eid=head["event"]["event_id"]
        if eid in found:
            store.mark_sent(eid)
    # Use the pre-scan heads only: never advance a same-thread successor
    # within this scan. Oldest eligible independent head wins.
    for head in heads:
        if not permitted():
            break
        event=head["event"]
        eid=event["event_id"]
        thread=head["thread"]
        if eid in found or head["attempted"] or thread not in scanned:
            continue
        if before_post is not None and not before_post(eid):
            continue
        if thread in dynamic:
            try:
                if store.factory_routes().get(thread)!=dynamic[thread]:
                    continue
                verify_factory_route(client,thread,dynamic[thread])
            except (OSError,ValueError):
                continue
        mention_login=None
        if getattr(client,"factory_logins",None):
            try:
                mention_login=client.factory_mention(event)
            except (OSError,ValueError):
                continue  # no POST was attempted; retain the queued event
        if not permitted():
            break
        if store.claim_github_post(eid):
            if not permitted():
                break
            if mention_login is None:
                client.post(head["thread"],event)
            else:
                client.post(head["thread"],event,mention_login=mention_login)
            store.mark_sent(eid)
            break
    return applied
