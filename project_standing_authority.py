"""PA-02: explicit, non-expiring Gateway parent authority.

A standing parent does not itself authorize a remote effect. The existing
AgencyStore, debit, child grant and Gateway fences remain the effect path.
Schema constants are immutable: changing them requires a new schema.
"""
from project_kernel import ALIAS, ID, REPO, canonical

SCHEMA = "project.gateway-persistent-authority.v1"
WINDOW_SECONDS = 3600
WINDOW_LIMITS = {"plan": 4, "mission": 6}
PLAN_SECONDS = 600
MISSION_SECONDS = 1800
MISSION_EFFECT = "mission.create_gateway_isolated"
PLAN_EFFECT = "project.plan"


def is_standing(g):
    c = g.get("authority_contract") if isinstance(g, dict) else None
    return isinstance(c, dict) and c.get("schema") == SCHEMA


def contract(planning, scope_sha):
    return dict(schema=SCHEMA, effects=([PLAN_EFFECT] if planning else []) + [MISSION_EFFECT],
                gateway_scope_sha256=scope_sha, window_seconds=WINDOW_SECONDS,
                window_limits=dict(WINDOW_LIMITS), plan_seconds=PLAN_SECONDS,
                mission_seconds=MISSION_SECONDS)


def request(oid, planning, scope_sha):
    from project_agency import RUNTIME_POLICY
    return dict(objective_id=oid, runtime_policy=RUNTIME_POLICY,
                authority_contract=contract(planning, scope_sha))


def valid(g):
    from project_agency import HEX64, MISSION_LIMITS, RUNTIME_POLICY
    from project_gateway_scope import REMOTE_SETTLEMENT_POLICY
    try:
        if type(g) is not dict or set(g) != {
            "id", "agent_id", "owner", "chat", "generation", "source_message_id",
            "project", "objective", "created_at", "expires_at", "limits",
            "per_mission", "scope", "merge_allowed", "peer_delegation_allowed",
            "auto_renew", "authority_contract", "runtime_policy",
            "gateway_scope_sha256", "settlement_policy",
        }:
            return False
        p, o = g["project"], g["objective"]
        sha = g["gateway_scope_sha256"]
        c = g["authority_contract"]
        if not (type(p) is dict and set(p) == {"id", "alias", "repository"}
                and type(o) is dict and set(o) == {"id", "goal", "criteria"}
                and all(type(x) is str and ID.fullmatch(x) for x in (g["id"], p["id"], o["id"]))
                and type(p["alias"]) is str and ALIAS.fullmatch(p["alias"])
                and type(p["repository"]) is str and REPO.fullmatch(p["repository"])
                and type(o["goal"]) is str and bool(o["goal"])
                and type(o["criteria"]) is list and bool(o["criteria"])
                and all(type(x) is str and bool(x) for x in o["criteria"])
                and type(g["agent_id"]) is str and bool(g["agent_id"])
                and type(g["owner"]) is int and g["owner"] > 0
                and type(g["chat"]) is int and type(g["generation"]) is int
                and g["generation"] >= 0 and type(g["source_message_id"]) is int
                and 0 < g["source_message_id"] < 1 << 62
                and type(g["created_at"]) is int and g["created_at"] >= 0
                and g["expires_at"] is None and g["limits"] is None
                and type(sha) is str and HEX64.fullmatch(sha)
                and g["scope"] == "isolated_branches_only"
                and g["merge_allowed"] is False and g["peer_delegation_allowed"] is False
                and g["auto_renew"] is False and g["runtime_policy"] == RUNTIME_POLICY
                and canonical(g["per_mission"]) == canonical(MISSION_LIMITS)
                and canonical(g["settlement_policy"]) == canonical(REMOTE_SETTLEMENT_POLICY)
                and type(c) is dict):
            return False
        return any(canonical(c) == canonical(contract(planning, sha)) for planning in (False, True))
    except (TypeError, ValueError, KeyError, RecursionError):
        return False


def permits(g, kind):
    effect = {"plan": PLAN_EFFECT, "mission": MISSION_EFFECT}.get(kind)
    return effect is not None and effect in g["authority_contract"]["effects"]


def receipt_valid(db, g):
    """Bind a standing parent to its exact owner consent and current objective."""
    r = db.execute("""SELECT owner,kind,request,result_id,created_at FROM project_changes
        WHERE chat=? AND message_id=?""", (g["chat"], g["source_message_id"])).fetchone()
    req = request(g["objective"]["id"], permits(g, "plan"), g["gateway_scope_sha256"])
    if r != (g["owner"], "agency_standing_started", canonical(req), g["id"], g["created_at"]):
        return False
    p, o = g["project"], g["objective"]
    return db.execute("""SELECT p.id,p.alias,p.repository,o.goal,o.criteria
        FROM project_objectives o JOIN persistent_projects p ON p.id=o.project_id
        WHERE o.id=? AND p.owner=? AND p.chat=?""",
        (o["id"], g["owner"], g["chat"])).fetchone() == (
        p["id"], p["alias"], p["repository"], o["goal"], canonical(o["criteria"]))


def clock_valid(db, now):
    """Fail closed behind a durable admission/issuance timestamp.

    This is not a trusted monotonic wall-clock service: rollback between
    unrecorded observations cannot be detected. A forward jump does not
    increase child lifetime beyond its recorded absolute deadline.
    """
    stamps = db.execute("""SELECT max(created_at) FROM project_agency_debits
        UNION ALL SELECT max(created_at) FROM project_changes
        WHERE kind='agency_standing_started'""").fetchall()
    return type(now) is int and all(stamp is None or stamp <= now for stamp, in stamps)


def remaining(db, g, now):
    # One rolling resource guard per profile journal, including bounded
    # admissions, other objectives and revoked parents. No refund on failure.
    used = dict(db.execute("""SELECT kind,count(*) FROM project_agency_debits
        WHERE created_at>? GROUP BY kind""", (now-WINDOW_SECONDS,)))
    return {k: max(0, limit-used.get(k, 0)) if permits(g, k) else 0
            for k, limit in WINDOW_LIMITS.items()}


def debit_valid(db, seq, kind, stamp):
    # Check the historical window at reservation, not today's capacity.
    # Later debits must not retroactively invalidate an admitted child.
    count, latest = db.execute("""SELECT count(*),max(created_at) FROM project_agency_debits
        WHERE kind=? AND seq<=? AND created_at>?""",
        (kind, seq, stamp-WINDOW_SECONDS)).fetchone()
    return 1 <= count <= WINDOW_LIMITS[kind] and latest <= stamp


def parent_time_live(g, now):
    return g["created_at"] <= now and (is_standing(g) or now < g["expires_at"])


def deadline(g, stamp, kind):
    return stamp + (PLAN_SECONDS if kind == "plan" else MISSION_SECONDS) if is_standing(g) else g["expires_at"]
