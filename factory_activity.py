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
        and activity["schema"]=="agentrelay.factory-activity.v1")
    objective,source,binding=activity["objective"],activity["source"],activity["binding"]
    check(type(objective) is str and 0<len(objective.strip())<=12000 and len(objective)<=12000
        and type(source) is dict and set(source)=={
            "bot_id","chat_id","update_id","message_id","user_id","generation","request_sha256"}
        and all(type(source[k]) is int for k in
            ("bot_id","chat_id","update_id","message_id","user_id","generation"))
        and source["bot_id"]>0 and source["chat_id"]<0 and source["message_id"]>0
        and source["user_id"]>0 and source["update_id"]>=0 and source["generation"]>=0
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


def new_activity(record,objective,source):
    item=dict(schema="agentrelay.factory-activity.v1",objective=objective,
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
        and "factory_activity" in record and record["status"]=="interrupted"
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
