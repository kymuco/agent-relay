import unittest
from execution_mode import gateway_mode


class ExecutionModeTests(unittest.TestCase):
    def choose(self, env, *, enabled=True, executor='github'):
        return gateway_mode(env, work_enabled=enabled, work_executor=executor)

    def test_legacy_default_unchanged(self):
        self.assertEqual(self.choose({}), 'off')
        self.assertEqual(self.choose({'GATEWAY_MODE': ' Experimental '}), 'experimental')

    def test_explicit_native_without_gateway_or_api(self):
        self.assertEqual(self.choose({'AGENTRELAY_EXECUTION_MODE': ' Native '}), 'off')
        self.assertEqual(self.choose({'AGENTRELAY_EXECUTION_MODE': 'native', 'GATEWAY_MODE': 'off'}), 'off')

    def test_native_never_overrides_selected_gateway(self):
        for value in ('experimental', 'invalid', ''):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, '^native_execution_gateway_conflict$'):
                self.choose({'AGENTRELAY_EXECUTION_MODE': 'native', 'GATEWAY_MODE': value})

    def test_native_never_ignores_configured_protected_projects(self):
        with self.assertRaisesRegex(ValueError, '^native_execution_gateway_conflict$'):
            self.choose({'AGENTRELAY_EXECUTION_MODE': 'native', 'GATEWAY_PROJECTS': 'demo=55'})

    def test_native_rejects_other_work_executor(self):
        with self.assertRaisesRegex(ValueError, '^native_execution_work_executor_conflict$'):
            self.choose({'AGENTRELAY_EXECUTION_MODE': 'native'}, executor='codex')
        self.assertEqual(self.choose({'AGENTRELAY_EXECUTION_MODE': 'native'}, enabled=False, executor='codex'), 'off')

    def test_unimplemented_and_unknown_preferences_do_not_fallback(self):
        for value in ('managed', 'auto', 'typo', ''):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, '^execution_mode_unavailable$'):
                self.choose({'AGENTRELAY_EXECUTION_MODE': value})

    def test_does_not_mutate_environment(self):
        env = {'AGENTRELAY_EXECUTION_MODE': 'native'}
        before = dict(env)
        self.choose(env)
        self.assertEqual(env, before)
