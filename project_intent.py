"""NA-09.2: local durable human-intent receipt and advisory classification.

No interpretation is an applied project change or permission to execute.
Explicit Telegram source only; all state changes are local metadata.
"""
import json
import uuid
from project_kernel import ALIAS, canonical, clean, ident, require

KINDS=frozenset(("observation","preference","idea","requirement","direction",
                 "prohibition","assignment","unclear"))
MAX_RAW=4096
LIMIT=10
# Only explicit validation failures can consume an invalid message.
# Identity or database corruption must not be mistaken for a rejection.
REJECTIONS=frozenset(("project_owner","project_identity","project_not_found",
    "project_scope_changed","project_text","intent_source","intent_raw",
    "intent_source_conflict","intent_alias","intent_body","intent_kind",
    "intent_not_found","intent_already_classified","intent_cursor","intent_syntax"))


class IntentInbox:
    def __init__(self,kernel):
        self.kernel=kernel
        with kernel.transaction(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS project_intent_sources(
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                chat INTEGER NOT NULL,message_id INTEGER NOT NULL,update_id INTEGER NOT NULL,
                owner INTEGER NOT NULL,raw TEXT NOT NULL,kind TEXT NOT NULL,
                result_id TEXT NOT NULL,received_at INTEGER NOT NULL,
                UNIQUE(chat,message_id),UNIQUE(update_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS project_intents(
                id TEXT PRIMARY KEY,project_id TEXT NOT NULL REFERENCES persistent_projects(id),
                source_seq INTEGER NOT NULL UNIQUE REFERENCES project_intent_sources(seq),
                body TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS project_intent_interpretations(
                intent_id TEXT PRIMARY KEY REFERENCES project_intents(id),
                source_seq INTEGER NOT NULL UNIQUE REFERENCES project_intent_sources(seq),
                kind TEXT NOT NULL,summary TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS project_intent_cognition(
                intent_id TEXT PRIMARY KEY REFERENCES project_intents(id),
                claim_body TEXT NOT NULL, state TEXT NOT NULL,
                decision TEXT, conversation_id TEXT UNIQUE,
                ended_at INTEGER)""")

    def _source(self,owner,policy,message_id,update_id,raw,kind,result_id,apply):
        self.kernel.scope(owner,policy)
        require(type(message_id) is int and 0<message_id<1<<62
                and type(update_id) is int and 0<=update_id<1<<62,"intent_source")
        require(isinstance(raw,str) and 1<=len(raw)<=MAX_RAW
                and not any(ord(c)<32 and c not in "\n\r\t" for c in raw),"intent_raw")
        with self.kernel.transaction(write=True) as db:
            prior=db.execute("""SELECT chat,message_id,update_id,owner,raw,kind,result_id
                FROM project_intent_sources WHERE (chat=? AND message_id=?) OR update_id=?""",
                (policy.chat_id,message_id,update_id)).fetchall()
            if prior:
                require(len(prior)==1 and prior[0][:6]==(policy.chat_id,message_id,update_id,owner,raw,kind),
                        "intent_source_conflict")
                return prior[0][6]
            seq=db.execute("""INSERT INTO project_intent_sources
                (chat,message_id,update_id,owner,raw,kind,result_id,received_at)
                VALUES (?,?,?,?,?,?,?,?)""",(policy.chat_id,message_id,update_id,owner,raw,kind,
                    result_id,int(self.kernel.clock()))).lastrowid
            apply(db,seq)
            return result_id

    def _project(self,db,alias,owner,policy,*,writable):
        require(isinstance(alias,str) and ALIAS.fullmatch(alias),"intent_alias")
        row=db.execute("SELECT id FROM persistent_projects WHERE owner=? AND chat=? AND alias=?",
            (owner,policy.chat_id,alias)).fetchone()
        require(row is not None,"project_not_found")
        return self.kernel.project(db,row[0],owner,policy,writable=writable)

    def receive(self,alias,body,*,raw,owner,policy,message_id,update_id):
        require(isinstance(body,str) and 1<=len(body.strip())<=MAX_RAW,"intent_body")
        iid=uuid.uuid4().hex
        def apply(db,seq):
            p=self._project(db,alias,owner,policy,writable=True)
            db.execute("INSERT INTO project_intents VALUES (?,?,?,?)",(iid,p["id"],seq,body))
        return self._source(owner,policy,message_id,update_id,raw,"received",iid,apply)

    def classify(self,iid,kind,summary,*,raw,owner,policy,message_id,update_id):
        iid=ident(iid)
        require(kind in KINDS,"intent_kind")
        summary=clean(summary,1200)
        def apply(db,seq):
            row=db.execute("SELECT project_id FROM project_intents WHERE id=?",(iid,)).fetchone()
            require(row is not None,"intent_not_found")
            self.kernel.project(db,row[0],owner,policy,writable=True)
            require(not db.execute("SELECT 1 FROM project_intent_interpretations WHERE intent_id=?",
                (iid,)).fetchone(),"intent_already_classified")
            db.execute("INSERT INTO project_intent_interpretations VALUES (?,?,?,?)",(iid,seq,kind,summary))
        return self._source(owner,policy,message_id,update_id,raw,"classified",iid,apply)

    def _view(self,db,iid,owner,policy):
        row=db.execute("""SELECT i.project_id,i.body,s.raw,s.message_id,s.update_id,
            s.received_at,c.kind,c.summary,c.source_seq
            FROM project_intents i JOIN project_intent_sources s ON s.seq=i.source_seq
            LEFT JOIN project_intent_interpretations c ON c.intent_id=i.id WHERE i.id=?""",
            (ident(iid),)).fetchone()
        require(row is not None,"intent_not_found")
        p=self.kernel.project(db,row[0],owner,policy)
        attempt=db.execute("SELECT state,decision FROM project_intent_cognition WHERE intent_id=?",(iid,)).fetchone()
        proposal=json.loads(attempt[1]) if attempt and attempt[0]=="observed" else None
        applications=[]
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_steering_events'").fetchone():
            applications=[dict(objective_id=o,revision=r) for o,r in db.execute(
                "SELECT objective_id,revision FROM project_steering_events WHERE intent_id=? AND kind='apply' ORDER BY objective_id",(iid,))]
        return dict(id=iid,project_id=p["id"],alias=p["alias"],scope_current=p["scope_current"],
            body=row[1],raw=row[2],message_id=row[3],update_id=row[4],received_at=row[5],
            state="classified" if row[8] is not None else "proposed" if proposal else "received",
            interpretation=None if row[8] is None else dict(kind=row[6],summary=row[7],
                source_seq=row[8],source="owner"),
            model_proposal=proposal,cognition_state=attempt[0] if attempt else "not_claimed",
            applied=bool(applications),applications=applications)

    def show(self,iid,*,owner,policy):
        self.kernel.scope(owner,policy)
        with self.kernel.transaction() as db:
            return self._view(db,iid,owner,policy)

    def list(self,alias,*,owner,policy,before=None):
        self.kernel.scope(owner,policy)
        require(before is None or type(before) is int and before>0,"intent_cursor")
        with self.kernel.transaction() as db:
            p=self._project(db,alias,owner,policy,writable=False)
            count=db.execute("SELECT count(*) FROM project_intents WHERE project_id=?",(p["id"],)).fetchone()[0]
            rows=db.execute("""SELECT id,source_seq FROM project_intents
                WHERE project_id=? AND (? IS NULL OR source_seq<?)
                ORDER BY source_seq DESC LIMIT ?""",(p["id"],before,before,LIMIT+1)).fetchall()
            return dict(total=count,items=[self._view(db,iid,owner,policy) for iid,_ in rows[:LIMIT]],
                next_before=rows[LIMIT-1][1] if len(rows)>LIMIT else None)


def command(inbox,raw,*,owner,policy,message_id,update_id):
    parts=raw.split(maxsplit=1)
    arg=parts[1] if len(parts)==2 else ""
    args=dict(owner=owner,policy=policy)
    source=dict(**args,message_id=message_id,update_id=update_id,raw=raw)
    head,sep,tail=arg.partition("|")
    words=head.split()
    if (len(words)==1 and words[0]=="help" and not sep) or not arg:
        return ("Intent Inbox (metadata only)\n"
            "PROJECT_ALIAS | text\nlist PROJECT_ALIAS [before]\nshow INTENT_ID\n"
            "classify INTENT_ID KIND | summary")
    if words and words[0]=="list" and not sep:
        require(len(words) in (2,3),"intent_syntax")
        if len(words)==3:
            require(words[2].isascii() and words[2].isdigit() and len(words[2])<=18,"intent_cursor")
        v=inbox.list(words[1],before=int(words[2]) if len(words)==3 else None,**args)
        lines=[f'Intents · {len(v["items"])}/{v["total"]}']
        lines.extend(f'{i["id"]} · {i["state"]} · {i["body"][:180]}' for i in v["items"])
        if v["next_before"] is not None:
            lines.append("Next before: "+str(v["next_before"]))
        return "\n".join(lines)
    if words and words[0]=="show" and not sep:
        require(len(words)==2,"intent_syntax")
        v=inbox.show(words[1],**args)
        c=v["interpretation"]
        p=v["model_proposal"]
        return (v["id"]+" · "+v["alias"]+" · "+v["state"]+"\n"
            +"Cognition: "+v["cognition_state"]+"\n"
            +(c["kind"]+" · "+c["summary"]+" (owner)\n" if c else "")
            +(p["kind"]+" · "+p["summary"]+" (model proposal, advisory)\n" if p else "")
            +("Applied to "+str(len(v["applications"]))+" objective(s); no execution\n" if v["applied"]
              else "Not applied; no execution\n")+v["body"][:1600])
    if words and words[0]=="classify" and sep and len(words)==3:
        iid=inbox.classify(words[1],words[2],tail,**source)
        return "Interpretation recorded · "+iid+" · not applied; no execution"
    require(sep and len(words)==1,"intent_syntax")
    iid=inbox.receive(words[0],tail,**source)
    return "Intent saved · "+iid+" · not interpreted or applied; no execution"
