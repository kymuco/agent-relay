"""Read-only verification of exact committed temporary Gateway responses.

The Host supplies the expected attempt, purpose, generation and original bytes.
No receipt lookup by similar content, network request, new authority or state
transition. The caller owns the transaction and subsequent semantic validation.
"""
from dataclasses import asdict

from cognitive_response_contract import (
    Intent, DispatchAck, canonical, identity, require, restore_receipt,
)
from cwa_decision_receipts import syntax_only
from cwa_response import parse_json, ResponseError


def verified_text(db, *, attempt_id, purpose, generation, snapshot, wire_prompt,
                  conversation_id, forbidden_ids=()):
    require(identity(attempt_id) and identity(conversation_id),
            "gateway_receipt_identity")
    row=db.execute("SELECT intent,ack,receipt FROM gateway_cwa_turns WHERE id=?",
                   (attempt_id,)).fetchone()
    require(row is not None and all(type(x) is bytes for x in row)
            and 0<len(row[0])<=4096 and 0<len(row[1])<=4096,
            "gateway_receipt_missing")
    intent=Intent(**parse_json(row[0].decode("utf-8"),max_bytes=4096))
    ack=DispatchAck(**parse_json(row[1].decode("utf-8"),max_bytes=4096))
    require(canonical(intent.payload())==row[0] and canonical(asdict(ack))==row[1]
            and intent.mode=="temporary-high","gateway_receipt_record")
    intent.verify_binding(attempt_id=attempt_id,purpose=purpose,generation=generation,
                          snapshot_bytes=snapshot,wire_prompt=wire_prompt)
    receipt=restore_receipt(intent,ack,row[2],forbidden_ids=forbidden_ids)
    obs=receipt.observation
    require(obs.conversation_id==conversation_id,"gateway_receipt_conversation")
    for value in (obs.conversation_id,obs.user_message_id,obs.assistant_message_id):
        require(db.execute("SELECT attempt_id FROM gateway_cwa_identities WHERE identity=?",
                           (value,)).fetchone()==(attempt_id,),"gateway_receipt_owner")
    text=obs.raw
    try:
        text=canonical(parse_json(text,max_bytes=intent.max_bytes)).decode("utf-8")
    except ResponseError as exc:
        # Preserve the existing bounded format-recovery contract. A decoder
        # violation other than actual JSON syntax is not repairable.
        if not syntax_only(exc):
            raise
    require(len(text.encode("utf-8"))<=intent.max_bytes,"gateway_receipt_decoded_size")
    return text
