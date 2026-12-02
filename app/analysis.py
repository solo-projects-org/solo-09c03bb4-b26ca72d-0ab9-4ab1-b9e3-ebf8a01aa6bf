"""整册核查分析：逐张照片枚举依据对并生成核查清单。

入选依据对的两个必要条件（同时满足）：
1. 两条依据的年份区间（含首尾）有交集：max(起) <= min(止)；
2. 各自沿引用图追溯到的原件集合互不重叠（没有共同原件）。

没有任何入选依据对的照片，在清单中输出一行“待补证”标记。

查验标注（档案员看过原件后）：
- 每个依据对按其两条依据追溯到的全部原件（照片号 + 原件号 + 入库批次）判定；
- 任一原件已签注“不符” → 需复查；
- 全部原件都已签注“相符” → 查齐；
- 其余（含未签注、或旧清单缺入库批次而“版本未知”）→ 待查。
"""

from __future__ import annotations

import json
from typing import Any

from .csv_format import STATUS_PAIR, STATUS_PENDING, render_checklist
from .graph import build_nodes, natural_key, trace_originals

# ---- 查验状态与签注取值 -----------------------------------------------------

CHECK_MATCH = "查齐"
CHECK_MISMATCH = "需复查"
CHECK_UNKNOWN = "待查"

VERIFY_MATCH = "match"          # 签注：原件记载年代与登记值相符
VERIFY_MISMATCH = "mismatch"    # 签注：原件记载年代与登记值不符

VERIFY_RESULT_LABELS = {
    VERIFY_MATCH: "相符",
    VERIFY_MISMATCH: "不符",
}
CHECK_STATUS_LABELS = {
    CHECK_MATCH: "全部原件已验相符",
    CHECK_MISMATCH: "有原件记载年代与登记值不符",
    CHECK_UNKNOWN: "尚有原件未查验或版本未知",
}


def _coerce_records(rows: list[dict | Any]) -> list[dict]:
    """兼容 SQLite Row、快照 JSON 字典（refs_json）与已带 refs 的字典。

    source_batch_id 缺失（升级前的旧快照）时保留为 None，即原件“版本未知”。
    """
    records: list[dict] = []
    for row in rows:
        if hasattr(row, "keys") and not isinstance(row, dict):
            row = dict(row)
        record = dict(row)
        if "refs" not in record or record["refs"] is None:
            raw = record.get("refs_json") or "[]"
            if isinstance(raw, str):
                try:
                    record["refs"] = json.loads(raw)
                except json.JSONDecodeError:
                    record["refs"] = []
            else:
                record["refs"] = raw
        if "source_batch_id" in record and record["source_batch_id"] is not None:
            try:
                record["source_batch_id"] = int(record["source_batch_id"])
            except (TypeError, ValueError):
                record["source_batch_id"] = None
        else:
            record["source_batch_id"] = None
        records.append(record)
    return records


