"""Native High collaboration decisions; never a publication or work grant."""
from contextlib import closing, contextmanager
from types import SimpleNamespace
from cognitive_response_contract import bind_intent, decode_receipt, require
from cwa_decision_receipts import render_prompt
from collaboration_protocol import encode, decode
from gateway_isolation import isolated
from project_cognitive_runtime import install, fresh_exchange

LANES = {"collaboration.natural": "natural_turns", "collaboration.project": "project_objectives"}


def enabled(host):
    return getattr(getattr(host, "config", None), "cwa_collaboration_cognition_mode", "legacy") == "durable-high"


def route_allowed(host, purpose, client, params):
    from chatgpt_web_adapter import BrowserlessHTTPClient
    from shared_review_cognition import PURPOSE_FILES
    from dynamic_assessment_cognition import LANES as DYNAMIC_ASSESSMENTS
    fields={"conversation", "temporary", "verify_final_text", "on_dispatch_identity"}
    if purpose in PURPOSE_FILES:
        fields.add("media")
        media=params.get("media")
        from pathlib import Path
        if type(media) is not list or len(media)!=1 or not isinstance(media[0],(str,Path)) or Path(media[0]).name!=PURPOSE_FILES[purpose]:
            return False
    return (enabled(host) and not isolated(host) and purpose in (*LANES, 'collaboration.dialogue', *PURPOSE_FILES, *DYNAMIC_ASSESSMENTS)
            and type(client) is BrowserlessHTTPClient
            and client is getattr(host, "_collaboration_cwa_client", None)
            and client is not getattr(host, "client", None)
            and host.config.model == "gpt-6-2-thinking" and host.config.effort == "high"
            and set(params) == fields
            and params["conversation"] is None and params["temporary"] is False
            and params["verify_final_text"] is True and callable(params["on_dispatch_identity"]))


@contextmanager
def transaction(lane, *, write=False):
    with closing(lane.store.connect()) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


def startup(db, purpose, durable):
    table = LANES[purpose]
    if durable:
        install(db)
        db.execute("""CREATE TABLE IF NOT EXISTS collaboration_cognitive_claims(
            purpose TEXT NOT NULL, id TEXT NOT NULL, snapshot BLOB NOT NULL,
            PRIMARY KEY(purpose,id))""")
        db.execute(f"""UPDATE {table} SET state='interrupted' WHERE state='claimed'
            AND NOT EXISTS (SELECT 1 FROM project_cognitive_responses r
            WHERE r.purpose=? AND r.attempt_id={table}.id AND r.receipt IS NOT NULL)""", (purpose,))
    else:
        db.execute(f"UPDATE {table} SET state='interrupted' WHERE state='claimed'")


def save_claim(db, purpose, claim):
    db.execute("INSERT INTO collaboration_cognitive_claims VALUES (?,?,?)",
               (purpose, claim["id"], encode(claim)))


def _snapshot(db, purpose, aid):
    if purpose == "collaboration.project":
        row = db.execute("SELECT snapshot FROM project_objectives WHERE id=?", (aid,)).fetchone()
    else:
        row = db.execute("SELECT snapshot FROM collaboration_cognitive_claims WHERE purpose=? AND id=?",
                         (purpose, aid)).fetchone()
    return row[0] if row else None


def pending(lane, purpose):
    table = LANES[purpose]
    with transaction(lane) as db:
        row = db.execute(f"""SELECT t.id FROM {table} t JOIN project_cognitive_responses r
            ON r.attempt_id=t.id AND r.purpose=? WHERE t.state='claimed'
            AND r.receipt IS NOT NULL ORDER BY t.rowid LIMIT 1""", (purpose,)).fetchone()
        if not row:
            return None
        raw = _snapshot(db,purpose,row[0])
        require(type(raw) is bytes and 0 < len(raw) <= 2000000, "collaboration_snapshot_missing")
        claim = decode(raw)
        require(type(claim) is dict and claim["id"] == row[0] and encode(claim) == raw,
                "collaboration_snapshot_changed")
        return claim


def claim_or_pending(host, lane, purpose, generation, owners):
    if enabled(host):
        require(not isolated(host) and lane.durable, "collaboration_cognition_disabled")
        saved = pending(lane,purpose)
        if saved is not None:
            return saved
    return lane.claim(generation,owners)


def _source(db, purpose, claim):
    aid = claim["id"]
    if _snapshot(db,purpose,aid) != encode(claim):
        return False
    if purpose == "collaboration.project":
        return db.execute("SELECT state FROM project_objectives WHERE id=?", (aid,)).fetchone() == ("claimed",)
    return db.execute("""SELECT grant_id,repo,remote_id,number,revision,state FROM natural_turns WHERE id=?""",
                      (aid,)).fetchone() == (claim["grant_id"],claim["repo"],claim["remote_id"],
                                             claim["number"],claim["revision"],"claimed")


def exchange(host,lane,purpose,claim,prompt,client,*,generation,owners,forbidden_ids):
    require(enabled(host) and lane.durable and not isolated(host), "collaboration_cognition_disabled")
    known = set(forbidden_ids)
    wire = render_prompt(prompt)
    intent = bind_intent(attempt_id=claim["id"],purpose=purpose,generation=generation,
        snapshot_bytes=encode(claim),wire_prompt=wire,mode="fresh-persistent-high",
        max_chars=12000,max_bytes=48000)

    def live(db,policy):
        if not _source(db,purpose,claim):
            return False
        now = int(lane.clock())
        if purpose == "collaboration.project":
            return bool(lane._live(db,claim["id"],generation,owners,now))
        from collaboration_natural_dialogue import source_identity
        g = lane._live(db,claim["grant_id"],generation,owners,now)
        kind,rid = source_identity(claim["remote_id"])
        latest = lane._latest(db,claim["repo"],kind,rid)
        return bool(g and latest and latest[0] == claim["revision"]
                    and lane._open(db,claim["repo"],claim["number"]))

    ack,receipt = fresh_exchange(host,lambda **kw:transaction(lane,**kw),intent,known,wire,client,
        live=live,source=lambda db:_source(db,purpose,claim))
    # Also reject identities from pre-existing legacy collaboration journals.
    from collaboration_commitment_negotiation import Negotiation
    with transaction(lane) as db:
        require(not Negotiation._identity_used(db,receipt.observation.conversation_id),
                "collaboration_legacy_identity_reused")
    decode_receipt(intent,ack,receipt,forbidden_ids=known)
    return SimpleNamespace(text=receipt.observation.raw,
        conversation=SimpleNamespace(conversation_id=receipt.observation.conversation_id))
