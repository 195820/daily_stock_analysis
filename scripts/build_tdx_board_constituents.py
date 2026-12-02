#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""从通达信原生文件重建 358 个 880xxx 板块的成分股（零 LLM，零 .env 依赖）。

背景：Node 2 的板块成分长期靠东财概念/行业 CSV 反投（TDX 880xxx 名称 → EM 板块名），
严格命中率只有 157/358 (43.85%)。本脚本改走 TDX 自己的数据：

数据源（全部来自通达信 HQ 服务器，不依赖本地 TDX 安装）
  - zhb.zip（get_report_file_by_size）：tdxzs3.cfg（板块定义，含 880 代码/类型/映射键）、
    tdxbk.cfg（板块简称 ↔ 全称）、incon.dat（#TDXNHY T 码表 / #TDXRSHY X 码表）、
    tdxstat2.cfg（个股 → 单一 880 板块的直连字段）
  - tdxhy.cfg（zhb.zip 含则优先取，否则 HQ 单独下载）：个股 → T 码 + X 码
  - block_gn.dat / block_zs.dat / block_fg.dat / block.dat（get_block_info 分块下载）：
    板块名 → 成分股

连接方式（按代码键，不做名称模糊匹配）
  1. 行业板块（tdxzs3 类型 2 / 12）：tdxhy 的 T 码 / X 码前缀 ⊆ 板块映射键，
     且板块名与 incon.dat #TDXNHY/#TDXRSHY 同名项一致（双文件互证）。
  2. 概念/风格（类型 4 / 5）：block 文件里板块名与 tdxzs3 全称精确相同；
     否则经 tdxbk 的「简称 ↔ 全称」别名后精确命中（别名本身来自 TDX 文件）。
  3. tdxstat2 的个股直连 880 字段作为附加来源（TDX 文件字段直证）。
  4. 地域板块（类型 3）：可下载的 TDX 文件里不存在地域成分（block*.dat 无地域板块、
     tdxhy 仅行业、tdxstat2 仅单一主题），一律记为 unmapped，不猜。

输出
  - data/_replay/tdx_board_constituents.json
  - data/_replay/v5_data_fix_tdx_mapping_validation.json

用法
  python scripts/build_tdx_board_constituents.py            # 复用 data/_replay/_v5_tdx_parts 缓存
  python scripts/build_tdx_board_constituents.py --refresh  # 强制重新下载全部 TDX 文件
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import importlib.util
import io
import json
import math
import sys
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

BOARD_CACHE = ROOT / "data" / "_replay" / "board_ohlcv_cache.json"
DEFAULT_OUT = ROOT / "data" / "_replay" / "tdx_board_constituents.json"
DEFAULT_VALIDATION = ROOT / "data" / "_replay" / "v5_data_fix_tdx_mapping_validation.json"
DEFAULT_PARTS = ROOT / "data" / "_replay" / "_v5_tdx_parts"
AUDIT_SCRIPT = ROOT / "scripts" / "audit_node2_board_stock_dilution.py"
PART_MANIFEST = "_manifest.json"

ZHB_MEMBERS = ("tdxzs3.cfg", "tdxzs.cfg", "tdxbk.cfg", "incon.dat", "tdxstat2.cfg")
BLOCK_FILES = ("block_gn.dat", "block_zs.dat", "block_fg.dat", "block.dat")
HQ_FILES = ("tdxhy.cfg",)

# A 股代码前缀（SH 600/601/603/605/688/689；SZ 000/001/002/003/300/301）
A_SHARE_PREFIXES = (
    "600", "601", "603", "605", "688", "689",
    "000", "001", "002", "003", "300", "301",
)

TYPE_LABELS = {
    2: "industry_t",   # 通达信行业（T 码）
    3: "region",       # 地域
    4: "concept",      # 概念
    5: "style",        # 风格/其他
    12: "industry_x",  # 通达信细分行业（X 码）
}

ZHB_CHUNK = 0x7530  # 与 TDX 分块协议一致（get_block_info 每次 0x7530 字节）


# ── 基础工具 ──────────────────────────────────────────────────────────


