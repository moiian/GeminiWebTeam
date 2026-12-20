import sqlite3
import time

from .protocol import PRODUCER

UI_SENT = "DELIVERED_TO_UI"

PENDING = ("QUEUED", "DEFERRED_BUSY", "DEFERRED_OFFLINE", "FAILED_RETRYABLE")
MANUAL = "NEEDS_MANUAL_REVIEW"
DEAD = "DEAD_LETTER"
SENT = "DELIVERED_TO_WEB"


class Store:
    def __init__(self, cfg):
        self.notify = lambda *args: None
        self.cfg = cfg
        cfg.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(cfg.db_path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA busy_timeout=5000;
        PRAGMA synchronous=NORMAL;
        CREATE TABLE IF NOT EXISTS messages(
          message_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, reply_to TEXT,
          from_agent TEXT NOT NULL, to_agent TEXT NOT NULL, msg_type TEXT NOT NULL,
          delivery_mode TEXT NOT NULL, hop_count INTEGER NOT NULL, max_hops INTEGER NOT NULL,
          file_path TEXT NOT NULL, status TEXT NOT NULL, attempt_count INTEGER NOT NULL DEFAULT 0,
          next_retry_at REAL, last_error TEXT, created_at REAL NOT NULL, delivered_at REAL,
          replied_at REAL, deferrals INTEGER NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS idx_messages_dispatch ON messages(to_agent,status,next_retry_at);
        CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id,created_at);
        CREATE TABLE IF NOT EXISTS delivery_events(
          event_id INTEGER PRIMARY KEY AUTOINCREMENT, message_id TEXT NOT NULL,
          from_status TEXT, to_status TEXT NOT NULL, detail TEXT, created_at REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_events_message ON delivery_events(message_id,event_id);
        CREATE TABLE IF NOT EXISTS imports(path TEXT PRIMARY KEY);
        """)

        # Keep the v2.1 message rows and their delivery history.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            existing = {r[1] for r in self.db.execute("PRAGMA table_info(messages)")}
            for column in ("batch_id", "producer_mode"):
                if column not in existing:
                    self.db.execute(f"ALTER TABLE messages ADD COLUMN {column} TEXT")
            self.db.execute("CREATE INDEX IF NOT EXISTS idx_batch ON messages(batch_id)")

    def get(self, mid):
        return self.db.execute("SELECT * FROM messages WHERE message_id=?", (mid,)).fetchone()

    def event(self, mid, old, new, detail):
        self.db.execute("INSERT INTO delivery_events VALUES(NULL,?,?,?,?,?)",
                        (mid, old, new, detail, time.time()))

        self.notify("message_created" if old is None else "message_updated", mid)

    def enqueue_message(self, m, path):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            mid, parent = m["id"], m.get("reply_to")
            if self.get(mid):
                return False
            prev = self.get(parent)
            hops, limit = m["hop_count"], m["max_hops"]
            reason = None
            if prev:
                hops = max(hops, prev["hop_count"] + 1)
                limit = min(limit, prev["max_hops"])
                if prev["conversation_id"] != m["conversation"] or prev["to_agent"] != m["from"]:
                    reason = "回复任务或发件人不匹配"
            elif parent:
                reason = "未知 reply_to"
            producer = m["from"] == PRODUCER
            if producer:
                hops = 0
            if any(key != PRODUCER and key not in self.cfg.agents for key in (m["to"], m["from"])):
                reason = "未注册成员"
            if hops > limit:
                reason = "超过 max_hops"
            status = DEAD if reason else (UI_SENT if m["to"] == PRODUCER else "QUEUED")
            self.db.execute("""INSERT INTO messages(message_id,conversation_id,reply_to,
                from_agent,to_agent,msg_type,delivery_mode,hop_count,max_hops,file_path,
                status,last_error,created_at,batch_id,producer_mode,delivered_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (mid, m["conversation"], parent, m["from"], m["to"], m["type"],
                 m["delivery"], hops, limit, str(path), status, reason, time.time(),
                 m.get("batch_id") if producer else None,
                 m.get("producer_mode", "directive") if producer else None,
                 time.time() if status == UI_SENT else None))
            self.event(mid, None, status, reason)
            if prev and not reason and prev["status"] in (SENT, MANUAL, "DELIVERING"):
                self._change(prev, "REPLIED", mid)
            return True

    def _change(self, row, new, detail=None):
        mid, old = row["message_id"], row["status"]
        now, retry = time.time(), None
        failures = row["attempt_count"]
        count = 1
        if new == "DELIVERING":
            count = row["deferrals"]
        elif old == "DELIVERING" and new.startswith("DEFERRED_"):
            prior = self.db.execute("SELECT from_status FROM delivery_events WHERE message_id=? ORDER BY event_id DESC LIMIT 1", (mid,)).fetchone()
            if prior and prior[0] == new:
                count += row["deferrals"]
        if new.startswith("DEFERRED_"):
            delays = (10, 20, 30) if new == "DEFERRED_BUSY" else (15, 30, 60)
            retry = now + delays[min(count-1, 2)]
        elif new == "FAILED_RETRYABLE":
            failures += 1
            if failures >= 5:
                new = DEAD
            else:
                retry = now + (15, 30, 60, 120)[failures-1]
        elif new == "QUEUED":
            failures = 0
        self.db.execute("""UPDATE messages SET status=?, next_retry_at=?, last_error=?,
            attempt_count=?, deferrals=?, delivered_at=?, replied_at=? WHERE message_id=?""",
            (new, retry, None if new in (SENT, "REPLIED") else detail, failures, count,
             now if new == SENT else row["delivered_at"],
             now if new == "REPLIED" else row["replied_at"], mid))
        self.event(mid, old, new, detail)

    def change(self, mid, allowed, status, detail=None):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.get(mid)
            if not row or row["status"] not in allowed:
                return False
            self._change(row, status, detail)
            return True

    def recover_on_startup(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            for row in self.db.execute("SELECT * FROM messages WHERE status='DELIVERING'").fetchall():
                self._change(row, MANUAL, "上次投递中断")

    def heads(self):
        return self.db.execute("""SELECT * FROM messages WHERE rowid IN
            (SELECT min(rowid) FROM messages WHERE status IN (?,?,?,?) GROUP BY to_agent)""",
            PENDING).fetchall()

