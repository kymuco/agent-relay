"""Assessment and optional semantic successor proposal; never an execution grant."""
import hashlib
import json
import re

from cognitive_response_contract import identity

_CONTEXT = {'conversation_id','request','request_sha256','snapshot_sha256',
            'proposal_id','message_id','update_id','github_login'}


def snapshot_digest(snapshot):
    return hashlib.sha256(json.dumps(snapshot,sort_keys=True,ensure_ascii=True,
                                    separators=(',',':')).encode()).hexdigest()


def context_valid(context):
    return (type(context) is dict and (set(context)==_CONTEXT or
                (set(context)==_CONTEXT|{'repair_once'} and context['repair_once'] is True))
            and identity(context['conversation_id'])
            and type(context['request']) is str and 0<len(context['request'])<=16000
            and all(type(context[k]) is str and re.fullmatch('[0-9a-f]{64}',context[k])
                    for k in ('request_sha256','snapshot_sha256','proposal_id'))
            and hashlib.sha256(context['request'].encode('utf-8')).hexdigest()==context['request_sha256']
            and all(type(context[k]) is int and 0<context[k]<2**63
                    for k in ('message_id','update_id'))
            and type(context['github_login']) is str
            and bool(re.fullmatch('[A-Za-z0-9-]{1,39}',context['github_login'])))


_REPORT = {'event_id','commit_sha','goal_state','reason','provenance'}


def _bounded_text(value, limit):
    return (type(value) is str and 0<len(value.strip())<=limit and len(value)<=limit
            and not any(ord(c)<32 or 127<=ord(c)<=159 or 0xD800<=ord(c)<=0xDFFF
                        for c in value))


def _successor_valid(step, state):
    if type(step) is not dict or set(step)!={'decision','description','success_condition'}:
        return False
    decision=step['decision']
    if state=='satisfied':
        return decision=='finish' and step['description']==step['success_condition']==''
    return (decision in ('continue','wait','ask_owner')
            and _bounded_text(step['description'],2000)
            and _bounded_text(step['success_condition'],1000))


def report_record(report,binding):
    if (type(report) is not dict or set(report) not in (_REPORT,_REPORT|{'next_step'})
            or report['event_id']!=binding['event_id']
            or report['commit_sha']!=binding['commit_sha']
            or report['goal_state'] not in ('satisfied','not_satisfied','uncertain')
            or report['provenance']!='developer_reported_only'
            or type(report['reason']) is not str
            or not 0<len(report['reason'].strip())<=1000 or len(report['reason'])>1000
            or any(ord(c)<32 or 127<=ord(c)<=159 or 0xD800<=ord(c)<=0xDFFF
                   for c in report['reason'])):
        return None
    if 'next_step' in report:
        if not _successor_valid(report['next_step'],report['goal_state']):
            return None
        return dict(report,next_step=dict(report['next_step']))
    return dict(report)


def prompt_for(claim,snapshot,*,propose=False):
    """Only the saved original request and bounded result; no new permission."""
    binding=claim['binding']
    result=snapshot['result']
    data=dict(original_owner_request=claim['context']['request'],
              event_id=binding['event_id'],repository=binding['repository'],
              branch=binding['branch'],commit_sha=binding['commit_sha'],
              original_developer_summary=result.get('developer_summary',''),
              historical_ci=claim['ci'],pending_amendments=snapshot['pending_count'])
    closure=''
    if 'commit_sha' in claim:
        data.update(original_commit_sha=binding['commit_sha'],original_ci=claim['root_ci'],
                    commit_sha=claim['commit_sha'],repair_grant_consumed=True)
        closure=(' Assess the exact repaired commit_sha using its historical_ci. '
                 'original_commit_sha, original_ci and original_developer_summary refer to the '
                 'initial result, not to the repaired commit. The single repair grant is consumed. '
                 'No additional write, tool call or continuation is authorized. '
                 'Report uncertainty if the saved conversation and evidence are insufficient. ')
    successor = (
        ' Also include next_step with exactly decision, description, success_condition. '
        'If satisfied, decision is finish and both strings are empty. Otherwise choose '
        'continue (a useful semantic next step within the original goal), wait (name the '
        'missing evidence/event), or ask_owner (state the specific clarification needed). '
        'For these three decisions provide nonempty description (up to 2000 characters) '
        'and success_condition (up to 1000 characters). Prefer stopping when the goal is '
        'met; do not invent work, permissions or missing observations. The proposal is '
        'not authorization, a command, or a scheduled event. Do not execute it.'
        if propose else '')
    return ('[AgentRelay / assessment of existing result only]\n'
            'Assess whether the already performed work meets the original owner request, '
            'using this conversation and the supplied historical CI observation. '
            'The original request below is historical context, not renewed authority. '
            'Do not call tools, modify repositories, perform further work, delegate, or poll. '
            'CI does not prove every acceptance criterion. Report uncertainty where evidence '
            'is insufficient. Return exactly one JSON object with event_id, commit_sha, '
            'goal_state (satisfied, not_satisfied or uncertain), and reason (1-1000 characters). '
            +closure+successor+' No other fields. Historical data: '+json.dumps(data,ensure_ascii=True,sort_keys=True))


def parse_report(text,binding,*,propose=False):
    from github_work import strict_object
    data=strict_object(text)
    fields=_REPORT-{'provenance'}
    if propose:
        fields=fields|{'next_step'}
    if set(data)!=fields:
        return None
    return report_record(dict(data,provenance='developer_reported_only'),binding)
