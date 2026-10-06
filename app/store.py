"""任务持久化：增删改查 + 重启标记。

所有写操作对单条任务生效、立即提交；SQLite WAL 保证读并发安全。
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from . import db
from .models import ACTIVE_STATUSES, STATUS_INTERRUPTED, STATUS_QUEUED, Task


def now_iso() -> str:
    """本地时区 ISO8601 时间戳（秒精度），全库统一时间来源。"""
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def create_task(
    *, input_path: str, input_name: str, job_dir: str, params: dict,
    kind: str = "parse", task_id: str | None = None,
) -> Task:
    task = Task(
        id=task_id or uuid.uuid4().hex,
        kind=kind,
        status=STATUS_QUEUED,
        input_path=input_path,
        input_name=input_name,
        job_dir=job_dir,
        params=params,
        progress=0,
        stage="排队中",
        created_at=now_iso(),
    )
    with db.session() as conn:
        conn.execute(
            """INSERT INTO tasks (id, kind, status, input_path, input_name, job_dir,
                                  params_json, progress, stage, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                task.id,
                task.kind,
                task.status,
                task.input_path,
                task.input_name,
                task.job_dir,
                json.dumps(task.params, ensure_ascii=False),
                task.progress,
                task.stage,
                task.created_at,
            ),
        )
    return task


def get_task(task_id: str) -> Task | None:
    with db.session() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return Task.from_row(row) if row else None


def list_tasks(limit: int = 200) -> list[Task]:
    with db.session() as conn:
        rows = conn.execute(
            "SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [Task.from_row(r) for r in rows]


def update_task(task_id: str, **fields) -> None:
    """更新任务字段。允许：status/progress/stage/result/error/started_at/finished_at。"""
    allowed = {"status", "progress", "stage", "result", "error", "started_at", "finished_at"}
    sets: list[str] = []
    values: list = []
    for key, value in fields.items():
        if key not in allowed:
            raise ValueError(f"不可更新的字段: {key}")
        if key == "result":
            sets.append("result_json = ?")
            values.append(json.dumps(value, ensure_ascii=False) if value is not None else None)
        else:
            sets.append(f"{key} = ?")
            values.append(value)
    if not sets:
        return
    values.append(task_id)
    with db.session() as conn:
        conn.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id = ?", values)


def mark_interrupted() -> int:
    """启动时调用：把在途（queued/running）任务标记为 interrupted。

    原则（与 QuizForge 一致）：进程重启绝不自动重放——解析可能已占用
    外部 GPU 资源，重放白烧时间；由用户显式重试。
    """
    with db.session() as conn:
        cur = conn.execute(
            "UPDATE tasks SET status = ?, stage = '已中断（重启后被标记，可重试）', finished_at = ? "
            "WHERE status IN (?, ?)",
            (STATUS_INTERRUPTED, now_iso(), *ACTIVE_STATUSES),
        )
        return cur.rowcount


def delete_task(task_id: str) -> bool:
    with db.session() as conn:
        cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        return cur.rowcount > 0


def reset_for_retry(task_id: str) -> None:
    """把终态任务重置为排队（保留输入与参数；清进度、结果与错误）。"""
    with db.session() as conn:
        conn.execute(
            """UPDATE tasks SET status=?, progress=0, stage='排队中', error=NULL,
                   result_json=NULL, started_at=NULL, finished_at=NULL
               WHERE id=?""",
            (STATUS_QUEUED, task_id),
        )
