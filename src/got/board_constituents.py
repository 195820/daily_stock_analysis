# -*- coding: utf-8 -*-
"""个股 → 板块成分表（本地缓存：抓一次，用多日）。

背景：自动成分源全被封——东财 push2（`stock_board_industry_cons_em`）ConnectionError，
本版 akshare 无 THS 成分接口（`stock_board_concept_cons_ths` 不存在），
`get_board_constituents()` 实际只返回板块**列表**不含成员。故成分表改为「一次性导入 +
本地缓存」，由 Node 3 位置轴消费。

落盘约定（任一命中即可，按顺序探测）：

| 路径 | 说明 |
|---|---|
| `data/board_constituents/stock_board_map.csv` | **首选**，手工导出后放这里 |
| `data/board_constituents/stock_board_map.json` | 同上，JSON 版 |
| `data/board_constituents/board_constituents.csv` | 兼容命名 |
| `data/stock_board_map.csv` / `.json` | 兼容命名 |

CSV 列（名称模糊匹配，中英文均可）：

| 语义 | 可接受列名 | 必需 |
|---|---|---|
| 板块 | `板块名称` / `板块` / `所属板块` / `board` / `sector` / `概念` / `行业` | ✅ |
| 股票代码 | `股票代码` / `证券代码` / `代码` / `code` / `symbol` | ✅ |
| 板块类型 | `板块类型` / `类型` / `board_type` / `type` / `source`（`概念`/`concept`/`行业`/`industry`） | 否（缺省 = unknown） |
| 股票名称 | `股票名称` / `证券简称` / `名称` / `name` | 否 |

JSON 支持三种形状：`{board: [code, ...]}`、`{code: {boards: [...], industry: "..."}}`、
`[{"板块名称": ..., "股票代码": ...}, ...]`。

类型语义（决定能否加总）：
- `industry`：一股一行业 → 板块内金额**可以加总**（`boards.exclusive`）；
- `concept` / `unknown`：一股多概念 → 金额会重复计数，只放 `boards.overlapping`
  并标 `overlapping=True`，只用于排序/命中，不得当总量。
"""

from __future__ import annotations

import csv
import json
import logging
import re
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

DISCOVERY_DIR = Path("data/board_constituents")
CANONICAL_PATH = DISCOVERY_DIR / "stock_board_map.csv"
# TDX 本地板块文件导出（block_gn.dat → CSV）：只有 22 个大板块且成员被截断到 400，
# 仅在没有东财 CSV 时兜底（有更好来源时不参与合并）。
TDX_BLOCK_CSV = Path("data/_tdx_block_gn.csv")
FALLBACK_PATHS: tuple[Path, ...] = (
    Path("data/board_constituents/stock_board_map.json"),
    Path("data/board_constituents/board_constituents.csv"),
    Path("data/stock_board_map.csv"),
    Path("data/stock_board_map.json"),
)

BOARD_COLUMNS = ("板块名称", "板块", "所属板块", "blockname", "board", "sector", "概念", "行业")
CODE_COLUMNS = ("股票代码", "证券代码", "代码", "code", "symbol")
NAME_COLUMNS = ("股票名称", "证券简称", "名称", "name")
TYPE_COLUMNS = ("板块类型", "类型", "board_type", "type", "source")

TYPE_ALIASES = {
    "概念": "concept", "概念板块": "concept", "concept": "concept",
    "行业": "industry", "行业板块": "industry", "industry": "industry",
    "2": "concept", "1": "industry",   # TDX block_type：1=行业、2=概念
}

# 非 A 股代码段：B 股（沪 900xxx / 深 200xxx）与板块指数（880xxx/399xxx）不参与个股方位
NON_A_PREFIXES = ("200", "900", "880", "399")

# 指数/上市属性板（东财概念表里混入的「创业成份 / 上证50_ / 央视50_ / 深证100R / AH股」等）
# 不是产业概念，只会在 overlapping 桶里抢排序位。三层判定：显式名单 + 指数名模式 + 后缀。
# 不用裸后缀收口（会把正当概念误杀），指数模式要求「指数前缀 + 2-4 位数字 + 可选 R」。
INDEX_BOARD_EXACT = frozenset({
    "AH股", "AB股", "B股", "H股", "GDR", "含B股", "含H股", "含GDR",
    "MSCI中国", "富时罗素", "标普道琼斯",
})
INDEX_MEMBER_SUFFIXES = ("成份", "成分", "_")
_INDEX_BOARD_PATTERN = re.compile(r"^(上证|深证|中证|沪深|创业板|科创|国证|央视)\d{2,4}R?$")


