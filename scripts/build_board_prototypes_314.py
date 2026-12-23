#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""离线构建 314 板块语义原型卡（Node 4 v3.0 Phase 1，零 LLM / 零网络）。

数据来源：
- 314 白名单：``src.got.node4.vocabulary.load_board_vocabulary(as_of=...)``
- 成分股：最新可用 PIT ``data/pit/tdx/<date>/tdx_board_constituents.json``
- 权重：``data/defensive_supply/<date>.json`` 的 ``stocks.*.float_mv``
  （缺失时回退 ``avg_amt_20d``）

输出：``data/got_node4/board_prototypes_314.json``，按代码排序的确定性 JSON。

用法：
    python scripts/build_board_prototypes_314.py \
        --as-of 2026-12-22 \
        --supply-dir data/defensive_supply \
        --pit-dir data/pit/tdx \
        --output data/got_node4/board_prototypes_314.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, Mapping, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.got.family_keywords import FAMILY_KEYWORDS  # noqa: E402
from src.got.node4.vocabulary import BoardVocabulary, load_board_vocabulary  # noqa: E402

DEFAULT_AS_OF = "2026-12-22"
DEFAULT_SUPPLY_DIR = ROOT / "data" / "defensive_supply"
DEFAULT_PIT_DIR = ROOT / "data" / "pit" / "tdx"
DEFAULT_OUTPUT = ROOT / "data" / "got_node4" / "board_prototypes_314.json"
PROTOTYPE_SCHEMA_VERSION = "1.0"

_DATE_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATE_FILE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.json$")
_FAMILY_KEYWORDS_MAP: dict[str, list[str]] = {
    str(family): [str(keyword) for keyword in keywords]
    for family, keywords in FAMILY_KEYWORDS
}
# 主题语义词补充（仍为确定性零 LLM 数据）：补齐能源/农业对商品与灾害事件
# 的语义覆盖，避免仅靠板块全名/成分股无法召回"原油/厄尔尼诺/粮食"类催化。
_OIL_DOMAIN_KEYWORDS: tuple[str, ...] = (
    "原油", "油价", "布伦特", "WTI", "美油", "石油", "炼油", "成品油",
    "霍尔木兹", "红海", "油轮", "战略石油储备", "原油库存", "OPEC",
    "石油储备", "中东",
)
_AGRICULTURE_DOMAIN_KEYWORDS: tuple[str, ...] = (
    "厄尔尼诺", "拉尼娜", "大米", "小麦", "玉米", "大豆", "育种",
    "生物育种", "农机", "农机装备", "极端天气", "干旱", "洪涝",
    "粮食生产", "油料",
)
_OIL_NAME_MARKERS: tuple[str, ...] = ("石油", "油气", "油服")
_AGRICULTURE_NAME_MARKERS: tuple[str, ...] = (
    "农业", "种植", "种业", "养殖", "饲料", "林业", "渔业", "农产品",
    "农药", "化肥", "粮食",
)


def _semantic_family_keywords(name: str, family: str) -> list[str]:
    """按板块名/家族补充确定性的主题语义词（仅 prototype 卡使用）。"""
    extras: list[str] = []
    if any(marker in name for marker in _OIL_NAME_MARKERS):
        extras.extend(_OIL_DOMAIN_KEYWORDS)
    if family == "农业" or any(marker in name for marker in _AGRICULTURE_NAME_MARKERS):
        extras.extend(_AGRICULTURE_DOMAIN_KEYWORDS)
    return extras


