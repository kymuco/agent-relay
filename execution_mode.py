"""Explicit Native Chat selection; no new runtime or authority."""


def gateway_mode(env, *, work_enabled, work_executor):
    """Preserve existing bootstrap defaults unless a preference is supplied.

    Only explicit Native Chat selection is shipped in NCD-01a. Legacy Gateway
    configuration is unchanged. Never override a protected route or treat an
    unsupported preference as permission to fall back. Existing bootstrap and
    journal checks still apply to the returned mode.
    """
    mode = env.get('GATEWAY_MODE', 'off').strip().lower()
    if 'AGENTRELAY_EXECUTION_MODE' not in env:
        return mode
    preference = env['AGENTRELAY_EXECUTION_MODE'].strip().lower()
    if preference != 'native':
        raise ValueError('execution_mode_unavailable')
    if mode != 'off' or env.get('GATEWAY_PROJECTS', '').strip():
        raise ValueError('native_execution_gateway_conflict')
    if work_enabled and work_executor != 'github':
        raise ValueError('native_execution_work_executor_conflict')
    return mode