def analyze_rows(
    rows: list[dict | Any],
    verifications: dict[tuple[str, str, int], str] | None = None,
) -> dict[str, Any]:
    """分析依据行，并可选地按查验签注给依据对打“查齐/需复查/待查”。

    verifications 键为 (照片号, 原件号, 入库批次)，值为 VERIFY_MATCH /
    VERIFY_MISMATCH。旧清单行没有批次（version_unknown）的原件不参与判定，
    一律待查，避免把旧版签注误记到现版本上。
    """
    verifications = verifications or {}
    records = _coerce_records(rows)
    nodes = build_nodes(records)
    originals, chains, originals_meta = trace_originals(nodes)

    def check_original(meta: dict) -> str:
        if meta.get("version_unknown"):
            return CHECK_UNKNOWN
        key = (
            meta["photo_no"],
            meta["original_no"],
            meta["source_batch_id"],
        )
        result = verifications.get(key)
        if result == VERIFY_MISMATCH:
            return CHECK_MISMATCH
        if result == VERIFY_MATCH:
            return CHECK_MATCH
        return CHECK_UNKNOWN

    def original_label(meta: dict) -> str:
        if meta.get("version_unknown"):
            return f"{meta['original_no']}（版本未知）待查"
        return f"{meta['original_no']}（批次 {meta['source_batch_id']}）"

    def check_pair(keys: tuple) -> dict:
        """按两条依据追溯到的**全部**原件判定：一件不符即需复查，全部相符才查齐。"""
        originals_checked: list[dict] = []
        status = CHECK_MATCH
        merged_meta: dict[str, dict] = {}
        for key in keys:
            for meta in originals_meta[key]:
                pair_key = (meta["original_no"], meta["source_batch_id"])
                if pair_key not in merged_meta:
                    merged_meta[pair_key] = meta
        for meta in merged_meta.values():
            status_of_original = check_original(meta)
            originals_checked.append({**meta, "check": status_of_original})
            if status_of_original == CHECK_MISMATCH:
                status = CHECK_MISMATCH
            elif status_of_original == CHECK_UNKNOWN and status == CHECK_MATCH:
                status = CHECK_UNKNOWN
        detail_parts = []
        for item in originals_checked:
            if item.get("version_unknown"):
                detail_parts.append(f"{item['original_no']}（版本未知）待查")
            else:
                result = verifications.get(
                    (item["photo_no"], item["original_no"], item["source_batch_id"])
                )
                detail_parts.append(
                    f"{original_label(item)}"
                    f"{VERIFY_RESULT_LABELS.get(result, '待查')}"
                )
        return {
            "status": status,
            "status_label": CHECK_STATUS_LABELS[status],
            "details": "；".join(detail_parts),
            "originals": originals_checked,
        }

    photo_numbers = sorted({key[0] for key in nodes}, key=natural_key)
    pair_records: list[dict] = []
    pending: list[dict] = []
    photo_details: list[dict] = []

    for photo in photo_numbers:
        keys = sorted(
            (key for key in nodes if key[0] == photo),
            key=lambda key: natural_key(key[1]),
        )
        photo_pairs: list[dict] = []

        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                node_a = nodes[keys[i]]
                node_b = nodes[keys[j]]
                overlap_start = max(node_a.year_start, node_b.year_start)
                overlap_end = min(node_a.year_end, node_b.year_end)
                if overlap_start > overlap_end:
                    continue  # 年份区间无交集（含首尾判定）

                originals_a = set(originals[keys[i]])
                originals_b = set(originals[keys[j]])
                if originals_a & originals_b:
                    continue  # 追溯到同一原件，不构成独立证据链冲突

                checked = check_pair((keys[i], keys[j]))
                photo_pairs.append(
                    {
                        "photo_no": photo,
                        "basis_a": node_a.basis_no,
                        "basis_b": node_b.basis_no,
                        "year_a": f"{node_a.year_start}-{node_a.year_end}",
                        "year_b": f"{node_b.year_start}-{node_b.year_end}",
                        "overlap_start": overlap_start,
                        "overlap_end": overlap_end,
                        "overlap_range": f"{overlap_start}-{overlap_end}",
                        "originals_a": ";".join(originals[keys[i]]),
                        "originals_b": ";".join(originals[keys[j]]),
                        "chain_a": " | ".join(chains[keys[i]]),
                        "chain_b": " | ".join(chains[keys[j]]),
                        "check_status": checked["status"],
                        "check_status_label": checked["status_label"],
                        "check_details": checked["details"],
                        "originals_checked": checked["originals"],
                    }
                )

        pair_records.extend(photo_pairs)

        node_details = [
            {
                "basis_no": nodes[key].basis_no,
                "year_start": nodes[key].year_start,
                "year_end": nodes[key].year_end,
                "year_range": f"{nodes[key].year_start}-{nodes[key].year_end}",
                "refs": list(nodes[key].refs),
                "is_original": not nodes[key].refs,
                "source_batch_id": nodes[key].source_batch_id,
                "version_unknown": nodes[key].source_batch_id is None,
                "originals": list(originals[key]),
                "originals_meta": originals_meta[key],
                "chains": chains[key],
            }
            for key in keys
        ]

        if photo_pairs:
            photo_details.append(
                {
                    "photo_no": photo,
                    "basis_count": len(keys),
                    "has_pairs": True,
                    "nodes": node_details,
                    "pairs": photo_pairs,
                }
            )
        else:
            pending.append({"photo_no": photo, "basis_count": len(keys)})
            photo_details.append(
                {
                    "photo_no": photo,
                    "basis_count": len(keys),
                    "has_pairs": False,
                    "nodes": node_details,
                    "pairs": [],
                }
            )

    return {
        "photo_count": len(photo_numbers),
        "basis_count": len(nodes),
        "pair_count": len(pair_records),
        "pending_count": len(pending),
        "pairs": pair_records,
        "pending": pending,
        "photos": photo_details,
        "check_totals": {
            CHECK_MATCH: sum(
                1 for pair in pair_records if pair["check_status"] == CHECK_MATCH
            ),
            CHECK_MISMATCH: sum(
                1 for pair in pair_records if pair["check_status"] == CHECK_MISMATCH
            ),
            CHECK_UNKNOWN: sum(
                1 for pair in pair_records if pair["check_status"] == CHECK_UNKNOWN
            ),
        },
    }


