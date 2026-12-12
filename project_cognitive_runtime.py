"""Durable native project cognition, sharing the existing project claim lifecycle.

No new execution grant, scheduler, budget, external action or protected transport.
Fresh persistent CWA only. An uncertain write is never repeated. Saved raw
responses may be locally interpreted again under the original live claim.
"""
from dataclasses import asdict
from types import SimpleNamespace
import json
import sqlite3

from cognitive_response_contract import (
    Intent, DispatchAck, Observation, bind_intent, bind_dispatch, capture_receipt,
    canonical as record_bytes, decode_receipt, encode_receipt, restore_receipt,
    require,
)
from cwa_response import parse_json
from cwa_decision_receipts import render_prompt
from gateway_isolation import isolated
from project_kernel import canonical

# All SQL identifiers originate here, not from model output.
LANES = {
    "project.intent": ("intent_cognition", "project_intent_cognition", "intent_id", "claim_body", 8000),
    "project.planning": ("project_planning", "project_planning_requests", "id", "claim", 24000),
    "project.knowledge": ("project_consolidation", "project_consolidation_attempts", "id", "claim_body", 6000),
    "project.direction": ("project_direction_cognition", "project_direction_attempts", "proposal_id", "claim_body", 6000),
}


MISSION_CHAT_PURPOSES = frozenset((
    'mission.observe', 'mission.review', 'mission.observe.recovery',
    'mission.review.recovery', 'mission.review.accumulated',
    'mission.review.accumulated.recovery', 'mission.continuation.preview',
))


def mode(value):
    require(value in ("legacy", "durable-high"), "project_cognition_mode")
    return value


def enabled(host):
    return getattr(getattr(host, "config", None), "cwa_project_cognition_mode", "legacy") == "durable-high"


def _attempt(purpose, claim):
    return claim["proposal"]["event_id"] if purpose == "project.direction" else claim[LANES[purpose][2]]


def _known(lane):
    ids = {lane.registry.get(k) for k in ("mission", "coordinator", "developer")}
    ids.add(lane.registry.main_id)
    return ids


def _durability(db):
    require(db.execute("PRAGMA synchronous").fetchone()[0] >= 2
            and db.execute("PRAGMA journal_mode").fetchone()[0] in
            ("delete", "truncate", "persist", "wal"), "project_cognition_durability")


def install(db):
    _durability(db)
    db.execute("""CREATE TABLE IF NOT EXISTS project_cognitive_responses(
        purpose TEXT NOT NULL, attempt_id TEXT NOT NULL,
        intent BLOB NOT NULL, ack BLOB, receipt BLOB,
        PRIMARY KEY(purpose,attempt_id),
        CHECK(receipt IS NULL OR ack IS NOT NULL))""")
    db.execute("""CREATE TABLE IF NOT EXISTS project_cognitive_identities(
        identity TEXT PRIMARY KEY, purpose TEXT NOT NULL, attempt_id TEXT NOT NULL,
        FOREIGN KEY(purpose,attempt_id) REFERENCES project_cognitive_responses(purpose,attempt_id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS cognitive_mission_edges(
        assistant_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL,
        purpose TEXT NOT NULL, attempt_id TEXT NOT NULL,
        UNIQUE(purpose,attempt_id),
        FOREIGN KEY(purpose,attempt_id) REFERENCES project_cognitive_responses(purpose,attempt_id))""")


def _source(db, purpose, claim):
    _, table, key, body, _ = LANES[purpose]
    row = db.execute(f"SELECT {body},state FROM {table} WHERE {key}=?",
                     (_attempt(purpose, claim),)).fetchone()
    return row == (canonical(claim), "claimed")


def _live(db, lane, purpose, claim, policy):
    if purpose == "project.direction":
        return lane._live(db, claim, policy, int(lane.kernel.clock()))
    return lane._live(db, claim, policy)


def recover_lane(host, lane, purpose):
    if not enabled(host):
        return lane.recover()
    require(not isolated(host), "project_cognition_gateway_denied")
    _, table, key, _, _ = LANES[purpose]
    with lane.kernel.transaction(write=True) as db:
        install(db)
        # Preserve only a saved response; an ACK without a response is ambiguous.
        # No reissue even when the provider may never have received the request.
        db.execute(f"""UPDATE {table} SET state='interrupted',ended_at=?
            WHERE state='claimed' AND NOT EXISTS (
                SELECT 1 FROM project_cognitive_responses r
                WHERE r.purpose=? AND r.attempt_id={table}.{key}
                AND r.receipt IS NOT NULL)""", (int(lane.kernel.clock()), purpose))


