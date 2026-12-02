"""制表（整册核查清单）快照服务。

“开始制表”的一瞬间把全部依据序列化进 reports.snapshot_json，
随后的清单 CSV 只从该快照计算。制表之后无论上传更正还是替换，
都不会改变这份清单 —— 即“整份清单采用开始制表时的依据”。
"""

from __future__ import annotations

import json
import sqlite3

from .analysis import build_checklist_csv
from .importer import now_iso


def snapshot_rows(conn: sqlite3.Connection) -> list[dict]:
    return [
        dict(row)
        for row in conn.execute(
            """
            SELECT photo_no, basis_no, year_start, year_end, refs_json
            FROM basis
            ORDER BY photo_no, basis_no
            """
        )
    ]


def start_report(conn: sqlite3.Connection) -> int:
    """创建一份制表记录：先落快照（status=running），再由快照生成 CSV。"""
    started = now_iso()
    rows = snapshot_rows(conn)
    snapshot_json = json.dumps(rows, ensure_ascii=False)

    cursor = conn.execute(
        """
        INSERT INTO reports
            (created_at, started_at, finished_at, status, snapshot_json, csv_text,
             photo_count, basis_count, pair_count, pending_photo_count, message)
        VALUES (?, ?, NULL, 'running', ?, '', 0, 0, 0, 0, '')
        """,
        (started, started, snapshot_json),
    )
    conn.commit()
    report_id = int(cursor.lastrowid)

    try:
        csv_text, stats = build_checklist_csv(rows)
        conn.execute(
            """
            UPDATE reports
               SET finished_at = ?, status = 'ready', csv_text = ?,
                   photo_count = ?, basis_count = ?, pair_count = ?,
                   pending_photo_count = ?
             WHERE id = ?
            """,
            (
                now_iso(),
                csv_text,
                stats["photo_count"],
                stats["basis_count"],
                stats["pair_count"],
                stats["pending_count"],
                report_id,
            ),
        )
        conn.commit()
    except Exception as exc:  # 生成失败也要落状态，便于页面排查
        conn.execute(
            "UPDATE reports SET status = 'failed', finished_at = ?, message = ? WHERE id = ?",
            (now_iso(), str(exc)[:1000], report_id),
        )
        conn.commit()
        raise
    return report_id


def list_reports(conn: sqlite3.Connection, limit: int = 50) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT id, created_at, started_at, finished_at, status,
               photo_count, basis_count, pair_count, pending_photo_count, message
        FROM reports ORDER BY id DESC LIMIT ?
        """,
        (limit,),
    ).fetchall()


def get_report(conn: sqlite3.Connection, report_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
