"""Factory activity checkpoint contract. Local facts, never execution authority."""
from copy import deepcopy
from hashlib import sha256
import re

from cognitive_response_contract import identity,digest


def check(ok):
    if not ok:
        raise ValueError("invalid_factory_activity")


def lane_valid(lane):
    return type(lane) is str and (lane in ("coordinator","developer")
        or re.fullmatch(r"developer-0[1-8]",lane) is not None)


def text_digest(text):
    check(type(text) is str)
    return sha256(text.encode("utf-8")).hexdigest()


def validate(activity,record):
    """Reject corrupted scope or turn history; never infer a grant from it."""
    check(type(activity) is dict and set(activity)=={
        "schema","objective","source","binding","sequence","lanes"}
        and activity["schema"] in ("agentrelay.factory-activity.v1",
            "agentrelay.factory-contribution-activity.v1"))
    objective,source,binding=activity["objective"],activity["source"],activity["binding"]
    check(type(objective) is str and 0<len(objective.strip())<=12000 and len(objective)<=12000
        and type(source) is dict)
    if activity["schema"]=="agentrelay.factory-activity.v1":
        check(set(source)=={
            "bot_id","chat_id","update_id","message_id","user_id","generation","request_sha256"}
            and all(type(source[k]) is int for k in
                ("bot_id","chat_id","update_id","message_id","user_id","generation"))
            and source["chat_id"]<0 and source["message_id"]>0
            and source["user_id"]>0 and source["update_id"]>=0)
    else:
        check(set(source)=={"bot_id","generation","request_sha256","grant_sha256","context_sha256"}
            and type(source["bot_id"]) is int and type(source["generation"]) is int
            and digest(source["grant_sha256"]) and digest(source["context_sha256"])
            and record.get("factory_contribution")==source["context_sha256"])
    check(source["bot_id"]>0 and source["generation"]>=0
        and text_digest(objective)==source["request_sha256"])
    check(type(binding) is dict and set(binding)=={
        "id","project","repository","branch","proposal_id","delegation"}
        and all(binding[k]==record.get(k) for k in binding)
        and type(binding["id"]) is int and binding["id"]>0
        and all(type(binding[k]) is str and bool(binding[k]) for k in
            ("project","repository","branch","proposal_id"))
        and digest(binding["proposal_id"]) and binding["delegation"]=="coordinated"
        and binding["branch"].startswith("agentrelay/bot-"+str(source["bot_id"])+"/")
        and record.get("mission_id") is None and record.get("task")==objective[:500])
    seq,lanes=activity["sequence"],activity["lanes"]
    check(type(seq) is int and seq>=0 and type(lanes) is dict
        and len(lanes)<=10 and all(lane_valid(lane) for lane in lanes))
    seen=set()
    for row in lanes.values():
        check(type(row) is dict and set(row)=={"sequence","phase","prompt_sha256",
            "conversation_id","dispatch","response"} and type(row["sequence"]) is int
            and 0<row["sequence"]<=seq and row["sequence"] not in seen
            and row["phase"] in ("reserved","acknowledged","returned","unknown")
            and digest(row["prompt_sha256"])
            and (row["conversation_id"] is None or identity(row["conversation_id"])))
        seen.add(row["sequence"])
        edge,response=row["dispatch"],row["response"]
        if edge is not None:
            check(type(edge) is dict and set(edge)=={
                "conversation_id","parent_message_id","user_message_id","temporary"}
                and edge["conversation_id"]==row["conversation_id"] and edge["temporary"] is False
                and identity(edge["parent_message_id"]) and identity(edge["user_message_id"])
                and len({edge["conversation_id"],edge["parent_message_id"],edge["user_message_id"]})==3)
        if response is not None:
            check(edge is not None and type(response) is dict and set(response)=={
                "conversation_id","message_id","text_sha256"}
                and identity(response["conversation_id"]) and identity(response["message_id"])
                and (row["conversation_id"] is None or response["conversation_id"]==row["conversation_id"])
                and response["message_id"] not in (response["conversation_id"],
                    edge["parent_message_id"],edge["user_message_id"])
                and digest(response["text_sha256"]))
        check((row["phase"]=="reserved" and edge is None and response is None)
            or (row["phase"]=="acknowledged" and edge is not None and response is None)
            or (row["phase"]=="returned" and response is not None)
            or (row["phase"]=="unknown" and response is None))
    check((seq==0 and not lanes) or (bool(seen) and max(seen)==seq))


def new_activity(record,objective,source,*,autonomous=False):
    item=dict(schema=("agentrelay.factory-contribution-activity.v1" if autonomous
        else "agentrelay.factory-activity.v1"),objective=objective,
        source=deepcopy(source),binding={k:record.get(k) for k in
            ("id","project","repository","branch","proposal_id","delegation")},
        sequence=0,lanes={})
    validate(item,record)
    return item


