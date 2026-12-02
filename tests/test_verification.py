"""查验签注语义测试：多原件判定、版本归属、跨清单复用、旧清单兼容。"""

import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from app import create_app
from app.analysis import (
    CHECK_MATCH,
    CHECK_MISMATCH,
    CHECK_UNKNOWN,
    VERIFY_MATCH,
    VERIFY_MISMATCH,
    analyze_rows,
    build_checklist_csv,
)
from app.csv_format import CHECKLIST_HEADERS, parse_basis_csv
from app.db import init_db
from app.verifications import record_verification

SAMPLES = Path(__file__).resolve().parent.parent / "samples"


def sample_rows(name: str) -> list[dict]:
    raw = parse_basis_csv((SAMPLES / name).read_bytes())
    return [
        {
            "photo_no": row.photo_no,
            "basis_no": row.basis_no,
            "year_start": row.year_start,
            "year_end": row.year_end,
            "refs": row.refs,
            "source_batch_id": 1,
        }
        for row in raw
    ]


class MultiOriginalCheckTests(unittest.TestCase):
    """依据对按追溯到的全部原件判定，而非只看一条。"""

    def setUp(self):
        rows = sample_rows("sample_basis.csv")
        # 手工给每行一个批次号（样例本身没有批次列）
        self.rows = rows
        self.analysis = analyze_rows(rows)
        self.zp005 = [
            p
            for p in self.analysis["pairs"]
            if p["photo_no"] == "ZP-005" and p["basis_a"] == "E1" and p["basis_b"] == "E2"
        ][0]
        self.assertEqual(sorted(self.zp005["originals_a"].split(";")), ["O6", "O7"])

    def _verifications(self, results: dict[tuple[str, str, int], str]):
        return results

    def test_all_originals_match_marks_complete(self):
        verifications = {
            ("ZP-005", "O6", 1): VERIFY_MATCH,
            ("ZP-005", "O7", 1): VERIFY_MATCH,
            ("ZP-005", "O8", 1): VERIFY_MATCH,
        }
        a = analyze_rows(self.rows, verifications)
        pair = next(
            p
            for p in a["pairs"]
            if p["basis_a"] == "E1" and p["basis_b"] == "E2"
        )
        self.assertEqual(pair["check_status"], CHECK_MATCH)
        self.assertIn("O6（批次 1）相符", pair["check_details"])
        self.assertIn("O7（批次 1）相符", pair["check_details"])
        self.assertIn("O8（批次 1）相符", pair["check_details"])

    def test_one_mismatch_among_multiple_marks_recheck(self):
        verifications = {
            ("ZP-005", "O6", 1): VERIFY_MATCH,
            ("ZP-005", "O7", 1): VERIFY_MISMATCH,
            ("ZP-005", "O8", 1): VERIFY_MATCH,
        }
        a = analyze_rows(self.rows, verifications)
        pair = next(
            p for p in a["pairs"] if p["basis_a"] == "E1" and p["basis_b"] == "E2"
        )
        self.assertEqual(pair["check_status"], CHECK_MISMATCH)
        self.assertIn("O7（批次 1）不符", pair["check_details"])

    def test_partial_signatures_stay_pending(self):
        verifications = {("ZP-005", "O6", 1): VERIFY_MATCH}
        a = analyze_rows(self.rows, verifications)
        pair = next(
            p for p in a["pairs"] if p["basis_a"] == "E1" and p["basis_b"] == "E2"
        )
        self.assertEqual(pair["check_status"], CHECK_UNKNOWN)

    def test_mismatch_wins_over_unknown(self):
        verifications = {("ZP-005", "O6", 1): VERIFY_MISMATCH}
        a = analyze_rows(self.rows, verifications)
        pair = next(
            p for p in a["pairs"] if p["basis_a"] == "E1" and p["basis_b"] == "E2"
        )
        self.assertEqual(pair["check_status"], CHECK_MISMATCH)

    def test_check_columns_in_csv(self):
        verifications = {
            ("ZP-005", "O6", 1): VERIFY_MATCH,
            ("ZP-005", "O7", 1): VERIFY_MATCH,
            ("ZP-005", "O8", 1): VERIFY_MATCH,
        }
        csv_text, stats = build_checklist_csv(self.rows, verifications)
        self.assertEqual(csv_text.splitlines()[0].split(","), CHECKLIST_HEADERS)
        # ZP-005 的 7 个依据对全部只涉及 O6/O7/O8，三件原件都相符 → 全部查齐
        self.assertEqual(stats["check_match_count"], 7)
        self.assertEqual(stats["check_mismatch_count"], 0)
        self.assertIn("查验状态", csv_text)


