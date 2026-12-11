"""Read-only local Factory-09 ledger evidence; never a live acceptance verdict."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time

TABLES = (
    "factory_project_agenda", "factory_project_initiatives",
    "factory_agreement_assessments", "factory_contributions",
    "factory_result_exchange", "factory_result_reviews",
    "factory_result_integrations", "factory_collective_decisions",
    "factory_collective_repairs", "factory_revised_decisions",
)
STATES = set("reported planning_reserved_unknown skipped drafted publication_reserved_unknown observed_open observed_closed model_assessment reserved_unknown review_reserved_unknown review_reported submitted verified ci_failed notification_reserved_unknown assessment_reserved_unknown assessed accepted_observed changes_requested awaiting_votes assessment_incomplete discussion_unresolved passed failed incomplete pending open closed partial observed_window unavailable not_observed".split())
HEX = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
BRANCH = re.compile(r"agentrelay/bot-[0-9]+/(?:mission-)?[0-9a-f]{32}")


def safe_fields(obj):
    """Only allowlisted typed identity/state fields, never arbitrary prose."""
    result = {}
    if not isinstance(obj, dict):
        return result
    for key in ("phase", "status", "publication", "state"):
        if type(obj.get(key)) is str and obj[key] in STATES:
            result[key] = obj[key]
    for key in ("repository_id", "surface_id", "remote_id", "number", "work_id",
                "generation", "reserved_at", "recorded_at", "created_at", "observed_at",
                "publication_at", "updated_at", "account_id", "author_account_id"):
        if type(obj.get(key)) is int and obj[key] >= 0:
            result[key] = obj[key]
    for key in ("sha", "tree", "commit_sha", "default_sha", "snapshot_sha256",
                "grant_sha256", "context_sha256", "revision"):
        if type(obj.get(key)) is str and HEX.fullmatch(obj[key]):
            result[key] = obj[key]
    if type(obj.get("branch")) is str and BRANCH.fullmatch(obj["branch"]):
        result["branch"] = obj["branch"]
    if type(obj.get("parents")) is list and len(obj["parents"]) <= 2 and all(
            type(x) is str and HEX.fullmatch(x) for x in obj["parents"]):
        result["parents"] = obj["parents"]
    for key in ("candidate", "identity", "ci", "binding", "assessment", "result",
                "plan", "issue", "last_observation", "local", "peer", "snapshot", "last_agenda"):
        if isinstance(obj.get(key), dict):
            result[key] = safe_fields(obj[key])
    if type(obj.get("verdict")) is str and obj["verdict"] in ("accept", "revise", "abstain"):
        result["verdict"] = obj["verdict"]
    if isinstance(obj.get("ballots"), dict):
        result["ballots"] = {k: safe_fields(v) for k, v in obj["ballots"].items()
                             if isinstance(k, str) and re.fullmatch(r"[0-9]{1,19}", k)}
    return result


def inspect_db(path, repo, now):
    if not path.is_file():
        raise ValueError("database_missing")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        identity = db.execute("SELECT agent,account FROM natural_identity WHERE slot=1").fetchone()
        rid = db.execute("SELECT remote_id FROM natural_repos WHERE repo=?", (repo,)).fetchone()
        if identity is None or rid is None or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", identity[0]):
            raise ValueError("scope_not_observed")
        scan = db.execute("SELECT status,last_success FROM natural_scans WHERE repo=?", (repo,)).fetchone()
        output = dict(agent=identity[0], account_id=identity[1], repository=repo,
                      repository_id=rid[0], collected_at=now, evidence_type="local_snapshot_not_acceptance",
                      scan_status=scan[0] if scan and scan[0] in STATES else "unknown",
                      last_success=scan[1] if scan else None, records={})
        for table in TABLES:
            args = (repo, rid[0])
            count = db.execute(f"SELECT count(*) FROM {table} WHERE repo=? AND repository_id=?", args).fetchone()[0]
            records = []
            for (raw,) in db.execute(f"SELECT body FROM {table} WHERE repo=? AND repository_id=? ORDER BY rowid DESC LIMIT 32", args):
                raw = raw.encode("utf-8") if isinstance(raw, str) else raw
                records.append(dict(record_sha256=hashlib.sha256(raw).hexdigest(),
                                    **safe_fields(json.loads(raw))))
            output["records"][table] = dict(count=count, truncated=count > 32, latest=records)
        # The new ledger is optional for older runtime snapshots. Report only
        # fixed states, numeric IDs, digests and times, never conversation text.
        for table, id_field, digest_field in (
                ("factory_idle_attention", "remote_id", "revision"),
                ("factory_agreement_attempts", "surface_id", "context_sha256")):
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                                (table,)).fetchone()
            if not exists:
                continue
            args = (repo, rid[0])
            count = db.execute(f"SELECT count(*) FROM {table} WHERE repo=? AND repository_id=?",
                               args).fetchone()[0]
            latest = []
            for item_id, digest, stamp, state in db.execute(
                    f"SELECT {id_field},{digest_field},claimed_at,state FROM {table} "
                    "WHERE repo=? AND repository_id=? ORDER BY claimed_at DESC,rowid DESC LIMIT 32",
                    args):
                if (type(item_id) is int and item_id > 0 and type(digest) is str
                        and HEX.fullmatch(digest) and type(stamp) is int
                        and state in ("claimed","returned","unknown")):
                    latest.append({id_field:item_id,digest_field:digest,
                                   "claimed_at":stamp,"state":state})
            output["records"][table] = dict(count=count,truncated=count>32,latest=latest)
        total, local = db.execute("SELECT count(*),coalesce(sum(CASE WHEN repo=? THEN 1 ELSE 0 END),0) FROM factory_resource_turns WHERE reserved_at>?", (repo, now-86400)).fetchone()
        output["reserved_turns_24h"] = dict(profile=total, repository=local)
        return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--db", type=Path, action="append", required=True)
    args = parser.parse_args()
    repo = args.repository.casefold()
    if not re.fullmatch(r"[a-z0-9_.-]{1,100}/[a-z0-9_.-]{1,100}", repo) or len(args.db) > 2:
        parser.error("invalid repository or database count")
    try:
        result = [inspect_db(path, repo, int(time.time())) for path in args.db]
        if len(result) == 2 and (result[0]["account_id"] == result[1]["account_id"] or
                                 result[0]["repository_id"] != result[1]["repository_id"]):
            raise ValueError("profile_or_repository_identity_mismatch")
    except (OSError, ValueError, TypeError, sqlite3.Error, RecursionError):
        parser.exit(2, "Evidence unavailable or incompatible; no acceptance verdict.\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
