"""Read-only historical planning diagnosis for the existing Ragna trial.

Reconstruct the original scoped planning prompt from its exact local claim
and source receipt. Inspect only a uniquely matching committed Gateway CWA
receipt. Print fixed diagnostic codes, never source, raw response, identity
or credentials. This does not backfill failure records or authorize retry.
New recovery prompts have a suffix not reconstructed here.
"""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parent.parent))

from tools import factory10_direct_trial as direct
from cognitive_response_contract import Intent, DispatchAck, canonical as wire_canonical, restore_receipt, sha
from cwa_decision_receipts import render_prompt, syntax_only
from cwa_response import parse_json, ResponseError
from project_gateway_planning import required, validate_snapshot
from project_intent_cognition import digest
from project_kernel import canonical, ident
from project_planning import prompt, parse
from project_planning_recovery import classify, classify_gateway


def diagnose(db,rid):
    row=db.execute("SELECT state,claim FROM project_planning_requests WHERE id=?",(ident(rid),)).fetchone()
    if not row or row[0]!="failed" or not row[1]:
        return "failed_claim_unavailable"
    claim=json.loads(row[1])
    if (canonical(claim)!=row[1] or claim["id"]!=rid or not required(claim)
            or digest({k:v for k,v in claim.items() if k!="request_sha256"})!=claim["request_sha256"]):
        return "claim_unverified"
    source=db.execute("SELECT request_sha256,source_sha256,body FROM project_planning_sources WHERE request_id=?",
                      (rid,)).fetchone()
    if not source or source[0]!=claim["request_sha256"]:
        return "source_receipt_unavailable"
    snapshot=json.loads(source[2])
    if canonical(snapshot)!=source[2] or validate_snapshot(claim["context"]["gateway_scope"],snapshot)!=source[1]:
        return "source_receipt_unverified"
    original=prompt(claim,snapshot)
    wire=render_prompt(original)
    rows=db.execute("""SELECT id,intent,ack,receipt FROM gateway_cwa_turns
        WHERE json_extract(CAST(intent AS TEXT),'$.purpose')='gateway.project_planning'
        AND json_extract(CAST(intent AS TEXT),'$.generation')=?
        AND json_extract(CAST(intent AS TEXT),'$.snapshot_sha256')=?
        AND json_extract(CAST(intent AS TEXT),'$.prompt_sha256')=? LIMIT 2""",
        (claim["generation"],sha(original.encode()),sha(wire.encode()))).fetchall()
    if len(rows)!=1:
        return "matching_gateway_attempt_unavailable" if not rows else "matching_gateway_attempt_ambiguous"
    aid,raw_intent,raw_ack,raw_receipt=rows[0]
    if not raw_ack or not raw_receipt:
        return "gateway_response_not_durably_observed"
    intent=Intent(**json.loads(raw_intent))
    ack=DispatchAck(**json.loads(raw_ack))
    if wire_canonical(intent.payload())!=raw_intent or wire_canonical(json.loads(raw_ack))!=raw_ack:
        return "gateway_receipt_unverified"
    intent.verify_binding(attempt_id=aid,purpose="gateway.project_planning",generation=claim["generation"],
                         snapshot_bytes=original.encode(),wire_prompt=wire)
    if intent.mode!="temporary-high":
        return "gateway_receipt_unverified"
    receipt=restore_receipt(intent,ack,raw_receipt)
    obs=receipt.observation
    for identity in (obs.user_message_id,obs.assistant_message_id,obs.conversation_id):
        if db.execute("SELECT attempt_id FROM gateway_cwa_identities WHERE identity=?",(identity,)).fetchone()!=(aid,):
            return "gateway_receipt_unverified"
    text=obs.raw
    try:
        text=wire_canonical(parse_json(text,max_bytes=intent.max_bytes)).decode("utf-8")
    except ResponseError as exc:
        if not syntax_only(exc):
            return classify_gateway(exc).code
    try:
        # This is current local reanalysis, not proof of the exact historical
        # exception. No graph application, send, claim, debit or write.
        parse(text,claim,expected_source_sha=source[1])
    except (ValueError,TypeError) as exc:
        return classify("response",exc).code
    return "response_valid_historical_failure_unknown"


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request_id")
    args=parser.parse_args()
    root=Path(__file__).resolve().parent.parent
    journal=root/".agent-relay-profiles"/direct.PROFILE/"work.json.events.sqlite3"
    try:
        with closing(direct.readonly(journal)) as db:
            if db.execute("SELECT agent_id FROM identity WHERE slot=1").fetchone()!=("bot-8502520393",):
                print("Diagnosis unavailable: profile_identity_mismatch")
                return 2
            db.execute("BEGIN")
            result=diagnose(db,args.request_id)
        print("Historical local reanalysis:",result)
        print("No replay, journal change or authority.")
        return 0
    except (OSError,ValueError,TypeError,KeyError,AttributeError,RecursionError,sqlite3.Error):
        print("Diagnosis unavailable: missing_or_invalid_local_evidence")
        return 2


if __name__=="__main__":
    raise SystemExit(main())