def claim_or_pending(host, lane, purpose, policy):
    """Called under the existing short ControlState claim fence."""
    if enabled(host):
        require(not isolated(host), "project_cognition_gateway_denied")
        _, table, key, body, _ = LANES[purpose]
        with lane.kernel.transaction() as db:
            rows = db.execute(f"""SELECT t.{body},t.{key} FROM {table} t
                JOIN project_cognitive_responses r ON r.purpose=? AND r.attempt_id=t.{key}
                WHERE t.state='claimed' AND r.receipt IS NOT NULL LIMIT 2""",
                (purpose,)).fetchall()
        require(len(rows) <= 1, "project_cognition_claim_count")
        if rows:
            raw, aid = rows[0]
            claim = parse_json(raw, max_bytes=2000000)
            require(canonical(claim) == raw and _attempt(purpose, claim) == aid,
                    "project_cognition_claim_changed")
            return claim
    return lane.claim(policy)


def route_allowed(host, purpose, client, params):
    """The only native persistent callback route. No opaque Gateway client."""
    from chatgpt_web_adapter import BrowserlessHTTPClient
    if isolated(host) or not enabled(host) or purpose not in LANES:
        return False
    lane = getattr(host, LANES[purpose][0], None)
    return (lane is not None and type(client) is BrowserlessHTTPClient
            and client is lane.client and client is not getattr(host, "client", None)
            and host.config.model == "gpt-6-2-thinking" and host.config.effort == "high"
            and set(params) == {"conversation", "temporary", "verify_final_text", "on_dispatch_identity"}
            and params["conversation"] is None and params["temporary"] is False
            and params["verify_final_text"] is True and callable(params["on_dispatch_identity"]))


def _row(db, intent):
    return db.execute("""SELECT intent,ack,receipt FROM project_cognitive_responses
        WHERE purpose=? AND attempt_id=?""", (intent.purpose, intent.attempt_id)).fetchone()


def _encoded(obj):
    return record_bytes(obj.payload() if type(obj) is Intent else asdict(obj))


def _insert_identity(db, intent, value):
    db.execute("INSERT INTO project_cognitive_identities VALUES (?,?,?)",
               (value, intent.purpose, intent.attempt_id))


def _restore_ack(intent, raw):
    require(type(raw) is bytes and len(raw) <= 4096, "project_cognition_ack_missing")
    try:
        ack = DispatchAck(**parse_json(raw.decode("utf-8"), max_bytes=4096))
        require(_encoded(ack) == raw, "project_cognition_ack_changed")
        return ack.verify(intent)
    except (TypeError, ValueError, UnicodeError) as exc:
        raise ValueError("project_cognition_ack_invalid") from exc


def _identity_owner(db, value):
    return db.execute("SELECT purpose,attempt_id FROM project_cognitive_identities WHERE identity=?",
                      (value,)).fetchone()


def _chat_owner(db, cid):
    owner = _identity_owner(db, cid)
    if owner is not None:
        require(owner[0] in MISSION_CHAT_PURPOSES and db.execute(
            "SELECT 1 FROM cognitive_mission_edges WHERE conversation_id=? AND purpose=? AND attempt_id=?",
            (cid, *owner)).fetchone() == (1,), "mission_chat_identity_conflict")
    return owner


def _parent_allowed(db, intent, parent):
    owner = _identity_owner(db, parent)
    if owner is None:
        return True
    if intent.bound_conversation_id is None:
        return False
    return db.execute("""SELECT conversation_id,purpose,attempt_id FROM cognitive_mission_edges
                        WHERE assistant_id=?""", (parent,)).fetchone() == (
                            intent.bound_conversation_id, *owner)