# 风格/因子/持仓标签类伪板块（东财概念表混入：科技风格 / 高成长股 / 题材股 / 百日新高 /
# 证金持股 …）不是产业概念，同样只会在 overlapping 桶里抢排序位。按后缀收口：
# 这些后缀不会出现在真实产业概念名上（`5G概念`/`固态电池`/`低空经济` 均不受影响）。
STYLE_BOARD_SUFFIXES = (
    "风格", "股", "成长", "价值", "新高", "新低", "重仓", "持股", "标的",
    "预增", "预升", "预降", "扭亏", "转亏", "摘帽", "解禁",
)
# 市值风格板：大盘成长 / 中盘价值 / 小盘成长 …
_STYLE_BOARD_PATTERN = re.compile(r"^(大盘|中盘|小盘|大中小盘)(成长|价值)$")


def is_style_board(name: str) -> bool:
    text = (name or "").strip()
    if not text:
        return False
    if _STYLE_BOARD_PATTERN.match(text):
        return True
    return text.endswith(STYLE_BOARD_SUFFIXES)


def is_index_membership_board(name: str) -> bool:
    text = (name or "").strip()
    if not text:
        return False
    if text in INDEX_BOARD_EXACT:
        return True
    if text.endswith(INDEX_MEMBER_SUFFIXES):
        return True
    return bool(_INDEX_BOARD_PATTERN.match(text))

STALE_WARN_DAYS = 30   # 成分表超过该天数只告警不拒绝（板块归属变动慢）
MAX_BOARD_ROWS = 40    # 落盘板块条数上限（按活跃度）

_CACHE: dict[str, tuple[float, Optional[dict]]] = {}


# =============================================================================
# 工具
# =============================================================================

def _find_column(columns: list[str], candidates: tuple[str, ...]) -> Optional[str]:
    for candidate in candidates:
        for column in columns:
            if column == candidate:
                return column
    lowered = {column: column.lower() for column in columns}
    for candidate in candidates:
        for column, text in lowered.items():
            if candidate.lower() in text:
                return column
    return None


def _norm_code(value: Any) -> str:
    text = str(value).strip()
    if text.endswith(".0"):
        text = text[:-2]
    if "." in text:
        text = text.split(".", 1)[0]
    return text.zfill(6) if text.isdigit() and len(text) < 6 else text


def _norm_type(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return "unknown"
    return TYPE_ALIASES.get(text, TYPE_ALIASES.get(text.lower(), "unknown"))


def _default_type_from_name(path: Path) -> str:
    """文件名兜底类型：`industry_*.csv` / `*行业*` → industry，`concept_*` / `*概念*` → concept。"""
    stem = path.stem.lower()
    if "industry" in stem or "行业" in stem:
        return "industry"
    if "concept" in stem or "概念" in stem:
        return "concept"
    return "unknown"


def discover_sources(path: Optional[Path | str] = None) -> list[Path]:
    """解析要合并的源文件列表。

    - 显式 `path` → 单个文件；
    - 否则扫 `data/board_constituents/` 下所有 *.csv/*.json（跳过 `.progress_*` 等隐藏文件），
      再并上历史兼容路径；同目录多文件按板块互补合并；
    - 一个都没找到时才用 TDX 导出 CSV 兜底。
    """
    if path is not None:
        candidate = Path(path)
        return [candidate] if candidate.exists() else []

    found: list[Path] = []
    if DISCOVERY_DIR.exists():
        found.extend(sorted(
            item for item in DISCOVERY_DIR.iterdir()
            if item.is_file() and item.suffix.lower() in (".csv", ".json")
            and not item.name.startswith(".")
        ))
    for candidate in (CANONICAL_PATH, *FALLBACK_PATHS):
        if candidate.exists():
            found.append(candidate)

    ordered: list[Path] = []
    seen: set[str] = set()
    for item in found:
        key = str(item.resolve())
        if key not in seen:
            seen.add(key)
            ordered.append(item)
    if not ordered and TDX_BLOCK_CSV.exists():
        logger.info(f"[成分表] 无东财 CSV，改用 TDX 导出兜底：{TDX_BLOCK_CSV}")
        ordered.append(TDX_BLOCK_CSV)
    return ordered


def _read_rows(path: Path) -> list[dict]:
    """CSV / JSON → 行字典列表（列名保持原样）。"""
    if path.suffix.lower() in (".json", ".jsonl"):
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, dict):
            rows: list[dict] = []
            for key, value in payload.items():
                if isinstance(value, list):                      # {board: [codes]}
                    rows.extend({"板块名称": key, "股票代码": code} for code in value)
                elif isinstance(value, dict):                    # {code: {boards: [...]}}
                    boards = value.get("boards") or value.get("board") or []
                    industry = value.get("industry")
                    for board in boards:
                        rows.append({"股票代码": key, "板块名称": board,
                                     "板块类型": value.get("type", "unknown")})
                    if industry:
                        rows.append({"股票代码": key, "板块名称": industry, "板块类型": "industry"})
            return rows
        if isinstance(payload, list):
            return [row for row in payload if isinstance(row, dict)]
        return []

    for encoding in ("utf-8-sig", "gbk"):
        try:
            with path.open("r", encoding=encoding, newline="") as handle:
                return list(csv.DictReader(handle))
        except UnicodeDecodeError:
            continue
    logger.warning(f"[成分表] 无法解码 {path}（utf-8/gbk 均失败）")
    return []