def _read_json(path: Path) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise ValueError(f"JSON 顶层不是对象: {path}")
    return payload


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _select_latest_pit_file(pit_dir: Path, as_of: str) -> Path:
    """定位不晚于 ``as_of`` 的最新 PIT 成分文件（支持根目录 / 日期目录 / 文件）。"""
    pit_path = Path(pit_dir)
    if pit_path.is_file():
        return pit_path
    if not pit_path.exists():
        raise FileNotFoundError(f"PIT 目录不存在: {pit_path}")
    direct = pit_path / "tdx_board_constituents.json"
    if direct.is_file():
        return direct

    candidates: list[tuple[str, Path]] = []
    for child in pit_path.iterdir():
        if not child.is_dir() or not _DATE_DIR_RE.match(child.name):
            continue
        constituents = child / "tdx_board_constituents.json"
        if constituents.is_file():
            candidates.append((child.name, constituents))
    if not candidates:
        raise FileNotFoundError(f"PIT 目录下未找到 tdx_board_constituents.json: {pit_path}")
    candidates.sort(key=lambda item: item[0])
    eligible = [item for item in candidates if item[0] <= str(as_of)]
    chosen = eligible[-1] if eligible else candidates[-1]
    return chosen[1]


def _select_latest_supply_file(supply_dir: Path, as_of: str) -> Path:
    """定位不晚于 ``as_of`` 的最新 defensive_supply 文件。"""
    supply_path = Path(supply_dir)
    if supply_path.is_file():
        return supply_path
    if not supply_path.exists():
        raise FileNotFoundError(f"供给目录不存在: {supply_path}")
    exact = supply_path / f"{as_of}.json"
    if exact.is_file():
        return exact

    candidates: list[tuple[str, Path]] = []
    for child in supply_path.iterdir():
        if not child.is_file():
            continue
        match = _DATE_FILE_RE.match(child.name)
        if match:
            candidates.append((match.group(1), child))
    if not candidates:
        raise FileNotFoundError(f"供给目录下未找到 YYYY-MM-DD.json: {supply_path}")
    candidates.sort(key=lambda item: item[0])
    eligible = [item for item in candidates if item[0] <= str(as_of)]
    chosen = eligible[-1] if eligible else candidates[-1]
    return chosen[1]


def _stock_weight(stock: Mapping[str, Any]) -> Optional[float]:
    """优先 float_mv，缺失/非法时回退 avg_amt_20d。"""
    for key in ("float_mv", "avg_amt_20d"):
        raw = stock.get(key)
        if raw is None or raw == "":
            continue
        try:
            return float(raw)
        except (TypeError, ValueError):
            continue
    return None


def _top10_for_board(
    board_codes: list[str],
    stocks: Mapping[str, Mapping[str, Any]],
) -> tuple[list[str], list[str]]:
    rows: list[tuple[float, str, str]] = []
    for raw_code in board_codes:
        code = str(raw_code or "").strip()
        if not code:
            continue
        stock = stocks.get(code)
        if not isinstance(stock, Mapping):
            continue
        weight = _stock_weight(stock)
        if weight is None:
            continue
        name = str(stock.get("name") or "").strip() or code
        rows.append((weight, code, name))
    rows.sort(key=lambda row: (-row[0], row[1]))
    top = rows[:10]
    return [row[2] for row in top], [row[1] for row in top]


def _build_aliases(entry_aliases: tuple[str, ...] | list[str], name: str, cache_name: str) -> list[str]:
    aliases: list[str] = []
    seen: set[str] = set()
    for raw in list(entry_aliases or []) + [cache_name]:
        alias = str(raw or "").strip()
        if not alias or alias == name or alias in seen:
            continue
        seen.add(alias)
        aliases.append(alias)
    return aliases


def _build_prototype_text(
    name: str,
    aliases: list[str],
    cache_name: str,
    top10_stocks: list[str],
    family_keywords: list[str],
) -> str:
    tokens: list[str] = []
    seen: set[str] = set()
    for raw in [name, *aliases, cache_name, *top10_stocks, *family_keywords]:
        token = str(raw or "").strip()
        if not token or token in seen:
            continue
        seen.add(token)
        tokens.append(token)
    return " ".join(tokens)


