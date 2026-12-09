"""Local, persistent admission limits for autonomous Factory model turns.

Counts attempts, not tokens, costs, tool calls or provider-side completion.
"""
from dataclasses import dataclass

WINDOW = 86400
OWNER_GRACE = 60


@dataclass(frozen=True)
class ResourceLimits:
    global_turns: int = 48
    repository_turns: int = 16
    parallel_children: int = 2

    def __post_init__(self):
        if (type(self.global_turns) is not int or not 1<=self.global_turns<=256
                or type(self.repository_turns) is not int
                or not 1<=self.repository_turns<=self.global_turns
                or type(self.parallel_children) is not int
                or not 0<=self.parallel_children<=8):
            raise ValueError("invalid_factory_resource_limits")

    def allows(self,usage,needed=1):
        return (type(needed) is int and needed>0
                and usage["global_used"]+needed<=self.global_turns
                and usage["repository_used"]+needed<=self.repository_turns)


def limits_for(config):
    return ResourceLimits(getattr(config,"factory_global_turns",48),
        getattr(config,"factory_repository_turns",16),
        getattr(config,"factory_parallel_children",2))


def usage(db,repo,now):
    # Include future timestamps if the wall clock moves backwards.
    if type(now) is not int or now<0:
        raise ValueError("invalid_factory_resource_time")
    total,local=db.execute("""SELECT count(*),coalesce(sum(CASE WHEN repo=? THEN 1 ELSE 0 END),0)
        FROM factory_resource_turns WHERE reserved_at>?""",(repo,now-WINDOW)).fetchone()
    return dict(global_used=total,repository_used=local,window_seconds=WINDOW)


def reserve(db,repo,lane,now,limits):
    """Caller must hold BEGIN IMMEDIATE on the profile's durable store."""
    if not limits.allows(usage(db,repo,now)):
        return False
    db.execute("INSERT INTO factory_resource_turns(repo,lane,reserved_at) VALUES (?,?,?)",
               (repo,lane,now))
    return True


def autonomous_children(clients,limits):
    return {key:clients[key] for key in sorted(clients)[:limits.parallel_children]}