def _log(msg: str) -> None:
    print(f"[tdx-map] {msg}", flush=True)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
    tmp.replace(path)


def _read_gbk(path: Path) -> str:
    return path.read_bytes().decode("gbk", errors="replace")


def is_a_share(code: str) -> bool:
    return (
        isinstance(code, str)
        and len(code) == 6
        and code.isdigit()
        and code[:3] in A_SHARE_PREFIXES
    )


# ── 下载（一次会话拿全部文件） ────────────────────────────────────────


def _parts_present(parts: Path, refresh: bool) -> bool:
    if refresh:
        return False
    needed = list(ZHB_MEMBERS) + list(BLOCK_FILES) + list(HQ_FILES)
    return all((parts / n).is_file() and (parts / n).stat().st_size > 0 for n in needed)


def _extract_zhb(blob: bytes, parts: Path, extra: tuple[str, ...] = ()) -> set[str]:
    """解压 zhb.zip 里的必需成员（+ 可选成员，若存在），返回 zip 成员名集合。"""
    idx = blob.find(b"PK\x03\x04")
    if idx < 0:
        raise RuntimeError("zhb.zip 下载内容不含 zip 签名，无法解析")
    zf = zipfile.ZipFile(io.BytesIO(blob[idx:]))
    names = set(zf.namelist())
    missing = [n for n in ZHB_MEMBERS if n not in names]
    if missing:
        raise RuntimeError(f"zhb.zip 缺少成员 {missing}；实际含 {sorted(names)[:8]}...")
    for name in list(ZHB_MEMBERS) + [n for n in extra if n in names]:
        data = zf.read(name)
        tmp = parts / (name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(parts / name)
        _log(f"zhb.zip → {name} ({len(data)} bytes)")
    return names


def _download_block_file(api: Any, name: str, dest: Path) -> None:
    meta = api.get_block_info_meta(name)
    size = (meta or {}).get("size") if isinstance(meta, dict) else None
    if not size:
        raise RuntimeError(f"{name} 服务器无此板块文件（size={size}）")
    buf = bytearray()
    for i in range(math.ceil(size / ZHB_CHUNK)):
        start = i * ZHB_CHUNK
        chunk_size = min(size - start, ZHB_CHUNK)
        chunk = api.get_block_info(name, start, chunk_size)
        if not chunk:
            raise RuntimeError(f"{name} 分块下载中断于 {start}/{size}")
        buf += chunk
    if len(buf) < size:
        raise RuntimeError(f"{name} 下载不完整 {len(buf)}/{size}")
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    tmp.write_bytes(bytes(buf[:size]))
    tmp.replace(dest)
    _log(f"{name} 下载完成 ({size} bytes)")


def _manifest_origins(parts: Path) -> dict[str, str]:
    manifest = parts / PART_MANIFEST
    if manifest.is_file():
        try:
            return json.loads(manifest.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        name: ("zhb.zip" if name in ZHB_MEMBERS else "hq:tdxhy.cfg" if name in HQ_FILES else "hq:block_info")
        for name in list(ZHB_MEMBERS) + list(HQ_FILES) + list(BLOCK_FILES)
    }


def acquire_parts(parts: Path, refresh: bool) -> dict[str, str]:
    """确保 parts 目录里存在全部 TDX 原生文件（缺失才下载）；返回文件来源清单。"""
    parts.mkdir(parents=True, exist_ok=True)
    if _parts_present(parts, refresh):
        _log(f"复用本地 TDX 原件缓存 {parts}")
        return _manifest_origins(parts)

    from data_provider.mootdx_fetcher import MootdxFetcher

    fetcher = MootdxFetcher()
    origins: dict[str, str] = {}
    t0 = time.time()
    with fetcher._mootdx_session() as client:
        api = client.client
        blob = bytes(api.get_report_file_by_size("zhb.zip"))
        if len(blob) < 100_000:
            raise RuntimeError(f"zhb.zip 下载过小（{len(blob)} bytes）")
        _log(f"zhb.zip 下载完成 ({len(blob)} bytes, {time.time() - t0:.1f}s)")
        zhb_names = _extract_zhb(blob, parts, extra=HQ_FILES)
        for name in ZHB_MEMBERS:
            origins[name] = "zhb.zip"

        for name in HQ_FILES:
            if name in zhb_names:
                data = (parts / name).read_bytes()
                origins[name] = "zhb.zip"
                _log(f"{name} 取自 zhb.zip ({len(data)} bytes)")
                continue
            data = api.get_report_file_by_size(name)
            if len(data) < 1_000:
                raise RuntimeError(f"{name} 下载失败（{len(data)} bytes）")
            (parts / name).write_bytes(bytes(data))
            origins[name] = "hq:" + name
            _log(f"{name} 下载完成 ({len(data)} bytes)")

        for name in BLOCK_FILES:
            _download_block_file(api, name, parts / name)
            origins[name] = "hq:block_info"

    (parts / PART_MANIFEST).write_text(json.dumps(origins, ensure_ascii=False, indent=1), encoding="utf-8")
    _log(f"全部 TDX 原件就绪，用时 {time.time() - t0:.1f}s")
    return origins


# ── 解析 ──────────────────────────────────────────────────────────────


def parse_board_cfg(text: str) -> dict[str, dict]:
    """tdxzs3.cfg / tdxzs.cfg：name|code|type|subtype|flag|key。"""
    out: dict[str, dict] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split("|")
        if len(parts) < 6 or not parts[1][:3].isdigit():
            continue
        code = parts[1].strip()
        if not code.startswith("8"):
            continue
        try:
            type_code = int(parts[2])
        except ValueError:
            continue
        out[code] = {
            "name": parts[0].strip(),
            "type_code": type_code,
            "subtype": parts[3].strip(),
            "flag": parts[4].strip(),
            "key": parts[5].strip(),
        }
    return out


def parse_block_aliases(text: str) -> dict[str, set[str]]:
    """tdxbk.cfg：1|简称|全称|0 → 简称 ↔ 全称 双向别名。"""
    aliases: dict[str, set[str]] = collections.defaultdict(set)
    for line in text.splitlines():
        parts = line.strip().split("|")
        if len(parts) < 3:
            continue
        short, full = parts[1].strip(), parts[2].strip()
        if short and full and short != full:
            aliases[short].add(full)
            aliases[full].add(short)
    return aliases


def parse_incon_sections(text: str) -> dict[str, dict[str, str]]:
    """incon.dat：#TDXNHY → T 码表，#TDXRSHY → X 码表（code → 中文名）。"""
    lines = text.splitlines()
    sections: dict[str, dict[str, str]] = {"T": {}, "X": {}}
    wanted = {"#TDXNHY": "T", "#TDXRSHY": "X"}
    current: Optional[str] = None
    for line in lines:
        stripped = line.strip()
        if stripped in wanted:
            current = wanted[stripped]
            continue
        if stripped.startswith("#"):
            current = None
            continue
        if current is None or not stripped:
            continue
        parts = stripped.split("|")
        if len(parts) >= 2 and parts[0]:
            sections[current][parts[0].strip()] = parts[1].strip()
    return sections


def parse_tdxhy(text: str) -> dict[str, dict[str, str]]:
    """tdxhy.cfg：market|code|T码|||X码。"""
    out: dict[str, dict[str, str]] = {}
    for line in text.splitlines():
        parts = line.strip().split("|")
        if len(parts) < 6:
            continue
        code = parts[1].strip()
        if not (len(code) == 6 and code.isdigit()):
            continue
        out[code] = {"T": parts[2].strip(), "X": parts[5].strip()}
    return out


def parse_tdxstat2(text: str) -> dict[str, set[str]]:
    """tdxstat2.cfg：第 14 个字段（index 13）是个股直连的 880xxx 板块代码。"""
    out: dict[str, set[str]] = collections.defaultdict(set)
    for line in text.splitlines():
        parts = line.strip().split("|")
        if len(parts) < 14:
            continue
        code = parts[1].strip()
        board = parts[13].strip()
        if len(code) == 6 and code.isdigit() and board.startswith("88") and board[:6].isdigit():
            out[board[:6]].add(code)
    return out


def parse_block_file(path: Path) -> dict[str, set[str]]:
    """block_*.dat → 板块名 → 成分代码集合（BlockReader flat 模式）。"""
    from pytdx.reader.block_reader import BlockReader, BlockReader_TYPE_FLAT

    rows = BlockReader().get_data(bytearray(path.read_bytes()), BlockReader_TYPE_FLAT)
    out: dict[str, set[str]] = collections.defaultdict(set)
    for row in rows:
        name = row.get("blockname") or ""
        code = (row.get("code") or "").strip()
        if name and code:
            out[name].add(code)
    return out


# ── 构建 ──────────────────────────────────────────────────────────────


def _industry_table(join_type: str, tdxhy: dict[str, dict[str, str]]) -> dict[str, str]:
    key = "T" if join_type == "industry_t" else "X"
    return {code: entry[key] for code, entry in tdxhy.items() if entry.get(key)}


def _prefix_members(table: dict[str, str], prefix: str) -> set[str]:
    return {code for code, k in table.items() if k.startswith(prefix)} if prefix else set()


def _block_lookup(
    board_cfg: dict, block_index: dict[str, dict[str, set[str]]], aliases: dict[str, set[str]],
) -> tuple[Optional[dict], Optional[str]]:
    """返回 (命中块信息, 别名证据)；未命中返回 (None, None)。"""
    direct = board_cfg["name"]
    if direct in block_index:
        return block_index[direct], None
    for alias in sorted(aliases.get(direct, set())):
        if alias in block_index:
            return block_index[alias], f"tdxbk:{direct}->{alias}"
    return None, None


def build_mapping(
    board_cache: dict[str, dict],
    board_cfg: dict[str, dict],
    aliases: dict[str, set[str]],
    section_names: dict[str, dict[str, str]],
    tdxhy: dict[str, dict[str, str]],
    stat2: dict[str, set[str]],
    block_raw: dict[str, dict[str, set[str]]],
) -> tuple[dict[str, dict], list[dict], dict[str, Any]]:
    """按代码键装配每个 880 板块的成分。"""
    block_index: dict[str, dict[str, set[str]]] = {}
    for fname, blocks in block_raw.items():
        for bname, codes in blocks.items():
            bucket = block_index.setdefault(bname, {"files": set(), "codes": set()})
            bucket["files"].add(fname)
            bucket["codes"].update(codes)

    tables = {
        "industry_t": (_industry_table("industry_t", tdxhy), section_names["T"]),
        "industry_x": (_industry_table("industry_x", tdxhy), section_names["X"]),
    }

    boards: dict[str, dict] = {}
    unmapped: list[dict] = []
    diagnostics: dict[str, Any] = {
        "industry_name_mismatch": [],
        "alias_conflicts": {},
        "stat2_conflicts": [],
        "boards_at_block_cap": [],
        "type_counts": collections.Counter(),
    }
    block_owners: dict[str, list[str]] = collections.defaultdict(list)

    for code in sorted(board_cache):
        target_name = (board_cache[code] or {}).get("name", "")
        cfg = board_cfg.get(code)
        if cfg is None:
            unmapped.append({"code": code, "name": target_name, "type": None,
                             "reason": "not_in_tdxzs3"})
            continue

        type_label = TYPE_LABELS.get(cfg["type_code"], f"type_{cfg['type_code']}")
        sources: dict[str, set[str]] = {}
        join: dict[str, Any] = {"mode": None}

        if type_label in ("industry_t", "industry_x"):
            table, name_table = tables[type_label]
            key = cfg["key"]
            if not key:
                unmapped.append({"code": code, "name": cfg["name"], "type": type_label,
                                 "reason": "missing_tdxzs3_key"})
                continue
            if cfg["name"] != name_table.get(key):
                diagnostics["industry_name_mismatch"].append(
                    {"code": code, "board": cfg["name"], "key": key,
                     "incon": name_table.get(key)}
                )
            members = _prefix_members(table, key)
            if not members:
                unmapped.append({"code": code, "name": cfg["name"], "type": type_label,
                                 "reason": f"no_stock_with_{key}_prefix_in_tdxhy"})
                continue
            sources[f"tdxhy:{key}"] = members
            join = {
                "mode": "tdxhy_prefix",
                "key": key,
                "key_table": "#TDXNHY" if type_label == "industry_t" else "#TDXRSHY",
                "name_match": cfg["name"] == name_table.get(key),
            }
        else:
            hit, alias_via = _block_lookup(cfg, block_index, aliases)
            if hit is None:
                reason = {
                    "region": "region_membership_not_in_downloadable_tdx_files",
                    "concept": "no_exact_or_alias_block_name",
                    "style": "no_exact_or_alias_block_name",
                }.get(type_label, "no_exact_or_alias_block_name")
                unmapped.append({"code": code, "name": cfg["name"], "type": type_label,
                                 "reason": reason})
                continue
            files = sorted(hit["files"])
            # block.dat 是 gn/zs/fg 的合集，优先用专名文件作为证据标签
            primary_files = [f for f in files if f != "block.dat"] or files
            token_mode = "alias" if alias_via else "exact"
            for fname in primary_files:
                sources[f"{fname}:{token_mode}"] = set(hit["codes"])
            block_name = alias_via.split("->")[-1] if alias_via else cfg["name"]
            block_owners[block_name].append(code)
            if len(hit["codes"]) >= 400:  # TDX block 文件单板块上限 400 只
                diagnostics["boards_at_block_cap"].append(
                    {"code": code, "name": cfg["name"], "block": block_name,
                     "block_size": len(hit["codes"])}
                )
            join = {
                "mode": "block_alias" if alias_via else "block_exact",
                "block": block_name,
                "files": files,
                "via": alias_via,
                "name_match": not alias_via,
            }

        # tdxstat2 直连字段作为附加来源
        stat_members = set(stat2.get(code, set()))
        if stat_members:
            sources["tdxstat2:direct"] = stat_members
            if type_label in ("industry_t", "industry_x"):
                prefix_set = sources.get(f"tdxhy:{cfg['key']}", set())
                conflict = {c for c in stat_members if c not in prefix_set}
                if conflict:
                    diagnostics["stat2_conflicts"].append(
                        {"code": code, "board": cfg["name"], "n": len(conflict),
                         "stocks": sorted(conflict)[:10]}
                    )

        kept: set[str] = set()
        n_by_source: dict[str, int] = {}
        for src, codes in sources.items():
            ash = {c for c in codes if is_a_share(c)}
            if not ash:
                continue
            kept |= ash
            n_by_source[src] = len(ash)

        if not kept:
            unmapped.append({"code": code, "name": cfg["name"], "type": type_label,
                             "reason": "no_a_share_constituents_after_filter"})
            continue

        boards[code] = {
            "name": cfg["name"],
            "cache_name": target_name,
            "type": type_label,
            "type_code": cfg["type_code"],
            "codes": sorted(kept),
            "n": len(kept),
            "sources": sorted(n_by_source),
            "n_by_source": n_by_source,
            "join": join,
        }
        diagnostics["type_counts"][type_label] += 1

    diagnostics["alias_conflicts"] = {
        name: owners for name, owners in block_owners.items() if len(owners) > 1
    }
    diagnostics["type_counts"] = dict(diagnostics["type_counts"])
    diagnostics["block_file_names"] = {
        fname: len(blocks) for fname, blocks in block_raw.items()
    }
    # block.dat 在 TDX 里是 gn/zs/fg 的合集，仅用于完整性校验
    named = set(block_raw.get("block_gn.dat", {})) | set(block_raw.get("block_zs.dat", {})) \
        | set(block_raw.get("block_fg.dat", {}))
    dat_names = set(block_raw.get("block.dat", {}))
    diagnostics["block_dat_redundant"] = {
        "names": len(dat_names),
        "names_not_in_gn_zs_fg": sorted(dat_names - named),
        "dat_only_used": False,
    }
    return boards, unmapped, diagnostics


# ── 校验（对照东财映射） ──────────────────────────────────────────────


def _load_audit_module():
    spec = importlib.util.spec_from_file_location("audit_node2_board_stock_dilution", AUDIT_SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载 {AUDIT_SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def em_baseline(board_cache: dict[str, dict]) -> dict[str, Any]:
    """当前 TDX→EM 名称映射的覆盖率（157/358 基线）。"""
    module = _load_audit_module()
    em = module.load_em_boards()
    aliases = module.load_aliases()
    coverage = module.mapping_coverage(board_cache, {}, em, aliases, None, None)
    summary = coverage["summary"]
    usable = {b["code"] for b in coverage["boards"] if b["usable"]}
    return {
        "mapped_boards": summary["strict_matched"],
        "mapped_pct": summary["strict_pct"],
        "loose_matched": summary["loose_matched"],
        "unique_constituents": summary["constituents_unique"],
        "constituents_total": summary["constituents_total"],
        "usable_board_codes": sorted(usable),
        "em_board_constituents": {b["code"]: b["codes"] for b in coverage["boards"] if b["usable"]},
        "em_board_names": len(em),
    }


def _em_overlap(boards: dict[str, dict], em: dict[str, Any]) -> dict[str, Any]:
    """TDX 成分 vs 东财同名板块成分的重合度：验证 join 正确性的独立证据。"""
    em_codes = em.get("em_board_constituents") or {}
    rows = []
    for code, entry in boards.items():
        ref = set(em_codes.get(code) or [])
        if not ref:
            continue
        mine = set(entry["codes"])
        rows.append({
            "code": code,
            "name": entry["name"],
            "n_tdx": len(mine),
            "n_em": len(ref),
            "n_inter": len(mine & ref),
            "em_coverage": round(len(mine & ref) / len(ref), 4),
        })
    if not rows:
        return {"n_pairs": 0}
    rows.sort(key=lambda r: r["em_coverage"])
    cov = [r["em_coverage"] for r in rows]
    return {
        "n_pairs": len(rows),
        "median_em_coverage": round(sorted(cov)[len(cov) // 2], 4),
        "mean_em_coverage": round(sum(cov) / len(cov), 4),
        "p10_em_coverage": round(sorted(cov)[max(0, int(len(cov) * 0.1) - 1)], 4),
        "lowest": rows[:8],
    }


def build_validation(
    board_cache: dict[str, dict],
    boards: dict[str, dict],
    unmapped: list[dict],
    diagnostics: dict[str, Any],
    em: Optional[dict[str, Any]],
) -> dict[str, Any]:
    """全部判定直接从 boards 派生，报告与 JSON 同源。"""
    target = len(board_cache)
    mapped = len(boards)
    unique_codes: set[str] = set()
    for entry in boards.values():
        unique_codes.update(entry["codes"])
    unique_stocks = len(unique_codes)

    # 按目标板块的类型聚合（unmapped 用 unmapped 里记录的类型回填）
    unmapped_type = {u["code"]: u.get("type") for u in unmapped}
    by_type: dict[str, dict[str, float]] = {}
    for code in board_cache:
        entry = boards.get(code)
        tname = entry["type"] if entry is not None else (unmapped_type.get(code) or "unknown")
        bucket = by_type.setdefault(tname, {"target": 0, "mapped": 0, "constituents": 0})
        bucket["target"] += 1
        if entry is not None:
            bucket["mapped"] += 1
            bucket["constituents"] += entry["n"]
    for bucket in by_type.values():
        bucket["mapped_pct"] = round(100.0 * bucket["mapped"] / bucket["target"], 2) if bucket["target"] else 0.0

    ordered = sorted(boards.items(), key=lambda kv: (kv[1]["n"], kv[0]))
    smallest = [{"code": c, "name": e["name"], "type": e["type"], "n": e["n"]} for c, e in ordered[:5]]
    largest = [{"code": c, "name": e["name"], "type": e["type"], "n": e["n"]}
               for c, e in ordered[-5:][::-1]]

    unmapped_sorted = sorted(unmapped, key=lambda u: (u.get("type") or "", u["code"]))
    reason_counts = collections.Counter(u["reason"] for u in unmapped_sorted)

    em_cmp: dict[str, Any] = {}
    if em is not None:
        tdx_only = sorted(set(boards) - set(em["usable_board_codes"]))
        em_only = sorted(set(em["usable_board_codes"]) - set(boards))
        em_cmp = {
            "em_mapped_boards": em["mapped_boards"],
            "em_mapped_pct": em["mapped_pct"],
            "em_unique_constituents": em["unique_constituents"],
            "tdx_mapped_boards": mapped,
            "tdx_mapped_pct": round(100.0 * mapped / target, 2) if target else 0.0,
            "delta_mapped_boards": mapped - em["mapped_boards"],
            "delta_unique_constituents": unique_stocks - em["unique_constituents"],
            "tdx_only_boards": len(tdx_only),
            "tdx_only_examples": [
                {"code": c, "name": boards[c]["name"], "n": boards[c]["n"]} for c in tdx_only[:15]
            ],
            "em_only_boards": [
                {"code": c, "name": (board_cache.get(c) or {}).get("name", "")} for c in em_only
            ],
            "em_overlap": _em_overlap(boards, em),
        }

    target_ok = mapped >= 320
    stocks_ok = unique_stocks > 4800
    return {
        "meta": {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "target_boards": target,
            "mapped_boards": mapped,
            "mapped_pct": round(100.0 * mapped / target, 2) if target else 0.0,
            "unique_constituents": unique_stocks,
            "a_share_prefixes": list(A_SHARE_PREFIXES),
        },
        "acceptance": {
            "mapped_boards_ge_320": target_ok,
            "mapped_boards": mapped,
            "unique_constituents_gt_4800": stocks_ok,
            "unique_constituents": unique_stocks,
            "all_passed": bool(target_ok and stocks_ok),
        },
        "coverage_by_type": by_type,
        "em_comparison": em_cmp,
        "unmapped": unmapped_sorted,
        "unmapped_reason_counts": dict(reason_counts),
        "sanity": {
            "largest_boards": largest,
            "smallest_boards": smallest,
            "boards_under_5_constituents": sorted(
                [{"code": c, "name": e["name"], "n": e["n"]} for c, e in boards.items() if e["n"] < 5],
                key=lambda x: x["n"],
            )[:20],
            "industry_name_mismatch": diagnostics["industry_name_mismatch"],
            "alias_conflicts": diagnostics["alias_conflicts"],
            "tdxstat2_industry_conflicts": diagnostics["stat2_conflicts"],
        },
    }


# ── 入口 ──────────────────────────────────────────────────────────────


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--validation-out", type=Path, default=DEFAULT_VALIDATION)
    parser.add_argument("--parts-dir", type=Path, default=DEFAULT_PARTS)
    parser.add_argument("--refresh", action="store_true", help="强制重新下载全部 TDX 原件")
    parser.add_argument("--no-em", action="store_true", help="跳过东财映射对照（更快）")
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)

    with open(BOARD_CACHE, "r", encoding="utf-8") as f:
        board_cache: dict[str, dict] = json.load(f)
    _log(f"目标板块 {len(board_cache)} 个（{BOARD_CACHE.name}）")

    origins = acquire_parts(args.parts_dir, args.refresh)

    cfg3_text = _read_gbk(args.parts_dir / "tdxzs3.cfg")
    cfg_legacy_text = _read_gbk(args.parts_dir / "tdxzs.cfg")
    board_cfg = parse_board_cfg(cfg3_text)
    if len(board_cfg) < 600:
        legacy = parse_board_cfg(cfg_legacy_text)
        if len(legacy) >= len(board_cfg):
            _log(f"tdxzs3.cfg 仅 {len(board_cfg)} 条，回退 tdxzs.cfg（{len(legacy)} 条）")
            board_cfg = legacy
    _log(f"板块定义 {len(board_cfg)} 条（tdxzs3/target 命中 {sum(1 for c in board_cache if c in board_cfg)}）")

    aliases = parse_block_aliases(_read_gbk(args.parts_dir / "tdxbk.cfg"))
    section_names = parse_incon_sections(_read_gbk(args.parts_dir / "incon.dat"))
    tdxhy = parse_tdxhy(_read_gbk(args.parts_dir / "tdxhy.cfg"))
    stat2 = parse_tdxstat2(_read_gbk(args.parts_dir / "tdxstat2.cfg"))
    block_raw = {name: parse_block_file(args.parts_dir / name) for name in BLOCK_FILES}
    _log(
        "解析完成：别名 {} 组 / #TDXNHY {} 条 / #TDXRSHY {} 条 / tdxhy {} 股 / tdxstat2 {} 板".format(
            len(aliases), len(section_names["T"]), len(section_names["X"]), len(tdxhy), len(stat2)
        )
    )
    _log("block 文件：" + ", ".join(f"{k}={len(v)} 板块" for k, v in block_raw.items()))

    boards, unmapped, diagnostics = build_mapping(
        board_cache, board_cfg, aliases, section_names, tdxhy, stat2, block_raw
    )

    meta_sources = []
    for name in list(ZHB_MEMBERS) + list(HQ_FILES) + list(BLOCK_FILES):
        path = args.parts_dir / name
        meta_sources.append({
            "file": name,
            "origin": origins.get(name, "unknown"),
            "bytes": path.stat().st_size,
            "sha256": _sha256(path),
        })

    unique_codes: set[str] = set()
    for entry in boards.values():
        unique_codes.update(entry["codes"])

    payload = {
        "meta": {
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "method": "TDX native files, code-keyed joins (no fuzzy name matching)",
            "target_boards": len(board_cache),
            "mapped_boards": len(boards),
            "unique_stocks": len(unique_codes),
            "sources": meta_sources,
            "join_rules": {
                "industry_t": "tdxhy T-code prefix ⊆ tdxzs3 key (#TDXNHY 同名互证)",
                "industry_x": "tdxhy X-code prefix ⊆ tdxzs3 key (#TDXRSHY 同名互证)",
                "concept/style": "block 文件名 == tdxzs3 全称，或经 tdxbk 简称↔全称别名后精确相等",
                "extra": "tdxstat2 第 14 字段的个股直连 880 代码",
            },
            "a_share_prefixes": list(A_SHARE_PREFIXES),
            "acceptance": {
                "mapped_boards_ge_320": len(boards) >= 320,
                "mapped_boards": len(boards),
                "unique_stocks_gt_4800": len(unique_codes) > 4800,
                "unique_stocks": len(unique_codes),
            },
        },
        "boards": boards,
        "unmapped": sorted(unmapped, key=lambda u: u["code"]),
    }
    _atomic_write_json(args.out, payload)
    _log(f"写入 {args.out}（板块 {len(boards)} / 股票 {len(unique_codes)}）")

    em = None if args.no_em else em_baseline(board_cache)
    validation = build_validation(board_cache, boards, unmapped, diagnostics, em)
    validation["sanity"]["type_counts"] = diagnostics["type_counts"]
    validation["sanity"]["block_file_names"] = diagnostics["block_file_names"]
    validation["sanity"]["block_dat_redundant"] = diagnostics["block_dat_redundant"]
    validation["sanity"]["boards_at_block_cap"] = {
        "n": len(diagnostics["boards_at_block_cap"]),
        "boards": diagnostics["boards_at_block_cap"][:10],
    }
    _atomic_write_json(args.validation_out, validation)
    _log(f"写入 {args.validation_out}")

    acc = validation["acceptance"]
    _log(
        "验收：mapped_boards={} (>=320: {}) / unique_stocks={} (>4800: {}) → {}".format(
            acc["mapped_boards"], acc["mapped_boards_ge_320"],
            acc["unique_constituents"], acc["unique_constituents_gt_4800"],
            "PASS" if acc["all_passed"] else "FAIL",
        )
    )
    if em is not None:
        _log(
            "对照东财映射：{} → {} boards（{}）；唯一成分 {} → {}".format(
                em["mapped_boards"], len(boards), validation["em_comparison"]["delta_mapped_boards"],
                em["unique_constituents"], len(unique_codes),
            )
        )
    return 0 if acc["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
