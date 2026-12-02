"""判定引擎与 CSV 解析的单元测试。"""

import unittest
from pathlib import Path

from app.analysis import analyze_rows, build_checklist_csv, checklist_dicts
from app.csv_format import (
    CHECKLIST_HEADERS,
    parse_basis_csv,
    render_checklist,
    split_refs,
)

SAMPLES = Path(__file__).resolve().parent.parent / "samples"


def rows_from_sample(name: str) -> list[dict]:
    raw_rows = parse_basis_csv((SAMPLES / name).read_bytes())
    assert not any(r.errors for r in raw_rows), [e for r in raw_rows for e in r.errors]
    return [
        {
            "photo_no": r.photo_no,
            "basis_no": r.basis_no,
            "year_start": r.year_start,
            "year_end": r.year_end,
            "refs": r.refs,
        }
        for r in raw_rows
    ]


class SampleAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.analysis = analyze_rows(rows_from_sample("sample_basis.csv"))

    def test_sample_totals(self):
        a = self.analysis
        self.assertEqual(a["photo_count"], 5)
        self.assertEqual(a["basis_count"], 18)
        self.assertEqual(a["pair_count"], 11)
        self.assertEqual(a["pending_count"], 3)
        pending_photos = {p["photo_no"] for p in a["pending"]}
        self.assertEqual(pending_photos, {"ZP-002", "ZP-003", "ZP-004"})

    def test_zp001_four_cross_chain_pairs(self):
        pairs = [p for p in self.analysis["pairs"] if p["photo_no"] == "ZP-001"]
        keys = {(p["basis_a"], p["basis_b"]) for p in pairs}
        self.assertEqual(
            keys,
            {
                ("JD-01", "JD-02"),
                ("JD-01", "YJ-02"),
                ("JD-02", "YJ-01"),
                ("YJ-01", "YJ-02"),
            },
        )
        first = next(p for p in pairs if (p["basis_a"], p["basis_b"]) == ("JD-01", "JD-02"))
        self.assertEqual((first["overlap_start"], first["overlap_end"]), (1932, 1934))
        self.assertEqual(first["originals_a"], "YJ-01")
        self.assertEqual(first["originals_b"], "YJ-02")

    def test_zp005_multi_origin_and_inclusive_boundary(self):
        pairs = [p for p in self.analysis["pairs"] if p["photo_no"] == "ZP-005"]
        self.assertEqual(len(pairs), 7)
        multi = next(p for p in pairs if (p["basis_a"], p["basis_b"]) == ("E1", "E2"))
        self.assertEqual(multi["originals_a"], "O6;O7")
        self.assertEqual(multi["originals_b"], "O8")
        self.assertEqual(multi["overlap_range"], "1965-1968")
        # 端点相接（1965 同时是 O6 结束年与 E2 起始年），含首尾 → 有交集
        boundary = next(p for p in pairs if (p["basis_a"], p["basis_b"]) == ("E2", "O6"))
        self.assertEqual(boundary["overlap_range"], "1965-1965")

    def test_shared_original_pairs_excluded(self):
        # ZP-002 所有依据追溯到同一原件 O3，不应出现任何依据对
        self.assertFalse(
            [p for p in self.analysis["pairs"] if p["photo_no"] == "ZP-002"]
        )

    def test_second_batch_turns_zp004_into_pairs(self):
        rows = rows_from_sample("sample_basis.csv") + rows_from_sample("sample_second_batch.csv")
        a = analyze_rows(rows)
        zp004 = [p for p in a["pairs"] if p["photo_no"] == "ZP-004"]
        self.assertEqual(len(zp004), 2)
        self.assertEqual(a["pending_count"], 2)
        self.assertEqual(a["pair_count"], 13)

    def test_checklist_csv_marks_pending(self):
        csv_text, stats = build_checklist_csv(rows_from_sample("sample_basis.csv"))
        self.assertEqual(stats["pair_count"], 11)
        self.assertEqual(stats["pending_count"], 3)
        lines = csv_text.splitlines()
        self.assertEqual(lines[0].split(","), CHECKLIST_HEADERS)
        pending_rows = [ln for ln in lines[1:] if ",待补证," in ln]
        self.assertEqual(len(pending_rows), 3)
        self.assertTrue(any("ZP-004" in ln for ln in pending_rows))
        self.assertIn("ZP-001", csv_text)
        self.assertIn("1932-1934", csv_text)
        self.assertIn("YJ-01", csv_text)


