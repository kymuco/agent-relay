"""Standalone explicit Native worker route; not a connector sandbox.

Reuse the ordinary Host, existing authenticated clients and durable claims.
No background initiative, natural submission, managed mutation or fallback.
"""
from execution_mode import gateway_mode


def standalone_workers(host):
    from gateway_trusted_workers import TrustedNativeWorkers
    workers = vars(host).get("_standalone_native_workers")
    if (type(workers) is TrustedNativeWorkers
            and vars(host).get("_gateway_runtime") is None
            and vars(host).get("_gateway_cwa_blocked") is False
            and not vars(host).get("_gateway_required_projects", {})):
        return workers
    return None


def factory_from_env(env, config):
    ack = env.get("NATIVE_WORKERS_ACK", "off").strip().lower()
    if ack == "off":
        return None
    if (ack != "on" or env.get("AGENTRELAY_EXECUTION_MODE", "").strip().lower() != "native"
            or gateway_mode(env, work_enabled=config.work_enabled,
                            work_executor=config.work_executor) != "off"):
        raise ValueError("standalone_native_mode_required")
    owners = (config.allowed_user_ids & config.work_allowed_user_ids
              & config.mission_allowed_user_ids)
    if (not config.agent_profile or not config.work_enabled
            or config.work_executor != "github" or config.action_mode != "execute"
            or not config.action_auto_projects or not owners
            or not config.work_github_login or not config.work_ci_verify
            or config.model != "gpt-6-2-thinking" or config.effort != "high"):
        raise ValueError("standalone_native_scope_required")
    if (any(value is True for name, value in vars(config).items()
            if name.startswith("factory_"))
            or config.factory_autonomous_contributions
            or config.collaboration_enabled or config.natural_work_enabled
            or config.mission_execution_enabled or config.mission_cognition_enabled
            or config.project_kernel_enabled or config.project_natural_control):
        raise ValueError("standalone_native_explicit_only")
    # This first slice deliberately supports only remote GitHub and CI.
    from gateway_isolation import validate_profile
    validate_profile(config)

    def build(host):
        from gateway_trusted_workers import TrustedNativeWorkers
        if (vars(host).get("_gateway_runtime") is not None
                or vars(host).get("_gateway_cwa_blocked") is not False
                or vars(host).get("_gateway_required_projects")
                or host.profile_lease is None or host.events is None
                or host.action_claims is None or host._background is None):
            raise ValueError("standalone_native_host_required")
        aliases = config.action_auto_projects
        if not aliases.issubset(set(host.work_projects) & set(host.work_repos)):
            raise ValueError("standalone_native_project_scope")
        projects = {alias: host.work_repos[alias] for alias in sorted(aliases)}
        if len({repo.casefold() for repo in projects.values()}) != len(projects):
            raise ValueError("standalone_native_duplicate_repository")
        background = host._background
        # factory_enabled permits lazy creation of missing durable chat IDs;
        # the standalone admission path below does not enable Factory tasks.
        return TrustedNativeWorkers(background.coordinator, background.developer,
            background.registry, projects, owners, factory_enabled=True)
    return build
