"""Native temporary decision receipts, bound to the existing dynamic turn.

No sender, scheduler, external effect or second task lifecycle. The AgentRelay
ledger and ControlState remain authoritative. Stream receipts are deliberately
not called canonical readback. A local pre-dispatch ACK is not provider acceptance.
Local storage is trusted;
hashes detect inconsistency, not hostile rewriting of the entire database.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
import re

from cwa_response import parse_json, ResponseError

MAX_RAW_BYTES = 64000  # Preserve existing 16000-char cap, including UTF-8.
MAX_RAW_CHARS = 16000
PROMPT_SUFFIX = "\nReturn the JSON object itself, without presentation markup."


class ReceiptError(ValueError):
    pass


def require(condition, code):
    if not condition:
        raise ReceiptError(code)


def sha(value):
    return sha256(value if isinstance(value, bytes) else value.encode('utf-8')).hexdigest()


def identity(value):
    return (type(value) is str and 0 < len(value) <= 200
            and value.strip() == value and all(ord(c) >= 32 for c in value))


def digest(value):
    return type(value) is str and re.fullmatch('[0-9a-f]{64}', value) is not None


def render_prompt(prompt):
    return prompt + PROMPT_SUFFIX


@dataclass(frozen=True)
class StreamDecision:
    # Constructed only by the trusted native CWA adapter after raw SSE checks.
    text: str
    request: object
    conversation: object
    submitted_user_message_id: str
    prompt_sha256: str
    raw_sha256: str

    @classmethod
    def from_admitted_stream(cls, result, prompt):
        cid = result.conversation.conversation_id
        uid = getattr(result, 'submitted_user_message_id', None)
        aid = result.conversation.message_id
        raw = result.text
        require(all(identity(x) for x in (cid, uid, aid)) and uid != aid,
                'cwa_stream_identity')
        require(type(raw) is str and 0 < len(raw) <= MAX_RAW_CHARS,
                'cwa_stream_size')
        try:
            require(len(raw.encode('utf-8')) <= MAX_RAW_BYTES, 'cwa_stream_size')
            return cls(raw, result.request, result.conversation, uid,
                       sha(render_prompt(prompt)), sha(raw))
        except UnicodeError as exc:
            raise ReceiptError('cwa_stream_utf8') from exc


@dataclass(frozen=True)
class Receipt:
    turn_id: str
    snapshot_sha256: str
    prompt_sha256: str
    conversation_id: str
    user_message_id: str
    assistant_message_id: str
    raw_sha256: str
    raw: str
    format_reason: str | None

    def verify(self, *, turn_id, snapshot_bytes, prompt=None):
        require(self.turn_id == turn_id and self.snapshot_sha256 == sha(snapshot_bytes),
                'cwa_receipt_snapshot')
        require(digest(self.prompt_sha256) and digest(self.raw_sha256), 'cwa_receipt_digest')
        require(all(identity(x) for x in (self.conversation_id, self.user_message_id,
                    self.assistant_message_id)) and self.user_message_id != self.assistant_message_id,
                'cwa_receipt_identity')
        require(type(self.raw) is str and 0 < len(self.raw) <= MAX_RAW_CHARS,
                'cwa_receipt_size')
        try:
            require(len(self.raw.encode('utf-8')) <= MAX_RAW_BYTES and sha(self.raw) == self.raw_sha256,
                    'cwa_receipt_changed')
            if prompt is not None:
                require(self.prompt_sha256 == sha(render_prompt(prompt)), 'cwa_receipt_prompt')
        except UnicodeError as exc:
            raise ReceiptError('cwa_receipt_utf8') from exc
        require(self.format_reason in (None, 'SYNTAX_JSON', 'INCOMPLETE_DECISION'),
                'cwa_receipt_format_reason')
        return self

    def decode(self):
        return parse_json(self.raw, max_bytes=MAX_RAW_BYTES)


def syntax_only(error):
    """Classify the pinned DW8.9 decoder's exception chain, not new parsing.

    The original `strict` wraps ValueError/overflow/recursion as INVALID_JSON;
    only a real JSONDecodeError in its retained context is repair-eligible.
    Unknown or changed exception chains fail closed. No identity/schema errors.
    """
    if type(error) is not ResponseError or str(error) != 'INVALID_JSON':
        return False
    cause = error.__cause__
    return cause is not None and isinstance(cause.__context__, json.JSONDecodeError)


def install(db):
    db.execute('''CREATE TABLE IF NOT EXISTS dynamic_cwa_responses(
        turn_id TEXT PRIMARY KEY,
        snapshot_sha256 TEXT NOT NULL,
        prompt_sha256 TEXT,
        conversation_id TEXT UNIQUE,
        user_message_id TEXT,
        assistant_message_id TEXT,
        raw_sha256 TEXT,
        raw BLOB,
        format_reason TEXT,
        FOREIGN KEY(turn_id) REFERENCES dynamic_turns(id))''')
    # Existing receipts retain their original stream-only evidence class.
    # A new reservation explicitly requires pre-dispatch ACK; never backfill it.
    columns = {row[1] for row in db.execute('PRAGMA table_info(dynamic_cwa_responses)')}
    for name, declaration in (
        ('dispatch_required', 'INTEGER NOT NULL DEFAULT 0 CHECK(dispatch_required IN (0,1))'),
        ('dispatch_parent_message_id', 'TEXT'),
        ('dispatch_sha256', 'TEXT'),
    ):
        if name not in columns:
            db.execute('ALTER TABLE dynamic_cwa_responses ADD COLUMN ' + name + ' ' + declaration)



def has_intent(db, turn_id):
    return db.execute('SELECT 1 FROM dynamic_cwa_responses WHERE turn_id=?', (turn_id,)).fetchone() is not None


def reserve(db, turn_id, snapshot_bytes):
    """Inside the existing turn claim transaction, before external send."""
    db.execute('INSERT INTO dynamic_cwa_responses(turn_id,snapshot_sha256,dispatch_required) VALUES (?,?,1)',
               (turn_id, sha(snapshot_bytes)))


def _claim_row(db, claim, encode, state='claimed'):
    raw = encode(claim['snapshot'])
    row = db.execute('SELECT objective_id,trigger,snapshot,state FROM dynamic_turns WHERE id=?',
                     (claim['id'],)).fetchone()
    require(row == (claim['objective_id'], claim['trigger'], raw, state), 'cwa_claim_changed')
    return raw


def _read(db, turn_id):
    row = db.execute('''SELECT turn_id,snapshot_sha256,prompt_sha256,conversation_id,
        user_message_id,assistant_message_id,raw_sha256,raw,format_reason
        FROM dynamic_cwa_responses WHERE turn_id=?''', (turn_id,)).fetchone()
    require(row is not None and isinstance(row[7], bytes), 'cwa_receipt_absent')
    try:
        receipt = Receipt(*row[:7], row[7].decode('utf-8'), row[8])
        _verify_dispatch(db, turn_id, receipt=receipt, allow_legacy=True)
        return receipt
    except UnicodeError as exc:
        raise ReceiptError('cwa_receipt_utf8') from exc


def _dispatch_digest(turn_id, snapshot_sha, prompt_sha, parent, user):
    data = dict(schema='cwa.native_temporary_dispatch.v1', turn_id=turn_id,
                snapshot_sha256=snapshot_sha, prompt_sha256=prompt_sha,
                conversation_id=None, parent_message_id=parent,
                user_message_id=user, temporary=True)
    return sha(json.dumps(data, sort_keys=True, separators=(',', ':'),
                          ensure_ascii=False, allow_nan=False))


def _verify_dispatch(db, turn_id, *, receipt=None, allow_legacy=False):
    row = db.execute('''SELECT dispatch_required,dispatch_parent_message_id,dispatch_sha256,
        snapshot_sha256,prompt_sha256,user_message_id FROM dynamic_cwa_responses
        WHERE turn_id=?''', (turn_id,)).fetchone()
    require(row is not None, 'cwa_dispatch_absent')
    required, parent, ack_sha, snapshot_sha, prompt_sha, user = row
    if required == 0:
        require(allow_legacy and parent is None and ack_sha is None,
                'cwa_dispatch_required')
        return None
    require(required == 1 and identity(parent) and identity(user) and parent != user
            and digest(snapshot_sha) and digest(prompt_sha) and digest(ack_sha),
            'cwa_dispatch_absent')
    require(ack_sha == _dispatch_digest(turn_id, snapshot_sha, prompt_sha, parent, user),
            'cwa_dispatch_changed')
    if receipt is not None:
        require((receipt.snapshot_sha256, receipt.prompt_sha256, receipt.user_message_id) ==
                (snapshot_sha, prompt_sha, user) and receipt.assistant_message_id != parent,
                'cwa_dispatch_response_mismatch')
    return user


def acknowledge_dispatch(neg, claim, prompt, prepared, *, generation, owners, encode,
                         forbidden_ids=()):
    """Commit exact fresh temporary identity BEFORE allowing the generation POST.

    Caller serializes this short transaction with ControlState.admit. It must
    return None to CWA only after this function commits. No network here.
    """
    require(type(prepared) is dict and set(prepared) == {
        'conversation_id', 'parent_message_id', 'user_message_id', 'temporary'},
        'cwa_dispatch_shape')
    parent, user = prepared['parent_message_id'], prepared['user_message_id']
    require(prepared['conversation_id'] is None and prepared['temporary'] is True
            and identity(parent) and identity(user) and parent != user,
            'cwa_dispatch_not_fresh_temporary')
    require(parent not in forbidden_ids and user not in forbidden_ids,
            'cwa_dispatch_forbidden_identity')
    with closing(neg.ledger.connect()) as db, db:
        # SQLite FULL sync for the actual ACK commit, not just in-memory admission.
        db.execute('PRAGMA synchronous=FULL')
        require(db.execute('PRAGMA synchronous').fetchone()[0] >= 2
                and db.execute('PRAGMA journal_mode').fetchone()[0].lower()
                in ('delete', 'truncate', 'persist', 'wal'), 'cwa_dispatch_not_durable')
        db.execute('BEGIN IMMEDIATE')
        raw = _claim_row(db, claim, encode)
        scope = neg._scope(db, claim['objective_id'], generation, owners)
        require(scope and neg._snapshot(db, claim['objective_id'], scope) ==
                {k:v for k,v in claim['snapshot'].items() if k != 'remaining_turns'},
                'cwa_claim_stale')
        from collaboration_dynamic_completion import frozen
        require(not frozen(db, claim['objective_id']), 'cwa_claim_frozen')
        require(not db.execute('''SELECT 1 FROM dynamic_cwa_responses
            WHERE turn_id!=? AND (user_message_id=? OR assistant_message_id=?)''',
            (claim['id'], user, user)).fetchone(), 'cwa_dispatch_duplicate_user')
        snapshot_sha, prompt_sha = sha(raw), sha(render_prompt(prompt))
        ack_sha = _dispatch_digest(claim['id'], snapshot_sha, prompt_sha, parent, user)
        require(db.execute('''UPDATE dynamic_cwa_responses
            SET user_message_id=?,dispatch_parent_message_id=?,dispatch_sha256=?
            WHERE turn_id=? AND snapshot_sha256=? AND prompt_sha256=?
            AND dispatch_required=1 AND user_message_id IS NULL
            AND dispatch_parent_message_id IS NULL AND dispatch_sha256 IS NULL
            AND conversation_id IS NULL AND assistant_message_id IS NULL AND raw IS NULL''',
            (user, parent, ack_sha, claim['id'], snapshot_sha, prompt_sha)).rowcount == 1,
            'cwa_dispatch_already_bound_or_changed')
    return True


def dispatch_callback(neg, claim, prompt, *, control, generation, owners, encode,
                      permitted, forbidden_ids=()):
    """Host-owned synchronous callback; a denied admission raises, not None."""
    def acknowledge(prepared):
        require(permitted(), 'cwa_dispatch_not_permitted')
        require(control.admit(generation, lambda: acknowledge_dispatch(
            neg, claim, prompt, prepared, generation=generation, owners=owners,
            encode=encode, forbidden_ids=forbidden_ids)) is True, 'cwa_dispatch_not_admitted')
        require(permitted(), 'cwa_dispatch_not_permitted')
        return None
    return acknowledge


def bind_prompt(neg, claim, prompt, *, generation, owners, encode):
    """CAS binds a single send to a live unchanged claim, never a retry."""
    with closing(neg.ledger.connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        raw = _claim_row(db, claim, encode)
        scope = neg._scope(db, claim['objective_id'], generation, owners)
        require(scope and neg._snapshot(db, claim['objective_id'], scope) ==
                {k:v for k,v in claim['snapshot'].items() if k != 'remaining_turns'},
                'cwa_claim_stale')
        from collaboration_dynamic_completion import frozen
        require(not frozen(db, claim['objective_id']), 'cwa_claim_frozen')
        require(db.execute('''UPDATE dynamic_cwa_responses SET prompt_sha256=?
            WHERE turn_id=? AND snapshot_sha256=? AND prompt_sha256 IS NULL
            AND dispatch_required=1 AND dispatch_sha256 IS NULL
            AND raw IS NULL''', (sha(render_prompt(prompt)), claim['id'], sha(raw))).rowcount == 1,
            'cwa_intent_already_bound')
    return True


def record(neg, claim, result, prompt, *, encode, forbidden_ids=()):
    """Persist the already-admitted raw stream before interpreting JSON."""
    require(type(result) is StreamDecision, 'cwa_stream_receipt_required')
    cid = result.conversation.conversation_id
    receipt = Receipt(claim['id'], sha(encode(claim['snapshot'])), result.prompt_sha256,
                      cid, result.submitted_user_message_id, result.conversation.message_id,
                      result.raw_sha256, result.text, None)
    receipt.verify(turn_id=claim['id'], snapshot_bytes=encode(claim['snapshot']), prompt=prompt)
    require(cid not in forbidden_ids, 'cwa_receipt_forbidden_chat')
    with closing(neg.ledger.connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        _claim_row(db, claim, encode)
        _verify_dispatch(db, claim['id'], receipt=receipt)
        require(not neg._identity_used(db, cid, turn_id=claim['id']), 'cwa_receipt_duplicate_chat')
        require(db.execute('''UPDATE dynamic_cwa_responses SET conversation_id=?,user_message_id=?,
            assistant_message_id=?,raw_sha256=?,raw=? WHERE turn_id=? AND snapshot_sha256=?
            AND prompt_sha256=? AND dispatch_required=1 AND dispatch_sha256 IS NOT NULL
            AND raw IS NULL''', (cid, receipt.user_message_id,
            receipt.assistant_message_id, receipt.raw_sha256, receipt.raw.encode('utf-8'),
            receipt.turn_id, receipt.snapshot_sha256, receipt.prompt_sha256)).rowcount == 1,
            'cwa_receipt_already_bound_or_changed')
    return receipt


def pending(neg, *, decode, objective_id=None):
    """Find an already-received turn. Never reserves or sends a new turn."""
    with closing(neg.ledger.connect()) as db:
        row = db.execute('''SELECT t.id,t.objective_id,t.trigger,t.snapshot
            FROM dynamic_turns t JOIN dynamic_cwa_responses r ON r.turn_id=t.id
            WHERE t.state='claimed' AND r.raw IS NOT NULL
            AND (? IS NULL OR t.objective_id=?) ORDER BY t.rowid LIMIT 1''',(objective_id,objective_id)).fetchone()
        if row is None:
            return None
        return dict(id=row[0],objective_id=row[1],trigger=row[2],snapshot=decode(row[3]))


def load_pending(neg, claim, prompt, *, encode, forbidden_ids=(), legacy_prompt=None):
    with closing(neg.ledger.connect()) as db:
        raw = _claim_row(db, claim, encode)
        receipt = _read(db, claim['id'])
        # Compatibility is exact digest selection for local interpretation only.
        # Never resend or bypass snapshot/raw/identity verification on mismatch.
        if legacy_prompt is not None and receipt.prompt_sha256 == sha(render_prompt(legacy_prompt)):
            prompt = legacy_prompt
        receipt.verify(turn_id=claim['id'], snapshot_bytes=raw, prompt=prompt)
        require(receipt.conversation_id not in forbidden_ids and not neg._identity_used(
            db, receipt.conversation_id, turn_id=claim['id']), 'cwa_receipt_duplicate_chat')
        return receipt


def mark_format(db, claim, cid, reason, *, encode):
    """Run in existing format_failure transaction, never grant authority."""
    require(reason in ('SYNTAX_JSON', 'INCOMPLETE_DECISION'), 'cwa_format_reason')
    r = _read(db, claim['id']).verify(turn_id=claim['id'], snapshot_bytes=encode(claim['snapshot']))
    require(r.conversation_id == cid and r.format_reason is None, 'cwa_format_receipt_changed')
    if reason == 'SYNTAX_JSON':
        try:
            r.decode()
        except ResponseError as exc:
            require(syntax_only(exc), 'cwa_format_not_syntax')
        else:
            raise ReceiptError('cwa_format_not_syntax')
    else:
        r.decode()  # Incomplete-object classification belongs to AgentRelay.
    require(db.execute('UPDATE dynamic_cwa_responses SET format_reason=? WHERE turn_id=? AND format_reason IS NULL',
                       (reason, claim['id'])).rowcount == 1, 'cwa_format_already_marked')


def repair_context(neg, claim, *, decode):
    """Exact predecessor on same snapshot; one repair only, no remote send."""
    parts = claim['trigger'].split(':')
    require(len(parts)==3 and parts[0]=='format-recovery' and parts[2]=='1', 'cwa_repair_budget')
    with closing(neg.ledger.connect()) as db:
        row = db.execute('SELECT objective_id,snapshot,state,conversation_id FROM dynamic_turns WHERE id=?',
                         (parts[1],)).fetchone()
        require(row and row[0]==claim['objective_id'] and row[2]=='format_recoverable', 'cwa_repair_source')
        old = decode(row[1])
        require({k:v for k,v in old.items() if k!='remaining_turns'} ==
                {k:v for k,v in claim['snapshot'].items() if k!='remaining_turns'}, 'cwa_repair_snapshot')
        r = _read(db, parts[1]).verify(turn_id=parts[1], snapshot_bytes=row[1])
        require(r.conversation_id==row[3] and r.format_reason is not None, 'cwa_repair_receipt')
        return dict(attempt_id=r.turn_id, prompt_sha256=r.prompt_sha256,
                    response_sha256=r.raw_sha256, error=r.format_reason, raw=r.raw)
