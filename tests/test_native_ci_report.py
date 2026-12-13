import json
import unittest
from unittest.mock import Mock

from native_ci_report import eligible, observe_report, report_record, report_label

REPO = 'owner/demo'
BRANCH = 'agentrelay/bot-5/' + 'b'*32
SHA = 'a'*40

def response(status='passed'):
    return dict(repository=REPO, branch=BRANCH, commit_sha=SHA,
                status=status, run_ids=[42] if status in ('passed','failed','pending','incomplete') else [])

class NativeCIReportTests(unittest.TestCase):
    def test_only_explicit_native_rate_limit_is_eligible(self):
        ci = dict(status='unavailable', unavailable_reason='rate_limit_exhausted')
        self.assertTrue(eligible(ci, enabled=True, standalone=True, attempted=False))
        for changes in (dict(enabled=False), dict(standalone=False), dict(attempted=True)):
            args = dict(enabled=True, standalone=True, attempted=False)
            args.update(changes)
            self.assertFalse(eligible(ci, **args))
        for value in (None, {'status':'passed'}, {'status':'pending'}, {'status':'failed'},
                      {'status':'unavailable'}):
            self.assertFalse(eligible(value, enabled=True, standalone=True, attempted=False))

    def test_existing_turn_and_envelope(self):
        for wrapper in (lambda s:s, lambda s:'<escape>'+s+'</escape>',
                        lambda s:'\x60\x60\x60json\n'+s+'\n\x60\x60\x60'):
            send = Mock(return_value=wrapper(json.dumps(response())))
            report = observe_report(REPO, BRANCH, SHA, turn=send, permitted=lambda:True)
            send.assert_called_once()
            prompt = send.call_args.args[0]
            for value in (REPO, BRANCH, SHA, 'read-only', 'No writes'):
                self.assertIn(value,prompt)
            self.assertEqual(report['provenance'],'developer_reported_only')
            self.assertEqual(report['status'],'passed')
            self.assertEqual(report_record(report,REPO,BRANCH,SHA),report)
            self.assertIn('отчёт Developer',report_label(report,REPO,BRANCH,SHA))

    def test_wrong_scope_duplicate_or_fake_identity_is_not_accepted(self):
        good=json.dumps(response())
        for raw in (json.dumps(dict(response(), repository='other/demo')),
                    json.dumps(dict(response(), branch='main')),
                    json.dumps(dict(response(), commit_sha='f'*40)),
                    json.dumps(dict(response(), run_ids=[True])),
                    json.dumps(dict(response(), run_ids=[42,42])),
                    json.dumps(dict(response(), run_ids=[])),
                    json.dumps(dict(response(), authority=True)),
                    good[:-1]+', "status":"failed"}',good+good):
            send=Mock(return_value=raw)
            self.assertIsNone(observe_report(REPO,BRANCH,SHA,turn=send,permitted=lambda:True))
            send.assert_called_once()

    def test_stop_and_error_do_not_retry(self):
        send=Mock()
        self.assertIsNone(observe_report(REPO,BRANCH,SHA,turn=send,permitted=lambda:False))
        send.assert_not_called()
        send.side_effect=OSError('private transport message')
        self.assertIsNone(observe_report(REPO,BRANCH,SHA,turn=send,permitted=lambda:True))
        send.assert_called_once()
        send.reset_mock()
        send.side_effect=None
        send.return_value=json.dumps(response())
        allowed=iter((True,False))
        self.assertIsNone(observe_report(REPO,BRANCH,SHA,turn=send,permitted=lambda:next(allowed)))
        send.assert_called_once()

    def test_reports_never_become_host_evidence(self):
        report=observe_report(REPO,BRANCH,SHA,turn=lambda _:json.dumps(response()),
                              permitted=lambda:True)
        self.assertNotIn('observed_at',report)
        self.assertNotIn('run_count',report)
        self.assertIsNone(report_record(dict(report,provenance='host'),REPO,BRANCH,SHA))
        from work_feedback import result_record
        original=dict(developer_status='ready',repository=REPO,branch=BRANCH,
                      commit_sha=SHA,remote_verified=True,native_ci_report=report)
        result=result_record(original,0)
        self.assertEqual(result['native_ci_report'],report)
        self.assertNotIn('ci',result)
        self.assertNotIn('native_ci_report',result_record(dict(original,remote_verified=False),0))

    def test_unknown_and_blocked_are_not_success(self):
        for state in ('not_run','unavailable','blocked'):
            r=observe_report(REPO,BRANCH,SHA,turn=lambda _:json.dumps(response(state)),
                             permitted=lambda:True)
            self.assertEqual(r['status'],state)
            self.assertEqual(r['run_ids'],[])
