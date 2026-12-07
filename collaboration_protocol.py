"""Language-neutral NA-08.1 read-only review commitments; no execution authority."""
from __future__ import annotations

import json
import hashlib
import re
import uuid

PROTOCOL = "agentrelay.collaboration.v1"
MAX_EVENT_BYTES = 16384
MAX_BATCH = 20
EVENT_TYPES = frozenset("proposed accepted rejected working delivered blocked reviewed completed cancelled".split())
ID_RE = re.compile(r"[0-9a-f]{32}")
AGENT_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
REPO_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
SHA_RE = re.compile(r"[0-9a-f]{40}")


class ProtocolError(ValueError):
    """Fixed diagnostic code."""


def new_id():
    return uuid.uuid4().hex


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def decode(raw):
    def unique(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise ProtocolError("duplicate_key")
            obj[k] = v
        return obj
    return json.loads(raw, object_pairs_hook=unique)


def matches(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def bounded(value, limit):
    return (isinstance(value,str) and 1 <= len(value.strip()) <= limit
            and len(value) <= limit and all(ord(c)>=32 or c in "\n\t" for c in value))


def validate(event):
    if not isinstance(event, dict) or set(event) != {
        "protocol","type","event_id","collaboration_id","commitment_id",
        "sender","recipient","previous_event_id","payload"}:
        raise ProtocolError("event_fields")
    if event["protocol"] != PROTOCOL or not isinstance(event["type"],str):
        raise ProtocolError("protocol")
    if event["type"]=="shared.goal.assessed":
        from collaboration_completion import validate_event
        return validate_event(event)
    if event["type"].startswith("shared.plan.") or event["type"]=="shared.task.result":
        from collaboration_tasks import validate_event
        return validate_event(event)
    if event["type"] in ("shared.mission.offered","shared.mission.joined"):
        return validate_shared(event)
    if event["type"] in ("conversation.message","factory.message"):
        if (not matches(event["event_id"],ID_RE) or not matches(event["collaboration_id"],ID_RE)
                or event["commitment_id"] is not None or event["previous_event_id"] is not None
                or not matches(event["sender"],AGENT_RE) or not matches(event["recipient"],AGENT_RE)
                or event["sender"]==event["recipient"]):
            raise ProtocolError("conversation_identity")
        p=event["payload"]
        if (not isinstance(p,dict) or set(p)!={"repository","text"}
                or not matches(p["repository"],REPO_RE) or not bounded(p["text"],2000)):
            raise ProtocolError("conversation_payload")
        try:
            if len(encode(event))>MAX_EVENT_BYTES:
                raise ProtocolError("event_size")
        except UnicodeError as exc:
            raise ProtocolError("encoding") from exc
        return event
    kind = event["type"].removeprefix("commitment.")
    if kind not in EVENT_TYPES or event["type"] != "commitment."+kind:
        raise ProtocolError("event_type")
    if any(not matches(event[k], ID_RE) for k in ("event_id","collaboration_id","commitment_id")):
        raise ProtocolError("event_identity")
    if (not matches(event["sender"], AGENT_RE) or not matches(event["recipient"], AGENT_RE)
            or event["sender"]==event["recipient"]):
        raise ProtocolError("participants")
    previous=event["previous_event_id"]
    if (kind=="proposed" and previous is not None) or (kind!="proposed" and not matches(previous,ID_RE)):
        raise ProtocolError("previous_event")
    p=event["payload"]
    if not isinstance(p,dict):
        raise ProtocolError("payload")
    if kind=="proposed":
        if (set(p)!={"goal","repository","commit_sha","mode","criteria"}
                or not matches(p["repository"],REPO_RE) or not matches(p["commit_sha"],SHA_RE)
                or p["mode"]!="read_only_review" or not bounded(p["goal"],1200)
                or not isinstance(p["criteria"],list) or not 1<=len(p["criteria"])<=8
                or any(not bounded(c,400) for c in p["criteria"])):
            raise ProtocolError("proposal_payload")
    elif kind=="reviewed":
        if (set(p)!={"verdict","summary"} or p["verdict"] not in ("accept","revise")
                or not bounded(p["summary"],2000)):
            raise ProtocolError("review_payload")
    elif kind in ("rejected","blocked","delivered","cancelled"):
        if set(p)!={"summary"} or not bounded(p["summary"],2000):
            raise ProtocolError("summary_payload")
    elif p:
        raise ProtocolError("empty_payload_required")
    try:
        if len(encode(event))>MAX_EVENT_BYTES:
            raise ProtocolError("event_size")
    except UnicodeError as exc:
        raise ProtocolError("encoding") from exc
    return event


def make_event(kind, sender, recipient, *, collaboration_id, commitment_id, previous=None, payload=None):
    return validate(dict(protocol=PROTOCOL,type="commitment."+kind,event_id=new_id(),
        collaboration_id=collaboration_id,commitment_id=commitment_id,sender=sender,
        recipient=recipient,previous_event_id=previous,payload={} if payload is None else payload))


def proposal(sender,recipient,repository,sha,goal,criteria):
    return make_event("proposed",sender,recipient,collaboration_id=new_id(),commitment_id=new_id(),
        payload=dict(goal=goal,repository=repository,commit_sha=sha,mode="read_only_review",criteria=criteria))


def message(sender,recipient,repository,text,*,collaboration_id=None,factory=False):
    return validate(dict(protocol=PROTOCOL,type="factory.message" if factory else "conversation.message",event_id=new_id(),
        collaboration_id=collaboration_id or new_id(),commitment_id=None,previous_event_id=None,sender=sender,
        recipient=recipient,payload=dict(repository=repository,text=text)))


def advance(current,event):
    """Single-writer transition per state avoids simultaneous conflicting transitions.

    Only the party whose turn it is may emit the next event. This is a
    commitment record, not a permission to run tools.
    """
    validate(event)
    if event["type"] in ("conversation.message","factory.message"):
        raise ProtocolError("not_a_commitment")
    kind=event["type"].split(".")[1]
    if current is None:
        if kind!="proposed":
            raise ProtocolError("proposal_required")
        return dict(collaboration_id=event["collaboration_id"],commitment_id=event["commitment_id"],
            proposer=event["sender"],performer=event["recipient"],proposal=event["payload"],
            state=kind,last_event_id=event["event_id"],last_payload=event["payload"])
    if (event["collaboration_id"]!=current["collaboration_id"]
            or event["commitment_id"]!=current["commitment_id"]
            or event["previous_event_id"]!=current["last_event_id"]):
        raise ProtocolError("causal_mismatch")
    proposer,performer=current["proposer"],current["performer"]
    state=current["state"]
    transitions={
        "proposed":(performer,("accepted","rejected")),
        "accepted":(performer,("working","cancelled")),
        "working":(performer,("delivered","blocked","cancelled")),
        "blocked":(performer,("working","cancelled")),
        "delivered":(proposer,("reviewed",)),
        "reviewed":((proposer,("completed",)) if current["last_payload"].get("verdict")=="accept"
                    else (performer,("working","cancelled"))),
    }
    actor,kinds=transitions.get(state,(None,()))
    if kind not in kinds or event["sender"]!=actor or event["recipient"]!=(performer if actor==proposer else proposer):
        raise ProtocolError("transition_denied")
    return {**current,"state":kind,"last_event_id":event["event_id"],"last_payload":event["payload"]}


MANIFEST_SCHEMA="agentrelay.shared-mission.v1"
DIGEST_RE=re.compile(r"[0-9a-f]{64}")
THREAD_RE=re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}#[1-9][0-9]{0,9}")


def manifest_digest(m):
    return hashlib.sha256(encode(m)).hexdigest()


def validate_manifest(m):
    fields={"schema","mission_id","initiator","participant","repository","thread","goal","criteria","created_at","deadline","turns"}
    if not isinstance(m,dict) or set(m) not in (fields,fields|{"work_paths"},fields|{"work_paths","base"},fields|{"work_paths","base","revision_limit"}):
        raise ProtocolError("manifest_fields")
    if (m["schema"]!=MANIFEST_SCHEMA or not matches(m["mission_id"],ID_RE)
            or not matches(m["initiator"],AGENT_RE) or not matches(m["participant"],AGENT_RE)
            or m["initiator"]==m["participant"] or not matches(m["repository"],REPO_RE)
            or not matches(m["thread"],THREAD_RE) or m["thread"].rsplit("#",1)[0]!=m["repository"]
            or not bounded(m["goal"],1200) or not isinstance(m["criteria"],list)
            or not 1<=len(m["criteria"])<=8 or any(not bounded(x,400) for x in m["criteria"])
            or type(m["created_at"]) is not int or type(m["deadline"]) is not int
            or not 0<m["created_at"]<m["deadline"]<=m["created_at"]+7200
            or type(m["turns"]) is not int or not 1<=m["turns"]<=24):
        raise ProtocolError("manifest_scope")
    if "work_paths" in m:
        from collaboration_tasks import valid_paths
        if not valid_paths(m["work_paths"],16):
            raise ProtocolError("manifest_work_paths")
    if "revision_limit" in m and (type(m["revision_limit"]) is not int or m["revision_limit"]!=1):
        raise ProtocolError("manifest_revision_limit")
    if "base" in m and not valid_base(m["base"]):
        raise ProtocolError("manifest_base")
    return m


def validate_shared(e):
    if (not matches(e["event_id"],ID_RE) or not matches(e["collaboration_id"],ID_RE)
            or e["commitment_id"] is not None or e["previous_event_id"] is not None
            or not matches(e["sender"],AGENT_RE) or not matches(e["recipient"],AGENT_RE)
            or e["sender"]==e["recipient"]):
        raise ProtocolError("shared_identity")
    p=e["payload"]
    if not isinstance(p,dict):
        raise ProtocolError("shared_payload")
    if e["type"]=="shared.mission.offered":
        if set(p)!={"repository","manifest","manifest_sha256"}:
            raise ProtocolError("shared_offer")
        m=validate_manifest(p["manifest"])
        if (p["repository"]!=m["repository"] or p["manifest_sha256"]!=manifest_digest(m)
                or e["collaboration_id"]!=m["mission_id"] or e["sender"]!=m["initiator"]
                or e["recipient"]!=m["participant"]):
            raise ProtocolError("manifest_identity")
    else:
        if (set(p)!={"repository","thread","manifest_sha256"}
                or not matches(p["repository"],REPO_RE) or not matches(p["thread"],THREAD_RE)
                or p["thread"].rsplit("#",1)[0]!=p["repository"] or not matches(p["manifest_sha256"],DIGEST_RE)):
            raise ProtocolError("shared_join")
    try:
        if len(encode(e))>MAX_EVENT_BYTES:
            raise ProtocolError("event_size")
    except UnicodeError as exc:
        raise ProtocolError("encoding") from exc
    return e


def shared_event(kind,m):
    validate_manifest(m)
    if kind not in ("offered","joined"):
        raise ProtocolError("shared_event_type")
    offer=kind=="offered"
    payload=dict(repository=m["repository"],manifest_sha256=manifest_digest(m))
    if offer:
        payload["manifest"]=m
    else:
        payload["thread"]=m["thread"]
    return validate(dict(protocol=PROTOCOL,type="shared.mission."+kind,event_id=new_id(),
        collaboration_id=m["mission_id"],commitment_id=None,previous_event_id=None,
        sender=m["initiator"] if offer else m["participant"],
        recipient=m["participant"] if offer else m["initiator"],payload=payload))


def valid_base(value):
    return (isinstance(value,dict) and set(value)=={"ref","sha"}
            and isinstance(value["ref"],str) and re.fullmatch(r"refs/heads/[A-Za-z0-9_./-]{1,180}",value["ref"])
            and ".." not in value["ref"] and matches(value["sha"],SHA_RE))
