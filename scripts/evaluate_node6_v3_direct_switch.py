# -*- coding: utf-8 -*-
"""Node 6 v3 一次性直接切换判定器（B6）。

只读 stage JSON + 冻结的预注册阈值；不重算、不补数据、不挑 N/臂/日期。
任何缺失 → `invalid`/`insufficient_power`，不得手工补。

用法：
    python scripts/evaluate_node6_v3_direct_switch.py
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PREREG = ROOT / "docs" / "got" / "archive" / "node2_node6" / "GOT_NODE6_V3_DIRECT_SWITCH_PREREGISTRATION_20261123.md"
THRESHOLDS = ROOT / "docs" / "got" / "archive" / "node2_node6" / "GOT_NODE6_V3_DIRECT_SWITCH_THRESHOLDS_20261123.json"
OUT_DIR = ROOT / "data" / "_replay"
STAGES = {
    "veto_aperture": OUT_DIR / "node6_v3_veto_aperture.json",
    "a6_live": OUT_DIR / "node6_v3_a6_live.json",
    "attr": OUT_DIR / "node6_v3_attr.json",
    "portfolio": OUT_DIR / "node6_v3_portfolio.json",
}
AUDIT = Path(__file__).resolve().parent / "audit_node6_v3_design.py"


def _json(path: Path) -> Optional[dict]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else ""


def _load_freeze_n():
    spec = importlib.util.spec_from_file_location("audit_node6_v3_design", AUDIT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module.freeze_n_from_grid


def _check(checks: list[dict], name: str, value: Any, threshold: Any, ok: bool) -> bool:
    checks.append({
        "metric": name,
        "value": value,
        "threshold": threshold,
        "pass": bool(ok),
    })
    return bool(ok)


def _arm_block(stage: dict, arm: str, n: int) -> tuple[dict, dict]:
    row = (stage.get("n_grid") or {}).get(str(n), {})
    return row.get("h5", {}), row.get("h10", {})


def evaluate() -> dict:
    thresholds = _json(THRESHOLDS) or {}
    protocol_hash = _sha256(PREREG)
    thresholds_hash = _sha256(THRESHOLDS)
    result: dict[str, Any] = {
        "stage": "direct_switch",
        "protocol_sha256": protocol_hash,
        "thresholds_sha256": thresholds_hash,
        "decision": "invalid",
        "reasons": [],
        "checks": [],
        "inputs": {name: str(path) for name, path in STAGES.items()},
    }
    if not thresholds:
        result["reasons"].append("thresholds_missing")
        return result
    stages: dict[str, dict] = {}
    for name, path in STAGES.items():
        stage = _json(path)
        if not isinstance(stage, dict):
            result["reasons"].append(f"missing_stage:{name}")
            continue
        stages[name] = stage
        if stage.get("protocol_sha256") != protocol_hash:
            result["reasons"].append(f"protocol_hash_mismatch:{name}")
        if stage.get("thresholds_sha256") != thresholds_hash:
            result["reasons"].append(f"thresholds_hash_mismatch:{name}")
    if result["reasons"]:
        return result

    portfolio = stages["portfolio"]
    veto_pack = str(thresholds.get("veto_pack") or "risk_only")
    arm = str(thresholds.get("primary_arm") or "G")
    result["arm"] = arm
    result["veto_pack"] = veto_pack
    arm_stage = stages["a6_live"] if arm == "G" else (
        stages["attr"] if arm == "R_AI" else portfolio
    )
    result["arm_stage"] = arm_stage.get("stage")
    fallback = str(thresholds.get("fallback_arm") or "")
    if arm_stage.get("status") != "ok" and arm == "G" and fallback:
        result["reasons"].append(f"primary_arm_not_evaluated:{arm}:{arm_stage.get('status')}")
        result["fallback_from"] = arm
        arm = fallback
        result["arm"] = arm
        arm_stage = portfolio if arm == "R" else stages["attr"]
        result["arm_stage"] = arm_stage.get("stage")
    if arm_stage.get("status") != "ok":
        result["reasons"].append(f"primary_arm_status:{arm_stage.get('status')}")
        result["decision"] = "hold"
        return result
    if arm == "G":
        g_stage = _json(OUT_DIR / "node6_v3_portfolio_g.json")
        if isinstance(g_stage, dict):
            if g_stage.get("protocol_sha256") != protocol_hash or \
                    g_stage.get("thresholds_sha256") != thresholds_hash:
                result["reasons"].append("hash_mismatch:portfolio_g")
                return result
            portfolio = g_stage
            result["portfolio_stage"] = "portfolio_g"
            result["inputs"]["portfolio_g"] = str(OUT_DIR / "node6_v3_portfolio_g.json")
        else:
            result["reasons"].append("missing_stage:portfolio_g")
            result["decision"] = "hold"
            return result
    result["portfolio_stage"] = result.get("portfolio_stage", "portfolio")
    if str(portfolio.get("data", {}).get("veto_pack")) != veto_pack:
        result["reasons"].append(f"veto_pack_mismatch:{portfolio.get('data', {}).get('veto_pack')}")
    if portfolio.get("status") != "ok":
        result["reasons"].append(f"portfolio_status:{portfolio.get('status')}")
        result["decision"] = "hold"
        return result
    if arm == "R":
        arm_stage = portfolio
        result["arm_stage"] = "portfolio"
    freeze = _load_freeze_n()(
        arm_stage.get("n_grid") or portfolio.get("n_grid") or {},
        pick_win_rate_min=float(thresholds.get("pick_win_rate_min", 0.55)),
    )
    frozen_n = freeze.get("frozen_n")
    n_frozen = frozen_n is not None
    if not n_frozen:
        result["reasons"].append("no_n_passes")
        frozen_n = int(thresholds.get("main_n", 10))
    result["n_freeze"] = freeze
    result["n"] = frozen_n
    p_h5 = portfolio.get("horizons", {}).get("h5", {})
    p_h10 = portfolio.get("horizons", {}).get("h10", {})
    p_diff = p_h5.get("v3_minus_b0", {})
    p_grid = (portfolio.get("n_grid") or {}).get(str(frozen_n), {})
    p_h5_n = p_grid.get("h5", {})
    p_h10_n = p_grid.get("h10", {})
    h5_arm, h10_arm = _arm_block(arm_stage, arm, frozen_n)

    pick_win_min = float(thresholds.get("pick_win_rate_min", 0.55))
    day_win_min = float(thresholds.get("day_win_rate_min", 0.55))
    blocks_min = int(thresholds.get("stability_blocks_positive_min", 2))
    worst_block_min = float(thresholds.get("worst_block_min", -0.01))
    coverage_floor = float(thresholds.get("coverage_floor", 0.6))
    min_days = int(thresholds.get("min_days", 10))
    min_eff = float(thresholds.get("min_effective_days", 6))
    checks = result["checks"]

    _check(checks, "n_days_h5", h5_arm.get("n_days"), f">={min_days}",
           int(h5_arm.get("n_days") or 0) >= min_days)
    _check(checks, "effective_days_h5", h5_arm.get("effective_days"), f">={min_eff}",
           float(h5_arm.get("effective_days") or 0.0) >= min_eff)
    _check(checks, "pick_win_rate_h5", h5_arm.get("pick_win_rate"), f">={pick_win_min}",
           float(h5_arm.get("pick_win_rate") or 0.0) >= pick_win_min)
    _check(checks, "day_win_rate_h5", h5_arm.get("day_win_rate"), f">={day_win_min}",
           float(h5_arm.get("day_win_rate") or 0.0) >= day_win_min)
    ci_low = float((h5_arm.get("ci95") or [0.0, 0.0])[0])
    _check(checks, "h5_ci_lower", ci_low, ">0", ci_low > 0.0)
    _check(checks, "h10_mean", h10_arm.get("mean"), ">=0",
           float(h10_arm.get("mean") or 0.0) >= 0.0)
    blocks = h5_arm.get("blocks") or []
    positive_blocks = sum(1 for row in blocks if float(row.get("mean") or 0.0) > 0.0)
    worst_block = min([float(row.get("mean") or 0.0) for row in blocks], default=-9.9)
    _check(checks, "stability_positive_blocks", positive_blocks, f">={blocks_min}",
           positive_blocks >= blocks_min)
    _check(checks, "stability_worst_block", worst_block, f">={worst_block_min}",
           worst_block >= worst_block_min)
    _check(checks, "portfolio_h5_mean", p_diff.get("mean"), ">0",
           float(p_diff.get("mean") or 0.0) > 0.0)
    p_ci_low = float((p_diff.get("ci95") or [0.0, 0.0])[0])
    _check(checks, "portfolio_h5_ci_lower", p_ci_low, ">0", p_ci_low > 0.0)
    _check(checks, "portfolio_n_ci_lower", (p_h5_n.get("ci95") or [0.0, 0.0])[0], ">0",
           float((p_h5_n.get("ci95") or [0.0, 0.0])[0]) > 0.0)
    dd_gap = float(p_h5.get("max_dd_gap") or 0.0)
    _check(checks, "portfolio_max_dd_gap", dd_gap, "<=0.02", dd_gap <= 0.02)
    net_point = float((((p_h5.get("cost") or {}).get("0.001") or {}).get("net_point")) or 0.0)
    _check(checks, "cost_0.1pct_point", net_point, ">0", net_point > 0.0)
    tie_rate = float(portfolio.get("tie_rate") or 0.0)
    _check(checks, "tie_rate", tie_rate, f"<{thresholds.get('tie_rate_max', 0.5)}",
           tie_rate < float(thresholds.get("tie_rate_max", 0.5)))
    coverage = float(arm_stage.get("coverage") or 0.0)
    if arm in ("G", "R_AI"):
        _check(checks, "arm_coverage", coverage, f">={coverage_floor}",
               coverage >= coverage_floor)
    _check(checks, "h10_portfolio_mean", p_h10_n.get("mean"), ">=0",
           float(p_h10_n.get("mean") or 0.0) >= 0.0)

    failed = [row["metric"] for row in checks if not row["pass"]]
    result["metrics"] = {
        "h5": h5_arm,
        "h10": h10_arm,
        "portfolio_h5": p_diff,
        "portfolio_n_h5": p_h5_n,
        "portfolio_n_h10": p_h10_n,
    }
    if failed:
        result["decision"] = "hold"
        result["reasons"].extend(f"check_failed:{name}" for name in failed)
    elif not n_frozen:
        result["decision"] = "hold"
    else:
        result["decision"] = "switch"
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(OUT_DIR / "node6_v3_direct_switch.json"))
    args = parser.parse_args()
    decision = evaluate()
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(decision, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"decision={decision['decision']} arm={decision.get('arm')} n={decision.get('n')}")
    for reason in decision.get("reasons") or []:
        print(f"  reason: {reason}")
    for row in decision.get("checks") or []:
        print(f"  {row['metric']}: {row['value']} ({row['threshold']}) -> {row['pass']}")
    print(f"written {out}")
    return 0 if decision["decision"] in ("switch", "hold") else 2


if __name__ == "__main__":
    raise SystemExit(main())
