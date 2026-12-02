#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT v5 Stage 2：个股资金流日快照采集器（同花顺批量接口）。

上游可行性：`docs/got/plans/GOT_V5_STAGE2_FEASIBILITY_20261202.md`
（`akshare.stock_fund_flow_individual(symbol="即时")`：~12.6s / ~5,218 行 / 10 列，
字段粒度为金额口径，`field_grade="net_amount_only"`）。

纪律：
  - 零 LLM、不读 `.env` 任何 key；
  - 只写 `data/capital/stock_flow_daily/`（失败记录写 `_failures/`）；
  - 不写 `data/got_daily/`、不写生产数据库；
  - 质量门禁先于落盘：脏数据只写失败记录，绝不写 CSV。

用法：
    python scripts/collect_daily_stock_flow.py                # 当日快照
    python scripts/collect_daily_stock_flow.py --dry-run      # 取数+QA，不落盘
    python scripts/collect_daily_stock_flow.py --date 2026-12-02 --allow-historical
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import os
import sys
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Optional

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

logger = logging.getLogger("collect_daily_stock_flow")

DEFAULT_OUT_DIR = ROOT / "data" / "capital" / "stock_flow_daily"
SOURCE = "akshare.stock_fund_flow_individual(symbol='即时')"
FIELD_GRADE = "net_amount_only"

# 同花顺 10 列 → 输出列（顺序即 CSV 列顺序前缀）。
COLUMN_MAP = {
    "股票代码": "code",
    "股票简称": "name",
    "最新价": "close",
    "涨跌幅": "pct_chg",
    "换手率": "turnover",
    "流入资金": "inflow",
    "流出资金": "outflow",
    "净额": "net_flow",
    "成交额": "amount",
}
OUTPUT_COLUMNS = [
    "trade_date",
    "code",
    "name",
    "close",
    "pct_chg",
    "turnover",
    "inflow",
    "outflow",
    "net_flow",
    "amount",
    "net_flow_ratio",
]

MIN_ROWS = 5000
MIN_NON_NULL_RATIO = 0.95
UNIT_MULTIPLIERS = {"亿": 1e8, "万": 1e4}
EMPTY_TOKENS = {"", "-", "--", "—", "None", "nan", "NaN", "null"}


