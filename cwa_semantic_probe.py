"""C1.1: standalone, explicitly authorized, non-admissible goal assessment probe.

Reads a terminal mission snapshot via SQLite read-only access. No MissionStore
constructor, scheduler, Telegram API, mission claim, budget debit or completion.
Each explicit --execute invocation permits exactly one CWA send, no replay.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time

from mission_state import MissionStore
from mission_continuation import digest
from mission_goal_state import MAX_GOAL_ATTEMPTS
from mission_goal_evaluation import (
    build_contract, contract_bytes, goal_prompt, goal_prompt_metrics, parse_evaluation,
    GoalEvaluationError, GOAL_ATTACHMENT_FILENAME, MAX_GOAL_ATTACHMENT_BYTES,
    MAX_GOAL_ATTACHMENT_PROMPT_BYTES,
)
from cwa_size_probe import MODEL, EFFORT, error_metadata


class ProbeBlocked(ValueError):
    """Fixed local denial code, never include credentials or arbitrary data."""


def open_read_only(path):
    path = Path(path)
    # Windows resolves short/long names and junctions in temporary paths.
    # The final file must not be a symlink; resolve the existing file for the
    # read-only URI without comparing lexical aliases of its parent directory.
    if not path.is_file() or path.is_symlink():
        raise ProbeBlocked("database_unavailable")
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    try:
        db.execute("PRAGMA query_only=ON")
        return db
    except BaseException:
        db.close()
        raise


def read_snapshot(path, mission_id, agent_id):
    """Same hydration as the Host, no refresh or schema migration."""
    with closing(open_read_only(path)) as db:
        db.execute("BEGIN")
        if db.execute("SELECT agent_id FROM identity WHERE slot=1").fetchone() != (agent_id,):
            raise ProbeBlocked("journal_identity_mismatch")
        row = db.execute(
            "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",
            (mission_id,)).fetchone()
        if row is None:
            raise ProbeBlocked("mission_not_found")
        return MissionStore._with_cognition(db, MissionStore._row(row))


def prepare(mission, expected_digest):
    # This is a diagnostic of already exhausted transport failures, not a
    # third production attempt. Do not alter or fabricate a claimed request.
    a = mission.get("goal_evaluation") or {}
    attempts = mission.get("goal_evaluation_history", []) + [a]
    if (mission.get("status") != "expired" or mission.get("ended_at") is None
            or len(attempts) != MAX_GOAL_ATTEMPTS
            or mission.get("goal_evaluation_used_decisions") != MAX_GOAL_ATTEMPTS
            or any(x.get("state") != "failed" or x.get("reason") != "transport_failed"
                   for x in attempts)):
        raise ProbeBlocked("not_exhausted_transport_failure")
    contract = build_contract(mission)
    if (contract["contract_sha256"] != expected_digest
            or digest({k:v for k,v in contract.items() if k!="contract_sha256"}) != expected_digest
            or any(x.get("request",{}).get("contract_sha256") != expected_digest for x in attempts)):
        raise ProbeBlocked("contract_identity_mismatch")
    payload = contract_bytes(contract)
    prompt = goal_prompt(mission, contract=contract, attachment=True)
    meta = goal_prompt_metrics(mission, contract=contract, prompt=prompt, attachment=True)
    if len(payload)>MAX_GOAL_ATTACHMENT_BYTES or meta["prompt_bytes"]>MAX_GOAL_ATTACHMENT_PROMPT_BYTES:
        raise ProbeBlocked("transport_limit")
    plan = dict(probe="C1.1", mission_id=mission["mission_id"], mission_status=mission["status"],
                contract_sha256=expected_digest, manifest_sha256=contract["manifest_sha256"],
                attachment_sha256=meta["attachment_sha256"], attachment_bytes=len(payload),
                prompt_sha256=meta["prompt_sha256"], prompt_bytes=meta["prompt_bytes"],
                evidence_count=meta["evidence_count"], criteria_count=len(contract["criteria"]),
                historical_attempts=len(attempts), historical_used_decisions=mission["used_decisions"],
                production_admissible=False, execution_authorized=False,
                formal_finish_authorized=False, semantic_verdict="manual_review_required")
    return contract, payload, prompt, plan


def run_probe(mission, expected_digest, *, client=None, forbidden_ids=(), emit=print):
    contract, payload, prompt, plan = prepare(mission, expected_digest)
    if client is None:
        emit(dict(event="planned", **plan))
        return 0
    emit(dict(event="dispatch", **plan))
    started = time.monotonic()
    result = dict(plan)
    try:
        with tempfile.TemporaryDirectory(prefix="agentrelay-semantic-") as td:
            path = Path(td)/GOAL_ATTACHMENT_FILENAME
            path.write_bytes(payload)
            response = client.send(prompt, model=MODEL, reasoning_effort=EFFORT,
                                   conversation=None, temporary=False, verify_final_text=True,
                                   media=[path])
    except Exception as exc:
        result.update(status="transport_failed", **error_metadata(exc))
    else:
        cid = getattr(getattr(response,"conversation",None),"conversation_id",None)
        if not isinstance(cid,str) or not cid.strip() or cid in forbidden_ids:
            result.update(status="identity_failed", submission_state="unknown_no_replay")
        else:
            try:
                assessment = parse_evaluation(getattr(response,"text",None),mission)
            except GoalEvaluationError as exc:
                # Parser owns a fixed set of diagnostic strings. Never print raw text.
                result.update(status="assessment_rejected", reason=str(exc))
            else:
                catalog = {x["evidence_id"]:x for x in contract["evidence"]}
                originals = {x["criterion_id"]:x["text"] for x in contract["criteria"]}
                result.update(status="structural_pass", counts=assessment["counts"],
                              evaluation_sha256=assessment["evaluation_sha256"],
                              criteria=[dict(criterion_id=x["criterion_id"],
                                  original=originals[x["criterion_id"]], status=x["status"],
                                  reason=x["reason"], evidence=[dict(evidence_id=ref,
                                      kind=catalog[ref]["kind"],state=catalog[ref]["state"])
                                      for ref in x["evidence_ids"]]) for x in assessment["criteria"]])
    result["elapsed_seconds"] = round(time.monotonic()-started,3)
    emit(dict(event="result", **result))
    return 0 if result["status"]=="structural_pass" else 1


def configured_snapshot(config, mission_id):
    """Bind local operator's selected profile, bot, group and mission owner."""
    from agent_profile import profile_directory
    from github_work import ChatRegistry, parse_repositories
    if (not config.agent_profile or not config.work_enabled or config.work_executor!="github"
            or not config.mission_cognition_enabled or not config.mission_cognition_ack
            or not config.mission_goal_attachment):
        raise ProbeBlocked("profile_or_read_only_opt_in_required")
    prefix, sep, _ = config.telegram_token.partition(":")
    if not sep or not re.fullmatch(r"[0-9]+",prefix):
        raise ProbeBlocked("bot_identity_unavailable")
    directory=profile_directory(config.agent_profile)
    with closing(open_read_only(directory.parent/"ownership.sqlite3")) as db:
        if db.execute("SELECT bot_id,chat_id FROM profiles WHERE profile=?",
                      (config.agent_profile,)).fetchone()!=(int(prefix),config.chat_id):
            raise ProbeBlocked("profile_identity_mismatch")
        retained=dict(db.execute("SELECT lane,conversation_id FROM conversations WHERE profile=?",
                                 (config.agent_profile,)).fetchall())
        if retained.get("main")!=config.conversation_id:
            raise ProbeBlocked("main_identity_mismatch")
        forbidden={row[0] for row in db.execute("SELECT conversation_id FROM conversations")}
    del retained["main"]
    registry=ChatRegistry(config.work_chat_state_file, main_id=config.conversation_id,
                          retained_lanes=retained)
    forbidden.update(registry.ids.values())
    forbidden.add(config.conversation_id)
    m=read_snapshot(str(config.work_state_file)+".events.sqlite3",mission_id,"bot-"+str(int(prefix)))
    if (m["chat_id"]!=config.chat_id or m["owner_user_id"] not in config.mission_allowed_user_ids
            or m["owner_user_id"] not in config.allowed_user_ids
            or m["owner_user_id"] not in config.work_allowed_user_ids
            or parse_repositories(config.work_repos).get(m["project"])!=m["repository"]):
        raise ProbeBlocked("mission_owner_or_project_mismatch")
    return m,forbidden


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mission-id",required=True)
    parser.add_argument("--contract-sha256",required=True)
    parser.add_argument("--execute",action="store_true",
                        help="Authorize one retained attachment/model call; result is never admissible")
    args=parser.parse_args(argv)
    if not re.fullmatch(r"[0-9a-f]{32}",args.mission_id) or not re.fullmatch(r"[0-9a-f]{64}",args.contract_sha256):
        parser.error("Exact lowercase mission ID and contract SHA-256 required")

    def emit(row):
        print(json.dumps(row,ensure_ascii=True,separators=(",",":")),flush=True)

    logging.disable(logging.CRITICAL)
    os.chdir(Path(__file__).resolve().parent)
    lease=None
    try:
        from agent_relay import Config,ensure_auth_file
        from agent_profile import ProfileLease,profile_directory
        config=Config.from_env()
        if not config.agent_profile:
            raise ProbeBlocked("named_profile_required")
        # Exclude the running relay for the whole observation. This lock is
        # not a mission record; no Host state objects are initialized.
        lease=ProfileLease(profile_directory(config.agent_profile))
        mission,forbidden=configured_snapshot(config,args.mission_id)
        prepare(mission,args.contract_sha256)
        client=None
        if args.execute:
            ensure_auth_file(config.auth_file)
            from chatgpt_web_adapter import BrowserlessHTTPClient
            client=BrowserlessHTTPClient(auth_file=config.auth_file)
        return run_probe(mission,args.contract_sha256,client=client,
                         forbidden_ids=forbidden,emit=emit)
    except ProbeBlocked as exc:
        emit(dict(event="blocked",reason=str(exc)))
        return 2
    except KeyboardInterrupt:
        emit(dict(event="interrupted",submission_state="unknown_no_replay"))
        return 130
    except Exception:
        emit(dict(event="blocked",reason="local_configuration_or_snapshot_error"))
        return 2
    finally:
        if lease is not None:
            lease.close()


if __name__=="__main__":
    raise SystemExit(main())