def compute_boards_hash(boards: Mapping[str, Mapping[str, Any]]) -> str:
    """板块身份哈希：``sha256(sorted(code|name))``。"""
    lines = sorted(
        f"{str(code).strip()}|{str((card or {}).get('name') or '').strip()}"
        for code, card in boards.items()
    )
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def build_board_prototypes_payload(
    as_of: str = DEFAULT_AS_OF,
    supply_dir: Optional[Path | str] = None,
    pit_dir: Optional[Path | str] = None,
) -> dict[str, Any]:
    """构建原型卡 JSON payload（纯确定性，不落盘）。"""
    as_of_text = str(as_of or DEFAULT_AS_OF).strip()
    supply_file = _select_latest_supply_file(Path(supply_dir or DEFAULT_SUPPLY_DIR), as_of_text)
    pit_file = _select_latest_pit_file(Path(pit_dir or DEFAULT_PIT_DIR), as_of_text)

    vocab: BoardVocabulary = load_board_vocabulary(as_of=as_of_text)
    entries = sorted(vocab.entries, key=lambda entry: str(entry.code))
    if not entries:
        raise RuntimeError(f"314 板块词表为空（as_of={as_of_text}）")

    pit_payload = _read_json(pit_file)
    pit_boards = pit_payload.get("boards")
    if not isinstance(pit_boards, Mapping):
        pit_boards = {}
    supply_payload = _read_json(supply_file)
    stocks = supply_payload.get("stocks")
    if not isinstance(stocks, Mapping):
        stocks = {}

    boards: dict[str, dict[str, Any]] = {}
    for entry in entries:
        code = str(entry.code).strip()
        name = str(entry.name).strip()
        board_type = str(entry.board_type).strip()
        family = str(getattr(entry, "family", "") or "").strip()
        pit_board = pit_boards.get(code)
        if not isinstance(pit_board, Mapping):
            pit_board = {}
        cache_name = str(pit_board.get("cache_name") or "").strip()
        board_codes = [str(item) for item in (pit_board.get("codes") or []) if str(item).strip()]
        top10_stocks, top10_stock_codes = _top10_for_board(board_codes, stocks)
        aliases = _build_aliases(tuple(getattr(entry, "aliases", ()) or ()), name, cache_name)
        family_keywords = list(_FAMILY_KEYWORDS_MAP.get(family, []))
        for keyword in _semantic_family_keywords(name, family):
            if keyword not in family_keywords:
                family_keywords.append(keyword)
        prototype_text = _build_prototype_text(
            name=name,
            aliases=aliases,
            cache_name=cache_name,
            top10_stocks=top10_stocks,
            family_keywords=family_keywords,
        )
        boards[code] = {
            "code": code,
            "name": name,
            "board_type": board_type,
            "family": family,
            "aliases": aliases,
            "cache_name": cache_name,
            "top10_stocks": top10_stocks,
            "top10_stock_codes": top10_stock_codes,
            "family_keywords": family_keywords,
            "prototype_text": prototype_text,
        }

    return {
        "version": PROTOTYPE_SCHEMA_VERSION,
        "built_as_of": as_of_text,
        "boards_hash": compute_boards_hash(boards),
        "boards": boards,
    }


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="构建 314 板块语义原型卡（确定性零 LLM 离线构建）"
    )
    parser.add_argument("--as-of", default=DEFAULT_AS_OF, help="基准日 YYYY-MM-DD")
    parser.add_argument(
        "--supply-dir",
        default=str(DEFAULT_SUPPLY_DIR),
        help="defensive_supply 目录（或单个 JSON 文件路径）",
    )
    parser.add_argument(
        "--pit-dir",
        default=str(DEFAULT_PIT_DIR),
        help="PIT tdx 根目录 / 日期目录 / tdx_board_constituents.json",
    )
    parser.add_argument(
        "--output",
        default=str(DEFAULT_OUTPUT),
        help=f"输出 JSON 路径（默认 {DEFAULT_OUTPUT}）",
    )
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    payload = build_board_prototypes_payload(
        as_of=args.as_of,
        supply_dir=args.supply_dir,
        pit_dir=args.pit_dir,
    )
    output = Path(args.output)
    _atomic_write_json(output, payload)
    print(
        f"[board-prototypes] wrote {output} boards={len(payload['boards'])} "
        f"as_of={payload['built_as_of']} hash={payload['boards_hash'][:12]}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
