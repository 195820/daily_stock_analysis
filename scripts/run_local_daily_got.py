#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""本地每日 GOT 串联运行器（PIT → 供数 → 聚合，默认仅 Phase 1）。

顺序：
1. `archive_pit_tdx_snapshot.py --refresh` 归档当日 TDX PIT 成分（可 `--allow-stale`）；
2. `src.got.node3.margin_cache` 刷新近 3 个交易日两融缓存（失败只告警）；
3. 当日链路默认直接进供数（vol_surge 用 `observed_30m_t1` 回落，省掉 30m 全市场
   拉取）；只有显式 `--with-30m-1330` 才先跑
   `update_intraday_30m_store.py --mode intraday-1330` 增量落 30m
   （`--skip-30m-fetch` 强制不跑；失败只告警，供数侧 vol_surge 回落 t1/缺失）；
4. `collect_intraday_1330_snapshot.py --build-supply`（当日链路）或
   `build_defensive_supply.py`（`--panel-supply` 回放）构建 Node 2 v5-defensive 供数快照；
5. `GOTOrchestrator.run(..., phase1_only=True)` 默认只跑 Phase 1，不触发 Phase 2/P6；
   传 `--include-phase2` 时执行完整 Phase 1 + Phase 2（决策/计划装配/归档）。

纪律：脚本自身不发 HTTP 请求，网络仅由 `--refresh`（TDX 源）、
`margin_cache` 刷新（SSE 两融源）与 30m 增量拉取产生。
不传 `--include-phase2` 时 Phase 1 之外零决策。
归档与供数均使用 `--date` 指定日，跨日上下文默认续跑（`--reset-context` 才归档旧基线）。

用法：
    python scripts/run_local_daily_got.py --date 2026-12-09
    python scripts/run_local_daily_got.py --date 2026-12-09 --include-phase2
    python scripts/run_local_daily_got.py --date 2026-12-09 --reuse-local-pit
    python scripts/run_local_daily_got.py --date 2026-12-09 --with-30m-1330
    python scripts/run_local_daily_got.py --date 2026-12-09 --skip-30m-fetch
    python scripts/run_local_daily_got.py --date 2026-12-09 --reset-context
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PIT_ROOT = Path("data") / "pit" / "tdx"
PIT_CONSTITUENTS_NAME = "tdx_board_constituents.json"
REPLAY_CONSTITUENTS = Path("data") / "_replay" / "tdx_board_constituents.json"
CONTEXT_DIR = Path("data") / "aggregator_contexts"
RESET_DIR_PREFIX = "_reset_"
EMA_BASELINE_NAME = "ema_baseline.json"
PREVIOUS_CONTEXT_GLOB = "previous_context_*.json"
ARCHIVE_SCRIPT = Path("scripts") / "archive_pit_tdx_snapshot.py"
SUPPLY_SCRIPT = Path("scripts") / "build_defensive_supply.py"
INTRADAY_SCRIPT = Path("scripts") / "collect_intraday_1330_snapshot.py"
INTRADAY_30M_SCRIPT = Path("scripts") / "update_intraday_30m_store.py"
DUAL_SHADOW_SCRIPT = Path("scripts") / "run_node4_v3_dual_shadow.py"
INTRADAY_DIR = Path("data") / "intraday_1330"
DAILY_ARCHIVE_ROOT = Path("data") / "got_daily"
V5_ARTIFACT_NAMES = (
    "node6_v5_defensive.json",
)


def _parse_date(text: str) -> str:
    """校验并归一化 `YYYY-MM-DD`（argparse type 回调）。"""
    try:
        return date.fromisoformat(str(text)[:10]).isoformat()
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"非法日期 {text!r}；期望 YYYY-MM-DD"
        ) from exc


