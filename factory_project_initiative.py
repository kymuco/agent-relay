"""Bounded project initiative proposals, not execution authority."""
from factory_project_ownership import clean_text, digest

INTERVAL = 86400
AGENDA_MAX_AGE = 1800


def eligible(record,now):
    if record is None:
        return True
    return (record["phase"] in ("planning_reserved_unknown","skipped","drafted","observed_closed")
            and now-record["reserved_at"]>=INTERVAL)


def public_text(value,limit):
    # Structural guard only: cannot prove that arbitrary prose is non-sensitive.
    return (clean_text(value,limit) and not any(x in value.casefold()
        for x in ("http://","https://","<!--","@","<script","[agentrelay","/execute")))


def proposal(value,agenda):
    if type(value) is not dict:
        return None
    if set(value)=={"decision"} and value["decision"]=="skip":
        return dict(decision="skip")
    if (set(value)!={"decision","priority_index","title","objective","criteria"}
            or value["decision"]!="propose" or type(value["priority_index"]) is not int
            or not 0<=value["priority_index"]<len(agenda["priorities"])
            or not public_text(value["title"],120)
            or not public_text(value["objective"],500)
            or type(value["criteria"]) is not list or not 1<=len(value["criteria"])<=3
            or not all(public_text(x,240) for x in value["criteria"])
            or len(set(value["criteria"]))!=len(value["criteria"])):
        return None
    return dict(value)


def issue_body(repository,head,value):
    return ("Proposed joint investigation: "+value["objective"]+
        "\n\nSuggested evidence of completion:\n"+
        "\n".join("- "+x for x in value["criteria"])+
        "\n\nhttps://github.com/"+repository.casefold()+"/commit/"+head+
        "\n\nWould a complementary contribution be useful? Let's agree on scope and responsibilities before starting.")


def same_snapshot(left,right):
    return ({k:v for k,v in left.items() if k!="scan_at"}==
            {k:v for k,v in right.items() if k!="scan_at"})
