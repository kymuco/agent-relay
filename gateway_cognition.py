"""SEC-02e2b1: tool-free cognition for admitted native/dynamic turns.

Only the fixed ProposalTransport is accepted. No arbitrary CWA client,
provider conversation, remote tool or model-selected endpoint is reachable.
Existing Host callers still own claims, budgets, parsing and settlement.
"""
from dataclasses import dataclass
from uuid import uuid4
from gateway_model import ProposalTransport

DYNAMIC_PURPOSES=frozenset({
    "collaboration.dynamic_negotiation",
    "collaboration.dynamic_source_review",
    "collaboration.dynamic_objective_assessment",
})


@dataclass(frozen=True)
class LocalTurn:
    # Compatibility with existing local ledger identity field. This is
    # explicitly not a remote conversation ID or evidence of remote tools.
    conversation_id: str


@dataclass(frozen=True)
class TextResult:
    text: str
    conversation: LocalTurn


class GatewayCognition:
    def __init__(self,transport):
        if type(transport) is not ProposalTransport:
            raise ValueError("gateway_cognition_transport_required")
        self._transport=transport

    def mission_text(self,prompt):
        return self._transport(prompt)

    def collaboration(self,prompt,*,purpose,**params):
        if (purpose not in DYNAMIC_PURPOSES
                or set(params)!={"conversation","temporary","verify_final_text"}
                or params["conversation"] is not None
                or params["temporary"] is not False
                or params["verify_final_text"] is not True):
            raise ValueError("gateway_opaque_cwa_denied")
        text=self._transport(prompt)
        return TextResult(text,LocalTurn("gateway-turn:"+uuid4().hex))