def _build_commands(
    as_of: str,
    *,
    repo_root: Path = ROOT,
    skip_pit: bool = False,
    skip_margin: bool = False,
    skip_supply: bool = False,
    skip_30m: bool = False,
    with_30m_1330: bool = False,
    reuse_local_pit: bool = False,
    fresh_supply: bool = True,
) -> list[list[str]]:
    """纯函数：按步骤生成子进程命令（顺序 pit → margin → 30m → supply）。

    `fresh_supply=True`（当日 13:30 链路）默认直接走
    `collect_intraday_1330_snapshot.py --build-supply`（vol_surge 用 `observed_30m_t1`
    回落，省掉 30m 全市场拉取的 ~240s）；只有显式 `with_30m_1330=True` 才先跑
    `update_intraday_30m_store.py --mode intraday-1330` 增量落 30m 数据，
    `skip_30m=True` 即使 opt-in 也强制不跑。
    `fresh_supply=False` 走 `build_defensive_supply.py` 的 v7_panel 回放供数（永不跑 30m）。
    """
    commands: list[list[str]] = []
    if not skip_pit:
        pit_cmd = [sys.executable, str(ARCHIVE_SCRIPT), "--date", as_of]
        pit_cmd.append("--allow-stale" if reuse_local_pit else "--refresh")
        commands.append(pit_cmd)
    if not skip_margin:
        commands.append([
            sys.executable,
            "-m",
            "src.got.node3.margin_cache",
            "--date",
            as_of,
            "--days-back",
            "3",
        ])
    if not skip_supply:
        if fresh_supply:
            if with_30m_1330 and not skip_30m:
                commands.append([
                    sys.executable,
                    str(INTRADAY_30M_SCRIPT),
                    "--mode",
                    "intraday-1330",
                    "--date",
                    as_of,
                ])
            snapshot = repo_root / INTRADAY_DIR / f"{as_of}.parquet"
            supply_cmd = [sys.executable, str(INTRADAY_SCRIPT), "--date", as_of]
            if snapshot.is_file():
                supply_cmd.append("--skip-fetch")
            supply_cmd.extend(["--build-supply", "--require-fresh"])
            commands.append(supply_cmd)
        else:
            constituents, _source = _select_supply_constituents(repo_root, as_of)
            commands.append([
                sys.executable,
                str(SUPPLY_SCRIPT),
                "--date",
                as_of,
                "--constituents",
                str(constituents),
            ])
    return commands


def _select_supply_constituents(repo_root: Path, as_of: str) -> tuple[Path, str]:
    """优先当日 PIT 成分表，缺失时回退可变 replay 表。

    Returns:
        (成分表路径, 来源标签 "pit" / "replay")
    """
    pit_path = repo_root / PIT_ROOT / as_of / PIT_CONSTITUENTS_NAME
    if pit_path.is_file():
        return pit_path, "pit"
    return repo_root / REPLAY_CONSTITUENTS, "replay"


def _validate_supply_snapshot(repo_root: Path, as_of: str) -> tuple[bool, str]:
    """检查供数快照是否为可用当日样本（stocks>0 且存在 active/dormant）。"""
    path = repo_root / "data" / "defensive_supply" / f"{as_of}.json"
    if not path.is_file():
        return False, f"供数快照不存在: {path}"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return False, f"供数快照读取失败: {exc}"
    meta = payload.get("meta") if isinstance(payload, dict) else None
    if not isinstance(meta, Mapping):
        return False, f"供数快照缺 meta: {path}"
    n_stocks = int(meta.get("n_stocks") or 0)
    tiers = meta.get("tier_counts") if isinstance(meta.get("tier_counts"), Mapping) else {}
    usable = int(tiers.get("active_core") or 0) + int(tiers.get("dormant") or 0)
    if n_stocks <= 0:
        return False, f"供数快照 stocks=0（{path}）：当日 13:30 面板未生成或日期不匹配"
    if usable <= 0:
        return False, f"供数快照无非空壳板块（active+dormant=0）：{tiers}"
    return True, f"stocks={n_stocks}, active+dormant={usable}"


def _archive_contexts(
    repo_root: Path = ROOT,
    *,
    now: Optional[datetime] = None,
) -> Optional[Path]:
    """把跨日上下文与 EMA 基线移入 `_reset_<UTC 时间戳>/`（只移不删）。

    Returns:
        归档目录；无可归档文件时返回 None。
    """
    context_dir = repo_root / CONTEXT_DIR
    if not context_dir.is_dir():
        return None
    targets = sorted(context_dir.glob(PREVIOUS_CONTEXT_GLOB))
    baseline = context_dir / EMA_BASELINE_NAME
    if baseline.is_file():
        targets.append(baseline)
    if not targets:
        return None

    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    archive_dir = context_dir / f"{RESET_DIR_PREFIX}{stamp}"
    suffix = 1
    while archive_dir.exists():
        archive_dir = context_dir / f"{RESET_DIR_PREFIX}{stamp}_{suffix}"
        suffix += 1
    archive_dir.mkdir(parents=True)
    for path in targets:
        shutil.move(str(path), str(archive_dir / path.name))
    return archive_dir


@contextlib.contextmanager
def _working_directory(path: Path) -> Iterator[None]:
    """临时切换 cwd（GOT 归档/供数均使用相对仓库根路径）。"""
    previous = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


