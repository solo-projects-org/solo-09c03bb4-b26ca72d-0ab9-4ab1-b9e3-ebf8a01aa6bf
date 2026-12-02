"""批次导入：整批解析、合并、校验，通过后才写库。

规则：
- 同一 (照片号, 依据号) 在新批中出现即视为对原依据的“替换”；新键为补录。
- 合并范围 = 库内现有依据 + 本批候选（候选覆盖同键旧值）。
- 合并后若存在缺失引用或循环引用，整批退回：不写任何 basis，原依据原样保留，
  仅在 batches 表留一条 rejected 审计记录。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .csv_format import parse_basis_csv
from .graph import build_nodes, graph_errors


class BatchRejected(Exception):
    """整批被退回，errors 为面向档案员的中文问题清单。"""

    def __init__(self, errors: list[str]):
        super().__init__("；".join(errors))
        self.errors = errors


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S%z")


def _log_batch(
    conn: sqlite3.Connection,
    *,
    filename: str,
    kind: str,
    row_count: int,
    inserted: int,
    replaced: int,
    status: str,
    message: str,
) -> int:
    cursor = conn.execute(
        """
        INSERT INTO batches (filename, kind, row_count, inserted, replaced, status, message, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            filename[:255],
            kind,
            row_count,
            inserted,
            replaced,
            status,
            message[:4000],
            now_iso(),
        ),
    )
    return int(cursor.lastrowid)


def _load_existing(conn: sqlite3.Connection) -> dict[tuple[str, str], dict]:
    merged: dict[tuple[str, str], dict] = {}
    for row in conn.execute(
        """
        SELECT photo_no, basis_no, year_start, year_end, refs_json, source_batch_id
        FROM basis
        """
    ):
        data = dict(row)
        try:
            data["refs"] = json.loads(data.get("refs_json") or "[]")
        except json.JSONDecodeError:
            data["refs"] = []
        merged[(data["photo_no"], data["basis_no"])] = data
    return merged


def import_csv_text(
    conn: sqlite3.Connection,
    csv_data: bytes | str,
    *,
    filename: str = "上传.csv",
    kind: str = "upload",
) -> dict:
    """导入一段 CSV 文本/字节。成功返回摘要；失败抛 BatchRejected。"""
    raw_rows = parse_basis_csv(csv_data)

    structural_errors: list[str] = []
    candidates: list = []
    seen_in_batch: set[tuple[str, str]] = set()

    for raw in raw_rows:
        if raw.errors:
            structural_errors.extend(raw.errors)
            continue
        key = (raw.photo_no, raw.basis_no)
        if key in seen_in_batch:
            structural_errors.append(
                f"第 {raw.line_no} 行：本批次内照片「{raw.photo_no}」的依据号「{raw.basis_no}」"
                f"重复出现，同号依据在一批中只能出现一次"
            )
            continue
        seen_in_batch.add(key)
        candidates.append(raw)

    if structural_errors:
        _log_batch(
            conn,
            filename=filename,
            kind=kind,
            row_count=len(raw_rows),
            inserted=0,
            replaced=0,
            status="rejected",
            message="整批退回：" + " | ".join(structural_errors),
        )
        conn.commit()
        raise BatchRejected(structural_errors)

    # 与库内现状合并（候选覆盖同键）
    merged = _load_existing(conn)
    inserted = 0
    replaced = 0
    for raw in candidates:
        key = (raw.photo_no, raw.basis_no)
        if key in merged:
            replaced += 1
        else:
            inserted += 1
        merged[key] = {
            "photo_no": raw.photo_no,
            "basis_no": raw.basis_no,
            "year_start": raw.year_start,
            "year_end": raw.year_end,
            "refs": raw.refs,
        }

    # 对“合并后”的完整图做引用完整性与循环校验
    errors = graph_errors(build_nodes(merged.values()))
    if errors:
        _log_batch(
            conn,
            filename=filename,
            kind=kind,
            row_count=len(candidates),
            inserted=0,
            replaced=0,
            status="rejected",
            message="整批退回（合并后校验未通过）：" + " | ".join(errors),
        )
        conn.commit()
        raise BatchRejected(errors)

    # 全部通过：单一事务写库
    batch_id = _log_batch(
        conn,
        filename=filename,
        kind=kind,
        row_count=len(candidates),
        inserted=inserted,
        replaced=replaced,
        status="accepted",
        message="",
    )
    timestamp = now_iso()
    for raw in candidates:
        conn.execute(
            """
            INSERT INTO basis
                (photo_no, basis_no, year_start, year_end, refs_json, refs_raw,
                 source_batch_id, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(photo_no, basis_no) DO UPDATE SET
                year_start      = excluded.year_start,
                year_end        = excluded.year_end,
                refs_json       = excluded.refs_json,
                refs_raw        = excluded.refs_raw,
                source_batch_id = excluded.source_batch_id,
                updated_at      = excluded.updated_at
            """,
            (
                raw.photo_no,
                raw.basis_no,
                raw.year_start,
                raw.year_end,
                json.dumps(raw.refs, ensure_ascii=False),
                ";".join(raw.refs),
                batch_id,
                timestamp,
            ),
        )
    conn.commit()

    photo_count = conn.execute("SELECT COUNT(DISTINCT photo_no) FROM basis").fetchone()[0]
    basis_count = conn.execute("SELECT COUNT(*) FROM basis").fetchone()[0]
    return {
        "batch_id": batch_id,
        "filename": filename,
        "kind": kind,
        "row_count": len(candidates),
        "inserted": inserted,
        "replaced": replaced,
        "photo_count": photo_count,
        "basis_count": basis_count,
    }


def import_csv_file(
    conn: sqlite3.Connection,
    path: str | Path,
    *,
    kind: str = "sample",
) -> dict:
    path = Path(path)
    data = path.read_bytes()
    return import_csv_text(conn, data, filename=path.name, kind=kind)


def reset_all(conn: sqlite3.Connection) -> None:
    """清空依据、批次与制表记录（试用/重置用）。"""
    conn.execute("DELETE FROM basis")
    conn.execute("DELETE FROM batches")
    conn.execute("DELETE FROM reports")
    conn.execute("DELETE FROM verifications")
    conn.execute("DELETE FROM sqlite_sequence WHERE name IN ('batches','reports')")
    conn.commit()
