"""AR4e.1 candidate: bind exact CI attempt/job metadata, not test results.

Pure Host-only validator. Inputs must come from trusted Host checkpoint and
read-only provider calls: run metadata, complete attempt-specific job page,
then run metadata again. Never accept model-supplied metadata. This does not
establish log provenance, verifier independence, or historical acceptance.
"""
import re

_MAX = 100
_REPO = re.compile(r'[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}')
_SHA = re.compile(r'[0-9a-f]{40}')
_BRANCH = re.compile(r'[A-Za-z0-9_./-]{1,180}')


def _id(value):
    return type(value) is int and 0 < value < 2**63


def _repo_matches(value, repository_id, repository):
    return (type(value) is dict and _id(value.get('id'))
            and value['id'] == repository_id
            and type(value.get('full_name')) is str
            and value['full_name'].casefold() == repository.casefold())


def bind_attempt(ci, *, repository_id, repository, branch, run_before, jobs, run_after):
    """Return bounded identity only, or None for unavailable/ambiguous evidence.

    The prior CI receipt pins run IDs, not attempt numbers. The result describes
    the newly observed attempt, never retroactively identifies the old one.
    Initially support successful same-repository push runs with a complete page
    of successful jobs. No network, retries, state mutation, or authority.
    """
    if (not _id(repository_id) or type(repository) is not str
            or not _REPO.fullmatch(repository)
            or any(p in ('.', '..') for p in repository.split('/'))
            or type(branch) is not str or not _BRANCH.fullmatch(branch)
            or '..' in branch or type(ci) is not dict or ci.get('status') != 'passed'):
        return None
    sha, ids, count = ci.get('commit_sha'), ci.get('run_ids'), ci.get('run_count')
    if (type(sha) is not str or not _SHA.fullmatch(sha)
            or type(ids) is not list or type(count) is not int
            or not 1 <= count <= _MAX or len(ids) != count
            or not all(_id(i) for i in ids) or len(set(ids)) != count):
        return None

    def run_identity(run):
        if (type(run) is not dict or not _id(run.get('id')) or run['id'] not in ids
                or not _id(run.get('run_attempt')) or not _id(run.get('workflow_id'))
                or run.get('head_sha') != sha or run.get('head_branch') != branch
                or run.get('event') != 'push' or run.get('status') != 'completed'
                or run.get('conclusion') != 'success'
                or not _repo_matches(run.get('repository'), repository_id, repository)
                or not _repo_matches(run.get('head_repository'), repository_id, repository)):
            return None
        return run['id'], run['run_attempt'], run['workflow_id']

    identity = run_identity(run_before)
    if identity is None or identity != run_identity(run_after):
        return None
    run_id, attempt, workflow = identity
    if type(jobs) is not dict:
        return None
    total, rows = jobs.get('total_count'), jobs.get('jobs')
    if (type(total) is not int or not 1 <= total <= _MAX
            or type(rows) is not list or len(rows) != total):
        return None
    job_ids = set()
    for job in rows:
        if (type(job) is not dict or not _id(job.get('id')) or job['id'] in job_ids
                or not _id(job.get('run_id')) or job['run_id'] != run_id
                or not _id(job.get('run_attempt')) or job['run_attempt'] != attempt
                or job.get('head_sha') != sha or job.get('status') != 'completed'
                or job.get('conclusion') != 'success'):
            return None
        job_ids.add(job['id'])
    return dict(schema='github.ci-attempt.v1', repository_id=repository_id,
                repository=repository, branch=branch, commit_sha=sha, run_id=run_id,
                run_attempt=attempt, workflow_id=workflow, job_ids=sorted(job_ids),
                evidence_kind='workflow_job_identity_only',
                structured_test_results=False, verifier_independence_established=False,
                execution_authorized=False, semantic_certification=False)
