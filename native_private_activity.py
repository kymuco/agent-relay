"""NCD-03e.3d: bounded Native historical activity view, owner DM only.

Called after the shared private command authentication. Never admits work,
calls models/GitHub, or treats a recorded assessment as acceptance.
"""
from contextlib import closing
from datetime import datetime, timezone
import json
import sqlite3

from agent_events import AssessmentWaits
from native_worker_route import standalone_workers
from project_kernel import ALIAS
from work_ci_reobservation import bind_event, readonly

LIMIT=3
CI_LABELS={
    'passed':'проверки прошли','failed':'проверки не прошли',
    'pending':'проверка не завершена','not_run':'запуск не подтверждён',
    'unavailable':'результат проверки недоступен',
    'not_configured':'проверка не настроена','incomplete':'проверка неполная',
}
GOAL_LABELS={
    'satisfied':'цель достигнута','not_satisfied':'цель не достигнута',
    'uncertain':'достижение цели неизвестно',
}


def _source(host,owner):
    workers=standalone_workers(host)
    waits=getattr(host,'_assessment_waits',None)
    journal=getattr(host,'events',None)
    config=host.config
    if (workers is None or type(waits) is not AssessmentWaits or journal is None
            or waits.journal is not journal or journal.agent_id!='bot-'+str(host.bot_id)
            or getattr(config,'project_private_activity_enabled',False) is not True
            or getattr(config,'native_activity_contexts',False) is not True
            or getattr(config,'native_goal_assess',False) is not True
            or getattr(config,'native_ci_wait',False) is not True
            or config.work_ci_verify is not True
            or owner not in workers.owners or owner not in config.allowed_user_ids
            or owner not in config.work_allowed_user_ids
            or owner not in config.mission_allowed_user_ids
            or host._shutdown.is_set()):
        return None
    projects={alias:repo for alias,repo in workers.projects.items()
              if ALIAS.fullmatch(alias) and workers.allowed(host,alias,repo)}
    return workers,waits,journal,projects,config.chat_id


def _read(host,owner,source,alias):
    _,waits,journal,projects,chat=source
    with closing(readonly(journal.path.absolute())) as db,db:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        journal._check_identity(db)
        tables={row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'assessment_waits','assessment_polls','assessment_contexts'}<=tables:
            return [],False
        rows=db.execute("""SELECT w.binding,p.project,w.generation,p.attempts
            FROM assessment_polls p JOIN assessment_waits w USING(event_id)
            JOIN assessment_contexts c USING(event_id)
            JOIN json_each(?) allowed ON allowed.key=p.project
                AND allowed.value=json_extract(w.binding,'$.repository')
            WHERE p.owner_id=? AND p.chat_id=?
                AND (? IS NULL OR p.project=?)
            ORDER BY json_extract(w.binding,'$.work_id') DESC LIMIT ?""",
            (json.dumps(projects),owner,chat,alias,alias,LIMIT+1)).fetchall()
        records=[]
        for raw,project,generation,attempts in rows[:LIMIT]:
            binding=json.loads(raw)
            expected=bind_event(db,journal.agent_id,binding['work_id'],
                                binding['repository'],binding['commit_sha'])
            if raw!=json.dumps(expected,sort_keys=True):
                raise ValueError('native_private_binding')
            event=json.loads(db.execute('SELECT body FROM events WHERE event_id=?',
                                       (binding['event_id'],)).fetchone()[0])
            if event['payload']['project']!=project:
                raise ValueError('native_private_project')
            row=waits._row(db,binding)
            stored=waits._context_row(db,binding)
            if row is None or stored is None or row['generation']!=generation:
                raise ValueError('native_private_context')
            claim=dict(row,context=stored[0],owner_id=owner,chat_id=chat,project=project)
            # This reuses the original admission/context/snapshot fence.
            if not host._native_goal_assessment_scope(claim):
                raise ValueError('native_private_scope')
            result=waits.project_assessment(db,binding)
            if result is None or type(attempts) is not int or not 0<=attempts<=8:
                raise ValueError('native_private_projection')
            records.append((claim,result,attempts,event['occurred_at']))
        return records,len(rows)>LIMIT


