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


def check_fixture(root):
    out = subprocess.run(
        ["git", "ls-remote", "--exit-code", "https://github.com/" + REPO + ".git", REF],
        cwd=root, check=True, capture_output=True, text=True, timeout=30)
    direct.require(out.stdout.strip() == BASE + "\t" + REF, "fixture_ref_changed")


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launch", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent.parent
    try:
        config = direct.read_env(root / ".env.gateway-ragna")
        conversation, previous = direct.check_state(root, config)
        journal = root / ".agent-relay-profiles" / direct.PROFILE / "work.json.events.sqlite3"
        with closing(direct.readonly(journal)) as db:
            check_grants(db, int(time.time()))
        check_fixture(root)
        with tempfile.TemporaryDirectory(prefix="agentrelay-10-1b-") as directory:
            empty = Path(directory) / "empty.env"
            empty.touch()
            env = child_environment(root, os.environ, config, conversation, empty)
            validation = (
                "from agent_relay import Config; from gateway_bootstrap import factory_from_env;"
                "from gateway_isolation import validate_profile; import os;"
                "c=Config.from_env(); assert factory_from_env(os.environ,c) is not None;"
                "assert c.project_agency_enabled and c.project_agency_runtime_enabled "
                "and c.project_agency_settlement_enabled and c.work_artifact_projects "
                "and not c.collaboration_enabled and not c.collaboration_github_logins "
                "and not c.project_natural_control;"
                "validate_profile(c)"
            )
            result = subprocess.run([sys.executable, "-c", validation],
                                    cwd=root, env=env, capture_output=True, timeout=60)
            direct.require(result.returncode == 0, "host_configuration_preflight_failed")
            print("PASS: frozen protected fixture, idle profile, no prior live agency grant",
                  flush=True)
            print("Previous work ID:", previous, flush=True)
            print("No grant or task created; Native/peer lanes disabled for this launch.",
                  flush=True)
            if not args.launch:
                return 0
            print("Starting Ragna; use only the documented owner project commands.",
                  flush=True)
            return subprocess.call([sys.executable, str(root / "agent_relay.py")],
                                   cwd=root, env=env)
    except KeyboardInterrupt:
        return 130
    except (ValueError, OSError, KeyError, TypeError, sqlite3.Error,
            subprocess.SubprocessError):
        print("Preflight blocked. Check protected fixture, profile, prior grants and configuration.",
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
