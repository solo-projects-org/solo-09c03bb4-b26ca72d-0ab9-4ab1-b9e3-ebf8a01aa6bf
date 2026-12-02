"""上传 CSV 的宽容解析与整册核查清单 CSV 渲染。

输入列（中文表头或英文别名均可，也支持无表头按位置）：
    照片号, 依据号, 起始年, 结束年, 引用依据号
或四列写法（“起止年份”为区间）：
    照片号, 依据号, 起止年份(如 1930-1940), 引用依据号
“引用依据号”可在一个字段内写多条，分隔符支持 ; ； 、 , ， | / 空白。
引用字段留空表示该依据本身就是原件。
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field

# ---- 表头别名（归一化后匹配） -------------------------------------------

FIELD_ALIASES: list[tuple[str, tuple[str, ...]]] = [
    ("photo", ("照片号", "照片编号", "相片号", "照片id", "照片", "photo", "photo_no", "photo_id")),
    ("basis", ("依据号", "依据编号", "依据id", "依据号码", "依据", "basis", "basis_no", "basis_id", "evidence_id")),
    ("y0", ("起始年", "开始年", "起年", "年份起", "起始年份", "开始年份", "起始年度",
            "year_start", "start_year", "start", "from_year", "y0")),
    ("y1", ("结束年", "截止年", "止年", "年份止", "结束年份", "截止年份", "结束年度",
            "year_end", "end_year", "end", "to_year", "y1")),
    ("range", ("起止年份", "年份区间", "起止年", "时间区间", "年代区间", "年份", "年代",
               "year_range", "years", "range", "period")),
    ("refs", ("同张照片内引用的依据号", "引用依据号", "引用依据编号", "引用依据", "引用号",
              "引用的依据号", "引用", "refs", "references", "cited_basis", "citations", "cited")),
]

REF_SPLIT_RE = re.compile(r"[;；、,，|/\\\s]+")
YEAR_NUM_RE = re.compile(r"\d{3,4}")


@dataclass
class RawRow:
    line_no: int
    photo_no: str = ""
    basis_no: str = ""
    year_start: int | None = None
    year_end: int | None = None
    refs: list[str] = field(default_factory=list)
    raw_refs: str = ""
    errors: list[str] = field(default_factory=list)


def normalize_header_cell(value: str) -> str:
    return re.sub(r"[\s　\(\)（）\[\]【】:：,，;；、/\\\-—_~～]+", "", str(value)).lower()


_ALIAS_LOOKUP: dict[str, str] = {}
for _field, _aliases in FIELD_ALIASES:
    for _alias in _aliases:
        _ALIAS_LOOKUP[normalize_header_cell(_alias)] = _field


def match_header_field(cell: str) -> str | None:
    """把一个表头单元格映射到字段名。

    先做归一化精确匹配；模糊匹配时在所有命中别名中取**最长**（最具体）的一个，
    避免“止年”这种短别名把“起止年份”误判成“结束年”。
    """
    norm = normalize_header_cell(cell)
    if len(norm) < 2:
        return None
    if norm in _ALIAS_LOOKUP:
        return _ALIAS_LOOKUP[norm]

    best_field: str | None = None
    best_alias_len = 0
    for field_name, aliases in FIELD_ALIASES:
        for alias in aliases:
            alias_norm = normalize_header_cell(alias)
            if len(alias_norm) < 2:
                continue
            hit = alias_norm in norm or norm in alias_norm
            if hit and len(alias_norm) > best_alias_len:
                best_alias_len = len(alias_norm)
                best_field = field_name
    return best_field


def decode_bytes(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "big5"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def split_refs(cell: object) -> list[str]:
    if cell is None:
        return []
    parts = (p.strip() for p in REF_SPLIT_RE.split(str(cell)))
    result: list[str] = []
    for part in parts:
        if part and part not in result:
            result.append(part)
    return result


def parse_single_year(value: object) -> int:
    text = str(value).strip()
    if not text:
        raise ValueError("年份为空")
    match = YEAR_NUM_RE.search(text)
    if not match:
        raise ValueError(f"无法识别年份「{text}」")
    year = int(match.group(0))
    if not 0 <= year <= 9999:
        raise ValueError(f"年份超出范围：{year}")
    return year


def parse_year_range(value: object) -> tuple[int, int]:
    """解析“1930-1940 / 1930—1940 / 1930至1940 / 1930年”这类区间。"""
    text = str(value).strip()
    nums = YEAR_NUM_RE.findall(text)
    if not nums:
        raise ValueError(f"无法识别年份区间「{text}」")
    if len(nums) >= 2:
        start, end = int(nums[0]), int(nums[1])
    else:
        start = end = int(nums[0])
    if start > end:
        raise ValueError(f"起始年 {start} 晚于结束年 {end}")
    return start, end


def _is_blank_row(row: list[str]) -> bool:
    return all(not str(cell).strip() for cell in row)


def parse_basis_csv(raw: bytes | str) -> list[RawRow]:
    """解析 CSV，返回逐行结构（行内错误收集在 RawRow.errors，不抛异常）。"""
    text = decode_bytes(raw) if isinstance(raw, bytes) else str(raw)
    reader = csv.reader(io.StringIO(text))

    first_data_row: list[str] | None = None
    header_map: dict[str, int] = {}
    rows: list[RawRow] = []

    for row in reader:
        line_no = reader.line_num
        if _is_blank_row(row):
            continue
        if first_data_row is None and not header_map:
            mapped = {
                field_name: idx
                for idx, cell in enumerate(row)
                for field_name in [match_header_field(cell)]
                if field_name is not None
            }
            if "photo" in mapped or "basis" in mapped:
                header_map = mapped
                continue
            first_data_row = row
        data_row = row

        raw_row = RawRow(line_no=line_no)

        def cell_for(field_name: str, positional: int) -> str:
            if field_name in header_map:
                idx = header_map[field_name]
                return row[idx].strip() if idx < len(row) else ""
            return row[positional].strip() if positional < len(row) else ""

        if header_map:
            raw_row.photo_no = cell_for("photo", 0)
            raw_row.basis_no = cell_for("basis", 1)
            raw_row.raw_refs = cell_for("refs", len(row) - 1)
            if "y0" in header_map or "y1" in header_map:
                try:
                    raw_row.year_start = parse_single_year(cell_for("y0", 2))
                    raw_row.year_end = parse_single_year(cell_for("y1", 3))
                    if raw_row.year_start is not None and raw_row.year_end is not None:
                        if raw_row.year_start > raw_row.year_end:
                            raw_row.errors.append(
                                f"第 {line_no} 行：起始年 {raw_row.year_start} 晚于结束年 {raw_row.year_end}"
                            )
                except ValueError as exc:
                    raw_row.errors.append(f"第 {line_no} 行：{exc}")
            else:
                try:
                    raw_row.year_start, raw_row.year_end = parse_year_range(
                        cell_for("range", 2)
                    )
                except ValueError as exc:
                    raw_row.errors.append(f"第 {line_no} 行：{exc}")
        else:
            # 无表头：按列数决定布局
            ncols = len(row)
            raw_row.photo_no = row[0].strip() if ncols > 0 else ""
            raw_row.basis_no = row[1].strip() if ncols > 1 else ""
            raw_row.raw_refs = row[ncols - 1].strip() if ncols >= 4 else ""
            if ncols >= 5:
                try:
                    raw_row.year_start = parse_single_year(row[2])
                    raw_row.year_end = parse_single_year(row[3])
                    if raw_row.year_start > raw_row.year_end:
                        raw_row.errors.append(
                            f"第 {line_no} 行：起始年 {raw_row.year_start} 晚于结束年 {raw_row.year_end}"
                        )
                except ValueError as exc:
                    raw_row.errors.append(f"第 {line_no} 行：{exc}")
            elif ncols >= 3:
                try:
                    raw_row.year_start, raw_row.year_end = parse_year_range(row[2])
                except ValueError as exc:
                    raw_row.errors.append(f"第 {line_no} 行：{exc}")
            else:
                raw_row.errors.append(
                    f"第 {line_no} 行：列数不足，至少需要 照片号、依据号、年份 三列"
                )

        if not raw_row.photo_no:
            raw_row.errors.append(f"第 {line_no} 行：照片号为空")
        if not raw_row.basis_no:
            raw_row.errors.append(f"第 {line_no} 行：依据号为空")

        raw_row.refs = split_refs(raw_row.raw_refs)
        rows.append(raw_row)

    return rows


# ---- 整册核查清单输出 ------------------------------------------------------

CHECKLIST_HEADERS = [
    "照片号",
    "核查状态",
    "依据号A",
    "依据号B",
    "重合起始年",
    "重合结束年",
    "重合年份区间",
    "追溯原件号A",
    "追溯原件号B",
    "追溯路径A",
    "追溯路径B",
    "查验状态",
    "查验明细",
    "说明",
]

# 升级前生成的清单快照没有原件入库批次，仍按旧列头可读；预览/下载会补上
# 查验状态为“待查”、明细为“版本未知”。保留旧列头常量便于旧数据识别。
LEGACY_CHECKLIST_HEADERS = [
    "照片号",
    "核查状态",
    "依据号A",
    "依据号B",
    "重合起始年",
    "重合结束年",
    "重合年份区间",
    "追溯原件号A",
    "追溯原件号B",
    "追溯路径A",
    "追溯路径B",
    "说明",
]

STATUS_PAIR = "需补查原件"
STATUS_PENDING = "待补证"

# 查验列（清单预览与下载共用）
CHECK_STATUS_HEADER = "查验状态"
CHECK_DETAILS_HEADER = "查验明细"


def render_checklist(
    records: list[dict],
    headers: list[str] | None = None,
) -> str:
    """把清单记录（键为中文列名）渲染成 CSV 文本。"""
    headers = headers or CHECKLIST_HEADERS
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(headers)
    for record in records:
        writer.writerow([record.get(header, "") for header in headers])
    return buffer.getvalue()
