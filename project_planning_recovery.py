"""Bounded planning failure classification and one new paid proposal.

Only an exact settled, rejected response on the same live scoped standing
grant can justify a recovery opportunity. No automatic transport replay.
Local journal is trusted; this is not an authority or completion gate.
"""
import json

from project_kernel import canonical
from project_intent_cognition import digest

# Only locally generated fixed codes may reach logs or the owner status.
FORMAT = frozenset((
    "planning_response_fields", "planning_ops", "project_text", "task_op",
    "task_key", "task_duplicate_op", "task_fields", "task_criteria",
    "task_priority", "task_dependencies", "task_duplicate_dependency",
    "response_json_syntax",
))
DENIED = frozenset((
    "planning_format", "planning_contract", "planning_source_digest",
    "planning_terminal_denied", "task_gateway_paths", "task_action",
    "planning_gateway_task_scope", "planning_gateway_revision_scope",
    "planning_gateway_overlap", "planning_source_route_denied",
    "planning_source_admission_denied", "planning_source_contract",
    "planning_source_receipt", "planning_source_changed",
    "planning_source_root_unavailable", "planning_source_root_changed",
    "planning_source_authority_changed", "planning_source_path",
    "planning_source_mode", "planning_source_text", "planning_source_blob",
    "planning_source_budget", "planning_source_file_budget",
    "planning_source_tree_budget", "planning_source_not_required",
    "planning_source_already_recorded", "planning_conversation_identity",
    "direction_conversation_identity", "task_key_used", "task_not_open",
    "task_stale_revision", "task_capacity", "task_missing_or_self_dependency",
    "task_cycle", "task_patch", "task_revision", "task_ops",
    "planning_bound_attempt_exists", "planning_bound_decision_changed", "planning_bound_failure_changed",
))
OTHER = frozenset(("unknown_failure", "response_rejected", "response_identity_unavailable",
                   "transport_or_receipt_unverified", "no_response", "source_unavailable",
                   "settlement_rejected", "gateway_response_envelope_rejected",
                   "gateway_response_duplicate_key", "gateway_response_nonfinite",
                   "gateway_response_invalid_utf8", "gateway_response_size",
                   "gateway_response_invalid_json", "gateway_response_receipt_unverified",
                   "gateway_response_stopped", "gateway_transport_io"))
STAGES = frozenset(("source", "transport", "response", "identity", "settlement"))
CODES = FORMAT | DENIED | OTHER


class Failure(ValueError):
    """Internal stage/code and optional returned identity; never raw text."""
    def __init__(self, stage, code, cid=None):
        self.stage = stage if stage in STAGES else "settlement"
        self.code = code if code in CODES else "unknown_failure"
        self.cid = cid
        super().__init__(self.code)


def classify(stage, exc, *, cid=None):
    if type(exc) is Failure:
        return exc
    # No external exception messages, URLs, model text or tokens are emitted.
    if stage == "response":
        if type(exc) is ValueError and len(exc.args) == 1 and type(exc.args[0]) is str:
            code = exc.args[0]
            if code in FORMAT | DENIED:
                return Failure(stage, code, cid)
        # Only a real JSON syntax error, not duplicate-key/UTF-8/limit errors.
        if type(exc) is ValueError and str(exc) == "work response must be a single JSON object":
            if isinstance(exc.__cause__, json.JSONDecodeError):
                return Failure(stage, "response_json_syntax", cid)
        return Failure(stage, "response_rejected")
    if stage == "transport":
        return Failure(stage, "transport_or_receipt_unverified")
    if stage == "identity":
        return Failure(stage, "response_identity_unavailable")
    if type(exc) is ValueError and len(exc.args) == 1 and type(exc.args[0]) is str and exc.args[0] in DENIED:
        return Failure(stage, exc.args[0])
    return Failure(stage, "source_unavailable" if stage == "source" else "settlement_rejected")


