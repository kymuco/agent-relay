"""CR-05 temporary CWA proposal transport.

The common Intent/ACK/Receipt contract records each transport attempt.
Existing Host claims and Gateway admission still authorize every effect.
Temporary-chat plugin isolation is an operator trust assumption, not an
attestation from SSE. No continuation, media, fallback or automatic replay.
An interrupted caller lifecycle is not resumed by this transport.
"""
from contextlib import closing, contextmanager
from dataclasses import dataclass, asdict
from threading import Lock
from uuid import uuid4

from chatgpt_web_adapter import BrowserlessHTTPClient
from cognitive_response_contract import (
    MODES, bind_intent, bind_dispatch, capture_receipt, restore_receipt,
    encode_receipt, canonical, require, Observation, DispatchAck, identity,
)
from cwa_decision_receipts import render_prompt, syntax_only
from cwa_response import parse_json, ResponseError
from capability_gateway import MAX_REQUEST_BYTES

MAX_PROMPT_BYTES = 196608 + 4096
HIGH = frozenset((
    "gateway.developer", "gateway.mission", "gateway.main",
    "gateway.collaboration_dynamic_source_review",
    "gateway.collaboration_dynamic_objective_assessment",
    "gateway.project_intent", "gateway.project_planning",
    "gateway.project_knowledge", "gateway.project_direction",
))


@dataclass(frozen=True)
class GatewayReply:
    text: str
    conversation_id: str


