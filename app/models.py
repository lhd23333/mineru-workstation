"""任务数据模型与状态常量。"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

# 状态机：queued -> running -> done / failed / cancelled；进程重启把在途标 interrupted
STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"
STATUS_INTERRUPTED = "interrupted"

ACTIVE_STATUSES = (STATUS_QUEUED, STATUS_RUNNING)
STOPPED_STATUSES = (STATUS_FAILED, STATUS_CANCELLED, STATUS_INTERRUPTED)

# 进度上限：只有 done 才是 100；失败/终止停在卡点，用户一眼看出死在哪（QuizForge 同款语义）
PROGRESS_CAP = 88


@dataclass
class Task:
    id: str
    kind: str
    status: str
    input_path: str
    input_name: str
    job_dir: str
    params: dict = field(default_factory=dict)
    progress: int = 0
    stage: str | None = None
    result: dict | None = None
    error: str | None = None
    created_at: str = ""
    started_at: str | None = None
    finished_at: str | None = None

    @classmethod
    def from_row(cls, row) -> "Task":
        return cls(
            id=row["id"],
            kind=row["kind"],
            status=row["status"],
            input_path=row["input_path"],
            input_name=row["input_name"],
            job_dir=row["job_dir"],
            params=json.loads(row["params_json"] or "{}"),
            progress=row["progress"],
            stage=row["stage"],
            result=json.loads(row["result_json"]) if row["result_json"] else None,
            error=row["error"],
            created_at=row["created_at"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "status": self.status,
            "input_path": self.input_path,
            "input_name": self.input_name,
            "job_dir": self.job_dir,
            "params": self.params,
            "progress": self.progress,
            "stage": self.stage,
            "result": self.result,
            "error": self.error,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }
