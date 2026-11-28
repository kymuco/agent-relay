"""NA-07.3: durable mission intent and owner grant, no execution authority.

A mission is a bounded, local, explicitly authorized planning envelope. No
historical work or scheduler observation is implicitly bound to a mission.
"""
from __future__ import annotations

import json
import re
import time
import uuid
from contextlib import closing
from dataclasses import dataclass
from typing import Mapping

from agent_events import EventJournal
from mission_admission import AdmissionFacts, evaluate_admission


class MissionRejected(ValueError):
    """A validly addressed request cannot be admitted."""


@dataclass(frozen=True)
class MissionPolicy:
    owners: frozenset[int]
    projects: Mapping[str, str]
    chat_id: int
    generation: int
    execution_enabled: bool = False


@dataclass(frozen=True)
class MissionRequest:
    project: str
    minutes: int
    max_decisions: int
    max_tasks: int
    max_worker_turns: int
    goal: str
    criteria: tuple[str, ...]

    def validate(self):
        if (not isinstance(self.project, str)
                or not re.fullmatch(r"[a-z][a-z0-9_-]{1,31}", self.project)
                or not all(type(value) is int and low <= value <= high
                           for value, low, high in (
                               (self.minutes, 1, 1440), (self.max_decisions, 1, 100),
                               (self.max_tasks, 1, 30), (self.max_worker_turns, 1, 200)))
                or not isinstance(self.goal, str) or not 1 <= len(self.goal.strip()) <= 1200
                or not isinstance(self.criteria, tuple) or not 1 <= len(self.criteria) <= 8
                or any(not isinstance(c, str) or not 1 <= len(c.strip()) <= 400
                       for c in self.criteria)):
            raise MissionRejected("invalid_mission_request")


def parse_request(text: str) -> MissionRequest:
    parts = text.split("|")
    if len(parts) != 3:
        raise MissionRejected("expected_limits_goal_criteria")
    words = parts[0].split()
    if len(words) != 5 or any(not re.fullmatch(r"[0-9]{1,4}", w) for w in words[1:]):
        raise MissionRejected("invalid_mission_limits")
    result = MissionRequest(words[0], *(int(w) for w in words[1:]),
                            parts[1].strip(), tuple(c.strip() for c in parts[2].split(";")))
    result.validate()
    return result


