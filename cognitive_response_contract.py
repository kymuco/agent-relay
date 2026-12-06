"""Pure cognitive response contract. Host owns reservations, durability and effects."""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import re

from cwa_response import parse_json

SCHEMA = 'agentrelay.cognitive-turn.v1'
MODES = {
    'temporary-instant': ('gpt-6-2', None, None, 'stream-only'),
    'temporary-high': ('gpt-6-2-thinking', 'high', 'extended', 'stream-only'),
    'fresh-persistent-high': ('gpt-6-2-thinking', 'high', 'extended', 'canonical-final'),
    'continuing-persistent-high': ('gpt-6-2-thinking', 'high', 'extended', 'canonical-final'),
}
MAX_BYTES = 96000


class ContractError(ValueError):
    pass


def require(ok, code):
    if not ok:
        raise ContractError(code)


def sha(data):
    require(type(data) is bytes, 'cognitive_bytes_required')
    return sha256(data).hexdigest()


def text_bytes(value):
    require(type(value) is str, 'cognitive_text_required')
    try:
        return value.encode('utf-8')
    except UnicodeError as exc:
        raise ContractError('cognitive_utf8') from exc


def canonical(value):
    return text_bytes(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                 ensure_ascii=False, allow_nan=False))


def identity(value):
    return (type(value) is str and 1 <= len(value) <= 200 and value.strip() == value
            and not any(ord(c) < 32 or 127 <= ord(c) <= 159 or 0xD800 <= ord(c) <= 0xDFFF for c in value))


def digest(value):
    return type(value) is str and re.fullmatch('[0-9a-f]{64}', value) is not None


def purpose_valid(value):
    return type(value) is str and re.fullmatch(r'[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*){1,5}', value) is not None and len(value) <= 120


@dataclass(frozen=True)
class Intent:
    attempt_id: str
    purpose: str
    generation: int
    snapshot_sha256: str
    prompt_sha256: str
    mode: str
    max_chars: int
    max_bytes: int
    bound_conversation_id: str | None = None

    def payload(self):
        # Preserve the exact prior fresh/temporary intent serialization.
        data = asdict(self)
        if self.bound_conversation_id is None:
            del data['bound_conversation_id']
        return data

    def validate(self):
        require(identity(self.attempt_id) and purpose_valid(self.purpose), 'cognitive_intent_identity')
        require(type(self.generation) is int and self.generation >= 0, 'cognitive_generation')
        require(digest(self.snapshot_sha256) and digest(self.prompt_sha256), 'cognitive_intent_digest')
        require(type(self.mode) is str and self.mode in MODES, 'cognitive_mode')
        require(identity(self.bound_conversation_id) if self.mode == 'continuing-persistent-high'
                else self.bound_conversation_id is None, 'cognitive_conversation_binding')
        # Only the protected developer's existing bounded edit envelope can
        # exceed the ordinary cognition cap. No other lane gets a larger limit.
        large = self.purpose == 'gateway.developer' and self.mode == 'temporary-high'
        char_limit, byte_limit = (262144, 262144) if large else (24000, MAX_BYTES)
        require(type(self.max_chars) is int and 1 <= self.max_chars <= char_limit
                and type(self.max_bytes) is int and 1 <= self.max_bytes <= min(byte_limit, self.max_chars * 4),
                'cognitive_limits')
        return self

    @property
    def sha256(self):
        self.validate()
        return sha(canonical(dict(schema=SCHEMA, kind='intent', **self.payload())))

    def verify_binding(self, *, attempt_id, purpose, generation, snapshot_bytes, wire_prompt):
        self.validate()
        require(type(generation) is int and (attempt_id, purpose, generation) ==
                (self.attempt_id, self.purpose, self.generation), 'cognitive_intent_binding')
        require(self.snapshot_sha256 == sha(snapshot_bytes) and self.prompt_sha256 == sha(text_bytes(wire_prompt)),
                'cognitive_intent_binding')
        return self


def bind_intent(*, attempt_id, purpose, generation, snapshot_bytes, wire_prompt, mode, max_chars, max_bytes, bound_conversation_id=None):
    require(type(snapshot_bytes) is bytes and bool(snapshot_bytes), 'cognitive_snapshot_empty')
    require(type(wire_prompt) is str and bool(wire_prompt.strip()), 'cognitive_prompt_empty')
    return Intent(attempt_id, purpose, generation, sha(snapshot_bytes), sha(text_bytes(wire_prompt)),
                  mode, max_chars, max_bytes, bound_conversation_id).validate()


@dataclass(frozen=True)
class DispatchAck:
    intent_sha256: str
    parent_message_id: str
    user_message_id: str
    temporary: bool

    def verify(self, intent):
        require(type(intent) is Intent and self.intent_sha256 == intent.sha256, 'cognitive_ack_binding')
        require(type(self.temporary) is bool and self.temporary == (intent.mode in ('temporary-instant', 'temporary-high')),
                'cognitive_ack_mode')
        require(identity(self.parent_message_id) and identity(self.user_message_id)
                and self.parent_message_id != self.user_message_id
                and intent.bound_conversation_id not in (self.parent_message_id, self.user_message_id),
                'cognitive_ack_identity')
        return self

    @property
    def sha256(self):
        return sha(canonical(dict(schema=SCHEMA, kind='dispatch-ack', **asdict(self))))


