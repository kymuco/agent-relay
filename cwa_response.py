"""Portable Codexia-derived response boundary, not a sender or task runtime.
The caller owns chat locking, durable ACK/intent/receipt, policy and effects.
No network calls except the injected, read-only get_messages method.
"""
from dataclasses import dataclass
import hashlib
import re
from codexia_json_reference import strict as original_strict, canonical, Blocked

class ResponseError(ValueError):
    pass

class LineageError(RuntimeError):
    pass

def sha(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()

def parse_json(raw, *, max_bytes=8192):
    """The original DW8.9 envelope policy, plus UTF-8 and limit guards."""
    if type(max_bytes) is not int or not 1 <= max_bytes <= 2_000_000:
        raise ValueError('INVALID_RESPONSE_LIMIT')
    if type(raw) is not str:
        raise ResponseError('RESPONSE_SIZE')
    try:
        # Bound allocation before encoding; each character costs >= 1 byte.
        if len(raw) > max_bytes:
            raise ResponseError('RESPONSE_SIZE')
        result = original_strict(raw, limit=max_bytes)
        # Reject escaped unpaired surrogates too; stable UTF-8 identity required.
        canonical(result).encode('utf-8')
        return result
    except UnicodeError as exc:
        raise ResponseError('INVALID_UTF8') from exc
    except Blocked as exc:
        raise ResponseError(str(exc)) from exc

@dataclass(frozen=True)
class VerifiedResponse:
    conversation_id: str
    parent_message_id: str
    user_message_id: str
    assistant_message_id: str
    prompt_sha256: str
    response_sha256: str
    raw: str


def _require(ok, code):
    if not ok:
        raise LineageError(code + '; DO NOT RETRY SEND')

def _identity(value):
    return type(value) is str and 0 < len(value) <= 256 and value.strip() == value

def _digest(value):
    return type(value) is str and re.fullmatch(r'[a-f0-9]{64}', value) is not None

def _matches(text, digest):
    try:
        return type(text) is str and sha(text) == digest
    except UnicodeError:
        return False


def verify_readback(client, *, conversation_id, parent_message_id,
                    parent_sha256, prompt_sha256, user_message_id,
                    assistant_message_id, response_sha256):
    """Adapted DW6 exact lineage check; all expected IDs come from trusted host.
    The user ID must originate in a durable dispatch ACK and final ID/digest
    in a verified Supervisor observation, NOT in model-produced JSON.
    get_messages must return the canonical active branch in chronological order.
    This function performs GET-only observation; no send, retry, or permission.
    """
    ids=(parent_message_id,user_message_id,assistant_message_id)
    _require(_identity(conversation_id) and all(_identity(x) for x in ids) and len(set(ids))==3,'IDENTITY_INVALID')
    _require(all(_digest(x) for x in (parent_sha256,prompt_sha256,response_sha256)),'DIGEST_INVALID')
    for limit in (10,40,80):
        messages=list(client.get_messages(conversation_id,limit=limit,roles=('user','assistant'),include_empty=True))
        _require(len(messages)<=limit,'HISTORY_WINDOW_INVALID')
        mids=[m.message_id for m in messages]
        _require(all(_identity(x) for x in mids) and len(set(mids))==len(mids),'DUPLICATE_OR_INVALID_MESSAGE_ID')
        if parent_message_id not in mids:
            continue
        p=mids.index(parent_message_id); parent=messages[p]
        _require(parent.role=='assistant' and parent.finish_reason=='stop' and _matches(parent.text,parent_sha256),'PARENT_CHANGED')
        users=[(i,m) for i,m in enumerate(messages) if i>p and m.role=='user']
        _require(len(users)==1,'UNEXPECTED_USER_COUNT')
        i,user=users[0]
        _require(user.message_id==user_message_id and _matches(user.text,prompt_sha256),'REQUEST_CHANGED')
        _require(assistant_message_id in mids,'FINAL_RESPONSE_MISSING')
        a=mids.index(assistant_message_id); response=messages[a]
        _require(p<i<a and a==len(messages)-1 and response.role=='assistant' and response.finish_reason=='stop' and type(response.text) is str and bool(response.text.strip()) and _matches(response.text,response_sha256),'FINAL_RESPONSE_CHANGED')
        return VerifiedResponse(conversation_id,parent_message_id,user_message_id,assistant_message_id,prompt_sha256,response_sha256,response.text)
    raise LineageError('BASELINE_OUTSIDE_80_MESSAGE_WINDOW; DO NOT RETRY SEND')


def decode_verified(receipt, *, max_bytes=8192):
    """Use only a host-verified, durable receipt. Dataclass is not authentication."""
    if type(receipt) is not VerifiedResponse or not _matches(receipt.raw,receipt.response_sha256):
        raise LineageError('RECEIPT_CHANGED; DO NOT RETRY SEND')
    return parse_json(receipt.raw,max_bytes=max_bytes)


def verify_supervisor_ack(events, *, conversation_id, parent_message_id, prompt_sha256):
    """Pure projection of trusted local Supervisor journal; requires ACK v1.
    Returns IDs/digest to supply to verify_readback. No grant inferred.
    """
    baseline=[e for e in events if e.get('event')=='baseline']
    ack=[e for e in events if e.get('event')=='dispatch_identity']
    summary=[e for e in events if e.get('event')=='summary']
    _require(len(baseline)==len(ack)==len(summary)==1,'JOURNAL_IDENTITY_COUNT')
    b,a,s=baseline[0],ack[0],summary[0]
    _require(b.get('conversation_id')==conversation_id and b.get('baseline_assistant_id')==parent_message_id and b.get('prompt_sha256')==prompt_sha256 and b.get('dispatch_identity_required') is True and b.get('dispatch_ack_required') is True,'JOURNAL_BASELINE_CHANGED')
    _require(type(a.get('dispatch_ack_protocol')) is int and a['dispatch_ack_protocol']==1 and a.get('conversation_id')==conversation_id and a.get('parent_message_id')==parent_message_id,'DISPATCH_ACK_CHANGED')
    v=s.get('verification') or {}; uid=a.get('request_message_id'); aid=v.get('assistant_id'); dig=v.get('response_digest')
    _require(s.get('result')=='VERIFIED' and v.get('state')=='verified' and v.get('finish_reason')=='stop' and v.get('user_id')==uid and s.get('assistant_id')==aid and _identity(uid) and _identity(aid) and len({parent_message_id,uid,aid})==3 and _digest(dig),'JOURNAL_FINAL_CHANGED')
    return dict(user_message_id=uid,assistant_message_id=aid,response_sha256=dig)
