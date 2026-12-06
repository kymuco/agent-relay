"""Durable advisory dynamic assessments; no execution or publication authority."""
from types import SimpleNamespace
from cognitive_response_contract import bind_intent, decode_receipt, require
from collaboration_protocol import encode, decode, manifest_digest
from collaboration_cognitive_runtime import enabled, transaction
from cwa_decision_receipts import render_prompt
from gateway_isolation import isolated
from project_cognitive_runtime import install, fresh_exchange
from collaboration_dynamic_completion import frozen

SOURCE = "collaboration.dynamic_source_review"
OBJECTIVE = "collaboration.dynamic_objective_assessment"
LANES = {
    SOURCE: ("dynamic_source_reviews", "report_event_id", "source_observed"),
    OBJECTIVE: ("dynamic_objective_assessments", "id", "claimed"),
}


def startup(db,purpose,durable):
    table,key,state=LANES[purpose]
    states="('claimed','source_observed')" if purpose==SOURCE else "('claimed')"
    if durable:
        install(db)
        db.execute(f"""UPDATE {table} SET state='interrupted' WHERE state IN {states}
            AND NOT (state=? AND EXISTS (SELECT 1 FROM project_cognitive_responses r
            WHERE r.purpose=? AND r.attempt_id={table}.{key} AND r.receipt IS NOT NULL))""",
            (state,purpose))
    else:
        db.execute(f"UPDATE {table} SET state='interrupted' WHERE state IN {states}")


def pending(lane,purpose,selected):
    table,key,state=LANES[purpose]
    columns="t.claim,t.source" if purpose==SOURCE else "t.id,t.objective_id,t.checkpoint,t.checkpoint_sha256"
    with transaction(lane) as db:
        rows=db.execute(f"""SELECT {columns} FROM {table} t
            JOIN project_cognitive_responses r ON r.purpose=? AND r.attempt_id=t.{key}
            WHERE t.state=? AND t.objective_id=? AND r.receipt IS NOT NULL ORDER BY t.rowid LIMIT 2""",
            (purpose,state,selected)).fetchall()
        require(len(rows)<=1,"dynamic_assessment_multiple_pending")
        if not rows:
            return None
        row=rows[0]
        if purpose==SOURCE:
            q,source=map(decode,row)
            require(encode(q)==row[0] and encode(source)==row[1],"dynamic_assessment_snapshot")
            return q,source
        aid,oid,raw,key=row
        v=decode(raw)
        require(encode(v)==raw and manifest_digest(v)==key,"dynamic_assessment_checkpoint")
        return dict(id=aid,objective_id=oid,checkpoint=v,checkpoint_sha256=key),None


def claim_or_pending(host,lane,purpose,generation,owners,verified,selected):
    if enabled(host):
        require(lane.durable and not isolated(host) and type(selected) is str,
                "dynamic_assessment_route")
        saved=pending(lane,purpose,selected)
        if saved is not None:
            return saved[0],saved[1],True
        q=lane.claim(generation,owners,verified,selected_objective=selected)
    else:
        q=lane.claim(generation,owners,verified)
    return q,None,False


def exchange(host,lane,purpose,q,source,prompt,client,*,generation,owners,verified,selected,forbidden_ids):
    require(enabled(host) and lane.durable and not isolated(host),"dynamic_assessment_disabled")
    table,key,state=LANES[purpose]
    aid=q[key]
    oid=q["manifest"]["id"] if purpose==SOURCE else q["objective_id"]
    require(oid==selected,"dynamic_assessment_selected")
    wire=render_prompt(prompt)
    intent=bind_intent(attempt_id=aid,purpose=purpose,generation=generation,
        snapshot_bytes=encode(dict(claim=q,source=source)),wire_prompt=wire,mode="fresh-persistent-high",
        max_chars=12000 if purpose==SOURCE else 16000,max_bytes=48000 if purpose==SOURCE else 64000)

    def source_bound(db):
        if purpose==SOURCE:
            return db.execute("SELECT claim,source,state FROM dynamic_source_reviews WHERE report_event_id=?",
                (aid,)).fetchone()==(encode(q),encode(source),state)
        return db.execute("""SELECT objective_id,checkpoint_sha256,checkpoint,state
            FROM dynamic_objective_assessments WHERE id=?""",(aid,)).fetchone()==(
                oid,q["checkpoint_sha256"],encode(q["checkpoint"]),state)

    def live(db,_):
        if not source_bound(db) or frozen(db,oid):
            return False
        if purpose==SOURCE:
            return lane.current(db,q,generation,owners,verified)
        from collaboration_dynamic_objective import available
        s=lane.neg._scope(db,oid,generation,owners)
        return bool(s and s["manifest"]["repository"] in lane.store.repositories
                    and available(lane.neg,db,s,verified)==q["checkpoint"])

    ack,receipt=fresh_exchange(host,lambda **kw:transaction(lane,**kw),intent,set(forbidden_ids),
        wire,client,live=live,source=source_bound)
    # Existing legacy identity checks include the independent Instant journal.
    with transaction(lane) as db:
        require(not lane.neg._identity_used(db,receipt.observation.conversation_id),
                "dynamic_assessment_identity_reused")
    data=decode_receipt(intent,ack,receipt,forbidden_ids=forbidden_ids)
    # The lane parser receives strict decoded JSON, not presentation wrappers.
    # Raw canonical-readback evidence remains unchanged in the durable receipt.
    return SimpleNamespace(text=encode(data).decode("utf-8"),
        conversation=SimpleNamespace(conversation_id=receipt.observation.conversation_id))
