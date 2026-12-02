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
    snapshot_json        TEXT NOT NULL,      -- 开始制表时的依据快照（含入库批次）
    csv_text             TEXT NOT NULL DEFAULT '',
    photo_count          INTEGER NOT NULL DEFAULT 0,
    basis_count          INTEGER NOT NULL DEFAULT 0,
    pair_count           INTEGER NOT NULL DEFAULT 0,
    pending_photo_count  INTEGER NOT NULL DEFAULT 0,
    message              TEXT NOT NULL DEFAULT ''
);

-- 查验签注：按 (照片号, 原件号, 入库批次) 归属版本身份，多个清单共用。
-- 签注记录所依据的原件版本（source_batch_id，升级前的旧数据为 NULL=版本未知）。
CREATE TABLE IF NOT EXISTS verifications (
    photo_no         TEXT NOT NULL,
    original_no      TEXT NOT NULL,          -- 被查验的原件号（即该依据号）
    source_batch_id  INTEGER,               -- 原件入库批次；NULL 表示版本未知
    result           TEXT NOT NULL,         -- match 相符 / mismatch 不符
    note             TEXT NOT NULL DEFAULT '',
    recorded_at      TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    PRIMARY KEY (photo_no, original_no, source_batch_id)
);

CREATE INDEX IF NOT EXISTS idx_basis_photo ON basis(photo_no);
CREATE INDEX IF NOT EXISTS idx_batches_created ON batches(created_at);
CREATE INDEX IF NOT EXISTS idx_reports_created ON reports(created_at);
CREATE INDEX IF NOT EXISTS idx_verifications_photo ON verifications(photo_no);
"""


def connect(db_path: str) -> sqlite3.Connection:
    """供 CLI / 脚本使用的原生连接。"""
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _upgrade_legacy_schema(conn: sqlite3.Connection) -> None:
    """旧数据卷升级：补列，并给没有入库批次的旧依据补明确 NULL（版本未知）。

    旧版 basis 表没有 source_batch_id。升级后这些依据的版本保持未知，
    制表快照同样没有批次；网页显示“版本未知”，签注不落在它们身上。
    """
    basis_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(basis)").fetchall()
    }
    if "source_batch_id" not in basis_columns:
        conn.execute("ALTER TABLE basis ADD COLUMN source_batch_id INTEGER")

    # 旧版 reports 的快照 JSON 没有批次键；保留快照原样，读取时按缺失处理。
    conn.commit()


def init_db(db_path: str) -> None:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA_SQL)
        _upgrade_legacy_schema(conn)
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
