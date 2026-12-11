"""Controlled acceptance-launcher checks (no Host, network or credentials)."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from tools import factory10_standing_trial as trial


class StandingTrialTests(unittest.TestCase):
    def test_only_expired_or_revoked_grants_allowed(self):
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE project_agency_grants(body TEXT, revoked_at INTEGER)")
            for body, revoked in [
                ({"created_at": 1, "expires_at": None}, 5),
                ({"created_at": 1, "expires_at": 9}, None),
            ]:
                db.execute("INSERT INTO project_agency_grants VALUES (?,?)",
                           (json.dumps(body), revoked))
            trial.check_grants(db, 10)
            for body in ({"created_at": 1, "expires_at": None},
                         {"created_at": 1, "expires_at": 11},
                         {"created_at": 20, "expires_at": 9}, {}):
                with self.subTest(body=body):
                    db.execute("INSERT INTO project_agency_grants VALUES (?,NULL)",
                               (json.dumps(body),))
                    with self.assertRaisesRegex(ValueError, "prior_grant_requires_resolution"):
                        trial.check_grants(db, 10)
                    db.execute("DELETE FROM project_agency_grants WHERE rowid=(SELECT MAX(rowid) FROM project_agency_grants)")

    def test_fixture_ref_exact(self):
        expected = trial.BASE + "\t" + trial.REF + "\n"
        with patch.object(trial.subprocess, "run",
                          return_value=SimpleNamespace(stdout=expected)):
            trial.check_fixture(Path("."))
        for value in ("", "a" * 40 + "\t" + trial.REF, expected + "unexpected"):
            with patch.object(trial.subprocess, "run",
                              return_value=SimpleNamespace(stdout=value)):
                with self.assertRaisesRegex(ValueError, "fixture_ref_changed"):
                    trial.check_fixture(Path("."))

    def test_defect_fixture_exact_ref_no_fallback(self):
        expected = trial.DEFECT_BASE + "\t" + trial.DEFECT_REF + "\n"
        with patch.object(trial.subprocess, "run",
                          return_value=SimpleNamespace(stdout=expected)) as run:
            trial.check_fixture(Path("."), defects=True)
            self.assertEqual(run.call_args.args[0][-1], trial.DEFECT_REF)
        with patch.object(trial.subprocess, "run",
                          return_value=SimpleNamespace(stdout=trial.BASE+"\t"+trial.REF)):
            with self.assertRaisesRegex(ValueError, "fixture_ref_changed"):
                trial.check_fixture(Path("."), defects=True)

    def test_environment_retains_protected_scope_and_disables_opaque_routes(self):
        config = {
            "AGENT_PROFILE": trial.direct.PROFILE,
            "WORK_GITHUB_LOGIN": "kymuco",
            "GATEWAY_PROJECTS": "demo=1484487726",
            "GATEWAY_MODE": "experimental",
            "GATEWAY_EXPERIMENTAL_ACK": "on",
            "GATEWAY_SOURCE_EGRESS_ACK": "on",
            "ACTION_MODE": "execute",
            "WORK_CI_VERIFY": "on",
            "WORK_EXECUTOR": "github",
            "WORK_REPOS": "demo=" + trial.REPO,
            "WORK_PROJECTS": "demo=existing",
            "GATEWAY_TRUSTED_NATIVE_ACK": "factory",
            "GATEWAY_TRUSTED_NATIVE_PROJECTS": "live09",
            "GATEWAY_TRUSTED_PERSONALITY_ACK": "on",
            "FACTORY_MAX_PARALLEL_DEVELOPERS": "8",
            "COLLABORATION_GITHUB_LOGINS": "stale",
        }
        saved = dict(config)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = trial.child_environment(root, {"PATH": "x", "WORK_GITHUB_LOGIN": "other"},
                                          config, "main", root / "empty.env")
            self.assertEqual(env["PATH"], "x")
            self.assertEqual(env["WORK_GITHUB_LOGIN"], "kymuco")
            self.assertEqual(env["WORK_REPOS"], config["WORK_REPOS"])
            self.assertEqual(env["GATEWAY_PROJECTS"], config["GATEWAY_PROJECTS"])
            self.assertEqual(env["ACTION_AUTO_PROJECTS"], "demo")
            self.assertEqual(env["GATEWAY_AGENCY_ACK"], "on")
            self.assertEqual(env["GATEWAY_TRUSTED_NATIVE_ACK"], "off")
            self.assertEqual(env["GATEWAY_TRUSTED_NATIVE_PROJECTS"], "")
            self.assertEqual(env["GATEWAY_TRUSTED_PERSONALITY_ACK"], "off")
            self.assertNotIn("FACTORY_MAX_PARALLEL_DEVELOPERS", env)
            self.assertEqual(env["COLLABORATION_GITHUB_LOGINS"], "")
            for name in trial.PROJECT_ON:
                self.assertEqual(env["PROJECT_" + name], "on")
            for name in trial.direct.FACTORY_FLAGS:
                self.assertEqual(env["FACTORY_" + name + "_ACK"], "off")
            for name in trial.direct.COLLABORATION_FLAGS:
                self.assertEqual(env["COLLABORATION_" + name], "off")
            self.assertEqual(config, saved)
            for bad in (dict(config, GATEWAY_PROJECTS="demo=1"),
                        dict(config, WORK_REPOS="demo=other/repo"),
                        dict(config, WORK_GITHUB_LOGIN="other")):
                with self.assertRaises(ValueError):
                    trial.child_environment(root, {}, bad, "main", root / "empty.env")


    def test_safe_reason_never_echoes_arbitrary_exception_text(self):
        self.assertEqual(trial.safe_reason(ValueError("prior_grant_requires_resolution")),
                         "prior_grant_requires_resolution")
        for exc in (ValueError("private-token"), KeyError("private-token"),
                    OSError("private-token"), sqlite3.Error("private-token")):
            self.assertNotIn("private-token", trial.safe_reason(exc))

    def test_validation_failure_reports_only_known_stage(self):
        for stdout, expected in (
            ("config_import_failed\nconfig_parse_failed\nprivate-token\n",
             "config_parse_failed"),
            ("private-token", "host_configuration_preflight_failed"),
            ("artifact_profile_missing\n", "artifact_profile_missing"),
        ):
            result = SimpleNamespace(returncode=1, stdout=stdout, stderr="private-token")
            with patch.object(trial.subprocess, "run", return_value=result):
                with self.assertRaisesRegex(ValueError, "^" + expected + "$"):
                    trial.validate_environment(Path("."), {})
        with patch.object(trial.subprocess, "run",
                          return_value=SimpleNamespace(returncode=0, stdout="private-token")):
            trial.validate_environment(Path("."), {})


if __name__ == "__main__":
    unittest.main()
