"""NA-08.14.3c2b: opt-in one-hop exact-base dependency admission.

The configured CI job is an observed provider result, not semantic certification.
No CI trigger, merge, multi-parent composition or implicit base authority.
"""
from contextlib import closing
import re
from urllib.parse import urlencode
from collaboration_protocol import (valid_base,matches,SHA_RE,DIGEST_RE,ID_RE,
    manifest_digest,encode,decode,new_id,ProtocolError,bounded)
from collaboration_commitments import event,positive
from collaboration_dynamic_evidence import valid_descriptor

ACK_REASON="Independent source inspection, declared-root delta and selected exact-SHA CI job passed; not semantic certification."


def valid_chain(v):
    if not isinstance(v,dict) or set(v)!={"base","base_tree","ci"}:
        return False
    c=v["ci"]
    return (valid_base(v["base"]) and matches(v["base_tree"],SHA_RE)
            and isinstance(c,dict) and set(c)=={"workflow_id","path","job"}
            and positive(c["workflow_id"]) and isinstance(c["path"],str)
            and re.fullmatch(r"\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml",c["path"]) is not None
            and bounded(c["job"],160))


def valid_bound_origin(origin):
    d=origin["dynamic"]
    if "base" not in origin:
        return set(d)=={"repository","accept_event_id","owner"}
    if set(d) not in ({"repository","accept_event_id","owner","base_tree"},
                     {"repository","accept_event_id","owner","base_tree","dependency"}):
        return False
    if not valid_base(origin["base"]) or not matches(d["base_tree"],SHA_RE):
        return False
    dep=d.get("dependency")
    return "dependency" not in d or (isinstance(dep,dict) and set(dep)=={"id","report_event_id","ack_event_id","evidence_sha256"}
        and all(matches(dep[k],ID_RE) for k in ("id","report_event_id","ack_event_id"))
        and matches(dep["evidence_sha256"],DIGEST_RE))


def root_report(m,c):
    p=c.get("report") or {}
    d=p.get("evidence")
    chain=m.get("chain")
    return bool(chain and c["offer"]["mode"]=="development" and not c["offer"]["dependencies"]
        and p.get("status")=="completed" and valid_descriptor(d,p.get("head_sha"))
        and d["parent_sha"]==chain["base"]["sha"] and d["parent_tree"]==chain["base_tree"]
        and set(d["changed_paths"])<=set(c["offer"]["paths"])
        and chain["ci"]["path"] not in d["changed_paths"])