@contextlib.contextmanager
def _phase1_environment(as_of: str) -> Iterator[None]:
    """把供数/分级日期钉到目标日，避免回补历史日时误读今天快照。"""
    keys = ("GOT_DEFENSIVE_SUPPLY_DATE", "GOT_NODE2_TIER_DATE")
    previous = {key: os.environ.get(key) for key in keys}
    for key in keys:
        os.environ[key] = as_of
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _run_step(label: str, command: Sequence[str], *, repo_root: Path, fatal: bool) -> bool:
    """执行一个子进程步骤；fatal=False 时失败仅告警。"""
    print(f"\n▶ {label}: {' '.join(command)}", flush=True)
    completed = subprocess.run(
        list(command),
        cwd=str(repo_root),
        capture_output=True,
        text=True,
    )
    if completed.stdout.strip():
        print(completed.stdout.rstrip())
    if completed.returncode == 0:
        return True
    stderr = (completed.stderr or "").strip()
    print(f"✗ {label} 失败（exit {completed.returncode}）", file=sys.stderr)
    if stderr:
        print(stderr, file=sys.stderr)
    if fatal:
        raise SystemExit(completed.returncode)
    print(f"⚠️ {label} 失败，继续后续步骤", file=sys.stderr)
    return False


def _run_phase1(
    as_of: str,
    repo_root: Path = ROOT,
    *,
    phase1_only: bool = True,
) -> Any:
    """跑 GOT；`phase1_only=True` 由编排器跳过 Phase 2/P6（默认仅 Phase 1）。"""
    from src.got.orchestrator import GOTOrchestrator

    check_date = date.fromisoformat(as_of)
    with _working_directory(repo_root), _phase1_environment(as_of):
        orchestrator = GOTOrchestrator(use_mock=False)
        return asyncio.run(
            orchestrator.run(check_date=check_date, phase1_only=phase1_only)
        )


def _run_v3_dual_shadow(as_of: str, repo_root: Path = ROOT) -> bool:
    """主 GOT 完成后按 GOT_NODE4_V3_DUAL_SHADOW 触发 v3 双跑（失败不阻断）。"""
    script = repo_root / DUAL_SHADOW_SCRIPT
    if not script.is_file():
        return False
    try:
        completed = subprocess.run(
            [sys.executable, str(script), "--date", as_of],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
        )
    except Exception as exc:  # noqa: BLE001 — 影子旁路失败不阻断主链
        print(f"⚠️ Node 4 v3 双跑启动失败（已忽略）：{exc}", file=sys.stderr)
        return False
    if completed.stdout.strip():
        print(completed.stdout.rstrip())
    if completed.returncode != 0:
        print(
            f"⚠️ Node 4 v3 双跑失败（exit {completed.returncode}，不阻断主链）",
            file=sys.stderr,
        )
        if completed.stderr.strip():
            print(completed.stderr.strip()[-2000:], file=sys.stderr)
        return False
    return True


def _intel_payload(intel: Any) -> dict:
    """SectorIntel → 摘要渲染 payload（防御式 getattr）。"""
    return {
        "sector_name": str(getattr(intel, "sector_name", "") or ""),
        "sector_code": str(getattr(intel, "sector_code", "") or ""),
        "classification": str(getattr(intel, "classification", "") or ""),
        "composite_score": getattr(intel, "composite_score", 0.0),
        "confidence": getattr(intel, "confidence", 0.0),
        "reasoning": str(getattr(intel, "reasoning", "") or ""),
        "policy_version": str(getattr(intel, "policy_version", "") or ""),
    }


def _build_summary_payload(unified: Any, as_of: str) -> dict:
    """从 UnifiedContext 重建 v5-defensive 渲染 payload（空字段不报错）。"""
    raw_meta = getattr(unified, "node6_v5_meta", None)
    meta: dict = dict(raw_meta) if isinstance(raw_meta, Mapping) else {}
    raw_alerts = meta.get("watch_alerts")
    if isinstance(raw_alerts, (list, tuple)):
        watch_alerts = [
            dict(alert) for alert in raw_alerts if isinstance(alert, Mapping)
        ]
        # aggregator 把 list 塞进 meta 同名字段；渲染器期望 counts 口径的整数。
        meta["watch_alerts"] = len(watch_alerts)
    else:
        watch_alerts = []

    intels: list[dict] = []
    for attr in ("confirmed_sectors", "holdings_intel"):
        for intel in getattr(unified, attr, None) or []:
            intels.append(_intel_payload(intel))
    actionable = [
        intel for intel in intels if intel.get("classification") == "actionable"
    ]
    meta.setdefault("as_of", as_of)
    return {
        "as_of": as_of,
        "meta": meta,
        "watch_alerts": watch_alerts,
        "actionable": actionable,
        "intels": intels,
    }


