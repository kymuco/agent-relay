"""Exact extracted DW8.9 decoder; only imports supplied here."""
import hashlib
import json

class Blocked(RuntimeError):
    pass


def require(ok, code):
    if not ok:
        raise Blocked(code)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def sha(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def strict(raw, limit=8192):
    require(type(raw) is str and 0<len(raw.encode())<=limit,'RESPONSE_SIZE')
    text=raw.strip()
    for left,right in (('<escape>','</escape>'),('<CodeBlock language="json" editable={false}>','</CodeBlock>'),('```json\n','\n```')):
        if text.startswith(left):
            require(text.endswith(right),'ENVELOPE_END')
            text=text[len(left):-len(right)].strip();break
    require(text.startswith('{') and text.endswith('}'),'JSON_OBJECT_REQUIRED')
    def unique(pairs):
        out={}
        for k,v in pairs:
            require(k not in out,'DUPLICATE_KEY');out[k]=v
        return out
    def bad(_): raise Blocked('NONFINITE_JSON')
    try:
        v=json.loads(text,object_pairs_hook=unique,parse_constant=bad)
        canonical(v) # reject overflow to inf
    except (ValueError,RecursionError,OverflowError):
        raise Blocked('INVALID_JSON') from None
    require(type(v) is dict,'JSON_OBJECT_REQUIRED');return v

