#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT v6 Phase 0a 二轨探针：30m 全市场 + 5m 分层样本。

背景：TDX 单连接分页吞吐有限，5m 全市场 30 页/股无法在可接受时间内完成。
本脚本保留 5m 全样本（已有 `_v6_probe_parts`）作为 5m 分层样本，并对
剩余股票补齐 30m 全市场（5 页/股）；XDXR 复用已有样本。

产物：
  data/_replay/_v6_probe_parts/<code>.json   （合并 5m/30m/xdxr）
  data/_replay/v6_data_probe_30m_<YYYYMMDD>.json

口径：
- 30m 完整日：<=13:30 的 bar 数 >=5；
- 5m 完整日：<=13:30 的 bar 数 >=30（仅样本股票）；
- 覆盖率分母：当日日线缓存有 bar 且名称不含 ST；
- 30m 全市场通过 >=400 有效日且覆盖率 >=90% → 路由 30m（精确）；
  否则若 5m 样本通过 → 路由 5m_sample；否则 daily_only。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from scripts.probe_v6_intraday_data import (  # noqa: E402
    DEFAULT_CACHE,
    DEFAULT_END,
    DEFAULT_START,
    FREQS,
    PARTS,
    REPLAY,
    _agg_coverage,
    _atomic_write,
    _load_parts,
    _load_universe,
    _open_tdx_client,
    _probe_freq,
    _summarise,
    _window_stats,
)


def _read_part(code: str) -> dict:
    path = PARTS / f"{code}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _has_freq_days(part: dict, freq: str) -> bool:
    return bool(((part.get("freqs") or {}).get(freq) or {}).get("days"))


def _probe_one(
    client: Any,
    code: str,
    name: str,
    start: str,
    end: str,
    five_m_codes: set[str],
) -> tuple[str, str]:
    old = _read_part(code)
    part: dict[str, Any] = {
        "code": code,
        "name": name,
        "freqs": dict(old.get("freqs") or {}),
        "xdxr": old.get("xdxr") or {},
    }
    status = "ok"
    if not _has_freq_days(part, "30m"):
        result = _probe_freq(client, code, FREQS["30m"], start, end)
        part["freqs"]["30m"] = result
        if result.get("error"):
            part["error"] = result["error"]
            status = "error"
    if code in five_m_codes and not _has_freq_days(part, "5m"):
        result = _probe_freq(client, code, FREQS["5m"], start, end)
        part["freqs"]["5m"] = result
        if result.get("error"):
            part["error"] = result["error"]
            status = "error"
    _atomic_write(PARTS / f"{code}.json", part)
    return code, status


def _chunk(
    codes: list[str],
    names: dict[str, str],
    start: str,
    end: str,
    servers: list[tuple[str, int]],
    server_index: int,
    five_m_codes: set[str],
) -> int:
    done = 0
    client = None
    position = server_index
    for code in codes:
        if client is None:
            for _ in range(len(servers)):
                try:
                    client = _open_tdx_client(servers[position % len(servers)])
                    position += 1
                    break
                except Exception:  # noqa: BLE001
                    client = None
                    position += 1
        if client is None:
            _atomic_write(
                PARTS / f"{code}.json",
                {"code": code, "name": names.get(code, ""), "freqs": {},
                 "error": "no tdx server available"},
            )
            done += 1
            continue
        _, status = _probe_one(
            client,
            code,
            names.get(code, ""),
            start,
            end,
            five_m_codes,
        )
        done += 1
        if status != "ok":
            client = None
    return done


