"""Native goal-assessment recovery using the common cognitive exchange.

The existing mission claim, budget and finish transaction remain authoritative.
Only a stored canonical receipt can resume locally; no generation replay.
"""
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace

from cognitive_response_contract import bind_intent, canonical, sha, decode_receipt, require
from cwa_response import ResponseError
from cwa_decision_receipts import render_prompt
from gateway_isolation import isolated
from mission_cognition import CognitionFailure
from mission_continuation import digest
from mission_goal_evaluation import build_contract, contract_bytes, MAX_RESPONSE_BYTES
from mission_post_goal import evaluation_claim_live
from project_cognitive_runtime import install, fresh_exchange

PURPOSE = "mission.goal_evaluation"


def enabled(host):
    return getattr(getattr(host, "config", None), "cwa_goal_cognition_mode", "legacy") == "durable-high"


def attempt_id(mission):
    return (mission["mission_id"] + ":" + str(len(mission.get("goal_evaluation_history", [])) + 1)
            + ":" + digest(mission["goal_evaluation"]["request"]))


@contextmanager
def transaction(store, *, write=False):
    with closing(store.journal._connect()) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        store.journal._check_identity(db)
        yield db


def _latest(store, db):
    return store._with_cognition(db, store._row(db.execute(
        "SELECT grant_body,status,ended_at,end_reason FROM missions ORDER BY seq DESC LIMIT 1").fetchone()))


def _same_claim(current, mission):
    a = (current or {}).get("goal_evaluation") or {}
    b = mission["goal_evaluation"]
    return bool(current and current["mission_id"] == mission["mission_id"]
                and a.get("state") == b["state"] == "claimed"
                and a["request"] == b["request"] and a["claimed_at"] == b["claimed_at"]
                and attempt_id(current) == attempt_id(mission))


def _live(store, db, mission, policy):
    now = int(store.clock())
    store._refresh(db, policy, now)
    current = _latest(store, db)
    return _same_claim(current, mission) and evaluation_claim_live(
        current, mission["goal_evaluation"]["request"], policy, now)


def preserve_pending(db, *, enabled, now):
    """Exclusive startup, inside the existing recovery transaction."""
    install(db)
    # A retry has a distinct history ordinal even if its request is unchanged.
    db.execute("""UPDATE mission_goal_evaluations SET state='interrupted',
        ended_at=?,reason='restart_after_claim'
        WHERE state='claimed' AND NOT (? AND EXISTS (
            SELECT 1 FROM project_cognitive_responses r
            WHERE r.purpose=? AND r.receipt IS NOT NULL
            AND r.attempt_id=mission_goal_evaluations.mission_id || ':' ||
                (1 + (SELECT COUNT(*) FROM mission_goal_history h
                    WHERE h.mission_id=mission_goal_evaluations.mission_id))
                || ':' || mission_goal_evaluations.request_sha256
            AND mission_goal_evaluations.mission_id=
                (SELECT mission_id FROM missions ORDER BY seq DESC LIMIT 1)))""",
        (now, int(enabled), PURPOSE))


def claim_or_pending(host, policy):
    store = host.missions
    if not enabled(host):
        return store.claim_goal_evaluation(policy)
    require(not isolated(host), "goal_cognition_gateway_denied")
    # Under the original ControlState claim fence; never debit pending again.
    with transaction(store, write=True) as db:
        store._refresh(db, policy, int(store.clock()))
        current = _latest(store, db)
        a = (current or {}).get("goal_evaluation") or {}
        if a.get("state") == "claimed":
            row = db.execute("""SELECT receipt FROM project_cognitive_responses
                WHERE purpose=? AND attempt_id=?""", (PURPOSE, attempt_id(current))).fetchone()
            if row is not None and row[0] is not None:
                return current
    return store.claim_goal_evaluation(policy)


def route_allowed(host, client, params):
    from chatgpt_web_adapter import BrowserlessHTTPClient
    if isolated(host) or not enabled(host):
        return False
    cognition = getattr(host, "mission_cognition", None)
    if (cognition is None or cognition.stateless is not None
            or type(client) is not BrowserlessHTTPClient or client is not cognition.client
            or client is getattr(host, "client", None)
            or host.config.model != "gpt-6-2-thinking" or host.config.effort != "high"):
        return False
    fields = {"conversation", "temporary", "verify_final_text", "on_dispatch_identity"}
    if cognition.goal_attachment:
        fields.add("media")
    return (set(params) == fields and params["conversation"] is None
            and params["temporary"] is False and params["verify_final_text"] is True
            and callable(params["on_dispatch_identity"]))


def turn(host, mission, generation):
    cognition = host.mission_cognition
    if not enabled(host):
        return cognition.goal_turn(mission)
    require(not isolated(host) and cognition.stateless is None, "goal_cognition_gateway_denied")
    store = host.missions
    a = mission["goal_evaluation"]
    require(a["state"] == "claimed" and type(a["claimed_at"]) is int, "goal_cognition_claim")
    contract = build_contract(mission)
    require(contract is not None and contract["contract_sha256"] == a["request"]["contract_sha256"],
            "goal_cognition_contract")
    payload = contract_bytes(contract) if cognition.goal_attachment else None
    snapshot = canonical(dict(request=a["request"], attempt_id=attempt_id(mission),
                              claimed_at=a["claimed_at"], attachment_sha256=sha(payload) if payload is not None else None))
    known = {cognition.registry.get(k) for k in ("mission", "coordinator", "developer")}
    known.add(cognition.registry.main_id)
    known.update(cognition._goal_conversations)

    def send(prompt, *, purpose, client, conversation, temporary, verify_final_text, **extra):
        require(purpose == PURPOSE and client is cognition.client and conversation is None
                and temporary is False and verify_final_text is True, "goal_cognition_route")

        def media_bound():
            if payload is None:
                require(not extra, "goal_cognition_unexpected_attachment")
            else:
                require(set(extra) == {"media"} and type(extra["media"]) is list
                        and len(extra["media"]) == 1, "goal_cognition_attachment")
                path = Path(extra["media"][0])
                require(path.name == "goal_evidence.txt" and not path.is_symlink()
                        and path.stat().st_size == len(payload) and path.read_bytes() == payload,
                        "goal_cognition_attachment_changed")

        wire_prompt = render_prompt(prompt)
        intent = bind_intent(attempt_id=attempt_id(mission), purpose=PURPOSE,
            generation=generation, snapshot_bytes=snapshot, wire_prompt=wire_prompt,
            mode="fresh-persistent-high", max_chars=MAX_RESPONSE_BYTES, max_bytes=MAX_RESPONSE_BYTES)
        ack, receipt = fresh_exchange(
            host, lambda **kwargs: transaction(store, **kwargs), intent, known,
            wire_prompt, client, extra=extra, media_expected=payload is not None,
            check_media=media_bound,
            live=lambda db, policy: _live(store, db, mission, policy),
            source=lambda db: _same_claim(_latest(store, db), mission),
        )
        try:
            data = decode_receipt(intent, ack, receipt, forbidden_ids=known)
        except ResponseError as exc:
            # Only a verified, durably saved malformed response may become a
            # format failure eligible for the existing separately budgeted repair.
            raise CognitionFailure("format_json") from exc
        return SimpleNamespace(text=canonical(data).decode("utf-8"),
            conversation=SimpleNamespace(conversation_id=receipt.observation.conversation_id))

    return cognition.goal_turn(mission, send=send)
