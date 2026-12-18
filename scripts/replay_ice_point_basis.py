#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""离线回放冰点区间量价分位口径（同刻 13:30 vs 旧面板滞后口径）。

只读本地文件、零网络、零 LLM。读取归档 ``defensive_supply.json`` 的宏观
快照，用 30m 库 ``<=13:30`` bar + ``intraday_1330`` 快照重建同刻成交额历史，
并在重建面板上重算 ``above_ma20_ratio``，输出对比 JSON 表。

用法：
    python scripts/replay_ice_point_basis.py --as-of 2026-12-17
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_AS_OF = "2026-12-17"
DEFAULT_ARCHIVE_DIR = ROOT / "data" / "got_daily" / "20261217"
DEFAULT_PANEL = ROOT / "data" / "_replay" / "v7_panel.parquet"
DEFAULT_SNAPSHOTS = ROOT / "data" / "intraday_1330"
DEFAULT_STORE = ROOT / "data" / "_intraday_30m"

_PANEL_COLUMNS = (
    "trade_date",
    "code",
    "close_1330",
    "close",
    "morning_amount",
    "amount",
    "prev_close",
    "limit_pct",
    "is_st",
)


def _as_of_iso(value: Any) -> str:
    if isinstance(value, pd.Timestamp):
        value = value.date()
    if isinstance(value, date):
        return value.isoformat()
    return str(value).strip()[:10]


def _snapshot_dates(snapshot_dir: Path, as_of: str) -> list[str]:
    root = Path(snapshot_dir)
    if not root.is_dir():
        return []
    out: list[str] = []
    for path in sorted(root.glob("*.parquet")):
        day = path.stem[:10]
        try:
            date.fromisoformat(day)
        except ValueError:
            continue
        if day <= as_of:
            out.append(day)
    return out


def _available_columns(path: Path) -> set[str] | None:
    try:
        import pyarrow.parquet as pq

        return set(pq.ParquetFile(path).schema.names)
    except Exception:  # noqa: BLE001 - optional schema probe
        return None


def _read_panel_columns(path: Path) -> pd.DataFrame:
    source = Path(path)
    if not source.is_file():
        raise FileNotFoundError(f"panel missing: {source}")
    available = _available_columns(source)
    if available:
        columns = [column for column in _PANEL_COLUMNS if column in available]
        frame = pd.read_parquet(source, columns=columns or None)
    else:
        frame = pd.read_parquet(source)
        keep = [column for column in _PANEL_COLUMNS if column in frame.columns]
        frame = frame[keep]
    frame = frame.copy()
    frame["trade_date"] = frame["trade_date"].astype(str).str.slice(0, 10)
    frame["code"] = frame["code"].astype(str).str.slice(0, 6)
    # 统一 13:30 成交额列，避免 bootstrap(仅 morning_amount) 与快照(amount)
    # 拼接后出现 amount=NaN 导致回退分位失真。
    if "morning_amount" in frame.columns:
        morning = pd.to_numeric(frame["morning_amount"], errors="coerce")
        if "amount" in frame.columns:
            amount = pd.to_numeric(frame["amount"], errors="coerce")
            frame["amount"] = amount.where(amount.notna(), morning)
            frame["morning_amount"] = morning.where(morning.notna(), amount)
        else:
            frame["amount"] = morning
    elif "amount" in frame.columns:
        frame["morning_amount"] = pd.to_numeric(frame["amount"], errors="coerce")
    return frame