class GatewayCwaTransport:
    def __init__(self, client, journal, control, *, forbidden=lambda: (),
                 shutting_down=lambda: False):
        require(type(client) is BrowserlessHTTPClient, "gateway_cwa_client_denied")
        self._client, self._journal, self._control = client, journal, control
        self._forbidden, self._shutting_down = forbidden, shutting_down
        self._lock = Lock()
        with self._transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS gateway_cwa_turns(
                id TEXT PRIMARY KEY, intent BLOB NOT NULL,
                ack BLOB, receipt BLOB)""")
            db.execute("""CREATE TABLE IF NOT EXISTS gateway_cwa_identities(
                identity TEXT PRIMARY KEY, attempt_id TEXT NOT NULL)""")

    @contextmanager
    def _transaction(self):
        with closing(self._journal._connect()) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            require(db.execute("PRAGMA synchronous").fetchone()[0] >= 2
                    and db.execute("PRAGMA journal_mode").fetchone()[0].lower()
                    in ("delete", "truncate", "persist", "wal"), "gateway_cwa_not_durable")
            db.execute("BEGIN IMMEDIATE")
            self._journal._check_identity(db)
            yield db

    def _admit(self, generation, fn):
        def guarded():
            require(not self._shutting_down(), "gateway_cwa_shutdown")
            return fn()
        require(self._control.admit(generation, guarded) is True, "gateway_cwa_stopped")

    def __call__(self, prompt):
        return self.turn(prompt, purpose="gateway.developer").text

    def developer_turn(self, prompt, *, binding, step, live):
        """Bind a paid proposal to its original immutable mission/step.

        The caller has already spent the step in its authoritative loop.
        A duplicate attempt is rejected by the journal before another send.
        Do not automatically resume an interrupted worker or mutation.
        """
        from mission_gateway import MissionBinding
        from mission_gateway_loop import MAX_PROPOSALS
        from cognitive_response_contract import sha
        try:
            require(type(binding) is MissionBinding
                    and binding.grant.valid()
                    and type(step) is int and 1 <= step <= MAX_PROPOSALS
                    and callable(live), "gateway_cwa_developer_binding")
            require(type(prompt) is str and bool(prompt.strip())
                    and len(prompt.encode("utf-8")) <= MAX_PROMPT_BYTES,
                    "gateway_cwa_prompt_size")
            snapshot = canonical(dict(binding=asdict(binding), step=step))
            attempt = "developer-" + sha(snapshot)
            with self._lock:
                require(live() is True, "gateway_cwa_developer_stale")
                return self._turn(prompt, "gateway.developer", binding.grant.generation,
                                  attempt_id=attempt, snapshot=snapshot, live=live).text
        except Exception:
            raise ValueError("gateway_model_response_unavailable") from None

    def decision(self, prompt, params):
        """Reuse the dynamic claim's existing durable ACK and stream receipt.

        The owning negotiation ledger, not this generic transport journal,
        binds the exact claim, generation, prompt and restart recovery.
        """
        from cwa_cognitive_profiles import temporary_decision
        from cognitive_response_contract import identity
        try:
            require(type(prompt) is str and bool(prompt.strip())
                    and len(prompt.encode("utf-8")) <= MAX_PROMPT_BYTES,
                    "gateway_cwa_prompt_size")
            require(set(params) == {"conversation", "temporary", "verify_final_text",
                                     "on_dispatch_identity"}
                    and callable(params["on_dispatch_identity"]), "gateway_cwa_decision_context")
            callback = params["on_dispatch_identity"]
            prepared = None
            known = set(self._forbidden())

            def acknowledge(value):
                nonlocal prepared
                require(prepared is None and type(value) is dict
                        and set(value) == {"conversation_id", "parent_message_id", "user_message_id", "temporary"}
                        and value["conversation_id"] is None and value["temporary"] is True,
                        "gateway_cwa_decision_ack")
                parent, user = value["parent_message_id"], value["user_message_id"]
                require(identity(parent) and identity(user) and parent != user
                        and not ({parent, user} & (known | set(self._forbidden()))),
                        "gateway_cwa_decision_identity")
                # The original Host callback commits the claim-bound ACK.
                require(not self._shutting_down(), "gateway_cwa_shutdown")
                require(callback(dict(value)) is None, "gateway_cwa_decision_ack_denied")
                prepared = dict(value)
                return None

            with self._lock:
                require(not self._shutting_down(), "gateway_cwa_shutdown")
                result = temporary_decision(self._client, prompt,
                    {**params, "on_dispatch_identity": acknowledge})
                r, c = result.request, result.conversation
                ids = (c.conversation_id, result.submitted_user_message_id, c.message_id)
                require(prepared is not None
                        and result.submitted_user_message_id == prepared["user_message_id"]
                        and r.parent_message_id == prepared["parent_message_id"]
                        and r.requested_reasoning_effort is None and r.has_media is False
                        and all(identity(x) for x in ids) and len(set(ids)) == 3
                        and prepared["parent_message_id"] not in ids
                        and not (set(ids) & (known | set(self._forbidden()))),
                        "gateway_cwa_decision_response")
                return result
        except Exception:
            raise ValueError("gateway_model_response_unavailable") from None

    def turn(self, prompt, *, purpose):
        try:
            require(purpose in HIGH, "gateway_cwa_purpose_denied")
            require(type(prompt) is str and bool(prompt.strip())
                    and len(prompt.encode("utf-8")) <= MAX_PROMPT_BYTES,
                    "gateway_cwa_prompt_size")
            generation = self._control.generation()
            with self._lock:
                return self._turn(prompt, purpose, generation)
        except Exception as exc:
            if purpose=="gateway.project_planning":
                from project_planning_recovery import classify_gateway
                raise classify_gateway(exc) from None
            raise ValueError("gateway_model_response_unavailable") from None

    def scoped_turn(self, prompt, *, purpose, attempt_id, snapshot, generation, live):
        """Host-scoped proposal. The guard reads the SAME journal transaction.

        The caller supplies an already-admitted claim, not a new authority.
        'live(db)' must be a local read-only predicate and must not reacquire
        ControlState or open a nested write transaction. Durable ACK is the
        dispatch-admission point; an admitted send may still be in flight.
        """
        try:
            require(purpose in ("gateway.project_planning","gateway.mission_goal",
                                "gateway.project_intent","gateway.project_knowledge","gateway.project_direction")
                    and identity(attempt_id)
                    and type(snapshot) is bytes and bool(snapshot)
                    and type(generation) is int and generation>=0 and callable(live),
                    "gateway_cwa_scoped_binding")
            require(type(prompt) is str and bool(prompt.strip())
                    and len(prompt.encode("utf-8"))<=MAX_PROMPT_BYTES,
                    "gateway_cwa_prompt_size")
            with self._lock:
                return self._turn(prompt,purpose,generation,attempt_id=attempt_id,
                                  snapshot=snapshot,claim_live=live)
        except Exception as exc:
            from project_planning_recovery import classify_gateway
            raise classify_gateway(exc) from None

    def _turn(self, prompt, purpose, generation, *, attempt_id=None, snapshot=None,
              live=lambda: True, claim_live=None):
        mode = "temporary-high"
        model, effort, _, _ = MODES[mode]
        plain = purpose == "gateway.main"
        wire = prompt if plain else render_prompt(prompt)
        max_chars, max_bytes = ((MAX_REQUEST_BYTES, MAX_REQUEST_BYTES)
                               if purpose == "gateway.developer" else (16000, 64000))
        intent = bind_intent(attempt_id=attempt_id or uuid4().hex, purpose=purpose,
            generation=generation, snapshot_bytes=prompt.encode("utf-8") if snapshot is None else snapshot,
            wire_prompt=wire, mode=mode, max_chars=max_chars, max_bytes=max_bytes)
        record = canonical(intent.payload())
        known = set(self._forbidden())

        def check_claim(db):
            require(claim_live is None or claim_live(db) is True,
                    "gateway_cwa_claim_stale")

        def reserve():
            with self._transaction() as db:
                check_claim(db)
                db.execute("INSERT INTO gateway_cwa_turns(id,intent) VALUES (?,?)",
                           (intent.attempt_id, record))
            return True

        require(live() is True, "gateway_cwa_claim_stale")
        self._admit(generation, reserve)
        chunks, size, done, bad = [], 0, False, False

        def token(value):
            nonlocal size, bad
            if type(value) is not str or done:
                bad = True
                return
            size += len(value)
            if size > max_chars:
                bad = True
            elif value:
                chunks.append(value)

        def event(value):
            nonlocal done, bad
            if type(value) is not dict:
                bad = True
                return
            kind = value.get("type")
            if kind == "raw_sse_done":
                if done:
                    bad = True
                done = True
            elif isinstance(kind, str) and kind.startswith(("stream_handoff", "stream_recovery")):
                bad = True

        def acknowledge(prepared):
            require(live() is True, "gateway_cwa_claim_stale")
            ack = bind_dispatch(intent, prepared, forbidden_ids=known | set(self._forbidden()))
            def commit():
                with self._transaction() as db:
                    check_claim(db)
                    require(not db.execute("SELECT 1 FROM gateway_cwa_identities WHERE identity=?",
                        (ack.parent_message_id,)).fetchone(), "gateway_cwa_parent_reused")
                    db.execute("INSERT INTO gateway_cwa_identities VALUES (?,?)",
                               (ack.user_message_id, intent.attempt_id))
                    require(db.execute("""UPDATE gateway_cwa_turns SET ack=?
                        WHERE id=? AND intent=? AND ack IS NULL AND receipt IS NULL""",
                        (canonical(asdict(ack)), intent.attempt_id, record)).rowcount == 1,
                        "gateway_cwa_ack_conflict")
                return True
            self._admit(generation, commit)
            require(live() is True and self._control.permits(generation)
                    and not self._shutting_down(), "gateway_cwa_claim_stale")
            return None

        result = self._client.send(wire, model=model, reasoning_effort=effort,
            conversation=None, temporary=True, on_token=token, on_event=event,
            on_dispatch_identity=acknowledge)
        r, c = result.request, result.conversation
        require(not bad and done and result.text == "".join(chunks)
                and r.requested_reasoning_effort == effort
                and r.has_media is False and not r.handoff_recovery_mode
                and r.conversation_id == c.conversation_id, "gateway_cwa_stream_unverified")
        obs = Observation(c.conversation_id, result.submitted_user_message_id,
            c.message_id, result.text, r.requested_model, r.sent_model,
            r.observed_model, r.sent_reasoning_effort, r.observed_reasoning_effort,
            r.temporary, r.is_continuation, c.finish_reason, "stream-only")
        known |= set(self._forbidden())
        with self._transaction() as db:
            row = db.execute("SELECT intent,ack,receipt FROM gateway_cwa_turns WHERE id=?",
                             (intent.attempt_id,)).fetchone()
            require(row is not None and row[0] == record and row[1] is not None
                    and row[2] is None, "gateway_cwa_receipt_conflict")
            ack = DispatchAck(**parse_json(row[1].decode("utf-8")))
            require(r.parent_message_id == ack.parent_message_id
                    and db.execute("SELECT attempt_id FROM gateway_cwa_identities WHERE identity=?",
                        (ack.user_message_id,)).fetchone() == (intent.attempt_id,),
                    "gateway_cwa_edge_mismatch")
            receipt = capture_receipt(intent, ack, obs, forbidden_ids=known)
            for identifier in (obs.conversation_id, obs.assistant_message_id):
                db.execute("INSERT INTO gateway_cwa_identities VALUES (?,?)",
                           (identifier, intent.attempt_id))
            require(db.execute("""UPDATE gateway_cwa_turns SET receipt=? WHERE id=?
                AND receipt IS NULL""", (encode_receipt(intent, ack, receipt,
                forbidden_ids=known), intent.attempt_id)).rowcount == 1,
                "gateway_cwa_receipt_conflict")

        # Consume only committed evidence. A stale response may be recorded,
        # but it is never returned to a stopped caller.
        with self._transaction() as db:
            raw = db.execute("SELECT receipt FROM gateway_cwa_turns WHERE id=?",
                             (intent.attempt_id,)).fetchone()[0]
            receipt = restore_receipt(intent, ack, raw, forbidden_ids=known)
        if claim_live is not None:
            def confirm_live():
                with self._transaction() as db:
                    check_claim(db)
                return True
            self._admit(generation,confirm_live)
        require(live() is True and not self._shutting_down()
                and self._control.permits(generation), "gateway_cwa_stopped")
        text = receipt.observation.raw
        if not plain:
            try:
                text = canonical(parse_json(text, max_bytes=max_bytes)).decode("utf-8")
            except ResponseError as exc:
                # Only real syntax errors can reach the caller's existing
                # bounded format repair. Other decoder violations are terminal.
                if not syntax_only(exc):
                    raise
            require(len(text.encode("utf-8")) <= max_bytes, "gateway_cwa_decoded_size")
        return GatewayReply(text, obs.conversation_id)
