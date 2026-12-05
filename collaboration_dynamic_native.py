"""NA-08.14.3a: bounded local native bridge; no result publication.

The dynamic SQLite journal reserves a single logical launch before crossing
to MissionStore. A missing acknowledgement is never a reason to retry.
Only exact typed origin can reconcile. A Host recovery seal can consume
a provably uncreated origin without replay. Owner opts into development separately.
"""
from contextlib import closing

from collaboration_protocol import encode,decode,manifest_digest,matches,ID_RE,SHA_RE,DIGEST_RE
from collaboration_commitments import require,positive,overlap
from collaboration_tasks import valid_paths
from relay_logging import LOG

DECISIONS=12
TAIL_SECONDS=120
MAX_LAUNCHES=4
WORK_AUTHORITY_SCHEMA="dynamic.native_authority.v1"
ADMISSION_DENIALS=frozenset({"native_mission_unavailable","gateway_native_route_unavailable",
    "gateway_native_origin_denied","gateway_native_repository_denied","gateway_native_ci_required",
    "native_alias_or_deadline","mission_create_rejected","native_admission_rejected"})


def work_authority(scope,actor,generation,limit):
    m=scope["manifest"]
    return dict(schema=WORK_AUTHORITY_SCHEMA,effect="mission.create_isolated",
        objective_id=m["id"],manifest_sha256=manifest_digest(m),
        actor=actor,owner=scope["owner"],generation=generation,
        repository=m["repository"],repository_id=m["repository_id"],
        paths=m["paths"],deadline=scope["deadline"],max_launches=limit,
        max_tasks_per_mission=1,max_worker_turns_per_mission=1,merge_allowed=False)


def origin_for(m,c,actor,owner):
    return dict(shared_id=m["id"],manifest_sha256=manifest_digest(m),plan_id=c["id"],
        plan_sha256=manifest_digest(c["offer"]),actor=actor,paths=c["offer"]["paths"],
        deadline=c["offer"]["deadline"],dynamic=dict(repository=m["repository"],
            accept_event_id=c["last_event_id"],owner=owner))


def resolved_origin(db,neg,scope,c,graph):
    from collaboration_dynamic_chain import dependency_base
    resolved=dependency_base(db,neg,scope,c,graph)
    if resolved is None:
        return None
    base,tree,dep=resolved
    origin=origin_for(scope["manifest"],c,neg.ledger.agent,scope["owner"])
    if base is not None:
        origin["base"]=base
        origin["dynamic"]["base_tree"]=tree
        if dep:
            origin["dynamic"]["dependency"]=dep
    return origin


def same_origin_identity(origin,m,c,actor,owner):
    from collaboration_tasks import valid_origin
    if not valid_origin(origin):
        return False
    core={k:v for k,v in origin.items() if k!="base"}
    core["dynamic"]={k:v for k,v in core["dynamic"].items() if k not in ("base_tree","dependency")}
    return core==origin_for(m,c,actor,owner)


def uncreated_result(origin):
    return dict(mission_id=None,status="not_started",head_sha=None,
        completion_sha256=None,branch=None,semantic_certification=False,
        recovery="sealed_before_mission_creation",origin_sha256=manifest_digest(origin))