def _reconstruct_panel(
    *,
    as_of: str,
    panel_path: Path,
    snapshot_dir: Path,
    history_days: int,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Combine bootstrap panel + fresh snapshots (fresh rows win)."""
    bootstrap = _read_panel_columns(panel_path)
    bootstrap = bootstrap.loc[bootstrap["trade_date"] <= as_of].copy()
    bootstrap = bootstrap.drop_duplicates(["trade_date", "code"], keep="last")
    bootstrap_max_date = (
        str(bootstrap["trade_date"].max()) if not bootstrap.empty else None
    )
    bootstrap_dates = sorted(bootstrap["trade_date"].unique().tolist())
    keep_dates = max(int(history_days), 60)
    if len(bootstrap_dates) > keep_dates:
        allowed = set(bootstrap_dates[-keep_dates:])
        bootstrap = bootstrap.loc[bootstrap["trade_date"].isin(allowed)].copy()

    snapshot_frames: list[pd.DataFrame] = []
    local_snapshot_dates = _snapshot_dates(snapshot_dir, as_of)
    for path in sorted(Path(snapshot_dir).glob("*.parquet")):
        day = path.stem[:10]
        if day > as_of:
            continue
        try:
            date.fromisoformat(day)
        except ValueError:
            continue
        try:
            frame = _read_panel_columns(path)
        except Exception:  # noqa: BLE001 - best-effort reconstruction
            continue
        if frame.empty:
            continue
        if "trade_date" not in frame.columns or frame["trade_date"].isna().all():
            frame["trade_date"] = day
        snapshot_frames.append(frame)

    frames = [frame for frame in [bootstrap, *snapshot_frames] if not frame.empty]
    if not frames:
        meta = {
            "local_snapshot_dates": local_snapshot_dates,
            "bootstrap_max_date": bootstrap_max_date,
            "window_dates": [],
            "n_window_dates": 0,
        }
        return pd.DataFrame(), meta

    combined = pd.concat(frames, ignore_index=True)
    combined["trade_date"] = combined["trade_date"].astype(str).str.slice(0, 10)
    combined = combined.loc[combined["trade_date"] <= as_of].copy()
    # Fresh snapshots are concatenated after bootstrap; keep last wins.
    combined = combined.drop_duplicates(["trade_date", "code"], keep="last")
    dates = sorted(combined["trade_date"].unique().tolist())[-int(history_days):]
    combined = combined.loc[combined["trade_date"].isin(dates)].reset_index(drop=True)
    meta = {
        "local_snapshot_dates": local_snapshot_dates,
        "bootstrap_max_date": bootstrap_max_date,
        "window_dates": dates,
        "n_window_dates": len(dates),
    }
    return combined, meta


def _read_archive(archive_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    target = Path(archive_dir)
    if target.is_dir():
        target = target / "defensive_supply.json"
    if not target.is_file():
        raise SystemExit(f"archived defensive_supply.json missing: {target}")
    with target.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    macro = payload.get("macro", {}) or {}
    meta = payload.get("meta", {}) or {}
    return macro, meta


def replay_ice_point_basis(
    *,
    as_of: str = DEFAULT_AS_OF,
    archive_dir: Path = DEFAULT_ARCHIVE_DIR,
    panel_path: Path = DEFAULT_PANEL,
    snapshot_dir: Path = DEFAULT_SNAPSHOTS,
    store_dir: Path = DEFAULT_STORE,
) -> dict[str, Any]:
    """Return the offline basis comparison payload."""
    asof = _as_of_iso(as_of)
    original_macro, archived_meta = _read_archive(Path(archive_dir))
    original_amount_pct60 = original_macro.get("amount_pct60")
    original_above = original_macro.get("above_ma20_ratio")
    original_ice = original_macro.get("ice_point")

    from src.got.node2.amount_history import build_1330_amount_history

    try:
        amount_history, amount_meta = build_1330_amount_history(
            asof,
            store_dir=Path(store_dir),
            snapshot_dir=Path(snapshot_dir),
            bootstrap_panel=Path(panel_path),
            max_days=60,
        )
    except Exception as exc:  # noqa: BLE001 - offline replay must stay readable
        amount_history = {}
        amount_meta = {
            "basis": "missing",
            "dates": [],
            "warnings": [f"{type(exc).__name__}: {exc}"],
        }

    history_days = int(archived_meta.get("history_days") or 75)
    reconstruction_error = None
    panel_rebuilt = pd.DataFrame()
    panel_meta: dict[str, Any] = {}
    try:
        panel_rebuilt, panel_meta = _reconstruct_panel(
            as_of=asof,
            panel_path=Path(panel_path),
            snapshot_dir=Path(snapshot_dir),
            history_days=history_days,
        )
    except Exception as exc:  # noqa: BLE001 - report limitation, still show archive
        reconstruction_error = f"{type(exc).__name__}: {exc}"
        panel_meta = {
            "local_snapshot_dates": _snapshot_dates(Path(snapshot_dir), asof),
            "bootstrap_max_date": None,
            "window_dates": [],
            "n_window_dates": 0,
        }

    macro_same: dict[str, Any] | None = None
    macro_lagged: dict[str, Any] | None = None
    if reconstruction_error is None and not panel_rebuilt.empty:
        try:
            from src.got.node2.defensive_supply import build_macro_context_readonly

            macro_same = build_macro_context_readonly(
                panel_rebuilt,
                as_of=asof,
                amount_1330_history=amount_history,
            )
            macro_lagged = build_macro_context_readonly(
                panel_rebuilt,
                as_of=asof,
                amount_1330_history=None,
            )
        except Exception as exc:  # noqa: BLE001 - report limitation
            reconstruction_error = f"{type(exc).__name__}: {exc}"

    corrected_pct = None
    corrected_basis = "missing"
    fallback_pct = None
    above_recomputed = None
    if macro_same is not None:
        corrected_pct = macro_same.get("amount_pct60")
        corrected_basis = str(macro_same.get("amount_pct60_basis") or "missing")
        above_recomputed = macro_same.get("above_ma20_ratio")
    if macro_lagged is not None:
        fallback_pct = macro_lagged.get("amount_pct60")

    archived_window_dates = list(archived_meta.get("input_window_dates") or [])
    local_snapshot_dates = list(panel_meta.get("local_snapshot_dates") or [])
    bootstrap_max = panel_meta.get("bootstrap_max_date")
    missing_snapshot_dates: list[str] = []
    extra_snapshot_dates: list[str] = []
    if archived_window_dates and bootstrap_max:
        archived_after = [
            day for day in archived_window_dates if str(day) > str(bootstrap_max)
        ]
        missing_snapshot_dates = [
            day for day in archived_after if day not in set(local_snapshot_dates)
        ]
        extra_snapshot_dates = [
            day
            for day in local_snapshot_dates
            if day not in set(archived_window_dates) and day > str(bootstrap_max)
        ]

    above_unavailable = above_recomputed is None
    above_for_ice = above_recomputed if not above_unavailable else original_above
    if corrected_pct is not None and above_for_ice is not None:
        ice_point_corrected = bool(
            float(above_for_ice) <= 0.30 and float(corrected_pct) <= 0.30
        )
    else:
        ice_point_corrected = False
    ice_point_flipped = bool(bool(original_ice) != bool(ice_point_corrected))

    dates_count = (
        int(macro_same.get("amount_pct60_days") or 0)
        if macro_same is not None
        else 0
    )
    if dates_count <= 0:
        dates_count = len(amount_history)

    note_parts = [
        "offline same-time 13:30 percentile rebuilt from 30m store bars <=13:30, "
        "intraday_1330 snapshots and bootstrap v7 panel (priority: snapshot > "
        "30m > bootstrap); ice_point rule unchanged "
        "(above_ma20_ratio<=0.30 and amount_pct60<=0.30)"
    ]
    if amount_meta.get("coverage_note"):
        note_parts.append(f"coverage: {amount_meta['coverage_note']}")
    if amount_meta.get("warnings"):
        note_parts.append(
            "amount_history warnings: " + "; ".join(str(w) for w in amount_meta["warnings"])
        )
    if reconstruction_error is not None:
        note_parts.append(f"panel reconstruction failed: {reconstruction_error}")
    if above_unavailable:
        note_parts.append(
            "above_ma20_ratio recomputation unavailable; "
            "retained archived above_ma20_ratio for ice_point_corrected"
        )
    elif missing_snapshot_dates:
        note_parts.append(
            "above_ma20_ratio recomputed on available panel/snapshot dates; "
            f"archived snapshot dates missing locally: {missing_snapshot_dates}; "
            "may differ from archived original"
        )
    if extra_snapshot_dates:
        note_parts.append(
            f"local snapshot dates not in archived window: {extra_snapshot_dates}"
        )

    return {
        "as_of": asof,
        "original_amount_pct60": original_amount_pct60,
        "corrected_amount_pct60_same_time": corrected_pct,
        "corrected_basis": corrected_basis,
        "fallback_completed_days_lagged_amount_pct60": fallback_pct,
        "above_ma20_ratio_original": original_above,
        "above_ma20_ratio_recomputed": above_recomputed,
        "ice_point_original": original_ice,
        "ice_point_corrected": ice_point_corrected,
        "ice_point_flipped": ice_point_flipped,
        "dates_count": dates_count,
        "amount_history_sources": dict(amount_meta.get("sources") or {}),
        "coverage_note": amount_meta.get("coverage_note"),
        "overlap_latest": amount_meta.get("overlap_latest"),
        "note": "; ".join(note_parts),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="离线回放冰点区间 13:30 同刻成交额分位口径对比"
    )
    parser.add_argument("--as-of", default=DEFAULT_AS_OF, help="交易日 YYYY-MM-DD")
    parser.add_argument(
        "--archive-dir",
        type=Path,
        default=DEFAULT_ARCHIVE_DIR,
        help="归档目录（含 defensive_supply.json）",
    )
    parser.add_argument("--panel", type=Path, default=DEFAULT_PANEL, help="bootstrap 面板 parquet")
    parser.add_argument(
        "--snapshots", type=Path, default=DEFAULT_SNAPSHOTS, help="13:30 快照目录"
    )
    parser.add_argument("--store", type=Path, default=DEFAULT_STORE, help="30m 库目录")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result = replay_ice_point_basis(
        as_of=str(args.as_of)[:10],
        archive_dir=args.archive_dir,
        panel_path=args.panel,
        snapshot_dir=args.snapshots,
        store_dir=args.store,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