def checklist_dicts(analysis: dict[str, Any]) -> list[dict[str, str]]:
    """把分析结果转成与 CHECKLIST_HEADERS 对齐的行记录（长表，逐对一行）。"""
    records: list[dict[str, str]] = []
    for pair in analysis["pairs"]:
        records.append(
            {
                "照片号": pair["photo_no"],
                "核查状态": STATUS_PAIR,
                "依据号A": pair["basis_a"],
                "依据号B": pair["basis_b"],
                "重合起始年": pair["overlap_start"],
                "重合结束年": pair["overlap_end"],
                "重合年份区间": pair["overlap_range"],
                "追溯原件号A": pair["originals_a"],
                "追溯原件号B": pair["originals_b"],
                "追溯路径A": pair["chain_a"],
                "追溯路径B": pair["chain_b"],
                "查验状态": pair["check_status"],
                "查验明细": pair["check_details"],
                "说明": "年份区间相交且追溯原件互不重叠，需调阅双方原件补查",
            }
        )
    for item in analysis["pending"]:
        records.append(
            {
                "照片号": item["photo_no"],
                "核查状态": STATUS_PENDING,
                "依据号A": "",
                "依据号B": "",
                "重合起始年": "",
                "重合结束年": "",
                "重合年份区间": "",
                "追溯原件号A": "",
                "追溯原件号B": "",
                "追溯路径A": "",
                "追溯路径B": "",
                "查验状态": CHECK_UNKNOWN,
                "查验明细": "无入选依据对，无需查验",
                "说明": f"现有依据 {item['basis_count']} 条，未发现满足条件的依据对，需补充依据或原件线索",
            }
        )
    return records


def collect_check_stations(analysis: dict[str, Any]) -> list[dict]:
    """汇总清单中所有依据对追溯到的原件版本（去重），供查验登记表使用。

    键为 (照片号, 原件号, 入库批次)；没有批次的旧原件版本未知，单独列出但不接受签注。
    """
    stations: dict[tuple, dict] = {}
    for pair in analysis["pairs"]:
        for meta in pair["originals_checked"]:
            key = (
                meta["photo_no"],
                meta["original_no"],
                meta["source_batch_id"],
            )
            station = stations.get(key)
            if station is None:
                station = {
                    "photo_no": meta["photo_no"],
                    "original_no": meta["original_no"],
                    "source_batch_id": meta["source_batch_id"],
                    "version_unknown": bool(meta.get("version_unknown")),
                    "pair_count": 0,
                }
                stations[key] = station
            station["pair_count"] += 1
    return sorted(
        stations.values(),
        key=lambda item: (
            natural_key(item["photo_no"]),
            natural_key(item["original_no"]),
            -1 if item["source_batch_id"] is None else item["source_batch_id"],
        ),
    )


def build_checklist_csv(
    rows: list[dict | Any],
    verifications: dict[tuple[str, str, int], str] | None = None,
) -> tuple[str, dict[str, int]]:
    """从依据行直接生成清单 CSV 与统计（查验状态按签注实时标注）。"""
    analysis = analyze_rows(rows, verifications)
    csv_text = render_checklist(checklist_dicts(analysis))
    stats = {
        "photo_count": analysis["photo_count"],
        "basis_count": analysis["basis_count"],
        "pair_count": analysis["pair_count"],
        "pending_count": analysis["pending_count"],
        "check_match_count": analysis["check_totals"][CHECK_MATCH],
        "check_mismatch_count": analysis["check_totals"][CHECK_MISMATCH],
        "check_unknown_count": analysis["check_totals"][CHECK_UNKNOWN],
    }
    return csv_text, stats