# =============================================================================
# 加载
# =============================================================================

def load_board_map(
    path: Optional[Path | str] = None,
    *,
    use_cache: bool = True,
) -> Optional[dict]:
    """加载并规范化成分表。

    Returns:
        None（文件不存在/无有效行）或 dict：
        ``{path, stocks: {code: {boards: [...], industry: str|None}},
        board_types: {board: type}, meta: {rows, stocks, boards, mtime, stale_days}}``
    """
    from src.got.board_filter import is_noise_board

    sources = discover_sources(path)
    if not sources:
        return None
    stamps = tuple((str(item.resolve()), item.stat().st_mtime) for item in sources)
    key = "|".join(f"{name}@{mtime}" for name, mtime in stamps)
    cached = _CACHE.get(key)
    if use_cache and cached and cached[0] == stamps:
        return cached[1]

    # 两阶段：先收「板块 → 成员」，再给每股定一个行业板。
    # 东财行业分 I/II/III 层级（`银行` 与 `银行Ⅱ` 成员相同），直接累加会让
    # `exclusive` 桶重复计数 → 必须每股只保留一个（最细）行业板。
    industry_members: dict[str, set[str]] = {}
    concept_members: dict[str, list[str]] = {}
    board_types: dict[str, str] = {}
    used_sources: list[str] = []
    valid = 0
    skipped_non_a = 0
    skipped_noise: set[str] = set()
    for source in sources:
        rows = _read_rows(source)
        default_type = _default_type_from_name(source)
        file_valid = 0
        for row in rows:
            columns = list(row.keys())
            board_col = _find_column(columns, BOARD_COLUMNS)
            code_col = _find_column(columns, CODE_COLUMNS)
            if board_col is None or code_col is None:
                continue
            board = str(row.get(board_col) or "").strip()
            code = _norm_code(row.get(code_col))
            if not board or not code:
                continue
            if code.startswith(NON_A_PREFIXES):
                skipped_non_a += 1
                continue
            if (is_noise_board(board) or is_index_membership_board(board)
                    or is_style_board(board)):
                skipped_noise.add(board)
                continue
            type_col = _find_column(columns, TYPE_COLUMNS)
            board_type = _norm_type(row.get(type_col) if type_col else "")
            if board_type == "unknown":
                board_type = default_type  # 无类型列时按文件名（industry_*.csv / concept_*.csv）兜底
            valid += 1
            file_valid += 1
            # 同一板块类型冲突时以 industry 优先（industry 决定能否加总，取保守）
            if board_types.get(board, "unknown") != "industry":
                board_types[board] = board_type
            if board_type == "industry":
                industry_members.setdefault(board, set()).add(code)
            else:
                members = concept_members.setdefault(board, [])
                if code not in members:
                    members.append(code)
        if file_valid:
            used_sources.append(str(source))
        elif rows:
            logger.warning(f"[成分表] {source} 有 {len(rows)} 行但无有效数据（列名/过滤不匹配）")

    if not valid:
        logger.warning(f"[成分表] 所有来源均无有效行（需含板块名 + 股票代码列）: {[str(s) for s in sources]}")
        return None

    # 每股选一个行业板。层级优先级 **Ⅱ > Ⅰ > Ⅲ**：
    #   Ⅲ（如「国有大型银行Ⅲ」）只有 4-6 只成分，聚合后方位读数全是小样本噪声；
    #   Ⅰ（如「银行」）过粗、且与 Ⅱ 成员相同会重复；Ⅱ 是资金方位的合适粒度。
    # 同层级再按名称长度/字典序兜底，保证确定性。
    def _specificity(name: str) -> tuple[int, int, str]:
        if "Ⅲ" in name or name.endswith("III"):
            level = 1
        elif "Ⅱ" in name or name.endswith("II"):
            level = 3
        else:
            level = 2
        return (level, len(name), name)

    candidates: dict[str, list[str]] = {}
    for board, members in industry_members.items():
        for code in members:
            candidates.setdefault(code, []).append(board)
    industry_choice = {
        code: max(boards, key=_specificity) for code, boards in candidates.items()
    }
    hierarchy_trimmed = 0
    for code, boards in candidates.items():
        if len(boards) > 1:
            hierarchy_trimmed += 1

    stocks: dict[str, dict] = {}
    board_seen: set[str] = set()
    for code, board in industry_choice.items():
        stocks.setdefault(code, {"boards": [], "industry": None})["industry"] = board
        stocks[code]["boards"].append(board)
        board_seen.add(board)
    for board, members in concept_members.items():
        for code in members:
            slot = stocks.setdefault(code, {"boards": [], "industry": None})
            if board not in slot["boards"]:
                slot["boards"].append(board)
            board_seen.add(board)

    newest = max(mtime for _, mtime in stamps)
    stale_days = None
    try:
        import time as _time
        stale_days = round((_time.time() - newest) / 86400, 1)
    except OSError:
        stale_days = None
    if stale_days is not None and stale_days > STALE_WARN_DAYS:
        logger.warning(
            f"[成分表] 最新来源已 {stale_days:.0f} 天未更新（>{STALE_WARN_DAYS} 天），"
            f"板块归属可能漂移，建议重抓"
        )
    # 只保留真正被用到的板块（层级裁剪后父板不进 board_types，避免调用方误以为它在用）
    board_types = {board: kind for board, kind in board_types.items() if board in board_seen}
    if skipped_noise:
        logger.info(f"[成分表] 跳过噪声板块 {len(skipped_noise)} 个: {sorted(skipped_noise)[:6]}")

    label = "+".join(Path(item).name for item in used_sources) or "+".join(
        Path(str(s)).name for s in sources)
    result = {
        "path": label,
        "sources": used_sources,
        "stocks": stocks,
        "board_types": board_types,
        "meta": {
            "rows": valid,
            "stocks": len(stocks),
            "boards": len(board_seen),
            "sources": used_sources,
            "skipped_non_a": skipped_non_a,
            "skipped_noise_boards": len(skipped_noise),
            "industry_hierarchy_trimmed": hierarchy_trimmed,
            "industry_boards_used": len(set(industry_choice.values())),
            "industry_boards_parsed": len(industry_members),
            "mtime": newest,
            "stale_days": stale_days,
        },
    }
    _CACHE[key] = (stamps, result)
    return result


