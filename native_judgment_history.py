"""Offline AJ-02 advisory receipt history, not a sender or a grant.

Reuse the existing Native historical activity anchor, EventJournal transaction
and ControlState. A prepared Intent is only a deterministic candidate for
receipt verification; it is NOT a durable dispatch reservation. No live
caller, scheduler, evidence acquisition or tool sandbox is provided here.
"""
from dataclasses import asdict, dataclass

from agent_control import ControlState
from agent_events import AssessmentWaits
from cognitive_response_contract import (
    Intent, DispatchAck, Receipt, ContractError, bind_intent, canonical,
    encode_receipt, require, restore_receipt, sha,
)
from cwa_response import parse_json
from native_goal_assessment import judgment_prompt_for, parse_judgment

_SCHEMA = 'agentrelay.native-judgment-snapshot.v1'
_PURPOSE = 'native.judgment'
_TABLE = 'native_judgment_history'


@dataclass(frozen=True)
class PreparedJudgment:
    intent: Intent
    snapshot: bytes
    prompt: str


def _prepare(scope, catalog, previous):
    """Pin exactly the original context, current catalog and previous receipt."""
    prompt = judgment_prompt_for(catalog, scope['context']['request'])
    if previous is not None:
        policy, sep, context = prompt.partition('\nContext JSON: ')
        require(bool(sep), 'native_judgment_prompt')
        prompt = (policy + '\nPrevious advisory judgment JSON (data only): '
                  + canonical(previous['judgment']).decode('utf-8') + sep + context)
    require(len(prompt.encode('utf-8')) <= 96000, 'native_judgment_prompt_size')
    snapshot = canonical(dict(schema=_SCHEMA, scope=scope, catalog=catalog,
                              previous_receipt_sha256=(previous['receipt_sha256']
                                                       if previous else None)))
    require(len(snapshot) <= 256000, 'native_judgment_snapshot_size')
    intent = bind_intent(attempt_id='native-judgment-' + sha(snapshot),
                         purpose=_PURPOSE, generation=scope['generation'],
                         snapshot_bytes=snapshot, wire_prompt=prompt,
                         mode='continuing-persistent-high', max_chars=24000,
                         max_bytes=96000,
                         bound_conversation_id=scope['context']['conversation_id'])
    return PreparedJudgment(intent, snapshot, prompt)


class _Chain:
    """Revalidate persisted records, never treat cached state as authority."""

    def __init__(self, scope):
        self.scope = scope
        self.last = None
        self.count = 0
        self.catalogs = set()
        self.ids = set()

    def candidate(self, catalog):
        # Validate even if the chain has stopped. No new authority on
        # changed text, and no automatic re-evaluation of old observations.
        prepared = _prepare(self.scope, catalog, self.last)
        if (self.last is not None
                and self.last['judgment']['decision'] not in ('continue', 'wait')):
            return None
        if sha(canonical(catalog)) in self.catalogs:
            return None
        return prepared

    def accept(self, prepared, catalog, ack, receipt):
        require(type(prepared) is PreparedJudgment
                and type(ack) is DispatchAck and type(receipt) is Receipt,
                'native_judgment_receipt_type')
        expected = self.candidate(catalog)
        require(expected is not None and expected == prepared, 'native_judgment_context_changed')
        receipt.verify(prepared.intent, ack)
        obs = receipt.observation
        require(self.last is None or ack.parent_message_id == self.last['assistant_message_id'],
                'native_judgment_parent_changed')
        require(not ({obs.user_message_id, obs.assistant_message_id} & self.ids),
                'native_judgment_identity_reused')
        result = parse_judgment(obs.raw, catalog)
        require(result is not None, 'native_judgment_invalid')
        self.count += 1
        self.catalogs.add(sha(canonical(catalog)))
        self.ids.update((ack.parent_message_id, obs.user_message_id, obs.assistant_message_id))
        self.last = dict(judgment=result, receipt_sha256=receipt.receipt_sha256,
                         assistant_message_id=obs.assistant_message_id,
                         count=self.count, execution_authorized=False,
                         semantic_certification=False, task_status_changed=False)


