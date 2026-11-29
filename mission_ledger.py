"""NA-07.6.3.4.2: unified task ledger, observational only.

Legacy dispatch/results/reviews remain the source of truth for tasks 1 and 2.
SQL views are a non-copying migration: historical and new legacy transitions
are visible immediately, without dual writes or backfilling invented facts.
Native tasks 3..30 share the same ledger with immutable per-task admissions.
The ledger remains observational; only MissionStore reserves execution.
"""
from __future__ import annotations

import json

MAX_TASKS = 30
MAX_TURNS = 200


def initialize_task_ledger(db):
    from mission_review_recovery import initialize
    initialize(db)
    # The automatic reservation cites the original grant, not a fabricated
    # second human message or continuation-preview observation.
    db.execute("""CREATE TABLE IF NOT EXISTS mission_autonomous_dispatch (
        mission_id TEXT NOT NULL, task_no INTEGER NOT NULL CHECK(task_no=2),
        candidate_body TEXT NOT NULL, reserved_at INTEGER NOT NULL,
        PRIMARY KEY(mission_id,task_no))""")
    db.execute("""CREATE TABLE IF NOT EXISTS mission_native_admissions (
        mission_id TEXT NOT NULL, task_no INTEGER NOT NULL CHECK(task_no BETWEEN 3 AND 30),
        candidate_body TEXT NOT NULL, PRIMARY KEY(mission_id,task_no))""")
    db.execute("""CREATE TABLE IF NOT EXISTS mission_verification_recovery (
        mission_id TEXT NOT NULL, task_no INTEGER NOT NULL CHECK(task_no BETWEEN 3 AND 30),
        recovery_id TEXT NOT NULL UNIQUE, chat_id INTEGER, message_id INTEGER,
        request_body TEXT NOT NULL, request_sha256 TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('ready','claimed','observed','failed','interrupted','discarded')),
        claimed_at INTEGER, ended_at INTEGER, reason TEXT,
        evidence_body TEXT, effective_body TEXT, effective_sha256 TEXT,
        PRIMARY KEY(mission_id,task_no), UNIQUE(chat_id,message_id))""")
    # IDs are (mission_id, task_no), not a mutable WorkState counter.
    db.execute("""CREATE TABLE IF NOT EXISTS mission_native_tasks (
        mission_id TEXT NOT NULL,
        task_no INTEGER NOT NULL CHECK(task_no BETWEEN 3 AND 30),
        depends_on_task_no INTEGER NOT NULL CHECK(depends_on_task_no=task_no-1),
        branch TEXT NOT NULL, proposal_sha256 TEXT NOT NULL, base_sha TEXT NOT NULL,
        decision_body TEXT NOT NULL, state TEXT NOT NULL
            CHECK(state IN ('ready','reserved','bound','returned','interrupted','discarded')),
        reserved_at INTEGER, work_id INTEGER, work_status TEXT, event_id TEXT, result_body TEXT,
        review_state TEXT, review_event_id TEXT, review_claimed_at INTEGER,
        review_decision_body TEXT, review_reason TEXT, review_checkpoint_body TEXT,
        PRIMARY KEY(mission_id,task_no), UNIQUE(mission_id,work_id),
        UNIQUE(mission_id,event_id), UNIQUE(mission_id,proposal_sha256))""")
    db.execute("""CREATE TABLE IF NOT EXISTS mission_native_task_attempts (
        mission_id TEXT NOT NULL, task_no INTEGER NOT NULL CHECK(task_no BETWEEN 3 AND 30),
        turn_no INTEGER NOT NULL CHECK(turn_no BETWEEN 3 AND 200),
        state TEXT NOT NULL CHECK(state IN ('reserved','invocation_started','report_returned',
                                            'interrupted','discarded')),
        PRIMARY KEY(mission_id,turn_no),
        FOREIGN KEY(mission_id,task_no) REFERENCES mission_native_tasks(mission_id,task_no))""")
    # All three sources have an identical schema in the view. The old
    # one-shot first reservation had no timestamp; keep it explicitly null.
    db.execute("""CREATE VIEW IF NOT EXISTS mission_task_ledger AS
        SELECT d.mission_id,1 AS task_no,NULL AS depends_on_task_no,'legacy_first' AS source,
            d.branch,d.proposal_sha256,b.base_sha,c.decision_body,NULL AS authorized_task,
            d.state,1 AS charged,NULL AS reserved_at,d.work_id,d.work_status,
            r.event_id,r.body AS result_body,
            v.state AS review_state,v.event_id AS review_event_id,v.claimed_at AS review_claimed_at,
            v.decision_body AS review_decision_body,v.reason AS review_reason,
            NULL AS review_checkpoint_body
        FROM mission_dispatch d
        LEFT JOIN mission_base b ON b.mission_id=d.mission_id AND b.work_id=d.work_id
        LEFT JOIN mission_cognition c ON c.mission_id=d.mission_id
        LEFT JOIN mission_results r ON r.mission_id=d.mission_id
        LEFT JOIN mission_reviews v ON v.mission_id=d.mission_id
        UNION ALL
        SELECT t.mission_id,2,1,'legacy_second',
            t.branch,t.proposal_sha256,t.base_sha,p.decision_body,t.task,
            t.state,CASE WHEN t.reserved_at IS NULL THEN 0 ELSE 1 END,t.reserved_at,
            t.work_id,t.work_status,t.event_id,t.result_body,
            a.state,NULL,a.claimed_at,a.decision_body,a.reason,a.checkpoint_body
        FROM mission_second_task t
        LEFT JOIN mission_continuation_preview p ON p.mission_id=t.mission_id
        LEFT JOIN mission_accumulated_reviews a ON a.mission_id=t.mission_id
        UNION ALL
        SELECT n.mission_id,n.task_no,n.depends_on_task_no,'native',
            n.branch,n.proposal_sha256,n.base_sha,n.decision_body,NULL,
            n.state,CASE WHEN n.reserved_at IS NULL THEN 0 ELSE 1 END,n.reserved_at,
            n.work_id,n.work_status,n.event_id,n.result_body,
            n.review_state,n.review_event_id,n.review_claimed_at,n.review_decision_body,
            n.review_reason,n.review_checkpoint_body
        FROM mission_native_tasks n""")
    db.execute("""CREATE VIEW IF NOT EXISTS mission_task_attempt_ledger AS
        SELECT mission_id,turn_no AS task_no,turn_no,state
        FROM mission_worker_turns WHERE turn_no IN (1,2)
        UNION ALL
        SELECT mission_id,task_no,turn_no,state FROM mission_native_task_attempts""")