class DynamicNative:
    def __init__(self,github):
        self.github=github
        self.neg=github.neg
        self.store=github.store
        with closing(self.store.connect()) as db,db:
            db.execute("""CREATE TABLE IF NOT EXISTS dynamic_work_grants(
                objective_id TEXT PRIMARY KEY,launch_limit INTEGER NOT NULL,authority BLOB)""")
            if "authority" not in {r[1] for r in db.execute("PRAGMA table_info(dynamic_work_grants)")}:
                db.execute("ALTER TABLE dynamic_work_grants ADD COLUMN authority BLOB")
            db.execute("""CREATE TABLE IF NOT EXISTS dynamic_launches(
                objective_id TEXT,commitment_id TEXT,origin BLOB NOT NULL,
                state TEXT NOT NULL,mission_id TEXT,result BLOB,
                PRIMARY KEY(objective_id,commitment_id),UNIQUE(mission_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS dynamic_launch_denials(
                objective_id TEXT,commitment_id TEXT,reason TEXT NOT NULL,
                PRIMARY KEY(objective_id,commitment_id))""")

        from collaboration_dynamic_reporting import initialize
        with closing(self.store.connect()) as db,db:
            initialize(db)

    def queue_report(self,generation,owners,verified):
        from collaboration_dynamic_reporting import queue
        return queue(self,generation,owners,verified)

    def enable(self,oid,limit,*,owner,generation):
        require(matches(oid,ID_RE) and type(limit) is int and 1<=limit<=MAX_LAUNCHES,
                "dynamic_work_limits")
        with closing(self.store.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            scope=self.neg._scope(db,oid,generation,{owner})
            require(scope and scope["manifest"]["repository"] in self.store.repositories
                    and bool(scope["manifest"]["paths"]),"dynamic_work_grant")
            old=db.execute("SELECT launch_limit,authority FROM dynamic_work_grants WHERE objective_id=?",(oid,)).fetchone()
            if old:
                require(old[0]==limit and self.grant_limit(db,scope,generation)==limit,
                    "dynamic_work_grant_conflict")
                return False
            contract=work_authority(scope,self.store.agent,generation,limit)
            db.execute("INSERT INTO dynamic_work_grants(objective_id,launch_limit,authority) VALUES (?,?,?)",
                (oid,limit,encode(contract)))
            return True

    def grant_limit(self,db,scope,generation):
        """Existing local grant only; null means historical pre-contract row."""
        oid=scope["manifest"]["id"]
        row=db.execute("SELECT launch_limit,authority FROM dynamic_work_grants WHERE objective_id=?",(oid,)).fetchone()
        if not row or type(row[0]) is not int or not 1<=row[0]<=MAX_LAUNCHES:
            return None
        limit,raw=row
        if raw is not None and raw!=encode(work_authority(scope,self.store.agent,generation,limit)):
            return None
        used=db.execute("SELECT count(*) FROM dynamic_launches WHERE objective_id=?",(oid,)).fetchone()[0]
        return limit if used<=limit else None

    def _eligible(self,db,scope,c,graph):
        m=scope["manifest"]
        from collaboration_dynamic_completion import frozen
        if frozen(db,m["id"]):
            return False
        task=c["offer"]
        if (c["state"]!="accepted" or task["performer"]!=self.store.agent or task["mode"]!="development"
                or not valid_paths(task["paths"],4) or not set(task["paths"])<=set(m["paths"])
                or not int(self.github.clock())<task["deadline"]<=scope["deadline"]):
            return False
        receipt=db.execute("SELECT number,author_id FROM dynamic_receipts WHERE event_id=?",
                           (c["last_event_id"],)).fetchone()
        if not receipt or receipt[0] not in scope["routes"] or receipt[1]!=self.store.accounts[self.store.agent]:
            return False
        if f'{m["repository"]}#{receipt[0]}' in self.github.legacy_routes:
            return False
        for other in graph.values():
            if other["id"]!=c["id"] and other["state"] in ("accepted","reported","release_requested"):
                if any(overlap(a,b) for a in task["paths"] for b in other["offer"]["paths"]):
                    return False
        return resolved_origin(db,self.neg,scope,c,graph) is not None

    def live_origins(self,generation,owners):
        # Read-only local authorization projection. No remote read, no claim.
        result=set()
        with closing(self.store.connect()) as db:
            db.execute("BEGIN")
            for oid,cid,raw in db.execute("""SELECT l.objective_id,l.commitment_id,l.origin FROM dynamic_launches l
                JOIN dynamic_work_grants g ON g.objective_id=l.objective_id
                WHERE l.state IN ('claimed','launched') AND l.result IS NULL"""):
                s=self.neg._scope(db,oid,generation,owners)
                if (not s or s["manifest"]["repository"] not in self.store.repositories
                        or self.grant_limit(db,s,generation) is None):
                    continue
                graph=self.neg.ledger._graph(db,oid)
                c=graph.get(cid)
                if c and self._eligible(db,s,c,graph) and decode(raw)==resolved_origin(db,self.neg,s,c,graph):
                    result.add(raw.decode("utf-8") if isinstance(raw,bytes) else raw)
        return frozenset(result)

    def claim(self,generation,owners,*,allowed=None):
        now=int(self.github.clock())
        with closing(self.store.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            # One local native lane, including uncertain launches after crash.
            if db.execute("SELECT 1 FROM dynamic_launches WHERE state IN ('claimed','launched') AND result IS NULL").fetchone():
                return None
            for (oid,) in db.execute("SELECT objective_id FROM dynamic_work_grants ORDER BY rowid").fetchall():
                s=self.neg._scope(db,oid,generation,owners)
                if not s or s["manifest"]["repository"] not in self.store.repositories:
                    continue
                m=s["manifest"]
                limit=self.grant_limit(db,s,generation)
                if limit is None or db.execute("SELECT count(*) FROM dynamic_launches WHERE objective_id=?",(oid,)).fetchone()[0]>=limit:
                    continue
                graph=self.neg.ledger._graph(db,oid)
                for cid,c in sorted(graph.items()):
                    if not self._eligible(db,s,c,graph) or db.execute(
                            "SELECT 1 FROM dynamic_launches WHERE objective_id=? AND commitment_id=?",(oid,cid)).fetchone():
                        continue
                    origin=resolved_origin(db,self.neg,s,c,graph)
                    if origin is None or (allowed is not None and not allowed(origin)):
                        continue
                    if "dependency" in origin["dynamic"]:
                        # No new launch from a stale/edited predecessor route.
                        dep=origin["dynamic"]["dependency"]
                        route=db.execute("SELECT number FROM dynamic_receipts WHERE event_id=?",(dep["ack_event_id"],)).fetchone()
                        seen=db.execute("SELECT observed_at,body FROM dynamic_route_context WHERE repository_id=? AND number=?",
                                        (m["repository_id"],route[0])).fetchone() if route else None
                        if not seen or not 0<=now-seen[0]<=120 or not decode(seen[1])["usable"]:
                            continue
                    if origin["deadline"]-now<TAIL_SECONDS+60:
                        continue
                    receipt=db.execute("SELECT number FROM dynamic_receipts WHERE event_id=?",
                                       (c["last_event_id"],)).fetchone()
                    route=db.execute("SELECT observed_at,body FROM dynamic_route_context WHERE repository_id=? AND number=?",
                                     (m["repository_id"],receipt[0])).fetchone()
                    if not route or not 0<=now-route[0]<=120 or not decode(route[1])["usable"]:
                        continue
                    db.execute("INSERT INTO dynamic_launches VALUES (?,?,?,'claimed',NULL,NULL)",(oid,cid,encode(origin)))
                    return dict(objective_id=oid,commitment_id=cid,origin=origin,owner=s["owner"],
                                repository=m["repository"],repository_id=m["repository_id"],
                                number=receipt[0],task=c["offer"])
        return None

    def launched(self,claim,mid=None,*,blocked=False,reason=None):
        require((blocked and mid is None) or (not blocked and matches(mid,ID_RE)),"dynamic_launch_result")
        require(reason is None or (blocked and reason in ADMISSION_DENIALS),"dynamic_launch_reason")
        with closing(self.store.connect()) as db,db:
            changed=db.execute("""UPDATE dynamic_launches SET state=?,mission_id=?
                WHERE objective_id=? AND commitment_id=? AND origin=? AND state='claimed'""",
                ("blocked" if blocked else "launched",mid,claim["objective_id"],claim["commitment_id"],
                 encode(claim["origin"]))).rowcount==1
            if changed and reason is not None:
                db.execute("INSERT INTO dynamic_launch_denials VALUES (?,?,?)",
                           (claim["objective_id"],claim["commitment_id"],reason))
            return changed

    def observe(self,lookup):
        with closing(self.store.connect()) as db:
            rows=db.execute("""SELECT l.objective_id,l.commitment_id,l.origin,l.mission_id,o.owner,o.body
                FROM dynamic_launches l JOIN dynamic_objectives o ON o.id=l.objective_id
                WHERE l.state IN ('claimed','launched') AND l.result IS NULL""").fetchall()
        for oid,cid,raw,mid,owner,mraw in rows:
            origin=decode(raw)
            m=lookup(origin)
            if (not m or m.get("shared_origin")!=origin or m.get("owner_user_id")!=owner
                    or m.get("repository")!=decode(mraw)["repository"]
                    or not matches(m.get("mission_id"),ID_RE) or (mid and mid!=m["mission_id"])):
                continue
            status=m.get("status")
            result=None
            if status in ("completed","expired","revoked","invalidated"):
                head=(m.get("integration") or {}).get("head_sha")
                digest=(m.get("completion") or {}).get("completion_sha256")
                completion=m.get("completion") or {}
                from mission_continuation import digest as record_digest
                if status=="completed" and not (matches(head,SHA_RE) and matches(digest,DIGEST_RE)
                        and completion.get("mission_id")==m["mission_id"]
                        and completion.get("repository")==m["repository"]
                        and completion.get("head_sha")==head
                        and completion.get("branch")==m.get("integration_branch")
                        and completion.get("original_goal")==m.get("goal")
                        and completion.get("original_criteria")==m.get("criteria")
                        and record_digest({k:v for k,v in completion.items() if k!="completion_sha256"})==digest):
                    # Inconsistent terminal observation: never certify it.
                    status="unknown"
                result=dict(mission_id=m["mission_id"],status=status,head_sha=head,
                            completion_sha256=digest,branch=m.get("integration_branch"),
                            semantic_certification=False)
                if status=="completed" and "base" in origin and (
                        (m.get("integration") or {}).get("initial_base_sha")!=origin["base"]["sha"]
                        or (m.get("integration") or {}).get("base_tree")!=origin["dynamic"]["base_tree"]):
                    result["status"]="unknown"
                if result["status"]=="completed":
                    from collaboration_dynamic_evidence import project
                    descriptor=project(m,origin)
                    if descriptor is not None:
                        result["evidence"]=descriptor
                    elif completion.get("completion_kind")=="host_admitted_remote_model_assessment":
                        # Never downgrade a remote completion into an
                        # evidence-free success report. Preserve the local
                        # terminal observation as qualified unknown.
                        result["status"]="unknown"
            with closing(self.store.connect()) as db,db:
                db.execute("""UPDATE dynamic_launches SET state=?,mission_id=?,result=?
                    WHERE objective_id=? AND commitment_id=? AND origin=? AND result IS NULL""",
                    ("observed" if result else "launched",m["mission_id"],encode(result) if result else None,
                     oid,cid,raw))

    def recover_uncreated(self,missions):
        """Only called by the serialized Host tick, after exact observation.

        A seal committed in MissionStore survives a lost acknowledgement.
        Never touch a launched row or a claim that names a mission ID.
        No refunds; retain the original commitment reservation forever.
        """
        with closing(self.store.connect()) as db:
            rows=db.execute("""SELECT objective_id,commitment_id,origin
                FROM dynamic_launches WHERE state='claimed' AND mission_id IS NULL AND result IS NULL
                ORDER BY rowid""").fetchall()
        for oid,cid,raw in rows:
            origin=decode(raw)
            require(origin["shared_id"]==oid and origin["plan_id"]==cid
                and origin["actor"]==self.store.agent,"dynamic_recovery_identity")
            if not missions.seal_uncreated_dynamic_origin(origin):
                continue
            with closing(self.store.connect()) as db,db:
                db.execute("""UPDATE dynamic_launches SET state='observed',result=?
                    WHERE objective_id=? AND commitment_id=? AND origin=? AND state='claimed'
                    AND mission_id IS NULL AND result IS NULL""",
                    (encode(uncreated_result(origin)),oid,cid,raw))

    def status(self,owner):
        lines=[]
        with closing(self.store.connect()) as db:
            for oid,limit in db.execute("""SELECT g.objective_id,g.launch_limit FROM dynamic_work_grants g
                JOIN dynamic_objectives o ON o.id=g.objective_id WHERE o.owner=?""",(owner,)):
                rows=db.execute("SELECT commitment_id,state,mission_id,result FROM dynamic_launches WHERE objective_id=?",
                                (oid,)).fetchall()
                lines.append(f"Native · {oid} · launches {len(rows)}/{limit}")
                for cid,state,mid,raw in rows:
                    r=decode(raw) if raw else {}
                    report=db.execute("""SELECT o.state FROM dynamic_native_reports n JOIN dynamic_outbox o
                        ON o.id=n.event_id WHERE n.objective_id=? AND n.commitment_id=?""",(oid,cid)).fetchone()
                    denial=db.execute("SELECT reason FROM dynamic_launch_denials WHERE objective_id=? AND commitment_id=?",
                                      (oid,cid)).fetchone()
                    lines.append(f"{cid} · {state} · mission {mid or '-'} · result {r.get('status','-')}"
                                 + (f" · reason {denial[0]}" if denial else "")
                                 + (f" · HEAD {r['head_sha']}" if r.get("head_sha") else "")
                                 + (f" · report {report[0]}" if report else " · report pending" if raw else ""))
        return "\n".join(lines)[:1700]


def tick(host,bridge,generation):
    """Use real NA-07 admission; no network or model calls under control lock."""
    from mission_state import MissionRequest,MissionRejected
    if host.missions is None:
        return
    def step():
        policy=host._mission_policy(generation)
        active=host.missions.latest(policy)
        bridge.observe(host.missions.by_shared_origin)
        bridge.recover_uncreated(host.missions)
        from project_commitment_execution import reconcile,allowed
        reconcile(host,bridge)
        if not policy.execution_enabled or (active and active["status"]=="active"):
            return
        from project_distributed_activity import advance
        direction=getattr(host,"project_shared_direction",None)
        if direction is not None:
            advance(direction,bridge,policy)
        claim=bridge.claim(generation,policy.owners,allowed=lambda origin:allowed(host,origin,policy))
        if not claim:
            return
        aliases=[k for k,v in policy.projects.items() if v==claim["repository"]]
        minutes=(claim["origin"]["deadline"]-int(host.missions.clock())-TAIL_SECONDS)//60
        task=claim["task"]
        def block(reason):
            bridge.launched(claim,blocked=True,reason=reason)
            LOG.warning("Dynamic native admission blocked · %s · %s",claim["commitment_id"],reason)
        if len(aliases)!=1 or minutes<1:
            block("native_alias_or_deadline")
            return
        req=MissionRequest(aliases[0],minutes,DECISIONS,1,1,
            task["goal"]+"\nModify only these exact paths: "+", ".join(task["paths"])+". Do not merge.",
            tuple(task["criteria"]))
        try:
            from gateway_isolation import isolated
            from gateway_route_fence import route_required
            thread=f'{claim["repository"]}#{claim["number"]}'
            if isolated(host) or route_required(host,req.project,claim["repository"]):
                host._colab_work_policy(req,thread,generation,dynamic_claim=claim)
            else:
                host._colab_work_policy(req,thread,generation)
        except ValueError as exc:
            reason=str(exc)
            block(reason if reason in ADMISSION_DENIALS else "native_admission_rejected")
            return
        try:
            # Fresh policy after reservation includes only admitted exact origins.
            mission=host.missions.create(req,owner_user_id=claim["owner"],message_id=None,
                policy=host._mission_policy(generation),arm_cognition=True,admission_preview=True,
                execution_grant=True,arm_review=True,integration=True,format_recovery=True,
                autonomous=True,auto_completion=True,auto_evidence=True,shared_origin=claim["origin"])
        except (MissionRejected,ValueError):
            block("mission_create_rejected")
            return
        # SQLite/I/O failures propagate, leaving claimed for reconciliation.
        bridge.launched(claim,mission["mission_id"])
        reconcile(host,bridge)
    host.control.admit(generation,step)