class MissionStore:
    """One active mission per journal; immutable grant, separate lifecycle."""

    def __init__(self, journal: EventJournal, *, clock=time.time):
        self.journal = journal
        self.clock = clock
        with closing(journal._connect()) as db, db:
            journal._check_identity(db)
            db.execute("""CREATE TABLE IF NOT EXISTS missions (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                mission_id TEXT NOT NULL UNIQUE,
                chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
                grant_body TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('active','revoked','expired','invalidated')),
                ended_at INTEGER, end_reason TEXT,
                UNIQUE(chat_id, message_id))""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS one_active_mission
                          ON missions(status) WHERE status='active'""")
            db.execute("""CREATE TABLE IF NOT EXISTS mission_cognition (
                mission_id TEXT PRIMARY KEY, state TEXT NOT NULL,
                claimed_at INTEGER, ended_at INTEGER, decision_body TEXT,
                reason TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS mission_admission (
                mission_id TEXT PRIMARY KEY, body TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS mission_dispatch (
                mission_id TEXT PRIMARY KEY, branch TEXT NOT NULL UNIQUE,
                proposal_sha256 TEXT NOT NULL, work_id INTEGER,
                state TEXT NOT NULL, work_status TEXT)""")

    @staticmethod
    def _row(row):
        if row is None:
            return None
        body, status, ended, reason = row
        return {**json.loads(body), "status": status, "ended_at": ended,
                "end_reason": reason, "execution_enabled": False,
                "used_decisions": 0, "used_tasks": 0, "used_worker_turns": 0}

    def _refresh(self, db, policy: MissionPolicy, now: int):
        row = db.execute("SELECT mission_id, grant_body FROM missions WHERE status='active'").fetchone()
        if row is None:
            return
        mission_id, body = row
        grant = json.loads(body)
        reason = None
        status = "invalidated"
        if grant["generation"] != policy.generation:
            reason = "control_generation_changed"
        elif grant["owner_user_id"] not in policy.owners or grant["chat_id"] != policy.chat_id:
            reason = "owner_or_chat_changed"
        elif policy.projects.get(grant["project"]) != grant["repository"]:
            reason = "project_scope_changed"
        elif grant.get("execution_grant") is True and not policy.execution_enabled:
            reason = "execution_disabled"
        elif now < grant["created_at"]:
            reason = "clock_moved_before_creation"
        elif now >= grant["expires_at"]:
            status, reason = "expired", "deadline_reached"
        if reason:
            db.execute("UPDATE missions SET status=?, ended_at=?, end_reason=? WHERE mission_id=?",
                       (status, now, reason, mission_id))

    def create(self, request: MissionRequest, *, owner_user_id: int, message_id: int,
               policy: MissionPolicy, arm_cognition: bool = False,
               admission_preview: bool = False, execution_grant: bool = False) -> dict:
        request.validate()
        if execution_grant and (not policy.execution_enabled or not admission_preview):
            raise MissionRejected("execution_not_enabled")
        if admission_preview and not arm_cognition:
            raise MissionRejected("preview_requires_cognition")
        if (type(owner_user_id) is not int or owner_user_id not in policy.owners
                or type(message_id) is not int or message_id <= 0):
            raise MissionRejected("owner_not_allowed")
        repository = policy.projects.get(request.project)
        if not repository:
            raise MissionRejected("project_not_allowed")
        now = int(self.clock())
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            self._refresh(db, policy, now)
            # A replay cannot create a new grant even after expiry or revocation.
            if db.execute("SELECT 1 FROM missions WHERE chat_id=? AND message_id=?",
                          (policy.chat_id, message_id)).fetchone():
                raise MissionRejected("source_already_used")
            if db.execute("SELECT 1 FROM missions WHERE status='active'").fetchone():
                raise MissionRejected("mission_already_active")
            grant = {
                "schema_version": 1, "mission_id": uuid.uuid4().hex,
                "agent_id": self.journal.agent_id, "owner_user_id": owner_user_id,
                "chat_id": policy.chat_id, "message_id": message_id,
                "generation": policy.generation, "project": request.project,
                "repository": repository, "goal": request.goal.strip(),
                "criteria": [c.strip() for c in request.criteria],
                "created_at": now, "expires_at": now + request.minutes * 60,
                "max_decisions": request.max_decisions, "max_tasks": request.max_tasks,
                "max_worker_turns": request.max_worker_turns,
                "scope": "isolated_branches_only", "merge_allowed": False,
                "peer_delegation_allowed": False,
                "admission_preview": admission_preview is True,
                "execution_grant": execution_grant is True,
            }
            body = json.dumps(grant, ensure_ascii=False, sort_keys=True)
            db.execute("""INSERT INTO missions(mission_id, chat_id, message_id, grant_body, status)
                          VALUES (?, ?, ?, ?, 'active')""",
                       (grant["mission_id"], policy.chat_id, message_id, body))
            if arm_cognition:
                db.execute("INSERT INTO mission_cognition(mission_id,state) VALUES (?, 'ready')",
                           (grant["mission_id"],))
            return self._with_cognition(db, self._row((body, "active", None, None)))

    def latest(self, policy: MissionPolicy) -> dict | None:
        """Refresh expiry/authority against current Host facts; no work binding."""
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            self._refresh(db, policy, int(self.clock()))
            return self._with_cognition(db, self._row(db.execute(
                "SELECT grant_body, status, ended_at, end_reason FROM missions ORDER BY seq DESC LIMIT 1"
            ).fetchone()))

    def _with_cognition(self, db, mission):
        if mission is not None:
            row = db.execute("""SELECT state, claimed_at, decision_body, reason
                                FROM mission_cognition WHERE mission_id=?""",
                             (mission["mission_id"],)).fetchone()
            if row:
                state, claimed, body, reason = row
                mission["used_decisions"] = int(claimed is not None)
                mission["cognition"] = {"state": state, "reason": reason,
                                        "decision": json.loads(body) if body else None}
            admission = db.execute("SELECT body FROM mission_admission WHERE mission_id=?",
                                   (mission["mission_id"],)).fetchone()
            if admission:
                mission["admission"] = json.loads(admission[0])
            dispatch = db.execute("""SELECT branch, proposal_sha256, work_id, state, work_status
                                     FROM mission_dispatch WHERE mission_id=?""",
                                  (mission["mission_id"],)).fetchone()
            if dispatch:
                branch, digest, work_id, state, work_status = dispatch
                mission["dispatch"] = dict(branch=branch, proposal_sha256=digest,
                                           work_id=work_id, state=state, work_status=work_status)
                mission["used_tasks"] = mission["used_worker_turns"] = 1
        return mission

    def reserve_dispatch(self, policy: MissionPolicy, facts: AdmissionFacts) -> dict | None:
        """Fresh live check; persist one non-replayable claim before WorkState."""
        if not policy.execution_enabled:
            return None
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            self._refresh(db, policy, int(self.clock()))
            row = db.execute("""SELECT m.grant_body, m.status, m.ended_at, m.end_reason
                FROM missions m JOIN mission_cognition c ON c.mission_id=m.mission_id
                LEFT JOIN mission_dispatch d ON d.mission_id=m.mission_id
                WHERE m.status='active' AND c.state='observed' AND d.mission_id IS NULL""").fetchone()
            mission = self._with_cognition(db, self._row(row))
            if mission is None or mission.get("execution_grant") is not True:
                return None
            admission = evaluate_admission(mission, mission["cognition"]["decision"], facts)
            if admission is None or admission["outcome"] != "eligible_preview":
                return None
            branch = "agentrelay/" + self.journal.agent_id + "/" + uuid.uuid4().hex
            db.execute("""INSERT INTO mission_dispatch(mission_id,branch,proposal_sha256,state)
                          VALUES (?, ?, ?, 'reserved')""",
                       (mission["mission_id"], branch, admission["proposal_sha256"]))
            return self._with_cognition(db, mission)

    def bind_dispatch(self, mission_id: str, branch: str, work_id: int) -> bool:
        if type(work_id) is not int or work_id <= 0:
            raise ValueError("Invalid work identity")
        with closing(self.journal._connect()) as db, db:
            self.journal._check_identity(db)
            return db.execute("""UPDATE mission_dispatch SET work_id=?, state='bound'
                WHERE mission_id=? AND branch=? AND state='reserved'""",
                (work_id, mission_id, branch)).rowcount == 1

    def finish_dispatch(self, mission_id: str, *, work_status: str | None = None):
        # Lifecycle metadata, not proof of goal achievement.
        with closing(self.journal._connect()) as db, db:
            self.journal._check_identity(db)
            db.execute("""UPDATE mission_dispatch SET state=?, work_status=?
                WHERE mission_id=? AND state IN ('reserved','bound')""",
                ("returned" if work_status in ("completed","failed","needs_review","stopped","interrupted")
                 else "interrupted", work_status, mission_id))

    def recover_dispatch(self):
        """Exclusive startup: a reservation can never start a second worker."""
        with closing(self.journal._connect()) as db, db:
            self.journal._check_identity(db)
            db.execute("UPDATE mission_dispatch SET state='interrupted' WHERE state IN ('reserved','bound')")


    def preview_admission(self, policy: MissionPolicy, facts: AdmissionFacts) -> dict | None:
        """Observe once for an explicitly armed new mission; never reserve work."""
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            self._refresh(db, policy, int(self.clock()))
            row = db.execute("""SELECT m.grant_body, m.status, m.ended_at, m.end_reason
                FROM missions m JOIN mission_cognition c ON c.mission_id=m.mission_id
                LEFT JOIN mission_admission a ON a.mission_id=m.mission_id
                WHERE m.status='active' AND c.state='observed' AND a.mission_id IS NULL""").fetchone()
            mission = self._with_cognition(db, self._row(row))
            if mission is None or mission.get("admission_preview") is not True:
                return None
            result = evaluate_admission(mission, mission["cognition"]["decision"], facts)
            if result is not None:
                db.execute("INSERT INTO mission_admission VALUES (?, ?)",
                           (mission["mission_id"], json.dumps(result, sort_keys=True, ensure_ascii=False)))
            return result

    def recover_cognition(self, *, enabled: bool):
        """Only call at exclusive Host startup. Never replay a reserved turn."""
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now = int(self.clock())
            db.execute("""UPDATE mission_cognition SET state='interrupted',
                          ended_at=?, reason='restart_after_claim' WHERE state='claimed'""", (now,))
            if not enabled:
                db.execute("""UPDATE mission_cognition SET state='discarded',
                              ended_at=?, reason='cognition_disabled' WHERE state='ready'""", (now,))

    def claim_cognition(self, policy: MissionPolicy) -> dict | None:
        """Atomically reserve one initial turn and debit the decision budget."""
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now = int(self.clock())
            self._refresh(db, policy, now)
            row = db.execute("""SELECT m.grant_body, m.status, m.ended_at, m.end_reason
                FROM missions m JOIN mission_cognition c ON c.mission_id=m.mission_id
                WHERE m.status='active' AND c.state='ready'""").fetchone()
            mission = self._row(row)
            if mission is None or mission["max_decisions"] < 1:
                return None
            db.execute("""UPDATE mission_cognition SET state='claimed', claimed_at=?
                          WHERE mission_id=? AND state='ready'""", (now, mission["mission_id"]))
            return self._with_cognition(db, mission)

    def finish_cognition(self, mission_id: str, policy: MissionPolicy,
                         *, decision: dict | None = None, reason: str = "turn_failed",
                         permitted: bool = True) -> bool:
        """Record a proposal only if the exact grant is still live."""
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now = int(self.clock())
            self._refresh(db, policy, now)
            active = db.execute("SELECT 1 FROM missions WHERE mission_id=? AND status='active'",
                                (mission_id,)).fetchone()
            if not permitted or not active:
                state, body, reason = "discarded", None, "grant_no_longer_live"
            elif decision is None:
                state, body = "failed", None
            else:
                state, body, reason = "observed", json.dumps(decision, ensure_ascii=False), None
            return db.execute("""UPDATE mission_cognition SET state=?, ended_at=?, decision_body=?, reason=?
                                 WHERE mission_id=? AND state='claimed'""",
                              (state, now, body, reason, mission_id)).rowcount == 1

    def revoke(self, mission_id: str, *, owner_user_id: int, policy: MissionPolicy) -> bool:
        if type(owner_user_id) is not int or owner_user_id not in policy.owners:
            raise MissionRejected("owner_not_allowed")
        if not isinstance(mission_id, str) or not re.fullmatch(r"[0-9a-f]{32}", mission_id):
            raise MissionRejected("invalid_mission_id")
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now = int(self.clock())
            self._refresh(db, policy, now)
            return db.execute("""UPDATE missions SET status='revoked', ended_at=?,
                                 end_reason='owner_revoked' WHERE mission_id=? AND status='active'""",
                              (now, mission_id)).rowcount == 1
