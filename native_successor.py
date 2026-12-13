"""One explicitly owner-authorized repair of an isolated Native activity.

A semantic proposal is data. The original owner message grants at most one
source repair after confirmed CI failure. No authority is inferred from the
proposal or from a successful assessment.
"""
import re

MARKER = '[repair-once] '


def repair_task(request, project):
    if type(request) is not str:
        return None
    parts = request.split(maxsplit=4)
    if (len(parts)!=5 or not re.fullmatch(r'/execute@[A-Za-z0-9_]+',parts[0],re.I)
            or parts[1:4]!=['start',project,'direct']
            or not parts[4].startswith(MARKER)):
        return None
    task=parts[4][len(MARKER):]
    return task if task.strip() else None


def eligible(claim,report):
    from native_goal_assessment import context_valid,report_record
    context=claim['context']
    binding=claim['binding']
    return (context_valid(context) and context.get('repair_once') is True
            and repair_task(context['request'],claim['project']) is not None
            and claim['phase']=='claimed' and claim['ci']['status']=='failed'
            and report_record(report,binding) is not None
            and report['goal_state']=='not_satisfied'
            and report.get('next_step',{}).get('decision')=='continue')


def result_record(value,binding):
    from github_ci import ci_record
    if type(value) is not dict or set(value)!={'status','commit_sha','ci'}:
        return None
    status,sha,ci=value['status'],value['commit_sha'],value['ci']
    if type(sha) is not str:
        return None
    if status=='verified_commit':
        if (not re.fullmatch('[0-9a-f]{40}',sha) or sha==binding['commit_sha']
                or (ci is not None and ci_record(ci,sha)!=ci)):
            return None
    elif status=='no_change':
        if sha!=binding['commit_sha'] or ci is not None:
            return None
    elif status=='not_dispatched':
        if sha!='' or ci is not None:
            return None
    elif status=='unverified':
        if (sha and not re.fullmatch('[0-9a-f]{40}',sha)) or ci is not None:
            return None
    else:
        return None
    return dict(value)


def run_repair(binding,*,check_head,identity,observe,send,permitted):
    """One effectful turn after a fresh failure and exact head check.

    Inputs are Host acquisition callbacks, not model evidence. No retry,
    rollback, merge, or assertion that provider permissions are sandboxed.
    """
    from github_ci import ci_record
    base=binding['commit_sha']
    def result(status,sha='',ci=None):
        return dict(status=status,commit_sha=sha,ci=ci)
    if not permitted():
        return result('not_dispatched')
    old=identity(base)
    if (not old or old.get('sha')!=base
            or not re.fullmatch('[0-9a-f]{40}',old.get('tree',''))
            or not permitted()):
        return result('not_dispatched')
    fresh=observe(base)
    if (fresh is None or ci_record(fresh,base)!=fresh or fresh['status']!='failed'
            or not permitted() or not check_head(base) or not permitted()):
        return result('not_dispatched')
    report=send(fresh)
    if not permitted():
        return None
    if report is None or report.repository!=binding['repository']:
        return result('unverified')
    if report.status in ('blocked','unchanged'):
        return (result('no_change',base) if check_head(base) and permitted()
                else result('unverified'))
    sha=report.commit_sha
    if (report.status!='ready' or report.branch!=binding['branch']
            or not isinstance(sha,str) or not re.fullmatch('[0-9a-f]{40}',sha)
            or sha==base):
        return result('unverified')
    if (not report.verification or report.verification.get('route')!='cloud'
            or report.artifacts):
        return result('unverified',sha)
    child=identity(sha)
    if (not permitted() or not child or child.get('sha')!=sha
            or child.get('parents')!=[base]
            or not re.fullmatch('[0-9a-f]{40}',child.get('tree',''))
            or child['tree']==old['tree'] or not check_head(sha) or not permitted()):
        return result('unverified',sha)
    ci=observe(sha)
    if not permitted():
        return None
    if ci is not None and ci_record(ci,sha)!=ci:
        ci=None
    return result('verified_commit',sha,ci)
