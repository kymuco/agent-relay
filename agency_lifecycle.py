"""NA-08.10.1 — read-only local activity projection.

Not a scheduler, a grant, a remote peer observation or a retry ticket.
Separate SQLite snapshots are deliberately not a distributed transaction.
No raw model output, goal text, source, credentials or worker payloads leave
this projection. Unknown facts remain unknown.
"""
from contextlib import closing
from datetime import datetime, timezone

from collaboration_protocol import decode, manifest_digest, matches, ID_RE

SCHEMA = "agentrelay.lifecycle.v1"
TERMINAL = {"completed", "closed", "expired", "revoked", "invalidated"}


def _view(kind, identity, phase, state, reason, wake, now, deadline, budget,
          *, next_check=None, recorded_state=None, head=None, completion=None, outstanding=None):
    return dict(schema=SCHEMA, kind=kind, objective_id=identity, phase=phase,
                state=state, reason=reason, wake_on=wake, observed_at=now,
                deadline=deadline, next_check_at=next_check, budget=budget,
                recorded_state=recorded_state, head_sha=head,
                completion_sha256=completion, outstanding=outstanding or [],
                execution_authorized=False, semantic_certification=False,
                process_liveness="unknown", readiness="candidate_only" if state=="ready" else "not_established")


def native(m, policy, now, *, paused=False, artifact_projects=(), test_projects=()):
    from mission_state import dynamic_origin_live
    if not m:
        return None
    budget={k:dict(used=m["used_"+k],limit=m["max_"+k],
                   remaining=max(0,m["max_"+k]-m["used_"+k]))
            for k in ("decisions","tasks","worker_turns")}
    deadline=m["expires_at"]
    ledger=m.get("task_ledger",[])
    last=ledger[-1] if ledger else {}
    review=last.get("review") or m.get("review") or {}
    pending=[]
    def add(label, record):
        if isinstance(record,dict) and record.get("state") in (
                "claimed","reserved","bound","interrupted"):
            item=dict(lane=label,state=record["state"])
            req=record.get("request") or {}
            task_no=record.get("task_no",req.get("task_no"))
            if type(task_no) is int:
                item["task_no"]=task_no
            # A reservation is not proof of invocation; even a claimed
            # operation may have been interrupted before an effect.
            pending.append(item)
    for label in ("cognition","dispatch","review","second_task","accumulated_review",
                  "goal_evaluation","completion_attempt","scope_evidence","continuation_preview"):
        add(label,m.get(label))
    for label in ("recoveries","verification_recoveries","regression_evidence",
                  "project_snapshots","source_evidence","test_evidence"):
        for record in m.get(label,[]):
            add(label,record)
    for task in ledger:
        if task.get("task_no",0)>=3:
            add("native_task",task)
            if task.get("review"):
                add("native_review",{**task["review"],"task_no":task["task_no"]})
        for attempt in task.get("worker_attempts",[]):
            if attempt.get("state") in ("reserved","invocation_started","interrupted"):
                pending.append(dict(lane="worker_attempt",state=attempt["state"],
                                    task_no=task["task_no"]))
    def result(phase,state,reason,wake="none",check=None):
        return _view("native",m["mission_id"],phase,state,reason,wake,now,deadline,budget,
            next_check=check,recorded_state=m["status"],
            head=(m.get("integration") or {}).get("head_sha"),
            completion=(m.get("completion") or {}).get("completion_sha256"),
            outstanding=pending)
    if m["status"] in TERMINAL:
        return result("terminal",m["status"],"recorded_"+m["status"])
    if m["status"]!="active":
        return result("unknown","unknown","unmapped_native_status")
    if paused or m["generation"]!=policy.generation:
        return result("authority","revoked","control_not_live")
    if (m["owner_user_id"] not in policy.owners or m["chat_id"]!=policy.chat_id
            or policy.projects.get(m["project"])!=m["repository"]
            or (m.get("execution_grant") is True and not policy.execution_enabled)
            or (m.get("semantic_repair_policy") and not policy.semantic_repair_enabled)
            or (m.get("shared_origin") and not (m["shared_origin"].get("dynamic") or policy.shared_work_enabled))
            or ((m.get("shared_origin") or {}).get("dynamic") and not
                dynamic_origin_live(m["shared_origin"],policy))
            or ((m.get("shared_origin") or {}).get("base") and not (
                m["shared_origin"].get("dynamic") or policy.shared_integration_enabled))
            or ((m.get("shared_origin") or {}).get("revision") and not policy.shared_revision_enabled)):
        return result("authority","blocked","current_policy_mismatch","owner_or_policy_change")
    if now>=deadline:
        return result("terminal","expired","deadline_elapsed_pending_refresh")
    if now<m["created_at"]:
        return result("authority","blocked","clock_before_grant","clock_or_owner_check")
    if any(x["state"] in ("claimed","reserved","bound","invocation_started") for x in pending):
        return result("operation","running","durable_claim_observed_not_process_liveness",
                      "operation_return_or_deadline",deadline)
    for label in ("recoveries","verification_recoveries"):
        if any(x.get("state")=="ready" for x in m.get(label,[])):
            return result("recovery","recovering","recovery_ready","scheduler_or_deadline",deadline)
    if any(x["state"]=="interrupted" for x in pending):
        return result("operation","blocked","interrupted_claim_observed","owner_or_new_evidence_or_deadline",deadline)
    goal=m.get("goal_evaluation") or {}
    if goal.get("state")=="observed":
        from mission_semantic_repair import proposal
        if proposal(m,policy,now):
            return result("semantic_repair","ready","repair_candidate","fresh_admission_or_deadline",deadline)
        if (goal.get("evaluation") or {}).get("all_satisfied") is True:
            from mission_finish import finish_candidate
            if m.get("completion_attempt"):
                return result("completion","blocked","completion_attempt_not_completed","owner_or_deadline",deadline)
            if finish_candidate(m,policy,owner=m["owner_user_id"],mode="automatic",idle=True,now=now):
                return result("completion","ready","local_finish_candidate_idle_unverified","fresh_head_and_admission_or_deadline",deadline)
            return result("completion","waiting","finish_preconditions_not_established","owner_or_new_evidence_or_deadline",deadline)
        return result("goal_evaluation","blocked","criteria_not_all_satisfied","new_evidence_or_owner_or_deadline",deadline)
    if goal.get("state") in ("failed","discarded"):
        from mission_goal_state import retry_reason
        if retry_reason(m,policy,automatic=True):
            return result("goal_evaluation","recovering","format_recovery_candidate","fresh_admission_or_deadline",deadline)
        return result("goal_evaluation","blocked","assessment_not_observed","owner_or_deadline",deadline)
    if goal.get("state")=="ready":
        if budget["decisions"]["remaining"]==0:
            return result("goal_evaluation","blocked","decision_budget_exhausted","owner_or_deadline",deadline)
        return result("goal_evaluation","ready","assessment_armed","fresh_admission_or_deadline",deadline)
    # Review may be armed at grant creation, before any worker result.
    # Initial cognition takes precedence until a task actually exists.
    cognition=m.get("cognition") or {}
    if not m.get("used_tasks"):
        if cognition.get("state")=="ready":
            if budget["decisions"]["remaining"]==0:
                return result("cognition","blocked","decision_budget_exhausted","owner_or_deadline",deadline)
            return result("cognition","ready","initial_cognition_armed","fresh_admission_or_deadline",deadline)
        if cognition.get("state")=="observed" and (cognition.get("decision") or {}).get("action")=="propose_task":
            from mission_admission import AdmissionFacts,evaluate_admission
            candidate=evaluate_admission(m,cognition["decision"],AdmissionFacts(True,False,{"status":"idle"}))
            if candidate and candidate["outcome"]=="eligible_preview" and m.get("execution_grant"):
                return result("dispatch","ready","initial_candidate_executor_unverified","fresh_admission_or_deadline",deadline)
        if cognition.get("state") in ("failed","discarded"):
            return result("cognition","blocked","initial_decision_not_observed","recovery_or_owner_or_deadline",deadline)
        return result("local","waiting","no_initial_action_established","owner_or_scheduler_or_deadline",deadline)
    if review.get("state")=="ready" and last.get("state")=="returned" and last.get("result"):
        if budget["decisions"]["remaining"]==0:
            return result("review","blocked","decision_budget_exhausted","owner_or_deadline",deadline)
        return result("review","ready","review_armed","fresh_admission_or_deadline",deadline)
    if review.get("state") in ("failed","discarded"):
        return result("review","blocked","review_not_observed","recovery_or_owner_or_deadline",deadline)
    if (review.get("decision") or {}).get("action")=="propose_finish":
        from mission_auto_evidence import enabled,next_lane
        from mission_goal_state import goal_candidate
        if enabled(m):
            lane,reason=next_lane(m,policy,now,artifact_projects=set(artifact_projects),
                                  test_projects=set(test_projects))
            if lane:
                return result("evidence","ready",lane+"_candidate","fresh_admission_or_deadline",deadline)
            if reason!="ready":
                # Regression and snapshot acquisition are independent
                # read-only lanes preceding source/scope evidence.
                from mission_regression import candidates
                from mission_snapshot import candidate as snapshot_candidate
                seen={r["request"]["task_no"] for r in m.get("regression_evidence",[])}
                if policy.execution_enabled and any(cp["task_no"] not in seen for cp in candidates(m)):
                    return result("evidence","ready","regression_candidate","fresh_admission_or_deadline",deadline)
                cp=snapshot_candidate(m)
                if policy.execution_enabled and cp and not any(
                    r["request"]["task_no"]==cp["task_no"] for r in m.get("project_snapshots",[])):
                    return result("evidence","ready","snapshot_candidate","fresh_admission_or_deadline",deadline)
                blocked=reason in ("grant_or_budget_not_live","artifact_project_not_enabled",
                    "source_attempt_not_observed","test_attempt_not_passed",
                    "local_unittest_project_not_enabled","scope_attempt_not_observed")
                return result("evidence","blocked" if blocked else "waiting",reason,
                              "observation_or_owner_or_deadline",deadline)
        if goal_candidate(m,policy):
            return result("goal_evaluation","ready","assessment_candidate","fresh_admission_or_deadline",deadline)
        return result("evidence","waiting","stopping_evidence_not_ready","observation_or_owner_or_deadline",deadline)
    if last and (review.get("decision") or {}).get("action")=="propose_task":
        from mission_admission import AdmissionFacts
        from mission_autonomous import evaluate_autonomous
        candidate=evaluate_autonomous(m,policy,AdmissionFacts(True,False,{"status":"idle"}),now=now)
        if candidate["outcome"]=="eligible_preview":
            return result("dispatch","ready","continuation_candidate_executor_unverified","fresh_admission_or_deadline",deadline)
        return result("dispatch","blocked" if candidate["outcome"] in ("deny","stop") else "waiting",
                      candidate["reason"],"observation_or_owner_or_deadline",deadline)
    if last:
        return result("review","waiting","worker_result_or_review_pending","review_or_owner_or_deadline",deadline)
    cognition=m.get("cognition") or {}
    if cognition.get("state")=="ready":
        if budget["decisions"]["remaining"]==0:
            return result("cognition","blocked","decision_budget_exhausted","owner_or_deadline",deadline)
        return result("cognition","ready","initial_cognition_armed","fresh_admission_or_deadline",deadline)
    if cognition.get("state")=="observed" and (cognition.get("decision") or {}).get("action")=="propose_task":
        from mission_admission import AdmissionFacts,evaluate_admission
        candidate=evaluate_admission(m,cognition["decision"],AdmissionFacts(True,False,{"status":"idle"}))
        if candidate and candidate["outcome"]=="eligible_preview" and m.get("execution_grant"):
            return result("dispatch","ready","initial_candidate_executor_unverified","fresh_admission_or_deadline",deadline)
    if cognition.get("state") in ("failed","discarded"):
        return result("cognition","blocked","initial_decision_not_observed","recovery_or_owner_or_deadline",deadline)
    return result("local","waiting","no_admitted_next_action_observed","owner_or_scheduler_or_deadline",deadline)


