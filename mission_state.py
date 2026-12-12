"""NA-07.3: durable mission intent and owner grant, no execution authority.

A mission is a bounded, local, explicitly authorized planning envelope. No
historical work or scheduler observation is implicitly bound to a mission.
"""
from __future__ import annotations

import json
import re
import time
import uuid
from contextlib import closing, contextmanager
from dataclasses import dataclass
from typing import Mapping

from agent_events import EventJournal
from mission_admission import AdmissionFacts, evaluate_admission
from mission_authority import contract as worker_contract, valid as worker_authority_valid, permits_worker
from project_mission_fence import reason as project_mission_reason, paused as project_mission_paused
from mission_results import bind_result
from mission_cognition import FORMAT_CODES, FAILURE_CODES
from mission_goal_state import (initialize_goal, read_goal, goal_candidate, initialize_goal_history,
    read_goal_history, read_retry_source, retry_reason, archive_and_rearm, AUTO_GOAL_RETRY)
from mission_finish import (AUTO_COMPLETION, MANUAL_SECONDS, REMOTE_MAX_AGE,
                            initialize_completion, read_completion, read_completion_attempt,
                            finish_candidate, record_body as completion_record_body)
from mission_goal_evaluation import GoalEvaluationError, parse_evaluation
from mission_continuation import checkpoint, remaining, evaluate_continuation
from mission_accumulated import accumulated_checkpoint
from mission_review_recovery import (initialize as initialize_review_recovery, candidate as review_retry_candidate,
    arm as arm_review_retry, retry_id as review_retry_id, extra_debits as review_extra_debits, AUTO_REVIEW_RETRY)
from mission_ledger import initialize_task_ledger, read_task_ledger
from mission_autonomous import AUTONOMOUS_GRANT, evaluate_autonomous
from mission_cognition import parse_decision
from mission_regression import initialize_regression, read_regression, candidates as regression_candidates, REASONS as REGRESSION_REASONS
from mission_snapshot import initialize_snapshot, read_snapshots, candidate as snapshot_candidate, REASONS as SNAPSHOT_REASONS
from mission_auto_evidence import AUTO_EVIDENCE, auto_claim_allowed
from mission_post_goal import (make_request as post_goal_request, valid_record as valid_post_goal_record,
    evaluation_claim_live as goal_claim_live)
from mission_scope_evidence import (initialize as initialize_scope_evidence, read_row as read_scope_evidence,
    candidate as scope_candidate, request as scope_request, live as scope_live,
    valid_observation as valid_scope_observation, REASONS as SCOPE_REASONS)
from mission_post_verification import (initialize as initialize_post_verification, read_grant as read_post_verification,
    expired_checkpoint, make_grant as make_post_grant, insert_grant as insert_post_grant,
    live_checkpoint as post_test_candidate)
from mission_test_evidence import (initialize as initialize_test_evidence, read_rows as read_test_evidence,
    candidate as test_candidate, normalize as normalize_test_observation, REASONS as TEST_REASONS)
from mission_source_evidence import (initialize as initialize_source_evidence, read_rows as read_source_evidence,
    candidate as source_candidate, valid_observation as valid_source_observation, REASONS as SOURCE_REASONS,
    RECOVERABLE as SOURCE_RECOVERABLE, read_recovery as read_source_recovery, read_attempts as read_source_attempts)
from mission_post_commit import (initialize_post_commit, build_checkpoint, read_post_commits,
                                 STAGES, ERROR_TYPES)
from mission_continuation import digest as checkpoint_digest
from mission_verification_recovery import candidate as verification_recovery_candidate, normalize_evidence, normalize_observation, effective_result


class MissionRejected(ValueError):
    """A validly addressed request cannot be admitted."""


@dataclass(frozen=True)
class MissionPolicy:
    owners: frozenset[int]
    projects: Mapping[str, str]
    chat_id: int
    generation: int
    execution_enabled: bool = False
    shared_work_enabled: bool = False
    shared_integration_enabled: bool = False
    shared_revision_enabled: bool = False
    semantic_repair_enabled: bool = False
    dynamic_origins: frozenset[str] = frozenset()
    project_agency_enabled: bool = False
    agency_evidence_projects: frozenset[str] = frozenset()
    agency_runtime_enabled: bool = False
    # PA-01b internal capability projection, deliberately empty on Host
    # until the complete protected Gateway settlement lane is wired.
    agency_gateway_projects: frozenset[tuple[str,str,int]] = frozenset()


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


