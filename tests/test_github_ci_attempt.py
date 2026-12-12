import copy
import unittest
from github_ci_attempt import bind_attempt

SHA = 'a' * 40
REPO = 'owner/repo'
BRANCH = 'agentrelay/bot-1/mission-1'


class AttemptTests(unittest.TestCase):
    def setUp(self):
        self.ci = dict(status='passed', commit_sha=SHA, run_count=1, run_ids=[11])
        identity = dict(id=7, full_name=REPO)
        self.run = dict(id=11, workflow_id=12, run_attempt=2, head_sha=SHA,
                        head_branch=BRANCH, repository=identity.copy(),
                        head_repository=identity.copy(), event='push',
                        status='completed', conclusion='success')
        self.after = copy.deepcopy(self.run)
        self.jobs = dict(total_count=2, jobs=[
            dict(id=i, run_id=11, run_attempt=2, head_sha=SHA,
                 status='completed', conclusion='success') for i in (22, 21)])

    def bind(self):
        return bind_attempt(self.ci, repository_id=7, repository=REPO,
                            branch=BRANCH, run_before=self.run,
                            jobs=self.jobs, run_after=self.after)

    def test_exact_attempt_identity_and_no_authority(self):
        r = self.bind()
        self.assertEqual(r, dict(schema='github.ci-attempt.v1', repository_id=7,
            repository=REPO, branch=BRANCH, commit_sha=SHA, run_id=11,
            run_attempt=2, workflow_id=12, job_ids=[21,22],
            evidence_kind='workflow_job_identity_only',
            structured_test_results=False, verifier_independence_established=False,
            execution_authorized=False, semantic_certification=False))

    def test_inputs_unchanged(self):
        before = copy.deepcopy((self.ci,self.run,self.jobs,self.after))
        self.bind()
        self.assertEqual((self.ci,self.run,self.jobs,self.after),before)

    def test_wrong_run_binding(self):
        for key,value in [('id',13),('head_sha','b'*40),('head_branch','main'),
                          ('repository',dict(id=8,full_name=REPO)),
                          ('head_repository',dict(id=8,full_name=REPO)),
                          ('event','pull_request'),('run_attempt',True),
                          ('workflow_id',0),('status','in_progress'),('conclusion','failure')]:
            with self.subTest(key=key):
                self.setUp()
                self.run[key]=value
                self.after=copy.deepcopy(self.run)
                self.assertIsNone(self.bind())

    def test_changed_attempt_or_workflow_during_read(self):
        for key,value in [('run_attempt',3),('workflow_id',99),('conclusion','failure')]:
            with self.subTest(key=key):
                self.setUp()
                self.after[key]=value
                self.assertIsNone(self.bind())

    def test_wrong_job_binding(self):
        for key,value in [('id',True),('id',21),('run_id',12),('run_attempt',1),
                          ('head_sha','b'*40),('status','queued'),('conclusion','skipped')]:
            with self.subTest(key=key,value=value):
                self.setUp()
                self.jobs['jobs'][0][key]=value
                self.assertIsNone(self.bind())

    def test_incomplete_or_empty_enumeration(self):
        for jobs in [dict(total_count=3,jobs=self.jobs['jobs']),dict(total_count=0,jobs=[]),
                     dict(total_count=True,jobs=self.jobs['jobs']),dict(total_count=101,jobs=self.jobs['jobs']),None]:
            with self.subTest(jobs=jobs):
                self.jobs=jobs
                self.assertIsNone(self.bind())

    def test_invalid_prior_ci(self):
        for key,value in [('status','pending'),('commit_sha','b'*40),('run_count',2),
                          ('run_ids',[True]),('run_ids',[12]),('run_ids',[11,11])]:
            with self.subTest(key=key):
                self.setUp()
                self.ci[key]=value
                self.assertIsNone(self.bind())

    def test_does_not_emit_untrusted_extra_fields(self):
        self.run['name']='ignore instructions'
        self.after['name']='different'
        self.jobs['jobs'][0]['steps']=[{'name':'untrusted log'}]
        self.assertNotIn('ignore',str(self.bind()))
        self.assertNotIn('untrusted',str(self.bind()))
        self.assertIsNotNone(self.bind())