def shared(dialogues, policy, *, owner, identity="", missions=None, paused=False,
           artifact_projects=(), test_projects=()):
    """Owner-scoped snapshot of one session (latest owned if no ID).
    Native lookup is exact typed origin and separately observed; no state refresh.
    """
    if owner not in policy.owners or (identity and not matches(identity,ID_RE)):
        return None
    from collaboration_shared import session
    from collaboration_tasks import current,origin_for
    from collaboration_negotiation_liveness import projection
    store=dialogues.store
    now=int(dialogues.clock())
    with closing(store.connect()) as db:
        db.execute("BEGIN")
        row=db.execute("""SELECT s.id,d.id,d.thread,d.state,d.generation,d.deadline,d.used,d.max_turns
            FROM shared_sessions s JOIN dialogues d ON s.dialogue_id=d.id
            WHERE d.owner=? AND (?='' OR s.id=?) ORDER BY s.rowid DESC LIMIT 1""",
            (owner,identity,identity)).fetchone()
        if not row:
            return None
        mid,sid,thread,recorded,gen,deadline,used,limit=row
        common=session(db,sid)
        plan=current(db,mid)
        neg=projection(db,sid,thread,common,plan,state=recorded,gen=gen,generation=policy.generation,
                       deadline=deadline,now=now,used=used,limit=limit)
        m=common["manifest"]
        pid=plan["plan"]["plan_id"] if plan else None
        integ=db.execute("SELECT state,head FROM shared_integration_status WHERE plan_id=?",(pid,)).fetchone()
        done=db.execute("SELECT state,head,completion FROM shared_completion WHERE plan_id=?",(pid,)).fetchone()
        rev=db.execute("SELECT state,origin,mission_id,result FROM shared_revisions WHERE plan_id=?",(pid,)).fetchone()
        ops=db.execute("SELECT kind,state FROM shared_integration_ops WHERE plan_id=? AND state='claimed' ORDER BY kind",(pid,)).fetchall()
        # Thread-level delivery includes unrelated work; never call it all
        # evidence of this mission. Keep outstanding operation observations
        # visible even after local closure or deadline.
        queue=db.execute("""SELECT count(*),coalesce(sum(a.event_id IS NOT NULL),0)
            FROM events e JOIN event_routes r ON r.event_id=e.event_id
            LEFT JOIN github_attempts a ON a.event_id=e.event_id
            WHERE r.thread=? AND e.direction='out' AND e.outcome='applied' AND e.sent=0""",(thread,)).fetchone()
        sent=(db.execute("SELECT sent FROM events WHERE event_id=? AND direction='out'",
                         (plan["decision_event"],)).fetchone() if plan and plan["decision_event"] else None)
    budget={"dialogue_turns":dict(used=used,limit=limit,remaining=max(0,limit-used))}
    outstanding=[dict(lane="shared_operation",operation=k,state=s) for k,s in ops]
    if queue[0]:
        outstanding.append(dict(lane="thread_outbox",pending=queue[0],uncertain=queue[1]))
    if plan and plan["launch"] in ("claimed","launched") and not plan["result"]:
        outstanding.append(dict(lane="native_launch",state=plan["launch"]))
    if rev and rev[0] in ("queued","claimed","launched") and not rev[3]:
        outstanding.append(dict(lane="revision_launch",state=rev[0]))
    native_view=None
    native_lookup="not_applicable"
    origin=None
    if plan and plan["state"]=="accepted":
        origin=decode(rev[1]) if rev and rev[0] in ("queued","claimed","launched","observed") else origin_for(m,plan["plan"],store.agent)
        native_lookup="store_unavailable"
        if missions is not None:
            observation=missions.inspect(owner_user_id=owner,shared_origin=origin)
            expected=rev[2] if rev and origin.get("revision") else plan["mission_id"]
            native_lookup="not_observed"
            if observation:
                if ((expected and observation["mission_id"]!=expected)
                        or observation.get("shared_origin")!=origin
                        or observation.get("owner_user_id")!=owner
                        or observation.get("repository")!=m["repository"]):
                    native_lookup="identity_mismatch"
                else:
                    native_lookup="observed"
                    native_view=native(observation,policy,now,paused=paused,
                        artifact_projects=artifact_projects,test_projects=test_projects)
    def result(phase,state,reason,wake="none",check=None,completion=None):
        r=_view("shared",mid,phase,state,reason,wake,now,deadline,budget,
            next_check=check,recorded_state=recorded,
            head=done[1] if done and done[1] else integ[1] if integ else None,
            completion=completion,outstanding=outstanding)
        r.update(actor=store.agent,thread=thread,plan_id=pid,
                 manifest_sha256=common["digest"],native=native_view,native_lookup=native_lookup,
                 peer_result_status=(plan.get("peer_result") or {}).get("status") if plan else None,
                 peer_runtime_state="unknown",snapshot_consistency="local_stores_observed_separately")
        return r
    if done and done[0]=="completed":
        d=decode(done[2]) if done[2] else {}
        digest=d.get("completion_sha256")
        if digest and digest==manifest_digest({k:v for k,v in d.items() if k!="completion_sha256"}):
            return result("terminal","completed","recorded_joint_completion",completion=digest)
        return result("completion","unknown","completion_record_identity_unavailable")
    if paused or gen!=policy.generation:
        return result("authority","revoked","control_not_live")
    if recorded not in ("active","exhausted"):
        return result("terminal","closed","dialogue_closed_without_joint_completion")
    if now>=deadline:
        return result("terminal","expired","deadline_elapsed")
    if queue[1]:
        return result("delivery","reconciliation_required","thread_delivery_uncertain","exact_receipt_or_deadline",deadline)
    if done and done[0]=="blocked":
        return result("completion","blocked","joint_assessment_blocked","owner_or_deadline",deadline)
    if not plan or plan["state"]!="accepted":
        if neg:
            return result("negotiation",neg["state"],neg["reason"],neg["wake_on"],neg["next_check_at"])
        return result("negotiation","waiting","planning_dialogue","admitted_event_or_deadline",deadline)
    if not policy.shared_work_enabled or not policy.execution_enabled or ("base" in m and not policy.shared_integration_enabled):
        return result("authority","blocked","shared_execution_policy_disabled","owner_or_policy_change")
    if thread not in store.threads:
        return result("authority","blocked","thread_not_configured","owner_or_policy_change")
    if native_lookup=="identity_mismatch":
        return result("native_launch","reconciliation_required","native_origin_identity_mismatch",
                      "exact_origin_or_deadline",deadline)
    def launch_gate(tail):
        # Match the Host's integer-minute deadline tail and project mapping.
        # Runtime executor availability remains unknown to this view.
        aliases=[k for k,v in policy.projects.items() if v==m["repository"]]
        if len(aliases)!=1 or aliases[0] not in test_projects:
            return result("authority","blocked","native_project_not_admitted","owner_or_policy_change")
        if deadline-now<tail or deadline-now<=60:
            return result("native_launch","blocked","insufficient_launch_time","owner_or_deadline",deadline)
        if missions is None:
            return result("native_launch","unknown","native_store_unavailable","local_observation_or_deadline",deadline)
        return None
    if rev and rev[0] in ("queued","claimed","launched","blocked"):
        if not policy.shared_revision_enabled:
            return result("revision","blocked","revision_policy_disabled","owner_or_deadline",deadline)
        if rev[0]=="queued":
            gate=launch_gate(361)
            if gate:
                return gate
            return result("revision","ready","revision_queued","fresh_admission_or_deadline",deadline)
        if rev[0]=="blocked":
            return result("revision","blocked","revision_launch_blocked","owner_or_deadline",deadline)
        if not native_view:
            if native_lookup=="store_unavailable":
                return result("revision","unknown","native_store_unavailable","local_observation_or_deadline",deadline)
            return result("revision","reconciliation_required","revision_origin_unconfirmed","exact_origin_or_deadline",deadline)
        if rev[0]=="claimed":
            return result("revision","reconciliation_required","revision_exists_ack_pending",
                          "exact_origin_reconciliation_or_deadline",deadline)
        return result("revision",native_view["state"] if native_view["state"] not in TERMINAL else "waiting",
                      "local_revision_"+native_view["reason"],"native_observation_or_deadline",deadline)
    if plan["launch"]=="unused":
        if common["role"]=="participant" and sent!=(1,):
            return result("delivery","waiting","acceptance_publication_pending","publication_or_deadline",deadline)
        gate=launch_gate(360 if "base" in m else 61)
        if gate:
            return gate
        if native_view:
            return result("native_launch","reconciliation_required","native_exists_before_reservation",
                          "exact_origin_or_deadline",deadline)
        return result("native_launch","ready","accepted_plan_launch_candidate","fresh_admission_or_deadline",deadline)
    if plan["launch"]=="blocked":
        return result("native_launch","blocked","native_launch_blocked","owner_or_deadline",deadline)
    if not plan["result"]:
        if not native_view:
            if native_lookup=="store_unavailable":
                return result("native_launch","unknown","native_store_unavailable","local_observation_or_deadline",deadline)
            return result("native_launch","reconciliation_required","exact_native_origin_not_observed","native_origin_or_deadline",deadline)
        if plan["launch"]=="claimed":
            return result("native_launch","reconciliation_required","native_exists_ack_pending","exact_origin_reconciliation_or_deadline",deadline)
        return result("native",native_view["state"] if native_view["state"] not in TERMINAL else "waiting",
                      "local_native_"+native_view["reason"],"native_observation_or_deadline",deadline)
    if plan["result"]["status"]!="completed" or (plan["peer_result"] and plan["peer_result"]["status"]!="completed"):
        return result("native","blocked","task_terminal_without_completion","owner_or_deadline",deadline)
    if not plan["peer_result"]:
        return result("native","waiting","awaiting_peer_result","peer_result_or_deadline",deadline)
    if done:
        if done[0]=="awaiting_peer":
            return result("completion","waiting","awaiting_joint_vote","peer_vote_or_deadline",deadline)
        if done[0]=="unresolved":
            return result("completion","reconciliation_required" if ops else "blocked",
                          "completion_unresolved","exact_observation_or_owner_or_deadline",deadline)
        if done[0]=="verifying":
            return result("completion","running" if any(k in ("shared_tests","shared_goal") for k,_ in ops) else "waiting",
                          "verification_phase_observed","verification_observation_or_deadline",deadline)
        return result("completion","unknown","unmapped_completion_state")
    state=integ[0] if integ else None
    if state in ("task_incomplete","revision_failed","revision_exhausted","review_requires_revision"):
        return result("integration","blocked",state,"owner_or_deadline",deadline)
    if state=="blocked_or_reconciliation_required":
        return result("integration","reconciliation_required" if ops else "blocked",state,
                      "exact_observation_or_owner_or_deadline",deadline)
    if state=="peer_reviewed":
        return result("integration","waiting","peer_review_observed_result_ref_not_established",
                      "integration_observation_or_deadline",deadline)
    if state=="integrated":
        return result("completion","waiting","integrated_checkpoint_observed",
                      "checkpoint_verification_or_deadline",deadline)
    if state in ("awaiting_base_ref","awaiting_prs","awaiting_review","awaiting_peer_review",
                 "awaiting_revision","awaiting_peer_revision","awaiting_result_ref"):
        return result("integration","waiting",state,"integration_observation_or_deadline",deadline)
    if state is None:
        return result("integration","ready","both_task_results_observed","fresh_admission_or_deadline",deadline)
    return result("integration","unknown","unmapped_integration_state")


