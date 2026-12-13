"""Native CI reports are statements, never independent Host evidence."""
import json
import re

_STATES = frozenset(('passed','failed','pending','incomplete','not_run','unavailable','blocked'))
_ACTIVE = frozenset(('passed','failed','pending','incomplete'))
_FIELDS = {'repository','branch','commit_sha','status','run_ids'}


def eligible(ci, *, enabled, standalone, attempted):
    return (enabled is True and standalone is True and attempted is False
            and type(ci) is dict and ci.get('status') == 'unavailable'
            and ci.get('unavailable_reason') == 'rate_limit_exhausted')


def report_record(value, repo, branch, sha):
    if (type(value) is not dict or set(value) != _FIELDS | {'provenance'}
            or value['provenance'] != 'developer_reported_only'
            or not isinstance(repo,str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}',repo)
            or any(p in ('.','..') for p in repo.split('/'))
            or not isinstance(branch,str) or not re.fullmatch(r'agentrelay/bot-[1-9][0-9]{0,19}/[0-9a-f]{32}',branch)
            or not isinstance(sha,str) or not re.fullmatch(r'[0-9a-f]{40}',sha)
            or (value['repository'],value['branch'],value['commit_sha']) != (repo,branch,sha)
            or not isinstance(value['status'],str) or value['status'] not in _STATES):
        return None
    ids=value['run_ids']
    if (type(ids) is not list or len(ids)>100
            or any(type(i) is not int or not 0<i<2**63 for i in ids)
            or len(set(ids))!=len(ids) or bool(ids)!=(value['status'] in _ACTIVE)):
        return None
    return {**value,'run_ids':sorted(ids)}


def observe_report(repo, branch, sha, *, turn, permitted):
    """One read-only instruction to an already admitted native chat.

    Connector permissions are not technically restricted by this prompt.
    The caller supplies the existing live admission and conversation.
    """
    target=dict(repository=repo,branch=branch,commit_sha=sha)
    if report_record(dict(target,status='blocked',run_ids=[],
                          provenance='developer_reported_only'),repo,branch,sha) is None:
        raise ValueError('invalid native CI identity')
    if not permitted():
        return None
    prompt=(
        '[AgentRelay / native CI observation only]\n'
        'The previous development result is already published. Host hit its GitHub API rate limit. '
        'This is a read-only observation of that exact result, not renewed development. '
        'Use your native GitHub connector only, with the authenticated identity specified above. '
        'No writes, workflow dispatch or reruns, comments, branch changes, merge, delegation, '
        'or further development. Do not wait in a polling loop. Inspect matching workflow runs '
        'for exactly the supplied branch and commit. Return one JSON object containing the exact '
        'repository, branch, commit_sha, status, and run_ids (unique positive numeric IDs). '
        'Status is passed only if every enumerated matching run completed successfully; failed if '
        'a matching run failed; pending if still running; incomplete for other completed outcomes. '
        'Use not_run only for an observed empty enumeration, unavailable for insufficient evidence, '
        'or blocked for missing tools/account mismatch. For the last three statuses return empty '
        'run_ids. Never invent results or claim complete required-check coverage. Target: '
        +json.dumps(target,sort_keys=True))
    try:
        raw=turn(prompt)
        if not permitted():
            return None
        from github_work import strict_object
        obj=strict_object(raw)
        if set(obj)!=_FIELDS:
            return None
        return report_record(dict(obj,provenance='developer_reported_only'),repo,branch,sha)
    except Exception:
        # Ambiguous transport and malformed reports never trigger a second turn.
        return None


def report_label(value, repo, branch, sha):
    record=report_record(value,repo,branch,sha)
    if record is None:
        return ''
    labels={'passed':'успешно','failed':'ошибка','pending':'выполняется',
            'incomplete':'неполная проверка','not_run':'запуски не найдены',
            'unavailable':'недоступно','blocked':'заблокировано'}
    return ('GitHub CI (отчёт Developer, не проверено Host): '
            +labels[record['status']])