# ----------------------------------------------------------------------
# 纯函数：解析 / 归一化
# ----------------------------------------------------------------------
def parse_amount(value: Any) -> Optional[float]:
    """把 `1.23亿` / `4567.89万` / `1234.5` / `-1.2亿` 解析为元（float）。

    `-` / `--` / 空串 / None / 非数值 → None。
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None

    text = str(value).strip().replace(",", "").replace("，", "").replace(" ", "")
    if text in EMPTY_TOKENS:
        return None
    multiplier = 1.0
    if text.endswith("元"):
        text = text[:-1]
    for suffix, factor in UNIT_MULTIPLIERS.items():
        if text.endswith(suffix):
            text = text[: -len(suffix)]
            multiplier = factor
            break
    if text in EMPTY_TOKENS:
        return None
    try:
        number = float(text) * multiplier
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _numeric_column(series: pd.Series) -> pd.Series:
    cleaned = (
        series.astype(str)
        .str.strip()
        .str.replace(",", "", regex=False)
        .str.replace("，", "", regex=False)
        .str.replace("%", "", regex=False)
        .str.replace(" ", "", regex=False)
    )
    cleaned = cleaned.mask(cleaned.isin(EMPTY_TOKENS))
    return pd.to_numeric(cleaned, errors="coerce")


def _normalize_code(value: Any) -> str:
    text = str(value).strip()
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    if text.isdigit() and len(text) <= 6:
        return text.zfill(6)
    return text


def normalize_frame(frame: pd.DataFrame, trade_date: Any) -> pd.DataFrame:
    """同花顺原始表 → 规范快照表（按 code 升序、6 位零填充、金额转元）。"""
    missing = [column for column in COLUMN_MAP if column not in frame.columns]
    if missing:
        raise ValueError(f"missing columns: {missing}")

    normalized = pd.DataFrame(index=frame.index)
    normalized["trade_date"] = str(trade_date)
    normalized["code"] = frame["股票代码"].map(_normalize_code)
    normalized["name"] = frame["股票简称"].astype(str).str.strip()
    normalized["close"] = _numeric_column(frame["最新价"])
    normalized["pct_chg"] = _numeric_column(frame["涨跌幅"])
    normalized["turnover"] = _numeric_column(frame["换手率"])
    normalized["inflow"] = frame["流入资金"].map(parse_amount)
    normalized["outflow"] = frame["流出资金"].map(parse_amount)
    normalized["net_flow"] = frame["净额"].map(parse_amount)
    normalized["amount"] = frame["成交额"].map(parse_amount)

    ratios: list[Optional[float]] = []
    for net_flow, amount in zip(normalized["net_flow"], normalized["amount"]):
        if pd.isna(net_flow) or pd.isna(amount) or float(amount) <= 0:
            ratios.append(None)
        else:
            ratios.append(float(net_flow) / float(amount))
    normalized["net_flow_ratio"] = ratios

    normalized = normalized.sort_values("code", kind="mergesort").reset_index(drop=True)
    return normalized[OUTPUT_COLUMNS]


# ----------------------------------------------------------------------
# 纯函数：质量门禁 / 指纹 / 落盘
# ----------------------------------------------------------------------
def snapshot_hash(frame: pd.DataFrame) -> str:
    """sorted `code:net_flow` 的 SHA-256 指纹（跨日相同即视为未更新）。"""
    pairs = sorted(
        (str(code), value) for code, value in zip(frame["code"], frame["net_flow"])
    )
    payload = "\n".join(
        f"{code}:" + ("-" if pd.isna(value) else f"{float(value):.2f}")
        for code, value in pairs
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def quality_gate(
    frame: pd.DataFrame,
    previous_hash: Optional[str] = None,
    *,
    min_rows: int = MIN_ROWS,
    min_non_null_ratio: float = MIN_NON_NULL_RATIO,
) -> dict[str, Any]:
    """写盘前门禁：行数 / 净额非空比例 / 非全零 / 与上一日指纹不同。"""
    rows = int(len(frame))
    non_null = int(frame["net_flow"].notna().sum()) if rows else 0
    ratio = (non_null / rows) if rows else 0.0
    current_hash = snapshot_hash(frame) if rows else ""
    reasons: list[str] = []
    if rows < min_rows:
        reasons.append(f"rows {rows} < {min_rows}")
    if ratio < min_non_null_ratio:
        reasons.append(f"non_null_ratio {ratio:.4f} < {min_non_null_ratio:.2f}")
    if non_null == 0 or not frame["net_flow"].fillna(0.0).abs().gt(0).any():
        reasons.append("net_flow all zero")
    if previous_hash and current_hash == previous_hash:
        reasons.append("hash equals previous snapshot")
    return {
        "ok": not reasons,
        "rows": rows,
        "non_null": non_null,
        "non_null_ratio": ratio,
        "hash": current_hash,
        "reasons": reasons,
    }


def _atomic_write_text(path: Path, text: str) -> None:
    tmp_path = path.with_name(path.name + ".tmp")
    tmp_path.write_text(text, encoding="utf-8")
    os.replace(tmp_path, path)


def write_snapshot(
    frame: pd.DataFrame, meta: dict[str, Any], out_dir: Path
) -> tuple[Path, Path]:
    """原子写 `<date>.csv` + `<date>.meta.json`（tmp → replace）。"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    trade_date = str(meta["trade_date"])
    csv_path = out_dir / f"{trade_date}.csv"
    meta_path = out_dir / f"{trade_date}.meta.json"

    csv_tmp = csv_path.with_name(csv_path.name + ".tmp")
    frame.to_csv(csv_tmp, index=False, encoding="utf-8")
    os.replace(csv_tmp, csv_path)

    _atomic_write_text(
        meta_path, json.dumps(meta, ensure_ascii=False, indent=2, sort_keys=True)
    )
    return csv_path, meta_path


def write_failure_record(
    payload: dict[str, Any], out_dir: Path, trade_date: str
) -> Path:
    failures_dir = Path(out_dir) / "_failures"
    failures_dir.mkdir(parents=True, exist_ok=True)
    path = failures_dir / f"{trade_date}.json"
    _atomic_write_text(
        path, json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    )
    return path


def _previous_snapshot_hash(
    out_dir: Path, trade_date: date
) -> Optional[str]:
    out_dir = Path(out_dir)
    if not out_dir.exists():
        return None
    target = trade_date.isoformat()
    suffix = ".meta.json"
    candidates: list[tuple[str, Path]] = []
    for path in out_dir.glob(f"*{suffix}"):
        name = path.name[: -len(suffix)]
        if name < target:
            candidates.append((name, path))
    if not candidates:
        return None
    _, latest = max(candidates)
    try:
        return json.loads(latest.read_text(encoding="utf-8")).get("hash")
    except Exception as exc:  # 损坏的 meta 不应阻断当日采集
        logger.warning("unreadable previous meta %s: %s", latest, exc)
        return None


# ----------------------------------------------------------------------
# 交易日 / 取数
# ----------------------------------------------------------------------
def is_trading_day(day: date) -> bool:
    """周末直接 False；否则用 trading_calendar 公共 API（不可用时告警并放行）。"""
    if day.weekday() >= 5:
        return False
    try:
        from src.core.trading_calendar import is_market_open
    except Exception as exc:
        logger.warning("trading calendar unavailable (%s); weekday check only", exc)
        return True
    try:
        return bool(is_market_open("cn", day))
    except Exception as exc:
        logger.warning("is_market_open failed (%s); weekday check only", exc)
        return True


def fetch_snapshot() -> pd.DataFrame:
    """同花顺个股资金流「即时」批量快照（~13s / ~5,200 行）。"""
    import akshare as ak

    return ak.stock_fund_flow_individual(symbol="即时")