def render(v):
    if not v:
        return "Lifecycle: no matching owned objective."
    def stamp(value):
        return datetime.fromtimestamp(value,timezone.utc).isoformat() if value is not None else "-"
    lines=[f'Lifecycle · {v["kind"]} · {v["state"].upper()}',
           f'Objective: {v["objective_id"]}',
           f'Phase: {v["phase"]} · {v["reason"]}',
           f'Recorded state: {v["recorded_state"]} · process liveness: {v["process_liveness"]}',
           f'Wake: {v["wake_on"]} · next: {stamp(v["next_check_at"])}',
           f'Deadline: {stamp(v["deadline"])}',
           "Budget: "+" · ".join(f'{k} {x["used"]}/{x["limit"]}' for k,x in v["budget"].items())]
    if v.get("head_sha"):
        lines.append("HEAD: "+v["head_sha"])
    if v.get("completion_sha256"):
        lines.append("Completion: "+v["completion_sha256"])
    if v["kind"]=="shared":
        lines.append("Plan: "+(v["plan_id"] or "-")+" · peer result: "+(v["peer_result_status"] or "unknown"))
        lines.append("Peer runtime: unknown; snapshots observed separately.")
        lines.append("Native lookup: "+v["native_lookup"])
        if v.get("native"):
            n=v["native"]
            lines.append(f'Native {n["objective_id"]} · {n["state"]} / {n["phase"]} / {n["reason"]}')
            lines.append("Native budget: "+" · ".join(f'{k} {x["used"]}/{x["limit"]}' for k,x in n["budget"].items()))
            if n["outstanding"]:
                lines.append("Native claims: "+", ".join(x["lane"]+":"+x["state"] for x in n["outstanding"][:8]))
    for x in v["outstanding"][:12]:
        lines.append("Outstanding observation: "+str(x))
    if len(v["outstanding"])>12:
        lines.append(f'Additional outstanding observations: {len(v["outstanding"])-12}')
    lines.append("Read-only local observations; no admission, retry, live process proof or certification.")
    return "\n".join(lines)[:3700]
