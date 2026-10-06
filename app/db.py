"""SQLite 连接与 schema。

单机场景：每次操作开新连接（WAL 支持多连接并发读），不引入连接池。
注意 sqlite3 的 with-conn 只管事务不关连接，统一走 session()。
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Iterator

from . import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL DEFAULT 'parse',
    status      TEXT NOT NULL,
    input_path  TEXT NOT NULL,
    input_name  TEXT NOT NULL,
    job_dir     TEXT NOT NULL,
    params_json TEXT NOT NULL DEFAULT '{}',
    progress    INTEGER NOT NULL DEFAULT 0,
    stage       TEXT,
    result_json TEXT,
    error       TEXT,
    created_at  TEXT NOT NULL,
    started_at  TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_created ON tasks(created_at DESC);
"""


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


@contextmanager
def session() -> Iterator[sqlite3.Connection]:
    """写操作统一入口：事务（with conn）+ 出口自动关闭。"""
    conn = connect()
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db() -> None:
    config.ensure_dirs()
    with session() as conn:
        conn.executescript(_SCHEMA)
