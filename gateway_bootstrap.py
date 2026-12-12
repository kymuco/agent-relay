"""Explicit experimental CLI configuration; disabled by default.

No secrets stored in Config or journal. Only explicit absolute credential
files outside configured workspaces. Does not guarantee OS-level isolation
from other local processes. Legacy CWA lanes remain a separate threat boundary.
"""
from pathlib import Path
import re

from urllib.request import build_opener,ProxyHandler
from collaboration_transport import NoRedirect
from gateway_model import valid_secret
from github_gateway_mutation import GitHubMutationAdapter
from gateway_ledger import GatewayLedger
from mission_gateway import MissionGateway
from mission_gateway_loop import DeveloperLoop
from gateway_runtime import GatewayRuntime


def _projects(raw):
    result={}
    if not isinstance(raw,str) or not raw or len(raw)>2048:
        raise ValueError("gateway_projects_required")
    for item in raw.split(","):
        alias,sep,num=item.strip().partition("=")
        if (not sep or not re.fullmatch(r"[a-z][a-z0-9_-]{1,31}",alias)
                or not re.fullmatch(r"[1-9][0-9]{0,18}",num)
                or int(num)>2**63-1 or alias in result):
            raise ValueError("gateway_project_configuration")
        result[alias]=int(num)
    if not 1<=len(result)<=16 or len(set(result.values()))!=len(result):
        raise ValueError("gateway_project_configuration")
    return result


def _secret(filename,roots):
    try:
        p=Path(filename)
        if not filename or not p.is_absolute() or p.is_symlink() or not p.is_file():
            raise ValueError("credential_path")
        resolved=p.resolve(strict=True)
        if any(resolved.is_relative_to(root) for root in roots):
            raise ValueError("credential_in_workspace")
        with resolved.open("rb") as stream:
            raw=stream.read(515)
        value=raw.decode("ascii").rstrip("\r\n")
        if len(raw)>514 or not valid_secret(value):
            raise ValueError("credential_invalid")
        return resolved,value
    except (OSError,ValueError,UnicodeError,TypeError):
        raise ValueError("gateway_credential_unavailable") from None


def factory_parallel_lanes(raw):
    """Resource ceiling; no chats are created until the selected worker turns."""
    if not isinstance(raw,str) or not re.fullmatch(r"[0-8]",raw.strip()):
        raise ValueError("factory_parallel_workers_invalid")
    return tuple(f"developer-{n:02d}" for n in range(1,int(raw)+1))


