"""NA-07.5.1: deterministic preview, never a dispatch ticket."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Mapping

from capability_registry import BY_ACTION
from mission_cognition import parse_decision
from mission_authority import valid as worker_authority_valid


@dataclass(frozen=True)
class AdmissionFacts:
    runtime_ready: bool
    worker_busy: bool
    work: Mapping[str, Any] | None


def evaluate_admission(mission: dict, decision: Any, facts: AdmissionFacts) -> dict | None:
    """None means temporary busy. All other results are non-executable audit facts.

    Called only after the Host refreshes the exact live mission and generation.
    Task text is an untrusted proposed instruction, not a semantic sandbox.
    """
    def result(outcome, reason, **extra):
        return {"schema_version": 1, "mission_id": mission["mission_id"],
                "outcome": outcome, "reason": reason, "execution_enabled": False, **extra}

    if mission.get("admission_preview") is not True or mission.get("status") != "active":
        return result("deny", "mission_not_preview_enabled")
    if not facts.runtime_ready or facts.work is None:
        return result("deny", "executor_unavailable")
    if (mission.get("scope") != "isolated_branches_only"
            or mission.get("merge_allowed") is not False
            or mission.get("peer_delegation_allowed") is not False):
        return result("deny", "unsupported_scope")
    if not worker_authority_valid(mission):
        return result("deny", "mission_worker_authority_invalid")
    try:
        normalized = parse_decision(json.dumps(decision, ensure_ascii=False))
    except (TypeError, ValueError):
        return result("deny", "invalid_decision")
    if normalized["action"] != "propose_task":
        return result("ignore", "not_a_task_proposal")
    if (mission["used_decisions"] < 1 or mission["used_decisions"] > mission["max_decisions"]
            or mission["used_tasks"] >= mission["max_tasks"]
            or mission["used_worker_turns"] >= mission["max_worker_turns"]):
        return result("deny", "budget_exhausted")
    args = {"project": mission["project"], "task": normalized["task"], "delegation": "direct"}
    cap = BY_ACTION["start_work"]
    if not cap.supported("github", runtime_ready=True) or not cap.valid_arguments(args):
        return result("deny", "invalid_capability_arguments")
    if facts.worker_busy or facts.work.get("status") in ("queued", "running"):
        return None
    identity = {"mission_id": mission["mission_id"], "agent_id": mission["agent_id"],
                "generation": mission["generation"], "repository": mission["repository"],
                "expires_at": mission["expires_at"], "arguments": args}
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False,
                                       separators=(",", ":")).encode("utf-8")).hexdigest()
    return result("eligible_preview", "configured_isolated_branch_policy",
                  capability=cap.id, repository=mission["repository"],
                  project=mission["project"], delegation="direct", proposal_sha256=digest)
