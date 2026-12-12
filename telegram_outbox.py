"""AR4d.3a: durable plain-text reply delivery records.

No network or model calls here. Host must hold the named profile lease,
enforce its actual route/permissions, and check ControlState immediately
before dispatch. Queued means no send reserved; claimed means the effect
may have happened. Unknown is never automatically retried.
"""
import time
import uuid

from agent_control import ControlState
from telegram_inbox import Inbox, digest, positive, require


MAX_AGE = 900


def validate_text(text):
    require(type(text) is str and bool(text.strip()) and "\x00" not in text,
            "outbox_text")
    try:
        require(len(text.encode("utf-16-le")) <= 8192, "outbox_text")
    except UnicodeError:
        raise ValueError("outbox_text") from None


class Outbox:
    """One immutable response per claimed inbox source; local facts only.

    Call recover only with an exclusive profile lease and no active sender.
    A queued answer can survive a process restart; its original generation,
    route, owner and age still apply. Unknown/stale answers remain available
    for local reconciliation, consuming capacity until a future explicit
    retention/discard policy is implemented. No secure erasure is promised.
    """

    def __init__(self, inbox, *, capacity=128, clock=lambda: int(time.time())):
        require(type(inbox) is Inbox and type(capacity) is int
                and 1 <= capacity <= 1024 and callable(clock), "outbox_scope")
        self.inbox = inbox
        self.capacity = capacity
        self.clock = clock
        self._session = uuid.uuid4().hex
        with inbox._tx(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS telegram_outbox_v1(
                update_id INTEGER PRIMARY KEY REFERENCES telegram_inbox_v1(update_id),
                chat_id INTEGER NOT NULL, owner INTEGER NOT NULL,
                message_id INTEGER NOT NULL, generation INTEGER NOT NULL,
                source_sha256 TEXT NOT NULL, reply_sha256 TEXT NOT NULL,
                created_at INTEGER NOT NULL, text TEXT,
                state TEXT NOT NULL CHECK(state IN
                    ('queued','claimed','delivered','unknown','stale')),
                claim_session TEXT, remote_message_id INTEGER,
                UNIQUE(chat_id,remote_message_id),
                CHECK((state='delivered' AND remote_message_id IS NOT NULL AND text IS NULL)
                   OR (state!='delivered' AND remote_message_id IS NULL AND text IS NOT NULL)))""")

    def _now(self):
        now = self.clock()
        require(positive(now), "outbox_clock")
        return now

    def _row(self, db, uid, owner):
        return db.execute("""SELECT * FROM telegram_outbox_v1
            WHERE update_id=? AND owner=? AND chat_id=?""",
            (uid, owner, self.inbox.chat_id)).fetchone()

    def _view(self, row, *, payload=False):
        out = {key: row[key] for key in ("update_id", "owner", "chat_id",
            "message_id", "generation", "source_sha256", "reply_sha256",
            "created_at", "state", "remote_message_id")}
        out.update(bot_id=self.inbox.bot_id, execution_authorized=False)
        if payload:
            out["text"] = row["text"]
        return out

    def _fingerprint(self, source, text):
        return digest({**{key: source[key] for key in ("update_id", "owner",
            "chat_id", "message_id", "generation", "source_sha256")},
            "bot_id": self.inbox.bot_id, "text": text})

    def _validate_source(self, db, row):
        source = self.inbox._row(db, row["update_id"], row["owner"])
        keys = ("update_id", "owner", "chat_id", "message_id",
                "generation", "source_sha256")
        require(source is not None and source["state"] in
                ("claimed", "handled", "unknown")
                and all(source[key] == row[key] for key in keys),
                "outbox_source_changed")
        validate_text(row["text"])
        require(self._fingerprint(source, row["text"]) == row["reply_sha256"],
                "outbox_reply_changed")
        return source

    def _fresh(self, row, now):
        return row["created_at"] <= now <= row["created_at"] + MAX_AGE

    def enqueue(self, update_id, *, owner, text, control, source_update=None):
        """Persist the answer before any Telegram request. No new authority."""
        self.inbox._owner(owner)
        require(positive(update_id) and type(control) is ControlState, "outbox_enqueue")
        validate_text(text)
        generation = control.generation()

        def save():
            with self.inbox._tx(write=True) as db:
                source = self.inbox._row(db, update_id, owner)
                require(source is not None and source["state"] == "claimed"
                        and source["session"] == self.inbox._session
                        and source["generation"] == generation, "outbox_source")
                if source_update is not None:
                    body, sha256 = self.inbox._envelope(source_update)
                    envelope = db.execute("""SELECT body,source_sha256
                        FROM telegram_inbox_envelopes_v1 WHERE update_id=?""",
                        (update_id,)).fetchone()
                    require(envelope is not None and tuple(envelope) == (body, sha256),
                            "outbox_source_envelope")
                sha = self._fingerprint(source, text)
                old = self._row(db, update_id, owner)
                if old is not None:
                    require(old["reply_sha256"] == sha
                            and old["source_sha256"] == source["source_sha256"],
                            "outbox_conflict")
                    return self._view(old)
                now = self._now()
                require(source["received_at"] <= now, "outbox_clock")
                if db.execute("""SELECT count(*) FROM telegram_outbox_v1
                        WHERE state!='delivered'""").fetchone()[0] >= self.capacity:
                    raise OverflowError("outbox_capacity")
                db.execute("""INSERT INTO telegram_outbox_v1
                    (update_id,chat_id,owner,message_id,generation,source_sha256,
                     reply_sha256,created_at,text,state)
                    VALUES (?,?,?,?,?,?,?,?,?,'queued')""",
                    (update_id, self.inbox.chat_id, owner, source["message_id"],
                     generation, source["source_sha256"], sha, now, text))
                return self._view(self._row(db, update_id, owner))
        saved = control.admit(generation, save)
        require(saved is not None, "outbox_not_permitted")
        return saved

    def get(self, update_id, *, owner):
        self.inbox._owner(owner)
        require(positive(update_id), "outbox_update")
        with self.inbox._tx() as db:
            row = self._row(db, update_id, owner)
            return self._view(row, payload=True) if row is not None else None

    def saved_replies(self, *, owner):
        """Bounded metadata only, in the current owner and group scope."""
        self.inbox._owner(owner)
        with self.inbox._tx() as db:
            db.execute("PRAGMA query_only=ON")
            rows = db.execute("""SELECT * FROM telegram_outbox_v1
                WHERE chat_id=? AND owner=? AND state IN ('unknown','stale')
                ORDER BY update_id DESC LIMIT 5""", (self.inbox.chat_id, owner)).fetchall()
            for row in rows:
                self._validate_source(db, row)
            return [self._view(row) for row in rows]

    def saved_reply(self, update_id, *, owner):
        """Inspect verified saved text without changing delivery or authority."""
        self.inbox._owner(owner)
        require(positive(update_id), "outbox_update")
        with self.inbox._tx() as db:
            db.execute("PRAGMA query_only=ON")
            row = self._row(db, update_id, owner)
            if row is None or row["state"] not in ("unknown", "stale"):
                return None
            self._validate_source(db, row)
            return self._view(row, payload=True)

    def claim(self, update_id, *, owner, control):
        """Reserve one send only, without holding locks across network I/O."""
        self.inbox._owner(owner)
        require(positive(update_id) and type(control) is ControlState, "outbox_claim")
        generation = control.generation()

        def reserve():
            with self.inbox._tx(write=True) as db:
                row = self._row(db, update_id, owner)
                if row is None or row["state"] != "queued":
                    return None
                if row["generation"] != generation or not self._fresh(row, self._now()):
                    db.execute("""UPDATE telegram_outbox_v1 SET state='stale'
                        WHERE update_id=? AND state='queued'""", (update_id,))
                    return None
                self._validate_source(db, row)
                require(db.execute("""UPDATE telegram_outbox_v1
                    SET state='claimed',claim_session=? WHERE update_id=? AND state='queued'""",
                    (self._session, update_id)).rowcount == 1, "outbox_claim_conflict")
                result = self._view(self._row(db, update_id, owner))
                result["payload"] = {
                    "chat_id": self.inbox.chat_id, "text": row["text"],
                    "reply_parameters": {"message_id": row["message_id"],
                                         "allow_sending_without_reply": True},
                    "link_preview_options": {"is_disabled": True}}
                return result
        return control.admit(generation, reserve)

    def has_capacity(self):
        with self.inbox._tx() as db:
            return db.execute("""SELECT count(*) FROM telegram_outbox_v1
                WHERE state!='delivered'""").fetchone()[0] < self.capacity

    def next_claim(self, *, control):
        """Select a persisted answer only after local input handling settles."""
        require(type(control) is ControlState, "outbox_control")
        generation = control.generation()
        if control.paused:
            return None
        owners = sorted(self.inbox.owners)
        marks = ",".join("?" for _ in owners)
        scope = "chat_id=? AND owner IN (" + marks + ")"
        params = (self.inbox.chat_id, *owners)
        stale = ("state='queued' AND " + scope
                 + " AND (generation<>? OR created_at>? OR created_at<?)")
        now = self._now()
        with self.inbox._tx() as db:
            expired = db.execute("SELECT 1 FROM telegram_outbox_v1 WHERE "
                + stale + " LIMIT 1", (*params,generation,now,now-MAX_AGE)).fetchone()
        if expired:
            with self.inbox._tx(write=True) as db:
                db.execute("UPDATE telegram_outbox_v1 SET state='stale' WHERE "
                    + stale, (*params,generation,now,now-MAX_AGE))
        with self.inbox._tx() as db:
            row = db.execute("""SELECT o.update_id,o.owner FROM telegram_outbox_v1 o
                JOIN telegram_inbox_v1 i ON i.update_id=o.update_id
                WHERE o.state='queued' AND o.chat_id=? AND o.owner IN ("""
                + marks + """) AND o.generation=?
                AND i.state IN ('handled','unknown')
                ORDER BY o.update_id LIMIT 1""", (*params,generation)).fetchone()
        if row is None:
            return None
        return self.claim(row["update_id"], owner=row["owner"], control=control)

    def finish(self, update_id, *, owner, response):
        """Record exact provider response or uncertainty, not task acceptance.

        Observing a matching acknowledgement is not independent observation
        that a human read the message. Late ACK after /stop remains a fact.
        """
        self.inbox._owner(owner)
        require(positive(update_id), "outbox_finish")
        with self.inbox._tx(write=True) as db:
            row = self._row(db, update_id, owner)
            require(row is not None and row["state"] == "claimed"
                    and row["claim_session"] == self._session, "outbox_finish_conflict")
            self._validate_source(db, row)
            reply_id = None
            if type(response) is dict:
                sender, chat = response.get("from"), response.get("chat")
                remote = response.get("message_id")
                if (type(sender) is dict and type(sender.get("id")) is int
                        and sender["id"] == self.inbox.bot_id and sender.get("is_bot") is True
                        and type(chat) is dict and type(chat.get("id")) is int
                        and chat["id"] == self.inbox.chat_id
                        and chat.get("type") in ("group", "supergroup")
                        and response.get("text") == row["text"]
                        and positive(remote) and remote != row["message_id"]
                        and db.execute("""SELECT 1 FROM telegram_outbox_v1
                            WHERE chat_id=? AND remote_message_id=?""",
                            (self.inbox.chat_id, remote)).fetchone() is None):
                    reply_id = remote
            db.execute("""UPDATE telegram_outbox_v1
                SET state=?,remote_message_id=?,text=? WHERE update_id=?""",
                ("delivered" if reply_id is not None else "unknown", reply_id,
                 None if reply_id is not None else row["text"], update_id))

    def recover(self):
        """No replay of an interrupted delivery claim, even on same generation."""
        with self.inbox._tx(write=True) as db:
            db.execute("""UPDATE telegram_outbox_v1 SET state='unknown'
                WHERE state='claimed' AND claim_session<>?""", (self._session,))
            now = self._now()
            db.execute("""UPDATE telegram_outbox_v1 SET state='stale'
                WHERE state='queued' AND (created_at>? OR created_at<?)""",
                (now, now-MAX_AGE))