class VersionAttributionTests(unittest.TestCase):
    """同号依据的新批次是新版本，旧签注不得沿用。"""

    def test_new_batch_same_years_is_new_version(self):
        old_rows = [
            {
                "photo_no": "P1",
                "basis_no": "A",
                "year_start": 1900,
                "year_end": 1910,
                "refs": [],
                "source_batch_id": 1,
            },
            {
                "photo_no": "P1",
                "basis_no": "B",
                "year_start": 1905,
                "year_end": 1915,
                "refs": [],
                "source_batch_id": 1,
            },
        ]
        # 新批替换 A，年代完全相同，但入库批次变成 2
        new_rows = [
            {
                "photo_no": "P1",
                "basis_no": "A",
                "year_start": 1900,
                "year_end": 1910,
                "refs": [],
                "source_batch_id": 2,
            },
            {
                "photo_no": "P1",
                "basis_no": "B",
                "year_start": 1905,
                "year_end": 1915,
                "refs": [],
                "source_batch_id": 1,
            },
        ]
        verifications = {("P1", "A", 1): VERIFY_MATCH}
        old_analysis = analyze_rows(old_rows, verifications)
        new_analysis = analyze_rows(new_rows, verifications)
        old_pair = old_analysis["pairs"][0]
        new_pair = new_analysis["pairs"][0]
        self.assertEqual(old_pair["check_status"], CHECK_UNKNOWN)  # B 尚未签注
        self.assertEqual(
            next(
                item["check"]
                for item in old_pair["originals_checked"]
                if item["original_no"] == "A"
            ),
            CHECK_MATCH,
        )
        # 新版本 A 没有签注 → 待查，旧签注不沿用
        self.assertEqual(new_pair["check_status"], CHECK_UNKNOWN)
        self.assertIn("A（批次 2）待查", new_pair["check_details"])

    def test_new_version_match_keeps_old_version_signature(self):
        rows = [
            {
                "photo_no": "P1",
                "basis_no": "A",
                "year_start": 1900,
                "year_end": 1910,
                "refs": [],
                "source_batch_id": 2,
            },
            {
                "photo_no": "P1",
                "basis_no": "B",
                "year_start": 1905,
                "year_end": 1915,
                "refs": [],
                "source_batch_id": 1,
            },
        ]
        verifications = {("P1", "A", 2): VERIFY_MATCH, ("P1", "B", 1): VERIFY_MATCH}
        a = analyze_rows(rows, verifications)
        self.assertEqual(a["pairs"][0]["check_status"], CHECK_MATCH)