def bind_dispatch(intent, prepared, *, forbidden_ids=()):
    require(type(intent) is Intent, 'cognitive_intent_type')
    require(type(prepared) is dict and set(prepared) == {'conversation_id', 'parent_message_id', 'user_message_id', 'temporary'},
            'cognitive_ack_shape')
    intent.validate()
    require(prepared['conversation_id'] == intent.bound_conversation_id, 'cognitive_ack_conversation')
    ack = DispatchAck(intent.sha256, prepared['parent_message_id'], prepared['user_message_id'], prepared['temporary']).verify(intent)
    require(ack.parent_message_id not in forbidden_ids and ack.user_message_id not in forbidden_ids,
            'cognitive_ack_forbidden_identity')
    return ack


@dataclass(frozen=True)
class Observation:
    """Construct only from trusted adapter evidence, never model JSON."""
    conversation_id: str
    user_message_id: str
    assistant_message_id: str
    raw: str
    requested_model: str
    sent_model: str
    observed_model: str
    sent_effort: str | None
    observed_effort: str | None
    temporary: bool
    continuation: bool
    finish_reason: str
    evidence: str


def _check_observation(intent, ack, observed, forbidden_ids):
    require(type(observed) is Observation, 'cognitive_observation_type')
    model, _, effort, evidence = MODES[intent.mode]
    require((observed.requested_model, observed.sent_model, observed.observed_model) == (model, model, model)
            and (observed.sent_effort, observed.observed_effort) == (effort, effort), 'cognitive_model_route')
    require(observed.temporary is ack.temporary
            and observed.continuation is (intent.mode == 'continuing-persistent-high'), 'cognitive_response_mode')
    require(intent.bound_conversation_id is None or observed.conversation_id == intent.bound_conversation_id,
            'cognitive_response_conversation')
    require(observed.evidence == evidence and observed.finish_reason == 'stop', 'cognitive_response_evidence')
    ids = (observed.conversation_id, observed.user_message_id, observed.assistant_message_id)
    require(all(identity(x) for x in ids) and len(set(ids)) == 3 and observed.user_message_id == ack.user_message_id
            and ack.parent_message_id not in ids and not any(x in forbidden_ids for x in (*ids, ack.parent_message_id)), 'cognitive_response_identity')
    require(type(observed.raw) is str and 0 < len(observed.raw) <= intent.max_chars and bool(observed.raw.strip()),
            'cognitive_response_size')
    data = text_bytes(observed.raw)
    require(len(data) <= intent.max_bytes, 'cognitive_response_size')
    return data


@dataclass(frozen=True)
class Receipt:
    intent_sha256: str
    ack_sha256: str
    observation: Observation
    raw_sha256: str
    receipt_sha256: str

    def verify(self, intent, ack, *, forbidden_ids=()):
        require(type(intent) is Intent and type(ack) is DispatchAck, 'cognitive_receipt_binding')
        ack.verify(intent)
        require(self.intent_sha256 == intent.sha256 and self.ack_sha256 == ack.sha256, 'cognitive_receipt_binding')
        raw = _check_observation(intent, ack, self.observation, forbidden_ids)
        require(self.raw_sha256 == sha(raw), 'cognitive_raw_changed')
        require(self.receipt_sha256 == _receipt_digest(self.intent_sha256, self.ack_sha256, self.observation, self.raw_sha256),
                'cognitive_receipt_changed')
        return self


def _receipt_digest(intent_sha, ack_sha, observed, raw_sha):
    return sha(canonical(dict(schema=SCHEMA, kind='receipt', intent_sha256=intent_sha,
                             ack_sha256=ack_sha, observation=asdict(observed), raw_sha256=raw_sha)))


def capture_receipt(intent, ack, observed, *, forbidden_ids=()):
    require(type(intent) is Intent and type(ack) is DispatchAck, 'cognitive_receipt_binding')
    ack.verify(intent)
    raw_sha = sha(_check_observation(intent, ack, observed, forbidden_ids))
    return Receipt(intent.sha256, ack.sha256, observed, raw_sha,
                   _receipt_digest(intent.sha256, ack.sha256, observed, raw_sha))


def decode_receipt(intent, ack, receipt, *, forbidden_ids=()):
    require(type(receipt) is Receipt, 'cognitive_receipt_type')
    receipt.verify(intent, ack, forbidden_ids=forbidden_ids)
    return parse_json(receipt.observation.raw, max_bytes=intent.max_bytes)


def encode_receipt(intent, ack, receipt, *, forbidden_ids=()):
    receipt.verify(intent, ack, forbidden_ids=forbidden_ids)
    return canonical(dict(schema=SCHEMA, kind='stored-receipt', **asdict(receipt)))


def restore_receipt(intent, ack, stored, *, forbidden_ids=()):
    limit = 2000000 if intent.purpose == 'gateway.developer' and intent.mode == 'temporary-high' else 600000
    require(type(stored) is bytes and 0 < len(stored) <= limit, 'cognitive_storage_size')
    try:
        d = parse_json(stored.decode('utf-8'), max_bytes=limit)
        require(canonical(d) == stored, 'cognitive_storage_noncanonical')
        require(set(d) == {'schema', 'kind', 'intent_sha256', 'ack_sha256', 'observation', 'raw_sha256', 'receipt_sha256'}
                and d['schema'] == SCHEMA and d['kind'] == 'stored-receipt'
                and type(d['observation']) is dict, 'cognitive_storage_shape')
        observation = Observation(**d['observation'])
        receipt = Receipt(d['intent_sha256'], d['ack_sha256'], observation, d['raw_sha256'], d['receipt_sha256'])
    except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
        raise ContractError('cognitive_storage_invalid') from exc
    return receipt.verify(intent, ack, forbidden_ids=forbidden_ids)
