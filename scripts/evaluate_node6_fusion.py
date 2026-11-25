# -*- coding: utf-8 -*-
"""F0 融合评分回测/消融（Batch 2，pilot）。

只读 `panel.jsonl` + 模型卡；不训练、不写生产、不新增影子。
输出日级 RankIC / top-N 超额 / 覆盖率 / 消融 / 简化 DSR·PBO。
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.got.node6.fusion import FusionModel  # noqa: E402

GROUPS = ("T", "C", "N", "S", "A")
BLOCK_LEN = 5
DEFAULT_TOP_N = 5


def _as_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _mean(values: Iterable[float]) -> Optional[float]:
    rows = list(values)
    return sum(rows) / len(rows) if rows else None


def _pstdev(values: Iterable[float]) -> Optional[float]:
    rows = list(values)
    return statistics.pstdev(rows) if len(rows) > 1 else None


def _ranks(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda index: (values[index], index))
    result = [0.0] * len(values)
    index = 0
    while index < len(order):
        end = index
        while end + 1 < len(order) and values[order[end + 1]] == values[order[index]]:
            end += 1
        rank = (index + end) / 2.0 + 0.5
        for slot in range(index, end + 1):
            result[order[slot]] = rank
        index = end + 1
    return result


def _spearman(left: list[float], right: list[float]) -> Optional[float]:
    if len(left) < 3 or len(left) != len(right):
        return None
    x = _ranks(left)
    y = _ranks(right)
    mean_x = sum(x) / len(x)
    mean_y = sum(y) / len(y)
    cov = sum((a - mean_x) * (b - mean_y) for a, b in zip(x, y))
    var_x = sum((a - mean_x) ** 2 for a in x)
    var_y = sum((b - mean_y) ** 2 for b in y)
    if var_x <= 0 or var_y <= 0:
        return None
    return cov / math.sqrt(var_x * var_y)


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    index = (len(ordered) - 1) * pct
    lower = math.floor(index)
    upper = math.ceil(index)
    if lower == upper:
        return ordered[lower]
    weight = index - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def _block_bootstrap(
    values: list[float],
    *,
    block_len: int = BLOCK_LEN,
    iterations: int = 2000,
    seed: int = 20261124,
) -> dict[str, Any]:
    cleaned = [float(value) for value in values if value is not None and math.isfinite(value)]
    if not cleaned:
        return {"mean": None, "ci95": [None, None], "n_blocks": 0, "n": 0}
    blocks = [cleaned[index: index + block_len] for index in range(0, len(cleaned), block_len)]
    rng = random.Random(seed)
    means: list[float] = []
    for _ in range(iterations):
        sample: list[float] = []
        while len(sample) < len(cleaned):
            sample.extend(blocks[rng.randrange(len(blocks))])
        means.append(sum(sample[: len(cleaned)]) / len(cleaned))
    return {
        "mean": round(sum(cleaned) / len(cleaned), 6),
        "ci95": [round(_percentile(means, 0.025), 6), round(_percentile(means, 0.975), 6)],
        "n_blocks": len(blocks),
        "n": len(cleaned),
    }


def _top_n(
    scores: Mapping[str, Any],
    rows: Mapping[str, Mapping[str, Any]],
    n: int,
    label_key: str,
) -> Optional[float]:
    ordered = sorted(
        (code for code in scores if scores[code].selectable),
        key=lambda code: (-scores[code].score, code),
    )
    values = [
        value for code in ordered
        if (value := _as_float(rows[code].get(label_key))) is not None
    ][:n]
    return sum(values) / len(values) if values else None


def _variant_metrics(
    by_day: Mapping[str, Mapping[str, Mapping[str, Any]]],
    model: FusionModel,
    *,
    top_n: int,
    iterations: int = 2000,
) -> dict[str, Any]:
    ic_by_day: dict[str, float] = {}
    top_by_day: dict[str, float] = {}
    top3_by_day: dict[str, float] = {}
    top10_by_day: dict[str, float] = {}
    long_short_by_day: dict[str, float] = {}
    turnover_by_day: dict[str, float] = {}
    coverage_values: list[float] = []
    a6_coverage_values: list[float] = []
    previous_top: Optional[set[str]] = None
    n_obs = 0

    for day in sorted(by_day):
        rows = by_day[day]
        scores = model.score_rows(rows)
        usable = [
            code for code in rows
            if scores[code].selectable
            and _as_float(rows[code].get("fwd_excess_h5")) is not None
        ]
        n_obs += len(usable)
        if len(usable) >= 3:
            labels = [float(rows[code]["fwd_excess_h5"]) for code in usable]
            values = [scores[code].score for code in usable]
            ic = _spearman(values, labels)
            if ic is not None:
                ic_by_day[day] = ic
        coverage_values.extend(
            scores[code].coverage for code in usable
        )
        for code in usable:
            a6 = _as_float(rows[code].get("a6_coverage"))
            if a6 is not None:
                a6_coverage_values.append(a6)

        top5 = _top_n(scores, rows, top_n, "fwd_excess_h5")
        if top5 is not None:
            top_by_day[day] = top5
        top3 = _top_n(scores, rows, 3, "fwd_excess_h5")
        if top3 is not None:
            top3_by_day[day] = top3
        top10 = _top_n(scores, rows, 10, "fwd_excess_h5")
        if top10 is not None:
            top10_by_day[day] = top10

        ordered = sorted(
            (code for code in usable),
            key=lambda code: (-scores[code].score, code),
        )
        if len(ordered) >= 10:
            bucket = max(1, len(ordered) // 5)
            high = [float(rows[code]["fwd_excess_h5"]) for code in ordered[:bucket]]
            low = [float(rows[code]["fwd_excess_h5"]) for code in ordered[-bucket:]]
            long_short_by_day[day] = sum(high) / len(high) - sum(low) / len(low)
        current_top = set(ordered[:top_n])
        if previous_top is not None and current_top:
            turnover_by_day[day] = 1.0 - len(current_top & previous_top) / len(current_top)
        previous_top = current_top

    ic_values = list(ic_by_day.values())
    ic_mean = _mean(ic_values)
    ic_std = _pstdev(ic_values)
    top_values = list(top_by_day.values())
    return {
        "n_days_ic": len(ic_values),
        "n_days_top": len(top_values),
        "n_obs": n_obs,
        "mean_rank_ic": round(ic_mean, 6) if ic_mean is not None else None,
        "ic_std": round(ic_std, 6) if ic_std is not None else None,
        "icir": round(ic_mean / ic_std, 4) if ic_mean is not None and ic_std else None,
        "ic_positive_rate": round(
            sum(1 for value in ic_values if value > 0) / len(ic_values), 4
        ) if ic_values else None,
        "rank_ic_ci95": _block_bootstrap(ic_values, iterations=iterations)["ci95"],
        "mean_top3_excess": round(_mean(top3_by_day.values()) or 0.0, 6) if top3_by_day else None,
        "mean_top5_excess": round(_mean(top_values) or 0.0, 6) if top_values else None,
        "top5_ci95": _block_bootstrap(top_values, iterations=iterations)["ci95"],
        "mean_top10_excess": round(_mean(top10_by_day.values()) or 0.0, 6) if top10_by_day else None,
        "win_rate_top5": round(
            sum(1 for value in top_values if value > 0) / len(top_values), 4
        ) if top_values else None,
        "mean_long_short": round(_mean(long_short_by_day.values()) or 0.0, 6) if long_short_by_day else None,
        "mean_turnover": round(_mean(turnover_by_day.values()) or 0.0, 4) if turnover_by_day else None,
        "coverage_mean": round(_mean(coverage_values) or 0.0, 4) if coverage_values else None,
        "a6_coverage_mean": round(_mean(a6_coverage_values) or 0.0, 4) if a6_coverage_values else None,
        "_daily_top5": top_by_day,
        "_daily_ic": ic_by_day,
    }


def _paired_delta(
    full: Mapping[str, float],
    ablated: Mapping[str, float],
    *,
    iterations: int = 2000,
) -> dict[str, Any]:
    days = sorted(set(full) & set(ablated))
    deltas = [full[day] - ablated[day] for day in days]
    stats = _block_bootstrap(deltas, iterations=iterations)
    return {
        "n_days": len(deltas),
        "mean_delta": stats["mean"],
        "ci95": stats["ci95"],
        "positive_rate": round(sum(1 for value in deltas if value > 0) / len(deltas), 4)
        if deltas else None,
    }


def _feature_ic(
    by_day: Mapping[str, Mapping[str, Mapping[str, Any]]],
    features: Iterable[str],
) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for feature in features:
        values: list[float] = []
        for day in sorted(by_day):
            rows = by_day[day]
            x: list[float] = []
            y: list[float] = []
            for row in rows.values():
                value = _as_float(row.get(feature))
                label = _as_float(row.get("fwd_excess_h5"))
                if value is not None and label is not None:
                    x.append(value)
                    y.append(label)
            ic = _spearman(x, y)
            if ic is not None:
                values.append(ic)
        if values:
            result[feature] = {
                "mean_ic": round(sum(values) / len(values), 6),
                "n_days": len(values),
                "positive_rate": round(sum(1 for value in values if value > 0) / len(values), 4),
            }
    return result


def _pbo(
    series: Mapping[str, Mapping[str, float]],
    *,
    max_blocks: int = 8,
) -> Optional[dict[str, Any]]:
    """简化 CSCV：按连续时间块做 IS/OOS，返回选中策略 OOS 排名低于中位的概率。"""
    names = sorted(series)
    days = sorted(set.intersection(*(set(series[name]) for name in names))) if names else []
    if len(days) < 16 or len(names) < 2:
        return None
    n_blocks = min(max_blocks, max(4, (len(days) // 4) * 2))
    if n_blocks % 2:
        n_blocks -= 1
    if n_blocks < 4:
        return None
    blocks = [days[index: index + len(days) // n_blocks] for index in range(0, len(days), len(days) // n_blocks)]
    blocks = [block for block in blocks if block][:n_blocks]
    if len(blocks) < 4:
        return None
    half = len(blocks) // 2
    from itertools import combinations

    below = 0
    total = 0
    for chosen in combinations(range(len(blocks)), half):
        chosen_set = set(chosen)
        is_days = [day for index, block in enumerate(blocks) if index in chosen_set for day in block]
        oos_days = [day for index, block in enumerate(blocks) if index not in chosen_set for day in block]
        if not is_days or not oos_days:
            continue
        is_means = {
            name: sum(series[name][day] for day in is_days) / len(is_days)
            for name in names
        }
        best = max(names, key=lambda name: (is_means[name], name))
        oos_means = {
            name: sum(series[name][day] for day in oos_days) / len(oos_days)
            for name in names
        }
        rank = 1 + sum(1 for name in names if oos_means[name] > oos_means[best])
        total += 1
        if rank > (len(names) + 1) / 2:
            below += 1
    if total == 0:
        return None
    return {
        "pbo": round(below / total, 4),
        "n_splits": total,
        "n_blocks": len(blocks),
        "n_variants": len(names),
    }


def _deflated_sharpe(
    values: list[float],
    *,
    trials: int,
) -> Optional[dict[str, Any]]:
    cleaned = [value for value in values if value is not None and math.isfinite(value)]
    if len(cleaned) < 10:
        return None
    mean = sum(cleaned) / len(cleaned)
    std = statistics.pstdev(cleaned)
    if std <= 0:
        return None
    sharpe = mean / std
    skew = sum((value - mean) ** 3 for value in cleaned) / (len(cleaned) * std ** 3)
    kurt = sum((value - mean) ** 4 for value in cleaned) / (len(cleaned) * std ** 4)
    normal = statistics.NormalDist()
    gamma = 0.5772156649
    expected_max = (
        (1 - gamma) * normal.inv_cdf(1 - 1.0 / max(2, trials))
        + gamma * normal.inv_cdf(1 - 1.0 / (max(2, trials) * math.e))
    )
    denominator = math.sqrt(max(1e-9, 1 - skew * sharpe + (kurt - 1) / 4 * sharpe ** 2))
    dsr = normal.cdf((sharpe - expected_max) * math.sqrt(len(cleaned) - 1) / denominator)
    return {
        "dsr": round(dsr, 4),
        "sharpe": round(sharpe, 4),
        "trials": trials,
        "method": "bailey_lopez_de_prado_approx",
    }


def evaluate(
    panel_path: Path,
    *,
    model: Optional[FusionModel] = None,
    top_n: int = DEFAULT_TOP_N,
    bootstrap: int = 2000,
) -> dict[str, Any]:
    rows_by_day: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    with panel_path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            rows_by_day[str(row["date"])][str(row["code"])] = row
    model = model or FusionModel.default()
    variants = {
        "full": model,
        "no_a6": model.subset(["T", "C", "N", "S"]),
        "no_c": model.subset(["T", "N", "S", "A"]),
        "no_n": model.subset(["T", "C", "S", "A"]),
        "no_s": model.subset(["T", "C", "N", "A"]),
        "no_t": model.subset(["C", "N", "S", "A"]),
    }
    metrics = {
        name: _variant_metrics(rows_by_day, variant, top_n=top_n, iterations=bootstrap)
        for name, variant in variants.items()
    }
    for entry in metrics.values():
        entry.pop("_daily_top5", None)
        entry.pop("_daily_ic", None)

    full = _variant_metrics(rows_by_day, model, top_n=top_n, iterations=bootstrap)
    no_a6 = _variant_metrics(
        rows_by_day, variants["no_a6"], top_n=top_n, iterations=bootstrap
    )
    a6_incremental = {
        "top5": _paired_delta(
            full["_daily_top5"], no_a6["_daily_top5"], iterations=bootstrap
        ),
        "rank_ic": _paired_delta(
            full["_daily_ic"], no_a6["_daily_ic"], iterations=bootstrap
        ),
    }

    series = {
        name: variant["_daily_top5"]
        for name, variant in (
            (name, _variant_metrics(
                rows_by_day, variant, top_n=top_n, iterations=bootstrap
            ))
            for name, variant in variants.items()
        )
    }
    pbo = _pbo(series)
    full_daily = full["_daily_top5"]
    dsr = _deflated_sharpe(list(full_daily.values()), trials=len(variants))
    pilot_pass = (
        full["n_days_top"] >= 20
        and (full["mean_rank_ic"] or 0.0) > 0
        and (full["mean_top5_excess"] or 0.0) > 0
    )
    return {
        "panel": str(panel_path),
        "model": model.to_card(),
        "n_rows": sum(len(rows) for rows in rows_by_day.values()),
        "n_days": len(rows_by_day),
        "top_n": top_n,
        "bootstrap": bootstrap,
        "variants": metrics,
        "feature_ic": _feature_ic(rows_by_day, model.features),
        "a6_incremental": a6_incremental,
        "pbo": pbo,
        "dsr": dsr,
        "pilot_gate": {
            "pass": bool(pilot_pass),
            "rule": "n_days_top>=20 and mean_rank_ic>0 and mean_top5_excess>0",
            "switch_allowed": False,
            "note": "pilot 只回答是否值得继续；不触发生产切换",
        },
        "notes": [
            "F0 零训练；无 v2 基准、无影子、无 v3 阈值回调",
            "a6_strength 不进主模型；仅 a6_strength_diag 诊断",
            "标签 = T+1 open 到 T+h close；A6 缺失日 A 组按中性 0",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="F0 融合评分回测/消融")
    parser.add_argument("--panel", type=str, default=str(ROOT / "data" / "_replay" / "node6_fusion" / "panel.jsonl"))
    parser.add_argument("--model", type=str, default=None, help="模型卡 JSON；缺省 fusion_v0")
    parser.add_argument("--out", type=str, default=str(ROOT / "data" / "_replay" / "node6_fusion" / "f0_audit.json"))
    parser.add_argument("--top-n", type=int, default=DEFAULT_TOP_N)
    parser.add_argument("--bootstrap", type=int, default=2000)
    args = parser.parse_args()
    model = FusionModel.load(args.model) if args.model else FusionModel.default()
    result = evaluate(Path(args.panel), model=model, top_n=args.top_n, bootstrap=args.bootstrap)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    full = result["variants"]["full"]
    print(json.dumps({
        "days": result["n_days"],
        "ic_days": full["n_days_ic"],
        "rank_ic": full["mean_rank_ic"],
        "rank_ic_ci95": full["rank_ic_ci95"],
        "top5_excess": full["mean_top5_excess"],
        "top5_ci95": full["top5_ci95"],
        "a6_incremental_top5": result["a6_incremental"]["top5"],
        "pilot_pass": result["pilot_gate"]["pass"],
        "switch_allowed": result["pilot_gate"]["switch_allowed"],
        "out": str(out),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
