"""HTTP 层与制表快照语义测试（Flask test client）。"""

import io
import json
import tempfile
import unittest
from pathlib import Path

from app import create_app

SAMPLES = Path(__file__).resolve().parent.parent / "samples"


class WebFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "web.db")
        self.app = create_app({"DB_PATH": self.db_path, "TESTING": True})
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def _upload_file(self, name: str):
        data = (SAMPLES / name).read_bytes()
        return self.client.post(
            "/api/upload",
            data={"file": (io.BytesIO(data), name)},
            content_type="multipart/form-data",
        )

    def test_health_and_index(self):
        resp = self.client.get("/healthz")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()["ok"])
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("老照片依据核查台", resp.get_data(as_text=True))

    def test_api_upload_sample_and_state(self):
        resp = self._upload_file("sample_basis.csv")
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        payload = resp.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["summary"]["inserted"], 18)
        totals = payload["state"]["totals"]
        self.assertEqual(
            totals,
            {"photo_count": 5, "basis_count": 18, "pair_count": 11, "pending_count": 3},
        )

        state = self.client.get("/api/state").get_json()
        self.assertEqual(state["totals"]["pair_count"], 11)

    def test_export_csv_content_and_bom(self):
        self._upload_file("sample_basis.csv")
        resp = self.client.get("/export.csv")
        self.assertEqual(resp.status_code, 200)
        body = resp.data
        self.assertTrue(body.startswith(b"\xef\xbb\xbf"), "CSV 应带 UTF-8 BOM")
        text = body.decode("utf-8-sig")
        self.assertIn("照片号,核查状态,依据号A", text)
        self.assertIn("待补证", text)
        self.assertIn("ZP-001", text)
        self.assertIn("1932-1934", text)
        self.assertIn("YJ-01", text)
        self.assertIn("attachment", resp.headers["Content-Disposition"])

    def test_bad_batch_api_returns_400_and_keeps_data(self):
        self._upload_file("sample_basis.csv")
        resp = self._upload_file("bad_missing_ref.csv")
        self.assertEqual(resp.status_code, 400)
        errors = resp.get_json()["errors"]
        self.assertTrue(any("缺失引用" in e for e in errors))
        state = self.client.get("/api/state").get_json()
        self.assertEqual(state["totals"]["basis_count"], 18)

        # 循环坏批走网页表单：302 重定向回首页并带错误闪存
        resp = self.client.post(
            "/upload",
            data={"file": (io.BytesIO((SAMPLES / "bad_cycle.csv").read_bytes()), "bad_cycle.csv")},
            content_type="multipart/form-data",
            follow_redirects=False,
        )
        self.assertEqual(resp.status_code, 302)
        state = self.client.get("/api/state").get_json()
        self.assertEqual(state["totals"]["basis_count"], 18)

    def test_paste_csv_text_upload(self):
        csv_text = (
            "照片号,依据号,起始年,结束年,引用依据号\n"
            "T1,A,1900,1910,\n"
            "T1,B,1905,1915,\n"
        )
        resp = self.client.post("/api/upload", json={"csv": csv_text})
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertEqual(resp.get_json()["state"]["totals"]["pair_count"], 1)

    def test_tabulate_snapshot_is_immutable_after_later_correction(self):
        self._upload_file("sample_basis.csv")

        # 开始制表：创建快照清单 #1
        resp = self.client.post("/tabulate", data={}, follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/reports/1", resp.headers["Location"])

        detail = self.client.get("/reports/1")
        self.assertEqual(detail.status_code, 200)
        self.assertIn("整册核查清单 #1", detail.get_data(as_text=True))

        report_csv = self.client.get("/reports/1/download").get_data(as_text=True)
        self.assertIn("待补证", report_csv)
        # 快照中 ZP-004 只有 D1，尚无 D2/D9
        self.assertNotIn("D9", report_csv)
        self.assertIn("ZP-004", report_csv)

        # 制表之后上传第二批（补录 D2/D9、替换 D1）——属于“制表期间仍可更正”
        resp = self._upload_file("sample_second_batch.csv")
        self.assertEqual(resp.status_code, 200)

        # 历史清单仍采用开始制表时的依据：内容不变
        old_csv = self.client.get("/reports/1/download").get_data(as_text=True)
        self.assertEqual(old_csv, report_csv)
        self.assertNotIn("D9", old_csv)

        # 即时清单反映最新数据：ZP-004 出现新依据对与 D9
        live = self.client.get("/export.csv").get_data(as_text=True)
        self.assertIn("D9", live)
        self.assertIn("D1,D9,2000,2008,2000-2008,D1,D9", live.replace("\r\n", "\n"))

        # 新制表 #2 采用最新依据：13 对、2 待补证
        resp = self.client.post("/tabulate", data={"download": "1"})
        self.assertEqual(resp.status_code, 200)
        new_csv = resp.data.decode("utf-8-sig")
        self.assertIn("D9", new_csv)
        self.assertIn("D1,D9,2000,2008,2000-2008,D1,D9", new_csv.replace("\r\n", "\n"))

        records_page = self.client.get("/reports").get_data(as_text=True)
        self.assertIn("11", records_page)  # 报告 #1 的对数
        self.assertIn("13", records_page)  # 报告 #2 的对数

    def test_sample_file_download_and_seed_route(self):
        resp = self.client.get("/sample-files/sample_basis.csv")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("照片号", resp.data.decode("utf-8-sig"))
        resp.close()

        resp = self.client.get("/sample-files/../../etc/passwd")
        self.assertIn(resp.status_code, (404, 308))  # 路由白名单/规范化拦截
        resp.close()
        resp = self.client.get("/sample-files/nope.csv")
        self.assertEqual(resp.status_code, 404)
        resp.close()

        # 一键载入样例（网页表单路由）
        resp = self.client.post("/seed-sample/sample_basis.csv", follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.client.get("/api/state").get_json()["totals"]["basis_count"], 18)

    def test_reset_clears_data(self):
        self._upload_file("sample_basis.csv")
        resp = self.client.post("/reset", follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        totals = self.client.get("/api/state").get_json()["totals"]
        self.assertEqual(totals, {"photo_count": 0, "basis_count": 0, "pair_count": 0, "pending_count": 0})

    def test_upload_without_content_400(self):
        resp = self.client.post("/api/upload", data={})
        self.assertEqual(resp.status_code, 400)


if __name__ == "__main__":
    unittest.main()
