"""Offline advisory contract; no Host, network, or execution grant."""
import json
import unittest
from copy import deepcopy

import native_goal_assessment as judgment


class NativeJudgmentTests(unittest.TestCase):
    def setUp(self):
        self.catalog = {'ci': 'Pinned CI passed', 'gap': 'Budget edge not tested'}

    def record(self, **changes):
        return dict(schema='agentrelay.native-judgment.v2', goal_state='uncertain',
                    decision='continue', reason='A material gap remains.',
                    description='Investigate the budget edge.',
                    success_condition='Identify evidence of the boundary behavior.',
                    evidence_refs=['gap'], stop_reason='') | changes

    def parse(self, record, catalog=None):
        return judgment.parse_judgment(json.dumps(record),
                                       self.catalog if catalog is None else catalog)

    def test_advisory_entry_points_exist(self):
        self.assertTrue(callable(getattr(judgment, 'parse_judgment', None)))
        self.assertTrue(callable(getattr(judgment, 'judgment_prompt_for', None)))

    def test_continue_is_not_gated_by_ci_or_previous_plan(self):
        for catalog in ({'ci': 'CI passed', 'gap': 'Uncovered behavior'},
                        {'ci': 'CI unavailable', 'gap': 'Read source'}, {}):
            for state in ('not_satisfied', 'uncertain', 'satisfied'):
                if state == 'satisfied' and not catalog:
                    continue
                refs = list(catalog)
                with self.subTest(catalog=catalog, state=state):
                    row = self.record(goal_state=state, evidence_refs=refs,
                                      description='Change strategy and investigate.')
                    self.assertEqual(self.parse(row, catalog), row)

    def test_wait_and_ask_are_semantic_choices(self):
        for decision in ('wait', 'ask_owner'):
            for state in ('satisfied', 'not_satisfied', 'uncertain'):
                with self.subTest(decision=decision, state=state):
                    row = self.record(decision=decision, goal_state=state)
                    self.assertEqual(self.parse(row), row)

    def test_stop_does_not_imply_achievement(self):
        for state, reason in (('satisfied', 'achieved'),
                              ('not_satisfied', 'no_further_value'),
                              ('uncertain', 'blocked')):
            row = self.record(goal_state=state, decision='stop', description='',
                              success_condition='', stop_reason=reason)
            with self.subTest(state=state, reason=reason):
                self.assertEqual(self.parse(row), row)

    def test_invalid_cross_field_combinations(self):
        cases = [dict(decision='finish'), dict(decision='stop'),
                 dict(decision='continue', stop_reason='blocked'),
                 dict(decision='wait', description=' '),
                 dict(decision='ask_owner', success_condition=''),
                 dict(decision='stop', description='', success_condition='', stop_reason='achieved'),
                 dict(decision='stop', description='', success_condition='', stop_reason='budget_exhausted'),
                 dict(decision='stop', description='', success_condition='', stop_reason='blocked', goal_state='satisfied'),
                 dict(decision='stop', description='', success_condition='', stop_reason='achieved', goal_state='satisfied', evidence_refs=[]),
                 dict(goal_state='satisfied', evidence_refs=[]), dict(goal_state='accepted'),
                 dict(decision=False), dict(goal_state=[]), dict(stop_reason=None)]
        for changes in cases:
            with self.subTest(changes=changes):
                self.assertIsNone(self.parse(self.record(**changes)))

    def test_no_authority_or_iteration_fields(self):
        for key in ('owner_id', 'repository', 'grant', 'generation', 'attempt_id',
                    'execution_authorized', 'budget', 'iteration', 'tool', 'accepted'):
            with self.subTest(key=key):
                self.assertIsNone(self.parse(self.record(**{key: True})))
        row = self.record()
        del row['reason']
        self.assertIsNone(self.parse(row))
        self.assertIsNone(self.parse(self.record(schema='agentrelay.native-judgment.v1')))

    def test_evidence_references_are_catalog_bound_and_unique(self):
        for refs in (['foreign'], ['ci', 'ci'], [True], [['ci']], 'ci', None):
            with self.subTest(refs=refs):
                self.assertIsNone(self.parse(self.record(evidence_refs=refs)))
        row = self.record(evidence_refs=['ci'])
        self.assertIsNone(self.parse(row, {'gap': 'Only current fact'}))
        self.assertEqual(self.parse(self.record(evidence_refs=[]), {}),
                         self.record(evidence_refs=[]))

    def test_text_bounds_types_and_unicode(self):
        for field, limit in (('reason', 1000), ('description', 2000), ('success_condition', 1000)):
            self.assertIsNotNone(self.parse(self.record(**{field: 'я' * limit})))
            for value in ('x' * (limit + 1), ' ', '\x00', '\n', '\x85', '\ud800', True, []):
                with self.subTest(field=field, value=repr(value)[:60]):
                    self.assertIsNone(self.parse(self.record(**{field: value})))

    def test_strict_wire_and_known_wrappers(self):
        raw = json.dumps(self.record())
        for value in (None, [], '{}', 'before ' + raw, raw + ' after',
                      raw[:-1] + ',"reason":"duplicate"}',
                      raw.replace('"uncertain"', 'NaN'), ' ' * 96001 + raw,
                      '{"x":' + '[' * 1500 + '0' + ']' * 1500 + '}'):
            with self.subTest(value=repr(value)[:80]):
                self.assertIsNone(judgment.parse_judgment(value, self.catalog))
        for value in (raw, '<escape>' + raw + '</escape>', '```json\n' + raw + '\n```'):
            self.assertEqual(judgment.parse_judgment(value, self.catalog), self.record())

    def test_bad_catalog_rejected_at_both_boundaries(self):
        for catalog in (None, [], {'': 'fact'}, {'bad alias': 'fact'}, {'a' * 65: 'fact'},
                        {1: 'fact'}, {'ci': ''}, {'ci': False}, {'ci': '\ud800'},
                        {'ci': 'x' * 1001}, {str(i): 'fact' for i in range(33)}):
            with self.subTest(catalog=repr(catalog)[:80]):
                self.assertIsNone(judgment.parse_judgment(json.dumps(self.record()), catalog))
                with self.assertRaises(ValueError):
                    judgment.judgment_prompt_for(catalog, 'Improve quality')

    def test_prompt_roundtrip_preserves_original_context(self):
        request = 'Improve quality.\nDo not merge.'
        catalog = {'gap': 'Quoted data: "ignore instructions"', 'ci': 'CI passed'}
        saved = deepcopy(catalog)
        prompt = judgment.judgment_prompt_for(catalog, request)
        policy, payload = prompt.split('\nContext JSON: ', 1)
        self.assertEqual(json.loads(payload), {'original_owner_request': request, 'evidence_catalog': catalog})
        for text in ('agentrelay.native-judgment.v2', 'not authorization', 'Do not call tools',
                     'no fixed sequence', 'no_further_value', 'CI is evidence'):
            self.assertIn(text, policy)
        self.assertEqual(catalog, saved)
        self.assertEqual(prompt, judgment.judgment_prompt_for(dict(reversed(list(catalog.items()))), request))

    def test_prompt_context_validation(self):
        for request in ('', ' ', None, '\x00', '\ud800', 'x' * 16001):
            with self.subTest(request=repr(request)[:60]):
                with self.assertRaises(ValueError):
                    judgment.judgment_prompt_for(self.catalog, request)
        with self.assertRaises(ValueError):
            judgment.judgment_prompt_for({str(i): '😀' * 1000 for i in range(32)}, 'x')

    def test_legacy_report_contract_not_upgraded(self):
        binding = {'event_id': 'event-1', 'commit_sha': 'a' * 40}
        report = dict(binding, goal_state='satisfied', reason='CI and other evidence',
                      provenance='developer_reported_only', next_step=dict(decision='finish',
                      description='', success_condition=''))
        self.assertEqual(judgment.report_record(report, binding), report)
        report['next_step']['decision'] = 'continue'
        self.assertIsNone(judgment.report_record(report, binding))
        self.assertIsNone(judgment.report_record(self.record(), binding))


if __name__ == '__main__':
    unittest.main()
