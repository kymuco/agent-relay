"""SEC-02e3b: bounded fresh observation of dynamic protocol before a mutation.

A proof is an in-memory, single-operation freshness predicate, not a grant.
Remote reads are outside all control/mission locks. No remote lease, no
atomic revocation guarantee and no re-use across mutations.
"""
from contextlib import closing
import json
import time

from collaboration_protocol import encode,manifest_digest
from collaboration_tasks import valid_origin

FRESH_SECONDS=30


class RemoteAuthority:
    def __init__(self,host,*,monotonic=time.monotonic):
        self.host=host
        self.monotonic=monotonic

    def _origin(self,binding):
        with closing(self.host.missions.journal._connect()) as db:
            self.host.missions.journal._check_identity(db)
            row=db.execute("SELECT grant_body FROM missions WHERE mission_id=? AND status='active'",
                (binding.mission_id,)).fetchone()
        if row is None:
            return None
        grant=json.loads(row[0])
        origin=grant.get("shared_origin")
        if not valid_origin(origin) or not origin.get("dynamic"):
            return None
        return origin

    def refresh(self,binding,policy_reader):
        """Perform exactly one fresh scan before the durable submission gate."""
        bridge=getattr(self.host,"dynamic_native",None)
        if bridge is None or not callable(policy_reader):
            return None
        g=binding.grant
        origin=self._origin(binding)
        if origin is None:
            return None
        raw=encode(origin).decode("utf-8")
        oid=origin["shared_id"]
        start=self.monotonic()
        def live():
            return (0<=self.monotonic()-start<=FRESH_SECONDS
                and self.host.control.permits(g.generation)
                and int(self.host.missions.clock())<g.expires_at)
        if not live():
            return None
        policy=policy_reader()
        if (policy.generation!=g.generation or policy.execution_enabled is not True
                or raw not in policy.dynamic_origins):
            return None
        scope=next((s for s in bridge.github.scopes(g.generation,policy.owners)
            if s["manifest"]["id"]==oid),None)
        if scope is None:
            return None
        manifest=scope["manifest"]
        routes=tuple(scope["routes"])
        if (manifest["repository"]!=g.repository or manifest["repository_id"]!=g.repository_id
                or manifest_digest(manifest)!=origin["manifest_sha256"] or not routes
                or len(routes)>8):
            return None
        rows=bridge.github.scan_authority(self.host.control,generation=g.generation,
            owners=policy.owners,permitted=live,manifest=manifest,routes=routes)
        if rows is None:
            return None

        def check():
            if not live() or self._origin(binding)!=origin:
                return False
            current=policy_reader()
            if (current.generation!=g.generation or current.execution_enabled is not True
                    or current.owners!=policy.owners or raw not in current.dynamic_origins):
                return False
            # Local observed origin is still exact; compare ALL route
            # contexts, including any changed/invalidated history since scan.
            current_scope=next((s for s in bridge.github.scopes(g.generation,current.owners)
                if s["manifest"]["id"]==oid),None)
            return bool(current_scope and current_scope["manifest"]==manifest
                and tuple(current_scope["routes"])==routes
                and raw in bridge.live_origins(g.generation,current.owners)
                and bridge.github.authority_context(manifest,routes)==rows
                and live())

        return check if check() else None