def _load(db, intent, known):
    row = _row(db, intent)
    require(row is not None and row[0] == _encoded(intent) and row[2] is not None,
            "project_cognition_receipt_unavailable")
    ack = _restore_ack(intent, row[1])
    receipt = restore_receipt(intent, ack, row[2], forbidden_ids=known)
    observed = receipt.observation
    owner = (intent.purpose, intent.attempt_id)
    for value in (observed.user_message_id, observed.assistant_message_id):
        require(_identity_owner(db, value) == owner, "project_cognition_identity_changed")
    if intent.purpose in MISSION_CHAT_PURPOSES:
        require(_chat_owner(db, observed.conversation_id) is not None and db.execute(
            "SELECT conversation_id,purpose,attempt_id FROM cognitive_mission_edges WHERE assistant_id=?",
            (observed.assistant_message_id,)).fetchone() == (observed.conversation_id, *owner),
            "mission_chat_edge_changed")
        if intent.bound_conversation_id is None:
            require(_identity_owner(db, observed.conversation_id) == owner, "mission_chat_identity_changed")
        require(_parent_allowed(db, intent, ack.parent_message_id), "mission_chat_parent_changed")
    else:
        require(_identity_owner(db, observed.conversation_id) == owner, "project_cognition_identity_changed")
    return ack, receipt


def _local_result(intent, ack, receipt, known):
    # Raw bytes are durably saved before decoding; lane-specific parser still
    # decides schema, and the original Host finish still re-admits settlement.
    data = decode_receipt(intent, ack, receipt, forbidden_ids=known)
    return SimpleNamespace(text=canonical(data),
                           conversation=SimpleNamespace(conversation_id=receipt.observation.conversation_id))


def turn(host, lane, claim, generation, purpose):
    from project_scoped_cognition import LANES as SCOPED_LANES, scoped, turn as scoped_turn
    from gateway_cognition import protected_temporary_decisions
    if purpose in SCOPED_LANES and (scoped(claim) or getattr(lane,"scoped_exchange",False)
                                    or protected_temporary_decisions(host)):
        return scoped_turn(host,lane,claim,generation,purpose)
    if not enabled(host):
        return lane.turn(claim)
    require(not isolated(host), "project_cognition_gateway_denied")

    def send(prompt, *, purpose, client, conversation, temporary, verify_final_text):
        require(purpose == expected and client is lane.client and conversation is None
                and temporary is False and verify_final_text is True, "project_cognition_route")
        wire_prompt = render_prompt(prompt)
        limit = LANES[purpose][4]
        intent = bind_intent(attempt_id=_attempt(purpose, claim), purpose=purpose,
                             generation=generation, snapshot_bytes=canonical(claim).encode("utf-8"),
                             wire_prompt=wire_prompt, mode="fresh-persistent-high",
                             max_chars=limit, max_bytes=limit * 4)
        known = _known(lane)

        ack, receipt = fresh_exchange(
            host, lane.kernel.transaction, intent, known, wire_prompt, client,
            live=lambda db, policy: _live(db, lane, purpose, claim, policy),
            source=lambda db: _source(db, purpose, claim),
        )
        return _local_result(intent, ack, receipt, known)

    expected = purpose
    return lane.turn(claim, send=send)


