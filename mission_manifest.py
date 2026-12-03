"""NA-07.6.5.4: deterministic evidence manifest, never completion authority.

A projection of the persisted Host snapshot. No new database, network, model,
worker, clock read, or mutation. Digests are content identities, not signatures.
"""
from __future__ import annotations

import re

from mission_continuation import digest
from mission_regression import candidates, GROUPS, CHANGES
from mission_snapshot import candidate as snapshot_candidate
from mission_verification import verification_history


def _digest_valid(value):
    return isinstance(value,str) and re.fullmatch(r"[0-9a-f]{64}",value) is not None


def _comparison_valid(o):
    if not isinstance(o,dict) or o.get("classification")!="path_heuristic_v1":
        return False
    if not all(_digest_valid(o.get(k)) for k in ("parent_leaves_sha256","commit_leaves_sha256")):
        return False
    groups=o.get("groups")
    if not isinstance(groups,dict) or set(groups)!=set(GROUPS):
        return False
    totals={k:0 for k in CHANGES}
    for g in groups.values():
        if not isinstance(g,dict) or not _digest_valid(g.get("comparison_sha256")):
            return False
        c=g.get("counts")
        if (not isinstance(c,dict) or set(c)!=set(CHANGES)
                or any(type(v) is not int or v<0 for v in c.values())):
            return False
        for k,v in c.items():
            totals[k]+=v
    return (o.get("parent_leaf_count")==totals["modified"]+totals["removed"]+totals["unchanged"]
            and o.get("commit_leaf_count")==totals["modified"]+totals["added"]+totals["unchanged"])