def _fetch_with_retries(
    fetch_fn: Callable[[], pd.DataFrame],
    retries: int,
    *,
    max_backoff_s: float = 10.0,
) -> tuple[pd.DataFrame, int]:
    """最多 `retries` 次尝试，指数退避；全部失败抛出最后一次异常。"""
    attempts = max(1, int(retries))
    last_error: Optional[Exception] = None
    for attempt in range(1, attempts + 1):
        try:
            return fetch_fn(), attempt
        except Exception as exc:
            last_error = exc
            logger.warning("fetch attempt %d/%d failed: %s", attempt, attempts, exc)
            if attempt < attempts:
                time.sleep(min(2.0 ** (attempt - 1), max_backoff_s))
    assert last_error is not None
    raise last_error


# ----------------------------------------------------------------------
# 单日流程
# ----------------------------------------------------------------------
def run_once(
    trade_date: date,
    out_dir: Path,
    *,
    dry_run: bool = False,
    retries: int = 3,
    fetch_fn: Optional[Callable[[], pd.DataFrame]] = None,
    check_trading_day: bool = True,
) -> int:
    out_dir = Path(out_dir)
    date_str = trade_date.isoformat()

    if check_trading_day and not is_trading_day(trade_date):
        logger.info("%s is not a trading day; skip", date_str)
        return 0

    fetch_fn = fetch_fn or fetch_snapshot
    attempts = 0
    try:
        raw_frame, attempts = _fetch_with_retries(fetch_fn, retries)
    except Exception as exc:
        payload = {
            "trade_date": date_str,
            "stage": "fetch",
            "error": f"{type(exc).__name__}: {exc}",
            "rows": 0,
            "non_null": 0,
            "hash": "",
            "fetched_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        if not dry_run:
            path = write_failure_record(payload, out_dir, date_str)
            logger.error("fetch failed; failure record: %s", path)
        else:
            logger.error("fetch failed (dry-run, nothing written): %s", payload["error"])
        return 1

    try:
        frame = normalize_frame(raw_frame, date_str)
    except Exception as exc:
        payload = {
            "trade_date": date_str,
            "stage": "normalize",
            "error": f"{type(exc).__name__}: {exc}",
            "rows": int(len(raw_frame)) if hasattr(raw_frame, "__len__") else 0,
            "non_null": 0,
            "hash": "",
            "fetched_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        if not dry_run:
            path = write_failure_record(payload, out_dir, date_str)
            logger.error("normalize failed; failure record: %s", path)
        else:
            logger.error("normalize failed (dry-run, nothing written): %s", payload["error"])
        return 1

    gate = quality_gate(frame, _previous_snapshot_hash(out_dir, trade_date))
    summary = {
        "trade_date": date_str,
        "rows": gate["rows"],
        "non_null": gate["non_null"],
        "hash": gate["hash"],
        "attempts": attempts,
        "dry_run": dry_run,
        "quality_ok": gate["ok"],
        "reasons": gate["reasons"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    if not gate["ok"]:
        payload = {
            "trade_date": date_str,
            "stage": "quality_gate",
            "error": "; ".join(gate["reasons"]),
            "rows": gate["rows"],
            "non_null": gate["non_null"],
            "hash": gate["hash"],
            "fetched_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        if not dry_run:
            path = write_failure_record(payload, out_dir, date_str)
            logger.error("quality gate failed; failure record: %s", path)
        else:
            logger.error("quality gate failed (dry-run, nothing written)")
        return 1

    meta = {
        "trade_date": date_str,
        "fetched_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": SOURCE,
        "field_grade": FIELD_GRADE,
        "rows": gate["rows"],
        "non_null": gate["non_null"],
        "hash": gate["hash"],
        "retries": attempts,
    }
    if dry_run:
        logger.info("dry-run: snapshot passed QA, nothing written")
        return 0
    csv_path, meta_path = write_snapshot(frame, meta, out_dir)
    logger.info("wrote %s and %s", csv_path, meta_path)
    return 0


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Collect daily A-share stock capital flow snapshot (THS batch)."
    )
    parser.add_argument(
        "--date",
        default=None,
        help="trade date YYYY-MM-DD (default: today)",
    )
    parser.add_argument(
        "--out-dir",
        default=str(DEFAULT_OUT_DIR),
        help=f"output directory (default: {DEFAULT_OUT_DIR})",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=3,
        help="total fetch attempts with exponential backoff (default: 3)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="fetch and run QA but write nothing",
    )
    parser.add_argument(
        "--allow-historical",
        action="store_true",
        help="allow a non-today --date (endpoint is realtime; manual testing only)",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        trade_date = (
            date.fromisoformat(args.date) if args.date else date.today()
        )
    except ValueError:
        logger.error("invalid --date %r (expected YYYY-MM-DD)", args.date)
        return 2

    if trade_date != date.today() and not args.allow_historical:
        logger.error(
            "%s != today; the endpoint is realtime. Re-run with --allow-historical "
            "only for a manual test.",
            trade_date,
        )
        return 2

    return run_once(
        trade_date,
        Path(args.out_dir),
        dry_run=args.dry_run,
        retries=args.retries,
    )


if __name__ == "__main__":
    sys.exit(main())
