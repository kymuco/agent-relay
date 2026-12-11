"""Factory-10.1b: opt-in protected standing-authority acceptance launcher.

No grant, task, journal reset, fixture mutation or credential output.
Stop both Hosts first. Existing nonexpired unrevoked grants block startup.
The operator must explicitly register a new objective and standing grant.
"""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time

if __package__:
    from . import factory10_direct_trial as direct
else:
    import factory10_direct_trial as direct

REPO = "kymuco/agentrelay-gateway-sandbox"
BASE = "704cfb38ab5b2d35f80dd420a00dfafdba79b8e8"
TREE = "e8d49a6944e7bbbd5d35673c35cf41ac522dd232"
REF = "refs/heads/fixture/pa01-continuous-v1"
DEFECT_REF = "refs/heads/fixture/factory10-defects-v1"
DEFECT_BASE = "6ebfaccbec8fb856731655e950c169ae2cd68d79"
DEFECT_TREE = "75f48b0b23268768f8cc17538e780f30618f9492"
PROJECT_ON = (
    "KERNEL", "TASK_GRAPH", "STEERING", "MISSION_FENCE", "KNOWLEDGE",
    "INTENT", "INTENT_COGNITION", "INTENT_READ_ONLY_ACK", "PLANNING",
    "AGENCY", "AGENCY_RUNTIME", "AGENCY_SETTLEMENT",
)


def check_grants(db, now):
    for (raw,) in db.execute(
            "SELECT body FROM project_agency_grants WHERE revoked_at IS NULL"):
        grant = json.loads(raw)
        expires = grant.get("expires_at")
        created = grant.get("created_at")
        direct.require(type(created) is int and type(expires) is int
                       and created <= expires <= now, "prior_grant_requires_resolution")


def check_fixture(root, *, defects=False):
    ref, base = (DEFECT_REF, DEFECT_BASE) if defects else (REF, BASE)
    out = subprocess.run(
        ["git", "ls-remote", "--exit-code", "https://github.com/" + REPO + ".git", ref],
        cwd=root, check=True, capture_output=True, text=True, timeout=30)
    direct.require(out.stdout.strip() == base + "\t" + ref, "fixture_ref_changed")


def child_environment(root, parent, config, conversation_id, empty_env):
    direct.require(config.get("AGENT_PROFILE") == direct.PROFILE
                   and config.get("WORK_GITHUB_LOGIN", "").casefold() == "kymuco",
                   "profile_configuration_mismatch")
    direct.require(config.get("GATEWAY_PROJECTS") == "demo=1484487726"
                   and config.get("GATEWAY_MODE") == "experimental"
                   and config.get("GATEWAY_EXPERIMENTAL_ACK") == "on"
                   and config.get("GATEWAY_SOURCE_EGRESS_ACK") == "on"
                   and config.get("ACTION_MODE") == "execute"
                   and config.get("WORK_CI_VERIFY") == "on"
                   and config.get("WORK_EXECUTOR") == "github",
                   "expected_protected_route_missing")
    direct.require("demo=" + REPO in config.get("WORK_REPOS", "").split(";"),
                   "protected_repository_mismatch")
    known = set(config)
    for name in (".env.example", ".env.gateway-silverwolf"):
        path = root / name
        if path.is_file():
            known.update(direct.read_env(path))
    env = {k: v for k, v in parent.items()
           if k.upper() not in known and not k.upper().startswith(
               ("CWA_", "FACTORY_", "COLLABORATION_", "PROJECT_", "GATEWAY_",
                "WORK_", "MISSION_", "ACTION_", "TELEGRAM_", "AGENTRELAY_"))}
    env.update(config)
    # The actual profile is parsed above. An empty temporary dotenv prevents
    # disabled/removed keys from reappearing when Config loads its env file.
    env.pop("FACTORY_MAX_PARALLEL_DEVELOPERS", None)
    env.update({
        "AGENTRELAY_ENV_FILE": str(empty_env),
        "CWA_CONVERSATION_ID": conversation_id,
        "ACTION_AUTO_PROJECTS": "demo",
        "GATEWAY_AGENCY_ACK": "on",
        "GATEWAY_TRUSTED_NATIVE_ACK": "off",
        "GATEWAY_TRUSTED_NATIVE_PROJECTS": "",
        "GATEWAY_TRUSTED_PERSONALITY_ACK": "off",
        "FACTORY_AUTONOMOUS_CONTRIBUTIONS": "[]",
        "FACTORY_PARALLEL_CHILDREN": "0",
        "COLLABORATION_NATURAL_REPOSITORIES": "",
        "COLLABORATION_REPOSITORIES": "",
        "COLLABORATION_GITHUB_THREADS": "",
        "COLLABORATION_GITHUB_LOGINS": "",
        "PEER_REPLY_MODE": "off",
        "PEER_BOT_USERNAMES": "",
        "PEER_BOT_IDS": "",
        "CATCHUP_MODE": "off",
        "NATURAL_WORK_ENABLED": "off",
    })
    env.update({"FACTORY_" + name + "_ACK": "off" for name in direct.FACTORY_FLAGS})
    env.update({"COLLABORATION_" + name: "off" for name in direct.COLLABORATION_FLAGS})
    env.update({"PROJECT_" + name: "off" for name in direct.PROJECT_FLAGS})
    env.update({"PROJECT_" + name: "on" for name in PROJECT_ON})
    return env