def build_manifest(mission):
    if not mission:
        return None
    ledger=mission.get("task_ledger",[])
    integration=mission.get("integration") or {}
    gaps=[]
    conflicts=[]
    limitations=["historical_observations_only","no_source_semantic_validation",
                 "path_heuristic_classification","no_live_head_lock","no_goal_certification"]
    def issue(target,code,no=None):
        entry=dict(code=code,task_no=no)
        if entry not in target:
            target.append(entry)

    # These candidate helpers normally check active status for acquisition.
    # Here we reuse only their structural identity checks on a copy, including
    # expired/revoked history. Never pass this copy to an admission or executor.
    structural={**mission,"status":"active"}
    eligible=bool(ledger and integration and all(k in mission for k in
        ("mission_id","agent_id","generation","repository","project","integration_branch")))
    cps=candidates(structural) if eligible else []
    expected={cp["task_no"]:cp for cp in cps}
    final_cp=snapshot_candidate(structural) if eligible else None
    if not final_cp:
        issue(gaps,"complete_verified_lineage_unavailable")
    history=verification_history(mission)
    reg_by={}
    for row in mission.get("regression_evidence",[]):
        cp=row["request"]
        n=cp["task_no"]
        if n in reg_by:
            issue(conflicts,"duplicate_regression",n)
        reg_by[n]=row
    comparisons={}
    rows=[]
    for t,v in zip(ledger,history):
        n=t["task_no"]
        cp=expected.get(n)
        outer=t.get("result")
        o=v["observations"][-1]
        result_hash=digest(outer) if isinstance(outer,dict) else None
        if not cp:
            issue(gaps,"verified_task_lineage_unavailable",n)
        if o["commit_sha"] is not None and cp and o["commit_sha"]!=cp["commit_sha"]:
            issue(conflicts,"verification_commit_mismatch",n)
        if o["state"]=="unknown":
            issue(gaps,"host_result_unavailable",n)
        if o["result_sha256"]!=result_hash:
            issue(conflicts,"verification_result_digest_mismatch",n)
        reg=reg_by.get(n)
        reg_ref=None
        if not reg:
            issue(gaps,"regression_not_observed",n)
        else:
            req,obs=reg["request"],reg.get("observation")
            reg_ref=dict(state=reg["state"],reason=reg.get("reason"),
                request_sha256=digest(req),observation_sha256=reg.get("observation_sha256"))
            if cp is None:
                issue(gaps,"regression_lineage_unavailable",n)
            elif req!=cp:
                issue(conflicts,"regression_checkpoint_mismatch",n)
            if reg["state"]!="observed" or obs is None:
                issue(gaps,"regression_not_observed",n)
            elif digest(obs)!=reg.get("observation_sha256") or not _comparison_valid(obs):
                issue(conflicts,"regression_observation_invalid",n)
            elif cp and req==cp:
                comparisons[n]=obs
        local=o["local"] or {}
        ci=o["ci"] or {}
        rows.append(dict(task_no=n,work_id=t.get("work_id"),event_id=t.get("event_id"),
            parent_sha=t.get("base_sha"),commit_sha=cp["commit_sha"] if cp else None,
            lineage_verified=cp is not None,work_status=t.get("work_status"),
            result_sha256=result_hash,review_sha256=digest(t["review"]) if t.get("review") else None,
            verification=dict(source=o["source"],provenance=o["provenance"],commit_sha=o["commit_sha"],
                local_status=local.get("status","unknown"),tests_run=local.get("tests_run"),
                ci_status=ci.get("status","unknown"),plan=o["plan"],
                history_sha256=digest(v["observations"]),recovery_sha256=digest(v["recovery_attempts"]),
                artifact_metadata=o["artifact_metadata"],artifacts_sha256=digest(o["artifacts"])),
            regression=reg_ref))
    for n in sorted(reg_by):
        if not any(t["task_no"]==n for t in ledger):
            issue(conflicts,"orphan_regression",n)
    for n,obs in sorted(comparisons.items()):
        prior=comparisons.get(n-1)
        if prior and prior["commit_leaves_sha256"]!=obs["parent_leaves_sha256"]:
            issue(conflicts,"regression_tree_discontinuity",n)

    latest=rows[-1] if rows else None
    last_v=history[-1] if history else None
    if latest:
        v=latest["verification"]
        plan=v["plan"] or {}
        route=plan.get("route")
        effective_local=last_v["observations"][-1]["local"]
        if (route in ("local","hybrid") and plan.get("admission")=="admitted"
                and effective_local and effective_local["preset"]!=plan.get("preset")):
            issue(conflicts,"latest_local_preset_mismatch",latest["task_no"])
        if plan.get("admission")=="denied":
            issue(gaps,"latest_verification_denied",latest["task_no"])
        elif route in ("local","cloud","hybrid") and plan.get("admission")=="admitted":
            if route in ("local","hybrid") and v["local_status"]!="passed":
                issue(gaps,"latest_local_not_passed",latest["task_no"])
            if route in ("cloud","hybrid") and v["ci_status"]!="passed":
                issue(gaps,"latest_ci_not_passed",latest["task_no"])
        else:
            issue(gaps,"latest_verification_plan_not_executed_or_unknown",latest["task_no"])
        if v["local_status"]=="unknown":
            limitations.append("latest_local_unknown")
        if v["ci_status"]=="unknown":
            limitations.append("latest_ci_unknown")
        if v["artifact_metadata"]=="unknown":
            limitations.append("latest_artifact_metadata_unknown")
        for a in last_v["required_repository_artifacts"]:
            if a["state"]!="available":
                issue(gaps,"latest_required_repository_artifact_unavailable",latest["task_no"])
        if any(a["required"] and a["status"]!="available"
               for a in last_v["observations"][-1]["artifacts"]):
            issue(gaps,"latest_required_artifact_unavailable",latest["task_no"])
    else:
        issue(gaps,"no_task_results")

    snapshot_ref=None
    snapshots=mission.get("project_snapshots",[])
    # Only a snapshot of the latest task can support its final tree. Older
    # observations remain referenced by the separate historical digest.
    if snapshots:
        row=snapshots[-1]
        req=row["request"]
        n=req["task_no"]
        obs=row.get("observation")
        snapshot_ref=dict(task_no=n,state=row["state"],reason=row.get("reason"),
            request_sha256=digest(req),observation_sha256=row.get("observation_sha256"),
            head_state=(obs or {}).get("head_state"),commit_sha=req["commit_sha"],
            matches_latest_checkpoint=bool(final_cp and req==final_cp),
            history_sha256=digest(snapshots))
        if final_cp and n==final_cp["task_no"] and req!=final_cp:
            issue(conflicts,"snapshot_checkpoint_mismatch",n)
        if not snapshot_ref["matches_latest_checkpoint"]:
            issue(gaps,"latest_snapshot_unavailable_or_stale")
        elif row["state"]!="observed" or obs is None:
            issue(gaps,"latest_snapshot_not_observed",n)
        elif digest(obs)!=row.get("observation_sha256"):
            issue(conflicts,"snapshot_observation_digest_mismatch",n)
        elif obs.get("head_state") in ("mismatch","changed_during_read"):
            issue(conflicts,"snapshot_remote_head_mismatch",n)
        elif (obs.get("head_state")!="matched_at_both_reads"
                or obs.get("head_before")!=req["commit_sha"] or obs.get("head_after")!=req["commit_sha"]
                or not _comparison_valid(obs.get("comparison"))):
            issue(conflicts,"snapshot_observation_invalid",n)
        else:
            comparison=obs["comparison"]
            first=comparisons.get(1)
            last=comparisons.get(n)
            if first and first["parent_leaves_sha256"]!=comparison["parent_leaves_sha256"]:
                issue(conflicts,"snapshot_base_tree_digest_mismatch",n)
            if last and last["commit_leaves_sha256"]!=comparison["commit_leaves_sha256"]:
                issue(conflicts,"snapshot_final_tree_digest_mismatch",n)
            expected_artifacts=req["required_artifacts"]
            actual=obs.get("required_artifacts",[])
            if ([a["path"] for a in actual]!=[a["path"] for a in expected_artifacts]
                    or any(a.get("recorded_blob")!=e["recorded_blob"] for a,e in zip(actual,expected_artifacts))):
                issue(conflicts,"snapshot_artifact_set_mismatch",n)
            else:
                for a in actual:
                    state=a["state"]
                    if state=="matches" and (not a["recorded_blob"] or a["git_blob_sha"]!=a["recorded_blob"]):
                        issue(conflicts,"snapshot_artifact_identity_mismatch",n)
                    elif state=="differs":
                        issue(conflicts,"snapshot_artifact_identity_mismatch",n)
                    elif state!="matches":
                        issue(gaps,"snapshot_artifact_not_confirmed",n)
    else:
        issue(gaps,"latest_snapshot_not_observed")

    manifest=dict(schema_version=1,mission_id=mission.get("mission_id"),
        generation=mission.get("generation"),repository=mission.get("repository"),
        branch=integration.get("branch"),goal=mission.get("goal"),criteria=mission.get("criteria",[]),
        intent_sha256=digest({"goal":mission.get("goal"),"criteria":mission.get("criteria",[])}),
        base_sha=integration.get("initial_base_sha"),recorded_head_sha=integration.get("head_sha"),
        lineage_sha256=digest(cps),ledger_sha256=digest(ledger),tasks=rows,snapshot=snapshot_ref,
        consistency="conflict" if conflicts else "consistent",
        coverage="incomplete" if gaps else "observed",
        conflicts=conflicts,gaps=gaps,limitations=limitations,
        goal_evaluated=False,execution_authorized=False)
    if mission.get("semantic_repair"):
        manifest["semantic_repair"]=mission["semantic_repair"]
    return {**manifest,"manifest_sha256":digest(manifest)}