def _render(record,generation,paused,repair_enabled):
    claim,result,attempts,stamp=record
    ci=claim['ci']
    report=result['report']
    phase=result['phase']
    successor=result.get('successor')
    child=False
    repair_status=None
    if successor is not None:
        receipt=successor['result']
        closure=successor.get('closure')
        if closure is not None:
            child=True
            ci=closure['ci']
            report=closure['report']
            phase=closure['phase']
        else:
            report=None
            repair_status=receipt['status'] if receipt is not None else 'unknown'
            phase='repair_result'
    if paused or claim['generation']!=generation:
        state='Деятельность остановлена: новые действия не разрешены.'
    elif child and not repair_enabled:
        state='Автоматическое продолжение отключено.'
    elif phase=='waiting' and not child and attempts>=8:
        state='Лимит наблюдений исчерпан; нужна отдельная проверка.'
    elif phase=='waiting':
        state='Ожидание проверки исправления.' if child else 'Ожидание проверки исходного результата.'
        if ci and ci.get('unavailable_reason')=='rate_limit_exhausted':
            state+=' GitHub ограничил частоту запросов.'
    elif phase=='ready':
        state='Проверка сохранена; ожидается оценка модели.'
    elif phase=='returned':
        state='Оценка модели сохранена.'
    elif phase=='unknown':
        state='Исход оценки неизвестен; автоматического повтора нет.'
    elif phase=='revoked':
        state='Деятельность остановлена: разрешение отозвано.'
    elif phase=='exhausted':
        state='Автоматическое наблюдение завершено; нужна отдельная проверка.'
    elif phase=='repair_result':
        state={
            'unknown':'Исход исправления неизвестен; автоматического повтора нет.',
            'unverified':'Исправление не подтверждено; требуется проверка.',
            'no_change':'Новый коммит не получен.',
            'not_dispatched':'Исправление не отправлено.',
            'verified_commit':'Коммит исправления сохранён; оценка не зафиксирована.',
        }.get(repair_status,'Исход исправления неизвестен.')
    else:
        state='Достоверное состояние недоступно.'
    lines=[claim['project'],state]
    if ci is not None:
        lines.append('Последний записанный CI: '+CI_LABELS[ci['status']]+'.')
    if report is not None:
        lines.append('Оценка модели: '+GOAL_LABELS[report['goal_state']]+'.')
        if (report.get('next_step') or {}).get('decision')=='ask_owner':
            lines.append('Может потребоваться внимание владельца.')
    lines.append('Результат не принят этим просмотром; текущее состояние неизвестно.')
    time=datetime.fromisoformat(stamp)
    if time.utcoffset() is None:
        raise ValueError('native_private_time')
    lines.append('Исходная запись: '+time.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M UTC'))
    return '\n'.join(lines)


def reply_native_activity(host,owner,words):
    """Internal delivery after shared DM authentication, no alternate entrypoint."""
    source=_source(host,owner)
    if source is None:
        return
    generation=host.control.generation()
    paused=host.control.paused
    repair_enabled=getattr(host.config,'native_successor',False) is True
    records=[]
    try:
        if len(words)>2 or (len(words)==2 and not ALIAS.fullmatch(words[1])):
            reply='Используйте /activity или /activity псевдоним-проекта.'
        else:
            alias=words[1] if len(words)==2 else None
            records,more=_read(host,owner,source,alias)
            parts=['Личная деятельность — снимки журнала']
            if paused:
                parts.append('Деятельность остановлена хостом.')
            parts.extend(_render(r,generation,paused,repair_enabled) for r in records)
            if not records:
                parts.append('Нет доступных записей деятельности для выбранной области.')
            if more:
                parts.append('Показаны не все записи. Уточните проект: /activity псевдоним.')
            reply='\n\n'.join(parts)
    except (ValueError,sqlite3.Error,OSError,KeyError,TypeError,AttributeError,OverflowError,RecursionError):
        reply='Достоверное состояние недоступно. Повторите /activity позже.'
        records=[]
    # Recheck the source/recipient and original scope immediately before
    # delivery. No network operation is performed inside the read transaction.
    if _source(host,owner)!=source:
        return
    if any(not host._native_goal_assessment_scope(r[0]) for r in records):
        return
    if (host.control.generation()!=generation or host.control.paused!=paused
            or (getattr(host.config,'native_successor',False) is True)!=repair_enabled):
        reply='Состояние изменилось. Повторите /activity.'
    if len(reply.encode('utf-16-le'))//2>3900:
        reply='Снимок слишком велик. Уточните проект: /activity псевдоним.'
    host.api.call('sendMessage',dict(chat_id=owner,text=reply,protect_content=True,
                 link_preview_options={'is_disabled':True}))