# =============================================================================
# 位置轴 rollup
# =============================================================================

def _board_activity(row: dict) -> float:
    return (
        abs(row["leverage_net"]) + abs(row["institution_net"])
        + abs(row["hot_money_net"]) + row["block_trade_amount"]
    )


def rollup_positions(stocks: dict[str, dict], board_map: Optional[dict]) -> Optional[dict]:
    """把个股级四类读数聚合到板块。

    - `exclusive`（industry）：一股一行业，金额可直接加总；
    - `overlapping`（concept / unknown）：一股多板，金额按归属累加会重复计数，
      `overlapping=True` 只用于排序/命中，不得当板块总量。
    """
    if not board_map or not stocks:
        return None
    mapping = board_map.get("stocks") or {}
    board_types = board_map.get("board_types") or {}

    exclusive: dict[str, dict] = {}
    overlapping: dict[str, dict] = {}
    matched = 0
    for code, slot in stocks.items():
        info = mapping.get(code)
        if not info:
            continue
        matched += 1
        leverage = slot.get("leverage") or {}
        institution = slot.get("institution") or {}
        hot_money = slot.get("hot_money") or {}
        block_trade = slot.get("block_trade") or {}
        for board in info.get("boards") or []:
            board_type = board_types.get(board, "unknown")
            bucket = exclusive if board_type == "industry" else overlapping
            row = bucket.setdefault(board, {
                "type": board_type,
                "stocks": 0,
                "leverage_net": 0.0,
                "leverage_balance": 0.0,
                "institution_net": 0.0,
                "hot_money_net": 0.0,
                "block_trade_amount": 0.0,
            })
            row["stocks"] += 1
            row["leverage_net"] += leverage.get("net") or 0.0
            row["leverage_balance"] += leverage.get("balance") or 0.0
            row["institution_net"] += institution.get("net") or 0.0
            row["hot_money_net"] += hot_money.get("net") or 0.0
            row["block_trade_amount"] += block_trade.get("amount") or 0.0

    def _finalize(bucket: dict[str, dict], *, overlap: bool) -> dict[str, dict]:
        for row in bucket.values():
            for key in ("leverage_net", "leverage_balance", "institution_net",
                        "hot_money_net", "block_trade_amount"):
                row[key] = round(row[key], 4)
            if overlap:
                row["overlapping"] = True
        ordered = sorted(bucket.items(), key=lambda kv: _board_activity(kv[1]), reverse=True)
        return dict(ordered[:MAX_BOARD_ROWS])

    if not exclusive and not overlapping:
        return None
    total_boards = len(exclusive) + len(overlapping)
    kept_exclusive = _finalize(exclusive, overlap=False)
    kept_overlapping = _finalize(overlapping, overlap=True)
    returned = len(kept_exclusive) + len(kept_overlapping)
    return {
        "exclusive": kept_exclusive,
        "overlapping": kept_overlapping,
        "coverage": {
            "matched_stocks": matched,
            "total_stocks": len(stocks),
            "boards": total_boards,
            "boards_returned": returned,
            "boards_truncated": max(0, total_boards - returned),
            "map_path": board_map.get("path"),
            "map_stale_days": (board_map.get("meta") or {}).get("stale_days"),
        },
    }