# Only fixed, reviewed strings may leave preflight. Never print raw
# exception messages, subprocess stdout/stderr, environment or paths.
SAFE_REASONS = frozenset((
    "journal_unavailable", "profile_identity_mismatch", "registered_main_missing",
    "work_state_missing", "prior_work_requires_resolution", "active_mission_present",
    "prior_grant_requires_resolution", "fixture_ref_changed",
    "profile_configuration_mismatch", "expected_protected_route_missing",
    "protected_repository_mismatch", "host_configuration_preflight_failed",
    "config_import_failed", "config_parse_failed", "gateway_bootstrap_failed",
    "agency_flags_missing", "artifact_profile_missing", "isolation_flags_invalid",
    "gateway_profile_validation_failed",
))
VALIDATION_STAGES = (
    "config_import_failed", "config_parse_failed", "gateway_bootstrap_failed",
    "agency_flags_missing", "artifact_profile_missing", "isolation_flags_invalid",
    "gateway_profile_validation_failed",
)


def safe_reason(exc):
    if type(exc) is ValueError and len(exc.args) == 1:
        value = exc.args[0]
        if type(value) is str and value in SAFE_REASONS:
            return value
    if isinstance(exc, sqlite3.Error):
        return "sqlite_error"
    if isinstance(exc, subprocess.TimeoutExpired):
        return "subprocess_timeout"
    if isinstance(exc, subprocess.CalledProcessError):
        return "subprocess_failed"
    if isinstance(exc, OSError):
        return "io_error"
    if isinstance(exc, KeyError):
        return "required_field_missing"
    return "invalid_state_or_configuration"


def validate_environment(root, env):
    validation = """
print("config_import_failed", flush=True)
from agent_relay import Config
from gateway_bootstrap import factory_from_env
from gateway_isolation import validate_profile
import os
print("config_parse_failed", flush=True)
c = Config.from_env()
print("gateway_bootstrap_failed", flush=True)
if factory_from_env(os.environ, c) is None:
    raise ValueError()
print("agency_flags_missing", flush=True)
if not (c.project_agency_enabled and c.project_agency_runtime_enabled
        and c.project_agency_settlement_enabled):
    raise ValueError()
print("artifact_profile_missing", flush=True)
if not c.work_artifact_projects:
    raise ValueError()
print("isolation_flags_invalid", flush=True)
if c.collaboration_enabled or c.collaboration_github_logins or c.project_natural_control:
    raise ValueError()
print("gateway_profile_validation_failed", flush=True)
validate_profile(c)
"""
    result = subprocess.run([sys.executable, "-c", validation], cwd=root, env=env,
                            capture_output=True, text=True, errors="replace", timeout=60)
    if result.returncode != 0:
        # Subprocess output is untrusted. Select only an exact known marker.
        stages = [line for line in result.stdout.splitlines()
                  if line in VALIDATION_STAGES]
        raise ValueError(stages[-1] if stages else "host_configuration_preflight_failed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launch", action="store_true")
    parser.add_argument("--defects", action="store_true", help="Also verify the frozen trial-B root")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent.parent
    stage = "profile_config"
    try:
        config = direct.read_env(root / ".env.gateway-ragna")
        stage = "profile_state"
        conversation, previous = direct.check_state(root, config)
        stage = "prior_grants"
        journal = root / ".agent-relay-profiles" / direct.PROFILE / "work.json.events.sqlite3"
        with closing(direct.readonly(journal)) as db:
            check_grants(db, int(time.time()))
        stage = "fixture_ref"
        check_fixture(root)
        if args.defects:
            stage = "defect_fixture_ref"
            check_fixture(root, defects=True)
        stage = "child_environment"
        with tempfile.TemporaryDirectory(prefix="agentrelay-10-1b-") as directory:
            empty = Path(directory) / "empty.env"
            empty.touch()
            env = child_environment(root, os.environ, config, conversation, empty)
            stage = "host_config"
            validate_environment(root, env)
            print("PASS: frozen protected fixture, idle profile, no prior live agency grant",
                  flush=True)
            if args.defects:
                print("PASS: defect fixture pinned; explicit objective scope required", flush=True)
            print("Previous work ID:", previous, flush=True)
            print("No grant or task created; Native/peer lanes disabled for this launch.",
                  flush=True)
            if not args.launch:
                return 0
            print("Starting Ragna; use only the documented owner project commands.",
                  flush=True)
            stage = "host_launch"
            return subprocess.call([sys.executable, str(root / "agent_relay.py")],
                                   cwd=root, env=env)
    except KeyboardInterrupt:
        return 130
    except (ValueError, OSError, KeyError, TypeError, sqlite3.Error,
            subprocess.SubprocessError) as exc:
        print(f"Preflight blocked: {stage} / {safe_reason(exc)}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
