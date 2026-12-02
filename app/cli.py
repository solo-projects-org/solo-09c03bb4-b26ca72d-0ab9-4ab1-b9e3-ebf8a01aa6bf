"""命令行工具：初始化数据库、载入样例、重置。

用法：
    python -m app.cli init-db
    python -m app.cli seed-sample [--if-empty] [--batch sample_basis.csv]
    python -m app.cli reset
"""

from __future__ import annotations

import argparse
import sqlite3

from .config import SAMPLES_DIR, default_db_path
from .db import init_db
from .importer import import_csv_file, reset_all


def main() -> None:
    parser = argparse.ArgumentParser(description="老照片依据核查台 CLI")
    parser.add_argument("--db", default=None, help="SQLite 路径（默认取 DB_PATH 或 data/archive.db）")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="创建表结构")

    seed = sub.add_parser("seed-sample", help="把 samples/ 下的样例 CSV 导入数据库")
    seed.add_argument("--if-empty", action="store_true", help="仅当 basis 表为空时导入")
    seed.add_argument(
        "--batch",
        default="sample_basis.csv",
        help="样例文件名（默认 sample_basis.csv）",
    )

    sub.add_parser("reset", help="清空全部业务数据")

    args = parser.parse_args()
    db_path = args.db or default_db_path()
    init_db(db_path)

    if args.command == "init-db":
        print(f"[ok] 数据库已就绪：{db_path}")
        return

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        if args.command == "seed-sample":
            if args.if_empty:
                count = conn.execute("SELECT COUNT(*) FROM basis").fetchone()[0]
                if count:
                    print(f"[skip] basis 表已有 {count} 条记录，跳过样例自动载入")
                    return
            sample_path = SAMPLES_DIR / args.batch
            summary = import_csv_file(conn, sample_path, kind="sample")
            print(
                f"[ok] 已载入 {summary['filename']}："
                f"新增 {summary['inserted']}，替换 {summary['replaced']}，"
                f"照片 {summary['photo_count']}，依据 {summary['basis_count']}"
            )
        elif args.command == "reset":
            reset_all(conn)
            print(f"[ok] 已清空 {db_path} 中的全部业务数据")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
