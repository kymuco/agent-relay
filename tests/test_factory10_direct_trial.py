"""Controlled launcher tests, no real Host, network, credentials or writes."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import factory10_direct_trial as trial


class DirectTrialTests(unittest.TestCase):
    def test_child_isolates_profile_and_preserves_protected_mapping(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "agent-relay"
            root.mkdir()
            config = {
                "AGENT_PROFILE": trial.PROFILE,
                "WORK_GITHUB_LOGIN": "kymuco",
                "GATEWAY_PROJECTS": "demo=1484487726",
                "GATEWAY_MODE": "experimental",
                "GATEWAY_TRUSTED_NATIVE_ACK": "factory",
                "ACTION_MODE": "execute",
                "WORK_CI_VERIFY": "on",
                "WORK_EXECUTOR": "github",
                "WORK_PROJECTS": "demo=existing-path",
                "WORK_REPOS": "demo=owner/existing",
                "CWA_AUTH_FILE": "owner-file",
                "COLLABORATION_ENABLED": "on",
                "FACTORY_IDLE_ATTENTION_ACK": "on",
                "PROJECT_AGENCY_RUNTIME": "on",
            }
            original = dict(config)
            env = trial.child_environment(root, {
                "PATH": "example", "CWA_AUTH_FILE": "wrong-file",
                "FACTORY_AUTONOMOUS_CONTRIBUTIONS": "stale",
                "TELEGRAM_BOT_TOKEN": "wrong-token",
                "GATEWAY_GITHUB_TOKEN_FILE": "wrong-file",
            }, config, "registered-main")
            self.assertEqual(env["PATH"], "example")
            self.assertEqual(env["CWA_AUTH_FILE"], "owner-file")
            self.assertNotIn("TELEGRAM_BOT_TOKEN", env)
            self.assertNotIn("GATEWAY_GITHUB_TOKEN_FILE", env)
            self.assertEqual(env["CWA_CONVERSATION_ID"], "registered-main")
            self.assertEqual(env["GATEWAY_PROJECTS"], "demo=1484487726")
            self.assertEqual(env["WORK_REPOS"], "demo=owner/existing;live09=" + trial.REPOSITORY)
            self.assertEqual(env["GATEWAY_TRUSTED_NATIVE_PROJECTS"], "live09")
            self.assertEqual(env["FACTORY_AUTONOMOUS_CONTRIBUTIONS"], "[]")
            self.assertEqual(env["FACTORY_MAX_PARALLEL_DEVELOPERS"], "0")
            for flag in trial.FACTORY_FLAGS:
                self.assertEqual(env["FACTORY_" + flag + "_ACK"], "off")
            for flag in trial.COLLABORATION_FLAGS:
                self.assertEqual(env["COLLABORATION_" + flag], "off")
            for flag in trial.PROJECT_FLAGS:
                self.assertEqual(env["PROJECT_" + flag], "off")
            self.assertEqual(config, original)
            with self.assertRaisesRegex(ValueError, "profile_configuration_mismatch"):
                trial.child_environment(root, {}, dict(config, WORK_GITHUB_LOGIN="wrong"), "main")
            with self.assertRaisesRegex(ValueError, "protected_route_changed"):
                trial.child_environment(root, {}, dict(config, GATEWAY_PROJECTS=""), "main")

    def test_disabled_collaboration_clears_native_mention_bootstrap(self):
        config = {
            "AGENT_PROFILE": trial.PROFILE, "WORK_GITHUB_LOGIN": "kymuco",
            "GATEWAY_PROJECTS": "demo=1484487726", "GATEWAY_MODE": "experimental",
            "GATEWAY_TRUSTED_NATIVE_ACK": "factory", "ACTION_MODE": "execute",
            "WORK_CI_VERIFY": "on", "WORK_EXECUTOR": "github",
            "COLLABORATION_ENABLED": "on",
            "COLLABORATION_GITHUB_LOGINS": "ragna=kymuco,silverwolf=0xsilverwolf",
            "COLLABORATION_NATURAL_REPOSITORIES": trial.REPOSITORY,
        }
        with tempfile.TemporaryDirectory() as tmp:
            env = trial.child_environment(Path(tmp), {
                "COLLABORATION_GITHUB_LOGINS": "stale=other",
            }, config, "registered-main")
        self.assertEqual(env["COLLABORATION_ENABLED"], "off")
        self.assertEqual(env["COLLABORATION_GITHUB_LOGINS"], "")
        self.assertEqual(env["COLLABORATION_NATURAL_REPOSITORIES"], "")
        self.assertTrue(config["COLLABORATION_GITHUB_LOGINS"])

    def test_mapping_does_not_silently_replace_scope(self):
        self.assertEqual(trial.append_mapping("demo=a;live09=b", "live09", "b"),
                         "demo=a;live09=b")
        for raw in ("demo=a;live09=c", "demo=a;demo=b", "invalid"):
            with self.assertRaises(ValueError):
                trial.append_mapping(raw, "live09", "b")

    def test_fixture_requires_exact_clean_local_and_remote_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            values = ["https://github.com/" + trial.REPOSITORY + ".git",
                      trial.BASELINE, "", trial.BASELINE + "\trefs/heads/main"]
            with patch.object(trial, "git", side_effect=values):
                trial.check_fixture(path)
            for i, value in enumerate(("https://wrong.invalid/repo", "changed", "dirty",
                                        trial.BASELINE + "\trefs/heads/main\nother")):
                bad = values.copy()
                bad[i] = value
                with patch.object(trial, "git", side_effect=bad):
                    with self.assertRaises(ValueError):
                        trial.check_fixture(path)

    def test_env_parser_matches_first_assignment_semantics(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / ".env"
            file.write_text('# comment\nX="one"\nX=two\ninvalid=three\nY=\'four\'\n',
                            encoding="utf-8-sig")
            self.assertEqual(trial.read_env(file), {"X": "one", "Y": "four"})


if __name__ == "__main__":
    unittest.main()
