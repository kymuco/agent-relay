"""SEC-01b2: typed worker authority within the existing native grant.

No new execution lane, authority source, or semantic sandbox. The immutable
contract mirrors the original grant; renewal can change only its existing
lifetime. Legacy records are never rewritten or promoted.
"""
import json

SCHEMA = "mission.worker_authority.v1"
FIRST = "github.develop_isolated"
CONTINUE = "github.continue_isolated"
LIMITS = ("max_decisions", "max_tasks", "max_worker_turns")


def contract(grant):
    limits = {k: grant[k] for k in LIMITS}
    effects = []
    mode = "none"
    if grant["execution_grant"] is True:
        effects.append(FIRST)
        if (grant.get("base_required") is True and limits["max_tasks"] > 1
                and limits["max_worker_turns"] > 1):
            effects.append(CONTINUE)
            mode = ("bounded_sequential" if grant.get("autonomous_grant") is not None
                    else "owner_amendment")
    return dict(schema=SCHEMA, executor="github", delegation="direct",
                project=grant["project"], repository=grant["repository"],
                effects=effects, continuation=mode, limits=limits)


def _shape(grant):
    return (type(grant.get("execution_grant")) is bool
            and type(grant.get("admission_preview")) is bool
            and (not grant["execution_grant"] or grant["admission_preview"])
            and grant.get("scope") == "isolated_branches_only"
            and grant.get("merge_allowed") is False
            and grant.get("peer_delegation_allowed") is False
            and all(type(grant.get(k)) is int and 1 <= grant[k] <= cap
                    for k,cap in zip(LIMITS,(100,30,200)))
            and all(isinstance(grant.get(k),str) and grant[k]
                    for k in ("project","repository"))
            and ("base_required" not in grant or grant["base_required"] is True))


def valid(grant):
    """Explicit unknown or contradictory contracts never fall back to legacy."""
    if not isinstance(grant,dict):
        return False
    if "worker_authority" not in grant:
        return True
    if not _shape(grant):
        return False
    return json.dumps(grant["worker_authority"],sort_keys=True)==json.dumps(contract(grant),sort_keys=True)


def permits_worker(grant, turn):
    """Check the typed ceiling, not a reservation or live dispatch ticket."""
    if (not isinstance(grant,dict) or not _shape(grant) or not valid(grant)
            or type(turn) is not int or not 1 <= turn <= min(grant["max_tasks"],grant["max_worker_turns"])):
        return False
    c=contract(grant)
    if turn == 1:
        return FIRST in c["effects"]
    if CONTINUE not in c["effects"]:
        return False
    if c["continuation"]=="bounded_sequential":
        from mission_autonomous import AUTONOMOUS_GRANT
        return grant.get("autonomous_grant")==AUTONOMOUS_GRANT
    return turn==2 and c["continuation"]=="owner_amendment"
