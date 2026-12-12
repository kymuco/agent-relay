"""Native durable initial mission and first result review.

Registered mission chat continuity is preserved. The original mission claims
and settlement remain the only authority. This module never executes work.
"""
from cognitive_response_contract import Intent, bind_intent, canonical, decode_receipt, identity, require
from cwa_response import ResponseError, parse_json
from cwa_decision_receipts import render_prompt
from gateway_isolation import isolated
from mission_cognition import CognitionFailure, prepare_turn, parse_decision
from mission_goal_cognitive_runtime import transaction, _latest
from project_cognitive_runtime import install, fresh_exchange, _encoded, MISSION_CHAT_PURPOSES

LANES = {
    "mission.observe": ("mission_cognition", "cognition"),
    "mission.review": ("mission_reviews", "review"),
}


def enabled(host):
    return getattr(getattr(host, "config", None), "cwa_mission_cognition_mode", "legacy") == "durable-high"


def preserve_pending(db, purpose, *, enabled, now):
    install(db)
    table, _ = LANES[purpose]
    db.execute(f"""UPDATE {table} SET state='interrupted',ended_at=?,reason='restart_after_claim'
        WHERE state='claimed' AND NOT (? AND EXISTS (
            SELECT 1 FROM project_cognitive_responses r
            WHERE r.purpose=? AND r.attempt_id={table}.mission_id AND r.receipt IS NOT NULL
            AND {table}.mission_id=(SELECT mission_id FROM missions ORDER BY seq DESC LIMIT 1)))""",
        (now, int(enabled), purpose))


def _claim_row(db, mission, purpose):
    table, field = LANES[purpose]
    columns = "state,claimed_at,event_id" if field == "review" else "state,claimed_at"
    row = db.execute(f"SELECT {columns} FROM {table} WHERE mission_id=?", (mission["mission_id"],)).fetchone()
    require(row is not None and row[0] == "claimed" and type(row[1]) is int
            and mission.get(field, {}).get("state") == "claimed",
            "mission_cognition_claim")
    if field == "review":
        require(row[2] == mission[field]["event_id"] == mission["work_result"]["event_id"],
                "mission_cognition_event")
    return row


def claim_or_pending(host, policy, purpose, *, remote_projects=None, scoped_remote_goal=False):
    store = host.missions
    if enabled(host):
        require(not isolated(host), "mission_cognition_gateway_denied")
        _, field = LANES[purpose]
        with transaction(store, write=True) as db:
            store._refresh(db, policy, int(store.clock()))
            current = _latest(store, db)
            if (current or {}).get(field, {}).get("state") == "claimed":
                row = db.execute("""SELECT receipt FROM project_cognitive_responses
                    WHERE purpose=? AND attempt_id=?""", (purpose, current["mission_id"])).fetchone()
                if row is not None and row[0] is not None:
                    return current
    if purpose == "mission.observe":
        return store.claim_cognition(policy)
    if remote_projects:
        if scoped_remote_goal is True:
            return store.claim_review(policy,remote_projects=remote_projects,scoped_remote_goal=True)
        return store.claim_review(policy,remote_projects=remote_projects)
    return store.claim_review(policy)


def route_allowed(host, purpose, client, params):
    from chatgpt_web_adapter import BrowserlessHTTPClient
    if isolated(host) or not enabled(host) or purpose not in MISSION_CHAT_PURPOSES:
        return False
    cognition = getattr(host, "mission_cognition", None)
    if (cognition is None or cognition.stateless is not None
            or type(client) is not BrowserlessHTTPClient or client is not cognition.client
            or client is getattr(host, "client", None)
            or host.config.model != "gpt-6-2-thinking" or host.config.effort != "high"):
        return False
    cid = cognition.registry.get("mission")
    fields = {"conversation", "temporary", "verify_final_text", "on_dispatch_identity"}
    if cid is not None:
        fields.add("reconcile_stalled_stream")
    return (set(params) == fields and params["conversation"] == cid
            and (cid is None or identity(cid) and params["reconcile_stalled_stream"] is True)
            and params["temporary"] is False and params["verify_final_text"] is True
            and callable(params["on_dispatch_identity"]))


