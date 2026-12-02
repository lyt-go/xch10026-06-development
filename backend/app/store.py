"""Durable module records; a write transaction holds its snapshot through validation.

一次业务动作常需联动多个模块（如送检登记同时写土样、回执和试验）。``edit`` 支持
重入：外层事务打开连接后，内层 ``store.edit(其它模块)`` 只是把该模块的可写快照挂到
同一连接上，外层提交时所有模块在单个 SQLite 事务内一起落库，避免嵌套连接抢锁。
"""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_ROWS


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # 活动事务栈帧：{"db", "depth", "snapshots": {module: records}}
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )

    def connect(self):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.execute("PRAGMA busy_timeout=10000")
        return connection

    @contextmanager
    def edit(self, *modules: str):
        """打开一个可写事务；可重入，并支持一次挂载多个模块。

        无活动事务时新建连接并 BEGIN IMMEDIATE；已有事务时把额外模块加入同一
        连接的快照表，由最外层统一提交。
        """
        frame = self.active.get()
        if frame is None:
            with closing(self.connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                frame = {"db": db, "depth": 0, "snapshots": {}}
                token = self.active.set(frame)
                try:
                    for module in modules:
                        self._attach(module, frame)
                    frame["depth"] = 1
                    yield
                    for module, records in frame["snapshots"].items():
                        db.execute(
                            "UPDATE modules SET records=? WHERE name=?",
                            (json.dumps(records, ensure_ascii=False), module),
                        )
                    db.execute("COMMIT")
                except Exception:
                    db.execute("ROLLBACK")
                    raise
                finally:
                    self.active.reset(token)
        else:
            for module in modules:
                if module not in frame["snapshots"]:
                    self._attach(module, frame)
            frame["depth"] += 1
            try:
                yield
            finally:
                frame["depth"] -= 1

    def _attach(self, module: str, frame: dict) -> None:
        frame["snapshots"][module] = self.read(frame["db"], module)

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        frame = self.active.get()
        if frame is not None and module in frame["snapshots"]:
            # 活动事务内已挂载模块：直接返回可写快照
            return frame["snapshots"][module]
        if frame is not None:
            # 活动事务内读取未挂载模块：走同一连接的一致性快照（只读）
            return self.read(frame["db"], module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
