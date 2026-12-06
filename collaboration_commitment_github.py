"""NA-08.14.2b: explicit existing-surface GitHub negotiation pilot.

No creation, merge, code changes, native grants or automatic objective join.
Bounded complete per-thread scans only; incomplete history blocks new effects.
"""
from contextlib import closing
import re
import hashlib
import threading
import time

from collaboration_commitments import CommitmentLedger,objective,require,positive
from collaboration_commitment_negotiation import Negotiation,read_message,MARKER,run_turn
from collaboration_protocol import ProtocolError,decode,encode,matches,ID_RE
from collaboration_natural import surface,comment,route

PAGE=50
PAGES=2
MAX_ROUTES=8


class GitHubNegotiation:
    def __init__(self,store,request,*,clock=time.time,legacy_routes=(),source_review=False,objective_assessment=False,objective_completion=False,multiple_objectives=False,priority_attention=False,durable=False):
        self.store,self.request,self.clock=store,request,clock
        self.legacy_routes=set(x.casefold() for x in legacy_routes)
        self.neg=Negotiation(CommitmentLedger(store.path,store.agent,store.accounts,clock=clock),
                             context_required=True)
        self.next_poll=0
        self._scan_lock=threading.Lock()
        self.multiple_objectives=multiple_objectives
        self.priority_attention=priority_attention
        from collaboration_attention import initialize as initialize_attention
        with closing(store.connect()) as db,db:
            initialize_attention(db)
        from collaboration_dynamic_chain import initialize
        with closing(store.connect()) as db,db:
            initialize(db)
        self.objective_completion=None
        from collaboration_dynamic_completion import initialize as initialize_completion
        with closing(store.connect()) as db,db:
            initialize_completion(db)
        if objective_completion:
            require(objective_assessment,"objective_completion_requires_assessment")
            from collaboration_dynamic_completion import Completion
            self.objective_completion=Completion(self)
        self.objective_assessment=None
        self.neg.objective_assessment_enabled=objective_assessment
        if objective_assessment:
            from collaboration_dynamic_objective import ObjectiveAssessment
            self.objective_assessment=ObjectiveAssessment(self,durable=durable)
        self.source_review=None
        if source_review:
            from collaboration_dynamic_review import SourceReview
            self.source_review=SourceReview(self,durable=durable)

    def register(self,m,routes,turn_limit,*,owner,generation):
        objective(m)
        repo=self.store.allowed(m["repository"])
        require(isinstance(routes,list) and 1<=len(routes)<=MAX_ROUTES and all(positive(x) for x in routes)
                and routes==sorted(set(routes)) and type(turn_limit) is int and 1<=turn_limit<=24,
                "dynamic_routes")
        # The v1 outbox lives in a different database. Do not mix formal
        # protocols on a route until a common reservation mechanism exists.
        require(not any(f"{repo}#{n}" in self.legacy_routes for n in routes),"dynamic_legacy_route")
        from collaboration_attention import check_registration
        with closing(self.store.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            pin=db.execute("SELECT remote_id FROM natural_repos WHERE repo=?",(repo,)).fetchone()
            require(pin==(m["repository_id"],),"dynamic_repository_not_observed")
            check_registration(db,m,routes,generation=generation,now=int(self.clock()),multiple=self.multiple_objectives)
            self.neg.ledger._register(db,m,owner,generation,m["deadline"])
            self.neg._enable(db,m["id"],owner,generation,routes,turn_limit)
        return m["id"]

    def close(self,oid,owner):
        require(matches(oid,ID_RE),"dynamic_id")
        return self.neg.ledger.close(oid,owner)

    def status(self,owner,generation):
        lines=["Dynamic negotiation · no execution"]
        with closing(self.store.connect()) as db:
            rows=db.execute("""SELECT o.id,o.body,n.routes,n.used,n.turn_limit FROM dynamic_objectives o
                JOIN dynamic_negotiation n ON n.objective_id=o.id WHERE o.owner=? ORDER BY o.rowid DESC LIMIT 8""",(owner,)).fetchall()
            for oid,raw,routes,used,limit in rows:
                m=decode(raw)
                if m["repository"] not in self.store.repositories:
                    continue
                v=self.neg.ledger.view(oid,owner=owner,generation=generation)
                counts=dict(db.execute("SELECT state,count(*) FROM dynamic_outbox WHERE objective_id=? GROUP BY state",(oid,)))
                prepared=db.execute("""SELECT count(*) FROM dynamic_outbox o JOIN dynamic_dispatch d ON d.event_id=o.id
                    WHERE o.objective_id=? AND o.state='claimed' AND d.state='prepared'""",(oid,)).fetchone()[0]
                lines.append(f"{oid} · {m['repository']} · routes {decode(routes)} · live={v['authority_live']}"
                    f" · turns {used}/{limit} · queued {counts.get('queued',0)} · prepared {prepared}"
                    f" · uncertain {counts.get('claimed',0)-prepared}")
                last=db.execute("""SELECT trigger,state FROM dynamic_turns WHERE objective_id=?
                    AND state!='coalesced' ORDER BY rowid DESC LIMIT 1""",(oid,)).fetchone()
                if last:
                    safe_states={"claimed","interrupted","waiting","queued","format_recoverable",
                                 "format_failed","transport_failed","discarded","identity_failed"}
                    state=last[1] if last[1] in safe_states else "unknown"
                    attempt=re.fullmatch(r"format-recovery:[0-9a-f]{32}:([12])",last[0])
                    recovery=int(attempt[1]) if attempt else 0
                    detail=""
                    if attempt or state=="format_recoverable":
                        detail=f" · format recovery {recovery}/2"
                        if state=="format_recoverable" and (recovery==2 or used>=limit):
                            detail+=" · budget exhausted"
                    lines.append("Cognition · "+state+detail)
                attention=db.execute("SELECT last_slot,selected_at,visits FROM dynamic_attention WHERE objective_id=?",(oid,)).fetchone()
                if attention:
                    lines.append(f"Attention · slot {attention[0]} · selected {attention[2]} times · at {attention[1]}")
                    priority=db.execute("SELECT reason,score FROM dynamic_attention_priority WHERE objective_id=?",(oid,)).fetchone()
                    if priority:
                        lines.append(f"Priority · {priority[0]} · score {priority[1]}")
                for c in v["commitments"]:
                    lines.append(f"{c['id']} · {c['offer']['performer']} · {c['offer']['mode']} · {c['state']}"
                        + (" · expired unresolved (not released)" if c["expired_unresolved"] else
                           " · deadline elapsed" if c["expired"] else ""))
                from collaboration_dynamic_review import projection
                for review in projection(db,oid):
                    assessment=review["assessment"] or {}
                    lines.append(f'{review["commitment_id"]} · source review {review["state"]}'
                                 + (f' · {assessment["verdict"]}' if assessment else ""))
                if "chain" in m:
                    lines.append("Chain · root "+m["chain"]["base"]["sha"][:12]+" · CI "+str(m["chain"]["ci"]["workflow_id"]))
                    for cid,state in db.execute("""SELECT a.commitment_id,x.state FROM dynamic_chain_acks a
                        JOIN dynamic_outbox x ON x.id=a.event_id WHERE a.objective_id=?""",(oid,)):
                        lines.append(f"{cid} · dependency acknowledgement {state}")
                from collaboration_dynamic_objective import projection as objective_projection
                for evaluation in objective_projection(db,oid):
                    assessment=evaluation["assessment"] or {}
                    lines.append("Objective assessment "+evaluation["state"]
                                 + (" · "+assessment["recommendation"] if assessment else ""))
                completed=db.execute("SELECT body FROM dynamic_objective_completions WHERE objective_id=?",(oid,)).fetchone()
                if completed:
                    rec=decode(completed[0])
                    lines.append("Objective agreed complete · "+rec["candidate"]["head_sha"][:12]+" · "+rec["completion_sha256"][:12])
                else:
                    intent=db.execute("""SELECT x.state FROM dynamic_completion_intents i
                        JOIN dynamic_outbox x ON x.id=i.event_id WHERE i.objective_id=?""",(oid,)).fetchone()
                    if intent:
                        count=db.execute("SELECT count(*) FROM dynamic_completion_votes WHERE objective_id=?",(oid,)).fetchone()[0]
                        lines.append(f"Completion vote {intent[0]} · {count}/2 observed · local negotiation frozen")
                for number in decode(routes):
                    r=db.execute("SELECT body FROM dynamic_route_context WHERE repository_id=? AND number=?",
                                 (m["repository_id"],number)).fetchone()
                    lines.append(f"#{number} · {decode(r[0])['state'] if r else 'not_observed'}")
        return "\n".join(lines)[:3700]

    def scopes(self,generation,owners):
        with closing(self.store.connect()) as db:
            result=[]
            for (oid,) in db.execute("SELECT objective_id FROM dynamic_negotiation ORDER BY objective_id"):
                s=self.neg._scope(db,oid,generation,owners)
                if s and s["manifest"]["repository"] in self.store.repositories:
                    result.append(s)
            return result

    def get(self,path,permitted):
        require(permitted(),"dynamic_stopped")
        v,link=self.request(path)
        require(permitted(),"dynamic_stopped")
        return v,link

    def identity(self,m,permitted):
        user,_=self.get("/user",permitted)
        require(isinstance(user,dict) and positive(user.get("id")) and user["id"]==self.store.accounts[self.store.agent],
                "dynamic_account")
        repo=self.store.allowed(m["repository"])
        meta,_=self.get(f"/repos/{repo}",permitted)
        require(isinstance(meta,dict) and positive(meta.get("id")) and meta["id"]==m["repository_id"]
                and route(meta.get("full_name"),repo),"dynamic_repository")
        return repo

    def record_context(self,m,number,value):
        with closing(self.store.connect()) as db,db:
            db.execute("""INSERT INTO dynamic_route_context VALUES (?,?,?,?)
                ON CONFLICT(repository_id,number) DO UPDATE SET observed_at=excluded.observed_at,body=excluded.body""",
                (m["repository_id"],number,int(self.clock()),encode(value)))

    def scan_route(self,m,number,repo,control,generation,owners,permitted):
        path=f"/repos/{repo}/issues/{number}"
        target=surface(repo,self.get(path,permitted)[0])
        require(target["number"]==number,"dynamic_surface")
        rows=[]
        complete=False
        for page in range(1,PAGES+1):
            data,link=self.get(f"{path}/comments?per_page={PAGE}&page={page}",permitted)
            require(isinstance(data,list) and len(data)<=PAGE and isinstance(link,str),"dynamic_page")
            rows.extend(data)
            if 'rel="next"' not in link:
                complete=True
                break
        parsed=[]
        seen=set()
        for raw in rows:
            row=comment(repo,raw,target)
            require(row["remote_id"] not in seen,"dynamic_unstable_page")
            seen.add(row["remote_id"])
            parsed.append((row,raw.get("body")))
        # Compare historical receipts even if the current comment lost its
        # marker or disappeared from a bounded scan. No silent rewrite.
        with closing(self.store.connect()) as db:
            known=dict(db.execute("""SELECT r.remote_id,r.body FROM dynamic_receipts r
                JOIN dynamic_events e ON e.event_id=r.event_id
                WHERE r.repository_id=? AND r.number=? AND e.objective_id=?
                UNION ALL SELECT r.remote_id,r.body FROM dynamic_receipts r
                JOIN dynamic_completion_votes v ON v.event_id=r.event_id
                WHERE r.repository_id=? AND r.number=? AND v.objective_id=?""",
                (m["repository_id"],number,m["id"],m["repository_id"],number,m["id"])))
        actual={row["remote_id"]:body for row,body in parsed}
        receipt_conflicts=sum(actual.get(rid)!=body for rid,body in known.items())
        # Use chronological remote IDs to make predecessor admission stable.
        # Retry rejected causal events on a later complete scan, not POST.
        failed=receipt_conflicts
        for row,body in sorted(parsed,key=lambda x:x[0]["remote_id"]):
            if row["author_id"] not in self.store.accounts.values():
                continue
            try:
                e=read_message(body)
                if not e or e.get("objective_id")!=m["id"]:
                    continue
                if not permitted():
                    return False
                control.admit(generation,lambda:self.neg.observe(body,author_id=row["author_id"],
                    repository=repo,repository_id=m["repository_id"],number=number,remote_id=row["remote_id"],
                    generation=generation,owners=owners))
            except (ValueError,TypeError,KeyError,RecursionError,UnicodeError):
                failed+=1
        # Closed routes can reconcile already observed effects but cannot
        # advertise new work. Expose only visible text to the model.
        by_id={v:k for k,v in self.store.accounts.items()}
        excerpts=[]
        for row,body in parsed[-6:]:
            if isinstance(body,str):
                if row["body_state"]=="protocol_marker":
                    body=MARKER.sub("",body) if MARKER.search(body) else None
                elif row["body_state"]!="natural":
                    body=None
            excerpts.append(dict(id=row["remote_id"],actor=by_id.get(row["author_id"]),
                                 text=body[:1200] if isinstance(body,str) else None))
        usable=complete and not failed and target["state"]=="open"
        value=dict(usable=usable,state="ready" if usable else "incomplete" if not complete else
                   "unresolved_events" if failed else "closed",number=number,kind=target["surface_kind"],
                   title=target["title"],description=(target.get("text") or "")[:1500],
                   target_sha256=hashlib.sha256(encode(target)).hexdigest(),comments=excerpts,
                   # Full bounded history digest catches edits outside excerpts.
                   history_sha256=hashlib.sha256(encode([r for r,_ in parsed])).hexdigest())
        if permitted():
            control.admit(generation,lambda:self.record_context(m,number,value))
        return usable

    def scan(self,control,*,generation,owners,permitted,objective_id=None):
        # The worker's targeted authority scan must not interleave context
        # invalidation or page observations with the normal polling scan.
        if not self._scan_lock.acquire(blocking=False):
            return set()
        try:
            return self._scan(control,generation=generation,owners=owners,
                permitted=permitted,objective_id=objective_id)
        finally:
            self._scan_lock.release()

    def _scan(self,control,*,generation,owners,permitted,objective_id=None):
        verified=set()
        def invalidate():
            with closing(self.store.connect()) as db,db:
                db.execute("UPDATE dynamic_route_context SET body=?",(encode({"usable":False,"state":"not_verified_this_scan"}),))
        if not permitted():
            return verified
        control.admit(generation,invalidate)
        for s in self.scopes(generation,owners):
            m=s["manifest"]
            if objective_id is not None and m["id"]!=objective_id:
                continue
            try:
                repo=self.identity(m,permitted)
            except (OSError,ValueError,TypeError,KeyError,UnicodeError):
                # One unreachable repository must not block another slot.
                continue
            for number in s["routes"]:
                if f"{repo}#{number}" in self.legacy_routes:
                    continue
                # Invalidate before I/O: a failed scan must not leave a
                # previously ready context eligible for new effects.
                if not permitted():
                    return verified
                control.admit(generation,lambda:self.record_context(m,number,{"usable":False,"state":"scanning"}))
                try:
                    ok=self.scan_route(m,number,repo,control,generation,owners,permitted)
                except (OSError,ValueError,TypeError,KeyError,UnicodeError):
                    if permitted():
                        control.admit(generation,lambda:self.record_context(m,number,{"usable":False,"state":"scan_failed"}))
                    continue
                if ok:
                    verified.add((m["repository_id"],number))
        return verified

    def scan_authority(self,control,*,generation,owners,permitted,manifest,routes):
        """Targeted read-only network scan. No model turn or POST.

        Invalidate only this scope. Return exact context rows from this
        complete scan, or None. A concurrent normal scan fails closed.
        """
        if not self._scan_lock.acquire(blocking=False):
            return None
        try:
            scope=next((s for s in self.scopes(generation,owners)
                if s["manifest"]["id"]==manifest["id"]),None)
            if (not scope or scope["manifest"]!=manifest
                    or tuple(scope["routes"])!=tuple(routes) or not permitted()):
                return None
            def invalidate():
                with closing(self.store.connect()) as db,db:
                    db.execute("BEGIN IMMEDIATE")
                    for number in routes:
                        db.execute("""INSERT INTO dynamic_route_context VALUES (?,?,?,?)
                            ON CONFLICT(repository_id,number) DO UPDATE SET
                            observed_at=excluded.observed_at,body=excluded.body""",
                            (manifest["repository_id"],number,int(self.clock()),
                            encode({"usable":False,"state":"authority_scan"})))
                return True
            if control.admit(generation,invalidate) is not True:
                return None
            repo=self.identity(manifest,permitted)
            for number in routes:
                if (f"{repo}#{number}" in self.legacy_routes or not permitted()
                        or not self.scan_route(manifest,number,repo,control,generation,owners,permitted)):
                    return None
            if not permitted():
                return None
            return self.authority_context(manifest,routes)
        except (OSError,ValueError,TypeError,KeyError,UnicodeError):
            return None
        finally:
            self._scan_lock.release()

    def authority_context(self,manifest,routes):
        """Exact local observations, not a new remote read or authority."""
        from collaboration_commitment_negotiation import uncertain_route
        from collaboration_protocol import DIGEST_RE
        rows=[]
        with closing(self.store.connect()) as db:
            db.execute("BEGIN")
            now=int(self.clock())
            for number in routes:
                row=db.execute("""SELECT observed_at,body FROM dynamic_route_context
                    WHERE repository_id=? AND number=?""",
                    (manifest["repository_id"],number)).fetchone()
                if not row or not 0<=now-row[0]<=120:
                    return None
                value=decode(row[1])
                if (value.get("usable") is not True or value.get("state")!="ready"
                        or value.get("number")!=number
                        or not matches(value.get("target_sha256"),DIGEST_RE)
                        or not matches(value.get("history_sha256"),DIGEST_RE)
                        or uncertain_route(db,manifest["repository"],manifest["repository_id"],number)):
                    return None
                rows.append((number,row[0],row[1]))
        return tuple(rows)

    def tick(self,control,client,send,*,generation,owners,permitted,forbidden_ids=(),native=None,temporary_decisions=False,host=None):
        if not permitted():
            return False
        control.admit(generation,lambda:self.neg.recover_prepared(generation,owners))
        if not self.scopes(generation,owners):
            return False
        # A single existing collaboration lane owns this adapter. Throttle
        # scans; cognition and publication need a fresh complete scan.
        now=self.clock()
        if now<self.next_poll:
            return False
        self.next_poll=now+30
        from collaboration_attention import select
        selected=control.admit(generation,lambda:select(self,generation,owners,native=native))
        if not selected:
            return False
        verified=self.scan(control,generation=generation,owners=owners,permitted=permitted,objective_id=selected)
        if not verified or not permitted():
            return False
        completion_progress=False
        if self.objective_completion is not None:
            completion_progress=self.objective_completion.tick(control,
                generation=generation,owners=owners,verified=verified,permitted=permitted)
        from collaboration_dynamic_completion import frozen
        with closing(self.store.connect()) as db:
            waiting=frozen(db,selected)
        if not waiting and native is not None:
            require(native.github is self,"dynamic_report_bridge")
            control.admit(generation,lambda:native.queue_report(generation,owners,verified))
        if not waiting and self.source_review is not None:
            from collaboration_dynamic_chain import queue_ack
            queue_ack(self,control,generation=generation,owners=owners,verified=verified,permitted=permitted)
        p=control.admit(generation,lambda:self.neg.reserve(generation,owners,verified=verified,
                                                           allow_native_reports=native is not None,
                                                           allow_chain_acks=self.source_review is not None,
                                                           allow_completion=self.objective_completion is not None,
                                                           tracked=True))
        if p:
            if not permitted() or not control.admit(generation,lambda:self.neg.begin_dispatch(p,generation,owners)):
                return True
            # Beyond this boundary a crash or failure is ambiguous. Do
            # not retry a POST merely because its receipt is missing.
            if not permitted():
                return True
            path=f"/repos/{p['repository']}/issues/{p['number']}"
            raw,_=self.request(path+"/comments",{"body":p["body"]})
            # Receipt must be exact; a lost/malformed response stays claimed.
            target=surface(p["repository"],self.get(path,permitted)[0])
            require(target["number"]==p["number"],"dynamic_surface")
            row=comment(p["repository"],raw,target)
            require(raw.get("body")==p["body"] and row["author_id"]==self.store.accounts[self.store.agent],
                    "dynamic_receipt")
            if permitted():
                control.admit(generation,lambda:self.neg.observe(p["body"],author_id=row["author_id"],
                    repository=p["repository"],repository_id=p["repository_id"],number=p["number"],
                    remote_id=row["remote_id"],generation=generation,owners=owners))
            return True
        if waiting or completion_progress:
            return completion_progress
        from collaboration_cognitive_runtime import enabled
        durable_args=dict(host=host,selected_objective=selected) if enabled(host) else {}
        if self.source_review is not None and self.source_review.tick(control,client,send,
                generation=generation,owners=owners,permitted=permitted,verified=verified,
                forbidden_ids=forbidden_ids,**durable_args):
            return True
        if self.objective_assessment is not None and self.objective_assessment.tick(control,client,send,
                generation=generation,owners=owners,permitted=permitted,verified=verified,
                forbidden_ids=forbidden_ids,**durable_args):
            return True
        return run_turn(self.neg,control,client,send,generation=generation,owners=owners,
                        permitted=permitted,forbidden_ids=forbidden_ids,
                        **({"temporary_decisions":True,"selected_objective":selected} if temporary_decisions else {}))
