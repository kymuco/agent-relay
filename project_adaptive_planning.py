"""Factory-10.1d: stable planning triggers and conservative plan continuation.

Local read-only scheduling policy, not authority or a settlement mechanism.
The current mixed grant still admits each child through the original gates.
"""
import json

from project_intent_cognition import digest
from project_kernel import canonical
from project_gateway_planning import validate_snapshot

MAX_HISTORY = 256


def linked_rows(db, oid):
    rows = db.execute("""SELECT m.seq,m.mission_id,m.status,m.end_reason
        FROM project_mission_links l JOIN missions m ON m.mission_id=l.mission_id
        WHERE l.objective_id=? ORDER BY m.seq LIMIT ?""",
        (oid, MAX_HISTORY + 1)).fetchall()
    return [list(r) for r in rows] if len(rows) <= MAX_HISTORY else None


def basis(db, oid, owner_revision):
    rows = linked_rows(db, oid)
    return dict(schema="project.adaptive-planning-basis.v1",
                owner_graph_revision=owner_revision,
                linked_missions=None if rows is None else dict(
                    count=len(rows), sha256=digest(rows),
                    all_terminal=all(r[2]!="active" for r in rows)))


def direction(context):
    """Only stable direction inputs wake a scoped planner independently.

    Raw worker evidence and advisory consolidation stay in exact context,
    but are not wake signals. Host-settled objective results are separate.
    """
    b = context["adaptive_planning"]
    knowledge = context.get("knowledge") or {}
    return dict(
        project=context["project"], objective_id=context["objective_id"],
        goal=context["goal"], criteria=context["criteria"],
        gateway_scope=context["gateway_scope"],
        owner_graph_revision=b["owner_graph_revision"],
        steering=context["steering"],
        intent_count=context["intent_count"], intent_watermark=context["intent_watermark"],
        recent_intents=[{k:i[k] for k in ("id","body","interpretation","model_proposal")}
                        for i in context["recent_intents"]],
        knowledge={k:knowledge[k] for k in ("revision","active_notes") if k in knowledge},
        commitment_mapping=context.get("commitment_mapping"))


def active_objective(db, oid):
    return bool(db.execute("""SELECT 1 FROM project_mission_links l
        JOIN missions m ON m.mission_id=l.mission_id
        WHERE l.objective_id=? AND m.status='active' LIMIT 1""", (oid,)).fetchone())


def can_continue(db, grant, context):
    """Can the latest successful scoped plan cover the next independent task?

    Only Host-accepted successful children since that exact plan may be
    new. A failed/stale latest plan, old grant, owner change, non-completion,
    missing provenance or long history conservatively requires replanning.
    Never use this to mark any task accepted or spend a planning debit.
    """
    oid = context["objective_id"]
    row = db.execute("""SELECT p.id,p.state,p.claim,p.decision,p.applied_revision,b.body,d.opportunity,d.id,b.grant_id
        FROM project_agency_debits d LEFT JOIN project_agency_plan_bindings b ON b.debit_id=d.id
        LEFT JOIN project_planning_requests p ON p.id=b.request_id
        WHERE d.grant_id=? AND d.objective_id=? AND d.kind='plan'
        ORDER BY d.seq DESC LIMIT 1""", (grant["id"], oid)).fetchone()
    if not row or row[1] not in ("applied", "no_change"):
        return False
    try:
        rid, state, raw, decision_raw, applied_rev, origin_raw, op, debit_id, bound_grant = row
        claim, decision, origin = map(json.loads, (raw, decision_raw, origin_raw))
        old = claim["context"]
        if (claim["id"]!=rid or claim["agency_origin"]!=origin
                or origin["grant_id"]!=grant["id"] or origin["grant_sha256"]!=digest(grant)
                or origin["request_id"]!=rid or origin["objective_id"]!=oid
                or origin["debit_id"]!=debit_id or bound_grant!=grant["id"]
                or origin["opportunity"]!=op or origin["context_sha256"]!=digest(old)
                or claim["request_sha256"]!=digest({k:v for k,v in claim.items() if k!="request_sha256"})
                or decision["request_sha256"]!=claim["request_sha256"]
                or direction(old)!=direction(context)):
            return False
        from project_agency_admission import _parent
        parent=_parent(db,origin,"plan")
        if parent is None or parent[0]!=grant or parent[1][1] is not None:
            return False
        receipt = db.execute("""SELECT request_sha256,source_sha256,body
            FROM project_planning_sources WHERE request_id=?""", (rid,)).fetchone()
        if not receipt or receipt[:2]!=(claim["request_sha256"],decision["source_sha256"]):
            return False
        source=json.loads(receipt[2])
        if canonical(source)!=receipt[2] or validate_snapshot(old["gateway_scope"],source)!=receipt[1]:
            return False

        previous = old["adaptive_planning"]["linked_missions"]
        rows = linked_rows(db,oid)
        if (previous is None or rows is None or not previous["all_terminal"]
                or not 0<=previous["count"]<len(rows)
                or digest(rows[:previous["count"]])!=previous["sha256"]):
            return False
        new = rows[previous["count"]:]
        if any(r[2:]!=["completed","host_admitted_completion"] for r in new):
            return False
        mids = {r[1] for r in new}

        # Since the successful plan, the graph must have evolved only by
        # exact Host acceptances of those same isolated missions.
        rev = old["revision"] if state=="no_change" else applied_rev
        if type(rev) is not int or context["revision"]!=rev+len(new):
            return False
        revisions = db.execute("""SELECT revision,patch FROM project_task_revisions
            WHERE objective_id=? AND revision>? ORDER BY revision""",(oid,rev)).fetchall()
        if len(revisions)!=len(new):
            return False
        tasks = {t["key"]:t for t in context["tasks"]}
        accepted=set()
        for expected,(number,raw_patch) in enumerate(revisions,rev+1):
            patch=json.loads(raw_patch)
            if number!=expected or patch["base_revision"]!=number-1 or len(patch["ops"])!=1:
                return False
            step=patch["ops"][0]
            evidence=patch.get("result_admission") or {}
            mid=evidence.get("mission_id")
            task=tasks.get(step["key"]) or {}
            if (step["op"]!="accept" or evidence.get("source")!="host_admitted_mission_completion"
                    or mid not in mids or mid in accepted or task.get("state")!="accepted"
                    or task.get("acceptance")!=evidence or task.get("revision")!=number):
                return False
            binding=db.execute("""SELECT b.task_key,b.fingerprint,m.grant_body
                FROM project_task_mission_bindings b JOIN missions m ON m.mission_id=b.mission_id
                WHERE b.mission_id=? AND b.objective_id=?""",(mid,oid)).fetchone()
            if not binding or binding[:2]!=(step["key"],evidence["fingerprint"]):
                return False
            child=json.loads(binding[2]).get("agency_origin") or {}
            if (child.get("grant_id")!=grant["id"] or child.get("grant_sha256")!=digest(grant)
                    or (child.get("gateway_contract") or {}).get("scope_sha256")!=grant["gateway_scope_sha256"]):
                return False
            accepted.add(mid)
        return accepted==mids
    except (ValueError,TypeError,KeyError,AttributeError,RecursionError):
        return False