class LegacySnapshotTests(unittest.TestCase):
    """升级前的清单快照没有入库批次：版本未知、只供查看、可照常下载。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "legacy.db")
        self.app = create_app({"DB_PATH": self.db_path, "TESTING": True})
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def _insert_legacy_report(self):
        legacy_rows = [
            {
                "photo_no": "P1",
                "basis_no": "A",
                "year_start": 1900,
                "year_end": 1910,
                "refs_json": "[]",
            },
            {
                "photo_no": "P1",
                "basis_no": "B",
                "year_start": 1905,
                "year_end": 1915,
                "refs_json": "[]",
            },
        ]
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            """
            INSERT INTO reports (created_at, started_at, finished_at, status,
                                 snapshot_json, csv_text, photo_count, basis_count,
                                 pair_count, pending_photo_count, message)
            VALUES ('2026-01-01 00:00:00+0800', '2026-01-01 00:00:00+0800',
                    '2026-01-01 00:00:01+0800', 'ready', ?, '', 1, 2, 1, 0, '')
            """,
            (json.dumps(legacy_rows, ensure_ascii=False),),
        )
        conn.commit()
        conn.close()

    def test_legacy_report_marks_unknown_and_cannot_be_signed(self):
        self._insert_legacy_report()
        html = self.client.get("/reports/1").get_data(as_text=True)
        self.assertIn("版本未知", html)
        self.assertIn("只供查看", html)
        # 下载照常可用（旧版快照沿用旧列头，页面已注明版本未知、只供查看）
        resp = self.client.get("/reports/1/download")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("P1", resp.data.decode("utf-8-sig"))
        # 尝试签注被拒绝且不落库
        resp = self.client.post(
            "/verify",
            data={
                "photo_no": "P1",
                "original_no": "A",
                "source_batch_id": "",
                "result": VERIFY_MATCH,
            },
            follow_redirects=True,
        )
        self.assertIn("版本未知", resp.get_data(as_text=True))
        self.assertEqual(
            self.client.get("/api/verifications").get_json()["verifications"], []
        )

    def test_legacy_snapshot_analysis_is_unknown(self):
        rows = [
            {"photo_no": "P1", "basis_no": "A", "year_start": 1900,
             "year_end": 1910, "refs": []},
            {"photo_no": "P1", "basis_no": "B", "year_start": 1905,
             "year_end": 1915, "refs": []},
        ]
        a = analyze_rows(rows, {("P1", "A", 1): VERIFY_MATCH})
        self.assertEqual(a["pairs"][0]["check_status"], CHECK_UNKNOWN)
        self.assertIn("版本未知", a["pairs"][0]["check_details"])
        # 签注键不同版本，绝不命中
        self.assertFalse(
            [x for x in a["pairs"][0]["originals_checked"] if x["check"] == CHECK_MATCH]
        )


class WebVerificationFlowTests(unittest.TestCase):
    """HTTP 全流程：清单预览里登记、跨清单复用、新批替换后待查。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        db_path = str(Path(self.tmp.name) / "web.db")
        self.app = create_app({"DB_PATH": db_path, "TESTING": True})
        self.client = self.app.test_client()
        self.db_path = db_path

    def tearDown(self):
        self.tmp.cleanup()

    def upload(self, name: str):
        data = (SAMPLES / name).read_bytes()
        return self.client.post(
            "/api/upload",
            data={"file": (io.BytesIO(data), name)},
            content_type="multipart/form-data",
        )

    def station_payload(self, original_no: str, batch: int, result: str) -> dict:
        return {
            "station_count": "1",
            "photo_no_0": "ZP-001",
            "original_no_0": original_no,
            "source_batch_id_0": str(batch),
            "result_0": result,
        }

    def test_signature_recorded_from_preview_and_reused_across_reports(self):
        self.assertEqual(self.upload("sample_basis.csv").status_code, 200)
        self.assertEqual(
            self.client.post("/tabulate", follow_redirects=False).status_code, 302
        )
        html = self.client.get("/reports/1").get_data(as_text=True)
        self.assertIn("原件查验登记", html)
        self.assertIn("YJ-01", html)

        # 从清单预览 POST 两份原件签注
        resp = self.client.post(
            "/reports/1/verify",
            data={
                "station_count": "2",
                "photo_no_0": "ZP-001",
                "original_no_0": "YJ-01",
                "source_batch_id_0": "1",
                "result_0": VERIFY_MATCH,
                "note_0": "原件年代一致",
                "photo_no_1": "ZP-001",
                "original_no_1": "YJ-02",
                "source_batch_id_1": "1",
                "result_1": VERIFY_MATCH,
            },
            follow_redirects=False,
        )
        self.assertEqual(resp.status_code, 302)
        state = self.client.get("/api/state").get_json()
        # ZP-001 四个跨链依据对全部查齐
        self.assertEqual(state["checks"]["查齐"], 4)

        detail = self.client.get("/reports/1").get_data(as_text=True)
        self.assertIn("原件年代一致", detail)
        self.assertEqual(len(self.client.get("/api/verifications").get_json()["verifications"]), 2)

        # 新建第二份清单（同一批数据）：签注按版本复用，仍为查齐
        self.client.post("/tabulate", follow_redirects=False)
        detail2 = self.client.get("/reports/2").get_data(as_text=True)
        self.assertIn("YJ-01", detail2)
        self.assertIn("相符", detail2)
        state2 = self.client.get("/api/state").get_json()
        self.assertEqual(state2["checks"]["查齐"], 4)

    def test_same_number_replacement_new_version_pending(self):
        self.upload("sample_basis.csv")
        self.client.post("/tabulate", follow_redirects=False)
        html = self.client.get("/reports/1").get_data(as_text=True)
        # ZP-004/D1 在首批是原件，但无依据对（待补证），不入签注站
        self.assertIn("待补证", html)

        self.upload("sample_second_batch.csv")
        self.assertEqual(
            self.client.post("/tabulate", follow_redirects=False).status_code, 302
        )
        detail2 = self.client.get("/reports/2").get_data(as_text=True)
        # 新版本 D1 的入库批次为 2，旧清单 #1 即便后来签注也不应命中它
        self.assertIn("入库批次", detail2)
        state = self.client.get("/api/state").get_json()
        self.assertGreater(state["checks"]["待查"], 0)

        # 签注新版本 D1（批次 2）属性为相符：ZP-004 的依据对需 D1+D9 都相符才查齐
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            record_verification(
                conn,
                photo_no="ZP-004",
                original_no="D1",
                source_batch_id=2,
                result=VERIFY_MATCH,
            )
            record_verification(
                conn,
                photo_no="ZP-004",
                original_no="D9",
                source_batch_id=2,
                result=VERIFY_MATCH,
            )
        finally:
            conn.close()
        state = self.client.get("/api/state").get_json()
        self.assertEqual(state["checks"]["查齐"], 2)

        # 旧清单 #1 的快照中没有 D1/D9 依据对，查验列不受影响（仍仅 ZP-001 的 4 对 + 待补证）
        detail1 = self.client.get("/reports/1").get_data(as_text=True)
        self.assertNotIn("D9", detail1)

    def test_cannot_sign_version_not_in_report_snapshot(self):
        self.upload("sample_basis.csv")
        self.client.post("/tabulate", follow_redirects=False)
        # 尝试给一个不在快照/年份不匹配的版本签注（伪造 source_batch_id=99）
        resp = self.client.post(
            "/reports/1/verify",
            data={
                "station_count": "1",
                "photo_no_0": "ZP-001",
                "original_no_0": "YJ-01",
                "source_batch_id_0": "99",
                "result_0": VERIFY_MATCH,
            },
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            self.client.get("/api/verifications").get_json()["verifications"], []
        )

    def test_report_download_includes_check_columns_and_reflects_signature(self):
        self.upload("sample_basis.csv")
        self.client.post("/tabulate", follow_redirects=False)
        csv_before = self.client.get("/reports/1/download").get_data(as_text=True)
        self.assertIn("查验状态", csv_before)
        self.assertIn("待查", csv_before)

        self.client.post(
            "/reports/1/verify",
            data={
                "station_count": "1",
                "photo_no_0": "ZP-001",
                "original_no_0": "YJ-01",
                "source_batch_id_0": "1",
                "result_0": VERIFY_MATCH,
            },
        )
        csv_after = self.client.get("/reports/1/download").get_data(as_text=True)
        # 清单构成不变（行数一致），查验状态按签注更新
        self.assertEqual(csv_before.count("\r\n"), csv_after.count("\r\n"))
        self.assertIn("相符", csv_after)

    def test_zero_known_versions_still_renders(self):
        # 无依据对时，查验登记区给出说明而不报错
        resp = self.client.get("/reports")
        self.assertEqual(resp.status_code, 200)

    def test_reset_clears_verifications(self):
        self.upload("sample_basis.csv")
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            record_verification(
                conn,
                photo_no="ZP-001",
                original_no="YJ-01",
                source_batch_id=1,
                result=VERIFY_MATCH,
            )
        finally:
            conn.close()
        self.client.post("/reset", follow_redirects=False)
        self.assertEqual(
            self.client.get("/api/verifications").get_json()["verifications"], []
        )


