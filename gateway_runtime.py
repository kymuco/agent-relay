"""SEC-02d3a: explicit Host injection into the existing GitHub worker route.

The normal CLI does not construct this runtime yet. The injected proposer
must be independently tool-free; a callable alone cannot prove this.
No fallback on selected projects. Independent verification and WorkState
transitions remain in the existing worker path.
"""
from dataclasses import dataclass
from types import MappingProxyType
from capability_gateway import REPOSITORY
from collaboration_protocol import matches,SHA_RE
from github_work import DeveloperReport
from mission_gateway import MissionBinding
from mission_gateway_loop import LoopResult
from relay_logging import LOG

# Only Host-defined codes may reach public diagnostics; never provider text.
SAFE_LOOP_REASONS=frozenset({"context_budget","authority_changed","invalid_proposal",
    "model_stop","read_scope_or_repeat","read_scope_denied","read_repeat_budget",
    "read_unavailable","read_identity",
    "edit_scope_or_missing_read","operation_budget","mutation_unconfirmed",
    "operation_denied","authority_changed_after_create","historical_response_only",
    "matching_response_only","proposal_budget","loop_failed"})


@dataclass(frozen=True)
class RoutedResult:
    report: DeveloperReport
    tree_sha: str | None = None
    uncertain: bool = False
    reason: str | None = None


class GatewayRuntime:
    def __init__(self,bridge,loop,adapter,propose,projects,*,personality=None,native_workers=None):
        if personality is not None:
            from gateway_personality import TrustedPersonality
            from gateway_cwa import GatewayCwaTransport
            if (type(personality) is not TrustedPersonality or type(propose) is not GatewayCwaTransport
                    or personality._client is propose._client):
                raise ValueError("gateway_personality_route_denied")
        self.personality=personality
        if loop.bridge is not bridge or not callable(propose) or not projects:
            raise ValueError("gateway_runtime_configuration")
        selected={}
        for alias,value in projects.items():
            if (not isinstance(alias,str) or not alias or type(value) is not tuple or len(value)!=2
                    or not matches(value[0],REPOSITORY) or type(value[1]) is not int or value[1]<=0):
                raise ValueError("gateway_project_configuration")
            selected[alias]=value
        self.bridge,self.loop,self.adapter,self.propose=bridge,loop,adapter,propose
        self.projects=MappingProxyType(selected)
        if native_workers is not None:
            from gateway_cwa import GatewayCwaTransport
            from gateway_trusted_workers import TrustedNativeWorkers
            if type(native_workers) is not TrustedNativeWorkers or type(propose) is not GatewayCwaTransport:
                raise ValueError("trusted_native_runtime")
            clients=[propose._client,native_workers.coordinator,native_workers.developer]
            if personality is not None:
                clients.append(personality._client)
            if (len({id(c) for c in clients})!=len(clients)
                    or set(native_workers.projects)&set(selected)
                    or {r.casefold() for r in native_workers.projects.values()} &
                       {r.casefold() for r,_ in selected.values()}):
                raise ValueError("trusted_native_runtime_overlap")
        self.native_workers=native_workers

    def selects(self,project):
        return project in self.projects

    def recover(self):
        # Exclusive Host initialization only, no replay.
        self.bridge.ledger.recover()
        self.loop.recover()

    def execute(self,*,project,repository,mission_id,work_id,branch,base_sha,policy_reader):
        selected=self.projects.get(project)
        if (selected is None or selected[0]!=repository or not matches(base_sha,SHA_RE)):
            raise ValueError("gateway_repository_scope")
        policy=policy_reader()
        if policy.projects.get(project)!=repository or policy.execution_enabled is not True:
            raise ValueError("gateway_policy_denied")
        binding=self.bridge.claim(mission_id,work_id,selected[1],policy,enabled=True)
        if type(binding) is not MissionBinding:
            raise ValueError("gateway_binding_denied")
        if (binding.grant.repository!=repository or binding.grant.branch!=branch
                or binding.grant.base_sha!=base_sha):
            raise ValueError("gateway_binding_mismatch")
        result=self.loop.run(binding,self.adapter,self.propose,policy_reader,enabled=True)
        history=self.bridge.ledger.status(binding.grant.authority_id)
        uncertain=any(r["state"] in ("submitted","uncertain") for r in history)
        if type(result) is LoopResult and result.state=="commit_observed" and not uncertain:
            commits=[r["result"] for r in history if r["operation"]=="commit_files" and r["state"]=="observed"]
            if (len(commits)!=1 or not isinstance(commits[0],dict)
                    or not matches(result.commit_sha,SHA_RE) or not matches(result.tree_sha,SHA_RE)
                    or commits[0].get("commit_sha")!=result.commit_sha
                    or commits[0].get("tree_sha")!=result.tree_sha
                    or commits[0].get("authority_live_after") is not True):
                raise ValueError("gateway_receipt_mismatch")
            return RoutedResult(DeveloperReport("ready",repository,branch,result.commit_sha,
                "Gateway recorded matching mutation response; independent verification pending.",
                verification=dict(route="cloud",reason="Gateway route permits CI observation only.")),
                result.tree_sha)
        reason=("loop_not_started" if result is None else
                result.reason if type(result) is LoopResult and isinstance(result.reason,str)
                and result.reason in SAFE_LOOP_REASONS else "loop_result_unavailable")
        LOG.warning("Gateway developer stopped · %s · %s",mission_id,reason)
        return RoutedResult(DeveloperReport("blocked",repository,"","",
            "Gateway stopped: "+reason+". No independently verified commit. No automatic fallback."),
            uncertain=uncertain or (type(result) is LoopResult and result.state=="uncertain"),
            reason=reason)
