"""Bridge between durable dialogue grants and one isolated CWA call."""
from collaboration_cognition import parse_reply, prompt_for
from collaboration_protocol import ProtocolError
from collaboration_capabilities import parse_action
from mission_state import parse_request


def dialogue_command(dialogues,verb,arg,*,owner,generation,message_id=None,work_policy=None):
    if verb=="dialogues":
        return "\n".join(f'{x["id"]} · {x["thread"]} · {x["peer"]} · {x["state"]} · {x["used"]}/{x["max_turns"]}' + (f' · native={x["initiative"]} · mission={x["mission_id"] or "-"}' if x["initiative"] else "")
                         for x in dialogues.status(generation)) or "Нет автономных диалогов."
    if verb=="end-dialogue":
        return "Диалог закрыт." if dialogues.close(arg.strip(),owner) else "Диалог не найден или уже закрыт."
    if verb=="start-work":
        # Explicit original owner intent. Never synthesize a mission from peer text.
        parts=arg.split("|")
        if len(parts)!=3 or len(parts[0].split())!=8 or work_policy is None:
            raise ProtocolError("start_work_syntax")
        peer,thread,minutes,turns,project,decisions,tasks,workers=parts[0].split()
        request=parse_request(f"{project} {minutes} {decisions} {tasks} {workers}|{parts[1]}|{parts[2]}")
        work_policy(request,thread)
        work=dict(project=project,max_decisions=request.max_decisions,max_tasks=request.max_tasks,
                  max_worker_turns=request.max_worker_turns,criteria=list(request.criteria))
        sid=dialogues.start(peer,thread,int(minutes),int(turns),request.goal,owner=owner,generation=generation,
                            origin_message_id=message_id,work=work)
        return f"Initiative · {sid} · active\nСамостоятельный первый ход; разрешена одна локальная миссия NA-07 по исходной цели. "
    prefix,sep,goal=arg.partition("|")
    parts=prefix.split()
    if not sep or len(parts)!=4:
        raise ProtocolError("dialogue_syntax")
    peer,thread,minutes,turns=parts
    sid=dialogues.start(peer,thread,int(minutes),int(turns),goal.strip(),owner=owner,generation=generation,
                        origin_message_id=message_id if verb=="start" else None)
    if verb=="start":
        return f"Initiative · {sid} · active\nСамостоятельный первый ход. Обсуждение и предложения ревью, без разработки."
    return f"Dialogue · {sid} · active\nОжидаю новое сообщение {peer} в {thread}. Бюджет: {turns} ответов / {minutes} мин. Только обсуждение."


def run_dialogue_once(dialogues,control,client,send,*,generation,permitted,forbidden_ids=(),development_enabled=False,owners=None,shared_work_enabled=False,shared_integration_enabled=False,host=None):
    from collaboration_cognitive_runtime import enabled
    from formal_dialogue_cognitive_runtime import claim_or_pending, exchange
    durable=enabled(host)
    policy=dict(development_enabled=development_enabled,owners=owners,shared_work_enabled=shared_work_enabled,
                shared_integration_enabled=shared_integration_enabled)
    finish_policy={"durable_policy":dict(generation=generation,**policy)} if durable else {}
    if not permitted():
        return False
    claim=control.admit(generation,lambda:claim_or_pending(host,dialogues,generation,**policy))
    if claim is None:
        return False
    if not permitted():
        dialogues.finish(claim,failure="discarded")
        return True
    try:
        wire=prompt_for(claim,dialogues.store.agent)
        result=(exchange(host,dialogues,claim,wire,client,generation=generation,forbidden_ids=forbidden_ids,
                         policy=policy) if durable else
                send(wire,purpose="collaboration.dialogue",client=client,
                     conversation=None,temporary=False,verify_final_text=True))
    except Exception:
        dialogues.finish(claim,failure="transport_failed")
        return True
    cid=getattr(getattr(result,"conversation",None),"conversation_id",None)
    if not isinstance(cid,str) or not cid.strip() or cid in forbidden_ids:
        dialogues.finish(claim,failure="identity_failed")
        return True
    try:
        if durable:
            from cwa_response import parse_json, ResponseError
            try:
                parse_json(result.text,max_bytes=16000)
            except ResponseError as exc:
                raise ProtocolError("initiative_format") from exc
        decision=parse_action(getattr(result,"text",None),claim["capabilities"])
    except ProtocolError as exc:
        from collaboration_negotiation_recovery import safe_code
        admitted=control.admit(generation,lambda:dialogues.finish(claim,failure="format_failed",
            reason=safe_code(str(exc)),conversation_id=cid,**finish_policy)) if permitted() else None
        if admitted is None:
            dialogues.finish(claim,failure="discarded")
        return True
    if not permitted():
        dialogues.finish(claim,failure="discarded")
        return True
    admitted=control.admit(generation,lambda:dialogues.finish(claim,decision,conversation_id=cid,**finish_policy))
    if admitted is None:
        dialogues.finish(claim,failure="discarded")
    return True