class ImportBatchVersionTests(unittest.TestCase):
    """导入时每次替换都写入新批次号，构成新的原件版本。"""

    def test_replacement_gets_new_batch_id(self):
        from app.db import init_db
        from app.importer import import_csv_text

        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "imp.db")
            init_db(db_path)
            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            try:
                first = import_csv_text(conn, (SAMPLES / "sample_basis.csv").read_bytes())
                batch1 = conn.execute(
                    "SELECT source_batch_id FROM basis WHERE photo_no='ZP-004' AND basis_no='D1'"
                ).fetchone()[0]
                self.assertEqual(batch1, first["batch_id"])
                second = import_csv_text(
                    conn, (SAMPLES / "sample_second_batch.csv").read_bytes()
                )
                batch2 = conn.execute(
                    "SELECT source_batch_id FROM basis WHERE photo_no='ZP-004' AND basis_no='D1'"
                ).fetchone()[0]
                self.assertEqual(batch2, second["batch_id"])
                self.assertNotEqual(batch1, batch2)
                # D9 新补录在同一新批
                self.assertEqual(
                    conn.execute(
                        "SELECT source_batch_id FROM basis WHERE photo_no='ZP-004' AND basis_no='D9'"
                    ).fetchone()[0],
                    second["batch_id"],
                )
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
