"""制表（整册核查清单）快照服务。

“开始制表”的一瞬间把全部依据（含每份原件的入库批次）序列化进
reports.snapshot_json，清单的构成（依据与依据对）只从该快照计算，永久保存。
制表之后无论上传更正还是替换，都不会改变这份清单 —— 即“整份清单采用
开始制表时的依据与入库批次”。

查验签注是另一层数据：签注记在“照片号 + 原件号 + 入库批次”上，与清单
快照相互独立。因此清单预览/下载时，构成仍来自快照，查验状态按当前签注
实时标注；同号依据在制表后被替换成新批次，旧清单仍引用旧批次，不会误用
新版本的签注，新版本自身则处于待查。
"""

from __future__ import annotations

import json
import sqlite3

from .analysis import analyze_rows, build_checklist_csv, checklist_dicts
from .importer import now_iso
from .verifications import load_verifications


def snapshot_rows(conn: sqlite3.Connection) -> list[dict]:
    return [
        dict(row)
        for row in conn.execute(
            """
            SELECT photo_no, basis_no, year_start, year_end, refs_json,
                   source_batch_id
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
    verifications = load_verifications(conn)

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
        csv_text, stats = build_checklist_csv(rows, verifications)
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


def report_snapshot(report: sqlite3.Row) -> list[dict]:
    """取出清单快照；升级前生成的快照没有批次字段 → 原件版本未知。"""
    rows = json.loads(report["snapshot_json"])
    for row in rows:
        row.setdefault("source_batch_id", None)
    return rows


def render_report(
    conn: sqlite3.Connection, report: sqlite3.Row
) -> tuple[str, dict, list[dict]]:
    """按快照重新生成清单内容与查验标注（签注为当前最新）。"""
    rows = report_snapshot(report)
    verifications = load_verifications(conn)
    analysis = analyze_rows(rows, verifications)
    csv_text, stats = build_checklist_csv(rows, verifications)
    return csv_text, analysis, checklist_dicts(analysis)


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
