"""AR4b: opt-in, explicit owner DM activity reads only.

Telegram is a delivery provider, not a private-memory sandbox. This is a
separate read route into the existing group-scoped Host journal; never a
route to project controls, CWA, GitHub or admission. No unsolicited sends.
"""
from datetime import datetime,timezone
import sqlite3
import unicodedata

from project_kernel import ALIAS,canonical,require
from project_activity_view import activity_view

LIMIT=3
DENIED_FIELDS=frozenset(("forward_origin","forward_date","forward_from",
    "forward_from_chat","forward_sender_name","is_automatic_forward",
    "external_reply","quote","via_bot","sender_chat","business_connection_id",
    "sender_business_bot","is_from_offline","reply_to_message",
    "message_thread_id","direct_messages_topic"))

STATES={
    "ready":"Работа ещё не начата: следующий шаг доступен.",
    "working":"Работа допущена; известен записанный этап.",
    "waiting":"Ожидание существующего события или ресурса.",
    "blocked":"Есть препятствие для продолжения.",
    "idle":"Нет подходящей новой работы; это не завершение цели.",
    "paused":"Деятельность приостановлена.",
    "stopped":"Новые действия не допущены.",
    "unavailable":"Достоверное состояние недоступно.",
}
CONDITIONS={
    "host_admission":"Допуск следующего шага хостом.",
    "manual_admission":"Отдельный допуск следующего шага владельцем.",
    "existing_child_progress_or_settlement":"Новый подтверждённый этап или завершение уже допущенной работы.",
    "mission_settles":"Фиксация исхода существующей работы.",
    "mission_slot_available":"Освобождение рабочего слота.",
    "planning_settles":"Фиксация результата планирования.",
    "intent_settles":"Уточнение направления.",
    "capacity_available":"Появление доступного ресурса.",
    "capacity_or_direction":"Доступный ресурс или новое направление.",
    "authorized_reconciliation_or_direction":"Разбор ранее наблюдавшегося эффекта либо новое направление.",
    "valid_route_or_direction":"Подходящий защищённый маршрут или новое направление.",
    "valid_evidence_route":"Доступный маршрут проверки.",
    "valid_plan_or_direction":"Допустимый план или новое направление.",
    "bounded_context_or_direction":"Уточнение или сокращение рабочего контекста.",
    "new_valid_work_or_direction":"Появление обоснованной новой работы.",
    "valid_authority_or_capacity":"Действующее разрешение и доступный ресурс.",
    "explicit_authority":"Явное разрешение владельца.",
    "new_explicit_authority":"Новое явное разрешение владельца.",
    "authorized_owner_control":"Разрешённое действие владельца в существующем интерфейсе.",
    "valid_scope_or_direction":"Действительная область проекта.",
    "valid_clock":"Согласованное время хоста.",
    "valid_snapshot":"Достоверный снимок журнала.",
}
STAGES={
    "admitted":"допуск записан, запуск не подтверждён",
    "cognition_reserved":"запрос на осмысление зарезервирован",
    "dispatch_reserved":"назначение исполнителя зарезервировано",
    "worker_bound":"исполнитель привязан, текущий запуск не подтверждён",
    "result_returned":"результат возвращён",
    "assessment_reserved":"оценка зарезервирована",
    "assessment_observed":"оценка зафиксирована",
    "acceptance_pending":"ожидается отдельная проверка принятия",
    "settlement_pending":"ожидается фиксация исхода",
}
ASSESSMENT={
    "unassessed":"оценка не зафиксирована",
    "pending":"оценка не завершена",
    "failed":"оценка не удалась",
    "discarded":"оценка отброшена",
    "interrupted":"оценка прервана",
    "satisfied":"критерии оценены как выполненные",
    "unsatisfied":"есть невыполненные критерии",
    "partial":"критерии выполнены частично",
    "unknown":"соответствие критериям неизвестно",
}


def _clean(value,limit):
    # Keep owner-authored titles/goals as plain text, not commands or markup.
    # Strip control/bidi formatting and bound length before rendering.
    if not isinstance(value,str):
        return "—"
    value=" ".join("".join(" " if unicodedata.category(c).startswith("C")
                         else c for c in value).split())
    return value if len(value)<=limit else value[:limit-1]+"…"


def _selected(discovery,owner,policy,alias):
    kernel=discovery.kernel
    kernel.scope(owner,policy)
    with kernel.transaction() as db:
        db.execute("PRAGMA query_only=ON")
        # Include a previously debited active child even if a newer grant
        # exists. All exact identity and liveness checks remain in AR4a.
        rows=db.execute("""SELECT g.id,p.alias,
            EXISTS(SELECT 1 FROM missions m
              JOIN project_mission_links l ON l.mission_id=m.mission_id
              JOIN project_task_mission_bindings b ON b.mission_id=m.mission_id
              WHERE m.status='active' AND l.objective_id=g.objective_id
                AND b.objective_id=g.objective_id
                AND json_extract(m.grant_body,'$.agency_origin.grant_id')=g.id) AS active
            FROM project_agency_grants g
            JOIN project_objectives o ON o.id=g.objective_id
            JOIN persistent_projects p ON p.id=o.project_id
            JOIN json_each(?) allowed ON allowed.key=p.alias AND allowed.value=p.repository
            WHERE g.owner=? AND g.chat=? AND p.owner=g.owner AND p.chat=g.chat
              AND (? IS NULL OR p.alias=?)
              AND (active OR NOT EXISTS(SELECT 1 FROM project_agency_grants n
                 WHERE n.objective_id=g.objective_id AND n.owner=g.owner
                   AND n.chat=g.chat AND n.seq>g.seq))
            ORDER BY active DESC,g.seq DESC LIMIT ?""",
            (canonical(dict(policy.projects)),owner,policy.chat_id,alias,alias,LIMIT+1)).fetchall()
    return rows[:LIMIT],len(rows)>LIMIT