def reserve(activity,record,lane,prompt_sha256,conversation_id):
    check(lane_valid(lane))
    old=activity["lanes"].get(lane)
    check(old is None or old["phase"]=="returned")
    item=deepcopy(activity)
    sequence=item["sequence"]+1
    item["sequence"]=sequence
    item["lanes"][lane]=dict(sequence=sequence,phase="reserved",prompt_sha256=prompt_sha256,
        conversation_id=conversation_id,dispatch=None,response=None)
    validate(item,record)
    return item,sequence


def transition(activity,record,lane,sequence,phase,evidence=None):
    check(lane_valid(lane) and type(sequence) is int)
    item=deepcopy(activity)
    row=item["lanes"].get(lane)
    check(row is not None and row["sequence"]==sequence)
    before=row["phase"]
    check((before,phase) in {("reserved","acknowledged"),("acknowledged","returned"),
                            ("reserved","unknown"),("acknowledged","unknown")})
    row["phase"]=phase
    if phase=="acknowledged":
        row["dispatch"]=deepcopy(evidence)
    elif phase=="returned":
        row["response"]=deepcopy(evidence)
    else:
        check(evidence is None)
    validate(item,record)
    return item


def interrupted(activity,record):
    item=deepcopy(activity)
    for row in item["lanes"].values():
        if row["phase"] in ("reserved","acknowledged"):
            row["phase"]="unknown"
    validate(item,record)
    return item


def validate_recovery(item,record):
    check(type(item) is dict and set(item)=={
        "schema","sequence","generation","phase","assessment"}
        and item["schema"]=="agentrelay.factory-recovery.v1"
        and "factory_activity" in record
        and record["factory_activity"]["schema"]=="agentrelay.factory-activity.v1"
        and (record["status"]=="interrupted"
            or ("factory_continuation" in record and record["status"] in
                ("running","stopped","needs_review")))
        and type(item["sequence"]) is int
        and item["sequence"]==record["factory_activity"]["sequence"]
        and type(item["generation"]) is int
        and item["generation"]==record["factory_activity"]["source"]["generation"]
        and item["phase"] in ("reserved","returned","unknown"))
    report=item["assessment"]
    check((item["phase"]=="returned" and type(report) is str
           and bool(report.strip()) and len(report.encode("utf-8"))<=24000)
          or (item["phase"]!="returned" and report is None))


def new_recovery(record):
    activity=record["factory_activity"]
    item=dict(schema="agentrelay.factory-recovery.v1",sequence=activity["sequence"],
        generation=activity["source"]["generation"],phase="reserved",assessment=None)
    validate_recovery(item,record)
    return item


# Child assignments are local observations, not branch creation authority.
def validate_children(children,record):
    check(type(children) is dict and "factory_activity" in record)
    prefix=record["branch"]+"-p-"
    active=set()
    for branch,row in children.items():
        check(type(branch) is str and branch.startswith(prefix)
            and re.fullmatch(r"[0-9a-f]{12}",branch[len(prefix):]) is not None
            and len(branch)<=180 and type(row) is dict and set(row)=={
                "lane","task","base_sha","phase","outcome"}
            and type(row["lane"]) is str and re.fullmatch(r"developer-0[1-8]",row["lane"]) is not None
            and type(row["task"]) is str and 1<=len(row["task"].strip())<=4000
            and len(row["task"])<=4000
            and type(row["base_sha"]) is str and re.fullmatch(r"[0-9a-f]{40}",row["base_sha"]) is not None
            and row["phase"] in ("assigned","settled","unknown"))
        outcome=row["outcome"]
        if row["phase"]=="assigned":
            check(row["lane"] not in active)
            active.add(row["lane"])
        if outcome is None:
            check(row["phase"] in ("assigned","unknown"))
        else:
            check(type(outcome) is dict and set(outcome)=={
                "status","commit_sha","remote_verified","ci_status"}
                and row["phase"]=="settled"
                and outcome["status"] in ("blocked","unknown","needs_review","verified")
                and type(outcome["remote_verified"]) is bool
                and type(outcome["commit_sha"]) is str
                and (bool(re.fullmatch(r"[0-9a-f]{40}",outcome["commit_sha"]))
                     if outcome["remote_verified"] else outcome["commit_sha"]=="")
                and type(outcome["ci_status"]) is str and len(outcome["ci_status"])<=32
                and (outcome["status"]!="verified" or
                     (outcome["remote_verified"] and outcome["ci_status"]=="passed")))


def assign_child(children,record,plan):
    check(type(plan) is dict and set(plan)=={"lane","task","branch","base_sha"}
          and type(plan["branch"]) is str and plan["branch"] not in children)
    item=deepcopy(children)
    item[plan["branch"]]=dict(lane=plan["lane"],task=plan["task"],
        base_sha=plan["base_sha"],phase="assigned",outcome=None)
    validate_children(item,record)
    return item


def settle_child(children,record,result):
    check(type(result) is dict and type(result.get("branch")) is str)
    item=deepcopy(children)
    row=item.get(result["branch"])
    check(row is not None and row["phase"]=="assigned"
          and all(row[k]==result.get(k) for k in ("lane","task","base_sha")))
    verified=result.get("remote_verified") is True
    ci=result.get("ci")
    status=ci.get("status","") if isinstance(ci,dict) else ""
    row.update(phase="settled",outcome=dict(status=result.get("status"),
        commit_sha=result.get("commit_sha") if verified else "",
        remote_verified=verified,ci_status=status))
    validate_children(item,record)
    return item


