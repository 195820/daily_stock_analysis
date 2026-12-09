# -*- coding: utf-8 -*-
# HISTORICAL READ-ONLY (2026-12-09 Node 6 v2.0): 依赖已退役的 Node 6 v2/v3/A6/埋伏/K30 接口，仅保留供历史审计阅读，不可直接运行；现行核心见 src/got/node6/regime.py + v5_defensive.py。
"""构建 Node 6 融合评分「板块-日」面板（Batch 1）。

输入：
- `data/got_daily/YYYYMMDD/{market,sector,capital,news,sentiment,unified}.json`
- A6：生产 `agent_glue.json` 优先，缺失/无效时回退
  `data/_replay/node6_v3_a6/YYYY-MM-DD.json`
- 价格：`data/_replay/board_ohlcv_cache.json`
- 可选 AI 归属：`data/_replay/node4_attribution_strict/YYYY-MM-DD.json`

输出：
- `panel.jsonl`（一行 = 板块-日）
- `panel_meta.json`（覆盖/缺失/标签/版本/hash）

只读归档，不写生产、不调用 LLM。Universe = 生产 K30 ∪ 持仓，与
`_pre_rank_features` + `build_aperture` 一致。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.got.archive import load_daily_contexts  # noqa: E402
from src.got.node6.aperture import build_aperture  # noqa: E402
from src.got.node6.fusion import MODEL_VERSION, FusionModel  # noqa: E402
from src.got.node6.fusion_features import (  # noqa: E402
    ALL_FEATURES,
    FEATURE_VERSION,
    build_feature_rows,
)
from src.got.node6.fusion_labels import PriceBook, build_forward_labels  # noqa: E402
from src.got.nodes.aggregator import AggregatorNode  # noqa: E402
from src.got.schemas import SemanticGlueResult  # noqa: E402

ARCHIVE_ROOT = ROOT / "data" / "got_daily"
DEFAULT_PRICE_CACHE = ROOT / "data" / "_replay" / "board_ohlcv_cache.json"
DEFAULT_A6_REPLAY = ROOT / "data" / "_replay" / "node6_v3_a6"
DEFAULT_ATTRIBUTION = ROOT / "data" / "_replay" / "node4_attribution_strict"
HORIZONS = (5, 10)
BLOCK_LEN = 5


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _load_glue(day_dir: Path, iso: str, replay_dir: Path) -> tuple[Optional[SemanticGlueResult], str]:
    production = day_dir / "agent_glue.json"
    candidates = [production, replay_dir / f"{iso}.json"]
    for path in candidates:
        if not path.exists():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if path == candidates[1]:
                payload = payload.get("glue") if isinstance(payload, dict) else None
            if not isinstance(payload, dict):
                continue
            glue = SemanticGlueResult.model_validate(payload)
            return glue, "agent_glue" if path == production else "a6_replay"
        except Exception:  # noqa: BLE001 — 单个 A6 产物坏掉不阻断面板
            continue
    return None, ""


def _load_attribution(path: Path) -> tuple[dict[str, list[dict]], str]:
    if not path.exists():
        return {}, ""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}, ""
    rows = payload.get("board_news_evidence") if isinstance(payload, dict) else None
    if not isinstance(rows, dict):
        return {}, ""
    return rows, str(payload.get("variant") or "unknown")


def _date_dirs(start: Optional[date], end: Optional[date]) -> list[Path]:
    result = []
    for path in sorted(ARCHIVE_ROOT.iterdir()):
        if not path.is_dir() or not path.name.isdigit() or len(path.name) != 8:
            continue
        try:
            day = date(int(path.name[:4]), int(path.name[4:6]), int(path.name[6:]))
        except ValueError:
            continue
        if start and day < start:
            continue
        if end and day > end:
            continue
        if (path / "sector.json").exists():
            result.append(path)
    return result


def _apply_labels(
    row: dict[str, Any],
    *,
    price_book: PriceBook,
    iso: str,
    codes: list[str],
    benchmark_codes: list[str],
    horizon: int,
) -> None:
    labels = build_forward_labels(
        price_book,
        day=iso,
        codes=codes,
        benchmark_codes=benchmark_codes,
        horizon=horizon,
    )
    for code in codes:
        target = row[code]
        label = labels.get(code) or {}
        target[f"fwd_return_h{horizon}"] = label.get("fwd_return")
        target[f"fwd_excess_h{horizon}"] = label.get("fwd_excess")
        if horizon == 5:
            target["fwd_rank_h5"] = label.get("fwd_rank")


def _coverage(rows: list[dict[str, Any]], key: str) -> float:
    if not rows:
        return 0.0
    present = sum(1 for row in rows if row.get(key) is not None)
    return round(present / len(rows), 4)


def build_panel(
    *,
    start: Optional[date] = None,
    end: Optional[date] = None,
    price_cache: Path = DEFAULT_PRICE_CACHE,
    a6_replay: Path = DEFAULT_A6_REPLAY,
    attribution_dir: Path = DEFAULT_ATTRIBUTION,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    price_book = PriceBook.load(price_cache) if price_cache.exists() else None
    rows: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    a6_days = 0
    attribution_days = 0
    a6_sources: Counter[str] = Counter()
    dates: list[str] = []

    for day_dir in _date_dirs(start, end):
        day = date(int(day_dir.name[:4]), int(day_dir.name[4:6]), int(day_dir.name[6:]))
        iso = day.isoformat()
        try:
            contexts = load_daily_contexts(day)
        except Exception as exc:  # noqa: BLE001
            skipped.append({"date": iso, "reason": f"context_load: {exc}"})
            continue
        sector = contexts.get("sector")
        capital = contexts.get("capital")
        news = contexts.get("news")
        sentiment = contexts.get("sentiment")
        market = contexts.get("market")
        unified = contexts.get("unified")
        if not all([sector, capital, news, sentiment, market]):
            skipped.append({"date": iso, "reason": "missing_contexts"})
            continue

        shortlist = AggregatorNode._pre_rank_features(
            list(getattr(sector, "features", None) or []),
            universe=list(getattr(sector, "candidate_universe", None) or []),
        )
        aperture = build_aperture(
            shortlist,
            list(getattr(sector, "holdings_sectors", None) or []),
        )
        codes = aperture.codes
        if not codes:
            skipped.append({"date": iso, "reason": "empty_aperture"})
            continue

        glue, glue_source = _load_glue(day_dir, iso, a6_replay)
        if glue is not None:
            a6_days += 1
            a6_sources[glue_source] += 1
        attribution, attribution_variant = _load_attribution(attribution_dir / f"{iso}.json")
        if not attribution:
            attribution, attribution_variant = _load_attribution(
                attribution_dir / f"{day.strftime('%Y%m%d')}.json"
            )
        if attribution:
            attribution_days += 1

        regime = getattr(unified, "market_regime", None) if unified is not None else None
        batch = build_feature_rows(
            aperture=aperture,
            sector=sector,
            capital=capital,
            news=news,
            sentiment=sentiment,
            glue=glue,
            market=market,
            regime=regime,
            as_of=day,
            board_news_evidence=attribution or None,
        )
        day_rows = batch.rows
        for code in codes:
            row = day_rows[code]
            row["date"] = iso
            row["node2_schema_version"] = str(_get(sector, "schema_version") or "")
            row["a6_status"] = batch.meta.get("a6_status") or ""
            row["a6_source"] = glue_source
            row["a6_prompt_variant"] = str(_get(glue, "prompt_variant") or "")
            row["a6_as_of"] = iso if glue is not None else ""
            row["attribution_source"] = attribution_variant if attribution else ""
            row["attribution_coverage"] = _get(news, "board_attribution_coverage")
            # 价格层技术兜底：旧 Node 2 归档偶发缺 ma60_bias / 动量 / 回撤；
            # 只在原值缺失时补，来源逐行留痕，不覆盖 Node 2 值。
            if price_book is not None:
                fallbacks = {
                    "t_ma60_bias": price_book.ma60_bias(code, iso),
                    "t_momentum_5d": price_book.momentum(code, iso, 5),
                    "t_momentum_10d": price_book.momentum(code, iso, 10),
                    "t_drawdown_20d": price_book.drawdown_20d(code, iso),
                }
                fallback_used = []
                for key, value in fallbacks.items():
                    if row.get(key) is None and value is not None:
                        row[key] = value
                        fallback_used.append(key)
                row["t_price_fallback"] = ",".join(fallback_used)
                if row.get("t_ma60_bias") is not None:
                    row["t_ma60_source"] = (
                        "price_cache" if "t_ma60_bias" in fallback_used else "node2"
                    )
                else:
                    row["t_ma60_source"] = ""
            else:
                row["t_ma60_source"] = "node2" if row.get("t_ma60_bias") is not None else ""

        if price_book is not None:
            for horizon in HORIZONS:
                _apply_labels(
                    day_rows,
                    price_book=price_book,
                    iso=iso,
                    codes=codes,
                    benchmark_codes=[str(_get(item, "code") or "") for item in shortlist],
                    horizon=horizon,
                )
        else:
            for row in day_rows.values():
                for horizon in HORIZONS:
                    row[f"fwd_return_h{horizon}"] = None
                    row[f"fwd_excess_h{horizon}"] = None
                row["fwd_rank_h5"] = None

        for code in codes:
            rows.append(day_rows[code])
        dates.append(iso)

    rows.sort(key=lambda row: (row["date"], row["code"]))
    meta = _build_meta(rows, dates, skipped, a6_days, a6_sources, attribution_days)
    return rows, meta


def _build_meta(
    rows: list[dict[str, Any]],
    dates: list[str],
    skipped: list[dict[str, str]],
    a6_days: int,
    a6_sources: Counter[str],
    attribution_days: int,
) -> dict[str, Any]:
    feature_coverage = {
        feature: _coverage(rows, feature) for feature in ALL_FEATURES
    }
    label_coverage = {
        key: _coverage(rows, key)
        for key in (
            "fwd_return_h5", "fwd_excess_h5", "fwd_rank_h5",
            "fwd_return_h10", "fwd_excess_h10",
        )
    }
    return {
        "feature_version": FEATURE_VERSION,
        "model_version": MODEL_VERSION,
        "n_rows": len(rows),
        "n_days": len(dates),
        "n_blocks": math.ceil(len(dates) / BLOCK_LEN) if dates else 0,
        "block_len": BLOCK_LEN,
        "date_range": [dates[0], dates[-1]] if dates else [],
        "dates": dates,
        "skipped": skipped,
        "a6_days": a6_days,
        "a6_sources": dict(a6_sources),
        "attribution_days": attribution_days,
        "feature_coverage": feature_coverage,
        "missing_rate": {
            feature: round(1.0 - coverage, 4)
            for feature, coverage in feature_coverage.items()
        },
        "label_coverage": label_coverage,
        "avg_aperture": round(len(rows) / len(dates), 3) if dates else 0.0,
        "warnings": [
            "A6 缺失日仅保留非 A6 特征；A 组缺失按中性 0 处理"
            if a6_days < len(dates) else "",
            "标签使用 T+1 open → T+h close；无价格/不足 benchmark 记 None"
            if any(value < 1.0 for value in label_coverage.values()) else "",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="构建 Node 6 融合评分面板")
    parser.add_argument("--start", type=str, default=None, help="YYYY-MM-DD（含）")
    parser.add_argument("--end", type=str, default=None, help="YYYY-MM-DD（含）")
    parser.add_argument("--out", type=str, default=str(ROOT / "data" / "_replay" / "node6_fusion" / "panel.jsonl"))
    parser.add_argument("--meta", type=str, default=str(ROOT / "data" / "_replay" / "node6_fusion" / "panel_meta.json"))
    parser.add_argument("--price-cache", type=str, default=str(DEFAULT_PRICE_CACHE))
    parser.add_argument("--a6-replay", type=str, default=str(DEFAULT_A6_REPLAY))
    parser.add_argument("--attribution-dir", type=str, default=str(DEFAULT_ATTRIBUTION))
    args = parser.parse_args()

    start = date.fromisoformat(args.start) if args.start else None
    end = date.fromisoformat(args.end) if args.end else None
    rows, meta = build_panel(
        start=start,
        end=end,
        price_cache=Path(args.price_cache),
        a6_replay=Path(args.a6_replay),
        attribution_dir=Path(args.attribution_dir),
    )
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = "\n".join(
        json.dumps(row, ensure_ascii=False, default=str, allow_nan=False) for row in rows
    )
    if payload:
        payload += "\n"
    out.write_text(payload, encoding="utf-8")
    meta["panel_path"] = str(out)
    meta["panel_sha256"] = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    meta_path = Path(args.meta)
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(
        json.dumps(meta, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "rows": meta["n_rows"],
        "days": meta["n_days"],
        "a6_days": meta["a6_days"],
        "label_h5": meta["label_coverage"]["fwd_excess_h5"],
        "label_h10": meta["label_coverage"]["fwd_excess_h10"],
        "out": str(out),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