def classify_gateway(exc):
    """Planning-only transport diagnostics; unknown send outcomes never retry."""
    from cognitive_response_contract import ContractError
    from cwa_response import ResponseError
    if type(exc) is ResponseError:
        code={
            "JSON_OBJECT_REQUIRED":"gateway_response_envelope_rejected",
            "ENVELOPE_END":"gateway_response_envelope_rejected",
            "DUPLICATE_KEY":"gateway_response_duplicate_key",
            "NONFINITE_JSON":"gateway_response_nonfinite",
            "INVALID_UTF8":"gateway_response_invalid_utf8",
            "RESPONSE_SIZE":"gateway_response_size",
            "INVALID_JSON":"gateway_response_invalid_json",
        }.get(str(exc),"transport_or_receipt_unverified")
        return Failure("transport",code)
    if type(exc) is ContractError:
        code=("gateway_response_stopped" if str(exc) in (
            "gateway_cwa_stopped","gateway_cwa_shutdown","gateway_cwa_claim_stale")
            else "gateway_response_receipt_unverified")
        return Failure("transport",code)
    if isinstance(exc,OSError):
        return Failure("transport","gateway_transport_io")
    return Failure("transport","transport_or_receipt_unverified")


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS project_planning_failures(
        request_id TEXT PRIMARY KEY REFERENCES project_planning_requests(id),
        stage TEXT NOT NULL, code TEXT NOT NULL,
        recovery_eligible INTEGER NOT NULL CHECK(recovery_eligible IN (0,1)))""")


def record(db, rid, failure, *, eligible=False):
    db.execute("INSERT INTO project_planning_failures VALUES (?,?,?,?)",
               (rid, failure.stage, failure.code, int(eligible is True)))


def status(db, rid):
    from project_mission_fence import exists
    if not exists(db, "project_planning_failures"):
        return None
    row = db.execute("SELECT stage,code,recovery_eligible FROM project_planning_failures WHERE request_id=?",
                     (rid,)).fetchone()
    if row is None:
        return None
    stage, code, eligible = row
    if stage not in STAGES or code not in CODES or eligible not in (0,1):
        return None
    return dict(stage=stage, code=code,
                recovery_eligible=(eligible == 1 and stage == "response" and code in FORMAT))


def retry_op(base):
    return digest(dict(schema="project.plan.recovery-opportunity.v1",base=base,attempt=1))


def _row(db, oid, op):
    return db.execute("""SELECT p.id,p.state,p.claim,p.decision,p.conversation_id,
        b.body,b.grant_id,d.id,d.grant_id
        FROM project_agency_debits d JOIN project_agency_plan_bindings b ON b.debit_id=d.id
        JOIN project_planning_requests p ON p.id=b.request_id
        WHERE d.objective_id=? AND d.kind='plan' AND d.opportunity=?
        AND p.objective_id=d.objective_id""",(oid,op)).fetchone()


def _proof(db, grant, row, op, context):
    """Recheck saved claim, exact binding/debit, parent and source receipt."""
    from project_agency_admission import _parent
    from project_gateway_planning import validate_snapshot
    from cognitive_response_contract import identity
    rid,state,raw,decision,cid,origin_raw,bound_grant,did,debit_grant=row
    claim,origin=json.loads(raw),json.loads(origin_raw)
    old=claim["context"]
    if (raw!=canonical(claim) or origin_raw!=canonical(origin)
            or old!=context or claim["agency_origin"]!=origin
            or claim["id"]!=rid or origin["request_id"]!=rid
            or origin["debit_id"]!=did or bound_grant!=debit_grant
            or bound_grant!=grant["id"] or origin["grant_id"]!=grant["id"]
            or origin["grant_sha256"]!=digest(grant)
            or origin["opportunity"]!=op
            or origin["objective_id"]!=context["objective_id"]
            or origin["context_sha256"]!=digest(context)
            or claim["request_sha256"]!=digest({k:v for k,v in claim.items() if k!="request_sha256"})
            or claim["owner"]!=grant["owner"] or claim["chat"]!=grant["chat"]
            or claim["agent_id"]!=grant["agent_id"] or claim["generation"]!=grant["generation"]
            or context["gateway_scope"]["scope_sha256"]!=grant["gateway_scope_sha256"]
            or not identity(cid)):
        return None
    parent=_parent(db,origin,"plan")
    if (parent is None or parent[0]!=grant or parent[1][1] is not None
            or claim["message_id"]!=(3<<61)+parent[1][2]):
        return None
    source=db.execute("SELECT request_sha256,source_sha256,body FROM project_planning_sources WHERE request_id=?",
                      (rid,)).fetchone()
    if not source or source[0]!=claim["request_sha256"]:
        return None
    snapshot=json.loads(source[2])
    if canonical(snapshot)!=source[2] or validate_snapshot(old["gateway_scope"],snapshot)!=source[1]:
        return None
    return claim,source[1]


def basis(db, grant, context, base):
    """Return only the safe failure code for a verified failed original plan."""
    from project_standing_authority import is_standing
    if not is_standing(grant) or "gateway_scope_sha256" not in grant or "adaptive_planning" not in context:
        return None
    try:
        row=_row(db,context["objective_id"],base)
        if not row or row[1]!="failed" or row[3] is not None:
            return None
        failure=status(db,row[0])
        if not failure or not failure["recovery_eligible"] or not _proof(db,grant,row,base,context):
            return None
        return failure["code"]
    except (ValueError,TypeError,KeyError,AttributeError,RecursionError):
        return None


def succeeded(db, grant, context, base):
    """The one recovery can satisfy the original planning signal only
    after its normal atomic successful settlement, with exact provenance.
    Its saved context predates the plan's own graph patch.
    """
    try:
        op=retry_op(base)
        row=_row(db,context["objective_id"],op)
        if not row or row[1] not in ("applied","no_change"):
            return False
        claim=json.loads(row[2])
        old=claim["context"]
        if not basis(db,grant,old,base):
            return False
        proof=_proof(db,grant,row,op,old)
        if not proof:
            return False
        decision=json.loads(row[3])
        from project_planning import parse
        if (canonical(decision)!=row[3] or parse(row[3],claim)!=decision
                or decision["source_sha256"]!=proof[1]):
            return False
        return True
    except (ValueError,TypeError,KeyError,AttributeError,RecursionError):
        return False
