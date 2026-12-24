"""每个主会话一份名册。SQLite 保存身份与状态，JSONL 保存原始工作记录。"""
import sqlite3
from contextlib import contextmanager, closing
from datetime import datetime, timezone

DB_NAME = "members.sqlite3"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class AgentRegistry:
    def __init__(self, folder):
        self.path = folder / DB_NAME

    @contextmanager
    def connection(self, write=False):
        if write:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            if write:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""CREATE TABLE IF NOT EXISTS members (
                    agent_id TEXT PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE,
                    role TEXT NOT NULL, context_mode TEXT NOT NULL,
                    status TEXT NOT NULL, job_id TEXT, runs INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
                db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS active_name
                              ON members(name) WHERE status != 'stopped'""")
            yield db

    def members(self):
        if not self.path.exists():
            return []
        with self.connection() as db:
            return [dict(r) for r in db.execute("SELECT * FROM members ORDER BY rowid")]

    def find(self, key):
        # 关闭后允许复用名称，旧 ID 永远只指向原成员。
        if not self.path.exists():
            return None
        with self.connection() as db:
            row = db.execute("""SELECT * FROM members WHERE agent_id=? OR name=?
                                ORDER BY rowid DESC LIMIT 1""", (key, key)).fetchone()
            return dict(row) if row else None

    def create(self, name, role, mode, limit, allocate):
        with self.connection(True) as db:
            if db.execute("SELECT 1 FROM members WHERE name=? AND status!='stopped'", (name,)).fetchone():
                raise ValueError("成员名已占用，请用 wake_agent 继续工作")
            if db.execute("SELECT COUNT(*) FROM members WHERE status!='stopped'").fetchone()[0] >= limit:
                raise ValueError(f"最多保留 {limit} 位成员，请先关闭闲置成员或改用普通 task")
            uid = allocate()
            stamp = now()
            db.execute("""INSERT INTO members(agent_id,name,role,context_mode,status,created_at,updated_at)
                          VALUES(?,?,?,?,'idle',?,?)""", (uid, name, role, mode, stamp, stamp))
        return self.find(uid)

    def transition(self, uid, allowed, target, job_id=None):
        with self.connection(True) as db:
            row = db.execute("SELECT * FROM members WHERE agent_id=?", (uid,)).fetchone()
            if not row or row["status"] not in allowed:
                raise ValueError("成员正在工作或已经关闭，请先 list_agents 检查状态")
            if target == "stopped" and db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='team_tasks'").fetchone():
                if db.execute("""SELECT 1 FROM team_tasks WHERE owner_id=?
                                 AND status IN ('pending','in_progress')""", (uid,)).fetchone():
                    raise ValueError("成员还有未交付的任务，请先完成、改派或释放")
            if target != "queued" and row["job_id"] != job_id:
                raise ValueError("作业编号不匹配，拒绝旧作业更新")
            job = job_id if target in ("queued", "running") else None
            db.execute("""UPDATE members SET status=?, job_id=?, updated_at=?, runs=runs+?
                          WHERE agent_id=?""", (target, job, now(), int(target == "queued"), uid))

    def recover(self):
        """仅在持有主会话独占锁、确认没有活跃作业后调用。"""
        if self.path.exists():
            with self.connection(True) as db:
                db.execute("""UPDATE members SET status='interrupted',job_id=NULL,updated_at=?
                              WHERE status IN ('running','queued')""", (now(),))
