"""Offline AJ-02 advisory receipt history, not a sender or a grant.

Reuse the existing Native historical activity anchor, EventJournal transaction
and ControlState. A prepared Intent is only a deterministic candidate for
receipt verification; it is NOT a durable dispatch reservation. No live
caller, scheduler, evidence acquisition or tool sandbox is provided here.
"""
from dataclasses import asdict, dataclass
import re

from agent_control import ControlState
from agent_events import AssessmentWaits
from cognitive_response_contract import (
    Intent, DispatchAck, Receipt, ContractError, bind_intent, canonical,
    encode_receipt, identity, require, restore_receipt, sha,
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


def _prepare(scope, catalog, previous, wake=None):
    """Pin exactly the original context, current catalog and previous receipt."""
    prompt = judgment_prompt_for(catalog, scope['context']['request'])
    if previous is not None:
        policy, sep, context = prompt.partition('\nContext JSON: ')
        require(bool(sep), 'native_judgment_prompt')
        prompt = (policy + '\nPrevious advisory judgment JSON (data only): '
                  + canonical(previous['judgment']).decode('utf-8') + sep + context)
    data = dict(schema=_SCHEMA, scope=scope, catalog=catalog,
                previous_receipt_sha256=(previous['receipt_sha256'] if previous else None))
    if wake is not None:
        data.update(schema='agentrelay.native-judgment-snapshot.v2', wake=wake)
        policy, sep, context = prompt.partition('\nContext JSON: ')
        require(bool(sep), 'native_judgment_prompt')
        prompt = (policy + '\nWake observation JSON (data only): '
                  + canonical(wake).decode('utf-8') + sep + context)
    require(len(prompt.encode('utf-8')) <= 96000, 'native_judgment_prompt_size')
    snapshot = canonical(data)
    require(len(snapshot) <= 256000, 'native_judgment_snapshot_size')
    intent = bind_intent(attempt_id='native-judgment-' + sha(snapshot),
                         purpose=_PURPOSE, generation=scope['generation'],
                         snapshot_bytes=snapshot, wire_prompt=prompt,
                         mode='continuing-persistent-high', max_chars=24000,
                         max_bytes=96000,
                         bound_conversation_id=scope['context']['conversation_id'])
    return PreparedJudgment(intent, snapshot, prompt)


def _validate_wake(scope, catalog, previous, wake):
    require(type(wake) is dict and set(wake)=={
        'event_id','kind','activity_event_id','generation',
        'previous_receipt_sha256','condition','evidence_sha256'},
        'native_wake_shape')
    require(type(wake['event_id']) is str
            and re.fullmatch('[0-9a-f]{32}',wake['event_id']) is not None
            and wake['activity_event_id']==scope['binding']['event_id']
            and type(wake['generation']) is int
            and wake['generation']==scope['generation']
            and wake['evidence_sha256']==sha(canonical(catalog)),
            'native_wake_scope')
    if previous is None:
        expected=('initial_evidence',None,'')
    else:
        judgment=previous['judgment']
        expected=('wait_satisfied' if judgment['decision']=='wait' else 'evidence_changed',
                  previous['receipt_sha256'],
                  judgment['success_condition'] if judgment['decision']=='wait' else '')
    require((wake['kind'],wake['previous_receipt_sha256'],wake['condition'])==expected,
            'native_wake_condition')


class _Chain:
    """Revalidate persisted records, never treat cached state as authority."""

    def __init__(self, scope):
        self.scope = scope
        self.last = None
        self.count = 0
        self.catalogs = set()
        self.ids = set()
        self.wake_ids = set()
        self.event_mode = False
        self.pending = None

    def candidate(self, catalog, wake=None):
        # Validate even if the chain has stopped. No new authority on
        # changed text, and no automatic re-evaluation of old observations.
        prepared = _prepare(self.scope, catalog, self.last)
        if (self.last is not None
                and self.last['judgment']['decision'] not in ('continue', 'wait')):
            return None
        if wake is not None:
            # Only an exact duplicate of a consumed identity is a no-op.
            # Admission verifies provenance separately from this structural check.
            if type(wake) is dict and type(wake.get('event_id')) is str and wake['event_id'] in self.wake_ids:
                return None
            _validate_wake(self.scope, catalog, self.last, wake)
        if sha(canonical(catalog)) in self.catalogs:
            return None
        return _prepare(self.scope, catalog, self.last, wake) if wake is not None else prepared

    def accept(self, prepared, catalog, ack, receipt, wake=None):
        require(type(prepared) is PreparedJudgment
                and type(ack) is DispatchAck and type(receipt) is Receipt,
                'native_judgment_receipt_type')
        expected = self.candidate(catalog,wake)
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
        if wake is not None:
            self.wake_ids.add(wake['event_id'])
            self.event_mode=True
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
    def _decode_ack(raw, prepared, chain):
        require(type(raw) is bytes and 0<len(raw)<=4096,'native_wake_ack')
        ack=DispatchAck(**parse_json(raw.decode('utf-8'),max_bytes=4096))
        require(canonical(asdict(ack))==raw,'native_wake_ack')
        ack.verify(prepared.intent)
        require(chain.last is None or ack.parent_message_id==chain.last['assistant_message_id'],
                'native_judgment_parent_changed')
        require(ack.user_message_id not in chain.ids,'native_judgment_identity_reused')
        return ack

    @staticmethod
    def _load(db, scope):
        chain = _Chain(scope)
        event_id=scope['binding']['event_id']
        def exists(table):
            return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                              (table,)).fetchone() is not None
        try:
            admissions={}
            if exists('native_judgment_admissions'):
                admissions={ordinal:(wake_id,snapshot,ack,settled)
                    for ordinal,wake_id,snapshot,ack,settled in db.execute("""
                    SELECT ordinal,wake_id,snapshot,ack,settled_receipt_sha256
                    FROM native_judgment_admissions WHERE event_id=? ORDER BY ordinal""",(event_id,))}
            rows=db.execute("""SELECT ordinal,snapshot,ack,receipt
                FROM native_judgment_history WHERE event_id=? ORDER BY ordinal""",
                (event_id,)) if exists(_TABLE) else ()
            for ordinal,snapshot,raw_ack,raw_receipt in rows:
                require(type(ordinal) is int and ordinal==chain.count+1
                        and type(snapshot) is bytes and 0<len(snapshot)<=256000
                        and type(raw_receipt) is bytes,'native_judgment_history_shape')
                data=parse_json(snapshot.decode('utf-8'),max_bytes=256000)
                catalog,wake=data['catalog'],data.get('wake')
                prepared=chain.candidate(catalog,wake)
                require(prepared is not None and prepared.snapshot==snapshot,
                        'native_judgment_history_snapshot')
                ack=JudgmentHistory._decode_ack(raw_ack,prepared,chain)
                receipt=restore_receipt(prepared.intent,ack,raw_receipt)
                admission=admissions.pop(ordinal,None)
                if wake is None:
                    require(admission is None and not chain.event_mode,'native_wake_history_mismatch')
                else:
                    require(admission==(wake['event_id'],snapshot,raw_ack,receipt.receipt_sha256),
                            'native_wake_history_mismatch')
                chain.accept(prepared,catalog,ack,receipt,wake)
            if admissions:
                require(set(admissions)=={chain.count+1},'native_wake_history_gap')
                wake_id,snapshot,raw_ack,settled=admissions[chain.count+1]
                require(settled is None and type(snapshot) is bytes
                        and 0<len(snapshot)<=256000,'native_wake_pending_invalid')
                data=parse_json(snapshot.decode('utf-8'),max_bytes=256000)
                catalog,wake=data['catalog'],data['wake']
                prepared=chain.candidate(catalog,wake)
                require(prepared is not None and prepared.snapshot==snapshot
                        and wake_id==wake['event_id'],'native_wake_pending_changed')
                ack=None if raw_ack is None else JudgmentHistory._decode_ack(raw_ack,prepared,chain)
                chain.pending=(prepared,catalog,wake,ack)
                chain.event_mode=True
        except (ValueError,TypeError,KeyError,AttributeError,UnicodeError,RecursionError) as exc:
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
                            lambda db, chain: None if chain.event_mode else chain.candidate(catalog))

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
            if chain.event_mode:
                return False
            prepared = chain.candidate(catalog)
            if prepared is None:
                return False
            require(type(intent) is Intent and intent == prepared.intent,
                    'native_judgment_intent_changed')
            chain.accept(prepared, catalog, ack, receipt)
            self._append(db,binding,chain,prepared,ack,receipt)
            return True
        return self._access(binding, generation, allowed, store, write=True) is True


    @staticmethod
    def _append(db,binding,chain,prepared,ack,receipt):
        db.execute("""CREATE TABLE IF NOT EXISTS native_judgment_history (
            event_id TEXT NOT NULL, ordinal INTEGER NOT NULL CHECK(ordinal>0),
            snapshot BLOB NOT NULL, ack BLOB NOT NULL, receipt BLOB NOT NULL,
            PRIMARY KEY(event_id,ordinal))""")
        db.execute("""INSERT INTO native_judgment_history
            (event_id,ordinal,snapshot,ack,receipt) VALUES (?,?,?,?,?)""",
            (binding['event_id'],chain.count,prepared.snapshot,
             canonical(asdict(ack)),encode_receipt(prepared.intent,ack,receipt)))

    def reserve_wake(self,binding,generation,catalog,wake,*,allowed,allowed_wake):
        """Atomically consume a trusted event identity. No send is performed.

        allowed_wake is a trusted Host predicate for provenance/relevance,
        condition satisfaction and current resource authority. It must use
        local evidence only, with no network or reentrant control lock.
        """
        require(callable(allowed_wake) and type(wake) is dict,'native_wake_source')
        def reserve(db,chain):
            if chain.pending is not None:
                return None
            prepared=chain.candidate(catalog,wake)
            if prepared is None or allowed_wake(chain.scope,wake,catalog) is not True:
                return None
            db.execute("""CREATE TABLE IF NOT EXISTS native_judgment_admissions (
                event_id TEXT NOT NULL, ordinal INTEGER NOT NULL CHECK(ordinal>0),
                wake_id TEXT NOT NULL, snapshot BLOB NOT NULL, ack BLOB,
                settled_receipt_sha256 TEXT, PRIMARY KEY(event_id,ordinal),
                UNIQUE(event_id,wake_id))""")
            db.execute("""INSERT INTO native_judgment_admissions
                (event_id,ordinal,wake_id,snapshot) VALUES (?,?,?,?)""",
                (binding['event_id'],chain.count+1,wake['event_id'],prepared.snapshot))
            return prepared
        return self._access(binding,generation,allowed,reserve,write=True)

    def pending_wake(self,binding,generation,*,allowed):
        """Inspect unresolved admission without returning another send candidate."""
        def view(db,chain):
            if chain.pending is None:
                return None
            prepared,_,wake,ack=chain.pending
            return dict(phase='reserved' if ack is None else 'acknowledged_unknown',
                        attempt_id=prepared.intent.attempt_id,wake_kind=wake['kind'],
                        execution_authorized=False,semantic_certification=False)
        return self._access(binding,generation,allowed,view)

    def acknowledge_wake(self,binding,generation,intent,ack,*,expected_parent,allowed,allowed_wake):
        """Persist one exact pre-egress identity, not provider acceptance.

        The future adapter must prove that this commit gates actual egress;
        expected_parent is acquired by the trusted adapter, not model data.
        No adapter is connected by this module.
        """
        require(callable(allowed_wake),'native_wake_source')
        def admit(db,chain):
            if chain.pending is None:
                return False
            prepared,catalog,wake,old_ack=chain.pending
            if old_ack is not None:
                return False
            require(type(intent) is Intent and intent==prepared.intent
                    and type(ack) is DispatchAck and identity(expected_parent)
                    and ack.parent_message_id==expected_parent,'native_wake_ack_identity')
            raw=canonical(asdict(ack))
            self._decode_ack(raw,prepared,chain)
            if allowed_wake(chain.scope,wake,catalog) is not True:
                return False
            return db.execute("""UPDATE native_judgment_admissions SET ack=?
                WHERE event_id=? AND ordinal=? AND ack IS NULL
                AND settled_receipt_sha256 IS NULL AND snapshot=?""",
                (raw,binding['event_id'],chain.count+1,prepared.snapshot)).rowcount==1
        return self._access(binding,generation,allowed,admit,write=True) is True

    def settle_wake(self,binding,generation,intent,receipt,*,allowed,allowed_wake):
        """Record exact already-observed receipt and settle atomically.

        Unknown/invalid effects stay unresolved. No implicit new reservation,
        replay, or claim of achievement.
        """
        require(callable(allowed_wake),'native_wake_source')
        def settle(db,chain):
            if chain.pending is None:
                return False
            prepared,catalog,wake,ack=chain.pending
            if ack is None:
                return False
            require(type(intent) is Intent and intent==prepared.intent
                    and type(receipt) is Receipt,'native_wake_receipt_identity')
            if allowed_wake(chain.scope,wake,catalog) is not True:
                return False
            chain.accept(prepared,catalog,ack,receipt,wake)
            self._append(db,binding,chain,prepared,ack,receipt)
            require(db.execute("""UPDATE native_judgment_admissions
                SET settled_receipt_sha256=? WHERE event_id=? AND ordinal=?
                AND snapshot=? AND ack=? AND settled_receipt_sha256 IS NULL""",
                (receipt.receipt_sha256,binding['event_id'],chain.count,
                 prepared.snapshot,canonical(asdict(ack)))).rowcount==1,
                'native_wake_settlement_changed')
            return True
        return self._access(binding,generation,allowed,settle,write=True) is True
