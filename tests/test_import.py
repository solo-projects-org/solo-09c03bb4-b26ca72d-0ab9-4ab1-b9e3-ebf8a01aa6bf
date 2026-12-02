"""原子批次导入与合并/退回语义测试。"""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.db import init_db
from app.graph import build_nodes, graph_errors
from app.importer import BatchRejected, import_csv_text, reset_all

SAMPLES = Path(__file__).resolve().parent.parent / "samples"
SAMPLE_CSV = (SAMPLES / "sample_basis.csv").read_bytes()
SECOND_CSV = (SAMPLES / "sample_second_batch.csv").read_bytes()
BAD_MISSING = (SAMPLES / "bad_missing_ref.csv").read_bytes()
BAD_CYCLE = (SAMPLES / "bad_cycle.csv").read_bytes()


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "test.db")
        init_db(self.db_path)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def count_basis(self):
        return self.conn.execute("SELECT COUNT(*) FROM basis").fetchone()[0]

    def test_import_sample_then_merge_second_batch(self):
        summary = import_csv_text(self.conn, SAMPLE_CSV, filename="sample_basis.csv")
        self.assertEqual(summary["inserted"], 18)
        self.assertEqual(summary["replaced"], 0)
        self.assertEqual(self.count_basis(), 18)

        # 重复导入同一批：全部走替换，不产生重复行
        again = import_csv_text(self.conn, SAMPLE_CSV, filename="sample_basis.csv")
        self.assertEqual(again["inserted"], 0)
        self.assertEqual(again["replaced"], 18)
        self.assertEqual(self.count_basis(), 18)

        second = import_csv_text(self.conn, SECOND_CSV, filename="second.csv")
        self.assertEqual(second["inserted"], 2)  # D2、D9
        self.assertEqual(second["replaced"], 1)  # D1 同号替换
        self.assertEqual(self.count_basis(), 20)

        d1 = self.conn.execute(
            "SELECT year_start, year_end FROM basis WHERE photo_no='ZP-004' AND basis_no='D1'"
        ).fetchone()
        self.assertEqual((d1["year_start"], d1["year_end"]), (2000, 2010))

        batches = self.conn.execute("SELECT status, COUNT(*) c FROM batches GROUP BY status").fetchall()
        self.assertEqual({r["status"]: r["c"] for r in batches}, {"accepted": 3})

    def test_missing_ref_batch_rejected_and_original_kept(self):
        import_csv_text(self.conn, SAMPLE_CSV)
        before = self.count_basis()
        with self.assertRaises(BatchRejected) as ctx:
            import_csv_text(self.conn, BAD_MISSING, filename="bad_missing.csv")
        self.assertTrue(any("缺失引用" in e and "XB-09" in e for e in ctx.exception.errors))
        # 整批退回：依据表原样
        self.assertEqual(self.count_basis(), before)
        # 坏批的 ZP-900 不得进入库
        self.assertIsNone(
            self.conn.execute("SELECT 1 FROM basis WHERE photo_no='ZP-900'").fetchone()
        )
        # 留下 rejected 审计记录
        row = self.conn.execute(
            "SELECT status, message FROM batches WHERE filename='bad_missing.csv'"
        ).fetchone()
        self.assertEqual(row["status"], "rejected")
        self.assertIn("XB-09", row["message"])

    def test_cycle_batch_rejected(self):
        import_csv_text(self.conn, SAMPLE_CSV)
        with self.assertRaises(BatchRejected) as ctx:
            import_csv_text(self.conn, BAD_CYCLE, filename="bad_cycle.csv")
        self.assertTrue(any("循环" in e and "CY-A" in e for e in ctx.exception.errors))
        self.assertEqual(self.count_basis(), 18)
        self.assertIsNone(
            self.conn.execute("SELECT 1 FROM basis WHERE photo_no='ZP-901'").fetchone()
        )

    def test_cycle_introduced_by_replacement_also_rejected(self):
        # 先导入两条正常互相不引用的依据，再用新批把其中一条改成引用另一条并制造环
        csv1 = "照片号,依据号,起始年,结束年,引用依据号\nP1,A,1900,1910,\nP1,B,1901,1911,\n"
        import_csv_text(self.conn, csv1.encode(), filename="p1.csv")
        # 新批替换 A 引用 B，替换 B 引用 A → 合并后成环，整批退回，A/B 仍是原件
        csv2 = (
            "照片号,依据号,起始年,结束年,引用依据号\n"
            "P1,A,1900,1910,B\n"
            "P1,B,1901,1911,A\n"
        )
        with self.assertRaises(BatchRejected):
            import_csv_text(self.conn, csv2.encode(), filename="p2.csv")
        rows = {
            r["basis_no"]: r
            for r in self.conn.execute("SELECT basis_no, refs_json FROM basis WHERE photo_no='P1'")
        }
        self.assertEqual(rows["A"]["refs_json"], "[]")
        self.assertEqual(rows["B"]["refs_json"], "[]")

    def test_duplicate_key_within_batch_rejected(self):
        csv_text = (
            "照片号,依据号,起始年,结束年,引用\nP1,A,1900,1910,\nP1,A,1901,1911,\n"
        )
        with self.assertRaises(BatchRejected) as ctx:
            import_csv_text(self.conn, csv_text.encode(), filename="dup.csv")
        self.assertTrue(any("重复" in e for e in ctx.exception.errors))
        self.assertEqual(self.count_basis(), 0)

    def test_structural_error_rejected(self):
        csv_text = "照片号,依据号,起始年,结束年,引用\nP1,A,not-a-year,1910,\n"
        with self.assertRaises(BatchRejected):
            import_csv_text(self.conn, csv_text.encode(), filename="bad-year.csv")
        self.assertEqual(self.count_basis(), 0)

    def test_graph_errors_on_merged_view(self):
        rows = [
            {"photo_no": "P", "basis_no": "A", "year_start": 1, "year_end": 2, "refs": ["M"]},
            {"photo_no": "P", "basis_no": "M", "year_start": 1, "year_end": 2, "refs": ["A"]},
        ]
        errors = graph_errors(build_nodes(rows))
        self.assertTrue(any("循环" in e for e in errors))

    def test_reset(self):
        import_csv_text(self.conn, SAMPLE_CSV)
        reset_all(self.conn)
        self.assertEqual(self.count_basis(), 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM batches").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
