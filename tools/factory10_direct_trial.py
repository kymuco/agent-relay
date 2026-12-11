"""Factory-10.1a: prepare one controlled explicit direct-work baseline.

No task submission, credential output, state reset or authority migration.
Default is preflight only. --launch runs the existing Host in the foreground.
Stop both Hosts before using this tool. The old negotiation fixture is reused
at the unchanged root, so this is a warm comparison, not an independent repeat.
"""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

PROFILE = "ragna-gateway-test"
REPOSITORY = "kymuco/factory-live-09"
BASELINE = "64aa5cb469373b9cc83bedab6eeb5800563029e4"
ALIAS = "live09"
SAFE_IDLE = {"idle", "completed", "failed", "stopped"}

FACTORY_FLAGS = (
    "NATIVE_CHAT_ACTIVITY", "IDLE_ATTENTION", "IDLE_NATIVE_RESPONSE",
    "PROJECT_AWARENESS", "PROACTIVE_ASSISTANCE", "SHARED_AGREEMENT",
    "DISTRIBUTED_DEVELOPMENT", "RESULT_EXCHANGE", "RESULT_INTEGRATION",
    "COLLECTIVE_DECISIONS", "COLLECTIVE_REVISION", "PROJECT_OWNERSHIP",
    "PROJECT_INITIATIVES", "RESOURCE_MANAGEMENT", "RECOVERY",
    "CONTINUATION", "CONTINUOUS",
)
COLLABORATION_FLAGS = (
    "ENABLED", "NATURAL_DIALOGUE", "PROJECT_INITIATIVE", "DYNAMIC_NEGOTIATION",
    "DYNAMIC_NATIVE", "DYNAMIC_SOURCE_REVIEW", "DYNAMIC_OBJECTIVE_ASSESSMENT",
    "DYNAMIC_OBJECTIVE_COMPLETION", "DYNAMIC_MULTIPLE_OBJECTIVES",
    "DYNAMIC_PRIORITY_ATTENTION", "CROSS_LANE_ATTENTION", "COGNITION",
    "AUTO_JOIN", "SHARED_WORK", "SHARED_INTEGRATION", "SHARED_REVISION",
    "FACTORY_REVIEW_OBSERVE", "FACTORY_CONTEXTUAL_ACK",
)
PROJECT_FLAGS = (
    "AGENCY_RUNTIME", "AGENCY_SETTLEMENT", "AGENCY", "NATURAL_CONTROL_ACK",
    "SHARED_DIRECTION", "SHARED_DIRECTION_OBSERVE", "SHARED_DIRECTION_PUBLISH",
    "DIRECTION_COGNITION", "PLANNING", "CONSOLIDATION", "INTENT_COGNITION",
)


def require(condition, code):
    if not condition:
        raise ValueError(code)


def read_env(path):
    """Same simple assignment semantics as the Host (first value wins)."""
    result = {}
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
            result.setdefault(key, value.strip().strip('"').strip("'"))
    return result


def append_mapping(raw, alias, value):
    entries = [item.strip() for item in raw.split(";") if item.strip()]
    keys = set()
    for item in entries:
        key, sep, old = item.partition("=")
        require(bool(sep and key and old) and key not in keys, "mapping_invalid")
        keys.add(key)
        if key == alias:
            require(old == value, "existing_live09_mapping_conflict")
    if alias not in keys:
        require(";" not in value, "mapping_invalid")
        entries.append(alias + "=" + value)
    return ";".join(entries)


def readonly(path):
    require(path.is_file() and not path.is_symlink(), "journal_unavailable")
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)


def check_state(root, config):
    profiles = root / ".agent-relay-profiles"
    directory = profiles / PROFILE
    with closing(readonly(profiles / "ownership.sqlite3")) as db:
        identity = db.execute("SELECT bot_id,chat_id FROM profiles WHERE profile=?",
                              (PROFILE,)).fetchone()
        row = db.execute("SELECT conversation_id FROM conversations WHERE profile=? AND lane='main'",
                         (PROFILE,)).fetchone()
        require(identity == (8502520393, int(config["TELEGRAM_CHAT_ID"])),
                "profile_identity_mismatch")
        require(row is not None and re.fullmatch(r"[0-9a-fA-F-]{36}", row[0]),
                "registered_main_missing")
    work = directory / "work.json"
    require(work.is_file() and not work.is_symlink(), "work_state_missing")
    saved = json.loads(work.read_text(encoding="utf-8"))
    require(type(saved.get("id")) is int and saved.get("status") in SAFE_IDLE,
            "prior_work_requires_resolution")
    with closing(readonly(directory / "work.json.events.sqlite3")) as db:
        require(db.execute("SELECT 1 FROM missions WHERE status='active' LIMIT 1").fetchone()
                is None, "active_mission_present")
    return row[0], saved["id"]


def git(workspace, *args):
    out = subprocess.run(["git", "-C", str(workspace), *args],
                         check=True, capture_output=True, text=True, timeout=30)
    return out.stdout.strip()