def fresh_exchange(host, transaction, intent, known, wire_prompt, client, *,
                   live, source, extra=None, media_expected=False, check_media=lambda: None):
    """One fresh canonical exchange or local receipt recovery; no settlement.

    Host supplies exact live-claim and source checks in its existing database.
    """
    purpose, generation = intent.purpose, intent.generation
    continuation = intent.bound_conversation_id
    require(continuation is None or purpose in MISSION_CHAT_PURPOSES, "continuation_route_denied")
    extra = {} if extra is None else extra
    require(continuation is None or not extra and not media_expected, "continuation_media_denied")
    check_media()
    def reserve():
        if host._shutdown.is_set():
            return None
        policy = host._mission_policy(generation)
        with transaction(write=True) as db:
            _durability(db)
            require(live(db, policy), "project_cognition_stale")
            row = _row(db, intent)
            if row is not None:
                # A previous reservation is never a new send permit.
                return _load(db, intent, known)
            db.execute("""INSERT INTO project_cognitive_responses(purpose,attempt_id,intent)
                VALUES (?,?,?)""", (purpose, intent.attempt_id, _encoded(intent)))
            return True

    admitted = host.control.admit(generation, reserve)
    require(admitted is not None, "project_cognition_stop")
    if admitted is not True:
        ack, receipt = admitted
        return ack, receipt

    def acknowledge(prepared):
        ack = bind_dispatch(intent, prepared, forbidden_ids=known)
        check_media()

        def commit():
            if host._shutdown.is_set():
                return None
            policy = host._mission_policy(generation)
            with transaction(write=True) as db:
                _durability(db)
                require(live(db, policy)
                        and _row(db, intent) == (_encoded(intent), None, None),
                        "project_cognition_ack_stale")
                require(_parent_allowed(db, intent, ack.parent_message_id), "project_cognition_parent_reused")
                if continuation is not None:
                    _chat_owner(db, continuation)
                    for _, table, _, _, _ in LANES.values():
                        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                            require(not db.execute(f"SELECT 1 FROM {table} WHERE conversation_id=?",
                                                   (continuation,)).fetchone(), "mission_chat_project_reuse")
                _insert_identity(db, intent, ack.user_message_id)
                changed = db.execute("""UPDATE project_cognitive_responses SET ack=?
                    WHERE purpose=? AND attempt_id=? AND ack IS NULL AND receipt IS NULL""",
                    (_encoded(ack), purpose, intent.attempt_id)).rowcount
                require(changed == 1, "project_cognition_ack_conflict")
            return True

        require(host.control.admit(generation, commit) is True, "project_cognition_stop")
        return None

    # Actual production route requires the exact BrowserlessHTTPClient,
    # with canonical verification, not a synthetic Gateway text result.
    if continuation is not None:
        extra = {**extra, "reconcile_stalled_stream": True}
    result = host._cwa_send(wire_prompt, purpose=purpose, client=client,
                            conversation=continuation, temporary=False, verify_final_text=True,
                            on_dispatch_identity=acknowledge, **extra)
    r = result.request
    c = result.conversation
    require(r.requested_reasoning_effort == "high" and r.conversation_id == c.conversation_id
            and (not r.handoff_recovery_mode or (continuation is not None
                 and r.handoff_recovery_mode == 'stalled_stream_canonical'))
            and r.has_media is media_expected,
            "project_cognition_transport_diagnostics")
    observed = Observation(c.conversation_id, result.submitted_user_message_id, c.message_id,
                           result.text, r.requested_model, r.sent_model, r.observed_model,
                           r.sent_reasoning_effort, r.observed_reasoning_effort,
                           r.temporary, r.is_continuation, c.finish_reason, "canonical-final")
    with transaction(write=True) as db:
        _durability(db)
        row = _row(db, intent)
        require(source(db) and row is not None
                and row[0] == _encoded(intent) and row[2] is None, "project_cognition_receipt_stale")
        ack = _restore_ack(intent, row[1])
        require(r.parent_message_id == ack.parent_message_id
                and db.execute("SELECT purpose,attempt_id FROM project_cognitive_identities WHERE identity=?",
                               (ack.user_message_id,)).fetchone() == (purpose, intent.attempt_id),
                "project_cognition_response_edge")
        receipt = capture_receipt(intent, ack, observed, forbidden_ids=known)
        # Guard against reuse of any previously settled project chat,
        # including ones from the older non-durable contract.
        for _, table, _, _, _ in LANES.values():
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                require(not db.execute(f"SELECT 1 FROM {table} WHERE conversation_id=?",
                                       (observed.conversation_id,)).fetchone(),
                        "project_cognition_conversation_reused")
        if continuation is None or _chat_owner(db, observed.conversation_id) is None:
            _insert_identity(db, intent, observed.conversation_id)
        _insert_identity(db, intent, observed.assistant_message_id)
        if purpose in MISSION_CHAT_PURPOSES:
            db.execute("INSERT INTO cognitive_mission_edges VALUES (?,?,?,?)",
                       (observed.assistant_message_id, observed.conversation_id, purpose, intent.attempt_id))
        changed = db.execute("""UPDATE project_cognitive_responses SET receipt=?
            WHERE purpose=? AND attempt_id=? AND receipt IS NULL""",
            (encode_receipt(intent, ack, receipt, forbidden_ids=known), purpose, intent.attempt_id)).rowcount
        require(changed == 1, "project_cognition_receipt_conflict")
    # Independently reload the committed bytes, not the in-memory response.
    with transaction() as db:
        ack, receipt = _load(db, intent, known)
    return ack, receipt