def read_task_ledger(db, mission_id: str) -> list[dict]:
    """Read one transaction snapshot; preserve unverified/missing facts as such."""
    cursor = db.execute("""SELECT t.*,l.parent_sha AS proof_parent_sha,
            l.commit_sha AS proof_commit_sha,l.tree_sha AS proof_tree_sha,
            l.verified_at AS proof_verified_at
        FROM mission_task_ledger t LEFT JOIN mission_lineage l
          ON l.mission_id=t.mission_id AND l.work_id=t.work_id
        WHERE t.mission_id=? ORDER BY t.task_no LIMIT ?""",(mission_id,MAX_TASKS+1))
    keys = [col[0] for col in cursor.description]
    rows = [dict(zip(keys,row)) for row in cursor.fetchall()]
    if len(rows)>MAX_TASKS:
        raise ValueError("task ledger exceeds schema bound")
    attempts = {}
    turns = db.execute("""SELECT task_no,turn_no,state FROM mission_task_attempt_ledger
        WHERE mission_id=? ORDER BY turn_no LIMIT ?""",(mission_id,MAX_TURNS+1)).fetchall()
    if len(turns)>MAX_TURNS:
        raise ValueError("task attempt ledger exceeds schema bound")
    for task_no,turn_no,state in turns:
        attempts.setdefault(task_no,[]).append(dict(turn_no=turn_no,state=state))
    automatic = {n:json.loads(body) for n,body in db.execute(
        "SELECT task_no,candidate_body FROM mission_autonomous_dispatch WHERE mission_id=?",
        (mission_id,)).fetchall()}
    automatic.update({n:json.loads(body) for n,body in db.execute(
        "SELECT task_no,candidate_body FROM mission_native_admissions WHERE mission_id=?",
        (mission_id,)).fetchall()})
    ledger = []
    for row in rows:
        no = row["task_no"]
        decision = json.loads(row["decision_body"]) if row["decision_body"] else None
        if no in automatic:
            decision = automatic[no]["decision"]
        result = json.loads(row["result_body"]) if row["result_body"] else None
        review = None
        if row["review_state"] is not None:
            cp = json.loads(row["review_checkpoint_body"]) if row["review_checkpoint_body"] else None
            review = dict(state=row["review_state"],event_id=(
                row["review_event_id"] if cp is None else cp.get("event_id")),
                decision=json.loads(row["review_decision_body"]) if row["review_decision_body"] else None,
                reason=row["review_reason"],claimed_at=row["review_claimed_at"],checkpoint=cp)
        proof = None
        if row["proof_commit_sha"] is not None:
            proof = dict(parent_sha=row["proof_parent_sha"],commit_sha=row["proof_commit_sha"],
                         tree_sha=row["proof_tree_sha"],verified_at=row["proof_verified_at"])
        # Historical lineage alone does not certify that a terminal result
        # was bound. Keep both the proof and the exact terminal evidence.
        ledger.append(dict(task_no=no,task_id=f"{mission_id}:{no}",
            mission_id=mission_id,source=row["source"],depends_on_task_no=row["depends_on_task_no"],
            **({"authority":"autonomous_grant","admission":automatic[no]} if no in automatic else {}),
            branch=row["branch"],proposal_sha256=row["proposal_sha256"],base_sha=row["base_sha"],
            decision=decision,task=(row["authorized_task"] if row["authorized_task"] is not None
                                   else (decision or {}).get("task")),
            state=row["state"],task_charged=bool(row["charged"]),reserved_at=row["reserved_at"],
            work_id=row["work_id"],work_status=row["work_status"],event_id=row["event_id"],
            result=result,lineage=proof,review=review,worker_attempts=attempts.get(no,[])))
    # Only an independently verified recovery may overlay a terminal result.
    # The original event and native task row remain unchanged in storage.
    from mission_continuation import digest
    for no,body,checksum in db.execute("""SELECT task_no,effective_body,effective_sha256
        FROM mission_verification_recovery WHERE mission_id=? AND state='observed'""",(mission_id,)):
        effective=json.loads(body)
        t=next((x for x in ledger if x["task_no"]==no),None)
        if (not t or digest(effective)!=checksum
                or effective.get("event_id")!=t["event_id"]
                or effective.get("work_id")!=t["work_id"]
                or effective.get("lineage")!=t["lineage"]
                or (effective.get("recovery") or {}).get("original_terminal")!=t["result"]):
            raise ValueError("invalid recovery overlay")
        t.update(result=effective,state="returned",work_status="completed",
                 recovery=effective["recovery"]["recovery_id"])
    from mission_review_recovery import attach
    return attach(db,mission_id,ledger)