def _render(v,alias):
    stamp=datetime.fromtimestamp(v["observed_at"],timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines=[_clean(v["project"],80)+" ("+alias+")",
           "Цель: "+_clean(v["objective"],180),
           STATES.get(v["state"],STATES["unavailable"])]
    if v["current_work"]:
        lines.append("Этап: "+STAGES.get(v["current_work"].get("stage"),"неизвестен"))
    r=v["latest_verified_result"]
    if r is not None and r.get("verification")=="passed":
        lines.append("Исторический результат "+_clean(r["head_sha"],12)+": проверки прошли.")
        lines.append("Оценка: "+ASSESSMENT.get(r.get("assessment"),"неизвестно")+".")
        if r.get("acceptance")=="accepted":
            lines.append("Принят хостом как отдельный результат.")
        else:
            lines.append("Результат не принят.")
        lines.append("На момент проверки — отдельная ветка; текущее состояние неизвестно.")
    else:
        lines.append("В доступной истории подтверждённый артефакт не найден.")
    lines.append("Условие продолжения: "+CONDITIONS.get(v["next_condition"],"неизвестно."))
    if v["owner_attention"]=="may_be_needed":
        lines.append("Может потребоваться внимание владельца.")
    lines.append("Снимок: "+stamp)
    return "\n".join(lines)


def handle_private_activity(host,message):
    """Consume only this explicit command; never fall through to a model."""
    raw=message.get("text")
    words=raw.strip().split() if isinstance(raw,str) else []
    if not words or words[0].lower() not in ("/activity",
            "/activity@"+getattr(host,"bot_username","").lower()):
        return False
    if getattr(host.config,"project_private_activity_enabled",False) is not True:
        return True
    sender,chat=message.get("from") or {},message.get("chat") or {}
    owner,mid=sender.get("id"),message.get("message_id")
    if (chat.get("type")!="private" or type(owner) is not int or owner<=0
            or type(chat.get("id")) is not int or chat["id"]!=owner
            or sender.get("is_bot") is not False
            or owner not in host.config.allowed_user_ids
            or owner not in host.config.mission_allowed_user_ids
            or type(mid) is not int or not 0<mid<1<<62
            or DENIED_FIELDS.intersection(message)):
        return True
    if getattr(host.config,"native_activity_contexts",False) is True:
        from native_private_activity import reply_native_activity
        reply_native_activity(host,owner,words)
        return True
    discovery=getattr(host,"project_opportunities",None)
    journal=getattr(host,"events",None)
    if (discovery is None or journal is None or discovery.kernel.journal is not journal
            or discovery.kernel is not getattr(host,"project_kernel",None)
            or journal.agent_id!="bot-"+str(host.bot_id)):
        return True
    generation=host.control.generation()
    policy=host._mission_policy(generation)
    if owner not in policy.owners or policy.chat_id!=host.config.chat_id:
        return True
    try:
        if len(words)>2 or (len(words)==2 and not ALIAS.fullmatch(words[1])):
            reply="Используйте /activity или /activity псевдоним-проекта."
        else:
            alias=words[1] if len(words)==2 else None
            rows,more=_selected(discovery,owner,policy,alias)
            parts=["Личная деятельность — снимки журнала"]
            if host.control.paused:
                parts.append("Деятельность остановлена хостом.")
            for gid,name,_ in rows:
                v=activity_view(discovery,gid,owner=owner,policy=policy,agent_id=journal.agent_id)
                parts.append(_render(v,name))
            if not rows:
                parts.append("Нет доступных записей деятельности для выбранной области.")
            if more:
                parts.append("Показаны не все записи. Уточните проект: /activity псевдоним.")
            reply="\n\n".join(parts)
    except (ValueError,sqlite3.Error,OSError,KeyError,TypeError,AttributeError,OverflowError,RecursionError):
        reply="Достоверное состояние недоступно. Повторите /activity позже."
    if host.control.generation()!=generation:
        reply="Состояние изменилось. Повторите /activity."
    # Recheck the local disclosure switch and exact journal before delivery.
    if (getattr(host.config,"project_private_activity_enabled",False) is not True
            or owner not in host.config.allowed_user_ids
            or owner not in host.config.mission_allowed_user_ids
            or host.events is not journal or host.project_opportunities is not discovery):
        return True
    if len(reply.encode("utf-16-le"))//2>3900:
        reply="Снимок слишком велик. Уточните проект: /activity псевдоним."
    host.api.call("sendMessage",dict(chat_id=owner,text=reply,protect_content=True,
                 link_preview_options={"is_disabled":True}))
    return True