class SyntheticRuleTests(unittest.TestCase):
    def test_no_overlap_years_excluded(self):
        rows = [
            {"photo_no": "P", "basis_no": "A", "year_start": 1900, "year_end": 1910, "refs": ["OA"]},
            {"photo_no": "P", "basis_no": "OA", "year_start": 1895, "year_end": 1912, "refs": []},
            {"photo_no": "P", "basis_no": "B", "year_start": 1920, "year_end": 1930, "refs": ["OB"]},
            {"photo_no": "P", "basis_no": "OB", "year_start": 1915, "year_end": 1935, "refs": []},
        ]
        a = analyze_rows(rows)
        self.assertEqual(a["pair_count"], 0)
        self.assertEqual(a["pending"][0]["photo_no"], "P")

    def test_touching_endpoints_overlap_inclusive(self):
        rows = [
            {"photo_no": "P", "basis_no": "A", "year_start": 1900, "year_end": 1910, "refs": []},
            {"photo_no": "P", "basis_no": "B", "year_start": 1910, "year_end": 1920, "refs": []},
        ]
        a = analyze_rows(rows)
        self.assertEqual(a["pair_count"], 1)
        self.assertEqual(a["pairs"][0]["overlap_range"], "1910-1910")

    def test_shared_original_via_chain_excluded(self):
        rows = [
            {"photo_no": "P", "basis_no": "A", "year_start": 1900, "year_end": 1920, "refs": ["M"]},
            {"photo_no": "P", "basis_no": "M", "year_start": 1905, "year_end": 1915, "refs": ["O"]},
            {"photo_no": "P", "basis_no": "B", "year_start": 1908, "year_end": 1912, "refs": ["M"]},
            {"photo_no": "P", "basis_no": "O", "year_start": 1900, "year_end": 1925, "refs": []},
        ]
        a = analyze_rows(rows)
        # A 与 B 都追溯到 O；A/M、B/M、M/O 等所有组合共享原件 → 0 对
        self.assertEqual(a["pair_count"], 0)

    def test_pending_dicts_have_marker(self):
        a = analyze_rows(
            [{"photo_no": "Q", "basis_no": "X", "year_start": 2000, "year_end": 2001, "refs": []}]
        )
        records = checklist_dicts(a)
        self.assertEqual(records[0]["核查状态"], "待补证")
        self.assertEqual(records[0]["照片号"], "Q")
        self.assertIn("待补证", render_checklist(records))


class CsvParsingTests(unittest.TestCase):
    def test_split_refs_separators_and_dedup(self):
        self.assertEqual(split_refs("A;B、C，D|E/F G"), ["A", "B", "C", "D", "E", "F", "G"])
        self.assertEqual(split_refs("  A ; A;;B "), ["A", "B"])
        self.assertEqual(split_refs(""), [])
        self.assertEqual(split_refs(None), [])

    def test_four_column_range_header_and_gbk(self):
        content = "照片号,依据号,起止年份（含首尾）,引用依据号\nP1,B1,1930—1940,O1\nP1,O1,1929-1941,\n"
        raw = parse_basis_csv(content.encode("gbk"))
        self.assertFalse([e for r in raw for e in r.errors])
        self.assertEqual(raw[0].year_start, 1930)
        self.assertEqual(raw[0].year_end, 1940)
        self.assertEqual(raw[0].refs, ["O1"])
        self.assertEqual(raw[1].refs, [])

    def test_headerless_five_columns(self):
        content = "P1,B1,1930,1940,O1;O2\nP1,O1,1920,1945,\nP1,O2,1925,1950,\n"
        raw = parse_basis_csv(content)
        self.assertFalse([e for r in raw for e in r.errors])
        self.assertEqual(raw[0].photo_no, "P1")
        self.assertEqual(raw[0].refs, ["O1", "O2"])

    def test_bad_year_collected_as_row_error(self):
        raw = parse_basis_csv("照片号,依据号,起始年,结束年,引用\nP1,B1,abc,1940,\n")
        self.assertTrue(raw[0].errors)


if __name__ == "__main__":
    unittest.main()
