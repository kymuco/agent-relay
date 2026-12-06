"""CR-04: explicit native CWA profiles, not Gateway authority.

Temporary decisions have stream-only evidence. Never use this adapter as a
protected Gateway transport or as a fallback for a persistent developer.
"""
from __future__ import annotations

from cwa_decision_receipts import StreamDecision, render_prompt

HIGH_MODELS = frozenset({"gpt-6", "gpt-6-2-thinking"})
DECISION_MODEL = "gpt-6-2"
DECISION_PURPOSE = "collaboration.dynamic_negotiation"
DECISION_MODES = frozenset({"legacy", "temporary-instant"})
MAX_DECISION_TEXT = 16000


def validate_high(model, effort):
    if model not in HIGH_MODELS or effort != "high":
        raise ValueError("CWA persistent lanes are pinned to GPT-6 or GPT-6.2 High")
    return model, effort


def validate_decision_mode(mode):
    if mode not in DECISION_MODES:
        raise ValueError("CWA_DECISION_MODE must be legacy or temporary-instant")
    return mode


def resolve_env_profile(env):
    """Resolve cognitive mode only; never grant project/mission/tool authority.

    Unset/custom preserves the existing explicit environment contract. The
    durable-native preset is opt-in and cannot coexist with Gateway mode.
    Explicit values must match the preset, rather than be silently ignored.
    """
    from project_cognitive_runtime import mode as validate_durable
    profile = env.get("CWA_COGNITION_PROFILE", "custom").strip().lower()
    if profile not in ("custom", "durable-native", "protected-cwa"):
        raise ValueError("CWA_COGNITION_PROFILE must be custom, durable-native or protected-cwa")
    if profile == "protected-cwa" and (
            env.get("GATEWAY_MODE", "off").strip().lower() != "experimental"
            or env.get("GATEWAY_MODEL_PROVIDER", "").strip() != "cwa"):
        raise ValueError("protected-cwa requires experimental CWA Gateway")
    defaults = {
        "CWA_MODEL": ("model", "gpt-6", "gpt-6-2-thinking"),
        "CWA_REASONING_EFFORT": ("effort", "high", "high"),
        "CWA_DECISION_MODE": ("cwa_decision_mode", "legacy", "temporary-instant"),
        "CWA_PROJECT_COGNITION_MODE": ("cwa_project_cognition_mode", "legacy", "durable-high"),
        "CWA_GOAL_COGNITION_MODE": ("cwa_goal_cognition_mode", "legacy", "durable-high"),
        "CWA_MISSION_COGNITION_MODE": ("cwa_mission_cognition_mode", "legacy", "durable-high"),
        "CWA_COLLABORATION_COGNITION_MODE": ("cwa_collaboration_cognition_mode", "legacy", "durable-high"),
    }
    if profile == "durable-native" and env.get("GATEWAY_MODE", "off").strip().lower() != "off":
        raise ValueError("durable-native cannot be combined with GATEWAY_MODE")
    result = {}
    for name, (field, legacy, durable) in defaults.items():
        if profile == "durable-native":
            if name in env and env[name].strip().lower() != durable:
                raise ValueError("durable-native conflicts with " + name)
            result[field] = durable
        elif profile == "protected-cwa":
            # Gateway owns its temporary routes; never enable the Native
            # persistent cognition adapters inside the protected profile.
            target = durable if field in ("model", "effort") else legacy
            if name in env and env[name].strip().lower() != target:
                raise ValueError("protected-cwa conflicts with " + name)
            result[field] = target
        else:
            value = env.get(name, legacy).strip().lower()
            if field in ("model", "effort"):
                value = value or legacy
            result[field] = value
    validate_high(result["model"], result["effort"])
    validate_decision_mode(result["cwa_decision_mode"])
    for field in ("cwa_project_cognition_mode", "cwa_goal_cognition_mode",
                  "cwa_mission_cognition_mode", "cwa_collaboration_cognition_mode"):
        validate_durable(result[field])
    return result


def temporary_decision(client, prompt, params):
    """One new temporary Instant turn, with bounded stream-only admission.

    The caller owns permission, decision parsing, identity and publication.
    This cannot attest connector isolation or canonical conversation finality.
    A failed send is never retried here.
    """
    if (client is None or set(params) != {
            "conversation", "temporary", "verify_final_text", "on_dispatch_identity"}
            or params["conversation"] is not None
            or params["temporary"] is not False
            or params["verify_final_text"] is not True
            or not callable(params["on_dispatch_identity"])):
        raise ValueError("cwa_decision_context_denied")

    chunks = []
    length = 0
    done = False
    uncertain = False

    def token(value):
        nonlocal length, uncertain
        if not isinstance(value, str) or done:
            uncertain = True
            return
        length += len(value)
        if length > MAX_DECISION_TEXT:
            uncertain = True
        elif value:
            chunks.append(value)

    def event(value):
        nonlocal done, uncertain
        if not isinstance(value, dict):
            uncertain = True
            return
        kind = value.get("type")
        if kind == "raw_sse_done":
            if done:
                uncertain = True
            done = True
        elif isinstance(kind, str) and (
                kind.startswith("stream_handoff")
                or kind.startswith("stream_recovery")):
            uncertain = True

    result = client.send(
        render_prompt(prompt),
        model=DECISION_MODEL, reasoning_effort=None, temporary=True,
        conversation=None, on_token=token, on_event=event,
        on_dispatch_identity=params["on_dispatch_identity"],
    )
    request = getattr(result, "request", None)
    identity = getattr(result, "conversation", None)
    cid = getattr(identity, "conversation_id", None)
    text = getattr(result, "text", None)
    if (uncertain or not done or not isinstance(text, str)
            or not text.strip() or len(text) > MAX_DECISION_TEXT
            or text != "".join(chunks)
            or not isinstance(cid, str) or not 1 <= len(cid) <= 200
            or not isinstance(getattr(identity, "message_id", None), str)
            or not identity.message_id
            or getattr(identity, "finish_reason", None) != "stop"
            or request is None
            or getattr(request, "requested_model", None) != DECISION_MODEL
            or getattr(request, "sent_model", None) != DECISION_MODEL
            or getattr(request, "observed_model", None) != DECISION_MODEL
            or request.sent_reasoning_effort is not None
            or request.observed_reasoning_effort is not None
            or getattr(request, "temporary", None) is not True
            or getattr(request, "is_continuation", None) is not False
            or getattr(request, "conversation_id", None) != cid
            or getattr(request, "handoff_recovery_mode", None)):
        raise ValueError("cwa_decision_stream_unverified")
    return StreamDecision.from_admitted_stream(result, prompt)
