"""NA-08.3 capability registry: advertise only Host-backed actions.

Names are model choices, not tool credentials or authority. A local
development capability requires an explicit original owner grant.
"""
from collaboration_protocol import ProtocolError, bounded, matches, SHA_RE
from github_work import strict_object

CAPABILITIES={
    "reply":"Send one natural message to this peer in this GitHub thread.",
    "propose_review":"Offer a read-only review commitment of an exact SHA in this repository. Does not accept or execute it.",
    "develop":"Start one existing NA-07 autonomous-evidence mission using the original owner goal, criteria, project and bounded budgets. No new scope.",
    "ignore":"Wait for another event; no outgoing action.",
    "stop":"Close the local coordination session.",
}


def available(*,initiative=False,development=False):
    names=["reply","ignore","stop"]
    if initiative:
        names.append("propose_review")
    if development and initiative:
        names.append("develop")
    return {name:CAPABILITIES[name] for name in names}


def parse_action(text,capabilities):
    try:
        if not isinstance(text,str) or not 1<=len(text.encode("utf-8"))<=16000:
            raise ProtocolError("initiative_format")
        data=strict_object(text)
        action=data.get("action")
        if not isinstance(action,str) or action not in capabilities:
            raise ProtocolError("capability_denied")
        if action=="propose_task":
            from collaboration_tasks import validate_plan
            if set(data)!={"action","tasks"}:
                raise ProtocolError("task_plan_format")
            validate_plan({"plan_id":"0"*32,"tasks":data["tasks"]})
        elif action in ("accept_task","counter_propose"):
            from collaboration_protocol import ID_RE,DIGEST_RE
            fields={"action","plan_id","plan_sha256"}|({"reason"} if action=="counter_propose" else set())
            if (set(data)!=fields or not matches(data["plan_id"],ID_RE) or not matches(data["plan_sha256"],DIGEST_RE)
                    or (action=="counter_propose" and not bounded(data["reason"],1000))):
                raise ProtocolError("task_decision_format")
        elif action=="propose_review":
            if (set(data)!={"action","commit_sha","goal","criteria"}
                    or not matches(data["commit_sha"],SHA_RE) or not bounded(data["goal"],1200)
                    or not isinstance(data["criteria"],list) or not 1<=len(data["criteria"])<=8
                    or any(not bounded(x,400) for x in data["criteria"])):
                raise ProtocolError("review_proposal_format")
        else:
            if set(data)!={"action","text"}:
                raise ProtocolError("initiative_format")
            if action=="reply":
                if not bounded(data["text"],2000):
                    raise ProtocolError("initiative_format")
            elif data["text"]!="":
                raise ProtocolError("initiative_format")
        return data
    except ProtocolError:
        raise
    except (ValueError,UnicodeError,RecursionError) as exc:
        raise ProtocolError("initiative_format") from exc