# =============================================================================
# 手工导入校验 CLI
# =============================================================================

def _cli() -> int:
    """``python -m src.got.board_constituents [--input X] [--json]``：校验并打印摘要。"""
    import argparse

    parser = argparse.ArgumentParser(description="校验个股→板块成分表（不改数据，只读）")
    parser.add_argument("--input", default=None, help="成分表路径（缺省按约定路径探测）")
    parser.add_argument("--sample", type=int, default=5, help="打印样本行数")
    args = parser.parse_args()

    board_map = load_board_map(args.input)
    if board_map is None:
        print("未找到可解析的成分表。请把文件放到以下任一位置：")
        for candidate in (CANONICAL_PATH, *FALLBACK_PATHS):
            print(f"  - {candidate}")
        print("必需列：板块名称 + 股票代码；可选：板块类型（概念/行业）、股票名称。")
        print("JSON 亦可：{板块: [代码...]} 或 {代码: {boards: [...], industry: \"...\"}}")
        return 1
    meta = board_map["meta"]
    types = {}
    for board_type in board_map["board_types"].values():
        types[board_type] = types.get(board_type, 0) + 1
    print(f"文件: {board_map['path']}")
    print(f"行数: {meta['rows']} | 股票: {meta['stocks']} | 板块: {meta['boards']} | 板块类型: {types}")
    print(f"stale_days: {meta['stale_days']}")
    no_type = [b for b, t in board_map["board_types"].items() if t == "unknown"]
    if no_type:
        print(f"⚠️ {len(no_type)} 个板块无类型（将进 overlapping 分桶，不可加总）: {no_type[:8]}")
    for code, info in list(board_map["stocks"].items())[:max(0, args.sample)]:
        print(f"  {code} industry={info['industry']} boards={info['boards'][:6]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