def dynamic_origin_live(origin,policy):
    from collaboration_protocol import encode
    return encode(origin).decode("utf-8") in policy.dynamic_origins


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
                status TEXT NOT NULL CHECK(status IN ('active','revoked','expired','invalidated','completed')),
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
            db.execute("""CREATE TABLE IF NOT EXISTS mission_results (
                mission_id TEXT PRIMARY KEY, event_id TEXT NOT NULL UNIQUE, body TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS mission_result_cursor (
                slot INTEGER PRIMARY KEY CHECK(slot=1), last_seq INTEGER NOT NULL)""")
            db.execute("INSERT OR IGNORE INTO mission_result_cursor VALUES (1,0)")
            db.execute("""CREATE TABLE IF NOT EXISTS mission_worker_turns (
                mission_id TEXT NOT NULL, turn_no INTEGER NOT NULL, state TEXT NOT NULL,
                PRIMARY KEY(mission_id,turn_no))""")
            db.execute("""CREATE TABLE IF NOT EXISTS mission_reviews (
                mission_id TEXT PRIMARY KEY, chat_id INTEGER NOT NULL,
                owner_user_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
                state TEXT NOT NULL, event_id TEXT, claimed_at INTEGER,
                ended_at INTEGER, decision_body TEXT, reason TEXT,
                UNIQUE(chat_id,message_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS mission_integration (
                mission_id TEXT PRIMARY KEY, repository TEXT NOT NULL,
                branch TEXT NOT NULL UNIQUE, head_sha TEXT,
                event_id TEXT UNIQUE, work_id INTEGER, state TEXT NOT NULL,
                observed_at TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS mission_base (
                mission_id TEXT PRIMARY KEY, work_id INTEGER NOT NULL,
                base_ref TEXT NOT NULL, base_sha TEXT NOT NULL, base_tree TEXT NOT NULL,
                pinned_at INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS mission_lineage (
                mission_id TEXT NOT NULL, work_id INTEGER NOT NULL,
                parent_sha TEXT NOT NULL, commit_sha TEXT NOT NULL, tree_sha TEXT NOT NULL,
                verified_at INTEGER NOT NULL, PRIMARY KEY(mission_id,work_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS mission_cognition_recovery (
                mission_id TEXT NOT NULL, phase TEXT NOT NULL CHECK(phase IN ('initial','review')),
                event_id TEXT, original_reason TEXT NOT NULL, state TEXT NOT NULL,
                chat_id INTEGER, message_id INTEGER, claimed_at INTEGER, ended_at INTEGER,
                reason TEXT, PRIMARY KEY(mission_id,phase), UNIQUE(chat_id,message_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS mission_continuation_preview (
                mission_id TEXT PRIMARY KEY, chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
                owner_user_id INTEGER NOT NULL, checkpoint_body TEXT NOT NULL,
                mode TEXT NOT NULL, state TEXT NOT NULL, claimed_at INTEGER, ended_at INTEGER,
                decision_body TEXT, result_body TEXT, UNIQUE(chat_id,message_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS mission_second_task (
                mission_id TEXT PRIMARY KEY, chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
                owner_user_id INTEGER NOT NULL, proposal_sha256 TEXT NOT NULL,
                branch TEXT NOT NULL, base_sha TEXT NOT NULL, task TEXT NOT NULL,
                state TEXT NOT NULL, reserved_at INTEGER, work_id INTEGER UNIQUE,
                work_status TEXT, event_id TEXT UNIQUE, result_body TEXT,
                UNIQUE(chat_id,message_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS mission_renewals (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, mission_id TEXT NOT NULL,
                chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL, owner_user_id INTEGER NOT NULL,
                generation INTEGER NOT NULL, renewed_at INTEGER NOT NULL,
                previous_expires_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
                preview_body TEXT NOT NULL, UNIQUE(chat_id,message_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS mission_accumulated_reviews (
                mission_id TEXT PRIMARY KEY, chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
                owner_user_id INTEGER NOT NULL, checkpoint_body TEXT NOT NULL, state TEXT NOT NULL,
                claimed_at INTEGER, ended_at INTEGER, decision_body TEXT, reason TEXT,
                UNIQUE(chat_id,message_id))""")
            # Earlier one-shot dispatches charged one turn, but did not record invocation.
            db.execute("""INSERT OR IGNORE INTO mission_worker_turns
                          SELECT mission_id,1,'legacy_reserved' FROM mission_dispatch""")
            initialize_task_ledger(db)
            initialize_review_recovery(db)
            initialize_post_commit(db)
            initialize_regression(db)
            initialize_snapshot(db)
            from mission_remote_acquisition import initialize as initialize_remote_evidence
            initialize_remote_evidence(db)
            from mission_remote_goal_state import initialize as initialize_remote_goal
            initialize_remote_goal(db)
            initialize_source_evidence(db)
            initialize_test_evidence(db)
            initialize_post_verification(db)
            initialize_scope_evidence(db)
            initialize_goal(db)
            initialize_goal_history(db)
            initialize_completion(db)
            from mission_semantic_repair import initialize as initialize_semantic_repair
            initialize_semantic_repair(db)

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
        renewal = db.execute("""SELECT renewed_at,expires_at FROM mission_renewals
            WHERE mission_id=? ORDER BY seq DESC LIMIT 1""",(mission_id,)).fetchone()
        if renewal:
            grant["expires_at"] = renewal[1]
        reason = None
        status = "invalidated"
        if not worker_authority_valid(grant):
            reason = "mission_worker_authority_invalid"
        elif grant["generation"] != policy.generation:
            reason = "control_generation_changed"
        elif grant["owner_user_id"] not in policy.owners or grant["chat_id"] != policy.chat_id:
            reason = "owner_or_chat_changed"
        elif policy.projects.get(grant["project"]) != grant["repository"]:
            reason = "project_scope_changed"
        elif grant.get("agency_origin") and not policy.project_agency_enabled:
            reason = "project_agency_disabled"
        elif (grant.get("agency_origin") or {}).get("runtime_policy") and not policy.agency_runtime_enabled:
            reason = "agency_runtime_disabled"
        elif (grant.get("agency_origin") or {}).get("gateway_contract") is not None and (
                grant["project"],grant["repository"],
                grant["agency_origin"]["gateway_contract"].get("repository_id")) not in policy.agency_gateway_projects:
            reason = "agency_gateway_route_unavailable"
        elif (grant.get("agency_origin") or {}).get("settlement_policy") and (
                "gateway_contract" not in grant["agency_origin"] and grant["project"] not in policy.agency_evidence_projects):
            reason = "agency_settlement_disabled"
        elif (project_reason := project_mission_reason(db,grant,now)):
            reason = project_reason
        elif grant.get("semantic_repair_policy") and not policy.semantic_repair_enabled:
            reason = "semantic_repair_disabled"
        elif (grant.get("shared_origin") or {}).get("revision") and not policy.shared_revision_enabled:
            reason = "shared_revision_disabled"
        elif (grant.get("shared_origin") or {}).get("base") and not (
                grant["shared_origin"].get("dynamic") or policy.shared_integration_enabled):
            reason = "shared_integration_disabled"
        elif (grant.get("shared_origin") or {}).get("dynamic") and not dynamic_origin_live(grant["shared_origin"],policy):
            reason = "dynamic_authority_not_live"
        elif grant.get("shared_origin") is not None and not (grant["shared_origin"].get("dynamic") or policy.shared_work_enabled):
            reason = "shared_work_disabled"
        elif grant.get("execution_grant") is True and not policy.execution_enabled:
            reason = "execution_disabled"
        elif now < (renewal[0] if renewal else grant["created_at"]):
            reason = "clock_moved_before_creation"
        elif now >= grant["expires_at"]:
            status, reason = ("invalidated","agency_child_deadline") if grant.get("agency_origin") else ("expired","deadline_reached")
        if reason:
            db.execute("UPDATE missions SET status=?, ended_at=?, end_reason=? WHERE mission_id=?",
                       (status, now, reason, mission_id))

    @contextmanager
    def _creation_transaction(self, external_db):
        if external_db is not None:
            if not external_db.in_transaction:
                raise MissionRejected("agency_transaction_required")
            self.journal._check_identity(external_db)
            yield external_db
        else:
            with closing(self.journal._connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                self.journal._check_identity(db)
                yield db

    def create(self, request: MissionRequest, *, owner_user_id: int, message_id: int,
               policy: MissionPolicy, arm_cognition: bool = False,
               admission_preview: bool = False, execution_grant: bool = False,
               arm_review: bool = False, integration: bool = False,
               format_recovery: bool = False, autonomous: bool = False,
               auto_completion: bool = False, auto_evidence: bool = False, shared_origin=None,
               _agency_db=None, _agency_origin=None) -> dict:
        request.validate()
        if (_agency_db is None)!=(_agency_origin is None):
            raise MissionRejected("agency_transaction_required")
        if _agency_origin is not None:
            if (shared_origin is not None or message_id is not None or not policy.project_agency_enabled
                    or not autonomous or not integration
                    or request.max_tasks!=1 or request.max_worker_turns!=1 or request.max_decisions!=12):
                raise MissionRejected("agency_origin_denied")
        if type(auto_evidence) is not bool or (auto_evidence and not auto_completion):
            raise MissionRejected("evidence_requires_auto_completion")
        if type(auto_completion) is not bool or (auto_completion and not autonomous):
            raise MissionRejected("completion_requires_autonomous_grant")
        if type(autonomous) is not bool:
            raise MissionRejected("invalid_autonomous_flag")
        if autonomous and not (integration and arm_review and execution_grant
                and admission_preview and arm_cognition and policy.execution_enabled):
            raise MissionRejected("autonomous_requires_integrated_execution")
        if integration and not arm_review:
            raise MissionRejected("integration_requires_review_and_execution")
        if arm_review and (not execution_grant or request.max_decisions < 2):
            raise MissionRejected("review_requires_execution_and_two_decisions")
        if execution_grant and (not policy.execution_enabled or not admission_preview):
            raise MissionRejected("execution_not_enabled")
        if admission_preview and not arm_cognition:
            raise MissionRejected("preview_requires_cognition")
        if shared_origin is not None:
            from collaboration_tasks import valid_origin
            from collaboration_protocol import encode
            dynamic=isinstance(shared_origin,dict) and "dynamic" in shared_origin
            if (not valid_origin(shared_origin) or message_id is not None
                    or (dynamic and (encode(shared_origin).decode("utf-8") not in policy.dynamic_origins
                        or policy.projects.get(request.project)!=shared_origin["dynamic"]["repository"]
                        or owner_user_id!=shared_origin["dynamic"]["owner"]
                        or request.max_tasks!=1 or request.max_worker_turns!=1 or request.max_decisions!=12))
                    or (not dynamic and not policy.shared_work_enabled)
                    or not autonomous or not auto_evidence
                    or ("base" in shared_origin and not dynamic and not policy.shared_integration_enabled)
                    or ("revision" in shared_origin and (not policy.shared_revision_enabled or request.max_tasks!=1 or request.max_worker_turns!=1))):
                raise MissionRejected("shared_origin_denied")
        elif _agency_origin is None and (type(message_id) is not int or not 0<message_id<(1<<62)):
            raise MissionRejected("owner_not_allowed")
        if type(owner_user_id) is not int or owner_user_id not in policy.owners:
            raise MissionRejected("owner_not_allowed")
        repository = policy.projects.get(request.project)
        if not repository:
            raise MissionRejected("project_not_allowed")
        now = int(self.clock())
        with self._creation_transaction(_agency_db) as db:
            self._refresh(db, policy, now)
            if _agency_origin is not None:
                from project_agency_admission import validate_creation
                message_id=validate_creation(db,_agency_origin,request,owner_user_id,policy,now,self.journal.agent_id,
                    auto_completion=auto_completion,auto_evidence=auto_evidence)
            if project_mission_paused(db,owner_user_id,policy.chat_id,request.project,repository):
                raise MissionRejected("project_mission_paused")
            if shared_origin is not None:
                if now+request.minutes*60>shared_origin["deadline"]:
                    raise MissionRejected("shared_deadline")
                db.execute("""CREATE TABLE IF NOT EXISTS mission_shared_origins (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, origin TEXT UNIQUE NOT NULL, mission_id TEXT UNIQUE)""")
                from collaboration_protocol import encode
                origin_key=encode(shared_origin).decode("utf-8")
                if db.execute("SELECT 1 FROM mission_shared_origins WHERE origin=?",(origin_key,)).fetchone():
                    raise MissionRejected("shared_origin_used")
                seq=db.execute("INSERT INTO mission_shared_origins(origin) VALUES (?)",(origin_key,)).lastrowid
                # Internal source slot in a disjoint namespace; not a Telegram message ID.
                message_id=(1<<62)+seq
            # A replay cannot create a new grant even after expiry or revocation.
            if (db.execute("SELECT 1 FROM missions WHERE chat_id=? AND message_id=?",
                          (policy.chat_id, message_id)).fetchone()
                    or db.execute("SELECT 1 FROM mission_reviews WHERE chat_id=? AND message_id=?",
                                  (policy.chat_id, message_id)).fetchone()
                    or db.execute("SELECT 1 FROM mission_cognition_recovery WHERE chat_id=? AND message_id=?",
                                  (policy.chat_id,message_id)).fetchone()
                    or db.execute("SELECT 1 FROM mission_continuation_preview WHERE chat_id=? AND message_id=?",
                                  (policy.chat_id,message_id)).fetchone()
                    or db.execute("SELECT 1 FROM mission_second_task WHERE chat_id=? AND message_id=?",
                                  (policy.chat_id,message_id)).fetchone()
                    or db.execute("SELECT 1 FROM mission_renewals WHERE chat_id=? AND message_id=?",
                                  (policy.chat_id,message_id)).fetchone()
                    or db.execute("SELECT 1 FROM mission_accumulated_reviews WHERE chat_id=? AND message_id=?",
                                  (policy.chat_id,message_id)).fetchone()):
                raise MissionRejected("source_already_used")
            if db.execute("SELECT 1 FROM mission_review_recovery WHERE mode='manual' AND chat_id=? AND message_id=?", (policy.chat_id,message_id)).fetchone():
                raise MissionRejected("source_already_used")
            if db.execute("SELECT 1 FROM mission_scope_evidence WHERE chat_id=? AND message_id=?", (policy.chat_id,message_id)).fetchone():
                raise MissionRejected("source_already_used")
            if db.execute("SELECT 1 FROM mission_post_verification WHERE chat_id=? AND message_id=?", (policy.chat_id,message_id)).fetchone():
                raise MissionRejected("source_already_used")
            if db.execute("SELECT 1 FROM mission_test_evidence WHERE chat_id=? AND message_id=?", (policy.chat_id,message_id)).fetchone():
                raise MissionRejected("source_already_used")
            if db.execute("SELECT 1 FROM mission_source_evidence WHERE chat_id=? AND message_id=?", (policy.chat_id,message_id)).fetchone():
                raise MissionRejected("source_already_used")
            if db.execute("SELECT 1 FROM mission_goal_history WHERE chat_id=? AND message_id=?", (policy.chat_id,message_id)).fetchone():
                raise MissionRejected("source_already_used")
            if db.execute("SELECT 1 FROM mission_goal_evaluations WHERE chat_id=? AND message_id=?", (policy.chat_id,message_id)).fetchone():
                raise MissionRejected("source_already_used")
            if db.execute("SELECT 1 FROM mission_completion_attempts WHERE chat_id=? AND message_id=?", (policy.chat_id,message_id)).fetchone():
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
                "format_recovery": format_recovery is True and arm_cognition is True,
            }
            if _agency_origin is not None:
                grant["agency_origin"]=_agency_origin
            if shared_origin is not None:
                grant["shared_origin"]=shared_origin
                db.execute("UPDATE mission_shared_origins SET mission_id=? WHERE origin=?",(grant["mission_id"],origin_key))
            if integration:
                grant["base_required"] = True
                grant["integration_branch"] = ("agentrelay/" + self.journal.agent_id
                                                + "/mission-" + grant["mission_id"])
            if autonomous:
                grant["autonomous_grant"] = dict(AUTONOMOUS_GRANT)
            if auto_completion:
                grant["completion_policy"] = dict(AUTO_COMPLETION)
                grant["goal_retry_policy"] = dict(AUTO_GOAL_RETRY)
                grant["accumulated_retry_policy"] = dict(AUTO_REVIEW_RETRY)
            if auto_evidence:
                grant["evidence_policy"] = dict(AUTO_EVIDENCE)
                if policy.semantic_repair_enabled and request.max_tasks>1 and request.max_worker_turns>1:
                    from mission_semantic_repair import POLICY
                    grant["semantic_repair_policy"]=dict(POLICY)
            grant["worker_authority"] = worker_contract(grant)
            body = json.dumps(grant, ensure_ascii=False, sort_keys=True)
            db.execute("""INSERT INTO missions(mission_id, chat_id, message_id, grant_body, status)
                          VALUES (?, ?, ?, ?, 'active')""",
                       (grant["mission_id"], policy.chat_id, message_id, body))
            if arm_cognition:
                db.execute("INSERT INTO mission_cognition(mission_id,state) VALUES (?, 'ready')",
                           (grant["mission_id"],))
            if integration:
                db.execute("""INSERT INTO mission_integration(mission_id,repository,branch,state)
                              VALUES (?,?,?,'planned')""",
                           (grant["mission_id"],repository,grant["integration_branch"]))
            if arm_review:
                db.execute("""INSERT INTO mission_reviews(mission_id,chat_id,owner_user_id,message_id,state)
                              VALUES (?,?,?,?,'ready')""",
                           (grant["mission_id"],policy.chat_id,owner_user_id,message_id))
            return self._with_cognition(db, self._row((body, "active", None, None)))

    def seal_uncreated_dynamic_origin(self,origin) -> bool:
        """Host recovery only: prove local absence and permanently consume origin.

        Creation and the seal use the same SQLite write transaction and
        unique origin index. No grant, mission ID, worker or completion is
        manufactured. A dangling index without our seal is uncertainty.
        """
        from collaboration_tasks import valid_origin
        from collaboration_protocol import encode
        if not valid_origin(origin) or "dynamic" not in origin:
            raise MissionRejected("dynamic_recovery_origin")
        key=encode(origin).decode("utf-8")
        logical=(origin["shared_id"],origin["plan_id"],origin["actor"])
        def same(value):
            return isinstance(value,dict) and "dynamic" in value and (
                value.get("shared_id"),value.get("plan_id"),value.get("actor"))==logical
        with self._creation_transaction(None) as db:
            # Check grants themselves as well as the index. Never infer
            # absence from an inner join that may hide a damaged index.
            for (raw,) in db.execute("SELECT grant_body FROM missions"):
                if same(json.loads(raw).get("shared_origin")):
                    return False
            db.execute("""CREATE TABLE IF NOT EXISTS mission_shared_origins (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, origin TEXT UNIQUE NOT NULL, mission_id TEXT UNIQUE)""")
            db.execute("""CREATE TABLE IF NOT EXISTS mission_dynamic_launch_seals (
                origin TEXT PRIMARY KEY, sealed_at INTEGER NOT NULL)""")
            prior=None
            for raw,mid in db.execute("SELECT origin,mission_id FROM mission_shared_origins"):
                if same(json.loads(raw)):
                    if raw!=key or mid is not None:
                        return False
                    prior=raw
            seal=db.execute("SELECT sealed_at FROM mission_dynamic_launch_seals WHERE origin=?",(key,)).fetchone()
            if prior is not None or seal is not None:
                return prior==key and seal is not None
            db.execute("INSERT INTO mission_shared_origins(origin) VALUES (?)",(key,))
            db.execute("INSERT INTO mission_dynamic_launch_seals VALUES (?,?)",(key,int(self.clock())))
            return True

    def by_shared_origin(self,origin) -> dict | None:
        from collaboration_protocol import encode
        with closing(self.journal._connect()) as db:
            self.journal._check_identity(db)
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mission_shared_origins'").fetchone():
                return None
            return self._with_cognition(db,self._row(db.execute("""SELECT m.grant_body,m.status,m.ended_at,m.end_reason
                FROM missions m JOIN mission_shared_origins o ON o.mission_id=m.mission_id WHERE o.origin=?""",
                (encode(origin).decode("utf-8"),)).fetchone()))

    def by_origin(self,chat_id:int,message_id:int) -> dict | None:
        """Read an exact original local grant; no refresh or execution authority."""
        with closing(self.journal._connect()) as db:
            self.journal._check_identity(db)
            return self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE chat_id=? AND message_id=?",
                (chat_id,message_id)).fetchone()))

    def inspect(self, *, owner_user_id, mission_id="", shared_origin=None):
        """Consistent read snapshot, without _refresh, claims or mutations."""
        from collaboration_protocol import encode, matches, ID_RE
        if type(owner_user_id) is not int or (mission_id and not matches(mission_id,ID_RE)):
            return None
        if mission_id and shared_origin is not None:
            return None
        with closing(self.journal._connect()) as db:
            db.execute("BEGIN")
            self.journal._check_identity(db)
            if shared_origin is not None:
                # The origin table is created lazily with the first shared
                # grant. A fresh store has no matching grant, not a read error.
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mission_shared_origins'").fetchone():
                    return None
                row=db.execute("""SELECT m.grant_body,m.status,m.ended_at,m.end_reason
                    FROM missions m JOIN mission_shared_origins o ON o.mission_id=m.mission_id
                    WHERE o.origin=?""",(encode(shared_origin).decode("utf-8"),)).fetchone()
            else:
                row=db.execute("""SELECT grant_body,status,ended_at,end_reason FROM missions
                    WHERE (?='' OR mission_id=?) ORDER BY seq DESC""",(mission_id,mission_id))
                row=next((r for r in row if json.loads(r[0])["owner_user_id"]==owner_user_id),None)
            m=self._row(row)
            return self._with_cognition(db,m) if m and m["owner_user_id"]==owner_user_id else None

    def latest(self, policy: MissionPolicy) -> dict | None:
        """Refresh expiry/authority against current Host facts; no work binding."""
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            self._refresh(db, policy, int(self.clock()))
            return self._with_cognition(db, self._row(db.execute(
                "SELECT grant_body, status, ended_at, end_reason FROM missions ORDER BY seq DESC LIMIT 1"
            ).fetchone()))

    def autonomous_preview(self, policy: MissionPolicy, facts: AdmissionFacts) -> dict:
        """Read-only preview under the same transaction as current policy refresh."""
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now = int(self.clock())
            self._refresh(db,policy,now)
            mission = self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions ORDER BY seq DESC LIMIT 1").fetchone()))
            return evaluate_autonomous(mission,policy,facts,now=now)

    @staticmethod
    def _with_cognition(db, mission):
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
                mission["used_tasks"] = 1
                turns = db.execute("""SELECT turn_no,state FROM mission_worker_turns
                                      WHERE mission_id=? ORDER BY turn_no""",
                                   (mission["mission_id"],)).fetchall()
                mission["worker_turns"] = [{"turn_no": n, "state": state} for n,state in turns]
                mission["used_worker_turns"] = len(turns)
            result = db.execute("SELECT body FROM mission_results WHERE mission_id=?",
                                (mission["mission_id"],)).fetchone()
            if result:
                mission["work_result"] = json.loads(result[0])
            review = db.execute("""SELECT state,event_id,claimed_at,decision_body,reason
                                   FROM mission_reviews WHERE mission_id=?""",
                                (mission["mission_id"],)).fetchone()
            if review:
                state,event_id,claimed,body,reason = review
                mission["review"] = dict(state=state,event_id=event_id,reason=reason,
                                         decision=json.loads(body) if body else None)
                mission["used_decisions"] += int(claimed is not None)
            recoveries = db.execute("""SELECT phase,event_id,original_reason,state,claimed_at,reason
                FROM mission_cognition_recovery WHERE mission_id=? ORDER BY phase""",
                (mission["mission_id"],)).fetchall()
            if recoveries:
                mission["recoveries"] = [dict(phase=p,event_id=e,original_reason=o,state=st,reason=r)
                                         for p,e,o,st,c,r in recoveries]
                mission["used_decisions"] += sum(c is not None for p,e,o,st,c,r in recoveries)
            integration = db.execute("""SELECT repository,branch,head_sha,event_id,work_id,state,observed_at
                                        FROM mission_integration WHERE mission_id=?""",
                                     (mission["mission_id"],)).fetchone()
            if integration:
                repo,branch,sha,event_id,work_id,state,stamp = integration
                mission["integration"] = dict(repository=repo,branch=branch,head_sha=sha,
                    event_id=event_id,work_id=work_id,state=state,observed_at=stamp,
                    initial_base_sha=None, continuation_enabled=False)
                base = db.execute("""SELECT work_id,base_ref,base_sha,base_tree,pinned_at
                                     FROM mission_base WHERE mission_id=?""",
                                  (mission["mission_id"],)).fetchone()
                if base:
                    wid,base_ref,base_sha,tree,pinned = base
                    mission["integration"].update(initial_base_sha=base_sha,base_ref=base_ref,
                        base_tree=tree,pinned_at=pinned,base_work_id=wid)
                proofs = db.execute("""SELECT work_id,parent_sha,commit_sha,tree_sha,verified_at
                    FROM mission_lineage WHERE mission_id=? ORDER BY work_id""",
                    (mission["mission_id"],)).fetchall()
                mission["integration"]["lineage"] = [
                    dict(work_id=w,parent_sha=p,commit_sha=c,tree_sha=t,verified_at=v)
                    for w,p,c,t,v in proofs]
                mission["integration"]["lineage_state"] = (
                    "verified" if sha and proofs and proofs[-1][2] == sha
                    else "pinned" if base else
                    "awaiting_base" if mission.get("base_required") else "legacy_unpinned")
            preview = db.execute("""SELECT message_id,checkpoint_body,mode,state,claimed_at,
                       decision_body,result_body FROM mission_continuation_preview WHERE mission_id=?""",
                       (mission["mission_id"],)).fetchone()
            if preview:
                msg,body,mode,state,claimed,decision,result = preview
                mission["continuation_preview"] = dict(message_id=msg,checkpoint=json.loads(body),
                    mode=mode,state=state,decision=json.loads(decision) if decision else None,
                    result=json.loads(result) if result else None)
                mission["used_decisions"] += int(mode == "replan" and claimed is not None)
            second = db.execute("""SELECT message_id,proposal_sha256,branch,base_sha,task,state,
                reserved_at,work_id,work_status,event_id,result_body FROM mission_second_task WHERE mission_id=?""",
                (mission["mission_id"],)).fetchone()
            if second:
                msg,digest,branch,base,task,state,reserved,wid,status,event,body = second
                mission["second_task"] = dict(message_id=msg,proposal_sha256=digest,branch=branch,
                    base_sha=base,task=task,state=state,work_id=wid,work_status=status,
                    event_id=event,result=json.loads(body) if body else None)
                mission["used_tasks"] += int(reserved is not None)
            renewal = db.execute("""SELECT seq,renewed_at,previous_expires_at,expires_at,preview_body
                FROM mission_renewals WHERE mission_id=? ORDER BY seq DESC LIMIT 1""",
                (mission["mission_id"],)).fetchone()
            if renewal:
                seq,at,old,new,body = renewal
                # _with_cognition also receives already-enriched dictionaries on claim.
                mission.setdefault("original_expires_at",mission["expires_at"])
                mission["expires_at"] = new
                mission["renewal"] = dict(seq=seq,renewed_at=at,previous_expires_at=old,expires_at=new)
                if mission.get("continuation_preview"):
                    mission["continuation_preview"]["result"] = json.loads(body)
            acc = db.execute("""SELECT checkpoint_body,state,claimed_at,decision_body,reason
                FROM mission_accumulated_reviews WHERE mission_id=?""",(mission["mission_id"],)).fetchone()
            if acc:
                body,state,claimed,decision,reason = acc
                mission["accumulated_review"] = dict(checkpoint=json.loads(body),state=state,
                    decision=json.loads(decision) if decision else None,reason=reason)
                mission["used_decisions"] += int(claimed is not None)
            mission["task_ledger"] = read_task_ledger(db,mission["mission_id"])
            if mission.get("accumulated_review") and len(mission["task_ledger"])>=2:
                retry=(mission["task_ledger"][1].get("review") or {}).get("recovery")
                if retry:
                    mission["accumulated_review"]["recovery"]=retry
            mission["used_decisions"]+=review_extra_debits(mission["task_ledger"])
            if mission.get("autonomous_grant")==AUTONOMOUS_GRANT:
                native=[t for t in mission["task_ledger"] if t["source"]=="native"]
                mission["used_tasks"] += sum(t["task_charged"] for t in native)
                mission["used_worker_turns"] += sum(len(t["worker_attempts"]) for t in native)
                mission["used_decisions"] += sum((t.get("review") or {}).get("claimed_at") is not None
                                                for t in native)
            automatic = db.execute("""SELECT candidate_body FROM mission_autonomous_dispatch
                WHERE mission_id=? AND task_no=2""",(mission["mission_id"],)).fetchone()
            if automatic:
                mission["autonomous_dispatch"] = json.loads(automatic[0])
            regression = read_regression(db,mission["mission_id"])
            if regression:
                mission["regression_evidence"] = regression
            snapshots = read_snapshots(db,mission["mission_id"])
            if snapshots:
                mission["project_snapshots"] = snapshots
            from mission_remote_acquisition import summary as remote_evidence_summary
            remote=remote_evidence_summary(db,mission["mission_id"])
            if remote:
                mission["remote_evidence"]=remote
            source_rows=read_source_evidence(db,mission["mission_id"])
            if source_rows:
                mission["source_evidence"]=source_rows
            recovery=read_source_recovery(db,mission["mission_id"])
            if recovery:
                g=recovery['authority']
                raw=db.execute('SELECT grant_body FROM missions WHERE mission_id=?',(mission['mission_id'],)).fetchone()
                if (not source_rows or source_rows[-1]['message_id']!=g['message_id']
                        or source_rows[-1]['request']!=recovery['prior']['request']
                        or g['original_grant_sha256']!=checkpoint_digest(json.loads(raw[0]))
                        or g['owner_user_id']!=mission['owner_user_id']):
                    raise ValueError('source recovery binding mismatch')
                mission['source_recovery']=recovery
            reads=read_source_attempts(db,mission['mission_id'])
            if reads:
                mission['source_reads']=reads
            post_grant=read_post_verification(db,mission["mission_id"])
            if post_grant:
                mission["post_verification"]=post_grant
            test_rows=read_test_evidence(db,mission["mission_id"])
            if test_rows:
                mission["test_evidence"]=test_rows
            scope_row=read_scope_evidence(db,mission["mission_id"])
            if scope_row:
                mission["scope_evidence"]=scope_row
            from mission_semantic_repair import read as read_semantic_repair
            repair=read_semantic_repair(db,mission["mission_id"])
            if repair:
                mission["semantic_repair"]=repair
                mission["used_decisions"]+=repair["evaluation_debits"]
            goal_eval=read_goal(db,mission["mission_id"])
            if goal_eval:
                mission["goal_evaluation"]=goal_eval
                history=read_goal_history(db,mission["mission_id"])
                if history:
                    mission["goal_evaluation_history"]=history
                    source=read_retry_source(db,mission["mission_id"])
                    if (not source or source["attempt_no"]!=len(history)+1
                            or source["previous_request_sha256"]!=checkpoint_digest(history[-1]["request"])
                            or source["new_request_sha256"]!=checkpoint_digest(goal_eval["request"])):
                        raise ValueError("goal retry lineage mismatch")
                    mission["goal_retry_source"]=source
                mission["goal_evaluation_used_decisions"]=int(goal_eval["claimed_at"] is not None)+sum(
                    a["claimed_at"] is not None for a in history)
                mission["used_decisions"]+=mission["goal_evaluation_used_decisions"]
                if "post_goal_authority" in goal_eval["request"]:
                    raw=db.execute("SELECT grant_body FROM missions WHERE mission_id=?",(mission["mission_id"],)).fetchone()
                    if not raw or not valid_post_goal_record(mission,raw[0]):
                        raise ValueError("post goal authority identity mismatch")
            from mission_remote_goal_state import summary as remote_goal_summary
            remote_goal=remote_goal_summary(db,mission["mission_id"])
            if remote_goal:
                if goal_eval:
                    raise ValueError("mixed goal evaluation routes")
                mission["remote_goal"]=remote_goal
                mission["used_decisions"]+=remote_goal["decision_debits"]
            completion=read_completion(db,mission["mission_id"])
            if bool(completion)!=(mission["status"]=="completed"):
                raise ValueError("completion lifecycle mismatch")
            if completion:
                mission["completion"]=completion
            attempt=read_completion_attempt(db,mission["mission_id"])
            if attempt:
                mission["completion_attempt"]=attempt
            post_commits = read_post_commits(db,mission["mission_id"])
            if post_commits:
                mission["post_commits"] = post_commits
            recovery_rows=db.execute("""SELECT task_no,recovery_id,request_body,request_sha256,state,
                claimed_at,ended_at,reason,evidence_body FROM mission_verification_recovery
                WHERE mission_id=? ORDER BY task_no""",(mission["mission_id"],)).fetchall()
            if recovery_rows:
                mission["verification_recoveries"]=[]
                for no,rid,body,checksum,state,claimed,ended,reason,evidence in recovery_rows:
                    request=json.loads(body)
                    if checkpoint_digest(request)!=checksum:
                        raise ValueError("verification recovery digest mismatch")
                    mission["verification_recoveries"].append(dict(task_no=no,recovery_id=rid,
                        request=request,state=state,claimed_at=claimed,ended_at=ended,reason=reason,
                        evidence=json.loads(evidence) if evidence else None))
        return mission

    def _completion_latest(self,db):
        row=db.execute("SELECT grant_body,status,ended_at,end_reason FROM missions ORDER BY seq DESC LIMIT 1").fetchone()
        return row,self._with_cognition(db,self._row(row))

    @staticmethod
    def _completion_preview(db,m,policy,*,owner,mode,idle,now,remote_projects=None):
        if m.get("remote_goal"):
            from mission_remote_completion import preview
            return preview(db,m,policy,owner=owner,mode=mode,idle=idle,now=now,projects=remote_projects)
        return finish_candidate(m,policy,owner=owner,mode=mode,idle=idle,now=now)

    def claim_completion(self,policy,*,idle,mode="manual",mission_id=None,owner_user_id=None,message_id=None,
                         remote_projects=None):
        """Persist a one-shot claim before network I/O; never renew development."""
        if mode not in ("manual","automatic") or idle is not True:
            return None
        if mode=="manual" and (not isinstance(mission_id,str) or not re.fullmatch(r"[0-9a-f]{32}",mission_id)
                or type(owner_user_id) is not int or type(message_id) is not int or message_id<=0):
            return None
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            row,m=self._completion_latest(db)
            if not m:
                return None
            previous=m.get("completion_attempt") or {}
            if previous.get("state")=="claimed":
                return None
            if mode=="automatic":
                if previous or m.get("completion_policy")!=AUTO_COMPLETION:
                    return None
                mission_id,owner_user_id,message_id=m["mission_id"],m["owner_user_id"],m["message_id"]
            elif m["mission_id"]!=mission_id or m["owner_user_id"]!=owner_user_id:
                return None
            p=self._completion_preview(db,m,policy,owner=owner_user_id,mode=mode,idle=idle,now=now,
                                       remote_projects=remote_projects)
            if p is None:
                return None
            if mode=="manual":
                for table in ("missions","mission_reviews","mission_cognition_recovery","mission_continuation_preview",
                              "mission_second_task","mission_renewals","mission_accumulated_reviews",
                              "mission_verification_recovery","mission_goal_evaluations","mission_completion_attempts","mission_goal_history",
                              "mission_review_recovery","mission_source_evidence","mission_test_evidence",
                              "mission_post_verification","mission_scope_evidence"):
                    if db.execute(f"SELECT 1 FROM {table} WHERE chat_id=? AND message_id=?",
                                  (policy.chat_id,message_id)).fetchone():
                        return None
            deadline=now+MANUAL_SECONDS
            if mode=="automatic":
                deadline=min(deadline,m["expires_at"])
            req=dict(schema_version=1,attempt_id=uuid.uuid4().hex,mission_id=mission_id,
                owner_user_id=owner_user_id,chat_id=policy.chat_id,message_id=message_id,
                mode=mode,authorized_at=now,deadline=deadline,identity=p["identity"],
                grant_body_sha256=checkpoint_digest(json.loads(row[0])),
                source_status=m["status"],source_ended_at=m.get("ended_at"),source_end_reason=m.get("end_reason"))
            if db.execute("""INSERT OR IGNORE INTO mission_completion_attempts
                (attempt_id,mission_id,chat_id,message_id,mode,request_body,request_sha256,state)
                VALUES (?,?,?,?,?,?,?,'claimed')""",(req["attempt_id"],mission_id,policy.chat_id,message_id,
                mode,json.dumps(req,ensure_ascii=False,sort_keys=True),checkpoint_digest(req))).rowcount!=1:
                return None
            return req

    def _completion_current(self,db,req,policy,now,idle,remote_projects=None):
        row,m=self._completion_latest(db)
        if (not m or m["mission_id"]!=req["mission_id"]
                or m["status"]!=req["source_status"] or m.get("ended_at")!=req["source_ended_at"]
                or m.get("end_reason")!=req["source_end_reason"]
                or not req["authorized_at"]<=now<req["deadline"]
                or checkpoint_digest(json.loads(row[0]))!=req["grant_body_sha256"]):
            return None,None
        a=m.get("completion_attempt") or {}
        if a.get("state")!="claimed" or a.get("request")!=req:
            return None,None
        p=self._completion_preview(db,m,policy,owner=req["owner_user_id"],mode=req["mode"],idle=idle,now=now,
                                   remote_projects=remote_projects)
        if not p or p["identity"]!=req["identity"]:
            return None,None
        return m,p

    def completion_claim_live(self,req,policy,*,idle,remote_projects=None):
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            m,p=self._completion_current(db,req,policy,now,idle,remote_projects)
            return p is not None

    def finish_completion(self,req,policy,*,idle,head=None,observed_at=None,permitted=True,remote_projects=None):
        """Commit the report and lifecycle together, or persist only a blocked attempt."""
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            attempt=db.execute("""SELECT request_body,request_sha256,state FROM mission_completion_attempts
                WHERE attempt_id=?""",(req["attempt_id"],)).fetchone()
            if not attempt or attempt[2]!="claimed":
                return None
            if json.loads(attempt[0])!=req or attempt[1]!=checkpoint_digest(req):
                raise ValueError("completion claim identity mismatch")
            m,p=self._completion_current(db,req,policy,now,idle,remote_projects) if permitted is True else (None,None)
            reason=None
            if not p:
                reason="grant_or_checkpoint_changed"
            elif head is None:
                reason="remote_head_unavailable"
            elif head!=req["identity"]["head_sha"]:
                reason="remote_head_mismatch"
            elif (type(observed_at) is not int or not req["authorized_at"]<=observed_at<=now
                  or now-observed_at>REMOTE_MAX_AGE):
                reason="remote_observation_stale"
            if reason:
                db.execute("""UPDATE mission_completion_attempts SET state='blocked',ended_at=?,reason=?
                    WHERE attempt_id=? AND state='claimed'""",(now,reason,req["attempt_id"]))
                return dict(state="blocked",reason=reason)
            if "remote_goal" in req["identity"]:
                from mission_remote_completion import record as remote_record
                record=remote_record(m,req,p,head=head,observed_at=observed_at,now=now)
            else:
                record=completion_record_body(m,req,p,head=head,observed_at=observed_at,now=now)
            checksum=checkpoint_digest(record)
            db.execute("INSERT INTO mission_completion_records VALUES (?,?,?)",
                (m["mission_id"],json.dumps(record,ensure_ascii=False,sort_keys=True),checksum))
            if db.execute("""UPDATE missions SET status='completed',ended_at=?,end_reason='host_admitted_completion'
                WHERE mission_id=? AND status=?""",(now,m["mission_id"],req["source_status"])).rowcount!=1:
                raise ValueError("completion lifecycle changed")
            if db.execute("""UPDATE mission_completion_attempts SET state='completed',ended_at=?,reason='host_admitted_completion'
                WHERE attempt_id=? AND state='claimed'""",(now,req["attempt_id"])).rowcount!=1:
                raise ValueError("completion claim changed")
            if m.get("agency_origin"):
                from project_task_results import accept_completed
                accept_completed(db,m,checksum,policy,now)
            return dict(state="completed",reason="host_admitted_completion",completion_sha256=checksum)

    def settle_agency_mission(self,policy,*,idle):
        """Close only a conclusively stopped agency child; no task acceptance."""
        if idle is not True:
            return None
        from project_agency_settlement import stopped_reason
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            m=self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE status='active'").fetchone()))
            why=stopped_reason(m,policy,now)
            if why is None:
                return None
            if db.execute("""UPDATE missions SET status='invalidated',ended_at=?,end_reason=?
                WHERE mission_id=? AND status='active'""",(now,why,m["mission_id"])).rowcount!=1:
                return None
            return dict(mission_id=m["mission_id"],state="invalidated",reason=why)

    def recover_completion(self):
        """A network observation lost to a restart is never replayed automatically."""
        with closing(self.journal._connect()) as db,db:
            self.journal._check_identity(db)
            db.execute("""UPDATE mission_completion_attempts SET state='interrupted',ended_at=?,reason='restart_after_claim'
                WHERE state='claimed'""",(int(self.clock()),))

    def arm_goal_evaluation(self, *, owner_user_id, message_id, policy):
        if type(owner_user_id) is not int or type(message_id) is not int or message_id<=0:
            return False
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            self._refresh(db,policy,int(self.clock()))
            mission=self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE status='active'").fetchone()))
            cp=goal_candidate(mission,policy)
            if not cp or mission["owner_user_id"]!=owner_user_id or mission.get("goal_evaluation"):
                return False
            for table in ("missions","mission_reviews","mission_cognition_recovery",
                          "mission_continuation_preview","mission_second_task","mission_renewals",
                          "mission_accumulated_reviews","mission_verification_recovery","mission_goal_evaluations",
                          "mission_completion_attempts","mission_goal_history"):
                if db.execute(f"SELECT 1 FROM {table} WHERE chat_id=? AND message_id=?",
                              (policy.chat_id,message_id)).fetchone():
                    return False
            return db.execute("""INSERT OR IGNORE INTO mission_goal_evaluations
                (mission_id,chat_id,message_id,owner_user_id,request_body,request_sha256,state)
                VALUES (?,?,?,?,?,?,'ready')""",(cp["mission_id"],policy.chat_id,message_id,owner_user_id,
                json.dumps(cp,ensure_ascii=False,sort_keys=True),checkpoint_digest(cp))).rowcount==1

    def claim_post_goal(self,mid,*,owner_user_id,message_id,policy,denial=None):
        """Archive the first attempt and claim one post-expiry turn atomically."""
        def reject(reason):
            if denial is not None:
                denial.append(reason)
            return None
        if (not isinstance(mid,str) or not re.fullmatch(r"[0-9a-f]{32}",mid)
                or type(owner_user_id) is not int or type(message_id) is not int or message_id<=0):
            return reject("invalid_request")
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            raw,m=self._completion_latest(db)
            if not m or m["mission_id"]!=mid or m["owner_user_id"]!=owner_user_id or owner_user_id not in policy.owners:
                return reject("latest_owned_mission_required")
            if m.get("goal_evaluation_history"):
                return reject("attempt_limit_reached")
            req,reason=post_goal_request(m,policy,raw[0],owner=owner_user_id,message=message_id,now=now)
            if not req:
                return reject(reason)
            for table in ("missions","mission_reviews","mission_cognition_recovery","mission_continuation_preview",
                          "mission_second_task","mission_renewals","mission_accumulated_reviews",
                          "mission_verification_recovery","mission_goal_evaluations","mission_completion_attempts",
                          "mission_goal_history","mission_review_recovery","mission_source_evidence",
                          "mission_test_evidence","mission_post_verification","mission_scope_evidence"):
                if db.execute(f"SELECT 1 FROM {table} WHERE chat_id=? AND message_id=?",
                              (policy.chat_id,message_id)).fetchone():
                    return reject("source_message_already_used")
            archive_and_rearm(db,m,req,mode="post_expiry",reason="contract_changed",
                chat_id=policy.chat_id,message_id=message_id,now=now)
            db.execute("""UPDATE mission_goal_evaluations SET state='claimed',claimed_at=?
                WHERE mission_id=? AND state='ready'""",(now,mid))
            return self._with_cognition(db,self._row(raw))

    def arm_goal_retry(self,mission_id,*,owner_user_id,message_id,policy):
        if (not isinstance(mission_id,str) or not re.fullmatch(r"[0-9a-f]{32}",mission_id)
                or type(owner_user_id) is not int or type(message_id) is not int or message_id<=0):
            return False
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            m=self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE status='active'").fetchone()))
            if not m or m["mission_id"]!=mission_id or m["owner_user_id"]!=owner_user_id:
                return False
            reason=retry_reason(m,policy)
            if not reason:
                return False
            for table in ("missions","mission_reviews","mission_cognition_recovery","mission_continuation_preview",
                          "mission_second_task","mission_renewals","mission_accumulated_reviews",
                          "mission_verification_recovery","mission_goal_evaluations","mission_completion_attempts",
                          "mission_goal_history"):
                if db.execute(f"SELECT 1 FROM {table} WHERE chat_id=? AND message_id=?",
                              (policy.chat_id,message_id)).fetchone():
                    return False
            cp=goal_candidate(m,policy)
            archive_and_rearm(db,m,cp,mode="manual",reason=reason,
                chat_id=policy.chat_id,message_id=message_id,now=now)
            return True

    def claim_goal_evaluation(self,policy):
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            mission=self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE status='active'").fetchone()))
            a=(mission or {}).get("goal_evaluation") or {}
            if not a and (mission or {}).get("completion_policy")==AUTO_COMPLETION:
                cp=goal_candidate(mission,policy)
                if cp is None:
                    return None
                if db.execute("""INSERT OR IGNORE INTO mission_goal_evaluations
                    (mission_id,chat_id,message_id,owner_user_id,request_body,request_sha256,state)
                    VALUES (?,?,?,?,?,?,'ready')""",(cp["mission_id"],mission["chat_id"],mission["message_id"],
                    mission["owner_user_id"],json.dumps(cp,ensure_ascii=False,sort_keys=True),checkpoint_digest(cp))).rowcount!=1:
                    return None
                a={"state":"ready","request":cp}
            if a and (mission or {}).get("completion_policy")==AUTO_COMPLETION:
                retry=retry_reason(mission,policy,automatic=True)
                if retry:
                    cp=goal_candidate(mission,policy)
                    archive_and_rearm(db,mission,cp,mode="automatic",reason=retry,
                        chat_id=mission["chat_id"],message_id=mission["message_id"],now=now)
                    mission=self._with_cognition(db,self._row(db.execute(
                        "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",
                        (mission["mission_id"],)).fetchone()))
                    a=mission["goal_evaluation"]
            if a.get("state")!="ready":
                return None
            if goal_candidate(mission,policy)!=a["request"]:
                db.execute("""UPDATE mission_goal_evaluations SET state='discarded',ended_at=?,
                    reason='grant_or_checkpoint_changed' WHERE mission_id=? AND state='ready'""",(now,mission["mission_id"]))
                return None
            db.execute("""UPDATE mission_goal_evaluations SET state='claimed',claimed_at=?
                WHERE mission_id=? AND state='ready'""",(now,mission["mission_id"]))
            return self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",
                (mission["mission_id"],)).fetchone()))

    def finish_goal_evaluation(self,mid,request,policy,*,text=None,reason="turn_failed",permitted=True):
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            mission=self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",(mid,)).fetchone()))
            a=(mission or {}).get("goal_evaluation") or {}
            if a.get("state")!="claimed" or a["request"]!=request:
                return False
            result=None
            latest=db.execute("SELECT mission_id FROM missions ORDER BY seq DESC LIMIT 1").fetchone()
            if (not permitted or ("post_goal_authority" in request and latest!=(mid,))
                    or not goal_claim_live(mission,request,policy,now)):
                state,reason="discarded","grant_or_checkpoint_changed"
            elif text is None:
                state,reason="failed",reason if reason in FAILURE_CODES else "turn_failed"
            else:
                try:
                    result=parse_evaluation(text,mission)
                    state,reason="observed",None
                except GoalEvaluationError as exc:
                    state,reason="failed",str(exc)
            return db.execute("""UPDATE mission_goal_evaluations SET state=?,ended_at=?,reason=?,
                evaluation_body=?,evaluation_sha256=? WHERE mission_id=? AND state='claimed'""",
                (state,now,reason,json.dumps(result,ensure_ascii=False,sort_keys=True) if result else None,
                 checkpoint_digest(result) if result else None,mid)).rowcount==1

    def recover_goal_evaluation(self,*,enabled,durable=False):
        with closing(self.journal._connect()) as db,db:
            self.journal._check_identity(db)
            now=int(self.clock())
            if durable:
                from mission_goal_cognitive_runtime import preserve_pending
                db.execute("BEGIN IMMEDIATE")
                preserve_pending(db,enabled=enabled,now=now)
            else:
                db.execute("""UPDATE mission_goal_evaluations SET state='interrupted',ended_at=?,
                    reason='restart_after_claim' WHERE state='claimed'""",(now,))
            if not enabled:
                db.execute("""UPDATE mission_goal_evaluations SET state='discarded',ended_at=?,
                    reason='cognition_disabled' WHERE state='ready'""",(now,))

    def claim_regression(self, policy):
        """At most one read-only observation per verified task, no budget debit."""
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            mission=self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE status='active'").fetchone()))
            if not policy.execution_enabled or not mission:
                return None
            existing=mission.get("regression_evidence",[])
            if any(r["state"]=="claimed" for r in existing):
                return None
            seen={r["request"]["task_no"] for r in existing}
            pending=[cp for cp in regression_candidates(mission) if cp["task_no"] not in seen]
            if not pending:
                return None
            cp=pending[-1]
            db.execute("""INSERT INTO mission_regression
                (mission_id,task_no,request_body,request_sha256,state,claimed_at)
                VALUES (?,?,?,?,'claimed',?)""",(cp["mission_id"],cp["task_no"],
                json.dumps(cp,ensure_ascii=False,sort_keys=True),checkpoint_digest(cp),now))
            return cp

    def finish_regression(self, cp, policy, *, observation=None, reason="", permitted=True):
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            mid,no=cp["mission_id"],cp["task_no"]
            row=db.execute("""SELECT request_sha256,state FROM mission_regression
                WHERE mission_id=? AND task_no=?""",(mid,no)).fetchone()
            if row!=(checkpoint_digest(cp),"claimed"):
                return False
            mission=self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",(mid,)).fetchone()))
            if not permitted or not policy.execution_enabled or cp not in regression_candidates(mission):
                state,reason,observation="discarded","grant_or_checkpoint_changed",None
            elif observation is None:
                state="unavailable"
                reason=reason if reason in REGRESSION_REASONS else "unexpected_error"
            else:
                state,reason="observed",None
                if len(json.dumps(observation,ensure_ascii=False))>64000:
                    state,reason,observation="unavailable","tree_invalid_or_over_limit",None
            return db.execute("""UPDATE mission_regression SET state=?,reason=?,ended_at=?,
                observation_body=?,observation_sha256=? WHERE mission_id=? AND task_no=? AND state='claimed'""",
                (state,reason,now,json.dumps(observation,ensure_ascii=False,sort_keys=True) if observation else None,
                 checkpoint_digest(observation) if observation else None,mid,no)).rowcount==1

    def recover_regression(self):
        with closing(self.journal._connect()) as db,db:
            self.journal._check_identity(db)
            db.execute("""UPDATE mission_regression SET state='interrupted',reason='restart_after_claim',ended_at=?
                WHERE state='claimed'""",(int(self.clock()),))

    def claim_scope_evidence(self,mid,*,owner_user_id,message_id,policy,projects,automatic=False):
        if (not isinstance(mid,str) or not re.fullmatch(r"[0-9a-f]{32}",mid)
                or type(owner_user_id) is not int or type(message_id) is not int or message_id<=0):
            return None
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            raw=db.execute("SELECT grant_body,status,ended_at,end_reason FROM missions ORDER BY seq DESC LIMIT 1").fetchone()
            m=self._with_cognition(db,self._row(raw))
            if (not m or m["mission_id"]!=mid or m["project"] not in projects or m.get("scope_evidence")):
                return None
            if type(automatic) is not bool or (automatic and not auto_claim_allowed(m,policy,owner_user_id,message_id,now,"scope",projects)):
                return None
            cp=scope_candidate(m,policy,owner_user_id,now)
            if not cp:
                return None
            if not automatic:
                for table in ("missions","mission_reviews","mission_cognition_recovery",
                              "mission_continuation_preview","mission_second_task","mission_renewals",
                              "mission_accumulated_reviews","mission_verification_recovery",
                              "mission_goal_evaluations","mission_goal_history","mission_completion_attempts",
                              "mission_review_recovery","mission_source_evidence","mission_test_evidence",
                              "mission_post_verification","mission_scope_evidence"):
                    if db.execute(f"SELECT 1 FROM {table} WHERE chat_id=? AND message_id=?",
                                  (policy.chat_id,message_id)).fetchone():
                        return None
            req=scope_request(m,cp,raw[0],owner=owner_user_id,message=message_id,now=now,automatic=automatic)
            db.execute("""INSERT INTO mission_scope_evidence
                (mission_id,chat_id,message_id,owner_user_id,request_body,request_sha256,state,claimed_at)
                VALUES (?,?,?,?,?,?,'claimed',?)""",(mid,policy.chat_id,message_id,owner_user_id,
                json.dumps(req,ensure_ascii=False,sort_keys=True),checkpoint_digest(req),now))
            return req

    def finish_scope_evidence(self,req,policy,*,projects,observation=None,reason="",permitted=True):
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            mid=req["checkpoint"]["mission_id"]
            row=db.execute("SELECT request_sha256,state FROM mission_scope_evidence WHERE mission_id=?",(mid,)).fetchone()
            if not row or row!=(checkpoint_digest(req),"claimed"):
                return False
            m=self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions ORDER BY seq DESC LIMIT 1").fetchone()))
            if (not permitted or not m or m["mission_id"]!=mid or m["project"] not in projects
                    or not scope_live(m,req,policy,now)):
                state,reason,observation="discarded","grant_or_checkpoint_changed",None
            elif not valid_scope_observation(req,observation):
                state,reason,observation="unavailable",reason if reason in SCOPE_REASONS else "invalid_tree",None
            else:
                state,reason="observed",None
            return db.execute("""UPDATE mission_scope_evidence SET state=?,reason=?,ended_at=?,
                observation_body=?,observation_sha256=? WHERE mission_id=? AND state='claimed'""",
                (state,reason,now,json.dumps(observation,ensure_ascii=False,sort_keys=True) if observation else None,
                 checkpoint_digest(observation) if observation else None,mid)).rowcount==1

    def recover_scope_evidence(self):
        with closing(self.journal._connect()) as db,db:
            self.journal._check_identity(db)
            db.execute("""UPDATE mission_scope_evidence SET state='interrupted',reason='restart_after_claim',ended_at=?
                WHERE state='claimed'""",(int(self.clock()),))

    def claim_source_recovery(self,mid,*,owner_user_id,message_id,policy,projects):
        """One new owner instruction for a known failed automatic read only."""
        if (not isinstance(mid,str) or not re.fullmatch(r"[0-9a-f]{32}",mid)
                or type(owner_user_id) is not int or type(message_id) is not int or message_id<=0):
            return None
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            raw,m=self._completion_latest(db)
            if (not m or m["mission_id"]!=mid or m["status"]!="active"
                    or m.get("evidence_policy")!=AUTO_EVIDENCE or m["project"] not in projects
                    or m.get("source_recovery") or m.get("goal_evaluation")
                    or m.get("test_evidence") or m.get("scope_evidence")
                    or m["used_decisions"]>=m["max_decisions"]):
                return None
            rows=m.get("source_evidence",[])
            cp=source_candidate(m,policy,owner_user_id)
            if (not cp or len(rows)!=1 or rows[0]["request"]!=cp
                    or rows[0]["message_id"]!=m["message_id"] or rows[0]["state"]!="unavailable"
                    or rows[0]["reason"] not in SOURCE_RECOVERABLE):
                return None
            old=rows[0]
            if any(a["outcome"]=="blob_rate_limited" and (a["next_at"] or 0)>now
                   for a in m.get("source_reads",[]) if a["claim_message_id"]==old["message_id"]):
                return None
            for table in ("missions","mission_reviews","mission_cognition_recovery",
                          "mission_continuation_preview","mission_second_task","mission_renewals",
                          "mission_accumulated_reviews","mission_verification_recovery",
                          "mission_goal_evaluations","mission_goal_history","mission_completion_attempts",
                          "mission_review_recovery","mission_source_evidence","mission_test_evidence",
                          "mission_post_verification","mission_scope_evidence","mission_source_recovery"):
                if db.execute(f"SELECT 1 FROM {table} WHERE chat_id=? AND message_id=?",
                              (policy.chat_id,message_id)).fetchone():
                    return None
            g=dict(schema_version=1,mode="owner_source_read_recovery",mission_id=mid,
                owner_user_id=owner_user_id,chat_id=policy.chat_id,message_id=message_id,
                authorized_at=now,deadline=m["expires_at"],
                original_grant_sha256=checkpoint_digest(json.loads(raw[0])),
                prior_sha256=checkpoint_digest(old),request_sha256=checkpoint_digest(cp),
                source_reads=1,developer_turns=0,local_execution=False,repository_writes=False)
            db.execute("INSERT INTO mission_source_recovery VALUES (?,?,?,?,?,?,?)",
                (mid,policy.chat_id,message_id,json.dumps(old,ensure_ascii=False,sort_keys=True),
                 checkpoint_digest(old),json.dumps(g,ensure_ascii=False,sort_keys=True),checkpoint_digest(g)))
            db.execute("""UPDATE mission_source_evidence SET message_id=?,state='claimed',claimed_at=?,
                ended_at=NULL,reason=NULL,observation_body=NULL,observation_sha256=NULL
                WHERE mission_id=? AND task_no=? AND state='unavailable'""",
                (message_id,now,mid,cp["task_no"]))
            return cp

    def audit_source_read(self,cp,policy,*,message_id,blob,attempt,outcome,http_status,next_at):
        """Reserve a bounded GET before I/O; persist safe diagnostics afterwards."""
        if (blob not in {x["git_blob_sha"] for x in cp["paths"]} or type(attempt) is not int
                or not 1<=attempt<=3 or (outcome is not None and outcome not in SOURCE_REASONS|{"observed"})
                or (http_status is not None and (type(http_status) is not int or not 100<=http_status<=599))
                or (next_at is not None and type(next_at) is not int)):
            return False
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            mid=cp["mission_id"]
            row=db.execute("""SELECT state,message_id,request_sha256 FROM mission_source_evidence
                WHERE mission_id=? AND task_no=?""",(mid,cp["task_no"])).fetchone()
            if row!=("claimed",message_id,checkpoint_digest(cp)):
                return False
            key=(mid,message_id,blob,attempt)
            if outcome is not None:
                return db.execute("""UPDATE mission_source_reads SET outcome=?,http_status=?,next_at=?
                    WHERE mission_id=? AND claim_message_id=? AND blob_sha=? AND attempt=? AND outcome IS NULL""",
                    (outcome,http_status,next_at,*key)).rowcount==1
            m=self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",(mid,)).fetchone()))
            if not m or source_candidate(m,policy,m["owner_user_id"])!=cp:
                return False
            if attempt>1:
                prev=db.execute("""SELECT outcome,next_at FROM mission_source_reads WHERE mission_id=?
                    AND claim_message_id=? AND blob_sha=? AND attempt=?""",(*key[:3],attempt-1)).fetchone()
                if not prev or prev[0] not in SOURCE_RECOVERABLE or (prev[1] or 0)>now+1:
                    return False
            return db.execute("""INSERT OR IGNORE INTO mission_source_reads
                (mission_id,claim_message_id,blob_sha,attempt,started_at) VALUES (?,?,?,?,?)""",(*key,now)).rowcount==1

    def claim_source_evidence(self,mid,*,owner_user_id,message_id,policy,projects,automatic=False):
        if (not isinstance(mid,str) or not re.fullmatch(r"[0-9a-f]{32}",mid)
                or type(owner_user_id) is not int or type(message_id) is not int or message_id<=0):
            return None
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            m=self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE status='active'").fetchone()))
            if not m or m["mission_id"]!=mid or m["project"] not in projects:
                return None
            if type(automatic) is not bool or (automatic and not auto_claim_allowed(m,policy,owner_user_id,message_id,now,"source",projects)):
                return None
            cp=source_candidate(m,policy,owner_user_id)
            if not cp or m.get("source_evidence") or (m.get("scope_evidence") or {}).get("state")=="claimed":
                return None
            if not automatic:
                for table in ("missions","mission_reviews","mission_cognition_recovery",
                              "mission_continuation_preview","mission_second_task","mission_renewals",
                              "mission_accumulated_reviews","mission_verification_recovery",
                              "mission_goal_evaluations","mission_goal_history","mission_completion_attempts",
                              "mission_review_recovery","mission_source_evidence","mission_test_evidence","mission_post_verification","mission_scope_evidence"):
                    if db.execute(f"SELECT 1 FROM {table} WHERE chat_id=? AND message_id=?",
                                  (policy.chat_id,message_id)).fetchone():
                        return None
            db.execute("""INSERT INTO mission_source_evidence
                (mission_id,task_no,chat_id,message_id,owner_user_id,request_body,request_sha256,state,claimed_at)
                VALUES (?,?,?,?,?,?,?,'claimed',?)""",(mid,cp["task_no"],policy.chat_id,message_id,owner_user_id,
                json.dumps(cp,ensure_ascii=False,sort_keys=True),checkpoint_digest(cp),now))
            return cp

    def finish_source_evidence(self,cp,policy,*,projects,observation=None,reason="",permitted=True,claim_message_id=None):
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            mid,no=cp["mission_id"],cp["task_no"]
            row=db.execute("""SELECT request_sha256,state,owner_user_id,message_id FROM mission_source_evidence
                WHERE mission_id=? AND task_no=?""",(mid,no)).fetchone()
            if not row or row[:2]!=(checkpoint_digest(cp),"claimed"):
                return False
            if (claim_message_id is not None and row[3]!=claim_message_id) or (
                    claim_message_id is None and read_source_recovery(db,mid)):
                return False
            m=self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",(mid,)).fetchone()))
            if (not permitted or not m or m["project"] not in projects
                    or source_candidate(m,policy,row[2])!=cp):
                state,reason,observation="discarded","grant_or_checkpoint_changed",None
            elif not valid_source_observation(cp,observation):
                state,reason,observation="unavailable",(
                    reason if reason in SOURCE_REASONS else "blob_invalid"),None
            else:
                state,reason="observed",None
            return db.execute("""UPDATE mission_source_evidence SET state=?,reason=?,ended_at=?,
                observation_body=?,observation_sha256=? WHERE mission_id=? AND task_no=? AND state='claimed'""",
                (state,reason,now,json.dumps(observation,ensure_ascii=False,sort_keys=True) if observation else None,
                 checkpoint_digest(observation) if observation else None,mid,no)).rowcount==1

    def recover_source_evidence(self):
        with closing(self.journal._connect()) as db,db:
            self.journal._check_identity(db)
            db.execute("""UPDATE mission_source_evidence SET state='interrupted',reason='restart_after_claim',ended_at=?
                WHERE state='claimed'""",(int(self.clock()),))

    def claim_test_evidence(self,mid,*,owner_user_id,message_id,policy,projects,denial=None,post=False,automatic=False):
        def reject(reason):
            if denial is not None:
                denial.append(reason)
            return None
        if (type(post) is not bool or not isinstance(mid,str) or not re.fullmatch(r"[0-9a-f]{32}",mid)
                or type(owner_user_id) is not int or type(message_id) is not int or message_id<=0):
            return reject("invalid_request")
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            raw=db.execute("SELECT grant_body,status,ended_at,end_reason FROM missions ORDER BY seq DESC LIMIT 1").fetchone() if post else db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE status='active'").fetchone()
            m=self._with_cognition(db,self._row(raw))
            if not m or m["mission_id"]!=mid:
                row=db.execute("SELECT grant_body,status,end_reason FROM missions WHERE mission_id=?",(mid,)).fetchone()
                if row and json.loads(row[0]).get("owner_user_id")==owner_user_id and owner_user_id in policy.owners:
                    return reject("mission_"+row[1]+("_"+row[2] if row[2] else ""))
                return reject("active_mission_not_found")
            if m["owner_user_id"]!=owner_user_id or owner_user_id not in policy.owners:
                return reject("owner_mismatch")
            if m["project"] not in projects:
                return reject("local_unittest_project_not_enabled")
            if m.get("test_evidence"):
                return reject("test_evidence_already_claimed")
            if (m.get("scope_evidence") or {}).get("state")=="claimed":
                return reject("scope_evidence_busy")
            if post and m.get("post_verification"):
                return reject("post_verification_already_authorized")
            if type(automatic) is not bool or (automatic and not auto_claim_allowed(m,policy,owner_user_id,message_id,now,"test",projects)) or (automatic and post):
                return reject("automatic_evidence_not_admitted")
            cp=expired_checkpoint(m,policy,owner_user_id,now) if post else test_candidate(m,policy,owner_user_id)
            if not cp:
                return reject("stopping_grant_or_test_checkpoint_not_ready")
            if not automatic:
                for table in ("missions","mission_reviews","mission_cognition_recovery",
                              "mission_continuation_preview","mission_second_task","mission_renewals",
                              "mission_accumulated_reviews","mission_verification_recovery",
                              "mission_goal_evaluations","mission_goal_history","mission_completion_attempts",
                              "mission_review_recovery","mission_source_evidence","mission_test_evidence","mission_post_verification","mission_scope_evidence"):
                    if db.execute(f"SELECT 1 FROM {table} WHERE chat_id=? AND message_id=?",
                                  (policy.chat_id,message_id)).fetchone():
                        return reject("source_message_already_used")
            if post:
                g=insert_post_grant(db,make_post_grant(m,cp,raw[0],owner=owner_user_id,
                    chat=policy.chat_id,message=message_id,now=now))
                cp={**cp,"post_verification_sha256":g["grant_sha256"]}
            db.execute("""INSERT INTO mission_test_evidence
                (mission_id,task_no,chat_id,message_id,owner_user_id,request_body,request_sha256,state,claimed_at)
                VALUES (?,?,?,?,?,?,?,'claimed',?)""",(mid,cp["task_no"],policy.chat_id,message_id,owner_user_id,
                json.dumps(cp,ensure_ascii=False,sort_keys=True),checkpoint_digest(cp),now))
            return cp

    def finish_test_evidence(self,cp,policy,*,projects,observation=None,reason="",permitted=True):
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            mid,no=cp["mission_id"],cp["task_no"]
            row=db.execute("""SELECT request_sha256,state,owner_user_id FROM mission_test_evidence
                WHERE mission_id=? AND task_no=?""",(mid,no)).fetchone()
            if not row or row[:2]!=(checkpoint_digest(cp),"claimed"):
                return False
            m=self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",(mid,)).fetchone()))
            latest=db.execute("SELECT mission_id FROM missions ORDER BY seq DESC LIMIT 1").fetchone()
            expected=(post_test_candidate(m,policy,row[2],now) if "post_verification_sha256" in cp
                and latest==(mid,) else test_candidate(m,policy,row[2]))
            if (not permitted or not m or m["project"] not in projects or expected!=cp):
                state,reason,observation="discarded","grant_or_checkpoint_changed",None
            elif not normalize_test_observation(cp,observation):
                state,reason,observation="unavailable",(
                    reason if reason in TEST_REASONS else "test_details_unavailable"),None
            else:
                observation=normalize_test_observation(cp,observation)
                state,reason="observed",None
            return db.execute("""UPDATE mission_test_evidence SET state=?,reason=?,ended_at=?,
                observation_body=?,observation_sha256=? WHERE mission_id=? AND task_no=? AND state='claimed'""",
                (state,reason,now,json.dumps(observation,ensure_ascii=False,sort_keys=True) if observation else None,
                 checkpoint_digest(observation) if observation else None,mid,no)).rowcount==1

    def recover_test_evidence(self):
        with closing(self.journal._connect()) as db,db:
            self.journal._check_identity(db)
            db.execute("""UPDATE mission_test_evidence SET state='interrupted',reason='restart_after_claim',ended_at=?
                WHERE state='claimed'""",(int(self.clock()),))

    def claim_snapshot(self, policy):
        """At most one read-only observation per verified task, no budget debit."""
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            mission=self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE status='active'").fetchone()))
            if not policy.execution_enabled or not mission:
                return None
            existing=mission.get("project_snapshots",[])
            if any(r["state"]=="claimed" for r in existing):
                return None
            seen={r["request"]["task_no"] for r in existing}
            cp=snapshot_candidate(mission)
            if cp is None or cp["task_no"] in seen:
                return None
            db.execute("""INSERT INTO mission_snapshots
                (mission_id,task_no,request_body,request_sha256,state,claimed_at)
                VALUES (?,?,?,?,'claimed',?)""",(cp["mission_id"],cp["task_no"],
                json.dumps(cp,ensure_ascii=False,sort_keys=True),checkpoint_digest(cp),now))
            return cp

    def finish_snapshot(self, cp, policy, *, observation=None, reason="", permitted=True):
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            mid,no=cp["mission_id"],cp["task_no"]
            row=db.execute("""SELECT request_sha256,state FROM mission_snapshots
                WHERE mission_id=? AND task_no=?""",(mid,no)).fetchone()
            if row!=(checkpoint_digest(cp),"claimed"):
                return False
            mission=self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",(mid,)).fetchone()))
            if not permitted or not policy.execution_enabled or cp != snapshot_candidate(mission):
                state,reason,observation="discarded","grant_or_checkpoint_changed",None
            elif observation is None:
                state="unavailable"
                reason=reason if reason in SNAPSHOT_REASONS else "unexpected_error"
            else:
                state,reason="observed",None
                if len(json.dumps(observation,ensure_ascii=False))>256000:
                    state,reason,observation="unavailable","tree_invalid_or_over_limit",None
            return db.execute("""UPDATE mission_snapshots SET state=?,reason=?,ended_at=?,
                observation_body=?,observation_sha256=? WHERE mission_id=? AND task_no=? AND state='claimed'""",
                (state,reason,now,json.dumps(observation,ensure_ascii=False,sort_keys=True) if observation else None,
                 checkpoint_digest(observation) if observation else None,mid,no)).rowcount==1

    def recover_snapshot(self):
        with closing(self.journal._connect()) as db,db:
            self.journal._check_identity(db)
            db.execute("""UPDATE mission_snapshots SET state='interrupted',reason='restart_after_claim',ended_at=?
                WHERE state='claimed'""",(int(self.clock()),))

    def arm_accumulated_review(self, mission_id: str, *, owner_user_id: int,
                               message_id: int, policy: MissionPolicy) -> bool:
        """One explicit read-only review of the verified second checkpoint."""
        if (not isinstance(mission_id,str) or not re.fullmatch(r"[0-9a-f]{32}",mission_id)
                or type(owner_user_id) is not int or owner_user_id not in policy.owners
                or type(message_id) is not int or message_id <= 0):
            raise MissionRejected("invalid_accumulated_review_source")
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            self._refresh(db,policy,int(self.clock()))
            mission = self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=? AND status='active'",
                (mission_id,)).fetchone()))
            cp = accumulated_checkpoint(mission)
            if (not policy.execution_enabled or not cp or mission.get("autonomous_grant")
                    or mission["owner_user_id"] != owner_user_id
                    or mission["used_decisions"] >= mission["max_decisions"]):
                return False
            for table in ("missions","mission_reviews","mission_cognition_recovery",
                          "mission_continuation_preview","mission_second_task","mission_renewals",
                          "mission_accumulated_reviews"):
                if db.execute(f"SELECT 1 FROM {table} WHERE chat_id=? AND message_id=?",
                              (policy.chat_id,message_id)).fetchone():
                    return False
            return db.execute("""INSERT OR IGNORE INTO mission_accumulated_reviews
                (mission_id,chat_id,message_id,owner_user_id,checkpoint_body,state)
                VALUES (?,?,?,?,?,'ready')""",(mission_id,policy.chat_id,message_id,owner_user_id,
                json.dumps(cp,ensure_ascii=False,sort_keys=True))).rowcount == 1

    def arm_accumulated_retry(self,mid,task_no,*,owner_user_id,message_id,policy):
        if (not isinstance(mid,str) or not re.fullmatch(r"[0-9a-f]{32}",mid)
                or type(task_no) is not int or not 2<=task_no<=30
                or type(owner_user_id) is not int or type(message_id) is not int or message_id<=0):
            return False
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            m=self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE status='active'").fetchone()))
            if not m or m["mission_id"]!=mid or m["owner_user_id"]!=owner_user_id:
                return False
            t=review_retry_candidate(m,policy)
            if not t or t["task_no"]!=task_no:
                return False
            for table in ("missions","mission_reviews","mission_cognition_recovery",
                          "mission_continuation_preview","mission_second_task","mission_renewals",
                          "mission_accumulated_reviews","mission_verification_recovery",
                          "mission_goal_evaluations","mission_goal_history","mission_completion_attempts",
                          "mission_review_recovery"):
                if db.execute(f"SELECT 1 FROM {table} WHERE chat_id=? AND message_id=?",
                              (policy.chat_id,message_id)).fetchone():
                    return False
            arm_review_retry(db,m,t,mode="manual",message_id=message_id,now=now)
            return True

    def claim_accumulated_review(self, policy: MissionPolicy) -> dict | None:
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now = int(self.clock())
            self._refresh(db,policy,now)
            mission = self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE status='active'").fetchone()))
            attempt = (mission or {}).get("accumulated_review") or {}
            if not policy.execution_enabled or not mission:
                return None
            if not attempt and mission.get("autonomous_grant")==AUTONOMOUS_GRANT:
                cp=accumulated_checkpoint(mission)
                if (not cp or cp.get("authority")!="autonomous_grant"
                        or mission["used_decisions"]>=mission["max_decisions"]
                        or any(r["state"] in ("ready","claimed") for r in mission.get("recoveries",[]))):
                    return None
                # Claim and debit directly in the same transaction. The original
                # grant message is the source; no invented human amendment.
                db.execute("""INSERT INTO mission_accumulated_reviews
                    (mission_id,chat_id,message_id,owner_user_id,checkpoint_body,state,claimed_at)
                    VALUES (?,?,?,?,?,'claimed',?)""",(mission["mission_id"],mission["chat_id"],
                    mission["message_id"],mission["owner_user_id"],json.dumps(cp,ensure_ascii=False,sort_keys=True),now))
                return self._with_cognition(db,self._row(db.execute(
                    "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",
                    (mission["mission_id"],)).fetchone()))
            if mission.get("autonomous_grant"):
                t=review_retry_candidate(mission,policy,automatic=True)
                if t and t["task_no"]==2:
                    arm_review_retry(db,mission,t,mode="automatic",message_id=mission["message_id"],now=now)
                    mission=self._with_cognition(db,self._row(db.execute(
                        "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",
                        (mission["mission_id"],)).fetchone()))
                    attempt=mission["accumulated_review"]
                if len(mission["task_ledger"])!=2 or not attempt.get("recovery"):
                    return None
            if attempt.get("state") != "ready":
                return None
            if (accumulated_checkpoint(mission) != attempt["checkpoint"]
                    or mission["used_decisions"] >= mission["max_decisions"]):
                db.execute("""UPDATE mission_accumulated_reviews SET state='discarded',ended_at=?,
                    reason='checkpoint_or_budget_changed' WHERE mission_id=? AND state='ready'""",
                    (now,mission["mission_id"]))
                return None
            db.execute("""UPDATE mission_accumulated_reviews SET state='claimed',claimed_at=?
                WHERE mission_id=? AND state='ready'""",(now,mission["mission_id"]))
            return self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",
                (mission["mission_id"],)).fetchone()))

    def finish_accumulated_review(self, mission_id: str, event_id: str, policy: MissionPolicy,
                                  *, decision=None, reason="turn_failed", permitted=True, retry_id=None) -> bool:
        reason = reason if reason in FAILURE_CODES else "turn_failed"
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now = int(self.clock())
            self._refresh(db,policy,now)
            mission = self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",
                (mission_id,)).fetchone()))
            attempt = (mission or {}).get("accumulated_review") or {}
            if (attempt.get("state") != "claimed" or attempt["checkpoint"]["event_id"] != event_id
                    or review_retry_id(attempt)!=retry_id):
                return False
            body = None
            if (not permitted or not policy.execution_enabled
                    or accumulated_checkpoint(mission) != attempt["checkpoint"]
                    or mission["used_decisions"] > mission["max_decisions"]):
                state,reason = "discarded","grant_or_checkpoint_changed"
            elif decision is None:
                state = "failed"
            else:
                try:
                    body = json.dumps(parse_decision(json.dumps(decision,ensure_ascii=False)),ensure_ascii=False)
                    state,reason = "observed",None
                except (TypeError,ValueError):
                    state,reason = "failed","format_json"
            return db.execute("""UPDATE mission_accumulated_reviews SET state=?,ended_at=?,
                decision_body=?,reason=? WHERE mission_id=? AND state='claimed'""",
                (state,now,body,reason,mission_id)).rowcount == 1

    def recover_accumulated_reviews(self, *, enabled: bool, durable=False):
        with closing(self.journal._connect()) as db, db:
            self.journal._check_identity(db)
            now = int(self.clock())
            if durable:
                from mission_extended_cognition import recover
                db.execute("BEGIN IMMEDIATE")
                recover(db,"accumulated",enabled=enabled,now=now)
            else:
                db.execute("""UPDATE mission_accumulated_reviews SET state='interrupted',ended_at=?,
                    reason='restart_after_claim' WHERE state='claimed'""",(now,))
            if not enabled:
                db.execute("""UPDATE mission_accumulated_reviews SET state='discarded',ended_at=?,
                    reason='cognition_disabled' WHERE state='ready'""",(now,))

    def renew(self, mission_id: str, minutes: int, *, owner_user_id: int,
              message_id: int, policy: MissionPolicy) -> dict | None:
        """Fresh owner consent, narrowly scoped to a quiescent expired first checkpoint."""
        if (not isinstance(mission_id,str) or not re.fullmatch(r"[0-9a-f]{32}",mission_id)
                or type(minutes) is not int or not 1 <= minutes <= 1440
                or type(owner_user_id) is not int or owner_user_id not in policy.owners
                or type(message_id) is not int or message_id <= 0):
            raise MissionRejected("invalid_renewal_source")
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now = int(self.clock())
            self._refresh(db,policy,now)
            mission = self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions ORDER BY seq DESC LIMIT 1").fetchone()))
            if (not mission or mission["mission_id"] != mission_id
                    or mission["status"] != "expired" or mission["end_reason"] != "deadline_reached"
                    or now < mission["expires_at"] or now < (mission["ended_at"] or 0)
                    or mission["owner_user_id"] != owner_user_id or mission["chat_id"] != policy.chat_id
                    or mission["generation"] != policy.generation
                    or policy.projects.get(mission["project"]) != mission["repository"]
                    or not policy.execution_enabled or mission.get("second_task")
                    or mission.get("autonomous_grant")
                    or any(r["state"] in ("ready","claimed") for r in mission.get("recoveries",[]))
                    or mission.get("cognition",{}).get("state") != "observed"
                    or mission.get("review",{}).get("state") != "observed"):
                return None
            for table in ("missions","mission_reviews","mission_cognition_recovery",
                          "mission_continuation_preview","mission_second_task","mission_renewals","mission_accumulated_reviews"):
                if db.execute(f"SELECT 1 FROM {table} WHERE chat_id=? AND message_id=?",
                              (policy.chat_id,message_id)).fetchone():
                    return None
            facts = AdmissionFacts(True,False,{"status":"idle"})
            old = mission["expires_at"]
            live = dict(mission,status="active")
            candidate = self._second_candidate(live,facts)
            if not candidate:
                return None
            new = now + minutes*60
            attempt = live["continuation_preview"]
            prior = attempt["result"]
            # Rebind only the digest/expiry. Do not invent a fresh remote observation.
            refreshed = evaluate_continuation(dict(live,expires_at=new),attempt,attempt["decision"],facts,
                                remote_matches=True,checked_at=prior["remote_checked_at"])
            if refreshed["outcome"] != "eligible_preview":
                return None
            db.execute("""INSERT INTO mission_renewals
                (mission_id,chat_id,message_id,owner_user_id,generation,renewed_at,
                 previous_expires_at,expires_at,preview_body) VALUES (?,?,?,?,?,?,?,?,?)""",
                (mission_id,policy.chat_id,message_id,owner_user_id,policy.generation,now,old,new,
                 json.dumps(refreshed,ensure_ascii=False,sort_keys=True)))
            db.execute("""UPDATE missions SET status='active',ended_at=NULL,end_reason=NULL
                WHERE mission_id=? AND status='expired'""",(mission_id,))
            # A fresh read avoids double counting cognition on an enriched dictionary.
            return self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",
                (mission_id,)).fetchone()))

    @staticmethod
    def _second_candidate(mission, facts):
        if not mission or mission.get("autonomous_grant") or not remaining(mission):
            return None
        attempt = mission.get("continuation_preview") or {}
        old = attempt.get("result") or {}
        if attempt.get("state") != "observed" or old.get("outcome") != "eligible_preview":
            return None
        checked = evaluate_continuation(mission,attempt,attempt.get("decision"),facts,
                                         remote_matches=True,checked_at=0)
        if (checked["outcome"] != "eligible_preview"
                or checked["proposal_sha256"] != old.get("proposal_sha256")
                or any(checked[k] != old.get(k) for k in ("branch","base_sha","event_id","decision"))):
            return None
        return checked

    def arm_second_task(self, mission_id: str, *, owner_user_id: int,
                        message_id: int, policy: MissionPolicy) -> bool:
        """Explicit amendment for exactly the stored preview; never revive a grant."""
        if (type(owner_user_id) is not int or owner_user_id not in policy.owners
                or type(message_id) is not int or message_id <= 0
                or not isinstance(mission_id,str) or not re.fullmatch(r"[0-9a-f]{32}",mission_id)):
            raise MissionRejected("invalid_second_task_source")
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            self._refresh(db,policy,int(self.clock()))
            mission = self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=? AND status='active'",
                (mission_id,)).fetchone()))
            candidate = self._second_candidate(mission,AdmissionFacts(True,False,{"status":"idle"}))
            if (not policy.execution_enabled or not candidate or mission["owner_user_id"] != owner_user_id
                    or mission.get("second_task")):
                return False
            for table in ("missions","mission_reviews","mission_cognition_recovery","mission_continuation_preview","mission_second_task","mission_renewals","mission_accumulated_reviews"):
                if db.execute(f"SELECT 1 FROM {table} WHERE chat_id=? AND message_id=?",
                              (policy.chat_id,message_id)).fetchone():
                    return False
            return db.execute("""INSERT OR IGNORE INTO mission_second_task
                (mission_id,chat_id,message_id,owner_user_id,proposal_sha256,branch,base_sha,task,state)
                VALUES (?,?,?,?,?,?,?,?,'ready')""",(mission_id,policy.chat_id,message_id,owner_user_id,
                    candidate["proposal_sha256"],candidate["branch"],candidate["base_sha"],
                    candidate["decision"]["task"])).rowcount == 1

    def reserve_native_task(self, policy: MissionPolicy, facts: AdmissionFacts) -> dict | None:
        """Atomically reserve N+1 from the original grant, never a retry."""
        if not policy.execution_enabled:
            return None
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            mission=self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE status='active'").fetchone()))
            if (not mission or mission.get("autonomous_grant")!=AUTONOMOUS_GRANT
                    or any(r["state"] in ("ready","claimed") for r in mission.get("recoveries",[]))):
                return None
            candidate=evaluate_autonomous(mission,policy,facts,now=now)
            if (candidate["outcome"]!="eligible_preview" or not 3<=candidate["task_no"]<=30
                    or not permits_worker(mission,candidate["task_no"])):
                return None
            latest_review=mission["task_ledger"][-1].get("review") or {}
            cp=accumulated_checkpoint(mission)
            if not cp or cp!=latest_review.get("checkpoint"):
                return None
            mid,n=mission["mission_id"],candidate["task_no"]
            if candidate.get("semantic_repair"):
                from mission_semantic_repair import archive
                archive(db,mission,candidate)
            db.execute("""INSERT INTO mission_native_tasks
                (mission_id,task_no,depends_on_task_no,branch,proposal_sha256,base_sha,decision_body,state,reserved_at)
                VALUES (?,?,?,?,?,?,?,'reserved',?)""",(mid,n,n-1,candidate["branch"],
                candidate["proposal_sha256"],candidate["base_sha"],
                json.dumps(candidate["decision"],ensure_ascii=False,sort_keys=True),now))
            db.execute("INSERT INTO mission_native_admissions VALUES (?,?,?)",
                (mid,n,json.dumps(candidate,ensure_ascii=False,sort_keys=True)))
            db.execute("INSERT INTO mission_native_task_attempts VALUES (?,?,?,'reserved')",(mid,n,n))
            return self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",(mid,)).fetchone()))

    def bind_native_task(self, mission_id, task_no, branch, work_id):
        if type(task_no) is not int or not 3<=task_no<=30 or type(work_id) is not int or work_id<=0:
            return False
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            if db.execute("SELECT 1 FROM mission_task_ledger WHERE work_id=?",(work_id,)).fetchone():
                return False
            return db.execute("""UPDATE mission_native_tasks SET state='bound',work_id=?
                WHERE mission_id=? AND task_no=? AND branch=? AND state='reserved'""",
                (work_id,mission_id,task_no,branch)).rowcount==1

    def finish_native_task(self, mission_id, task_no, *, work_status=None):
        with closing(self.journal._connect()) as db,db:
            self.journal._check_identity(db)
            db.execute("""UPDATE mission_native_tasks SET state=?,work_status=?
                WHERE mission_id=? AND task_no=? AND state IN ('reserved','bound')""",
                ("returned" if work_status in ("completed","needs_review","failed","stopped","interrupted")
                 else "interrupted",work_status,mission_id,task_no))

    def recover_native_tasks(self, *, durable=False, enabled=True):
        with closing(self.journal._connect()) as db,db:
            self.journal._check_identity(db)
            db.execute("UPDATE mission_native_tasks SET state='interrupted' WHERE state IN ('reserved','bound')")
            if durable:
                from mission_extended_cognition import recover
                recover(db,"native_review",enabled=enabled,now=int(self.clock()))
            else:
                db.execute("""UPDATE mission_native_tasks SET review_state='interrupted',review_reason='restart_after_claim'
                    WHERE review_state='claimed'""")

    def arm_verification_recovery(self, mission_id, task_no, sha, paths, *,
                                  owner_user_id, message_id, policy):
        """Legacy recovery requires a new explicit owner source and exact SHA."""
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            self._refresh(db,policy,int(self.clock()))
            row=db.execute("SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",
                           (mission_id,)).fetchone()
            mission=self._with_cognition(db,self._row(row))
            if (not policy.execution_enabled or not mission or mission["owner_user_id"]!=owner_user_id
                    or owner_user_id not in policy.owners or type(message_id) is not int or message_id<=0):
                return False
            cp=verification_recovery_candidate(mission,json.loads(row[0]),legacy_paths=paths)
            if not cp or cp["task_no"]!=task_no or cp["commit_sha"]!=sha:
                return False
            for table in ("missions","mission_reviews","mission_cognition_recovery","mission_continuation_preview",
                          "mission_second_task","mission_renewals","mission_accumulated_reviews",
                          "mission_verification_recovery"):
                if db.execute(f"SELECT 1 FROM {table} WHERE chat_id=? AND message_id=?",
                              (policy.chat_id,message_id)).fetchone():
                    return False
            return db.execute("""INSERT OR IGNORE INTO mission_verification_recovery
                (mission_id,task_no,recovery_id,chat_id,message_id,request_body,request_sha256,state)
                VALUES (?,?,?,?,?,?,?,'ready')""",(mission_id,task_no,uuid.uuid4().hex,policy.chat_id,message_id,
                    json.dumps(cp,ensure_ascii=False,sort_keys=True),checkpoint_digest(cp))).rowcount==1

    def claim_verification_recovery(self, policy):
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            row=db.execute("SELECT grant_body,status,ended_at,end_reason FROM missions WHERE status='active'").fetchone()
            mission=self._with_cognition(db,self._row(row))
            if not policy.execution_enabled or not mission or not mission["task_ledger"]:
                return None
            no=mission["task_ledger"][-1]["task_no"]
            old=next((r for r in mission.get("verification_recoveries",[]) if r["task_no"]==no),None)
            if old and old["state"]!="ready":
                return None
            cp=verification_recovery_candidate(mission,json.loads(row[0]),
                    legacy_paths=old["request"]["legacy_paths"] if old else None)
            if not cp or (old and cp!=old["request"]):
                if old:
                    db.execute("""UPDATE mission_verification_recovery SET state='discarded',reason='checkpoint_changed',ended_at=?
                        WHERE mission_id=? AND task_no=? AND state='ready'""",(now,mission["mission_id"],no))
                return None
            if old:
                db.execute("""UPDATE mission_verification_recovery SET state='claimed',claimed_at=?
                    WHERE mission_id=? AND task_no=? AND state='ready'""",(now,mission["mission_id"],no))
            else:
                db.execute("""INSERT INTO mission_verification_recovery
                    (mission_id,task_no,recovery_id,request_body,request_sha256,state,claimed_at)
                    VALUES (?,?,?,?,?,'claimed',?)""",(mission["mission_id"],no,uuid.uuid4().hex,
                        json.dumps(cp,ensure_ascii=False,sort_keys=True),checkpoint_digest(cp),now))
            return self._with_cognition(db,self._row(row))

    def finish_verification_recovery(self, mission_id, recovery_id, policy, *,
                                     evidence=None, reason="verification_failed", permitted=True,
                                     remote_confirmed=False):
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            row=db.execute("SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",
                           (mission_id,)).fetchone()
            mission=self._with_cognition(db,self._row(row))
            if not mission:
                return False
            attempt=next((r for r in mission.get("verification_recoveries",[]) if r["recovery_id"]==recovery_id),None)
            if not attempt or attempt["state"]!="claimed":
                return False
            cp=attempt["request"]
            state="failed"
            effective=None
            clean=None
            reasons=("remote_mismatch","verification_denied","workspace_unavailable","local_not_passed",
                     "artifact_unavailable","verification_failed","unexpected_error")
            reason=reason if reason in reasons else "unexpected_error"
            if (not permitted or not policy.execution_enabled or
                    verification_recovery_candidate(mission,json.loads(row[0]),legacy_paths=cp["legacy_paths"])!=cp):
                state,reason="discarded","grant_or_checkpoint_changed"
            elif evidence is not None:
                # Failure observations cannot advance the checkpoint, even
                # if the suite passed before the final remote check failed.
                clean=normalize_observation(cp,evidence)
                accepted=normalize_evidence(cp,evidence) if remote_confirmed is True else None
                if accepted is not None:
                    last=mission["task_ledger"][-1]
                    effective=effective_result(cp,last["result"],last["lineage"],accepted,recovery_id)
                    changed=db.execute("""UPDATE mission_integration SET head_sha=?,event_id=?,work_id=?,
                        state='observed_head',observed_at=? WHERE mission_id=? AND branch=? AND head_sha=? AND state='unverified'""",
                        (cp["commit_sha"],cp["original_event_id"],cp["work_id"],effective["observed_at"],
                         mission_id,cp["branch"],cp["parent_sha"])).rowcount
                    if changed!=1:
                        raise ValueError("recovery integration changed")
                    state,reason="observed",None
            db.execute("""UPDATE mission_verification_recovery SET state=?,reason=?,ended_at=?,evidence_body=?,
                effective_body=?,effective_sha256=? WHERE mission_id=? AND recovery_id=? AND state='claimed'""",
                (state,reason,now,json.dumps(clean,ensure_ascii=False,sort_keys=True) if clean else None,
                 json.dumps(effective,ensure_ascii=False,sort_keys=True) if effective else None,
                 checkpoint_digest(effective) if effective else None,mission_id,recovery_id))
            return state=="observed"

    def recover_verification_attempts(self):
        with closing(self.journal._connect()) as db,db:
            self.journal._check_identity(db)
            db.execute("""UPDATE mission_verification_recovery SET state='interrupted',reason='restart_after_claim',ended_at=?
                WHERE state='claimed'""",(int(self.clock()),))

    def claim_native_review(self, policy):
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now=int(self.clock())
            self._refresh(db,policy,now)
            mission=self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE status='active'").fetchone()))
            if (not policy.execution_enabled or not mission or mission.get("autonomous_grant")!=AUTONOMOUS_GRANT
                    or mission["used_decisions"]>=mission["max_decisions"]
                    or any(r["state"] in ("ready","claimed") for r in mission.get("recoveries",[]))):
                return None
            ledger=mission["task_ledger"]
            if len(ledger)<3:
                return None
            t=review_retry_candidate(mission,policy,automatic=True)
            if t:
                arm_review_retry(db,mission,t,mode="automatic",message_id=mission["message_id"],now=now)
                mission=self._with_cognition(db,self._row(db.execute(
                    "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",
                    (mission["mission_id"],)).fetchone()))
                ledger=mission["task_ledger"]
            review=ledger[-1].get("review")
            if review is not None and (review.get("state")!="ready" or not review.get("recovery")):
                return None
            cp=accumulated_checkpoint(mission)
            if review is not None and cp!=review.get("checkpoint"):
                db.execute("""UPDATE mission_native_tasks SET review_state='discarded',review_reason='checkpoint_changed'
                    WHERE mission_id=? AND task_no=? AND review_state='ready'""",(mission["mission_id"],ledger[-1]["task_no"]))
                return None
            if not cp or cp.get("task_no")!=ledger[-1]["task_no"]:
                return None
            if db.execute("""UPDATE mission_native_tasks SET review_state='claimed',
                review_claimed_at=?,review_event_id=?,review_checkpoint_body=?
                WHERE mission_id=? AND task_no=? AND state IN ('returned','interrupted') AND (review_state IS NULL OR review_state='ready')""",
                (now,cp["event_id"],json.dumps(cp,ensure_ascii=False,sort_keys=True),
                 mission["mission_id"],cp["task_no"])).rowcount!=1:
                return None
            return self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",
                (mission["mission_id"],)).fetchone()))

    def finish_native_review(self, mission_id, task_no, event_id, policy, *,
                             decision=None,reason="turn_failed",permitted=True,retry_id=None):
        reason=reason if reason in FAILURE_CODES else "turn_failed"
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            self._refresh(db,policy,int(self.clock()))
            mission=self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",
                (mission_id,)).fetchone()))
            ledger=(mission or {}).get("task_ledger") or []
            if not ledger or ledger[-1]["task_no"]!=task_no:
                return False
            review=ledger[-1].get("review") or {}
            if (review.get("state")!="claimed" or review.get("event_id")!=event_id
                    or review_retry_id(review)!=retry_id):
                return False
            body=None
            if (not permitted or not policy.execution_enabled
                    or accumulated_checkpoint(mission)!=review["checkpoint"]
                    or mission["used_decisions"]>mission["max_decisions"]):
                state,reason="discarded","grant_or_checkpoint_changed"
            elif decision is None:
                state="failed"
            else:
                try:
                    body=json.dumps(parse_decision(json.dumps(decision,ensure_ascii=False)),ensure_ascii=False)
                    state,reason="observed",None
                except (TypeError,ValueError):
                    state,reason="failed","format_json"
            return db.execute("""UPDATE mission_native_tasks SET review_state=?,review_decision_body=?,review_reason=?
                WHERE mission_id=? AND task_no=? AND review_state='claimed' AND review_event_id=?""",
                (state,body,reason,mission_id,task_no,event_id)).rowcount==1

    def reserve_autonomous_second(self, policy: MissionPolicy, facts: AdmissionFacts) -> dict | None:
        """Reserve exactly task 2 from the initial autonomous grant, no model call.

        A reservation is irrevocably charged even if remote preflight fails.
        Existing second-task worker gates and result binder remain authoritative.
        """
        if not policy.execution_enabled:
            return None
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now = int(self.clock())
            self._refresh(db,policy,now)
            mission = self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE status='active'").fetchone()))
            if (not mission or mission.get("autonomous_grant")!=AUTONOMOUS_GRANT
                    or mission.get("second_task") or mission.get("autonomous_dispatch")
                    or mission.get("continuation_preview") or mission.get("accumulated_review")
                    or any(r["state"] in ("ready","claimed") for r in mission.get("recoveries",[]))):
                return None
            candidate = evaluate_autonomous(mission,policy,facts,now=now)
            if (candidate["outcome"]!="eligible_preview" or candidate["task_no"]!=2
                    or not permits_worker(mission,2)):
                return None
            mid = mission["mission_id"]
            if candidate.get("semantic_repair"):
                from mission_semantic_repair import archive
                archive(db,mission,candidate)
            # message_id is the original human grant source. The separate
            # immutable record distinguishes automatic from explicit amendments.
            db.execute("""INSERT INTO mission_second_task
                (mission_id,chat_id,message_id,owner_user_id,proposal_sha256,branch,base_sha,task,state,reserved_at)
                VALUES (?,?,?,?,?,?,?,?,'reserved',?)""",
                (mid,mission["chat_id"],mission["message_id"],mission["owner_user_id"],
                 candidate["proposal_sha256"],candidate["branch"],candidate["base_sha"],
                 candidate["decision"]["task"],now))
            db.execute("INSERT INTO mission_autonomous_dispatch VALUES (?,2,?,?)",
                (mid,json.dumps(candidate,ensure_ascii=False,sort_keys=True),now))
            db.execute("INSERT INTO mission_worker_turns VALUES (?,2,'reserved')",(mid,))
            return self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",(mid,)).fetchone()))

    def reserve_second_task(self, policy: MissionPolicy, facts: AdmissionFacts) -> dict | None:
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now = int(self.clock())
            self._refresh(db,policy,now)
            mission = self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE status='active'").fetchone()))
            task = (mission or {}).get("second_task") or {}
            if not policy.execution_enabled or task.get("state") != "ready" or not permits_worker(mission,2):
                return None
            if facts.worker_busy or not facts.work or facts.work.get("status") in ("queued","running"):
                return None
            candidate = self._second_candidate(mission,facts)
            if (not candidate or any(candidate[k] != task[k] for k in ("proposal_sha256","branch","base_sha"))
                    or candidate["decision"]["task"] != task["task"]):
                db.execute("UPDATE mission_second_task SET state='discarded' WHERE mission_id=? AND state='ready'",
                           (mission["mission_id"],))
                return None
            mid = mission["mission_id"]
            db.execute("UPDATE mission_second_task SET state='reserved',reserved_at=? WHERE mission_id=? AND state='ready'",
                       (now,mid))
            db.execute("INSERT INTO mission_worker_turns VALUES (?,2,'reserved')",(mid,))
            return self._with_cognition(db,mission)

    def bind_second_task(self, mission_id: str, branch: str, work_id: int) -> bool:
        if type(work_id) is not int or work_id <= 0:
            raise ValueError("invalid work identity")
        with closing(self.journal._connect()) as db, db:
            self.journal._check_identity(db)
            return db.execute("""UPDATE mission_second_task SET state='bound',work_id=?
                WHERE mission_id=? AND branch=? AND state='reserved'
                AND NOT EXISTS(SELECT 1 FROM mission_dispatch WHERE work_id=?)""",
                (work_id,mission_id,branch,work_id)).rowcount == 1

    def finish_second_task(self, mission_id: str, *, work_status=None):
        with closing(self.journal._connect()) as db, db:
            self.journal._check_identity(db)
            db.execute("""UPDATE mission_second_task SET state=?,work_status=?
                WHERE mission_id=? AND state IN ('reserved','bound')""",
                ("returned" if work_status in ("completed","needs_review","failed","stopped","interrupted")
                 else "interrupted",work_status,mission_id))

    def recover_second_tasks(self, *, enabled: bool):
        with closing(self.journal._connect()) as db, db:
            self.journal._check_identity(db)
            db.execute("UPDATE mission_second_task SET state='interrupted' WHERE state IN ('reserved','bound')")
            if not enabled:
                db.execute("UPDATE mission_second_task SET state='discarded' WHERE state='ready'")

    def arm_continuation_preview(self, mission_id: str, *, owner_user_id: int,
                                 message_id: int, policy: MissionPolicy) -> bool:
        """Explicit read-only amendment. One preview per existing mission."""
        if (type(owner_user_id) is not int or owner_user_id not in policy.owners
                or type(message_id) is not int or message_id <= 0
                or not isinstance(mission_id,str) or not re.fullmatch(r"[0-9a-f]{32}",mission_id)):
            raise MissionRejected("invalid_continuation_source")
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            self._refresh(db,policy,int(self.clock()))
            mission = self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=? AND status='active'",
                (mission_id,)).fetchone()))
            cp = checkpoint(mission)
            if (not cp or not policy.execution_enabled or mission.get("autonomous_grant")
                    or mission["owner_user_id"] != owner_user_id
                    or not remaining(mission,replan=cp["review_action"] == "escalate")):
                return False
            for table in ("missions","mission_reviews","mission_cognition_recovery","mission_continuation_preview","mission_second_task","mission_renewals","mission_accumulated_reviews"):
                if db.execute(f"SELECT 1 FROM {table} WHERE chat_id=? AND message_id=?",
                              (policy.chat_id,message_id)).fetchone():
                    return False
            return db.execute("""INSERT OR IGNORE INTO mission_continuation_preview
                (mission_id,chat_id,message_id,owner_user_id,checkpoint_body,mode,state)
                VALUES (?,?,?,?,?,?,'ready')""",(mission_id,policy.chat_id,message_id,owner_user_id,
                json.dumps(cp,ensure_ascii=False,sort_keys=True),
                "replan" if cp["review_action"] == "escalate" else "reuse")).rowcount == 1

    def claim_continuation_preview(self, policy: MissionPolicy) -> dict | None:
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now = int(self.clock())
            self._refresh(db,policy,now)
            mission = self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE status='active'").fetchone()))
            attempt = (mission or {}).get("continuation_preview") or {}
            if not policy.execution_enabled or attempt.get("state") != "ready":
                return None
            if (checkpoint(mission) != attempt["checkpoint"]
                    or not remaining(mission,replan=attempt["mode"] == "replan")):
                db.execute("""UPDATE mission_continuation_preview SET state='discarded',ended_at=?
                    WHERE mission_id=? AND state='ready'""",(now,mission["mission_id"]))
                return None
            db.execute("""UPDATE mission_continuation_preview SET state='claimed',claimed_at=?
                WHERE mission_id=? AND state='ready'""",(now,mission["mission_id"]))
            return self._with_cognition(db,mission)

    def finish_continuation_preview(self, mission_id: str, policy: MissionPolicy, *,
                                    decision: dict | None, facts: AdmissionFacts,
                                    remote_matches: bool, permitted: bool = True,
                                    failure: str = "") -> bool:
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now = int(self.clock())
            self._refresh(db,policy,now)
            mission = self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",
                (mission_id,)).fetchone()))
            attempt = (mission or {}).get("continuation_preview") or {}
            if attempt.get("state") != "claimed":
                return False
            if not permitted or not policy.execution_enabled or checkpoint(mission) != attempt["checkpoint"]:
                state,result,decision = "discarded",dict(outcome="deny",reason="grant_or_checkpoint_changed",
                                                        execution_enabled=False),None
            elif failure or decision is None:
                state = "denied"
                result = dict(outcome="deny",reason=failure if failure in
                    (FAILURE_CODES | {"remote_head_not_confirmed","remote_check_failed","executor_busy"})
                    else "turn_failed",execution_enabled=False)
            else:
                if attempt["mode"] == "reuse" and decision != mission["review"]["decision"]:
                    decision = None
                result = evaluate_continuation(mission,attempt,decision,facts,
                                                remote_matches=remote_matches,checked_at=now)
                state = "observed" if result["outcome"] == "eligible_preview" else "denied"
            return db.execute("""UPDATE mission_continuation_preview SET state=?,ended_at=?,
                   decision_body=?,result_body=? WHERE mission_id=? AND state='claimed'""",
                   (state,now,json.dumps(decision,ensure_ascii=False) if decision else None,
                    json.dumps(result,ensure_ascii=False),mission_id)).rowcount == 1

    def recover_continuation_previews(self, *, enabled: bool, durable=False):
        with closing(self.journal._connect()) as db, db:
            self.journal._check_identity(db)
            now = int(self.clock())
            if durable:
                from mission_extended_cognition import recover
                db.execute("BEGIN IMMEDIATE")
                recover(db,"continuation",enabled=enabled,now=now)
            else:
                db.execute("""UPDATE mission_continuation_preview SET state='interrupted',ended_at=?
                              WHERE state='claimed'""",(now,))
            if not enabled:
                db.execute("""UPDATE mission_continuation_preview SET state='discarded',ended_at=?
                              WHERE state='ready'""",(now,))

    def pin_initial_base(self, mission_id: str, work_id: int, policy: MissionPolicy,
                         *, base_ref: str, base_sha: str, base_tree: str) -> bool:
        """Write-once pre-invocation checkpoint, never retroactively certify legacy work."""
        if (not isinstance(base_ref,str) or not re.fullmatch(r"refs/heads/[A-Za-z0-9_./-]{1,180}",base_ref)
                or any(not isinstance(v,str) or not re.fullmatch(r"[0-9a-f]{40}",v)
                       for v in (base_sha,base_tree))):
            raise ValueError("invalid base identity")
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now = int(self.clock())
            self._refresh(db,policy,now)
            row = db.execute("""SELECT m.grant_body,d.branch FROM missions m
                JOIN mission_dispatch d ON d.mission_id=m.mission_id
                JOIN mission_worker_turns t ON t.mission_id=m.mission_id AND t.turn_no=1
                JOIN mission_integration i ON i.mission_id=m.mission_id
                WHERE m.mission_id=? AND m.status='active' AND d.work_id=?
                AND d.state='bound' AND t.state='reserved' AND i.state='reserved'
                AND i.branch=d.branch""",(mission_id,work_id)).fetchone()
            if not policy.execution_enabled or not row:
                return False
            grant = json.loads(row[0])
            if grant.get("base_required") is not True or grant.get("integration_branch") != row[1]:
                return False
            gateway=(grant.get("agency_origin") or {}).get("gateway_contract")
            if gateway is not None and (gateway.get("base")!={"ref":base_ref,"sha":base_sha}
                    or gateway.get("base_tree")!=base_tree):
                return False
            shared_base=(grant.get("shared_origin") or {}).get("base")
            if shared_base is not None and shared_base!={"ref":base_ref,"sha":base_sha}:
                return False
            dynamic=(grant.get("shared_origin") or {}).get("dynamic") or {}
            if "base_tree" in dynamic and dynamic["base_tree"]!=base_tree:
                return False
            return db.execute("""INSERT OR IGNORE INTO mission_base VALUES (?,?,?,?,?,?)""",
                (mission_id,work_id,base_ref,base_sha,base_tree,now)).rowcount == 1

    def record_lineage(self, mission_id: str, work_id: int, policy: MissionPolicy,
                       *, branch: str, identity: dict, developer_report: dict | None = None) -> bool:
        """Accept one direct child; atomically capture a supplied validated report."""
        if not isinstance(identity,dict):
            return False
        sha,tree,parents = (identity.get(k) for k in ("sha","tree","parents"))
        if any(not isinstance(v,str) or not re.fullmatch(r"[0-9a-f]{40}",v) for v in (sha,tree)):
            return False
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now = int(self.clock())
            self._refresh(db,policy,now)
            row = db.execute("""SELECT m.grant_body,b.base_sha,b.base_tree FROM missions m
                JOIN mission_dispatch d ON d.mission_id=m.mission_id
                JOIN mission_base b ON b.mission_id=m.mission_id AND b.work_id=d.work_id
                JOIN mission_worker_turns t ON t.mission_id=m.mission_id AND t.turn_no=1
                WHERE m.mission_id=? AND m.status='active' AND d.work_id=?
                AND d.branch=? AND d.state='bound' AND t.state='report_returned'""",
                (mission_id,work_id,branch)).fetchone()
            if not policy.execution_enabled:
                return False
            if not row:
                row = db.execute("""SELECT m.grant_body,t.base_sha,l.tree_sha FROM missions m
                    JOIN mission_second_task t ON t.mission_id=m.mission_id
                    JOIN mission_integration i ON i.mission_id=m.mission_id
                    JOIN mission_lineage l ON l.mission_id=m.mission_id AND l.work_id=i.work_id
                    JOIN mission_worker_turns w ON w.mission_id=m.mission_id AND w.turn_no=2
                    WHERE m.mission_id=? AND m.status='active' AND t.work_id=? AND t.branch=?
                    AND t.state='bound' AND w.state='report_returned'
                    AND i.head_sha=t.base_sha AND l.commit_sha=t.base_sha AND i.branch=t.branch""",
                    (mission_id,work_id,branch)).fetchone()
            if not row:
                row = db.execute("""SELECT m.grant_body,t.base_sha,l.tree_sha FROM missions m
                    JOIN mission_native_tasks t ON t.mission_id=m.mission_id
                    JOIN mission_native_admissions a ON a.mission_id=t.mission_id AND a.task_no=t.task_no
                    JOIN mission_integration i ON i.mission_id=m.mission_id
                    JOIN mission_lineage l ON l.mission_id=m.mission_id AND l.work_id=i.work_id
                    JOIN mission_native_task_attempts w ON w.mission_id=t.mission_id AND w.task_no=t.task_no
                    WHERE m.mission_id=? AND m.status='active' AND t.work_id=? AND t.branch=?
                    AND t.state='bound' AND w.turn_no=t.task_no AND w.state='report_returned'
                    AND i.head_sha=t.base_sha AND l.commit_sha=t.base_sha AND i.branch=t.branch""",
                    (mission_id,work_id,branch)).fetchone()
                if row and json.loads(row[0]).get("autonomous_grant")!=AUTONOMOUS_GRANT:
                    return False
            if not row:
                return False
            grant,base,base_tree = json.loads(row[0]),row[1],row[2]
            if (grant.get("base_required") is not True or grant.get("integration_branch") != branch
                    or parents != [base] or sha == base or tree == base_tree):
                return False
            cp=None
            if developer_report is not None:
                cp=build_checkpoint(grant,read_task_ledger(db,mission_id),work_id,branch,
                                    identity,developer_report,now)
                if cp is None:
                    return False
            if db.execute("""INSERT OR IGNORE INTO mission_lineage VALUES (?,?,?,?,?,?)""",
                (mission_id,work_id,base,sha,tree,now)).rowcount != 1:
                return False
            if cp is not None:
                db.execute("INSERT INTO mission_post_commits VALUES (?,?,?,?,?)",
                    (mission_id,work_id,cp["task_no"],json.dumps(cp,ensure_ascii=False,sort_keys=True),
                     checkpoint_digest(cp)))
            return True

    def record_post_commit_failure(self, mission_id, work_id, *, stage, error_type):
        """Record one bounded diagnostic, never overwrite the checkpoint/result."""
        code=STAGES.get(stage)
        if code is None:
            return False
        reason=ERROR_TYPES.get(error_type,"unexpected_error")
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            if not db.execute("SELECT 1 FROM mission_post_commits WHERE mission_id=? AND work_id=?",
                              (mission_id,work_id)).fetchone():
                return False
            return db.execute("INSERT OR IGNORE INTO mission_post_commit_failures VALUES (?,?,?,?,?)",
                (mission_id,work_id,code,reason,int(self.clock()))).rowcount==1

    def _queue_format_recovery(self, db, mission, phase, event_id, reason):
        if (mission and mission.get("format_recovery") is True
                and reason in FORMAT_CODES and mission["used_decisions"] < mission["max_decisions"]):
            db.execute("""INSERT OR IGNORE INTO mission_cognition_recovery
                (mission_id,phase,event_id,original_reason,state) VALUES (?,?,?,?,'ready')""",
                (mission["mission_id"],phase,event_id,reason))

    def arm_review_recovery(self, mission_id: str, *, owner_user_id: int,
                            message_id: int, policy: MissionPolicy) -> bool:
        """Legacy unknown/format failure: one fresh owner-authorized evaluation only."""
        if (type(owner_user_id) is not int or owner_user_id not in policy.owners
                or type(message_id) is not int or message_id <= 0
                or not isinstance(mission_id,str) or not re.fullmatch(r"[0-9a-f]{32}",mission_id)):
            raise MissionRejected("invalid_recovery_source")
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            self._refresh(db,policy,int(self.clock()))
            mission = self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=? AND status='active'",
                (mission_id,)).fetchone()))
            review = (mission or {}).get("review") or {}
            if (not mission or mission["owner_user_id"] != owner_user_id or not policy.execution_enabled
                    or not self._reviewable(mission) or review.get("state") != "failed"
                    or review.get("reason") not in FORMAT_CODES | {"turn_failed"}
                    or review.get("event_id") != mission["work_result"]["event_id"]
                    or mission["used_decisions"] >= mission["max_decisions"]):
                return False
            for table in ("missions","mission_reviews","mission_cognition_recovery","mission_continuation_preview","mission_second_task","mission_renewals","mission_accumulated_reviews"):
                if db.execute(f"SELECT 1 FROM {table} WHERE chat_id=? AND message_id=?",
                              (policy.chat_id,message_id)).fetchone():
                    return False
            return db.execute("""INSERT OR IGNORE INTO mission_cognition_recovery
                (mission_id,phase,event_id,original_reason,state,chat_id,message_id)
                VALUES (?,'review',?,?,'ready',?,?)""",
                (mission_id,review["event_id"],review["reason"],policy.chat_id,message_id)).rowcount == 1

    def _recovery_live(self, mission, phase, event_id, policy):
        if not mission or mission["status"] != "active":
            return False
        if phase == "initial":
            return (event_id is None and mission.get("cognition",{}).get("state") == "failed"
                    and not mission.get("dispatch"))
        return (phase == "review" and policy.execution_enabled and self._reviewable(mission)
                and mission.get("review",{}).get("state") == "failed"
                and mission["review"]["event_id"] == event_id == mission["work_result"]["event_id"])

    def claim_recovery(self, policy: MissionPolicy) -> dict | None:
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now = int(self.clock())
            self._refresh(db,policy,now)
            mission = self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE status='active'").fetchone()))
            if not mission or mission["used_decisions"] >= mission["max_decisions"]:
                return None
            for item in mission.get("recoveries",[]):
                if item["state"] != "ready" or not self._recovery_live(mission,item["phase"],item["event_id"],policy):
                    continue
                db.execute("""UPDATE mission_cognition_recovery SET state='claimed',claimed_at=?
                    WHERE mission_id=? AND phase=? AND state='ready'""",(now,mission["mission_id"],item["phase"]))
                mission = self._with_cognition(db,self._row(db.execute(
                    "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",
                    (mission["mission_id"],)).fetchone()))
                mission["recovery_attempt"] = {**item,"state":"claimed"}
                return mission
            return None

    def finish_recovery(self, mission_id: str, phase: str, event_id: str | None,
                        policy: MissionPolicy, *, decision: dict | None = None,
                        reason: str = "turn_failed", permitted: bool = True) -> bool:
        if phase not in ("initial","review"):
            return False
        reason = reason if reason in FAILURE_CODES else "turn_failed"
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now = int(self.clock())
            self._refresh(db,policy,now)
            mission = self._with_cognition(db,self._row(db.execute(
                "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",
                (mission_id,)).fetchone()))
            if not permitted or not self._recovery_live(mission,phase,event_id,policy):
                state,reason = "discarded","grant_or_result_no_longer_live"
            elif decision is None:
                state = "failed"
            else:
                state,reason = "observed",None
            changed = db.execute("""UPDATE mission_cognition_recovery SET state=?,reason=?,ended_at=?
                WHERE mission_id=? AND phase=? AND event_id IS ? AND state='claimed'""",
                (state,reason,now,mission_id,phase,event_id)).rowcount
            if changed and state == "observed":
                table = "mission_cognition" if phase == "initial" else "mission_reviews"
                db.execute(f"""UPDATE {table} SET state='observed',decision_body=?,reason=NULL,ended_at=?
                    WHERE mission_id=? AND state='failed'""",
                    (json.dumps(decision,ensure_ascii=False),now,mission_id))
            return changed == 1

    def recover_recovery(self, *, enabled: bool, durable=False):
        with closing(self.journal._connect()) as db, db:
            self.journal._check_identity(db)
            now = int(self.clock())
            if durable:
                from mission_extended_cognition import recover
                db.execute("BEGIN IMMEDIATE")
                recover(db,"recovery",enabled=enabled,now=now)
            else:
                db.execute("""UPDATE mission_cognition_recovery SET state='interrupted',ended_at=?,
                    reason='restart_after_claim' WHERE state='claimed'""",(now,))
            if not enabled:
                db.execute("""UPDATE mission_cognition_recovery SET state='discarded',ended_at=?,
                    reason='cognition_disabled' WHERE state='ready'""",(now,))

    @staticmethod
    def _reviewable(mission):
        result = mission.get("work_result") or {}
        dispatch = mission.get("dispatch") or {}
        return (mission.get("execution_grant") is True
                and dispatch.get("state") == "returned"
                and result.get("work_status") in ("completed","failed","needs_review")
                and dispatch.get("work_status") == result["work_status"]
                and result.get("work_id") == dispatch.get("work_id")
                and result.get("branch") == dispatch.get("branch")
                and result.get("proposal_sha256") == dispatch.get("proposal_sha256")
                and result.get("repository") == mission["repository"]
                and result.get("mission_id") == mission["mission_id"]
                and isinstance(result.get("event_id"), str))

    def arm_existing_review(self, mission_id: str, *, owner_user_id: int,
                            message_id: int, policy: MissionPolicy) -> bool:
        """Explicit read-only amendment; never revives an expired grant."""
        if (type(owner_user_id) is not int or owner_user_id not in policy.owners
                or type(message_id) is not int or message_id <= 0
                or not isinstance(mission_id,str) or not re.fullmatch(r"[0-9a-f]{32}",mission_id)):
            raise MissionRejected("invalid_review_source")
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            self._refresh(db,policy,int(self.clock()))
            row = db.execute("""SELECT grant_body,status,ended_at,end_reason FROM missions
                                WHERE mission_id=? AND status='active'""",(mission_id,)).fetchone()
            mission = self._with_cognition(db,self._row(row))
            if (not mission or mission["owner_user_id"] != owner_user_id
                    or not policy.execution_enabled or not self._reviewable(mission)
                    or mission["used_decisions"] >= mission["max_decisions"]):
                return False
            if (db.execute("SELECT 1 FROM missions WHERE chat_id=? AND message_id=?",
                           (policy.chat_id,message_id)).fetchone()
                    or db.execute("SELECT 1 FROM mission_reviews WHERE chat_id=? AND message_id=?",
                                  (policy.chat_id,message_id)).fetchone()
                    or db.execute("SELECT 1 FROM mission_cognition_recovery WHERE chat_id=? AND message_id=?",
                                  (policy.chat_id,message_id)).fetchone()
                    or db.execute("SELECT 1 FROM mission_continuation_preview WHERE chat_id=? AND message_id=?",
                                  (policy.chat_id,message_id)).fetchone()
                    or db.execute("SELECT 1 FROM mission_second_task WHERE chat_id=? AND message_id=?",
                                  (policy.chat_id,message_id)).fetchone()
                    or db.execute("SELECT 1 FROM mission_renewals WHERE chat_id=? AND message_id=?",
                                  (policy.chat_id,message_id)).fetchone()
                    or db.execute("SELECT 1 FROM mission_accumulated_reviews WHERE chat_id=? AND message_id=?",
                                  (policy.chat_id,message_id)).fetchone()):
                return False
            return db.execute("""INSERT OR IGNORE INTO mission_reviews
                (mission_id,chat_id,owner_user_id,message_id,state) VALUES (?,?,?,?,'ready')""",
                (mission_id,policy.chat_id,owner_user_id,message_id)).rowcount == 1

    def claim_review(self, policy: MissionPolicy, *, remote_projects=None,
                     scoped_remote_goal=False) -> dict | None:
        """One decision per terminal result; claim/debit before any CWA call."""
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now = int(self.clock())
            self._refresh(db,policy,now)
            row = db.execute("""SELECT m.grant_body,m.status,m.ended_at,m.end_reason
                FROM missions m JOIN mission_reviews r ON r.mission_id=m.mission_id
                WHERE m.status='active' AND r.state='ready'""").fetchone()
            mission = self._with_cognition(db,self._row(row))
            if (not policy.execution_enabled or not mission or not self._reviewable(mission)
                    or mission["used_decisions"] >= mission["max_decisions"]):
                return None
            from mission_remote_goal import DIRECT_ASSESSMENT, candidate as goal_candidate
            # Once the unified lane is paid, never fall back to another Review,
            # including after a failed send, interruption or route change.
            if (mission.get("remote_goal") or {}).get("assessment_mode")==DIRECT_ASSESSMENT:
                return None
            if remote_projects and mission["project"] in remote_projects:
                from mission_remote_acquisition import read as read_remote
                from mission_remote_evidence import read_checkpoint
                attempt=read_remote(db,mission["mission_id"])
                if attempt and attempt["state"]=="claimed":
                    return None
                # If an exact protected checkpoint is ready, let the prior
                # acquisition lane reserve it before starting the review.
                if attempt is None and read_checkpoint(db,mission) is not None:
                    return None
                # Only the currently selected scoped Host route may prefer the
                # direct assessment. Recheck its exact evidence and live grant
                # under this same write transaction before deferring Review.
                if scoped_remote_goal is True and goal_candidate(db,mission,policy,
                        remote_projects,now,scoped_exchange=True) is not None:
                    return None
            db.execute("""UPDATE mission_reviews SET state='claimed',event_id=?,claimed_at=?
                          WHERE mission_id=? AND state='ready'""",
                       (mission["work_result"]["event_id"],now,mission["mission_id"]))
            return self._with_cognition(db,mission)

    def finish_review(self, mission_id: str, event_id: str, policy: MissionPolicy,
                      *, decision: dict | None = None, permitted: bool = True,
                      reason: str = "turn_failed") -> bool:
        reason = reason if reason in FAILURE_CODES else "turn_failed"
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now = int(self.clock())
            self._refresh(db,policy,now)
            row = db.execute("""SELECT grant_body,status,ended_at,end_reason FROM missions
                                WHERE mission_id=? AND status='active'""",(mission_id,)).fetchone()
            mission = self._with_cognition(db,self._row(row))
            if (not permitted or not policy.execution_enabled or not mission
                    or not self._reviewable(mission) or mission["work_result"]["event_id"] != event_id):
                state,body,reason = "discarded",None,"grant_or_result_no_longer_live"
            elif decision is None:
                state,body = "failed",None
            else:
                state,body,reason = "observed",json.dumps(decision,ensure_ascii=False),None
            changed = db.execute("""UPDATE mission_reviews SET state=?,decision_body=?,reason=?,ended_at=?
                  WHERE mission_id=? AND event_id=? AND state='claimed'""",
                  (state,body,reason,now,mission_id,event_id)).rowcount == 1
            if changed and state == "failed":
                self._queue_format_recovery(db,mission,"review",event_id,reason)
            return changed

    def recover_reviews(self, *, enabled: bool, durable=False):
        with closing(self.journal._connect()) as db, db:
            self.journal._check_identity(db)
            now = int(self.clock())
            if durable:
                from mission_cognitive_runtime import preserve_pending
                db.execute("BEGIN IMMEDIATE")
                preserve_pending(db,"mission.review",enabled=enabled,now=now)
            else:
                db.execute("""UPDATE mission_reviews SET state='interrupted',ended_at=?,
                           reason='restart_after_claim' WHERE state='claimed'""",(now,))
            if not enabled:
                db.execute("""UPDATE mission_reviews SET state='discarded',ended_at=?,
                           reason='cognition_disabled' WHERE state='ready'""",(now,))

    def collect_results(self, snapshot_for, *, limit: int = 100) -> int:
        """Bounded independent consumer; no work lock held inside SQLite transaction.

        Snapshot lookup happens outside the journal transaction (WorkState writes
        take the work lock before opening the journal). Cursor CAS makes a retry
        safe and avoids lock inversion. Old incomplete events stay audit-only.
        """
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("Invalid result batch size")
        with closing(self.journal._connect()) as db:
            self.journal._check_identity(db)
            cursor = db.execute("SELECT last_seq FROM mission_result_cursor WHERE slot=1").fetchone()[0]
        events = self.journal.read(after=cursor, limit=limit)
        if not events:
            return 0
        snapshots = {}
        for event in events:
            p = event["payload"]
            if (p.get("mission_id") and p["status"] not in ("queued","running")
                    and "mission_evidence" not in p):
                snapshots[event["event_id"]] = snapshot_for(event["work_id"])
        count = 0
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            if db.execute("SELECT last_seq FROM mission_result_cursor WHERE slot=1").fetchone()[0] != cursor:
                return 0
            for event in events:
                self.journal.validate(event)
                mid = event["payload"].get("mission_id")
                if not isinstance(mid, str):
                    continue
                row = db.execute("""SELECT m.grant_body,d.branch,d.proposal_sha256,d.work_id
                    FROM missions m JOIN mission_dispatch d ON d.mission_id=m.mission_id
                    WHERE m.mission_id=?""", (mid,)).fetchone()
                if row is None:
                    continue
                body, branch, digest, work_id = row
                second = db.execute("""SELECT branch,proposal_sha256,work_id,base_sha FROM mission_second_task
                    WHERE mission_id=? AND work_id=?""",(mid,event["work_id"])).fetchone()
                native = db.execute("""SELECT branch,proposal_sha256,work_id,base_sha,task_no
                    FROM mission_native_tasks WHERE mission_id=? AND work_id=?""",(mid,event["work_id"])).fetchone()
                if second:
                    branch,digest,work_id,second_base = second
                elif native:
                    branch,digest,work_id,second_base,native_no = native
                grant = json.loads(body)
                if native and grant.get("autonomous_grant")!=AUTONOMOUS_GRANT:
                    continue
                dispatch = dict(branch=branch,proposal_sha256=digest,work_id=work_id)
                result = bind_result(event, grant, dispatch, snapshots.get(event["event_id"]))
                if result is None:
                    continue
                lineage_ok = False
                if grant.get("base_required") is True:
                    proof = db.execute("""SELECT parent_sha,commit_sha,tree_sha,verified_at
                         FROM mission_lineage WHERE mission_id=? AND work_id=?""",(mid,work_id)).fetchone()
                    lineage_ok = bool(proof and result.get("remote_verified") is True
                                      and proof[1] == result.get("commit_sha"))
                    result["lineage_status"] = "verified" if lineage_ok else "unverified"
                    if lineage_ok:
                        result["lineage"] = dict(parent_sha=proof[0],commit_sha=proof[1],
                                                 tree_sha=proof[2],verified_at=proof[3])
                if second or native:
                    table="mission_native_tasks" if native else "mission_second_task"
                    inserted = db.execute(f"""UPDATE {table} SET event_id=?,result_body=?
                        WHERE mission_id=? AND work_id=? AND event_id IS NULL""",
                        (event["event_id"],json.dumps(result,ensure_ascii=False,sort_keys=True),mid,work_id)).rowcount
                    count += inserted
                    if inserted:
                        if lineage_ok and result["work_status"] in ("completed","needs_review"):
                            state = "observed_head" if result["work_status"] == "completed" else "needs_review"
                            db.execute("""UPDATE mission_integration SET head_sha=?,event_id=?,work_id=?,state=?,observed_at=?
                                WHERE mission_id=? AND branch=? AND head_sha=?""",
                                (result["commit_sha"],event["event_id"],work_id,state,result["observed_at"],mid,branch,second_base))
                        else:
                            # Retain historical last verified SHA; never assert current remote head.
                            db.execute("""UPDATE mission_integration SET state='unverified'
                                WHERE mission_id=? AND branch=? AND head_sha=?""",(mid,branch,second_base))
                    continue
                inserted = db.execute("""INSERT OR IGNORE INTO mission_results VALUES (?,?,?)""",
                    (mid,event["event_id"],json.dumps(result,ensure_ascii=False,sort_keys=True))).rowcount
                count += inserted
                if inserted and grant.get("integration_branch") == branch:
                    # A recorded checkpoint is historical evidence, never a current remote head
                    # or a grant to issue another write. Failed verification cannot advance it.
                    sha = result.get("commit_sha")
                    verified = (result.get("remote_verified") is True
                                and isinstance(sha,str) and re.fullmatch(r"[0-9a-f]{40}",sha))
                    status = result["work_status"]
                    if grant.get("base_required") is True and not lineage_ok:
                        verified = False
                    if verified and status == "completed":
                        state = "observed_head"
                    elif verified:
                        state = "needs_review"
                    else:
                        state = "unverified"
                    db.execute("""UPDATE mission_integration SET head_sha=?,event_id=?,work_id=?,
                          state=?,observed_at=? WHERE mission_id=? AND repository=? AND branch=?
                          AND state='reserved'""",
                          (sha if verified else None,event["event_id"],work_id,state,
                           result["observed_at"],mid,grant["repository"],branch))
            db.execute("UPDATE mission_result_cursor SET last_seq=? WHERE slot=1",
                       (events[-1]["seq"],))
        return count

    def begin_worker_turn(self, mission_id: str, work_id: int, policy: MissionPolicy) -> bool:
        """Spend the existing first reservation once; not proof of remote submission."""
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            self._refresh(db, policy, int(self.clock()))
            live = db.execute("""SELECT m.grant_body FROM missions m JOIN mission_dispatch d
                ON m.mission_id=d.mission_id WHERE m.mission_id=? AND m.status='active'
                AND d.work_id=? AND d.state='bound'""", (mission_id,work_id)).fetchone()
            if not policy.execution_enabled:
                return False
            if not live:
                second = db.execute("""SELECT m.grant_body FROM missions m JOIN mission_second_task t ON t.mission_id=m.mission_id
                    JOIN mission_integration i ON i.mission_id=m.mission_id
                    WHERE m.mission_id=? AND m.status='active' AND t.work_id=? AND t.state='bound'
                    AND i.head_sha=t.base_sha AND i.branch=t.branch""",(mission_id,work_id)).fetchone()
                if not second:
                    native=db.execute("""SELECT m.grant_body,t.task_no FROM missions m
                        JOIN mission_native_tasks t ON t.mission_id=m.mission_id
                        JOIN mission_native_admissions a ON a.mission_id=t.mission_id AND a.task_no=t.task_no
                        JOIN mission_integration i ON i.mission_id=m.mission_id
                        WHERE m.mission_id=? AND m.status='active' AND t.work_id=? AND t.state='bound'
                        AND i.head_sha=t.base_sha AND i.branch=t.branch""",(mission_id,work_id)).fetchone()
                    if (not native or not permits_worker(json.loads(native[0]),native[1])
                            or json.loads(native[0]).get("autonomous_grant")!=AUTONOMOUS_GRANT):
                        return False
                    return db.execute("""UPDATE mission_native_task_attempts SET state='invocation_started'
                        WHERE mission_id=? AND task_no=? AND turn_no=? AND state='reserved'""",
                        (mission_id,native[1],native[1])).rowcount==1
                if not permits_worker(json.loads(second[0]),2):
                    return False
                return db.execute("""UPDATE mission_worker_turns SET state='invocation_started'
                    WHERE mission_id=? AND turn_no=2 AND state='reserved'""",(mission_id,)).rowcount == 1
            grant=json.loads(live[0])
            if "gateway_contract" in (grant.get("agency_origin") or {}):
                return False  # protected Gateway must consume this turn, never legacy
            if not permits_worker(grant,1):
                return False
            if grant.get("base_required") is True and not db.execute(
                    "SELECT 1 FROM mission_base WHERE mission_id=? AND work_id=?",
                    (mission_id,work_id)).fetchone():
                return False
            return db.execute("""UPDATE mission_worker_turns SET state='invocation_started'
                WHERE mission_id=? AND turn_no=1 AND state='reserved'""", (mission_id,)).rowcount == 1

    def record_worker_return(self, mission_id: str, *, second: bool = False, task_no: int | None = None):
        with closing(self.journal._connect()) as db, db:
            self.journal._check_identity(db)
            if task_no is not None:
                db.execute("""UPDATE mission_native_task_attempts SET state='report_returned'
                    WHERE mission_id=? AND task_no=? AND turn_no=? AND state='invocation_started'""",
                    (mission_id,task_no,task_no))
                return
            db.execute("""UPDATE mission_worker_turns SET state='report_returned'
                WHERE mission_id=? AND turn_no=? AND state='invocation_started'""", (mission_id,2 if second else 1))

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
            if mission is None or not permits_worker(mission,1):
                return None
            admission = evaluate_admission(mission, mission["cognition"]["decision"], facts)
            if admission is None or admission["outcome"] != "eligible_preview":
                return None
            branch = mission.get("integration_branch")
            if branch is not None:
                if db.execute("""UPDATE mission_integration SET state='reserved'
                    WHERE mission_id=? AND repository=? AND branch=? AND state='planned'""",
                    (mission["mission_id"],mission["repository"],branch)).rowcount != 1:
                    return None
            else:
                branch = "agentrelay/" + self.journal.agent_id + "/" + uuid.uuid4().hex
            db.execute("""INSERT INTO mission_dispatch(mission_id,branch,proposal_sha256,state)
                          VALUES (?, ?, ?, 'reserved')""",
                       (mission["mission_id"], branch, admission["proposal_sha256"]))
            db.execute("INSERT INTO mission_worker_turns VALUES (?,1,'reserved')", (mission["mission_id"],))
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

    def recover_cognition(self, *, enabled: bool, durable=False):
        """Only call at exclusive Host startup. Never replay a reserved turn."""
        with closing(self.journal._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            now = int(self.clock())
            if durable:
                from mission_cognitive_runtime import preserve_pending
                preserve_pending(db,"mission.observe",enabled=enabled,now=now)
            else:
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
        reason = reason if reason in FAILURE_CODES else "turn_failed"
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
            changed = db.execute("""UPDATE mission_cognition SET state=?, ended_at=?, decision_body=?, reason=?
                                 WHERE mission_id=? AND state='claimed'""",
                              (state, now, body, reason, mission_id)).rowcount == 1
            if changed and state == "failed":
                mission = self._with_cognition(db,self._row(db.execute(
                    "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",
                    (mission_id,)).fetchone()))
                self._queue_format_recovery(db,mission,"initial",None,reason)
            return changed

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
                                 end_reason='owner_revoked' WHERE mission_id=? AND status IN ('active','expired')""",
                              (now, mission_id)).rowcount == 1
