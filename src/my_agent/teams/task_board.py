"""每个主会话一张共享看板。数据库负责归属，Agent 负责挑选任务。"""
import json

from ..subagents.registry import now
from .message_bus import LEAD


def validated(text, limit, label):
    text = text.strip()
    if not text or len(text) > limit:
        raise ValueError(f"{label}需要 1 到 {limit} 个字符")
    return text


def dependencies(tasks, ids, task_id):
    """从新前置项向上遍历。如果能走回本任务，加边就会产生环。"""
    if len(ids) != len(set(ids)):
        raise ValueError("前置任务不能重复")
    seen, stack = set(), list(ids)
    while stack:
        key = stack.pop()
        if key == task_id:
            raise ValueError("不能依赖自己或形成循环依赖")
        if key not in tasks:
            raise ValueError(f"没有前置任务 #{key}")
        if key not in seen:
            seen.add(key)
            stack.extend(tasks[key]["depends_on"])
    return json.dumps(ids)


def member(db, key):
    if key == LEAD:
        return dict(agent_id=LEAD, name=LEAD, status="running")
    row = db.execute("""SELECT agent_id,name,status FROM members
                        WHERE (agent_id=? OR name=?) AND status!='stopped'""", (key, key)).fetchone()
    if not row:
        raise ValueError("同一会话内找不到该成员，请先 list_agents")
    return row


class TaskBoard:
    def __init__(self, registry):
        self.registry = registry

    @staticmethod
    def _read(db):
        tasks = {}
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='team_tasks'").fetchone():
            return tasks
        for row in db.execute("SELECT * FROM team_tasks ORDER BY task_id"):
            card = dict(row)
            card["depends_on"] = json.loads(card["depends_on"])
            tasks[card["task_id"]] = card
        # blocked 是视图，不额外保存可能过期的状态。
        for card in tasks.values():
            card["blocked_by"] = [i for i in card["depends_on"] if tasks[i]["status"] != "completed"]
            card["ready"] = card["status"] == "pending" and not card["blocked_by"]
        return tasks

    def snapshot(self):
        if not self.registry.path.exists():
            return {}
        with self.registry.connection() as db:
            return self._read(db)

    @staticmethod
    def detail(tasks, key):
        if key not in tasks:
            raise ValueError("没有这个任务，请重新查看 team_task_list")
        card = tasks[key]
        return dict(card, inputs=[dict(task_id=i, title=tasks[i]["title"], result=tasks[i]["result"])
                                  for i in card["depends_on"] if tasks[i]["status"] == "completed"])

    @staticmethod
    def _commit_view(db, before, key):
        after = TaskBoard._read(db)
        ready = [t for i, t in after.items() if t["ready"] and
                 (not before.get(i, {}).get("ready") or t["owner_id"] != before[i]["owner_id"])]
        return TaskBoard.detail(after, key), ready

    def create(self, title, description, depends_on=(), owner=""):
        title = validated(title, 100, "标题")
        description = validated(description, 1500, "交付要求")
        with self.registry.connection(True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS team_tasks (
                task_id INTEGER PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL,
                depends_on TEXT NOT NULL, owner_id TEXT, owner TEXT,
                status TEXT NOT NULL DEFAULT 'pending', revision INTEGER NOT NULL DEFAULT 1,
                result TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL)""")
            before = self._read(db)
            if len(before) >= 128:
                raise ValueError("本会话看板已达 128 条，请使用新会话")
            if any(t["title"] == title and t["status"] != "completed" for t in before.values()):
                raise ValueError("已有同名未完成任务，请先查看看板")
            deps = dependencies(before, depends_on, None)
            target = member(db, owner.strip()) if owner.strip() else None
            cur = db.execute("""INSERT INTO team_tasks
                (title, description, depends_on, owner_id, owner, updated_at)
                VALUES (?,?,?,?,?,?)""", (title, description, deps, target and target["agent_id"],
                                         target and target["name"], now()))
            return self._commit_view(db, before, cur.lastrowid)

    def update(self, actor, task_id, expected_revision, action, *, owner="", result="", depends_on=None):
        # connection(True) 在读之前 BEGIN IMMEDIATE。校验前置、身份和写入在同一事务中。
        with self.registry.connection(True) as db:
            caller = member(db, actor)
            if caller["agent_id"] != actor or caller["status"] != "running":
                raise ValueError("只有当前执行的智能体可以操作看板")
            before = self._read(db)
            card = self.detail(before, task_id)
            if card["revision"] != expected_revision:
                raise ValueError(f"版本冲突，当前版本 {card['revision']}。请重新读看板，未领取成功不能执行")
            status, uid, name = card["status"], card["owner_id"], card["owner"]
            if status == "completed":
                raise ValueError("任务已完成，不能修改已交付的结果")
            if action in ("assign", "set_dependencies", "retry") and actor != LEAD:
                raise ValueError("只有主智能体可以指派、修改依赖或重试")
            if (owner and action != "assign") or (depends_on is not None and action != "set_dependencies"):
                raise ValueError("owner 只用于 assign，depends_on 只用于 set_dependencies")
            if result and action not in ("complete", "fail"):
                raise ValueError("result 只用于 complete 或 fail")
            deps = json.dumps(card["depends_on"])
            if action == "claim":
                if not card["ready"]:
                    raise ValueError(f"任务不可领取，状态 {status}，未完成前置 {card['blocked_by']}")
                if uid and uid != actor:
                    raise ValueError("任务已指派给其他成员，请改选")
                uid, name, status = actor, caller["name"], "in_progress"
            elif action in ("complete", "fail"):
                if actor != uid or status != "in_progress":
                    raise ValueError("只有成功领取的负责人可以提交结果")
                result = validated(result, 2000, "成果或失败原因")
                status = "completed" if action == "complete" else "failed"
            elif action == "release":
                if not uid or (actor != uid and actor != LEAD) or status == "failed":
                    raise ValueError("仅负责人或主智能体能释放待办或进行中的任务")
                if actor != uid and status == "in_progress" and member(db, uid)["status"] in ("queued", "running"):
                    raise ValueError("请先中断仍在执行的负责人，核对已发生的操作后再释放")
                uid, name, status = None, None, "pending"
            elif action == "retry" and status == "failed":
                uid, name, status = None, None, "pending"
            elif action == "assign" and status == "pending":
                target = member(db, owner.strip())
                uid, name = target["agent_id"], target["name"]
            elif action == "set_dependencies" and status == "pending" and depends_on is not None:
                deps = dependencies(before, depends_on, task_id)
            else:
                raise ValueError("状态或参数不适用。指派、修改依赖仅限待办，重试仅限失败")
            changed = db.execute("""UPDATE team_tasks SET status=?, owner_id=?, owner=?,
                depends_on=?, result=?, revision=revision+1, updated_at=?
                WHERE task_id=? AND revision=?""",
                (status, uid, name, deps, result, now(), task_id, expected_revision))
            if changed.rowcount != 1:
                raise ValueError("版本冲突，请重新查看看板")
            return self._commit_view(db, before, task_id)
