"""依据引用图：建图、缺失引用/循环校验、追溯原件。

数据模型（与 CSV 对应）：
- 每个 CSV 行是某张照片下的一条“依据”，主键 (照片号, 依据号)。
- 第 5 列“引用依据号”列出同一张照片内、本依据所引用的其它依据号，可多条。
- 引用列为空的依据本身就是“原件”，其依据号即原件号。
- 沿引用边一直走到没有出边的节点，该节点的依据号就是“追溯所得原件号”。
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from typing import Iterable

sys.setrecursionlimit(10000)


@dataclass(frozen=True)
class Node:
    photo_no: str
    basis_no: str
    year_start: int
    year_end: int
    refs: tuple[str, ...]
    source_batch_id: int | None = None  # 本依据所记原件版本的入库批次；None=版本未知


def natural_key(value: str):
    """自然排序：ZP-2 排在 ZP-10 前面。"""
    return tuple(
        int(part) if part.isdigit() else part.lower()
        for part in re.split(r"(\d+)", str(value))
    )


def build_nodes(records: Iterable[dict]) -> dict[tuple[str, str], Node]:
    """把行记录（含 refs 列表）建成图节点字典。"""
    nodes: dict[tuple[str, str], Node] = {}
    for record in records:
        photo = str(record["photo_no"]).strip()
        basis = str(record["basis_no"]).strip()
        refs = tuple(
            str(ref).strip()
            for ref in record.get("refs", [])
            if str(ref).strip()
        )
        nodes[(photo, basis)] = Node(
            photo_no=photo,
            basis_no=basis,
            year_start=int(record["year_start"]),
            year_end=int(record["year_end"]),
            refs=refs,
            source_batch_id=(
                int(record["source_batch_id"])
                if record.get("source_batch_id") is not None
                else None
            ),
        )
    return nodes


def find_cycles(nodes: dict[tuple[str, str], Node]) -> list[tuple[str, list[str]]]:
    """返回图中发现的环：(照片号, 环上依据号列表，首尾不重复)。"""
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {key: WHITE for key in nodes}
    stack: list[tuple[str, str]] = []
    cycles: list[tuple[str, list[str]]] = []

    def dfs(key: tuple[str, str]) -> None:
        color[key] = GRAY
        stack.append(key)
        node = nodes[key]
        for ref in node.refs:
            target = (node.photo_no, ref)
            if target not in nodes:
                continue  # 缺失引用由 graph_errors 单独报告
            if color[target] == GRAY:
                start = stack.index(target)
                cycle_keys = stack[start:] + [target]
                cycles.append((target[0], [k[1] for k in cycle_keys]))
            elif color[target] == WHITE:
                dfs(target)
        stack.pop()
        color[key] = BLACK

    for key in nodes:
        if color[key] == WHITE:
            dfs(key)
    return cycles


def graph_errors(nodes: dict[tuple[str, str], Node]) -> list[str]:
    """合并后全图校验：缺失引用 + 循环。返回中文错误列表（空=通过）。"""
    errors: list[str] = []
    for (photo, basis), node in sorted(nodes.items(), key=lambda kv: natural_key(kv[0][0])):
        for ref in node.refs:
            if (photo, ref) not in nodes:
                errors.append(
                    f"照片「{photo}」的依据「{basis}」引用了同照片内不存在的依据号「{ref}」"
                    f"（缺失引用；合并后该依据仍不存在）"
                )
    for photo, cycle in find_cycles(nodes):
        chain = " → ".join(cycle)
        errors.append(f"照片「{photo}」的依据引用存在循环：{chain}（循环引用）")
    return errors


def trace_originals(
    nodes: dict[tuple[str, str], Node],
) -> tuple[
    dict[tuple[str, str], tuple[str, ...]],
    dict[tuple[str, str], list[str]],
    dict[tuple[str, str], list[dict]],
]:
    """对每个节点求：追溯所得原件号集合（有序去重）、可读追溯路径、原件版本。

    入库数据已经过无环、引用完整校验；这里仍对异常图做防御性处理。
    originals_meta 记录每个追溯到的原件的入库批次，供查验判定使用：
    “照片号 + 原件号 + 入库批次”相同才算同一份原件版本。
    """
    originals: dict[tuple[str, str], tuple[str, ...]] = {}
    chains: dict[tuple[str, str], list[str]] = {}
    originals_meta: dict[tuple[str, str], list[dict]] = {}
    visiting: set[tuple[str, str]] = set()

    def walk(key: tuple[str, str]) -> None:
        if key in originals:
            return
        if key in visiting:
            # 防御循环：把环上的引用号当作不可继续的终点
            originals[key] = (key[1],)
            chains[key] = [f"{key[1]}（检测到循环，追溯终止）"]
            originals_meta[key] = [
                {
                    "photo_no": key[0],
                    "original_no": key[1],
                    "source_batch_id": nodes[key].source_batch_id,
                    "version_unknown": nodes[key].source_batch_id is None,
                }
            ]
            return
        visiting.add(key)
        node = nodes[key]
        if not node.refs:
            # 引用列为空 → 本行即原件，原件号就是本依据号
            originals[key] = (node.basis_no,)
            chains[key] = [node.basis_no]
            originals_meta[key] = [
                {
                    "photo_no": node.photo_no,
                    "original_no": node.basis_no,
                    "source_batch_id": node.source_batch_id,
                    "version_unknown": node.source_batch_id is None,
                }
            ]
        else:
            leaf_set: set[str] = set()
            path_list: list[str] = []
            meta_by_original: dict[str, dict] = {}
            for ref in node.refs:
                target = (node.photo_no, ref)
                if target not in nodes:
                    leaf_set.add(ref)
                    path_list.append(f"{node.basis_no} → {ref}（引用目标缺失）")
                    meta_by_original.setdefault(
                        ref,
                        {
                            "photo_no": node.photo_no,
                            "original_no": ref,
                            "source_batch_id": None,
                            "version_unknown": True,
                        },
                    )
                    continue
                walk(target)
                leaf_set.update(originals[target])
                for meta in originals_meta[target]:
                    meta_by_original.setdefault(meta["original_no"], meta)
                for sub_path in chains[target]:
                    path_list.append(f"{node.basis_no} → {sub_path}")
            originals[key] = tuple(sorted(leaf_set, key=natural_key))
            originals_meta[key] = [
                meta_by_original[original_no]
                for original_no in originals[key]
                if original_no in meta_by_original
            ]
            # 路径去重并保持顺序
            seen: set[str] = set()
            deduped: list[str] = []
            for path in path_list:
                if path not in seen:
                    seen.add(path)
                    deduped.append(path)
            chains[key] = deduped
        visiting.discard(key)

    for key in nodes:
        walk(key)
    return originals, chains, originals_meta
