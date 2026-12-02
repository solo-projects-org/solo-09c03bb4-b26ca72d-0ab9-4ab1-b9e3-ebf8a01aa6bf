"""SQLite 连接与表结构。

所有写入都在调用方的事务中完成；导入批次是“整批校验通过后才写库”，
因此被退回的批次不会改动任何依据数据。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from flask import g, current_app

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS basis (
    photo_no        TEXT NOT NULL,
    basis_no        TEXT NOT NULL,
    year_start      INTEGER NOT NULL,
    year_end        INTEGER NOT NULL,
    refs_json       TEXT NOT NULL DEFAULT '[]',
    refs_raw        TEXT NOT NULL DEFAULT '',
    source_batch_id INTEGER,
    updated_at      TEXT NOT NULL,
    PRIMARY KEY (photo_no, basis_no)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS batches (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    filename      TEXT NOT NULL,
    kind          TEXT NOT NULL DEFAULT 'upload',
    row_count     INTEGER NOT NULL DEFAULT 0,
    inserted      INTEGER NOT NULL DEFAULT 0,
    replaced      INTEGER NOT NULL DEFAULT 0,
    status        TEXT NOT NULL,              -- accepted / rejected
    message       TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reports (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at           TEXT NOT NULL,      -- 点击“开始制表”的时刻
    started_at           TEXT NOT NULL,
    finished_at          TEXT,
    status               TEXT NOT NULL,      -- running / ready / failed
    snapshot_json        TEXT NOT NULL,      -- 开始制表时的全部依据快照
    csv_text             TEXT NOT NULL DEFAULT '',
    photo_count          INTEGER NOT NULL DEFAULT 0,
    basis_count          INTEGER NOT NULL DEFAULT 0,
    pair_count           INTEGER NOT NULL DEFAULT 0,
    pending_photo_count  INTEGER NOT NULL DEFAULT 0,
    message              TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_basis_photo ON basis(photo_no);
CREATE INDEX IF NOT EXISTS idx_batches_created ON batches(created_at);
CREATE INDEX IF NOT EXISTS idx_reports_created ON reports(created_at);
"""


def connect(db_path: str) -> sqlite3.Connection:
    """供 CLI / 脚本使用的原生连接。"""
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(db_path: str) -> None:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA_SQL)
        conn.commit()
    finally:
        conn.close()


def get_db() -> sqlite3.Connection:
    """Flask 请求级连接。"""
    if "db" not in g:
        conn = sqlite3.connect(current_app.config["DB_PATH"], timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000")
        conn.execute("PRAGMA foreign_keys=ON")
        g.db = conn
    return g.db


def close_db(exc=None) -> None:
    db = g.pop("db", None)
    if db is not None:
        db.close()