def ledger_counts(ledger: list[dict]) -> dict:
    """Diagnostic accounting, not permission; do not count merely ready tasks."""
    return dict(entries=len(ledger),tasks=sum(t["task_charged"] for t in ledger),
                worker_turns=sum(len(t["worker_attempts"]) for t in ledger))


def ledger_status(ledger: list[dict], page: int = 1) -> str:
    """Compact pagination, no raw model text or arbitrary process output."""
    per_page = 6
    pages = max(1,(len(ledger)+per_page-1)//per_page)
    if type(page) is not int or not 1<=page<=pages:
        return f"Task Ledger: допустимые страницы 1..{pages}."
    count = ledger_counts(ledger)
    lines = [f"Task Ledger · {page}/{pages} · записей {count['entries']} · задачи {count['tasks']} · исполнители {count['worker_turns']}"]
    for t in ledger[(page-1)*per_page:page*per_page]:
        result = t["result"] or {}
        review = t["review"] or {}
        proof = t["lineage"] or {}
        evidence = result.get("result") or {}
        local = evidence.get("execution") or {}
        ci = evidence.get("ci") or {}
        lines.extend([
            f"Task {t['task_no']} · Work #{t['work_id'] or '-'} · {t['state']} · {t['work_status'] or '-'}",
            f"Dependency: {t['depends_on_task_no'] or '-'} · parent: {t['base_sha'] or '-'}",
            f"Result SHA: {result.get('commit_sha') or '-'} · lineage: {result.get('lineage_status','unknown')}",
            f"Attempts: {len(t['worker_attempts'])} · review: {review.get('state') or '-'} / {(review.get('decision') or {}).get('action') or '-'}",
        ])
        if local:
            lines.append(f"Local: {local['status']} · {local['tests_run']} · exit={local['exit_code']}")
        if ci:
            lines.append("CI: "+ci["status"])
        if review.get("recovery"):
            lines.append("Review recovery: "+review["recovery"]["original"]["reason"]+" → "+review["state"]+" · "+review["recovery"]["mode"])
        if t.get("recovery"):
            lines.append("Verification recovery: observed · original terminal preserved.")
        if proof and not result:
            lines.append("Lineage observed; terminal result not yet bound.")
    return "\n".join(lines)