def receipt_event(db,m,cid,eid,kind):
    row=db.execute("""SELECT e.body,r.number,r.author_id FROM dynamic_events e
        JOIN dynamic_receipts r ON r.event_id=e.event_id
        WHERE e.event_id=? AND e.objective_id=? AND e.commitment_id=? AND r.repository_id=?""",
        (eid,m["id"],cid,m["repository_id"])).fetchone()
    if not row:
        return None
    e=decode(row[0])
    return (e,row[1],row[2]) if e["kind"]==kind else None


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS dynamic_chain_acks(
        event_id TEXT PRIMARY KEY,objective_id TEXT NOT NULL,commitment_id TEXT NOT NULL,
        report_event_id TEXT NOT NULL,proof BLOB NOT NULL,UNIQUE(objective_id,commitment_id))""")


def exists(db,table):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone())


def assessment(db,m,c,report_id,neg):
    if not root_report(m,c) or c["proposer"]!=neg.ledger.agent or c["offer"]["performer"]==neg.ledger.agent:
        return None
    if not exists(db,"dynamic_source_reviews"):
        return None
    row=db.execute("""SELECT claim,source,assessment FROM dynamic_source_reviews WHERE report_event_id=?
        AND objective_id=? AND commitment_id=? AND state='assessed'""",(report_id,m["id"],c["id"])).fetchone()
    if not row or not all(row):
        return None
    claim,source,a=map(decode,row)
    from collaboration_dynamic_review import parse_assessment
    try:
        parse_assessment(encode(a).decode("utf-8"),claim,source)
        if (claim["manifest"]!=m or claim["commitment_id"]!=c["id"] or claim["offer"]!=c["offer"]
                or claim["report"]!=c["report"] or claim["report_event_id"]!=report_id
                or source["claim_sha256"]!=manifest_digest(claim) or source["head_sha"]!=c["report"]["head_sha"]
                or source["repository_id"]!=m["repository_id"] or not source["scope_verified"]
                or source["declared_delta"]["state"]!="matched_declared_parent"
                or source["declared_delta"]["delta_sha256"]!=c["report"]["evidence"]["delta_sha256"]
                or a["verdict"]!="source_consistent"):
            return None
        return manifest_digest(dict(claim=claim,source=source,assessment=a))
    except (ValueError,TypeError,KeyError):
        return None


def ci_observation(adapter,m,head,permitted):
    """Exact SHA, same repository, owner-selected existing workflow and job."""
    repo=adapter.identity(m,permitted)
    p=m["chain"]["ci"]
    root=f"/repos/{repo}/actions"
    query=urlencode(dict(head_sha=head,event="push",per_page=20))
    obj,link=adapter.get(f'{root}/workflows/{p["workflow_id"]}/runs?'+query,permitted)
    if not isinstance(obj,dict) or not isinstance(obj.get("workflow_runs"),list):
        return None
    runs=obj["workflow_runs"]
    if type(obj.get("total_count")) is not int or obj["total_count"]!=len(runs) or len(runs)>20 or 'rel="next"' in link:
        return None
    candidates=[x for x in runs if isinstance(x,dict) and x.get("head_sha")==head
                and x.get("workflow_id")==p["workflow_id"] and x.get("event")=="push"
                and positive(x.get("id")) and positive(x.get("run_attempt"))]
    if not candidates:
        return None
    keys=[(x["id"],x["run_attempt"]) for x in candidates]
    if len(set(keys))!=len(keys):
        return None
    run=max(candidates,key=lambda x:(x["id"],x["run_attempt"]))
    if (run.get("status")!="completed" or run.get("conclusion")!="success" or run.get("path")!=p["path"]
            or (run.get("repository") or {}).get("id")!=m["repository_id"]
            or (run.get("head_repository") or {}).get("id")!=m["repository_id"]):
        return None
    branch=run.get("head_branch")
    if not isinstance(branch,str) or not re.fullmatch(r"agentrelay/bot-[0-9]+/mission-[0-9a-f]{32}",branch):
        return None
    obj,link=adapter.get(f'{root}/runs/{run["id"]}/attempts/{run["run_attempt"]}/jobs?per_page=100',permitted)
    if not isinstance(obj,dict) or not isinstance(obj.get("jobs"),list):
        return None
    jobs=obj["jobs"]
    if type(obj.get("total_count")) is not int or obj["total_count"]!=len(jobs) or len(jobs)>100 or 'rel="next"' in link:
        return None
    required=[j for j in jobs if isinstance(j,dict) and j.get("name")==p["job"]]
    if len(required)!=1:
        return None
    job=required[0]
    if (not positive(job.get("id")) or job.get("run_id")!=run["id"] or job.get("head_sha")!=head
            or job.get("run_attempt")!=run["run_attempt"]
            or job.get("status")!="completed" or job.get("conclusion")!="success"):
        return None
    return dict(workflow_id=p["workflow_id"],path=p["path"],job=p["job"],run_id=run["id"],
                run_attempt=run["run_attempt"],job_id=job["id"],head_sha=head,
                repository_id=m["repository_id"],ref="refs/heads/"+branch,conclusion="success")


def valid_ci(m,head,v):
    if not isinstance(v,dict) or set(v)!={"workflow_id","path","job","run_id","run_attempt","job_id","head_sha",
                                         "repository_id","ref","conclusion"}:
        return False
    p=m["chain"]["ci"]
    return (all(v[k]==p[k] for k in ("workflow_id","path","job"))
            and v["head_sha"]==head and v["repository_id"]==m["repository_id"]
            and all(positive(v[k]) for k in ("run_id","run_attempt","job_id"))
            and v["conclusion"]=="success" and valid_base({"ref":v["ref"],"sha":head})
            and re.fullmatch(r"refs/heads/agentrelay/bot-[0-9]+/mission-[0-9a-f]{32}",v["ref"]) is not None)


def proof_for(db,neg,scope,c,report_id,ci):
    m=scope["manifest"]
    review=assessment(db,m,c,report_id,neg)
    observed=receipt_event(db,m,c["id"],report_id,"report")
    if (not review or not observed or observed[0]["payload"]!=c["report"]
            or observed[0]["actor"]!=c["offer"]["performer"] or observed[2]!=neg.ledger.accounts[observed[0]["actor"]]
            or observed[1] not in scope["routes"] or not valid_ci(m,c["report"]["head_sha"],ci)):
        return None
    return dict(report_event_id=report_id,review_sha256=review,ci=ci,number=observed[1],
                report_sha256=manifest_digest(c["report"]))


def ack_event(m,c,proof,eid):
    return event(m,c["id"],c["proposer"],"acknowledge",previous=proof["report_event_id"],
                 payload={"reason":ACK_REASON},event_id=eid)


def ack_body(e,proof):
    from collaboration_commitment_negotiation import render_message
    ci=proof["ci"]
    return render_message(e,"I checked the changed files against the agreed base and inspected the source. "
        f"The selected CI job passed on this exact commit (run {ci['run_id']}, attempt {ci['run_attempt']}, "
        f"job {ci['job_id']}). This meets the configured dependency gate, not a guarantee of correctness.")


def queue_ack(adapter,control,*,generation,owners,verified,permitted):
    neg=adapter.neg
    candidate=None
    with closing(adapter.store.connect()) as db:
        if not exists(db,"dynamic_source_reviews"):
            return False
        for (oid,) in db.execute("SELECT objective_id FROM dynamic_negotiation ORDER BY objective_id"):
            s=neg._scope(db,oid,generation,owners)
            if not s or "chain" not in s["manifest"]:
                continue
            if db.execute("SELECT 1 FROM dynamic_outbox WHERE objective_id=? AND state IN ('queued','claimed')",(oid,)).fetchone():
                continue
            for c in neg.ledger._graph(db,oid).values():
                if c["state"]!="reported" or int(adapter.clock())>=c["offer"]["deadline"]:
                    continue
                eid=c["last_event_id"]
                if db.execute("SELECT 1 FROM dynamic_chain_acks WHERE objective_id=? AND commitment_id=?",(oid,c["id"])).fetchone():
                    continue
                r=receipt_event(db,s["manifest"],c["id"],eid,"report")
                if r and (s["manifest"]["repository_id"],r[1]) in verified and assessment(db,s["manifest"],c,eid,neg):
                    candidate=(s["manifest"],c["id"],eid,c["report"]["head_sha"])
                    break
            if candidate:
                break
    if not candidate or not permitted():
        return False
    m,cid,report_id,head=candidate
    try:
        ci=ci_observation(adapter,m,head,permitted)
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        return False
    if not ci or not permitted():
        return False
    def save():
        with closing(adapter.store.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            s=neg._scope(db,m["id"],generation,owners)
            if not s or s["manifest"]!=m or m["repository"] not in adapter.store.repositories or db.execute(
                    "SELECT 1 FROM dynamic_outbox WHERE objective_id=? AND state IN ('queued','claimed')",(m["id"],)).fetchone():
                return False
            c=neg.ledger._graph(db,m["id"]).get(cid)
            if not c or c["state"]!="reported" or c["last_event_id"]!=report_id or db.execute(
                    "SELECT 1 FROM dynamic_chain_acks WHERE objective_id=? AND commitment_id=?",(m["id"],cid)).fetchone():
                return False
            proof=proof_for(db,neg,s,c,report_id,ci)
            if not proof or (m["repository_id"],proof["number"]) not in verified or f'{m["repository"]}#{proof["number"]}' in adapter.legacy_routes:
                return False
            eid=new_id()
            e=ack_event(m,c,proof,eid)
            try:
                neg._preview(db,e,s,generation,owners)
            except ProtocolError:
                return False
            db.execute("INSERT INTO dynamic_outbox VALUES (?,?,?,?,?,'queued',NULL)",
                       (eid,m["id"],new_id(),proof["number"],ack_body(e,proof)))
            db.execute("INSERT INTO dynamic_chain_acks VALUES (?,?,?,?,?)",
                       (eid,m["id"],cid,report_id,encode(proof)))
            return True
    return bool(control.admit(generation,save))


def is_ack(db,eid):
    return exists(db,"dynamic_chain_acks") and bool(db.execute("SELECT 1 FROM dynamic_chain_acks WHERE event_id=?",(eid,)).fetchone())


def valid_ack_reservation(db,neg,scope,eid,number,body):
    row=db.execute("SELECT commitment_id,report_event_id,proof FROM dynamic_chain_acks WHERE event_id=? AND objective_id=?",
                   (eid,scope["manifest"]["id"])).fetchone()
    if not row:
        return False
    cid,report_id,raw=row
    proof=decode(raw)
    c=neg.ledger._graph(db,scope["manifest"]["id"]).get(cid)
    return bool(c and c["state"]=="reported" and c["last_event_id"]==report_id and proof["number"]==number
                and proof_for(db,neg,scope,c,report_id,proof["ci"])==proof
                and body==ack_body(ack_event(scope["manifest"],c,proof,eid),proof))


def dependency_base(db,neg,scope,c,graph):
    m=scope["manifest"]
    chain=m.get("chain")
    deps=c["offer"]["dependencies"]
    if not deps:
        return (chain["base"],chain["base_tree"],None) if chain else (None,None,None)
    if not chain or len(deps)!=1:
        return None
    d=graph.get(deps[0])
    if not d or d["state"]!="acknowledged" or not root_report(m,d):
        return None
    ack=receipt_event(db,m,d["id"],d["last_event_id"],"acknowledge")
    if not ack or ack[0]["actor"]!=d["proposer"] or ack[2]!=neg.ledger.accounts[d["proposer"]]:
        return None
    report_id=ack[0]["previous"]
    report=receipt_event(db,m,d["id"],report_id,"report")
    if (not report or report[0]["payload"]!=d["report"] or report[0]["actor"]!=d["offer"]["performer"]
            or report[2]!=neg.ledger.accounts[d["offer"]["performer"]] or report[1]!=ack[1]
            or ack[1] not in scope["routes"]):
        return None
    p=d["report"]
    if d["offer"]["performer"]==neg.ledger.agent:
        row=db.execute("SELECT result FROM dynamic_launches WHERE objective_id=? AND commitment_id=? AND state='observed'",
                       (m["id"],d["id"])).fetchone()
        result=decode(row[0]) if row and row[0] else {}
        if (result.get("status")!="completed" or result.get("head_sha")!=p["head_sha"]
                or result.get("completion_sha256")!=p["evidence_sha256"] or result.get("evidence")!=p["evidence"]
                or not isinstance(result.get("branch"),str)):
            return None
        ref="refs/heads/"+result["branch"]
        proof_digest=manifest_digest(result)
    else:
        if not exists(db,"dynamic_chain_acks"):
            return None
        row=db.execute("""SELECT proof FROM dynamic_chain_acks WHERE objective_id=? AND commitment_id=?
            AND event_id=? AND report_event_id=?""",(m["id"],d["id"],d["last_event_id"],report_id)).fetchone()
        if not row or ack[0]["payload"]!={"reason":ACK_REASON}:
            return None
        proof=decode(row[0])
        if proof_for(db,neg,scope,d,report_id,proof["ci"])!=proof:
            return None
        if db.execute("SELECT state FROM dynamic_outbox WHERE id=?",(d["last_event_id"],)).fetchone()!=("sent",):
            return None
        ref=proof["ci"]["ref"]
        proof_digest=manifest_digest(proof)
    base={"ref":ref,"sha":p["head_sha"]}
    if not valid_base(base):
        return None
    return base,p["evidence"]["head_tree"],dict(id=d["id"],report_event_id=report_id,
                                               ack_event_id=d["last_event_id"],evidence_sha256=proof_digest)
