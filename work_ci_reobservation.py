"""Explicit historical CI observation; no work dispatch or settlement."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

from github_ci import observe_ci, ci_record

TERMINAL = ('work.completed', 'work.failed', 'work.stopped',
            'work.interrupted', 'work.needs_review')
PROTECTED = ('gateway_route_fence', 'gateway_authorities', 'mission_gateway_bindings',
             'gateway_operations', 'mission_gateway_loops')


def readonly(path):
    path = Path(path)
    if not path.is_file() or path.resolve() != path.absolute():
        raise ValueError('journal_unavailable')
    return sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=2)


def bind_event(db, agent_id, work_id, repo, sha):
    """Select one exact previously verified, non-mission terminal event."""
    if (not isinstance(agent_id, str) or not re.fullmatch(r'bot-[1-9][0-9]{0,19}', agent_id)
            or type(work_id) is not int or not 0 < work_id < 2**63
            or not isinstance(repo, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}', repo)
            or any(p in ('.', '..') for p in repo.split('/'))
            or not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{40}', sha)):
        raise ValueError('historical_identity_invalid')
    if db.execute('SELECT agent_id FROM identity WHERE slot=1').fetchall() != [(agent_id,)]:
        raise ValueError('historical_journal_identity')
    for table in PROTECTED:
        if (db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone()
                and db.execute('SELECT 1 FROM ' + table + ' LIMIT 1').fetchone()):
            raise ValueError('protected_history_not_supported')
    rows = db.execute("SELECT event_id, body FROM events WHERE json_extract(body,'$.work_id')=? "
                      "AND json_extract(body,'$.event_type') IN (?,?,?,?,?) LIMIT 2",
                      (work_id, *TERMINAL)).fetchall()
    if len(rows) != 1:
        raise ValueError('historical_terminal_event_unavailable')
    event_id, raw = rows[0]
    event = json.loads(raw)
    payload = event.get('payload')
    if (type(event.get('schema_version')) is not int or event['schema_version'] != 1
            or event.get('source') != 'host' or event.get('agent_id') != agent_id
            or type(event.get('work_id')) is not int or event['work_id'] != work_id
            or not isinstance(event_id, str) or not re.fullmatch(r'[0-9a-f]{32}', event_id)
            or event.get('event_id') != event_id or event.get('event_type') != 'work.needs_review'
            or type(payload) is not dict or payload.get('status') != 'needs_review'
            or 'mission_id' in payload or 'mission_evidence' in payload
            or payload.get('remote_verified') is not True or payload.get('repository') != repo
            or payload.get('commit_sha') != sha or payload.get('ci_status') not in ('unavailable', 'pending', 'not_run')
            or not isinstance(payload.get('branch'), str)
            or not re.fullmatch('agentrelay/' + agent_id + r'/[0-9a-f]{32}', payload['branch'])):
        raise ValueError('historical_event_not_eligible')
    return dict(agent_id=agent_id, work_id=work_id, event_id=event_id,
                event_sha256=hashlib.sha256(raw.encode('utf-8')).hexdigest(),
                repository=repo, branch=payload['branch'], commit_sha=sha,
                prior_ci_status=payload['ci_status'])


def reobserve(binding):
    """Observe only the bound SHA/ref; does not claim current branch lineage."""
    sha = binding['commit_sha']
    ci = observe_ci(binding['repository'], binding['branch'], sha,
                    wait_seconds=0, permitted=lambda: True)
    if ci_record(ci, sha) != ci or ci is None:
        raise ValueError('historical_ci_invalid')
    return dict(schema='work.ci-reobservation.v1', binding=dict(binding), ci=ci,
                evidence_kind='historical_workflow_status_only',
                task_status_changed=False, current_branch_verified=False,
                semantic_certification=False, execution_authorized=False)


def save_receipt(path, receipt):
    """Atomic exclusive publication; an existing receipt is never replaced."""
    path = Path(path)
    if path.exists() or path.is_symlink() or path.parent.resolve() != path.parent.absolute():
        raise FileExistsError('receipt_path_unavailable')
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         prefix='.ci-reobservation-', delete=False) as f:
            tmp = Path(f.name)
            json.dump(receipt, f, ensure_ascii=False, sort_keys=True)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.link(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def main():
    from agent_profile import profile_directory
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', required=True)
    parser.add_argument('--work-id', type=int, required=True)
    parser.add_argument('--repository', required=True)
    parser.add_argument('--commit', required=True)
    parser.add_argument('--output', type=Path, required=True, help='New receipt file; never overwrite')
    args = parser.parse_args()
    try:
        directory = profile_directory(args.profile)
        with closing(readonly(directory.parent / 'ownership.sqlite3')) as db:
            rows = db.execute('SELECT bot_id FROM profiles WHERE profile=?', (args.profile,)).fetchall()
            if len(rows) != 1 or type(rows[0][0]) is not int or rows[0][0] <= 0:
                raise ValueError('profile_identity_unavailable')
        agent_id = 'bot-' + str(rows[0][0])
        output = args.output.absolute()
        if (output.exists() or output.is_symlink() or output.parent.resolve() != output.parent
                or output.suffix.lower() != '.json'):
            raise ValueError('receipt_path_unavailable')
        with closing(readonly(directory / 'work.json.events.sqlite3')) as db:
            db.execute('PRAGMA query_only=ON')
            db.execute('BEGIN')
            binding = bind_event(db, agent_id, args.work_id, args.repository, args.commit)
        receipt = reobserve(binding)
        save_receipt(output, receipt)
        print(json.dumps(receipt, ensure_ascii=True, sort_keys=True))
        return 0 if receipt['ci']['status'] == 'passed' else 2
    except (OSError, ValueError, TypeError, KeyError, AttributeError, sqlite3.Error):
        print(json.dumps({'status': 'blocked', 'reason': 'binding_observation_or_output_unavailable'}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