def _find_v5_artifact(day_dir: Path) -> Optional[Path]:
    """定位当日 v5 产物（优先已知文件名，其次通配）。"""
    for name in V5_ARTIFACT_NAMES:
        candidate = day_dir / name
        if candidate.is_file():
            return candidate
    matches = sorted(day_dir.glob("*v5*.json"))
    return matches[0] if matches else None


def _render_summary(unified: Any, as_of: str, repo_root: Path = ROOT) -> list[str]:
    """终端摘要：regime / 仓位 / v5 counts / 预警 / 核验 / 归档路径。"""
    regime_obj = getattr(unified, "market_regime", None)
    if isinstance(regime_obj, Mapping):
        regime = str(regime_obj.get("regime") or "-")
    else:
        regime = str(getattr(regime_obj, "regime", "") or "-")
    limit = getattr(unified, "final_position_limit", None)
    limit_text = f"{float(limit):.0%}" if isinstance(limit, (int, float)) else "-"

    lines = [
        f"🗓 GOT Phase 1 完成 — {as_of}",
        f"- regime：{regime} | final_position_limit：{limit_text}",
    ]
    payload = _build_summary_payload(unified, as_of)
    meta = payload["meta"]
    if meta:
        try:
            from src.got.node6.v5_defensive import render_defensive_summary

            lines.extend(render_defensive_summary(payload))
        except Exception as exc:  # noqa: BLE001 — CLI 摘要失败不得吞掉已完成结果
            counts = meta.get("counts") or {}
            actionable_count = counts.get("actionable", len(payload["actionable"]))
            lines.append(
                "- v5 counts："
                f"actionable {actionable_count} | "
                f"caution {counts.get('caution', '-')} | "
                f"watch {counts.get('watch', '-')} | "
                f"exclude {counts.get('exclude', '-')}"
            )
            lines.append(f"- v5 摘要渲染失败：{exc}")
    else:
        lines.append("- Node 6 v5：无 node6_v5_meta（v5 未生效或未产出）")

    verify = meta.get("verify") if isinstance(meta, Mapping) else None
    if isinstance(verify, Mapping) and verify:
        if not any("语义核验" in line or "verify" in line.lower() for line in lines):
            lines.append(f"- 语义核验：{verify.get('status') or '-'}")
        llm_status = verify.get("llm_status")
        if llm_status and not any("llm_status" in line for line in lines):
            lines.append(f"- LLM 状态：{llm_status}")

    day_dir = repo_root / DAILY_ARCHIVE_ROOT / as_of.replace("-", "")
    if day_dir.is_dir():
        lines.append(f"- 归档目录：{day_dir}")
        artifact = _find_v5_artifact(day_dir)
        if artifact is not None:
            lines.append(f"- v5 产物：{artifact}")
    return lines


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="本地每日 GOT 串联运行器（PIT → 供数 → 聚合，默认仅 Phase 1）",
    )
    parser.add_argument(
        "--date",
        type=_parse_date,
        default=date.today().isoformat(),
        help="运行日期 YYYY-MM-DD（默认今天）",
    )
    parser.add_argument("--skip-pit", action="store_true", help="跳过 TDX PIT 归档")
    parser.add_argument("--skip-margin", action="store_true", help="跳过两融缓存刷新")
    parser.add_argument("--skip-supply", action="store_true", help="跳过防御供数构建")
    parser.add_argument(
        "--with-30m-1330",
        action="store_true",
        help="当日 13:30 链路显式先跑 30m 增量（默认不跑，走 t1 回落；约 +240s）",
    )
    parser.add_argument(
        "--skip-30m-fetch",
        action="store_true",
        help="强制不跑 30m 增量（即使传了 --with-30m-1330）",
    )
    parser.add_argument(
        "--panel-supply",
        action="store_true",
        help="回放/历史日：用 v7_panel 构建供数（非当日 13:30 链路）",
    )
    parser.add_argument(
        "--reuse-local-pit",
        action="store_true",
        help="PIT 归档复用本地缓存（不联网 refresh）",
    )
    parser.add_argument(
        "--reset-context",
        action="store_true",
        help="运行前把跨日上下文与 EMA 基线移入 _reset_<UTC>/（只移不删）",
    )
    parser.add_argument(
        "--include-phase2",
        action="store_true",
        help="Phase 1 完成后继续执行 Phase 2（决策/计划装配/归档）",
    )
    parser.add_argument(
        "--no-phase2",
        action="store_true",
        help="兼容保留的无效开关；默认即只跑 Phase 1",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    as_of: str = args.date
    repo_root = ROOT
    fresh_supply = not args.panel_supply and as_of == date.today().isoformat()

    print(f"=== 本地 GOT 串联 — {as_of} ===")
    with_30m = bool(args.with_30m_1330 and not args.skip_30m_fetch)
    if args.with_30m_1330 and args.skip_30m_fetch:
        print("⚠️ --skip-30m-fetch 覆盖 --with-30m-1330：不跑 30m 增量", file=sys.stderr)
    step = 0
    total = 4 + (1 if fresh_supply and with_30m else 0)

    def _label(title: str) -> str:
        nonlocal step
        step += 1
        return f"{step}/{total} {title}"

    if not args.skip_pit:
        (pit_cmd,) = _build_commands(
            as_of,
            repo_root=repo_root,
            skip_margin=True,
            skip_supply=True,
            reuse_local_pit=args.reuse_local_pit,
        )
        _run_step(_label("PIT 归档"), pit_cmd, repo_root=repo_root, fatal=True)
    if not args.skip_margin:
        (margin_cmd,) = _build_commands(
            as_of,
            repo_root=repo_root,
            skip_pit=True,
            skip_supply=True,
        )
        _run_step(_label("两融缓存"), margin_cmd, repo_root=repo_root, fatal=False)
    if not args.skip_supply:
        if fresh_supply:
            pit_file = repo_root / PIT_ROOT / as_of / PIT_CONSTITUENTS_NAME
            if not pit_file.is_file():
                print(
                    f"⚠️ 未找到 PIT 成分表 {pit_file}；13:30 供数将失败（禁止回退可变静态表）",
                    file=sys.stderr,
                )
        else:
            # 回放链路：PIT 归档完成后重新选择成分表，避免把“执行前尚不存在”的当日 PIT 误判为缺失。
            _, source = _select_supply_constituents(repo_root, as_of)
            if source == "replay":
                print(
                    f"⚠️ 未找到 PIT 成分表 {PIT_ROOT / as_of / PIT_CONSTITUENTS_NAME}，"
                    f"回退 {REPLAY_CONSTITUENTS}（可变缓存，非 PIT）",
                    file=sys.stderr,
                )
        commands = _build_commands(
            as_of,
            repo_root=repo_root,
            skip_pit=True,
            skip_margin=True,
            skip_30m=args.skip_30m_fetch,
            with_30m_1330=args.with_30m_1330,
            fresh_supply=fresh_supply,
        )
        if fresh_supply:
            *update_cmds, supply_cmd = commands
            for command in update_cmds:
                # 30m 增量非致命：失败时 collector 仍可走 t1 口径（allow_t1_fallback）。
                _run_step(_label("30m 增量落盘"), command, repo_root=repo_root, fatal=False)
            _run_step(_label("13:30 供数"), supply_cmd, repo_root=repo_root, fatal=True)
        else:
            (supply_cmd,) = commands
            _run_step(_label("防御供数（panel）"), supply_cmd, repo_root=repo_root, fatal=True)

    ok, detail = _validate_supply_snapshot(repo_root, as_of)
    if not ok:
        print(f"✗ 供数快照不可用：{detail}", file=sys.stderr)
        return 2
    print(f"✓ 供数快照可用：{detail}")

    if args.reset_context:
        archived = _archive_contexts(repo_root)
        if archived is None:
            print("\n↺ 跨日上下文重置：无历史上下文可归档")
        else:
            print(f"\n↺ 跨日上下文已归档（未删除）：{archived}")

    if args.include_phase2:
        print(
            f"\n▶ {_label('GOT Phase 1 + Phase 2（含决策与归档）')}", flush=True
        )
    else:
        print(f"\n▶ {_label('GOT Phase 1（不跑 Phase 2）')}", flush=True)
    try:
        unified = _run_phase1(
            as_of, repo_root, phase1_only=not args.include_phase2
        )
    except Exception as exc:  # noqa: BLE001 — CLI 边界，打印可读错误
        print(f"✗ GOT 运行失败：{exc}", file=sys.stderr)
        return 1

    print("")
    for line in _render_summary(unified, as_of, repo_root):
        print(line)
    if args.include_phase2:
        day_dir = repo_root / DAILY_ARCHIVE_ROOT / as_of.replace("-", "")
        print(f"- Phase 2 产物：{day_dir / 'portfolio_decision.json'}（摘要渲染仍为 Phase 1）")
    _run_v3_dual_shadow(as_of, repo_root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