def compact_manifest(mission):
    m=build_manifest(mission)
    if m is None:
        return None
    # Full goal, criteria and history already accompany the cognition context.
    return {k:m[k] for k in ("schema_version","manifest_sha256","intent_sha256","ledger_sha256",
        "lineage_sha256","recorded_head_sha","consistency","coverage","conflicts","gaps","limitations",
        "goal_evaluated","execution_authorized")}


def manifest_status(mission):
    m=build_manifest(mission)
    if m is None:
        return "Миссий пока нет."
    lines=["Accumulated Evidence Manifest · v1 · Host records",
        f"Consistency: {m['consistency']} · coverage: {m['coverage']}",
        f"Tasks: {len(m['tasks'])} · verified lineage: {sum(t['lineage_verified'] for t in m['tasks'])}",
        f"Base: {m['base_sha'] or '-'}",f"Recorded HEAD: {m['recorded_head_sha'] or '-'}",
        f"Criteria: {len(m['criteria'])} · goal evaluated: no"]
    for t in m["tasks"][:30]:
        v=t["verification"]
        r=t["regression"] or {}
        lines.append(f"Task {t['task_no']} · {(t['commit_sha'] or '-')[:7]} · local: {v['local_status']} · CI: {v['ci_status']} · regression: {r.get('state','unknown')}")
    s=m["snapshot"] or {}
    lines.append(f"Snapshot: {s.get('state','unknown')} · {s.get('head_state') or '-'}")
    lines.append(f"Conflicts: {len(m['conflicts'])} · gaps: {len(m['gaps'])}")
    for key in ("conflicts","gaps"):
        for i in m[key][:8]:
            lines.append(f"  {key}: {i['code']}"+(f" · task {i['task_no']}" if i["task_no"] else ""))
    lines.append("Limitations: "+", ".join(m["limitations"]))
    lines.append("Manifest digest: "+m["manifest_sha256"])
    lines.append("Не подтверждает текущий HEAD, семантику кода или достижение цели. Исполнение не разрешено.")
    # Keep identity and limitations even if a long mission exceeds chat size.
    msg="\n".join(lines)
    if len(msg)>3900:
        msg="\n".join(lines[:6]+["… подробная история: /mission ledger, regression, verification, snapshot"]+lines[-3:])
    return msg