def turn(host, mission, generation, purpose):
    cognition = host.mission_cognition
    review = purpose == "mission.review"
    require(purpose in LANES, "mission_cognition_purpose")
    if not enabled(host):
        return cognition.turn(mission, review=True) if review else cognition.turn(mission)
    require(not isolated(host) and cognition.stateless is None, "mission_cognition_gateway_denied")
    require(not mission.get("recovery_attempt") and not (
        review and (mission.get("continuation_preview") or {}).get("state") == "claimed"),
        "mission_cognition_other_claim")
    actual,prompt = prepare_turn(mission,cognition.agent_name,review=review,canonical_context=True)
    require(actual == purpose, "mission_cognition_prompt_route")
    return exchange_decision(host,mission,generation,purpose,mission["mission_id"],prompt,
        claim_for=lambda db,m: _claim_row(db,m,purpose),
        policy_live=lambda m,p: not review or p.execution_enabled and host.missions._reviewable(m))


def exchange_decision(host, mission, generation, purpose, attempt_id, prompt, *,
                      claim_for, policy_live, detailed=False, normalize=lambda m:m):
    """Shared native mission exchange. Caller supplies the exact admitted lane."""
    require(enabled(host) and not isolated(host) and purpose in MISSION_CHAT_PURPOSES,
            "mission_cognition_gateway_denied")
    cognition = host.mission_cognition
    require(cognition.stateless is None, "mission_cognition_gateway_denied")
    store = host.missions
    mid = mission["mission_id"]
    registry = cognition.registry
    cid = registry.get("mission")
    with transaction(store) as db:
        claim = claim_for(db, mission)
        row = db.execute("""SELECT intent FROM project_cognitive_responses
            WHERE purpose=? AND attempt_id=?""", (purpose, attempt_id)).fetchone()
        if row is not None:
            # A first-chat receipt may already have been registered before a
            # crash. Restore the original route, not a new continuation.
            stored = Intent(**parse_json(row[0].decode("utf-8"), max_bytes=4096)).validate()
            require(_encoded(stored) == row[0], "mission_cognition_intent_changed")
            bound = stored.bound_conversation_id
            require(bound is None or bound == cid, "mission_cognition_chat_changed")
        else:
            bound = cid
    wire = render_prompt(prompt)
    snapshot = canonical(dict(mission=mission, claim=list(claim)))
    intent = bind_intent(attempt_id=attempt_id, purpose=purpose, generation=generation,
        snapshot_bytes=snapshot, wire_prompt=wire, mode="continuing-persistent-high" if bound is not None else
        "fresh-persistent-high", max_chars=10000, max_bytes=40000, bound_conversation_id=bound)
    known = {registry.main_id, registry.get("coordinator"), registry.get("developer")}
    known.update(cognition._goal_conversations)
    require(bound is None or bound not in known, "mission_cognition_chat_forbidden")

    def source(db):
        current = _latest(store, db)
        if current is None or current["mission_id"] != mid or current["status"] != "active":
            return False
        try:
            current = normalize(current)
            current_claim = claim_for(db, current)
        except ValueError:
            return False
        return canonical(dict(mission=current, claim=list(current_claim))) == snapshot

    def live(db, policy):
        store._refresh(db, policy, int(store.clock()))
        current_cid = registry.get("mission")
        if bound is not None and current_cid != bound:
            return False
        if bound is None and row is None and current_cid is not None:
            return False
        return source(db) and policy_live(mission, policy)

    try:
        ack, receipt = fresh_exchange(host, lambda **kw: transaction(store, **kw),
            intent, known, wire, cognition.client, live=live, source=source)
    except Exception as exc:
        stage = getattr(exc, "request_stage", None)
        code = ("canonical_response_failed" if stage in ("canonical_final_text", "conversation_fetch")
                else "transport_failed" if stage in ("transport", "transport_timeout", "conversation_stream")
                or isinstance(exc, (OSError, TimeoutError)) else "send_failed")
        raise CognitionFailure(code) from exc

    returned = receipt.observation.conversation_id
    def register():
        if host._shutdown.is_set():
            return None
        existing = registry.get("mission")
        require(existing in (None, returned), "mission_cognition_registry_changed")
        if existing is None:
            require(bound is None, "mission_cognition_registry_lost")
            registry.remember("mission", returned)
        return True

    if host.control.admit(generation, register) is not True:
        raise CognitionFailure("identity_failed")
    try:
        decode_receipt(intent, ack, receipt, forbidden_ids=known)
    except ResponseError as exc:
        raise CognitionFailure("format_json") from exc
    return parse_decision(receipt.observation.raw,detailed=detailed)