def factory_from_env(env,config):
    from execution_mode import gateway_mode
    mode=gateway_mode(env,work_enabled=getattr(config,"work_enabled",False),
                      work_executor=getattr(config,"work_executor",None))
    agency_ack=env.get("GATEWAY_AGENCY_ACK","off").strip().lower()
    if agency_ack not in ("off","on"):
        raise ValueError("gateway_agency_ack_invalid")
    personality_ack=env.get("GATEWAY_TRUSTED_PERSONALITY_ACK","off").strip().lower()
    if personality_ack not in ("off","on"):
        raise ValueError("gateway_personality_ack_invalid")
    native_ack=env.get("GATEWAY_TRUSTED_NATIVE_ACK","off").strip().lower()
    native_raw=env.get("GATEWAY_TRUSTED_NATIVE_PROJECTS","").strip()
    parallel_lanes=factory_parallel_lanes(env.get("FACTORY_MAX_PARALLEL_DEVELOPERS","8"))
    if "FACTORY_MAX_PARALLEL_DEVELOPERS" in env and native_ack!="factory":
        raise ValueError("factory_parallel_workers_require_factory")
    if native_ack not in ("off","on","factory") or (native_ack!="off") != bool(native_raw):
        raise ValueError("gateway_trusted_native_ack_required")
    if native_ack=="factory" and (personality_ack!="on" or getattr(config,"project_natural_control",False)):
        raise ValueError("native_factory_requires_personality_and_no_legacy_natural_control")
    native_aliases=tuple(x.strip() for x in native_raw.split(",")) if native_raw else ()
    if (len(native_aliases)>16 or len(set(native_aliases))!=len(native_aliases)
            or any(not re.fullmatch(r"[a-z][a-z0-9_-]{1,31}",x) for x in native_aliases)):
        raise ValueError("gateway_trusted_native_projects")
    if mode=="off":
        if agency_ack=="on":
            raise ValueError("gateway_agency_requires_cwa_gateway")
        if native_ack!="off":
            raise ValueError("gateway_trusted_native_requires_cwa_gateway")
        if personality_ack=="on":
            raise ValueError("gateway_personality_requires_cwa_gateway")
        return None
    if mode!="experimental":
        raise ValueError("gateway_mode_invalid")
    if env.get("GATEWAY_SOURCE_EGRESS_ACK")!="on" or env.get("GATEWAY_EXPERIMENTAL_ACK")!="on":
        raise ValueError("gateway_explicit_ack_required")
    if (not config.agent_profile or not config.work_enabled or config.work_executor!="github"
            or not config.mission_execution_enabled or not config.mission_cognition_enabled
            or config.action_mode!="execute" or not config.work_ci_verify):
        raise ValueError("gateway_requires_named_github_mission_and_ci")
    if agency_ack=="on" and not all(getattr(config,k,False) is True for k in
            ("project_agency_enabled","project_agency_runtime_enabled","project_agency_settlement_enabled")):
        raise ValueError("gateway_agency_requires_project_runtime_and_settlement")
    ids=_projects(env.get("GATEWAY_PROJECTS",""))
    if not set(ids).issubset(config.action_auto_projects):
        raise ValueError("gateway_project_not_authorized")
    provider=env.get("GATEWAY_MODEL_PROVIDER","").strip()
    model=env.get("GATEWAY_MODEL","").strip()
    model_file=env.get("GATEWAY_MODEL_KEY_FILE","")
    github_file=env.get("GATEWAY_GITHUB_TOKEN_FILE","")
    if not github_file:
        raise ValueError("gateway_provider_configuration")
    # CR-06: no model API path or automatic provider migration at startup.
    if provider != "cwa":
        raise ValueError("gateway_cwa_provider_required")
    if model or model_file:
        raise ValueError("gateway_cwa_uses_fixed_profiles_no_model_key")
    if not getattr(config, "auth_file", None):
        raise ValueError("gateway_cwa_auth_required")
    if personality_ack=="on":
        if (provider!="cwa" or getattr(config,"model",None)!="gpt-6-2-thinking"
                or getattr(config,"effort",None)!="high"):
            raise ValueError("gateway_personality_requires_cwa_high")
        from cognitive_response_contract import identity
        owners=frozenset(getattr(config,"allowed_user_ids",())) & frozenset(getattr(config,"mission_allowed_user_ids",()))
        if not owners or not identity(getattr(config,"conversation_id",None)):
            raise ValueError("gateway_personality_requires_owner_and_chat")
    if native_aliases:
        native_owners=(frozenset(getattr(config,"allowed_user_ids",()))
                       & frozenset(getattr(config,"mission_allowed_user_ids",()))
                       & frozenset(getattr(config,"work_allowed_user_ids",())))
        if (provider!="cwa" or getattr(config,"model",None)!="gpt-6-2-thinking"
                or getattr(config,"effort",None)!="high" or not native_owners
                or set(native_aliases)&set(ids)
                or not set(native_aliases).issubset(config.action_auto_projects)):
            raise ValueError("gateway_trusted_native_scope")

    def build(host):
        if host.missions is None or host.events is None or host.missions.journal is not host.events:
            raise ValueError("gateway_journal_unavailable")
        if not set(ids).issubset(set(host.work_projects)&set(host.work_repos)):
            raise ValueError("gateway_project_not_configured")
        selected={alias:(host.work_repos[alias],num) for alias,num in ids.items()}
        if len({repo for repo,_ in selected.values()})!=len(selected):
            raise ValueError("gateway_duplicate_repository")
        # An unselected alias to a selected repository must not bypass routing.
        if any(alias not in selected and repo.casefold() in {
                name.casefold() for name,_ in selected.values()} for alias,repo in host.work_repos.items()):
            raise ValueError("gateway_repository_alias_bypass")
        if not set(native_aliases).issubset(set(host.work_projects)&set(host.work_repos)):
            raise ValueError("gateway_trusted_native_not_configured")
        native_projects={alias:host.work_repos[alias] for alias in native_aliases}
        if (len({v.casefold() for v in native_projects.values()})!=len(native_projects)
                or {v.casefold() for v in native_projects.values()} &
                   {v.casefold() for v,_ in selected.values()}):
            raise ValueError("gateway_trusted_native_repository_overlap")
        roots=[Path(path).resolve() for path in host.work_projects.values()]
        roots.append(Path(__file__).resolve().parent)
        git_path,token=_secret(github_file,roots)
        personality=None
        native_workers=None
        from gateway_cwa import GatewayCwaTransport, BrowserlessHTTPClient
        from agent_relay import ensure_auth_file
        auth_path = Path(config.auth_file).expanduser().resolve()
        if auth_path == git_path:
            raise ValueError("gateway_separate_credentials_required")
        ensure_auth_file(str(auth_path))
        registry = getattr(host, "_collaboration_registry", None)
        def forbidden():
            ids = {config.conversation_id}
            if registry is not None:
                ids.update(registry.registered().values())
            return {x for x in ids if x}
        proposer=GatewayCwaTransport(BrowserlessHTTPClient(auth_file=str(auth_path)),
            host.events,host.control,forbidden=forbidden,
            shutting_down=host._shutdown.is_set)
        if personality_ack=="on":
            from gateway_personality import TrustedPersonality
            personality=TrustedPersonality(BrowserlessHTTPClient(auth_file=str(auth_path)),
                conversation_id=config.conversation_id,owners=owners,chat_id=config.chat_id,
                permitted=host._run_permitted)
        if native_projects:
            from gateway_trusted_workers import TrustedNativeWorkers
            developer_path=Path(getattr(config,"work_developer_auth_file",None) or auth_path).expanduser().resolve()
            if developer_path==git_path:
                raise ValueError("gateway_separate_credentials_required")
            ensure_auth_file(str(developer_path))
            native_workers=TrustedNativeWorkers(
                BrowserlessHTTPClient(auth_file=str(auth_path)),
                BrowserlessHTTPClient(auth_file=str(developer_path)),
                registry,native_projects,native_owners,factory_enabled=native_ack=="factory",
                parallel_clients={lane:BrowserlessHTTPClient(auth_file=str(developer_path))
                    for lane in parallel_lanes}
                    if native_ack=="factory" else {})
        adapter=GitHubMutationAdapter(token,opener=build_opener(ProxyHandler({}),NoRedirect()))
        ledger=GatewayLedger(host.events,host.control)
        from project_commitment_execution import allowed_in_transaction
        from gateway_remote_authority import RemoteAuthority
        remote=RemoteAuthority(host)
        bridge=MissionGateway(host.missions,ledger,local_guard=lambda db,origin,policy,now:
            allowed_in_transaction(db,getattr(host,"project_shared_direction",None),origin,policy,now),
            remote_guard=remote.refresh,agency_enabled=agency_ack=="on")
        return GatewayRuntime(bridge,DeveloperLoop(bridge),adapter,proposer,selected,
                              personality=personality,native_workers=native_workers)
    return build
