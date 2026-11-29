"""One bounded format retry per autonomous accumulated checkpoint."""
from __future__ import annotations
import json
import uuid
from mission_continuation import digest
from mission_cognition import FORMAT_CODES

AUTO_REVIEW_RETRY={"schema_version":1,"mode":"format_only","max_retries_per_checkpoint":1}


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS mission_review_recovery (
        mission_id TEXT NOT NULL,task_no INTEGER NOT NULL CHECK(task_no BETWEEN 2 AND 30),
        retry_id TEXT NOT NULL UNIQUE,chat_id INTEGER NOT NULL,message_id INTEGER NOT NULL,
        mode TEXT NOT NULL CHECK(mode IN ('manual','automatic')),
        body TEXT NOT NULL,sha256 TEXT NOT NULL,PRIMARY KEY(mission_id,task_no))""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS unique_manual_review_retry_source
        ON mission_review_recovery(chat_id,message_id) WHERE mode='manual'""")


def attach(db,mid,ledger):
    for no,rid,chat,msg,mode,body,checksum in db.execute(
        """SELECT task_no,retry_id,chat_id,message_id,mode,body,sha256
           FROM mission_review_recovery WHERE mission_id=? ORDER BY task_no""",(mid,)):
        record=json.loads(body)
        t=next((x for x in ledger if x["task_no"]==no),None)
        r=(t or {}).get("review") or {}
        old=record.get("original") or {}
        if (digest(record)!=checksum or record.get("mission_id")!=mid or record.get("task_no")!=no
                or record.get("retry_id")!=rid or record.get("chat_id")!=chat
                or record.get("message_id")!=msg or record.get("mode")!=mode
                or not t or old.get("state")!="failed" or old.get("reason") not in FORMAT_CODES
                or type(old.get("claimed_at")) is not int or old.get("decision") is not None
                or old.get("event_id")!=t["event_id"] or r.get("event_id")!=t["event_id"]
                or old.get("checkpoint")!=r.get("checkpoint") or not r):
            raise ValueError("accumulated recovery identity mismatch")
        r["recovery"]={**record,"archive_sha256":checksum}
    return ledger


def extra_debits(ledger):
    return sum((t.get("review") or {}).get("recovery") is not None for t in ledger)


def candidate(m,policy,*,automatic=False):
    from mission_accumulated import accumulated_checkpoint
    from mission_autonomous import AUTONOMOUS_GRANT
    if (not m or m["status"]!="active" or not policy.execution_enabled
            or m.get("autonomous_grant")!=AUTONOMOUS_GRANT
            or m.get("format_recovery") is not True
            or m.get("generation")!=policy.generation or m.get("owner_user_id") not in policy.owners
            or m.get("chat_id")!=policy.chat_id or policy.projects.get(m.get("project"))!=m.get("repository")
            or m["used_decisions"]>=m["max_decisions"]
            or m.get("goal_evaluation") or (m.get("completion_attempt") or {}).get("state")=="claimed"
            or any(x["state"] in ("ready","claimed") for x in m.get("recoveries",[])+m.get("verification_recoveries",[]))
            or (automatic and m.get("accumulated_retry_policy")!=AUTO_REVIEW_RETRY)):
        return None
    ledger=m.get("task_ledger") or []
    if len(ledger)<2:
        return None
    t=ledger[-1]
    r=t.get("review") or {}
    if (r.get("state")!="failed" or r.get("reason") not in FORMAT_CODES
            or r.get("recovery") or type(r.get("claimed_at")) is not int or r.get("decision") is not None):
        return None
    cp=accumulated_checkpoint(m)
    if not cp or cp!=r.get("checkpoint") or cp.get("event_id")!=t["event_id"]:
        return None
    return t


def arm(db,m,t,*,mode,message_id,now):
    mid,no=m["mission_id"],t["task_no"]
    record=dict(schema_version=1,mission_id=mid,task_no=no,retry_id=uuid.uuid4().hex,
        chat_id=m["chat_id"],message_id=message_id,owner_user_id=m["owner_user_id"],
        mode=mode,authorized_at=now,original=t["review"])
    db.execute("INSERT INTO mission_review_recovery VALUES (?,?,?,?,?,?,?,?)",
        (mid,no,record["retry_id"],record["chat_id"],message_id,mode,
         json.dumps(record,ensure_ascii=False,sort_keys=True),digest(record)))
    if no==2:
        changed=db.execute("""UPDATE mission_accumulated_reviews SET state='ready',claimed_at=NULL,
            ended_at=NULL,decision_body=NULL,reason=NULL WHERE mission_id=? AND state='failed'""",(mid,)).rowcount
    else:
        changed=db.execute("""UPDATE mission_native_tasks SET review_state='ready',review_claimed_at=NULL,
            review_decision_body=NULL,review_reason=NULL WHERE mission_id=? AND task_no=? AND review_state='failed'""",(mid,no)).rowcount
    if changed!=1:
        raise ValueError("review retry checkpoint changed")


def retry_id(review):
    return ((review or {}).get("recovery") or {}).get("retry_id")
