"""同一主会话共用 SQLite。recipient_id 区分每个成员的逻辑信箱。"""
from uuid import uuid4

from ..subagents.registry import now


class Mailbox:
    def __init__(self, registry):
        self.registry = registry

    def post(self, sender, targets, body):
        """广播时同批入库，每个收件人独立确认。"""
        rows = [dict(message_id=str(uuid4()), sender_id=sender["agent_id"],
                     sender=sender["name"], recipient_id=t["agent_id"], recipient=t["name"],
                     body=body, created_at=now(), delivered_at=None) for t in targets]
        with self.registry.connection(True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS mail (
                message_id TEXT PRIMARY KEY, sender_id TEXT NOT NULL, sender TEXT NOT NULL,
                recipient_id TEXT NOT NULL, recipient TEXT NOT NULL, body TEXT NOT NULL,
                created_at TEXT NOT NULL, delivered_at TEXT)""")
            db.execute("CREATE INDEX IF NOT EXISTS inbox ON mail(recipient_id, delivered_at)")
            db.executemany("""INSERT INTO mail
                (message_id,sender_id,sender,recipient_id,recipient,body,created_at,delivered_at)
                VALUES (:message_id,:sender_id,:sender,:recipient_id,:recipient,:body,:created_at,NULL)""", rows)
        return rows

    def read(self, recipient_id=None):
        """指定 ID 只能取本人的未投递消息。监控面板展示最近 50 条。"""
        if not self.registry.path.exists():
            return []
        with self.registry.connection() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mail'").fetchone():
                return []
            if recipient_id is None:
                result = db.execute("SELECT * FROM mail ORDER BY rowid DESC LIMIT 50")
            else:
                result = db.execute("""SELECT * FROM mail WHERE recipient_id=?
                                       AND delivered_at IS NULL ORDER BY rowid""", (recipient_id,))
            return [dict(row) for row in result]

    def acknowledge(self, recipient_id, message_id):
        with self.registry.connection(True) as db:
            db.execute("""UPDATE mail SET delivered_at=? WHERE recipient_id=?
                          AND message_id=? AND delivered_at IS NULL""", (now(), recipient_id, message_id))