def check_fixture(workspace):
    require(workspace.is_dir(), "fixture_checkout_missing")
    require(git(workspace, "config", "--get", "remote.origin.url") in (
        "https://github.com/" + REPOSITORY,
        "https://github.com/" + REPOSITORY + ".git"), "fixture_origin_mismatch")
    require(git(workspace, "rev-parse", "HEAD") == BASELINE, "fixture_head_changed")
    require(not git(workspace, "status", "--porcelain"), "fixture_dirty")
    require(git(workspace, "ls-remote", "--heads", "origin") ==
            BASELINE + "\trefs/heads/main", "remote_fixture_not_pristine")


def child_environment(root, parent, config, conversation_id):
    workspace = root.parent / "factory-live-09"
    require(config.get("AGENT_PROFILE") == PROFILE
            and config.get("WORK_GITHUB_LOGIN", "").casefold() == "kymuco",
            "profile_configuration_mismatch")
    require(config.get("GATEWAY_PROJECTS") == "demo=1484487726",
            "protected_route_changed")
    require(config.get("GATEWAY_MODE") == "experimental"
            and config.get("GATEWAY_TRUSTED_NATIVE_ACK") == "factory"
            and config.get("ACTION_MODE") == "execute"
            and config.get("WORK_CI_VERIFY") == "on"
            and config.get("WORK_EXECUTOR") == "github",
            "expected_verified_native_route_missing")
    known = set(config)
    for name in (".env.example", ".env.gateway-silverwolf"):
        path = root / name
        if path.is_file():
            known.update(read_env(path))
    env = {k: v for k, v in parent.items()
           if k.upper() not in known and not k.upper().startswith(
               ("CWA_", "FACTORY_", "COLLABORATION_", "PROJECT_", "GATEWAY_",
                "WORK_", "MISSION_", "ACTION_", "TELEGRAM_", "AGENTRELAY_"))}
    env.update(config)
    env.update({
        "AGENTRELAY_ENV_FILE": ".env.gateway-ragna",
        "CWA_CONVERSATION_ID": conversation_id,
        "WORK_PROJECTS": append_mapping(config.get("WORK_PROJECTS", ""), ALIAS, str(workspace)),
        "WORK_REPOS": append_mapping(config.get("WORK_REPOS", ""), ALIAS, REPOSITORY),
        "ACTION_AUTO_PROJECTS": "demo,live09",
        "GATEWAY_TRUSTED_NATIVE_PROJECTS": ALIAS,
        "GATEWAY_AGENCY_ACK": "off",
        "FACTORY_AUTONOMOUS_CONTRIBUTIONS": "[]",
        "FACTORY_MAX_PARALLEL_DEVELOPERS": "0",
        "FACTORY_PARALLEL_CHILDREN": "0",
        "COLLABORATION_NATURAL_REPOSITORIES": "",
        "COLLABORATION_REPOSITORIES": "",
        "COLLABORATION_GITHUB_THREADS": "",
        # Native mention bootstrap checks this mapping even when collaboration is off.
        "COLLABORATION_GITHUB_LOGINS": "",
        "PEER_REPLY_MODE": "off",
        "PEER_BOT_USERNAMES": "",
        "PEER_BOT_IDS": "",
        "CATCHUP_MODE": "off",
        "WORK_CI_WAIT_SECONDS": "180",
    })
    env.update({"FACTORY_" + name + "_ACK": "off" for name in FACTORY_FLAGS})
    env.update({"COLLABORATION_" + name: "off" for name in COLLABORATION_FLAGS})
    env.update({"PROJECT_" + name: "off" for name in PROJECT_FLAGS})
    return env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launch", action="store_true",
                        help="Run only Ragna after successful checks; no task is sent")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent.parent
    try:
        config = read_env(root / ".env.gateway-ragna")
        conversation_id, previous_id = check_state(root, config)
        check_fixture(root.parent / "factory-live-09")
        env = child_environment(root, os.environ, config, conversation_id)
        validation = (
            "from agent_relay import Config; from gateway_bootstrap import factory_from_env;"
            "from gateway_isolation import validate_profile; import os;"
            "c=Config.from_env(); assert factory_from_env(os.environ,c) is not None;"
            "assert not c.collaboration_enabled and not c.collaboration_github_logins "
            "and not c.collaboration_natural_repositories;"
            "validate_profile(c)"
        )
        result = subprocess.run([sys.executable, "-c", validation],
                                cwd=root, env=env, capture_output=True, timeout=60)
        require(result.returncode == 0, "host_configuration_preflight_failed")
    except (ValueError, OSError, KeyError, TypeError, sqlite3.Error,
            subprocess.SubprocessError):
        # Do not print exception text, which may include configuration paths
        # or provider output. The checks are non-authorizing.
        print("Preflight blocked. Check fixture, profile, idle state and configuration.",
              file=sys.stderr)
        return 2
    print("PASS: frozen fixture, existing Ragna profile, explicit direct route", flush=True)
    print("Previous work ID:", previous_id, flush=True)
    print("Autonomous coordination disabled for this launch only.", flush=True)
    if not args.launch:
        print("Preflight only; no Host or task started.")
        return 0
    print("Starting Ragna in foreground. Send one explicit direct task; Ctrl+C stops Host.",
          flush=True)
    try:
        return subprocess.call([sys.executable, str(root / "agent_relay.py")],
                               cwd=root, env=env)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
