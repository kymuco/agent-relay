"""Explicit human Native work alongside the protected Gateway.

Host routing/ownership only, NOT connector sandboxing. Native accounts can
exercise their configured connector privileges outside Host enforcement.
Never route a protected repository, autonomous mission or peer instruction
through these persistent work chats. No new chats, retries or fallback.
"""
from dataclasses import dataclass
from types import MappingProxyType
from contextlib import closing
import sqlite3

from action_policy import Source, Decision, explicit_write, request_digest
from capability_gateway import REPOSITORY, BRANCH
from collaboration_protocol import matches, DIGEST_RE
from cognitive_response_contract import identity, require
from gateway_personality import BLOCKED_FIELDS
from gateway_route_fence import route_required
from github_work import BackgroundDeveloper, ChatRegistry
from chatgpt_web_adapter import BrowserlessHTTPClient


@dataclass(frozen=True)
class NativeWork:
    source: Source
    decision: Decision
    request: str
    factory: bool = False


class TrustedNativeWorkers:
    def __init__(self, coordinator, developer, registry, projects, owners, *, factory_enabled=False):
        require(type(coordinator) is BrowserlessHTTPClient
                and type(developer) is BrowserlessHTTPClient and coordinator is not developer
                and type(registry) is ChatRegistry, "trusted_native_clients")
        require(type(owners) is frozenset and bool(owners)
                and all(type(x) is int and x > 0 for x in owners), "trusted_native_owners")
        require(bool(projects) and all(type(k) is str and matches(v, REPOSITORY)
                for k,v in projects.items()), "trusted_native_projects")
        self.coordinator, self.developer, self.registry = coordinator, developer, registry
        self.projects, self.owners = MappingProxyType(dict(projects)), owners
        self.factory_enabled = factory_enabled is True
        self.ids = MappingProxyType({lane: registry.get(lane) for lane in ("coordinator","developer")})
        require(all(identity(cid) for cid in self.ids.values())
                and len({registry.main_id, *self.ids.values()}) == 3,
                "trusted_native_existing_chats_required")

    def allowed(self, host, project, repository):
        return (self.projects.get(project) == repository
                and host.work_repos.get(project) == repository
                and project in host.work_projects
                and project in host.config.action_auto_projects
                and not route_required(host, project, repository))

    def authorize(self, host, observation, decision, source, message, *, factory=False):
        """Admit a current direct owner request; natural factory is explicit opt-in."""
        if (type(source) is not Source or type(decision) is not Decision
                or type(message) is not dict or BLOCKED_FIELDS.intersection(message)
                or decision.decision != "allow" or not matches(decision.proposal_id, DIGEST_RE)
                or decision.executor != "github" or observation.action != "start_work"
                or source.user_id not in self.owners
                or source.user_id not in host.config.allowed_user_ids
                or source.user_id not in host.config.work_allowed_user_ids
                or source.user_id not in host.config.mission_allowed_user_ids):
            return None
        sender, chat = message.get("from") or {}, message.get("chat") or {}
        request = message.get("text")
        if (sender.get("is_bot") is not False or type(sender.get("id")) is not int
                or sender["id"] != source.user_id or source.bot_id != host.bot_id
                or chat.get("id") != source.chat_id or source.chat_id != host.config.chat_id
                or chat.get("type") not in ("group","supergroup")
                or message.get("message_id") != source.message_id
                or type(request) is not str or request_digest(request) != source.request_sha256
                or not host._run_permitted(source.generation)):
            return None
        if not self.allowed(host,decision.project,decision.repository):
            return None
        if factory:
            from capability_registry import BY_ACTION
            if (not self.factory_enabled or request.lstrip().startswith("/")
                    or decision.delegation!="coordinated"
                    or observation.arguments != dict(project=decision.project,
                        delegation="coordinated",task=request)
                    or not BY_ACTION["start_work"].valid_arguments(observation.arguments)):
                return None
        else:
            explicit = explicit_write(request,host.bot_username)
            if (explicit is None or explicit.action != "start_work"
                    or explicit.arguments != observation.arguments
                    or explicit.arguments["project"] != decision.project
                    or explicit.arguments["delegation"] != decision.delegation):
                return None
        return NativeWork(source,decision,request,factory=factory)

    def background(self, host, admission, *, work_id, project, repo, task,
                   generation, branch, delegation, human_request, permitted):
        """Create one invocation-local adapter after the existing durable claim."""
        require(type(admission) is NativeWork and type(work_id) is int and work_id > 0,
                "trusted_native_binding")
        src, decision = admission.source, admission.decision
        command = explicit_write(human_request,host.bot_username)
        scope_ok = (self.factory_enabled and delegation=="coordinated"
                    and task==human_request and not human_request.lstrip().startswith("/")
                    if admission.factory else
                    command is not None and command.action=="start_work"
                    and command.arguments==dict(project=project,delegation=delegation,task=task))
        require(human_request == admission.request and request_digest(human_request) == src.request_sha256
                and generation == src.generation and project == decision.project
                and repo == decision.repository and delegation == decision.delegation
                and scope_ok
                and matches(branch, BRANCH) and branch.startswith("agentrelay/bot-"+str(host.bot_id)+"/"),
                "trusted_native_binding")
        # Verify the existing one-shot dispatch record, without creating another grant.
        with closing(sqlite3.connect(host.action_claims.path,timeout=2)) as db:
            row=db.execute("""SELECT update_id,proposal_id,generation FROM action_claims
                WHERE bot_id=? AND chat_id=? AND message_id=?""",
                (src.bot_id,src.chat_id,src.message_id)).fetchone()
        require(row == (src.update_id,decision.proposal_id,generation), "trusted_native_claim")

        def live():
            item=host.work.native_binding(work_id)
            return (permitted() and host._run_permitted(generation)
                    and host.work.active(work_id) and self.allowed(host,project,repo)
                    and src.user_id in self.owners
                    and src.user_id in host.config.allowed_user_ids
                    and src.user_id in host.config.work_allowed_user_ids
                    and src.user_id in host.config.mission_allowed_user_ids
                    and item is not None and item.get("mission_id") is None
                    and item.get("proposal_id")==decision.proposal_id
                    and getattr(getattr(host,"_gateway_runtime",None),"native_workers",None) is self
                    and (item.get("project"),item.get("repository"),item.get("branch"),
                         item.get("delegation"),item.get("task")) ==
                        (project,repo,branch,delegation,task[:500]))

        require(live(), "trusted_native_stale")

        def send(prompt, *, purpose, client, **params):
            lane=purpose.removeprefix(f"work#{work_id}.")
            expected={"coordinator":self.coordinator,"developer":self.developer}
            require(lane in expected and purpose==f"work#{work_id}.{lane}"
                    and client is expected[lane]
                    and self.registry.get(lane)==self.ids[lane]
                    and params==dict(model="gpt-6-2-thinking",reasoning_effort="high",
                                     conversation=self.ids[lane])
                    and live(), "trusted_native_route")
            cid=self.ids[lane]
            edge=None
            def ack(value):
                nonlocal edge
                require(edge is None and live() and type(value) is dict
                        and set(value)=={"conversation_id","parent_message_id","user_message_id","temporary"}
                        and value["conversation_id"]==cid and value["temporary"] is False
                        and all(identity(value[k]) for k in ("parent_message_id","user_message_id"))
                        and len({cid,value["parent_message_id"],value["user_message_id"]})==3,
                        "trusted_native_ack")
                edge=dict(value)
                return None
            try:
                result=client.send(prompt,**params,temporary=False,verify_final_text=True,
                                   on_dispatch_identity=ack)
                c,r=result.conversation,result.request
                require(edge is not None and r.parent_message_id==edge["parent_message_id"]
                        and result.submitted_user_message_id==edge["user_message_id"]
                        and c.conversation_id==r.conversation_id==cid
                        and identity(c.message_id)
                        and c.message_id not in (cid,edge["parent_message_id"],edge["user_message_id"])
                        and r.temporary is False and r.is_continuation is True
                        and r.requested_model==r.sent_model==r.observed_model=="gpt-6-2-thinking"
                        and r.requested_reasoning_effort=="high"
                        and r.sent_reasoning_effort==r.observed_reasoning_effort=="extended"
                        and r.has_media is False and not r.handoff_recovery_mode
                        and c.finish_reason=="stop" and live(), "trusted_native_response")
                return result
            except Exception:
                raise ValueError("trusted_native_response_unavailable") from None

        return BackgroundDeveloper(self.coordinator,self.developer,self.registry,send,
            agent_name=host.agent_name,github_login=host.config.work_github_login,
            model="gpt-6-2-thinking")
