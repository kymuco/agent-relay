"""Persistent project stewardship: bounded private proposals, not work admission."""
from hashlib import sha256
from collaboration_protocol import encode, matches, SHA_RE

INTERVAL = 1800
MAX_PRIORITIES = 4
CATEGORIES = frozenset(("defect","maintenance","research","development","verification"))


def digest(value):
    return sha256(encode(value)).hexdigest()


def due(previous,now):
    """Reservation, not success, consumes the interval; no immediate retry."""
    return (type(now) is int and now>=0 and
        (previous is None or (type(previous.get("reserved_at")) is int
            and now-previous["reserved_at"]>=INTERVAL)))


def clean_text(value,limit):
    return (type(value) is str and value==value.strip() and 1<=len(value)<=limit
        and all(ord(c)>=32 and ord(c)!=127 for c in value))


def agenda(value,snapshot):
    """Validate bounded advisory priorities and references to observed evidence."""
    if (type(value) is not dict or set(value)!={"summary","priorities"}
            or not clean_text(value["summary"],1200)
            or type(value["priorities"]) is not list
            or len(value["priorities"])>MAX_PRIORITIES):
        return None
    known={"default_head"}
    known.update(s["ref"] for s in snapshot["surfaces"])
    known.update(s["ref"] for s in snapshot["collective_observations"])
    checked=[]
    for p in value["priorities"]:
        if (type(p) is not dict or set(p)!={"category","objective","reason","evidence","next_check"}
                or type(p["category"]) is not str or p["category"] not in CATEGORIES
                or not clean_text(p["objective"],240)
                or not clean_text(p["reason"],600)
                or not clean_text(p["next_check"],400)
                or type(p["evidence"]) is not list or not 1<=len(p["evidence"])<=4
                or any(type(ref) is not str or ref not in known for ref in p["evidence"])
                or len(set(p["evidence"]))!=len(p["evidence"])):
            return None
        if any(q["objective"].casefold()==p["objective"].casefold() for q in checked):
            return None
        checked.append(dict(p))
    return dict(summary=value["summary"],priorities=checked)


def valid_default(ref,sha):
    return (type(ref) is str and ref.startswith("refs/heads/")
        and len(ref)>len("refs/heads/") and len(ref)<=255
        and all(ord(c)>32 and ord(c)!=127 for c in ref)
        and matches(sha,SHA_RE))
