"""One scoped semantic exchange for the three existing project advisory lanes.

The durable claim, not model output or a finish flag, selects the protocol.
The original lane owns semantic validation, grants and any allowed effect.
No extra ledger, retries, task scheduling, or owner interpretation.
"""
from importlib import import_module
import sqlite3

from github_work import strict_object
from project_kernel import canonical, require
from cognitive_response_contract import sha
from gateway_cwa_receipts import verified_text
from cwa_decision_receipts import render_prompt

PROTOCOL="gateway.scoped.v1"
LANES={
    "project.intent":("intent_cognition","project_intent_cognition"),
    "project.knowledge":("project_consolidation","project_consolidation"),
    "project.direction":("project_direction_cognition","project_direction_cognition"),
}


def scoped(claim):
    return "cognition_protocol" in claim


def bind(claim,enabled):
    if enabled:
        claim["cognition_protocol"]=PROTOCOL
    return claim


def generation(claim,purpose):
    return claim["grant"]["generation"] if purpose=="project.direction" else claim["generation"]


def snapshot(claim):
    require(claim.get("cognition_protocol")==PROTOCOL,"project_scoped_protocol")
    return canonical(claim).encode("utf-8")


def attempt_id(claim,purpose):
    require(purpose in LANES,"project_scoped_purpose")
    return purpose.replace(".","-")+"-"+sha(snapshot(claim))


def wire_purpose(purpose):
    require(purpose in LANES,"project_scoped_purpose")
    return "gateway."+purpose.replace(".","_")


def semantic_parse(raw,claim,parser):
    """Technical metadata is supplied only by Host, after exact receipt binding."""
    require(type(raw) is str and len(raw)<=8000,"project_scoped_response")
    data=strict_object(raw)
    require("request_sha256" not in data,"project_scoped_technical_field")
    return parser(canonical(dict(data,request_sha256=claim["request_sha256"])),claim)


def checked_decision(db,lane,purpose,claim,decision,cid,parser,prompt):
    checked=parser(canonical(decision),claim)
    if scoped(claim) or lane.scoped_exchange:
        try:
            original=prompt(claim,semantic=True)
            raw=verified_text(db,attempt_id=attempt_id(claim,purpose),
                purpose=wire_purpose(purpose),generation=generation(claim,purpose),
                snapshot=snapshot(claim),wire_prompt=render_prompt(original),conversation_id=cid)
            require(semantic_parse(raw,claim,parser)==checked,"project_scoped_decision_changed")
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError,UnicodeError,sqlite3.Error):
            raise ValueError("project_scoped_receipt_unverified") from None
    return checked


def turn(host,lane,claim,gen,purpose):
    from gateway_cwa import GatewayCwaTransport
    from gateway_cognition import GatewayCognition
    from gateway_runtime import GatewayRuntime
    from gateway_isolation import isolated
    from project_cognitive_runtime import _live
    require(purpose in LANES and gen==generation(claim,purpose)
            and claim.get("cognition_protocol")==PROTOCOL and isolated(host),
            "project_scoped_protocol")
    name,module=LANES[purpose]
    mod=import_module(module)
    route=getattr(host,"_gateway_runtime",None)
    cognition=getattr(host,"_gateway_cognition",None)
    transport=getattr(route,"propose",None)

    def route_live():
        return (not host._shutdown.is_set()
                and type(route) is GatewayRuntime and type(cognition) is GatewayCognition
                and type(transport) is GatewayCwaTransport
                and getattr(host,"_gateway_runtime",None) is route
                and getattr(host,"_gateway_cognition",None) is cognition
                and getattr(host,name,None) is lane
                and route.propose is transport and cognition._transport is transport
                and transport._journal is lane.kernel.journal
                and transport._control is host.control)

    require(route_live(),"project_scoped_route")
    original=mod.prompt(claim,semantic=True)
    def live(db):
        return bool(route_live() and _live(db,lane,purpose,claim,host._mission_policy(gen)))
    reply=transport.scoped_turn(original,purpose=wire_purpose(purpose),
        attempt_id=attempt_id(claim,purpose),snapshot=snapshot(claim),
        generation=gen,live=live)
    require(route_live(),"project_scoped_route")
    return semantic_parse(reply.text,claim,mod.parse),reply.conversation_id