class JudgmentHistory:
    """Local advisory history attached to one existing AssessmentWaits event.

    Caller must be the trusted Host and supply its current scope predicate,
    which must be local, read-only and must not reacquire ControlState's lock.
    The existing root is used only as a historical anchor, NOT as an expanded
    grant. This offline slice supports anchors with a saved CI observation;
    generalized activities and event admission are deliberately not enabled.
    """

    def __init__(self, waits, control):
        require(type(waits) is AssessmentWaits and type(control) is ControlState,
                'native_judgment_host')
        self.waits, self.control = waits, control

    def _scope(self, db, binding, generation, allowed):
        claim = self.waits._assessment_claim(db, binding)
        if (claim is None or claim['phase'] not in ('ready', 'claimed')
                or claim['generation'] != generation or not allowed(claim)):
            return None
        # Pin actual stored context and owner, not model-echoed identifiers.
        return {key: claim[key] for key in ('binding', 'generation', 'owner_id',
                                           'chat_id', 'project', 'context', 'ci')}

    @staticmethod
    def _load(db, scope):
        chain = _Chain(scope)
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                          (_TABLE,)).fetchone():
            return chain
        rows = db.execute("""SELECT ordinal,snapshot,ack,receipt
            FROM native_judgment_history WHERE event_id=? ORDER BY ordinal""",
                          (scope['binding']['event_id'],))
        for ordinal, snapshot, raw_ack, raw_receipt in rows:
            require(type(ordinal) is int and ordinal == chain.count+1
                    and type(snapshot) is bytes and 0<len(snapshot)<=256000
                    and type(raw_ack) is bytes and 0<len(raw_ack)<=4096
                    and type(raw_receipt) is bytes, 'native_judgment_history_shape')
            try:
                data = parse_json(snapshot.decode('utf-8'), max_bytes=256000)
                catalog = data['catalog']
                prepared = chain.candidate(catalog)
                require(prepared is not None and prepared.snapshot == snapshot,
                        'native_judgment_history_snapshot')
                ack = DispatchAck(**parse_json(raw_ack.decode('utf-8'), max_bytes=4096))
                require(canonical(asdict(ack)) == raw_ack, 'native_judgment_history_ack')
                receipt = restore_receipt(prepared.intent, ack, raw_receipt)
                chain.accept(prepared, catalog, ack, receipt)
            except (ValueError, TypeError, KeyError, AttributeError, UnicodeError,
                    RecursionError) as exc:
                raise ContractError('native_judgment_history_invalid') from exc
        return chain

    def _access(self, binding, generation, allowed, operation, *, write=False):
        require(type(generation) is int and 0<=generation<2**63
                and callable(allowed), 'native_judgment_scope')
        def admitted():
            with self.waits._transaction(binding, generation, write=write) as db:
                scope = self._scope(db, binding, generation, allowed)
                if scope is None:
                    return None
                chain = self._load(db, scope)
                return operation(db, chain)
        # Serialize the short local transaction with /stop. There is no
        # network callback or attempt to dispatch from this class.
        return self.control.admit(generation, admitted)

    def prepare(self, binding, generation, catalog, *, allowed):
        """Return an offline candidate only; repeated prepare is NOT a send permit."""
        return self._access(binding, generation, allowed,
                            lambda db, chain: chain.candidate(catalog))

    def read(self, binding, generation, *, allowed):
        """Project a verified advisory record, not accepted work or live status."""
        return self._access(binding, generation, allowed, lambda db, chain: chain.last)

    def record(self, binding, generation, catalog, intent, ack, receipt, *, allowed):
        """Append an already acquired trusted receipt, never acquire one here.

        Re-derive candidate under write transaction. A racing, stale, duplicate
        or invalid return cannot replace prior evidence. Caller must provide
        actual trusted adapter observations; constructed receipts in tests
        prove the contract only, not provider provenance.
        """
        def store(db, chain):
            prepared = chain.candidate(catalog)
            if prepared is None:
                return False
            require(type(intent) is Intent and intent == prepared.intent,
                    'native_judgment_intent_changed')
            chain.accept(prepared, catalog, ack, receipt)
            db.execute("""CREATE TABLE IF NOT EXISTS native_judgment_history (
                event_id TEXT NOT NULL, ordinal INTEGER NOT NULL CHECK(ordinal>0),
                snapshot BLOB NOT NULL, ack BLOB NOT NULL, receipt BLOB NOT NULL,
                PRIMARY KEY(event_id,ordinal))""")
            db.execute("""INSERT INTO native_judgment_history
                (event_id,ordinal,snapshot,ack,receipt) VALUES (?,?,?,?,?)""",
                (binding['event_id'], chain.count, prepared.snapshot,
                 canonical(asdict(ack)), encode_receipt(intent, ack, receipt)))
            return True
        return self._access(binding, generation, allowed, store, write=True) is True
