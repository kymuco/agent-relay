"""NA-07.1: local durable Host event journal. Events are facts, not grants.

The WorkState JSON outbox is the source until SQLite commit succeeds.
No consumer, model call, network delivery or action dispatch lives here.
"""
from __future__ import annotations

import json
import re
import sqlite3
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

STATUS_EVENTS = {
    "queued": "work.accepted", "running": "work.started",
    "completed": "work.completed", "failed": "work.failed",
    "needs_review": "work.needs_review", "interrupted": "work.interrupted",
    "stopped": "work.stopped",
}


def transition_event(agent_id: str, record: Mapping[str, Any]) -> dict:
    """Capture persisted Host status, not a claim of successful verification."""
    status = record["status"]
    payload = {"project": record["project"], "status": status,
               "stage": record["stage"], "repository": record.get("repository", ""),
               "branch": record.get("branch", ""), "remote_verified": False}
    if isinstance(record.get("mission_id"), str):
        payload["mission_id"] = record["mission_id"]
    result = record.get("result")
    if isinstance(result, dict) and status not in ("queued", "running"):
        sha = result.get("commit_sha")
        if (result.get("remote_verified") is True and isinstance(sha, str)
                and re.fullmatch(r"[0-9a-f]{40}", sha)
                and payload["repository"] and result.get("repository") == payload["repository"]
                and result.get("branch") and
                (not payload["branch"] or result["branch"] == payload["branch"])):
            payload.update(remote_verified=True, commit_sha=sha, branch=result["branch"])
            ci = result.get("ci")
            if isinstance(ci, dict) and ci.get("commit_sha") == sha:
                payload["ci_status"] = ci.get("status")
    return {"schema_version": 1, "event_id": uuid.uuid4().hex,
            "event_type": STATUS_EVENTS[status], "source": "host",
            "agent_id": agent_id, "work_id": record["id"],
            "occurred_at": datetime.now(timezone.utc).isoformat(), "payload": payload}