def _select_five_m_sample(
    codes: list[str], parts: dict[str, dict], target: int
) -> set[str]:
    existing = {code for code in codes if _has_freq_days(parts.get(code, {}), "5m")}
    if len(existing) >= target:
        return existing
    remaining = [code for code in codes if code not in existing]
    need = target - len(existing)
    if not remaining or need <= 0:
        return existing
    step = max(1, len(remaining) // need)
    chosen = set(remaining[::step][:need])
    return existing | chosen


def main() -> int:
    ap = argparse.ArgumentParser(description="GOT v6 Phase 0a 二轨探针")
    ap.add_argument("--cache", default=str(DEFAULT_CACHE))
    ap.add_argument("--start", default=DEFAULT_START)
    ap.add_argument("--end", default=DEFAULT_END)
    ap.add_argument("--workers", type=int, default=18)
    ap.add_argument("--five-m-target", type=int, default=500)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    codes, names, calendar, universe = _load_universe(Path(args.cache))
    print(f"universe={len(codes)} calendar={len(calendar)} {calendar[0]}..{calendar[-1]}", flush=True)
    parts = _load_parts(codes)
    five_m_codes = _select_five_m_sample(codes, parts, args.five_m_target)
    print(
        f"five_m_existing={sum(1 for c in codes if _has_freq_days(parts.get(c, {}), '5m'))} "
        f"five_m_target_codes={len(five_m_codes)}",
        flush=True,
    )

    pending = [code for code in codes if not _has_freq_days(parts.get(code, {}), "30m")]
    print(f"pending_30m={len(pending)}", flush=True)

    if pending:
        from data_provider.mootdx_fetcher import _DEFAULT_HQ_SERVERS

        servers = list(_DEFAULT_HQ_SERVERS)
        n_workers = min(max(1, args.workers), len(pending))
        chunks = [pending[i::n_workers] for i in range(n_workers)]
        started = time.time()
        done = 0
        with ThreadPoolExecutor(max_workers=n_workers) as pool:
            futures = {
                pool.submit(
                    _chunk,
                    chunk,
                    names,
                    args.start,
                    args.end,
                    servers,
                    i % len(servers),
                    five_m_codes,
                ): (i, chunk)
                for i, chunk in enumerate(chunks)
            }
            for fut in as_completed(futures):
                i, chunk = futures[fut]
                try:
                    written = fut.result()
                except Exception as exc:  # noqa: BLE001
                    written = 0
                    print(f"  chunk {i} failed: {type(exc).__name__}: {exc}", flush=True)
                done += written
                print(
                    f"  chunk {i} written={written} total={done}/{len(pending)} "
                    f"elapsed={time.time() - started:.0f}s",
                    flush=True,
                )

    parts = _load_parts(codes)
    coverage_all = _agg_coverage(codes, names, calendar, universe, parts, FREQS)
    summary = _summarise(coverage_all, parts, codes, calendar)

    sample_codes = [code for code in codes if _has_freq_days(parts.get(code, {}), "5m")]
    sample_set = set(sample_codes)
    sample_universe = {
        day: [code for code in universe.get(day, []) if code in sample_set]
        for day in universe
    }
    coverage_sample = _agg_coverage(
        sample_codes, names, calendar, sample_universe, parts, FREQS
    )
    sample_valid = [
        row for row in coverage_sample if (row.get("5m_cov") or 0.0) >= 0.9
    ]
    sample_first = sample_valid[0]["date"] if sample_valid else None
    sample_last = sample_valid[-1]["date"] if sample_valid else None
    five_m_sample = _window_stats(
        coverage_sample,
        "5m",
        sample_first or DEFAULT_START,
        sample_last or DEFAULT_END,
    )
    sample_discovery = _window_stats(
        coverage_sample, "5m", max("2024-11-01", sample_first or "2024-11-01"), "2025-12-31"
    )
    sample_oos = _window_stats(coverage_sample, "5m", "2026-01-01", DEFAULT_END)
    summary["five_m_sample"] = {
        "n_codes": len(sample_codes),
        "full": five_m_sample,
        "discovery": sample_discovery,
        "oos": sample_oos,
        "pass_400_90": bool(
            five_m_sample["valid_days"] >= 400
            and (five_m_sample["mean_cov"] or 0.0) >= 0.9
        ),
    }
    gate_30 = summary["gate"]["pass_30m"]
    gate_5 = summary["five_m_sample"]["pass_400_90"]
    route = "30m" if gate_30 else ("5m_sample" if gate_5 else "daily_only")
    summary["gate"] = {
        "route": route,
        "pass_30m_full": gate_30,
        "pass_5m_sample": gate_5,
        "note": "30m 全市场精确；5m 为分层样本，不冒充全市场 5m 门禁",
    }
    summary["meta"] = {
        "built_at": datetime.now().isoformat(timespec="seconds"),
        "cache": str(Path(args.cache)),
        "start": args.start,
        "end": args.end,
        "n_symbols": len(codes),
        "n_parts": len(parts),
        "five_m_sample_codes": len(sample_codes),
        "st_rule": "current name contains ST; historical ST not PIT-available",
        "xdxr_unit": "panhouliutong × 1e4 = raw float shares",
    }

    out = Path(args.out) if args.out else REPLAY / f"v6_data_probe_30m_{datetime.now():%Y%m%d}.json"
    _atomic_write(out, {"summary": summary, "coverage_30m": coverage_all,
                        "coverage_5m_sample": coverage_sample})
    print(json.dumps(summary["gate"], ensure_ascii=False), flush=True)
    for name in ("5m", "30m"):
        info = summary["freqs"][name]
        print(
            f"{name}: valid={info['valid_days']} mean_cov={info['mean_cov']} "
            f"discovery={info['discovery']['start']}..{info['discovery']['end']} "
            f"d={info['discovery']['valid_days']}/{info['discovery']['trading_days']} "
            f"oos={info['oos']['valid_days']}/{info['oos']['trading_days']}",
            flush=True,
        )
    print(
        f"5m_sample: n={len(sample_codes)} valid={five_m_sample['valid_days']} "
        f"mean_cov={five_m_sample['mean_cov']} "
        f"discovery={sample_discovery['valid_days']}/{sample_discovery['trading_days']}",
        flush=True,
    )
    print(f"[out] {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
