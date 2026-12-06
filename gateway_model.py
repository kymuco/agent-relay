"""Fixed-endpoint, proposal-only Chat Completions transport.

No conversation history, remote tool definitions, arbitrary URLs or
credentials in prompt. Only this single API call; no retries or fallback.
Provider service behavior is an external trust assumption, not a sandbox.
"""
from urllib.request import Request,build_opener,ProxyHandler
import re

from collaboration_protocol import decode,encode
from collaboration_transport import NoRedirect
from capability_gateway import MAX_REQUEST_BYTES
from mission_gateway_loop import MAX_CONTEXT_BYTES

ENDPOINTS={
    "openai":"https://api.openai.com/v1/chat/completions",
    "groq":"https://api.groq.com/openai/v1/chat/completions",
}
MAX_RESPONSE=1024*1024
MAX_COMPLETION_TOKENS=16384
MAX_PROMPT_BYTES=MAX_CONTEXT_BYTES+4096


def valid_secret(value):
    return isinstance(value,str) and 20<=len(value)<=512 and value.isascii() and all(
        32<ord(c)<127 for c in value)


class ProposalTransport:
    def __init__(self,provider,model,key,*,opener=None):
        if (provider not in ENDPOINTS or not isinstance(model,str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}",model)
                or "compound" in model.casefold() or not valid_secret(key)):
            raise ValueError("gateway_model_configuration")
        self._provider,self._model,self._key=provider,model,key
        self._opener=opener if opener is not None else build_opener(ProxyHandler({}),NoRedirect())

    def __call__(self,prompt):
        try:
            if not isinstance(prompt,str) or not 1<=len(prompt.encode("utf-8"))<=MAX_PROMPT_BYTES:
                raise ValueError("prompt_size")
            body=dict(model=self._model,messages=[dict(role="user",content=prompt)],
                stream=False,n=1,tool_choice="none",max_completion_tokens=MAX_COMPLETION_TOKENS)
            if self._provider=="openai":
                body["store"]=False
            request=Request(ENDPOINTS[self._provider],data=encode(body),method="POST",headers={
                "Authorization":"Bearer "+self._key,"Content-Type":"application/json",
                "Accept":"application/json","User-Agent":"AgentRelay-Gateway"})
            with self._opener.open(request,timeout=60) as response:
                raw=response.read(MAX_RESPONSE+1)
            if len(raw)>MAX_RESPONSE:
                raise ValueError("response_size")
            obj=decode(raw)
            if not isinstance(obj,dict) or obj.get("error"):
                raise ValueError("response_shape")
            choices=obj.get("choices")
            if not isinstance(choices,list) or len(choices)!=1 or not isinstance(choices[0],dict):
                raise ValueError("choice_count")
            choice=choices[0]
            if type(choice.get("index")) is not int or choice["index"]!=0 or choice.get("finish_reason")!="stop":
                raise ValueError("choice_incomplete")
            msg=choice.get("message")
            if (not isinstance(msg,dict) or msg.get("role")!="assistant"
                    or any(msg.get(k) for k in ("tool_calls","function_call","executed_tools","refusal","audio","annotations"))
                    or any(choice.get(k) for k in ("tool_calls","executed_tools"))
                    or any(obj.get(k) for k in ("tool_calls","executed_tools"))):
                raise ValueError("non_text_response")
            value=msg.get("content")
            if not isinstance(value,str) or not 1<=len(value.encode("utf-8"))<=MAX_REQUEST_BYTES:
                raise ValueError("content_size")
            # The developer loop still parses and validates the exact proposal.
            return value
        except Exception:
            # Never propagate provider bodies, keys, source text or URLs.
            raise ValueError("gateway_model_response_unavailable") from None


def is_proposal_transport(value):
    """Exact allowlist; a callable or compatible-looking client is not enough."""
    from gateway_cwa import GatewayCwaTransport
    return type(value) in (ProposalTransport, GatewayCwaTransport)
