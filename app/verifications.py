"""原件查验签注：按“照片号 + 原件号 + 入库批次”归属原件版本。

签注不挂在某一份清单上，而是挂在原件的版本身份上：
- 照片号、原件号、入库批次三者相同 → 多份清单共用同一份签注；
- 同号依据在新批中被替换 → 入库批次变化,即使年份相同也是新版本，旧签注失效、版本待查；
- 升级前生成的旧清单快照没有入库批次 → 版本未知，只供查看，不接受签注。
"""

from __future__ import annotations

import sqlite3

from .importer import now_iso

VERIFY_MATCH = "match"
VERIFY_MISMATCH = "mismatch"
VALID_RESULTS = (VERIFY_MATCH, VERIFY_MISMATCH)


def load_verifications(
    conn: sqlite3.Connection,
) -> dict[tuple[str, str, int], str]:
    """读取全部签注，键为 (照片号, 原件号, 入库批次)。"""
    rows = conn.execute(
        """
        SELECT photo_no, original_no, source_batch_id, result
        FROM verifications
        WHERE source_batch_id IS NOT NULL
        """
    ).fetchall()
    return {
        (row["photo_no"], row["original_no"], int(row["source_batch_id"])): row["result"]
        for row in rows
    }


def load_verification_details(
    conn: sqlite3.Connection,
) -> dict[tuple[str, str, int], dict]:
    """读取签注明细（含说明），供页面展示。"""
    rows = conn.execute(
        """
        SELECT photo_no, original_no, source_batch_id, result, note, updated_at
        FROM verifications
        WHERE source_batch_id IS NOT NULL
        """
    ).fetchall()
    return {
        (row["photo_no"], row["original_no"], int(row["source_batch_id"])): {
            "result": row["result"],
            "note": row["note"],
            "updated_at": row["updated_at"],
        }
        for row in rows
    }


def record_verification(
    conn: sqlite3.Connection,
    *,
    photo_no: str,
    original_no: str,
    source_batch_id: int | None,
    result: str,
    note: str = "",
) -> None:
    """写入/更正一份原件版本签注。版本未知（无批次）的旧原件不接受签注。

    每次录入都写一行（recorded_at 首次、updated_at 最新），便于追溯更正历史；
    同一“照片号 + 原件号 + 入库批次”共用一份当前签注。
    """
    if source_batch_id is None:
        raise ValueError("该原件版本未知（旧清单缺少入库批次），只供查看，不能签注")
    if result not in VALID_RESULTS:
        raise ValueError("查验结果只能是“相符”或“不符”")
    timestamp = now_iso()
    conn.execute(
        """
        INSERT INTO verifications
            (photo_no, original_no, source_batch_id, result, note, recorded_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(photo_no, original_no, source_batch_id) DO UPDATE SET
            result     = excluded.result,
            note       = excluded.note,
            updated_at = excluded.updated_at
        """,
        (
            photo_no,
            original_no,
            int(source_batch_id),
            result,
            note[:1000],
            timestamp,
            timestamp,
        ),
    )
    conn.commit()


def record_verification_bulk(
    conn: sqlite3.Connection,
    entries: list[dict],
) -> int:
    """一次性登记/更正多份签注（在一份清单的预览里逐原件下发）。

    每条 entry: photo_no / original_no / source_batch_id / result / note（可选）。
    版本未知（batch 为 None）的原件整条跳过，不允许签注。
    返回实际写入条数。
    """
    written = 0
    for entry in entries:
        source_batch_id = entry.get("source_batch_id")
        if source_batch_id is None:
            continue
        result = entry.get("result")
        if result not in VALID_RESULTS:
            continue
        record_verification(
            conn,
            photo_no=str(entry["photo_no"]),
            original_no=str(entry["original_no"]),
            source_batch_id=int(source_batch_id),
            result=result,
            note=str(entry.get("note") or ""),
        )
        written += 1
    return written


def delete_verification(
    conn: sqlite3.Connection,
    *,
    photo_no: str,
    original_no: str,
    source_batch_id: int | None,
) -> None:
    """撤销一份签注（回到待查）。"""
    if source_batch_id is None:
        return
    conn.execute(
        """
        DELETE FROM verifications
        WHERE photo_no = ? AND original_no = ? AND source_batch_id = ?
        """,
        (photo_no, original_no, int(source_batch_id)),
    )
    conn.commit()


def clear_verifications_for_batch(
    conn: sqlite3.Connection,
    *,
    photo_no: str,
    original_no: str,
    source_batch_id: int,
) -> None:
    """同号依据被替换/后退回时调用，确保旧版本签注不外溢到新版本。

    由于签注按版本键存放，新批次天然不会读到旧签注；本函数用于显式清理
    （例如需要彻底撤销一份旧版本签注），不影响其它版本。
    """
    delete_verification(
        conn,
        photo_no=photo_no,
        original_no=original_no,
        source_batch_id=source_batch_id,
    )
