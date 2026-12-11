"""NA-09.6a: durable owner-scoped project activity allowances.

The grant ledger bounds future project planning/mission admission. No
scheduler or MissionStore dispatch consumes it in this slice. A reservation
is not a mission, model call, or proof of execution.
"""
import json
import re
import uuid

from project_kernel import canonical,ident,require
from project_mission_fence import paused
from project_knowledge import number
import project_standing_authority as standing_authority

HEX64=re.compile(r"[0-9a-f]{64}")
MAX_MINUTES=1440
MAX_PLANS=24
MAX_MISSIONS=12
MAX_LIVE=4
PAGE=10
MISSION_LIMITS=dict(max_minutes=30,max_tasks=1,max_worker_turns=1,max_decisions=12)
KINDS=("plan","mission")
RUNTIME_POLICY="continuous_activity_v1"
AUTHORITY_SCHEMA="project.standing_authority.v1"
EFFECTS={"plan":"project.plan","mission":"mission.create_isolated"}


def authority_contract(limits,gateway_scope_sha256=None):
    """Derive the typed ceiling; remote authority is never inferred from v1."""
    if gateway_scope_sha256 is not None:
        return dict(schema="project.gateway-standing-authority.v1",
            effects=[("mission.create_gateway_isolated" if k=="mission" else EFFECTS[k])
                     for k in KINDS if limits[k]>0],
            gateway_scope_sha256=gateway_scope_sha256)
    return dict(schema=AUTHORITY_SCHEMA,
        effects=[EFFECTS[k] for k in KINDS if limits[k]>0])


def authority_valid(g):
    """Legacy grants retain only their original typed budget semantics.

    An explicit unknown/mismatched contract is never interpreted as legacy.
    This is validation of trusted journal records, not a tamper-proof store.
    """
    if not isinstance(g,dict):
        return False
    if standing_authority.is_standing(g):
        return standing_authority.valid(g)
    if type(g.get("expires_at")) is not int:
        return False
    limits=g.get("limits")
    if (not isinstance(limits,dict) or set(limits)!=set(KINDS)
            or not all(type(limits[k]) is int and 0<=limits[k]<=maximum
                for k,maximum in (("plan",MAX_PLANS),("mission",MAX_MISSIONS)))
            or not any(limits.values())
            or canonical(g.get("per_mission"))!=canonical(MISSION_LIMITS)
            or g.get("scope")!="isolated_branches_only"
            or any(g.get(k) is not False for k in
                ("merge_allowed","peer_delegation_allowed","auto_renew"))):
        return False
    if "gateway_scope_sha256" in g:
        from project_gateway_scope import REMOTE_SETTLEMENT_POLICY
        sha=g["gateway_scope_sha256"]
        return (isinstance(sha,str) and HEX64.fullmatch(sha) is not None
            and limits["mission"]>0 and g.get("runtime_policy")==RUNTIME_POLICY
            and g.get("settlement_policy")==REMOTE_SETTLEMENT_POLICY
            and canonical(g.get("authority_contract"))==canonical(authority_contract(limits,sha)))
    from project_gateway_scope import REMOTE_SETTLEMENT_POLICY
    if g.get("settlement_policy")==REMOTE_SETTLEMENT_POLICY:
        return False
    return ("authority_contract" not in g
        or canonical(g["authority_contract"])==canonical(authority_contract(limits)))


def permits_kind(g,kind):
    return (kind in KINDS and authority_valid(g) and
            (standing_authority.permits(g,kind) if standing_authority.is_standing(g)
             else g["limits"][kind]>0))


