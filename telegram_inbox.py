"""AR4d.2a: local scoped receipts, not execution authority.

Construct/recover only under the named profile's exclusive Host lease.
No network calls, Telegram cursor changes, worker dispatch or automatic
historical replay. This module is not wired into Host yet.
"""
from contextlib import closing, contextmanager
import hashlib
import json
import re
import sqlite3
import time
import uuid

from agent_control import ControlState
from agent_events import EventJournal


MAX_AGE = 900
MAX_TEXT = 4096
MAX_ENVELOPE_BYTES = 32768
MESSAGE_FIELDS = frozenset(("message_id", "date", "chat", "from", "text", "entities"))


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def positive(value):
    return type(value) is int and 0 < value < 1 << 62


def generation_valid(value):
    return type(value) is int and 0 <= value < 1 << 62


def digest(source):
    return hashlib.sha256(json.dumps(source, sort_keys=True, ensure_ascii=False,
        separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


class Inbox:
    """Immutable source receipt and session-bound, single-use handling claim.

    The caller must enforce its actual current Host scope, lease, generation,
    routing and worker admission; a claim permits no external side effect.
    A new instance never claims an old session's received rows. Recovery
    marks interrupted claims unknown, never pending. Payload redaction is
    logical deletion, not cryptographic erasure of database history/backups.
    """

    def __init__(self, journal, *, bot_id, bot_username, chat_id, owners,
                 capacity=128, clock=lambda: int(time.time())):
        require(type(journal) is EventJournal and positive(bot_id)
                and journal.agent_id == "bot-" + str(bot_id), "inbox_profile")
        require(type(bot_username) is str
                and re.fullmatch(r"[A-Za-z0-9_]{1,32}", bot_username) is not None
                and type(chat_id) is int and -(1 << 62) < chat_id < 0
                and type(owners) is frozenset and bool(owners)
                and all(positive(owner) for owner in owners)
                and type(capacity) is int and 1 <= capacity <= 1024
                and callable(clock), "inbox_scope")
        self.journal = journal
        self.bot_id = bot_id
        self.chat_id = chat_id
        self.owners = owners
        self.capacity = capacity
        self.clock = clock
        self._address = re.compile(r"^\s*@" + re.escape(bot_username)
            + r"(?=[\s,:])", re.IGNORECASE)
        self._session = uuid.uuid4().hex
        with self._tx(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS telegram_inbox_v1(
                update_id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL,
                owner INTEGER NOT NULL, message_id INTEGER NOT NULL,
                message_date INTEGER NOT NULL, generation INTEGER NOT NULL,
                received_at INTEGER NOT NULL, session TEXT NOT NULL,
                source_sha256 TEXT NOT NULL, text TEXT,
                state TEXT NOT NULL CHECK(state IN
                    ('received','claimed','handled','unknown','stale')),
                UNIQUE(chat_id,message_id),
                CHECK((state IN ('received','claimed') AND text IS NOT NULL)
                   OR (state IN ('handled','unknown','stale') AND text IS NULL)))""")
            # Separate table keeps pre-envelope receipts readable but unable
            # to gain a new dispatchable source on replay/migration.
            db.execute("""CREATE TABLE IF NOT EXISTS telegram_inbox_envelopes_v1(
                update_id INTEGER PRIMARY KEY REFERENCES telegram_inbox_v1(update_id),
                source_sha256 TEXT NOT NULL, body TEXT)""")

    @contextmanager
    def _tx(self, *, write=False):
        require(not self.journal.path.is_symlink(), "inbox_journal_path")
        with closing(self.journal._connect()) as db, db:
            require(db.execute("PRAGMA synchronous").fetchone()[0] >= 2
                    and db.execute("PRAGMA journal_mode").fetchone()[0] in
                    ("delete", "truncate", "persist", "wal"), "inbox_durability")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            self.journal._check_identity(db)
            db.row_factory = sqlite3.Row
            yield db

    def _now(self):
        now = self.clock()
        require(positive(now), "inbox_clock")
        return now

    def _owner(self, owner):
        require(positive(owner) and owner in self.owners, "inbox_owner")

    @staticmethod
    def _fresh(date, received, now):
        return date <= received <= now and now - date <= MAX_AGE

    def _project(self, update):
        require(type(update) is dict and set(update) == {"update_id", "message"}
                and positive(update["update_id"]), "inbox_update")
        message = update["message"]
        require(type(message) is dict and set(message) <= MESSAGE_FIELDS
                and positive(message.get("message_id"))
                and positive(message.get("date")), "inbox_message")
        sender, chat = message.get("from"), message.get("chat")
        require(type(sender) is dict and sender.get("is_bot") is False
                and type(chat) is dict and type(chat.get("id")) is int
                and chat["id"] == self.chat_id
                and chat.get("type") in ("group", "supergroup"), "inbox_source")
        owner = sender.get("id")
        self._owner(owner)
        text = message.get("text")
        require(type(text) is str and 0 < len(text) <= MAX_TEXT
                and "\x00" not in text, "inbox_text")
        address = self._address.match(text)
        require(address is not None and bool(text[address.end():].strip(" \t\r\n,:")),
                "inbox_address")
        try:
            encoded = text.encode("utf-8")
        except UnicodeError:
            raise ValueError("inbox_text") from None
        require(len(encoded) <= MAX_TEXT * 4, "inbox_text")
        return dict(bot_id=self.bot_id, update_id=update["update_id"],
            chat_id=self.chat_id, owner=owner, message_id=message["message_id"],
            message_date=message["date"], text=text)

    @staticmethod
    def _envelope(update):
        try:
            body = json.dumps(update, sort_keys=True, ensure_ascii=False,
                              separators=(",", ":"), allow_nan=False)
            raw = body.encode("utf-8")
            require(len(raw) <= MAX_ENVELOPE_BYTES and json.loads(body) == update,
                    "inbox_envelope")
        except (TypeError, ValueError, UnicodeError, OverflowError, RecursionError):
            raise ValueError("inbox_envelope") from None
        return body, hashlib.sha256(raw).hexdigest()

    def accepts(self, update):
        """Pure scope check; storage failures must not fall back to legacy."""
        try:
            self._project(update)
            self._envelope(update)
        except ValueError:
            return False
        return True

    @staticmethod
    def _redact_envelopes(db):
        db.execute("""UPDATE telegram_inbox_envelopes_v1 SET body=NULL
            WHERE body IS NOT NULL AND update_id IN
            (SELECT update_id FROM telegram_inbox_v1
             WHERE state IN ('handled','unknown','stale'))""")

    def _view(self, row, *, payload=False):
        out = {k: row[k] for k in ("update_id", "chat_id", "owner", "message_id",
            "message_date", "generation", "received_at", "source_sha256", "state")}
        out.update(bot_id=self.bot_id, execution_authorized=False)
        if payload:
            out["text"] = row["text"]
        return out

    def _row(self, db, update_id, owner):
        return db.execute("""SELECT * FROM telegram_inbox_v1
            WHERE update_id=? AND chat_id=? AND owner=?""",
            (update_id, self.chat_id, owner)).fetchone()

    def receive(self, update, *, generation, historical=False):
        """Record exact source before cursor; historical is never runnable."""
        require(generation_valid(generation) and type(historical) is bool, "inbox_generation")
        source = self._project(update)
        fingerprint = digest(source)
        envelope, envelope_sha = self._envelope(update)
        uid, mid, owner = source["update_id"], source["message_id"], source["owner"]
        with self._tx(write=True) as db:
            old = db.execute("""SELECT * FROM telegram_inbox_v1
                WHERE update_id=? OR (chat_id=? AND message_id=?)""",
                (uid, self.chat_id, mid)).fetchall()
            if old:
                require(len(old) == 1 and old[0]["update_id"] == uid
                        and old[0]["source_sha256"] == fingerprint,
                        "inbox_source_conflict")
                prior = db.execute("""SELECT source_sha256 FROM telegram_inbox_envelopes_v1
                    WHERE update_id=?""", (uid,)).fetchone()
                require((prior is not None and prior[0] == envelope_sha)
                        or (prior is None and old[0]["session"] != self._session),
                        "inbox_envelope_conflict")
                return self._view(old[0])
            now = self._now()
            fresh = self._fresh(source["message_date"], now, now)
            if fresh and db.execute("""SELECT count(*) FROM telegram_inbox_v1
                    WHERE state IN ('received','claimed')""").fetchone()[0] >= self.capacity:
                raise OverflowError("inbox_capacity")
            db.execute("""INSERT INTO telegram_inbox_v1
                (update_id,chat_id,owner,message_id,message_date,generation,
                 received_at,session,source_sha256,text,state)
                 VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (uid, self.chat_id, owner, mid, source["message_date"], generation,
                 now, "" if historical else self._session, fingerprint,
                 source["text"] if fresh else None, "received" if fresh else "stale"))
            db.execute("INSERT INTO telegram_inbox_envelopes_v1 VALUES (?,?,?)",
                (uid, envelope_sha, envelope if fresh else None))
            return self._view(self._row(db, uid, owner))

    def get(self, update_id, *, owner):
        self._owner(owner)
        require(positive(update_id), "inbox_update")
        with self._tx() as db:
            row = self._row(db, update_id, owner)
            return self._view(row, payload=True) if row is not None else None

    def claim(self, update_id, *, owner, control):
        """Reserve local handling once within the original running session.

        No model/network under the ControlState lock. Host must still apply
        actual routing/admission and generation checks at its effect boundary.
        """
        self._owner(owner)
        require(positive(update_id) and type(control) is ControlState, "inbox_claim")
        generation = control.generation()

        def reserve():
            with self._tx(write=True) as db:
                row = self._row(db, update_id, owner)
                if (row is None or row["state"] != "received"
                        or row["session"] != self._session
                        or row["generation"] != generation
                        or not self._fresh(row["message_date"], row["received_at"], self._now())):
                    return None
                source = {k: row[k] for k in ("update_id", "chat_id", "owner",
                    "message_id", "message_date", "text")}
                source["bot_id"] = self.bot_id
                require(digest(source) == row["source_sha256"], "inbox_source_changed")
                envelope = db.execute("""SELECT source_sha256,body
                    FROM telegram_inbox_envelopes_v1 WHERE update_id=?""",
                    (update_id,)).fetchone()
                require(envelope is not None and type(envelope["body"]) is str,
                        "inbox_envelope_missing")
                update = json.loads(envelope["body"])
                require(self._envelope(update) == (envelope["body"], envelope["source_sha256"])
                        and self._project(update) == source, "inbox_envelope_changed")
                changed = db.execute("""UPDATE telegram_inbox_v1 SET state='claimed'
                    WHERE update_id=? AND state='received' AND session=?""",
                    (update_id, self._session)).rowcount
                require(changed == 1, "inbox_claim_conflict")
                return {**self._view(self._row(db, update_id, owner), payload=True),
                        "update": update}

        return control.admit(generation, reserve)

    def next_claim(self, *, through_offset, control):
        """Drain only original-session receipts behind a persisted cursor.

        No historical replay. An old generation or expired body becomes
        stale, never eligible merely because the current Host is running.
        """
        require(generation_valid(through_offset) and type(control) is ControlState,
                "inbox_cursor")
        generation = control.generation()
        stale = """state='received' AND
            (message_date>received_at OR received_at>? OR message_date<?
             OR (session=? AND generation<?))"""
        with self._tx() as db:
            now = self._now()
            expired = db.execute("SELECT 1 FROM telegram_inbox_v1 WHERE " + stale + " LIMIT 1",
                (now, now - MAX_AGE, self._session, generation)).fetchone()
        if expired:
            with self._tx(write=True) as db:
                now = self._now()
                db.execute("UPDATE telegram_inbox_v1 SET state='stale',text=NULL WHERE " + stale,
                    (now, now - MAX_AGE, self._session, generation))
                self._redact_envelopes(db)
        if control.paused:
            return None
        owners = sorted(self.owners)
        marks = ",".join("?" for _ in owners)
        with self._tx() as db:
            now = self._now()
            row = db.execute("""SELECT update_id,owner FROM telegram_inbox_v1
                WHERE state='received' AND session=? AND generation=?
                  AND update_id<? AND chat_id=? AND owner IN (""" + marks + """)
                  AND message_date<=received_at AND received_at<=? AND message_date>=?
                ORDER BY update_id LIMIT 1""",
                (self._session, generation, through_offset, self.chat_id, *owners,
                 now, now-MAX_AGE)).fetchone()
        if row is None:
            return None
        return self.claim(row["update_id"], owner=row["owner"], control=control)

    def finish(self, update_id, *, owner, handled):
        """Record local handling observation, not result acceptance/delivery."""
        self._owner(owner)
        require(positive(update_id) and type(handled) is bool, "inbox_finish")
        with self._tx(write=True) as db:
            changed = db.execute("""UPDATE telegram_inbox_v1 SET state=?,text=NULL
                WHERE update_id=? AND chat_id=? AND owner=?
                  AND session=? AND state='claimed'""",
                ("handled" if handled else "unknown", update_id, self.chat_id,
                 owner, self._session)).rowcount
            require(changed == 1, "inbox_finish_conflict")
            self._redact_envelopes(db)

    def recover(self):
        """Under exclusive profile lease: no rebind or auto-execution."""
        with self._tx(write=True) as db:
            now = self._now()
            db.execute("""UPDATE telegram_inbox_v1 SET state='unknown',text=NULL
                WHERE state='claimed' AND session<>?""", (self._session,))
            db.execute("""UPDATE telegram_inbox_v1 SET state='stale',text=NULL
                WHERE state='received' AND
                (message_date>received_at OR received_at>? OR message_date<?)""",
                (now, now - MAX_AGE))
            self._redact_envelopes(db)
