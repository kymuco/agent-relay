"""Bridge between durable dialogue grants and one isolated CWA call."""
from collaboration_cognition import parse_reply, prompt_for
from collaboration_protocol import ProtocolError


def dialogue_command(dialogues,verb,arg,*,owner,generation):
    if verb=="dialogues":
        return "\n".join(f'{x["id"]} · {x["thread"]} · {x["peer"]} · {x["state"]} · {x["used"]}/{x["max_turns"]}'
                         for x in dialogues.status(generation)) or "Нет автономных диалогов."
    if verb=="end-dialogue":
        return "Диалог закрыт." if dialogues.close(arg.strip(),owner) else "Диалог не найден или уже закрыт."
    prefix,sep,goal=arg.partition("|")
    parts=prefix.split()
    if not sep or len(parts)!=4:
        raise ProtocolError("dialogue_syntax")
    peer,thread,minutes,turns=parts
    sid=dialogues.start(peer,thread,int(minutes),int(turns),goal.strip(),owner=owner,generation=generation)
    return f"Dialogue · {sid} · active\nОжидаю новое сообщение {peer} в {thread}. Бюджет: {turns} ответов / {minutes} мин. Только обсуждение."


def run_dialogue_once(dialogues,control,client,send,*,generation,permitted,forbidden_ids=()):
    if not permitted():
        return False
    claim=control.admit(generation,lambda:dialogues.claim(generation))
    if claim is None:
        return False
    if not permitted():
        dialogues.finish(claim,failure="discarded")
        return True
    try:
        result=send(prompt_for(claim,dialogues.store.agent),purpose="collaboration.dialogue",client=client,
                    conversation=None,temporary=False,verify_final_text=True)
    except Exception:
        dialogues.finish(claim,failure="transport_failed")
        return True
    cid=getattr(getattr(result,"conversation",None),"conversation_id",None)
    if not isinstance(cid,str) or not cid.strip() or cid in forbidden_ids:
        dialogues.finish(claim,failure="identity_failed")
        return True
    try:
        decision=parse_reply(getattr(result,"text",None))
    except ProtocolError:
        dialogues.finish(claim,failure="format_failed")
        return True
    if not permitted():
        dialogues.finish(claim,failure="discarded")
        return True
    admitted=control.admit(generation,lambda:dialogues.finish(claim,decision,conversation_id=cid))
    if admitted is None:
        dialogues.finish(claim,failure="discarded")
    return True