class AgencyStore:
    def __init__(self,kernel):
        self.kernel=kernel
        with kernel.transaction(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS project_agency_grants(
                seq INTEGER PRIMARY KEY AUTOINCREMENT,id TEXT UNIQUE NOT NULL,
                objective_id TEXT NOT NULL REFERENCES project_objectives(id),
                owner INTEGER NOT NULL,chat INTEGER NOT NULL,
                body TEXT NOT NULL,revoked_at INTEGER,revoked_message_id INTEGER)""")
            db.execute("""CREATE TABLE IF NOT EXISTS project_agency_debits(
                seq INTEGER PRIMARY KEY AUTOINCREMENT,id TEXT UNIQUE NOT NULL,
                grant_id TEXT NOT NULL REFERENCES project_agency_grants(id),
                objective_id TEXT NOT NULL REFERENCES project_objectives(id),
                kind TEXT NOT NULL CHECK(kind IN ('plan','mission')),
                opportunity TEXT NOT NULL,created_at INTEGER NOT NULL,
                UNIQUE(objective_id,kind,opportunity))""")

    def _objective(self,db,oid,owner,policy,*,writable=False):
        row=db.execute("SELECT project_id,goal,criteria FROM project_objectives WHERE id=?",
            (ident(oid),)).fetchone()
        require(row is not None,"agency_objective")
        p=self.kernel.project(db,row[0],owner,policy,writable=writable)
        return p,dict(id=oid,goal=row[1],criteria=json.loads(row[2]))

    @staticmethod
    def _used(db,gid):
        used=dict.fromkeys(KINDS,0)
        used.update(db.execute("SELECT kind,count(*) FROM project_agency_debits WHERE grant_id=? GROUP BY kind",
            (gid,)))
        return used

    def _view(self,db,row,policy,now):
        gid,oid,owner,chat,raw,revoked,msg=row
        g=json.loads(raw)
        require((gid,oid,owner,chat)==(g["id"],g["objective"]["id"],g["owner"],g["chat"])
            and g["agent_id"]==self.kernel.journal.agent_id,"agency_grant_identity")
        require(authority_valid(g),"agency_authority_contract")
        used=self._used(db,gid)
        standing=standing_authority.is_standing(g)
        if standing:
            require(raw==canonical(g) and standing_authority.receipt_valid(db,g),
                    "agency_standing_receipt")
            require(all(not n or permits_kind(g,k) for k,n in used.items()),"agency_budget_corrupt")
            remaining=standing_authority.remaining(db,g,now)
        else:
            remaining={k:g["limits"][k]-used[k] for k in KINDS}
            require(all(n>=0 for n in remaining.values()),"agency_budget_corrupt")
        if revoked is not None:
            state="revoked"
        elif g.get("runtime_policy") is not None and (g["runtime_policy"]!=RUNTIME_POLICY or not policy.agency_runtime_enabled):
            state="runtime_disabled"
        elif g["generation"]!=policy.generation:
            state="generation_changed"
        elif owner not in policy.owners or chat!=policy.chat_id:
            state="scope_changed"
        elif not standing_authority.parent_time_live(g,now) or (standing and not standing_authority.clock_valid(db,now)):
            state="expired" if not standing and now>=g["expires_at"] else "clock_invalid"
        else:
            try:
                p,o=self._objective(db,oid,owner,policy,writable=True)
                state="live" if (o==g["objective"] and
                    all(p[k]==v for k,v in g["project"].items())) else "scope_changed"
            except ValueError as exc:
                if str(exc) not in ("agency_objective","project_not_found","project_scope_changed"):
                    raise
                state="scope_changed"
            if state=="live" and "gateway_scope_sha256" in g:
                from project_gateway_scope import route_live
                if not route_live(db,g,policy):
                    state="gateway_route_unavailable"
            if state=="live":
                if not standing and not any(remaining.values()):
                    state="exhausted"
                elif paused(db,owner,chat,g["project"]["alias"],g["project"]["repository"]):
                    state="paused"
        eligible={k:state=="live" and permits_kind(g,k) and remaining[k]>0
            and (k!="mission" or (policy.execution_enabled and (standing or g["expires_at"]-now>=60))) for k in KINDS}
        from project_commitment_mapping import mapped
        if mapped(db,oid):
            eligible["mission"]=False
        view=dict(grant=g,state=state,used=used,remaining=remaining,eligible=eligible,
            revoked_at=revoked,revoked_message_id=msg,
            dispatch_implemented=g.get("runtime_policy")==RUNTIME_POLICY and policy.agency_runtime_enabled)
        if standing:
            view["remaining_kind"]="profile_rolling_window"
            view["window_seconds"]=standing_authority.WINDOW_SECONDS
        return view

    @staticmethod
    def _row(db,gid):
        return db.execute("""SELECT id,objective_id,owner,chat,body,revoked_at,revoked_message_id
            FROM project_agency_grants WHERE id=?""",(gid,)).fetchone()

    def start(self,oid,minutes,plans,missions,*,owner,policy,message_id,automatic=False,
              gateway_scope_sha256=None,standing=False):
        oid=ident(oid)
        require(type(standing) is bool,"agency_standing_mode")
        if standing:
            require(minutes is None and type(plans) is int and plans in (0,1)
                    and type(missions) is int and missions==1 and automatic is True
                    and gateway_scope_sha256 is not None,"agency_standing_limits")
        else:
            require(type(minutes) is int and 1<=minutes<=MAX_MINUTES
                and type(plans) is int and 0<=plans<=MAX_PLANS
                and type(missions) is int and 0<=missions<=MAX_MISSIONS
                and plans+missions>0,"agency_limits")
        require(type(automatic) is bool,"agency_runtime_mode")
        request=dict(objective_id=oid,minutes=minutes,plans=plans,missions=missions)
        if automatic:
            request["runtime_policy"]=RUNTIME_POLICY
        if gateway_scope_sha256 is not None:
            require(automatic and missions>0 and isinstance(gateway_scope_sha256,str)
                    and HEX64.fullmatch(gateway_scope_sha256),"agency_gateway_authority")
            request["gateway_scope_sha256"]=gateway_scope_sha256
        if standing:
            request=standing_authority.request(oid,bool(plans),gateway_scope_sha256)
        def apply(db,now):
            if standing:
                require(standing_authority.clock_valid(db,now),"agency_standing_clock")
            p,o=self._objective(db,oid,owner,policy,writable=True)
            from project_mission_fence import exists
            if exists(db,"project_gateway_objective_scopes") and db.execute(
                    "SELECT 1 FROM project_gateway_objective_scopes WHERE objective_id=?",(oid,)).fetchone():
                require(gateway_scope_sha256 is not None,"gateway_objective_scope_required")
            require(not missions or policy.execution_enabled,"agency_execution_disabled")
            from project_commitment_mapping import mapped
            require(not missions or not mapped(db,oid),"mapped_commitment_execution_not_admitted")
            if automatic:
                require(policy.agency_runtime_enabled,"agency_runtime_disabled")
                require(gateway_scope_sha256 is not None or not missions
                    or p["alias"] in policy.agency_evidence_projects,"agency_runtime_requires_evidence_project")
            if gateway_scope_sha256 is not None:
                from project_gateway_scope import route_live
                require(route_live(db,dict(project=p,objective=o,owner=owner,chat=policy.chat_id,
                    agent_id=self.kernel.journal.agent_id,generation=policy.generation,
                    gateway_scope_sha256=gateway_scope_sha256),policy),"agency_gateway_route_unavailable")
            require(not paused(db,owner,policy.chat_id,p["alias"],p["repository"]),"agency_project_paused")
            # No implicit replacement of a live allowance. Retain all expired,
            # exhausted and revoked grants. The cap includes paused grants.
            count=0
            for row in db.execute("""SELECT id,objective_id,owner,chat,body,revoked_at,revoked_message_id
                FROM project_agency_grants WHERE revoked_at IS NULL"""):
                v=self._view(db,row,policy,now)
                if standing_authority.is_standing(v["grant"]):
                    require(row[1]!=oid,"agency_already_live")
                if v["state"] in ("live","paused"):
                    count+=1
                    require(row[1]!=oid,"agency_already_live")
            require(count<MAX_LIVE,"agency_capacity")
            gid=uuid.uuid4().hex
            g=dict(id=gid,agent_id=self.kernel.journal.agent_id,owner=owner,chat=policy.chat_id,
                generation=policy.generation,source_message_id=message_id,
                project={k:p[k] for k in ("id","alias","repository")},
                objective=o,created_at=now,expires_at=None if standing else now+minutes*60,
                limits=None if standing else dict(plan=plans,mission=missions),
                per_mission=dict(MISSION_LIMITS),scope="isolated_branches_only",
                merge_allowed=False,peer_delegation_allowed=False,auto_renew=False)
            g["authority_contract"]=(standing_authority.contract(bool(plans),gateway_scope_sha256)
                if standing else authority_contract(g["limits"],gateway_scope_sha256))
            if automatic:
                g["runtime_policy"]=RUNTIME_POLICY
            if gateway_scope_sha256 is not None:
                from project_gateway_scope import REMOTE_SETTLEMENT_POLICY
                g["gateway_scope_sha256"]=gateway_scope_sha256
                g["settlement_policy"]=dict(REMOTE_SETTLEMENT_POLICY)
            elif missions and p["alias"] in policy.agency_evidence_projects:
                from project_agency_settlement import SETTLEMENT_POLICY
                g["settlement_policy"]=dict(SETTLEMENT_POLICY)
            require(authority_valid(g),"agency_authority_contract")
            db.execute("""INSERT INTO project_agency_grants(id,objective_id,owner,chat,body)
                VALUES (?,?,?,?,?)""",(gid,oid,owner,policy.chat_id,canonical(g)))
            return gid
        return self.kernel.change(owner,policy,message_id,
            "agency_standing_started" if standing else "agency_started",request,apply)

    def start_standing(self,oid,scope_sha,*,owner,policy,message_id,planning=False):
        require(type(planning) is bool,"agency_standing_mode")
        return self.start(oid,None,int(planning),1,owner=owner,policy=policy,message_id=message_id,
            automatic=True,gateway_scope_sha256=scope_sha,standing=True)

    @staticmethod
    def apply_revoke(db,gid,now,message_id):
        """Internal effect; caller must validate owner, scope and transaction."""
        require(db.in_transaction,"agency_transaction_required")
        db.execute("""UPDATE project_agency_grants SET revoked_at=?,revoked_message_id=?
            WHERE id=? AND revoked_at IS NULL""",(now,message_id,gid))
        from project_mission_fence import invalidate
        from project_agency_planning import invalidate_plans
        invalidate(db,now)
        invalidate_plans(db,now,grant_id=gid)

    def revoke(self,gid,*,owner,policy,message_id):
        gid=ident(gid)
        def apply(db,now):
            row=self._row(db,gid)
            require(row is not None and row[2:4]==(owner,policy.chat_id),"agency_not_found")
            # Revocation remains possible after repository reconfiguration.
            self._objective(db,row[1],owner,policy)
            self.apply_revoke(db,gid,now,message_id)
            return gid
        return self.kernel.change(owner,policy,message_id,"agency_revoked",dict(grant_id=gid),apply)

    def reserve(self,db,gid,kind,opportunity,policy,*,now=None):
        """Internal debit primitive. Caller owns BEGIN IMMEDIATE and must
        atomically bind the admitted operation in this same transaction.
        None means denied or already used, never permission to retry.
        Not connected to a scheduler in NA-09.6a.
        """
        require(db.in_transaction,"agency_transaction_required")
        gid=ident(gid)
        require(kind in KINDS and isinstance(opportunity,str) and HEX64.fullmatch(opportunity),
            "agency_opportunity")
        now=int(self.kernel.clock()) if now is None else now
        row=self._row(db,gid)
        if row is None:
            return None
        v=self._view(db,row,policy,now)
        if not v["eligible"][kind]:
            return None
        if db.execute("""SELECT 1 FROM project_agency_debits
            WHERE objective_id=? AND kind=? AND opportunity=?""",(row[1],kind,opportunity)).fetchone():
            return None
        did=uuid.uuid4().hex
        db.execute("""INSERT INTO project_agency_debits(id,grant_id,objective_id,kind,opportunity,created_at)
            VALUES (?,?,?,?,?,?)""",(did,gid,row[1],kind,opportunity,now))
        return dict(id=did,grant_id=gid,objective_id=row[1],kind=kind,opportunity=opportunity,
            reserved_at=now,deadline=standing_authority.deadline(v["grant"],now,kind),execution_dispatched=False)

    def status(self,oid,*,owner,policy,before=None):
        self.kernel.scope(owner,policy)
        require(before is None or type(before) is int and 0<before<1<<62,"agency_cursor")
        with self.kernel.transaction() as db:
            self._objective(db,oid,owner,policy)
            rows=db.execute("""SELECT seq,id,objective_id,owner,chat,body,revoked_at,revoked_message_id
                FROM project_agency_grants WHERE objective_id=? AND (? IS NULL OR seq<?)
                ORDER BY seq DESC LIMIT ?""",(oid,before,before,PAGE+1)).fetchall()
            now=int(self.kernel.clock())
            return dict(items=[self._view(db,r[1:],policy,now) for r in rows[:PAGE]],
                next_before=rows[PAGE-1][0] if len(rows)>PAGE else None)

    def show(self,gid,*,owner,policy,before=None):
        self.kernel.scope(owner,policy)
        require(before is None or type(before) is int and 0<before<1<<62,"agency_cursor")
        with self.kernel.transaction() as db:
            row=self._row(db,ident(gid))
            require(row is not None and row[2:4]==(owner,policy.chat_id),"agency_not_found")
            self._objective(db,row[1],owner,policy)
            v=self._view(db,row,policy,int(self.kernel.clock()))
            rows=db.execute("""SELECT seq,id,kind,opportunity,created_at FROM project_agency_debits
                WHERE grant_id=? AND (? IS NULL OR seq<?) ORDER BY seq DESC LIMIT ?""",
                (gid,before,before,PAGE+1)).fetchall()
            v.update(debits=[dict(zip(("seq","id","kind","opportunity","created_at"),r)) for r in rows[:PAGE]],
                next_before=rows[PAGE-1][0] if len(rows)>PAGE else None)
            return v


def command(agency,verb,arg,*,owner,policy,message_id):
    args=dict(owner=owner,policy=policy)
    words=arg.split()
    if verb=="agency-gateway-stand":
        require(len(words) in (2,3) and (len(words)==2 or words[2]=="plan"),"agency_syntax")
        gid=agency.start_standing(words[0],words[1],message_id=message_id,planning=len(words)==3,**args)
        return "Standing Gateway authority recorded · "+gid+" · until revoked; bounded child operations; no execution observed"
    if verb=="agency-gateway-run":
        require(len(words)==5,"agency_syntax")
        gid=agency.start(words[0],*(number(w) for w in words[1:4]),message_id=message_id,
                         automatic=True,gateway_scope_sha256=words[4],**args)
        return "Gateway activity allowance recorded · "+gid+" · automatic admission enabled; no execution observed"
    if verb in ("agency-start","agency-run"):
        require(len(words)==4,"agency_syntax")
        auto=verb=="agency-run"
        gid=agency.start(words[0],*(number(w) for w in words[1:]),message_id=message_id,automatic=auto,**args)
        return "Activity allowance recorded · "+gid+(" · continuous admission enabled; no execution observed" if auto
            else " · manual admission only; automatic dispatch not implemented for this allowance")
    if verb=="agency-revoke":
        require(len(words)==1,"agency_syntax")
        agency.revoke(words[0],message_id=message_id,**args)
        return "Activity allowance revoked · no further reservations; bound native mission invalidated if active"
    require(len(words) in (1,2),"agency_syntax")
    before=number(words[1]) if len(words)==2 else None
    if verb=="agency-show":
        v=agency.show(words[0],before=before,**args)
        return canonical(v)
    require(verb=="agency","agency_syntax")
    v=agency.status(words[0],before=before,**args)
    lines=["Project activity allowances · continuous or manual admission"]
    lines.extend(f'{r["grant"]["id"]} · {r["state"]} · '+("standing (rolling window)" if standing_authority.is_standing(r["grant"]) else "continuous" if r["grant"].get("runtime_policy")==RUNTIME_POLICY else "manual")+f' · plans {r["remaining"]["plan"]} · missions {r["remaining"]["mission"]}'
        for r in v["items"])
    if v["next_before"] is not None:
        lines.append("Next before: "+str(v["next_before"]))
    return "\n".join(lines)
