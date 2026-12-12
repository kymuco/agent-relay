"""NA-09.6b: deterministic read-only opportunity discovery.

Candidates are not reservations. Recompute in the same immediate
transaction as a future debit and operation.
"""
import json
from project_kernel import ident,require
from project_intent_cognition import digest
from project_mission_fence import fingerprint
from project_task_graph import readiness,validate_graph
from project_agency import MAX_LIVE,RUNTIME_POLICY,permits_kind
import project_standing_authority as standing_authority
import project_adaptive_planning as adaptive_planning
import project_planning_recovery as recovery

ACTIONABLE=("requirement","direction","prohibition","preference","assignment","unclear")


class OpportunityDiscovery:
    def __init__(self,agency,planner):
        self.agency,self.planner=agency,planner
        self.kernel=agency.kernel
        self.graph=planner.graph

    @staticmethod
    def _used(db,oid,kind,op):
        return bool(db.execute("""SELECT 1 FROM project_agency_debits
            WHERE objective_id=? AND kind=? AND opportunity=?""",(oid,kind,op)).fetchone())

    @staticmethod
    def _owner_graph_revision(db,oid):
        return db.execute("""SELECT coalesce(max(r.revision),0)
            FROM project_task_revisions r JOIN project_changes c
            ON c.chat=r.chat AND c.message_id=r.message_id AND c.owner=r.owner
            WHERE r.objective_id=? AND c.kind IN ('task_graph_revised','natural_task_added')""",(oid,)).fetchone()[0]

    @staticmethod
    def _pending_intent(db,pid):
        # Model-only classification is insufficient for native admission.
        marks=",".join("?" for _ in ACTIONABLE)
        return db.execute(f"""SELECT count(*) FROM project_intents i
            LEFT JOIN project_intent_interpretations c ON c.intent_id=i.id
            WHERE i.project_id=? AND (c.kind IS NULL OR c.kind='unclear' OR
                (c.kind IN ({marks}) AND NOT EXISTS(
                    SELECT 1 FROM project_steering_events s WHERE s.intent_id=i.id AND s.kind='apply')))""",
            (pid,*ACTIONABLE)).fetchone()[0]

    @staticmethod
    def _terminal_missions(db,oid):
        where="""FROM project_mission_links l JOIN missions m ON m.mission_id=l.mission_id
            WHERE l.objective_id=? AND m.status!='active'"""
        total=db.execute("SELECT count(*) "+where,(oid,)).fetchone()[0]
        rows=db.execute("SELECT m.mission_id,m.status,m.end_reason "+where+
            " ORDER BY m.seq DESC LIMIT 6",(oid,)).fetchall()
        return dict(total=total,recent=[list(r) for r in rows])

    @classmethod
    def _plan_signal(cls,db,oid,context):
        # Exclude model's own graph output, time, budgets and transient
        # intent attempt states. Keep a separate exact-context digest.
        intents=[dict(id=i["id"],body=i["body"],interpretation=i["interpretation"],
            model_proposal=i["model_proposal"]) for i in context["recent_intents"]]
        signal=dict(schema="project.plan.opportunity.v1",objective_id=oid,
            owner_graph_revision=cls._owner_graph_revision(db,oid),
            steering_revision=context["steering"]["revision"],
            intent_count=context["intent_count"],intent_watermark=context["intent_watermark"],
            recent_intents=intents,knowledge=context.get("knowledge"),
            terminal_missions=cls._terminal_missions(db,oid))
        if "adaptive_planning" in context:
            signal=dict(schema="project.plan.opportunity.v2",
                direction=adaptive_planning.direction(context),
                terminal_missions=cls._terminal_missions(db,oid))
        if "task_results" in context:
            signal["task_results"]=context["task_results"]
        if "commitment_mapping" in context:
            signal["commitment_mapping"]=context["commitment_mapping"]
        return signal

    def evaluate(self,db,gid,policy,*,now=None,automatic=False):
        """One read snapshot; never reserve, refresh MissionStore or invoke models."""
        row=self.agency._row(db,ident(gid))
        require(row is not None,"agency_not_found")
        now=int(self.kernel.clock()) if now is None else now
        v=self.agency._view(db,row,policy,now)
        g=v["grant"]
        oid=g["objective"]["id"]
        result=dict(grant_id=gid,objective_id=oid,state=v["state"],
            remaining=v["remaining"],candidate=None,reason=v["state"],
            pending_intents=None,execution_authorized=False)
        if automatic and (not policy.agency_runtime_enabled or g.get("runtime_policy")!=RUNTIME_POLICY):
            result["reason"]="continuous_authority_absent"
            return result
        if not any(v["eligible"].values()):
            if v["state"]=="live":
                result["reason"]="rolling_capacity_unavailable" if standing_authority.is_standing(g) else "no_eligible_budget"
            return result
        result["pending_intents"]=self._pending_intent(db,g["project"]["id"])
        if db.execute("""SELECT 1 FROM project_planning_requests WHERE objective_id=?
            AND state IN ('queued','claimed')""",(oid,)).fetchone():
            result["reason"]="planning_pending"
            return result
        try:
            ctx=self.planner._context(db,oid,g["owner"],policy)
        except ValueError as exc:
            if str(exc)!="planning_context_limit":
                raise
            result["reason"]="planning_context_limit"
            return result
        plan_op=digest(self._plan_signal(db,oid,ctx))
        context_sha=digest(ctx)
        adaptive=(standing_authority.is_standing(g) and permits_kind(g,"plan")
                  and "adaptive_planning" in ctx)
        # A scoped plan reads a settled objective. Owner steering, stop and
        # revocation still act through their own immediate fences.
        if adaptive and adaptive_planning.active_objective(db,oid):
            result["reason"]="active_mission_settlement_pending"
            return result
        plan_used=self._used(db,oid,"plan",plan_op)
        retry_op=recovery.retry_op(plan_op)
        retry_pending=(adaptive and plan_used and not result["pending_intents"]
                       and not self._used(db,oid,"plan",retry_op)
                       and recovery.basis(db,g,ctx,plan_op) is not None)
        needs_plan=v["eligible"]["plan"] and (not plan_used or retry_pending)

        def offer_plan():
            result.update(reason="planning_failure_recovery" if retry_pending else "new_planning_signal",
                candidate=dict(kind="plan",opportunity=retry_op if retry_pending else plan_op,
                context_sha256=context_sha,graph_revision=ctx["revision"]))
            return result

        carry=(adaptive and not plan_used and v["eligible"]["mission"]
               and not result["pending_intents"] and adaptive_planning.can_continue(db,g,ctx))
        if needs_plan and not carry:
            return offer_plan()
        if not v["eligible"]["mission"]:
            result["reason"]="no_new_planning_signal"
            return result
        if result["pending_intents"]:
            result["reason"]="human_intent_unresolved"
            return result
        if automatic or adaptive:
            if g.get("settlement_policy") is None or ("gateway_scope_sha256" not in g
                    and g["project"]["alias"] not in policy.agency_evidence_projects):
                result["reason"]="continuous_evidence_unavailable"
                return result
            # An exact successful plan remains the default. Scoped standing
            # continuation is permitted only for verified positive settlement
            # deltas; a failed/stale plan or new direction never qualifies.
            if permits_kind(g,"plan") and not carry and not db.execute("""SELECT 1 FROM project_agency_debits d
                JOIN project_agency_plan_bindings b ON b.debit_id=d.id
                JOIN project_planning_requests p ON p.id=b.request_id
                WHERE d.objective_id=? AND d.kind='plan' AND d.opportunity=?
                AND p.state IN ('applied','no_change')""",(oid,plan_op)).fetchone() and not (
                    adaptive and recovery.succeeded(db,g,ctx,plan_op)):
                result["reason"]=("planning_recovery_capacity_unavailable" if retry_pending
                                  else "continuous_plan_not_admitted")
                return result
        # Stored active state can be expired but not refreshed. Read-only
        # discovery conservatively leaves that slot unavailable.
        if db.execute("SELECT 1 FROM missions WHERE status='active'").fetchone():
            result["reason"]="native_mission_slot_busy"
            return result
        rev,tasks=self.graph._load(db,oid)
        validate_graph(tasks)
        holds=ctx["steering"]["holds"]
        ordered=sorted(tasks.values(),key=lambda t:(-t["priority"],t["created_revision"],t["key"]))
        ready=0
        gateway_pending=0
        reconciliation=[]
        for t in ordered:
            if readiness(t,tasks,holds)!="ready":
                continue
            ready+=1
            gateway=None
            if "gateway_scope_sha256" in g:
                from project_gateway_scope import task_contract
                try:
                    gateway=task_contract(db,g,t["key"])
                except ValueError:
                    gateway_pending+=1
                    continue
            elif "gateway_paths" in t:
                # Never fall back to an unfenced legacy worker.
                gateway_pending+=1
                continue
            fp=fingerprint(db,oid,t["key"])
            require(fp is not None,"opportunity_fingerprint")
            op=digest(dict(schema="project.mission.opportunity.v1",objective_id=oid,
                task_key=t["key"],fingerprint=fp))
            if self._used(db,oid,"mission",op):
                continue
            if db.execute("""SELECT 1 FROM project_task_mission_bindings
                WHERE objective_id=? AND task_key=? AND fingerprint=?""",(oid,t["key"],fp)).fetchone():
                continue
            if (automatic or adaptive) and db.execute("""SELECT 1 FROM project_task_mission_bindings b
                JOIN missions m ON m.mission_id=b.mission_id WHERE b.objective_id=? AND b.task_key=?
                AND json_extract(m.grant_body,'$.goal')=?
                AND json(json_extract(m.grant_body,'$.criteria'))=json(?)""",
                (oid,t["key"],t["description"],json.dumps(t["criteria"],ensure_ascii=False))).fetchone():
                # Metadata-only revisions do not justify repeating the same
                # exact goal and criteria. This is not semantic equivalence.
                continue
            if gateway is not None:
                from project_task_results import requires_reconciliation
                if requires_reconciliation(db,oid,gateway):
                    reconciliation.append(t["key"])
                    continue
            result.update(reason="ready_task_continuation" if carry else "ready_task",
                candidate=dict(kind="mission",opportunity=op,
                task_key=t["key"],fingerprint=fp,graph_revision=rev,context_sha256=context_sha))
            if gateway is not None:
                result["candidate"]["gateway_contract"]=gateway
            return result
        # No admissible ready task: do not hide the unreviewed final signal.
        if carry:
            if needs_plan:
                return offer_plan()
            result["reason"]="settled_replanning_capacity_unavailable"
            return result
        if reconciliation:
            result["reason"]="historical_effect_reconciliation_required"
            result["reconciliation_tasks"]=reconciliation
            return result
        result["reason"]=("gateway_task_route_not_admitted" if gateway_pending else
            "ready_tasks_already_attempted" if ready else "no_ready_tasks")
        return result

    def preview(self,gid,*,owner,policy):
        self.kernel.scope(owner,policy)
        with self.kernel.transaction() as db:
            row=self.agency._row(db,ident(gid))
            require(row is not None and row[2:4]==(owner,policy.chat_id),"agency_not_found")
            self.agency._objective(db,row[1],owner,policy)
            return self.evaluate(db,gid,policy)

    def discover(self,policy,*,automatic=False):
        """Scheduler-ready snapshot, least recent debit first; no effects."""
        with self.kernel.transaction() as db:
            now=int(self.kernel.clock())
            rows=db.execute("""SELECT g.id,g.owner FROM project_agency_grants g
                WHERE g.revoked_at IS NULL AND g.chat=?
                AND json_extract(g.body,'$.generation')=?
                AND json_extract(g.body,'$.created_at')<=?
                AND (json_extract(g.body,'$.expires_at')>? OR
                     (json_type(g.body,'$.expires_at')='null' AND
                      json_extract(g.body,'$.authority_contract.schema')=?))
                AND (?=0 OR json_extract(g.body,'$.runtime_policy')=?)
                ORDER BY coalesce((SELECT max(d.seq) FROM project_agency_debits d
                    WHERE d.grant_id=g.id),0),g.seq""",(policy.chat_id,policy.generation,now,now,standing_authority.SCHEMA,int(automatic),RUNTIME_POLICY)).fetchall()
            result=[]
            for gid,owner in rows:
                v=self.evaluate(db,gid,policy,now=now,automatic=automatic)
                if v["candidate"] is not None:
                    if automatic:
                        v["owner"]=owner
                    result.append(v)
                    if len(result)>=MAX_LIVE:
                        break
            return result


def command(discovery,arg,*,owner,policy):
    v=discovery.preview(arg.strip(),owner=owner,policy=policy)
    c=v["candidate"]
    lines=["Opportunity preview · no dispatch",v["reason"],
        f'Plans remaining {v["remaining"]["plan"]} · missions remaining {v["remaining"]["mission"]}',
        "Unresolved project intents "+(str(v["pending_intents"]) if v["pending_intents"] is not None else "not evaluated")]
    if v.get("reconciliation_tasks"):
        lines.append("Existing work requires reconciliation before another change: "+
                     ", ".join(v["reconciliation_tasks"]))
    if c:
        lines.extend([c["kind"]+(" · "+c["task_key"] if "task_key" in c else ""),
            "Opportunity SHA-256: "+c["opportunity"],"Context SHA-256: "+c["context_sha256"]])
    return "\n".join(lines)