def interrupt_children(children,record):
    item=deepcopy(children)
    for row in item.values():
        if row["phase"]=="assigned":
            row["phase"]="unknown"
    validate_children(item,record)
    return item


def continuation_base(record,*,continuous=False):
    """Known main head, no uncertain child work; never replay a reserved step."""
    activity=record.get("factory_activity")
    recovery=record.get("factory_recovery")
    result=record.get("result")
    current=record.get("factory_continuation")
    ready=(continuous and current is not None and current["phase"]=="ready"
           and record.get("status") in ("running","interrupted"))
    if ("factory_contribution" in record
            or not (record.get("status")=="interrupted" or ready) or not activity or not recovery
            or recovery["phase"]!="returned" or (current is not None and not ready)
            or record.get("pending_amendments") or record.get("factory_children")
            or not result or result.get("parallel_results")
            or result.get("remote_verified") is not True
            or result.get("developer_status")!="ready"
            or result.get("repository")!=record["repository"]
            or result.get("branch")!=record["branch"]
            or not re.fullmatch(r"[0-9a-f]{40}",result.get("commit_sha",""))):
        return None
    lanes=activity["lanes"]
    if not {"coordinator","developer"}<=set(lanes) or set(lanes)-{"coordinator","developer"}:
        return None
    if any(row["phase"]!="returned" for row in lanes.values()):
        return None
    if ready and (current["new_sha"]!=result["commit_sha"] or not passed_ci(result)):
        return None
    return result["commit_sha"]


def passed_ci(result):
    from github_ci import ci_record
    evidence=ci_record(result.get("ci"),result.get("commit_sha"))
    return evidence is not None and evidence["status"]=="passed"


def validate_continuation(item,record):
    check(type(item) is dict and set(item)=={"schema","sequence","generation","base_sha",
        "phase","instruction","new_sha","note"}
        and item["schema"]=="agentrelay.factory-continuation.v1"
        and record["status"] in ("running","interrupted","stopped","needs_review")
        and "factory_recovery" in record and record["factory_recovery"]["phase"]=="returned"
        and item["sequence"]==record["factory_activity"]["sequence"]
        and item["generation"]==record["factory_activity"]["source"]["generation"]
        and type(item["base_sha"]) is str and re.fullmatch(r"[0-9a-f]{40}",item["base_sha"])
        and item["phase"] in ("reserved","dispatched","settled","unknown","ready")
        and type(item["instruction"]) is str and len(item["instruction"])<=4000
        and type(item["note"]) is str and len(item["note"])<=1000
        and type(item["new_sha"]) is str
        and (not item["new_sha"] or re.fullmatch(r"[0-9a-f]{40}",item["new_sha"]))
        and (not item["new_sha"] or (item["phase"] in ("settled","ready") and bool(item["instruction"])
             and item["new_sha"]!=item["base_sha"]))
        and (item["phase"]!="dispatched" or bool(item["instruction"]))
        and (item["phase"]!="reserved" or not item["instruction"]))
    if item["phase"]=="ready":
        result=record.get("result",{})
        check(record["status"] in ("running","interrupted","stopped")
              and bool(item["new_sha"]) and result.get("commit_sha")==item["new_sha"]
              and result.get("remote_verified") is True and passed_ci(result))


def new_continuation(record,base,generation,*,continuous=False):
    check(continuation_base(record,continuous=continuous)==base and base is not None
          and generation==record["factory_activity"]["source"]["generation"])
    return dict(schema="agentrelay.factory-continuation.v1",
        sequence=record["factory_activity"]["sequence"],generation=generation,
        base_sha=base,phase="reserved",instruction="",new_sha="",note="")


def validate_successor_history(record):
    """Validate a contiguous chain of previous independently checked successors."""
    history=record.get("factory_successors",[])
    current=record.get("factory_continuation")
    check(type(history) is list and (not history or current is not None))
    seen=set()
    previous=None
    for row in history:
        check(type(row) is dict and set(row)=={"base_sha","new_sha","instruction","ci"}
              and type(row["base_sha"]) is str and re.fullmatch(r"[0-9a-f]{40}",row["base_sha"])
              and type(row["new_sha"]) is str and re.fullmatch(r"[0-9a-f]{40}",row["new_sha"])
              and row["base_sha"]!=row["new_sha"] and row["new_sha"] not in seen
              and (previous is None or row["base_sha"]==previous)
              and type(row["instruction"]) is str and 1<=len(row["instruction"].strip())<=4000
              and passed_ci(dict(commit_sha=row["new_sha"],ci=row["ci"])))
        seen.update((row["base_sha"],row["new_sha"]))
        previous=row["new_sha"]
    if previous is not None:
        check(current["base_sha"]==previous
              and (not current["new_sha"] or current["new_sha"] not in seen))