class EventJournal:
    """Append-only local journal; stable event IDs, ordered cursor, no live handles."""

    def __init__(self, filename: str | Path, agent_id: str):
        if not isinstance(agent_id, str) or not agent_id:
            raise ValueError("Event journal requires agent identity")
        self.path = Path(filename)
        if self.path.is_symlink():
            raise ValueError("Event journal must not be a symbolic link")
        self.agent_id = agent_id
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS identity (slot INTEGER PRIMARY KEY CHECK(slot=1), agent_id TEXT NOT NULL)")
            db.execute("INSERT OR IGNORE INTO identity VALUES (1, ?)", (agent_id,))
            self._check_identity(db)
            db.execute("""CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL UNIQUE, body TEXT NOT NULL)""")

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=0.1)
        try:
            db.execute("PRAGMA synchronous=FULL")
        except BaseException:
            db.close()
            raise
        return db

    def _check_identity(self, db):
        if db.execute("SELECT agent_id FROM identity WHERE slot=1").fetchone() != (self.agent_id,):
            raise ValueError("Event journal identity mismatch")

    def validate(self, event: dict) -> None:
        if (not isinstance(event, dict) or event.get("schema_version") != 1
                or event.get("agent_id") != self.agent_id or event.get("source") != "host"
                or not isinstance(event.get("event_id"), str)
                or not re.fullmatch(r"[0-9a-f]{32}", event["event_id"])
                or type(event.get("work_id")) is not int or event["work_id"] <= 0
                or not isinstance(event.get("payload"), dict)
                or event["payload"].get("status") not in STATUS_EVENTS
                or event.get("event_type") != STATUS_EVENTS[event["payload"]["status"]]):
            raise ValueError("Invalid Host event")

    def append(self, events: list[dict]) -> None:
        if not events:
            return
        with closing(self._connect()) as db, db:
            self._check_identity(db)
            for event in events:
                self.validate(event)
                body = json.dumps(event, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
                old = db.execute("SELECT body FROM events WHERE event_id=?", (event["event_id"],)).fetchone()
                if old is None:
                    db.execute("INSERT INTO events(event_id, body) VALUES (?, ?)", (event["event_id"], body))
                elif old[0] != body:
                    raise ValueError("Event identity collision")

    def read(self, *, after: int = 0, limit: int = 100) -> list[dict]:
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("Invalid event cursor")
        with closing(self._connect()) as db:
            self._check_identity(db)
            rows = db.execute("SELECT seq, body FROM events WHERE seq>? ORDER BY seq LIMIT ?",
                              (after, limit)).fetchall()
        return [{"seq": seq, **json.loads(body)} for seq, body in rows]


class AssessmentWaits:
    """One durable assessment wake-up per eligible historical Host event.

    Reuse the event journal and its transaction/identity boundary. The first
    condition is terminal CI for a verified isolated commit. Callers must
    supply the current control generation and observations from their own
    authorized acquisition route. Neither these inputs nor a claim grant
    execution. No scheduler, model dispatch, or historical settlement here.
    """

    def __init__(self, journal: EventJournal):
        if type(journal) is not EventJournal:
            raise ValueError('assessment_journal_required')
        self.journal = journal

    @contextmanager
    def _transaction(self, binding, generation=None, *, write=False):
        from work_ci_reobservation import bind_event
        if (type(binding) is not dict or binding.get('agent_id') != self.journal.agent_id
                or (write and (type(generation) is not int or not 0 <= generation < 2**63))):
            raise ValueError('assessment_wait_identity')
        with closing(self.journal._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            self.journal._check_identity(db)
            expected = bind_event(db, self.journal.agent_id, binding.get('work_id'),
                                  binding.get('repository'), binding.get('commit_sha'))
            if json.dumps(binding, sort_keys=True) != json.dumps(expected, sort_keys=True):
                raise ValueError('assessment_wait_binding')
            yield db

    @staticmethod
    def _row(db, binding):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='assessment_waits'").fetchone():
            return None
        row = db.execute('SELECT binding, generation, phase, ci FROM assessment_waits WHERE event_id=?',
                         (binding['event_id'],)).fetchone()
        if row is None:
            return None
        raw, generation, phase, raw_ci = row
        if raw != json.dumps(binding, sort_keys=True):
            raise ValueError('assessment_wait_binding')
        ci = json.loads(raw_ci) if raw_ci is not None else None
        if ((phase == 'waiting' and ci is not None)
                or (phase in ('ready', 'claimed') and ci is None)):
            raise ValueError('assessment_wait_corrupt')
        if ci is not None and not AssessmentWaits._matches(db, binding, ci):
            raise ValueError('assessment_wait_corrupt')
        return dict(schema='work.assessment-wait.v1', binding=dict(binding),
                    generation=generation, phase=phase, ci=ci,
                    condition='terminal_ci', observation_provenance='caller_supplied_not_reauthenticated',
                    goal_state='not_assessed', execution_authorized=False,
                    task_status_changed=False, semantic_certification=False)

    @staticmethod
    def _matches(db, binding, ci):
        from github_ci import ci_record
        if (type(ci) is not dict or ci.get('status') not in ('passed', 'failed', 'incomplete')
                or ci_record(ci, binding['commit_sha']) != ci):
            return False
        raw = db.execute('SELECT body FROM events WHERE event_id=?',
                         (binding['event_id'],)).fetchone()[0]
        try:
            origin = datetime.fromisoformat(json.loads(raw)['occurred_at'])
            observed = datetime.fromisoformat(ci['observed_at'])
            return (origin.utcoffset() is not None and observed.utcoffset() is not None
                    and observed >= origin)
        except (ValueError, TypeError, KeyError):
            return False

    @staticmethod
    def _pending_observations(db,generation):
        """Count root and child waits in the same admission transaction."""
        count=db.execute("""SELECT COUNT(*) FROM assessment_polls p
            JOIN assessment_waits w USING(event_id)
            WHERE w.phase='waiting' AND w.generation=? AND p.attempts<8""",
                         (generation,)).fetchone()[0]
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='native_successor_closures'").fetchone():
            count+=db.execute("""SELECT COUNT(*) FROM native_successor_closures s
                JOIN assessment_waits w USING(event_id)
                WHERE w.phase='claimed' AND w.generation=? AND s.phase='waiting'
                AND s.attempts<8""",(generation,)).fetchone()[0]
        return count

    def arm(self, binding, generation, *, poll=None, context=None, max_pending=1):
        """Explicitly retain a waiting condition; duplicate registration is a no-op."""
        if type(max_pending) is not int or max_pending not in (1,4):
            raise ValueError('assessment_wait_capacity')
        with self._transaction(binding, generation, write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS assessment_waits (
                event_id TEXT PRIMARY KEY, binding TEXT NOT NULL,
                generation INTEGER NOT NULL CHECK(generation >= 0),
                phase TEXT NOT NULL CHECK(phase IN ('waiting','ready','claimed','revoked')),
                ci TEXT)""")
            existing = self._row(db, binding)
            if existing is not None:
                if existing['generation'] != generation:
                    raise ValueError('assessment_wait_generation_conflict')
                return False
            if context is not None:
                from native_goal_assessment import context_valid
                if poll is None or not context_valid(context):
                    raise ValueError('assessment_context_invalid')
            if poll is not None:
                origin = json.loads(db.execute('SELECT body FROM events WHERE event_id=?',
                                              (binding['event_id'],)).fetchone()[0])
                if (type(poll) is not dict or set(poll) != {'project','owner_id','chat_id','next_at'}
                        or poll['project'] != origin['payload']['project']
                        or not isinstance(poll['project'], str)
                        or not re.fullmatch(r'[a-z][a-z0-9_-]{1,31}', poll['project'])
                        or type(poll['owner_id']) is not int or not 0 < poll['owner_id'] < 2**63
                        or type(poll['chat_id']) is not int or not -2**63 < poll['chat_id'] < 0
                        or not self._valid_time(poll['next_at'])):
                    raise ValueError('assessment_poll_scope')
                db.execute("""CREATE TABLE IF NOT EXISTS assessment_polls (
                    event_id TEXT PRIMARY KEY, project TEXT NOT NULL,
                    owner_id INTEGER NOT NULL, chat_id INTEGER NOT NULL,
                    next_at INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                    settled INTEGER NOT NULL DEFAULT 0)""")
                # Bound outstanding automatic observations, not the number of
                # distinct historical conversations owned by this profile.
                if self._pending_observations(db,generation)>=max_pending:
                    return False
                db.execute('INSERT INTO assessment_polls VALUES (?,?,?,?,?,0,0)',
                           (binding['event_id'], poll['project'], poll['owner_id'],
                            poll['chat_id'], poll['next_at']))
            db.execute('INSERT INTO assessment_waits VALUES (?, ?, ?, ?, NULL)',
                       (binding['event_id'], json.dumps(binding, sort_keys=True), generation, 'waiting'))
            if context is not None:
                db.execute("""CREATE TABLE IF NOT EXISTS assessment_contexts (
                    event_id TEXT PRIMARY KEY, context TEXT NOT NULL, report TEXT)""")
                db.execute('INSERT INTO assessment_contexts VALUES (?,?,NULL)',
                           (binding['event_id'],json.dumps(context,sort_keys=True)))
            return True

    def offer(self, binding, ci, generation):
        """Latch the first matching terminal observation; pending is not a wake-up."""
        with self._transaction(binding, generation, write=True) as db:
            row = self._row(db, binding)
            if (row is None or row['phase'] != 'waiting' or row['generation'] != generation
                    or self._context_row(db,binding) is not None
                    or not self._matches(db, binding, ci)):
                return False
            db.execute("UPDATE assessment_waits SET phase='ready', ci=? WHERE event_id=?",
                       (json.dumps(ci, sort_keys=True), binding['event_id']))
            return True

    def claim(self, binding, generation):
        """Consume a ready assessment once, durably, before returning its data."""
        with self._transaction(binding, generation, write=True) as db:
            row = self._row(db, binding)
            if (row is None or row['phase'] != 'ready' or row['generation'] != generation
                    or self._context_row(db,binding) is not None):
                return None
            db.execute("UPDATE assessment_waits SET phase='claimed' WHERE event_id=?",
                       (binding['event_id'],))
            return dict(row, phase='claimed')

    def revoke(self, binding, generation):
        """Cancel a not-yet-consumed wait; cannot undo a claim already returned."""
        with self._transaction(binding, generation, write=True) as db:
            row = self._row(db, binding)
            if (row is None or row['phase'] not in ('waiting', 'ready')
                    or generation < row['generation']):
                return False
            db.execute("UPDATE assessment_waits SET phase='revoked' WHERE event_id=?",
                       (binding['event_id'],))
            return True

    def read(self, binding):
        with self._transaction(binding) as db:
            return self._row(db, binding)


    @staticmethod
    def _valid_time(now):
        return type(now) is int and 0 <= now <= 9999999999

    def reserve_poll(self, generation, now, allowed):
        """Reserve one bounded, read-only request before releasing the DB lock.

        A crash consumes this attempt, not the entire wait. A later request
        is a fresh observation, never replay of a model or repository write.
        allowed is a local scope predicate, not a network or control callback.
        """
        from work_ci_reobservation import bind_event
        if type(generation) is not int or not 0 <= generation < 2**63 or not self._valid_time(now):
            raise ValueError('assessment_poll_identity')
        with closing(self.journal._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            self.journal._check_identity(db)
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='assessment_polls'").fetchone():
                return None
            row = db.execute("""SELECT w.binding,p.project,p.owner_id,p.chat_id,p.attempts
                FROM assessment_polls p JOIN assessment_waits w USING(event_id)
                WHERE w.phase='waiting' AND w.generation=? AND p.next_at<=? AND p.attempts<8
                ORDER BY p.next_at,p.event_id LIMIT 1""", (generation, now)).fetchone()
            if row is None:
                return None
            raw, project, owner, chat, attempts = row
            binding = json.loads(raw)
            expected = bind_event(db, self.journal.agent_id, binding['work_id'],
                                  binding['repository'], binding['commit_sha'])
            if raw != json.dumps(expected, sort_keys=True) or self._row(db,binding) is None:
                raise ValueError('assessment_poll_binding')
            origin = json.loads(db.execute('SELECT body FROM events WHERE event_id=?',
                                          (binding['event_id'],)).fetchone()[0])
            if project != origin['payload']['project']:
                raise ValueError('assessment_poll_project')
            reservation = dict(binding=binding, generation=generation, project=project,
                               owner_id=owner, chat_id=chat, attempt=attempts+1)
            if not allowed(reservation):
                db.execute("UPDATE assessment_waits SET phase='revoked' WHERE event_id=?",
                           (binding['event_id'],))
                return None
            db.execute('UPDATE assessment_polls SET attempts=?,next_at=? WHERE event_id=?',
                       (attempts+1, min(now+60,9999999999), binding['event_id']))
            return reservation

    def finish_poll(self, reservation, ci, now):
        """Latch a matching terminal observation, or defer the next read."""
        from github_ci import ci_record
        binding = reservation['binding']
        generation = reservation['generation']
        if not self._valid_time(now) or type(reservation.get('attempt')) is not int:
            raise ValueError('assessment_poll_identity')
        with self._transaction(binding,generation,write=True) as db:
            row = self._row(db,binding)
            if row is None or row['phase'] != 'waiting' or row['generation'] != generation:
                return False
            poll = db.execute('SELECT project,owner_id,chat_id,attempts,settled,next_at '
                              'FROM assessment_polls WHERE event_id=?',
                              (binding['event_id'],)).fetchone()
            if poll is None:
                return False
            project,owner,chat,attempts,settled,next_at = poll
            if (project,owner,chat,attempts) != (reservation['project'],reservation['owner_id'],
                    reservation['chat_id'],reservation['attempt']) or settled >= attempts:
                return False
            if ci is None or ci_record(ci,binding['commit_sha']) != ci:
                return False
            if ci['status'] in ('passed','failed','incomplete'):
                if not self._matches(db,binding,ci):
                    return False
                db.execute("UPDATE assessment_waits SET phase='ready',ci=? WHERE event_id=?",
                           (json.dumps(ci,sort_keys=True),binding['event_id']))
            delay = 300 if ci['status']=='unavailable' else 60
            if ci.get('unavailable_reason')=='rate_limit_exhausted':
                next_at = max(next_at, ci.get('retry_not_before') or now+3600)
            elif ci['status']=='not_configured':
                # No workflow is registered: do not poll forever.
                attempts = 8
            db.execute('UPDATE assessment_polls SET settled=?,attempts=?,next_at=? WHERE event_id=?',
                       (attempts,attempts,min(max(next_at,now+delay),9999999999),binding['event_id']))
            return True


    @staticmethod
    def _context_row(db,binding):
        from native_goal_assessment import context_valid, report_record
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='assessment_contexts'").fetchone():
            return None
        row=db.execute('SELECT context,report FROM assessment_contexts WHERE event_id=?',
                       (binding['event_id'],)).fetchone()
        if row is None:
            return None
        context=json.loads(row[0])
        report=json.loads(row[1]) if row[1] is not None else None
        if not context_valid(context) or (report is not None and report_record(report,binding)!=report):
            raise ValueError('assessment_context_corrupt')
        return context,report

    def _assessment_claim(self,db,binding):
        row=self._row(db,binding)
        context=self._context_row(db,binding)
        if row is None or context is None:
            return None
        poll=db.execute('SELECT project,owner_id,chat_id,attempts,settled FROM assessment_polls WHERE event_id=?',
                        (binding['event_id'],)).fetchone()
        if poll is None or poll[3]<=0 or poll[3]!=poll[4]:
            return None
        return dict(row,project=poll[0],owner_id=poll[1],chat_id=poll[2],
                    context=context[0])

    def reserve_assessment(self,generation,allowed,*,work_id=None):
        """One durable reservation before a model call; no retry on ambiguity."""
        from work_ci_reobservation import bind_event
        if (type(generation) is not int or not 0<=generation<2**63
                or (work_id is not None and (type(work_id) is not int or not 0<work_id<2**63))):
            raise ValueError('assessment_generation')
        with closing(self.journal._connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            self.journal._check_identity(db)
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='assessment_contexts'").fetchone():
                return None
            rows=db.execute("""SELECT w.binding FROM assessment_waits w
                JOIN assessment_contexts c USING(event_id)
                WHERE w.phase='ready' AND w.generation=? AND c.report IS NULL
                AND (? IS NULL OR json_extract(w.binding,'$.work_id')=?)
                ORDER BY json_extract(w.binding,'$.work_id') DESC LIMIT 32""",(generation,work_id,work_id)).fetchall()
            for (raw,) in rows:
                binding=json.loads(raw)
                expected=bind_event(db,self.journal.agent_id,binding['work_id'],
                                    binding['repository'],binding['commit_sha'])
                if raw!=json.dumps(expected,sort_keys=True):
                    raise ValueError('assessment_wait_binding')
                claim=self._assessment_claim(db,binding)
                if claim is None or not allowed(claim):
                    continue
                db.execute("UPDATE assessment_waits SET phase='claimed' WHERE event_id=?",
                           (binding['event_id'],))
                return dict(claim,phase='claimed')
            return None

    def finish_assessment(self,claim,report):
        from native_goal_assessment import report_record
        binding=claim['binding']
        with self._transaction(binding,claim['generation'],write=True) as db:
            actual=self._assessment_claim(db,binding)
            context=self._context_row(db,binding)
            if (actual is None or actual['phase']!='claimed' or actual!=claim
                    or context is None or context[1] is not None
                    or report_record(report,binding) is None):
                return False
            db.execute('UPDATE assessment_contexts SET report=? WHERE event_id=?',
                       (json.dumps(report,sort_keys=True),binding['event_id']))
            return True

    @staticmethod
    def project_assessment(db,binding):
        """Project a previously validated event binding in a read transaction."""
        row=AssessmentWaits._row(db,binding)
        context=AssessmentWaits._context_row(db,binding)
        if row is None or context is None:
            return None
        report=context[1]
        phase=('returned' if report is not None else 'unknown'
               if row['phase']=='claimed' else row['phase'])
        result=dict(schema='work.goal-assessment.v1',binding=dict(binding),
                    phase=phase,report=report,semantic_certification=False,
                    execution_authorized=False,task_status_changed=False)
        successor=AssessmentWaits._successor_row(db,binding)
        if successor is not None:
            closure=AssessmentWaits._closure_row(db,binding,successor)
            if closure is not None:
                phase=closure['phase']
                if phase=='claimed':
                    phase='returned' if closure['report'] is not None else 'unknown'
                elif phase=='waiting' and closure['attempts']>=8:
                    phase='exhausted'
                successor['closure']=dict(phase=phase,commit_sha=closure['commit_sha'],
                    ci=closure['ci'],report=closure['report'],attempts=closure['attempts'],
                    execution_authorized=False,semantic_certification=False)
            result['successor']=successor
        return result

    def assessment_result(self,binding):
        """No raw request or conversation identifier in the result projection."""
        with self._transaction(binding) as db:
            return self.project_assessment(db,binding)


    @staticmethod
    def _successor_row(db,binding):
        from native_successor import result_record
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='native_successors'").fetchone():
            return None
        row=db.execute('SELECT result FROM native_successors WHERE event_id=?',
                       (binding['event_id'],)).fetchone()
        if row is None:
            return None
        value=json.loads(row[0]) if row[0] is not None else None
        if value is not None and result_record(value,binding)!=value:
            raise ValueError('native_successor_corrupt')
        return dict(phase='unknown' if value is None else 'returned',result=value,
                    execution_authorized=False,semantic_certification=False)

    def reserve_successor(self,generation,allowed):
        """Consume the original one-repair grant before any network dispatch."""
        from native_successor import eligible
        from work_ci_reobservation import bind_event
        if type(generation) is not int or not 0<=generation<2**63:
            raise ValueError('native_successor_generation')
        with closing(self.journal._connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            self.journal._check_identity(db)
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='assessment_contexts'").fetchone():
                return None
            # Native successors require isolated activity contexts (four slots).
            # Host holds its single native worker lock from this reservation
            # through settlement; the same lock covers initial work and arm().
            # Other pollers can release slots, not add them. Unknown repair
            # reservations after a crash are not outstanding observations.
            if self._pending_observations(db,generation)>=4:
                return None
            db.execute("""CREATE TABLE IF NOT EXISTS native_successors (
                event_id TEXT PRIMARY KEY, result TEXT)""")
            rows=db.execute("""SELECT w.binding FROM assessment_waits w
                JOIN assessment_contexts c USING(event_id)
                LEFT JOIN native_successors s USING(event_id)
                WHERE w.phase='claimed' AND w.generation=? AND c.report IS NOT NULL
                AND s.event_id IS NULL AND json_extract(c.context,'$.repair_once')=1
                ORDER BY json_extract(w.binding,'$.work_id') DESC LIMIT 32""",(generation,)).fetchall()
            for (raw,) in rows:
                binding=json.loads(raw)
                expected=bind_event(db,self.journal.agent_id,binding['work_id'],
                                    binding['repository'],binding['commit_sha'])
                if raw!=json.dumps(expected,sort_keys=True):
                    raise ValueError('assessment_wait_binding')
                claim=self._assessment_claim(db,binding)
                report=self._context_row(db,binding)[1]
                if claim is None or not eligible(claim,report):
                    continue
                claim=dict(claim,proposal=report)
                if not allowed(claim):
                    continue
                db.execute('INSERT INTO native_successors VALUES (?,NULL)',(binding['event_id'],))
                return claim
            return None

    def finish_successor(self,claim,result):
        from native_successor import eligible,result_record
        binding=claim['binding']
        with self._transaction(binding,claim['generation'],write=True) as db:
            actual=self._assessment_claim(db,binding)
            stored=self._context_row(db,binding)
            row=self._successor_row(db,binding)
            if (actual is None or stored is None or not eligible(actual,stored[1])
                    or dict(actual,proposal=stored[1])!=claim
                    or row is None or row['phase']!='unknown'
                    or result_record(result,binding) is None):
                return False
            db.execute('UPDATE native_successors SET result=? WHERE event_id=?',
                       (json.dumps(result,sort_keys=True),binding['event_id']))
            if result['status']=='verified_commit':
                self._open_closure(db,binding,result,actual['ci'])
            return True

    @staticmethod
    def _child_ci_valid(ci,result,root_ci):
        from github_ci import ci_record
        if ci is None or ci_record(ci,result['commit_sha'])!=ci:
            return False
        observed=datetime.fromisoformat(ci['observed_at'])
        floor=datetime.fromisoformat(root_ci['observed_at'])
        if result['ci'] is not None:
            floor=max(floor,datetime.fromisoformat(result['ci']['observed_at']))
        return observed>=floor

    @staticmethod
    def _open_closure(db,binding,result,root_ci):
        """Attach one child wait atomically to a verified repair receipt."""
        db.execute("""CREATE TABLE IF NOT EXISTS native_successor_closures (
            event_id TEXT PRIMARY KEY, commit_sha TEXT NOT NULL,
            phase TEXT NOT NULL CHECK(phase IN ('waiting','ready','claimed','revoked','exhausted')),
            ci TEXT, report TEXT, next_at INTEGER NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0, settled INTEGER NOT NULL DEFAULT 0)""")
        ci=result['ci']
        if not AssessmentWaits._child_ci_valid(ci,result,root_ci):
            ci=None
        phase='waiting'
        next_at=0
        if ci is not None:
            if ci['status'] in ('passed','failed','incomplete'):
                phase='ready'
            elif ci['status']=='not_configured':
                phase='exhausted'
            elif ci.get('unavailable_reason')=='rate_limit_exhausted':
                next_at=min(ci.get('retry_not_before') or
                            max(0,int(datetime.fromisoformat(ci['observed_at']).timestamp())+3600),
                            9999999999)
        db.execute('INSERT INTO native_successor_closures VALUES (?,?,?,?,NULL,?,0,0)',
                   (binding['event_id'],result['commit_sha'],phase,
                    json.dumps(ci,sort_keys=True) if ci is not None else None,next_at))

    @staticmethod
    def _closure_row(db,binding,successor=None):
        from native_goal_assessment import report_record
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='native_successor_closures'").fetchone():
            return None
        row=db.execute('SELECT commit_sha,phase,ci,report,next_at,attempts,settled '
                       'FROM native_successor_closures WHERE event_id=?',
                       (binding['event_id'],)).fetchone()
        if row is None:
            return None
        sha,phase,raw_ci,raw_report,next_at,attempts,settled=row
        successor=successor if successor is not None else AssessmentWaits._successor_row(db,binding)
        root=AssessmentWaits._row(db,binding)
        result=successor['result'] if successor is not None else None
        ci=json.loads(raw_ci) if raw_ci is not None else None
        report=json.loads(raw_report) if raw_report is not None else None
        terminal=ci is not None and ci.get('status') in ('passed','failed','incomplete') if type(ci) is dict else False
        if (not result or result['status']!='verified_commit' or sha!=result['commit_sha']
                or root is None or root['phase']!='claimed'
                or root['ci']['status']!='failed'
                or phase not in ('waiting','ready','claimed','revoked','exhausted')
                or not AssessmentWaits._valid_time(next_at)
                or type(attempts) is not int or type(settled) is not int
                or not 0<=settled<=attempts<=8
                or (ci is not None and not AssessmentWaits._child_ci_valid(ci,result,root['ci']))
                or (phase in ('ready','claimed') and (not terminal or attempts!=settled))
                or (phase in ('waiting','exhausted') and terminal)
                or (report is not None and (phase!='claimed' or
                    report_record(report,dict(binding,commit_sha=sha))!=report))):
            raise ValueError('native_successor_closure_corrupt')
        return dict(commit_sha=sha,phase=phase,ci=ci,report=report,next_at=next_at,
                    attempts=attempts,settled=settled)

    def _closure_claim(self,db,binding):
        from native_successor import eligible
        root=self._assessment_claim(db,binding)
        stored=self._context_row(db,binding)
        closure=self._closure_row(db,binding)
        if (root is None or stored is None or closure is None
                or not eligible(root,stored[1])):
            return None
        return dict(root,root_ci=root['ci'],ci=closure['ci'],
                    commit_sha=closure['commit_sha'],phase=closure['phase'])

    def _closure_candidates(self,db,generation,phase,now=None):
        from work_ci_reobservation import bind_event
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='native_successor_closures'").fetchone():
            return
        query="""SELECT w.binding FROM native_successor_closures s
            JOIN assessment_waits w USING(event_id)
            WHERE w.phase='claimed' AND w.generation=? AND s.phase=?"""
        args=[generation,phase]
        if now is not None:
            query+=" AND s.next_at<=? AND s.attempts<8"
            args.append(now)
        query+=" ORDER BY s.next_at,s.event_id"
        for (raw,) in db.execute(query,args).fetchall():
            binding=json.loads(raw)
            expected=bind_event(db,self.journal.agent_id,binding['work_id'],
                                binding['repository'],binding['commit_sha'])
            if raw!=json.dumps(expected,sort_keys=True):
                raise ValueError('assessment_wait_binding')
            claim=self._closure_claim(db,binding)
            if claim is not None:
                yield claim

    def reserve_successor_poll(self,generation,now,allowed):
        """Reserve a bounded fresh read of the child; never another repair."""
        if type(generation) is not int or not 0<=generation<2**63 or not self._valid_time(now):
            raise ValueError('native_successor_poll_identity')
        with closing(self.journal._connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            self.journal._check_identity(db)
            for claim in self._closure_candidates(db,generation,'waiting',now):
                binding=claim['binding']
                closure=self._closure_row(db,binding)
                reservation=dict(claim,attempt=closure['attempts']+1)
                if not allowed(reservation):
                    continue
                db.execute('UPDATE native_successor_closures SET attempts=?,next_at=? WHERE event_id=?',
                           (reservation['attempt'],min(now+60,9999999999),binding['event_id']))
                return reservation
            return None

    def finish_successor_poll(self,reservation,ci,now):
        if not self._valid_time(now) or type(reservation.get('attempt')) is not int:
            raise ValueError('native_successor_poll_identity')
        binding=reservation['binding']
        with self._transaction(binding,reservation['generation'],write=True) as db:
            claim=self._closure_claim(db,binding)
            closure=self._closure_row(db,binding)
            if (claim is None or closure is None or claim['phase']!='waiting'
                    or dict(claim,attempt=closure['attempts'])!=reservation
                    or closure['settled']>=closure['attempts']):
                return False
            result=self._successor_row(db,binding)['result']
            if (not self._child_ci_valid(ci,result,claim['root_ci'])
                    or (closure['ci'] is not None and
                        datetime.fromisoformat(ci['observed_at'])<
                        datetime.fromisoformat(closure['ci']['observed_at']))):
                return False
            phase='waiting'
            if ci['status'] in ('passed','failed','incomplete'):
                phase='ready'
            elif ci['status']=='not_configured' or closure['attempts']>=8:
                phase='exhausted'
            delay=300 if ci['status']=='unavailable' else 60
            next_at=max(closure['next_at'],now+delay)
            if ci.get('unavailable_reason')=='rate_limit_exhausted':
                next_at=max(next_at,ci.get('retry_not_before') or now+3600)
            db.execute('UPDATE native_successor_closures SET phase=?,ci=?,settled=attempts,next_at=? '
                       'WHERE event_id=?',(phase,json.dumps(ci,sort_keys=True),
                       min(next_at,9999999999),binding['event_id']))
            return True

    def reserve_successor_assessment(self,generation,allowed):
        """Consume the read-only assessment reservation before model dispatch."""
        if type(generation) is not int or not 0<=generation<2**63:
            raise ValueError('native_successor_assessment_generation')
        with closing(self.journal._connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            self.journal._check_identity(db)
            for claim in self._closure_candidates(db,generation,'ready'):
                if not allowed(claim):
                    continue
                db.execute("UPDATE native_successor_closures SET phase='claimed' WHERE event_id=?",
                           (claim['binding']['event_id'],))
                return dict(claim,phase='claimed')
            return None

    def finish_successor_assessment(self,claim,report):
        from native_goal_assessment import report_record
        binding=claim['binding']
        with self._transaction(binding,claim['generation'],write=True) as db:
            actual=self._closure_claim(db,binding)
            closure=self._closure_row(db,binding)
            if (actual is None or actual!=claim or claim['phase']!='claimed'
                    or closure['report'] is not None
                    or report_record(report,dict(binding,commit_sha=claim['commit_sha'])) is None):
                return False
            db.execute('UPDATE native_successor_closures SET report=? WHERE event_id=?',
                       (json.dumps(report,sort_keys=True),binding['event_id']))
            return True
