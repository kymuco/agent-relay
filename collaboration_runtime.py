"""Owner-operated NA-08.1 interface; messages never create execution grants."""
from __future__ import annotations

import json
from collaboration_protocol import ProtocolError


def target(store,value):
    if store.threads:
        if value not in store.threads:
            raise ProtocolError("thread_denied")
        return value.rsplit("#",1)[0],value
    return value,None


def command(store,verb,arg):
    if verb=="status":
        status=store.delivery_status()
        lines=[f"Outbox: {status['pending']} · reconciliation required: {status['reconciliation_required']}"]
        if store.threads:
            heads=store.github_heads()
            for h in heads[:10]:
                state="reconciliation_required" if h["attempted"] else "queued"
                lines.append(f'Lane {h["thread"] or "missing_route"} · {state} · queued={h["queued"]} · head={h["event"]["event_id"]}')
            if len(heads)>10:
                lines.append(f"Additional lanes: {len(heads)-10}")
        lines.extend(f'{c["commitment_id"]} · {c["proposer"]} → {c["performer"]} · {c["state"]}' for c in store.recent())
        return "\n".join(lines)
    if verb=="show":
        c=store.get(arg.strip())
        return json.dumps(c,ensure_ascii=False,indent=2)[:3700] if c else "Обязательство не найдено."
    if verb=="messages":
        return "\n\n".join(e["sender"]+": "+e["payload"]["text"] for e in store.messages(arg.strip())) or "Нет сообщений."
    if verb=="say":
        prefix,sep,body=arg.partition("|")
        if not sep or len(prefix.split())!=2:
            raise ProtocolError("say_syntax")
        peer,value=prefix.split()
        repo,thread=target(store,value)
        event=store.say(peer,repo,body.strip(),thread=thread)
    elif verb=="propose":
        pieces=arg.split("|")
        if len(pieces)!=3 or len(pieces[0].split())!=3:
            raise ProtocolError("propose_syntax")
        peer,value,sha=pieces[0].split()
        repo,thread=target(store,value)
        event=store.propose(peer,repo,sha,pieces[1].strip(),[x.strip() for x in pieces[2].split(";")],thread=thread)
    elif verb in ("accept","reject","work","deliver","block","review","complete","cancel"):
        kind=dict(accept="accepted",reject="rejected",work="working",deliver="delivered",
                  block="blocked",review="reviewed",complete="completed",cancel="cancelled")[verb]
        parts=arg.strip().split(maxsplit=1)
        if not parts:
            raise ProtocolError("commitment_id_required")
        cid=parts[0]
        detail=parts[1].strip() if len(parts)>1 else ""
        if verb=="review":
            verdict,_,summary=detail.partition(" ")
            payload=dict(verdict=verdict,summary=summary.strip())
        elif verb in ("reject","deliver","block","cancel"):
            payload=dict(summary=detail)
        else:
            if detail:
                raise ProtocolError("unexpected_argument")
            payload={}
        event=store.transition(cid,kind,payload)
    else:
        return ("shared <peer> <owner/repo#number> <minutes> <turns> | <goal> | <criteria; criteria>\n"
                "shared-manifest <peer> <owner/repo#number> | <JSON> · shared-status · lifecycle [shared_id] · natural-status\n"
            "natural-start <repo> <minutes> <turns> <replies> | <goal> · natural-dialogues · natural-end <id>\n"
            "project-start <repo> <minutes> <comment|create> | <goal> · project-status · project-end <id>\n"
            "dynamic-register <JSON> · dynamic-status · dynamic-end <id> · dynamic-work <id> <launches>\n"
                "shared-work <peer> <owner/repo#number> | <JSON with work_paths>\n"
                "start <peer> <owner/repo#number> <minutes> <turns> | <goal>\n"
                "start-work <peer> <owner/repo#number> <minutes> <turns> <project> <decisions> <tasks> <workers> | <goal> | <criteria>\n"
                "dialogue <peer> <owner/repo#number> <minutes> <turns> | <goal>\n"
                "dialogues · end-dialogue <id>\n"
                "say <peer> <owner/repo#number> | <message>\n"
                "messages <owner/repo#number>\n"
                "propose <peer> <owner/repo[#number]> <sha> | <goal> | <criteria; criteria>\n"
                "status · show <id> · accept/reject/work/deliver/block/review/complete/cancel <id> [details]")
    return "Commitment · "+event["type"]+" · "+(event["commitment_id"] or event["event_id"])+"\nСохранено в outbox. Доставка ожидается. Исполнение не разрешено."
