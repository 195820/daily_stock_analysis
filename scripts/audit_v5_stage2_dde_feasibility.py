#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT v5 Stage 2：个股 DDE 数据源可行性探针（离线证据 + 活体单次探测）。

预注册：`docs/got/plans/GOT_V5_ENGINE_PREREGISTRATION_20261202.md` §4
上游设计：`got_v5.md` §4/§6。

口径（冻结）：
  1. 离线：`stock_dde` 全库行数 + 日期范围；源码盘点五个文件的批量/逐只资金流入口。
  2. 活体：每项仅调用 1 次、无重试、逐项 try/except；worker 线程 + 队列超时，
     单次超时不会阻塞进程；全局硬预算 90s。
  3. 判定（§4 冻结）：任一当日全市场批量接口 ≤300s 且覆盖 ≥3000 只 → FEASIBLE；
     否则单只接口外推 5000 只 ≤3600s 且无封禁 → CONDITIONAL；
     否则 INFEASIBLE（全无活体成功时注明 "no reachable source"）。
     不实跑 300 只：外推判定，偏离在输出 `deviations[]` 与报告登记。

纪律：零 LLM（不读不用任何 `.env` LLM key）；允许一次性网络探测；只写
`data/_replay/**`；不触碰 `data/got_daily/` 与 `src/` 生产代码。

用法：
    python scripts/audit_v5_stage2_dde_feasibility.py [--json PATH]
"""

from __future__ import annotations

import argparse
import inspect
import json
import platform
import queue
import sqlite3
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PREREG_REL = "docs/got/plans/GOT_V5_ENGINE_PREREGISTRATION_20261202.md"
DEFAULT_JSON = ROOT / "data" / "_replay" / "v5_stage2_dde_feasibility.json"
DB_PATH = ROOT / "data" / "stock_analysis.db"

GLOBAL_BUDGET_S = 90.0
FEASIBLE_BULK_MAX_S = 300.0
FEASIBLE_BULK_MIN_ROWS = 3000
CONDITIONAL_5000_MAX_S = 3600.0
EXTRAPOLATION_N = 5000

# 单次超时（秒）；总和 = 全局预算，避免任何一项拖死进程。
PROBE_TIMEOUTS = {
    "akshare_bulk_rank": 15.0,
    "akshare_bulk_individual": 25.0,
    "akshare_per_stock": 15.0,
    "ths_wencai_dde": 35.0,
}

FIELD_FLAGS = (
    ("dde_field_present", "dde大单净量"),
    ("big_order_field_present", "大单"),
    ("main_net_field_present", "主力净流入"),
    ("stock_code_field_present", "代码"),
)


# ----------------------------------------------------------------------
# 基础工具
# ----------------------------------------------------------------------
def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _truncate(text: Any, limit: int = 400) -> str:
    s = str(text)
    return s if len(s) <= limit else s[:limit] + "…(truncated)"


def _round(value: Optional[float], ndigits: int = 2) -> Optional[float]:
    return None if value is None else round(float(value), ndigits)


def _find_line(path: Path, needle: str) -> Optional[int]:
    """返回文件中首次包含 needle 的行号（1 基）；缺失返回 None。"""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for idx, line in enumerate(lines, 1):
        if needle in line:
            return idx
    return None


def _evidence(path: str, needle: str, fallback: str = "") -> str:
    line = _find_line(ROOT / path, needle)
    if line is not None:
        return f"{path}:{line}"
    return fallback or f"{path}:0"


def _lib_evidence(func: Callable[..., Any]) -> str:
    try:
        src = inspect.getsourcefile(func)
        start = inspect.getsourcelines(func)[1]
        return f"{src}:{start}"
    except Exception:  # pragma: no cover - 仅探测输出
        return f"akshare:{getattr(func, '__name__', 'unknown')}"


# ----------------------------------------------------------------------
# 离线证据
# ----------------------------------------------------------------------
def query_stock_dde(db_path: Path) -> dict[str, Any]:
    """只读查询 stock_dde 全库行数与日期范围。"""
    rec: dict[str, Any] = {
        "table": "stock_dde",
        "db_path": str(db_path.relative_to(ROOT)) if db_path.is_relative_to(ROOT) else str(db_path),
        "rows": None,
        "date_min": None,
        "date_max": None,
        "error": None,
    }
    if not db_path.exists():
        rec["error"] = f"FileNotFoundError: {db_path} 不存在"
        return rec
    try:
        uri = f"file:{db_path.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=10)
        try:
            row = conn.execute(
                "SELECT COUNT(*), MIN(date), MAX(date) FROM stock_dde"
            ).fetchone()
        finally:
            conn.close()
        if row:
            rec["rows"] = int(row[0])
            rec["date_min"] = None if row[1] is None else str(row[1])
            rec["date_max"] = None if row[2] is None else str(row[2])
    except Exception as exc:  # noqa: BLE001 - 离线证据不可中断主流程
        rec["error"] = _truncate(f"{type(exc).__name__}: {exc}")
    return rec


def _inventory_entry(
    file: str,
    needle: str,
    *,
    kind: str,
    bulk_capable: bool,
    note: str,
) -> dict[str, Any]:
    path = ROOT / file
    line = _find_line(path, needle)
    ok = line is not None
    return {
        "file": file,
        "evidence_line": f"{file}:{line if line is not None else 0}",
        "kind": kind,
        "bulk_capable": bulk_capable,
        "status": "ok" if ok else "failed",
        "note": note,
    }


def build_source_inventory() -> list[dict[str, Any]]:
    """五个文件的资金流/DDE 入口盘点（批量 vs 逐只）。"""
    entries = [
        _inventory_entry(
            "src/services/ths_screener.py",
            'BASE_URL = "https://search.10jqka.com.cn',
            kind="per_query_wencai_playwright",
            bulk_capable=False,
            note="问财 Playwright 单次自然语言查询（非全市场批量 API，无分页翻页）",
        ),
        _inventory_entry(
            "src/services/ths_screener.py",
            "def get_dde_screener",
            kind="per_query_wencai_dde",
            bulk_capable=False,
            note="DDE 策略查询固定条件，返回当次命中集合",
        ),
        _inventory_entry(
            "src/services/stock_screener.py",
            "def _fetch_stock_flow_3d",
            kind="per_stock_fanout",
            bulk_capable=False,
            note="ThreadPoolExecutor 逐只调用 get_individual_fund_flow，O(N) 次请求",
        ),
        _inventory_entry(
            "src/services/stock_screener.py",
            "dde_condition = ",
            kind="per_board_wencai_query",
            bulk_capable=False,
            note="按板块问财查询成分股 DDE，粒度=板块而非全市场",
        ),
        _inventory_entry(
            "data_provider/akshare_fetcher.py",
            "def get_individual_fund_flow",
            kind="per_stock",
            bulk_capable=False,
            note="ak.stock_individual_fund_flow(stock, market) 单只日线资金流",
        ),
        _inventory_entry(
            "data_provider/akshare_fetcher.py",
            "def get_sector_fund_flow_concept",
            kind="sector_bulk",
            bulk_capable=True,
            note="板块级（概念）资金流快照，非个股级",
        ),
        _inventory_entry(
            "data_provider/efinance_fetcher.py",
            "fund_flow",
            kind="none",
            bulk_capable=False,
            note="efinance fetcher 无任何资金流方法（grep fund_flow 零命中）；仅 K 线/实时/板块",
        ),
        _inventory_entry(
            "src/storage.py",
            "__tablename__ = 'stock_dde'",
            kind="storage_orphan",
            bulk_capable=False,
            note="ORM 表 StockDdeRecord 仅定义、全仓零写入方（grep StockDDE 无命中）",
        ),
    ]
    return entries


# ----------------------------------------------------------------------
# 活体探测
# ----------------------------------------------------------------------
def _df_summary(df: Any) -> tuple[bool, dict[str, Any]]:
    """DataFrame 摘要：只记行数/列数/字段存在性布尔，不落原始列名。"""
    if df is None:
        return False, {"rows": 0, "n_columns": 0, "error": "None returned"}
    rows = int(getattr(df, "shape", (0, 0))[0])
    cols = [str(c) for c in getattr(df, "columns", [])]
    payload: dict[str, Any] = {
        "rows": rows,
        "n_columns": len(cols),
        "error": None if rows else "empty DataFrame",
    }
    for flag, token in FIELD_FLAGS:
        payload[flag] = any(token in c for c in cols)
    if not rows:
        return False, payload
    return True, payload


def probe_akshare_bulk_rank() -> tuple[bool, dict[str, Any]]:
    """东财个股资金流排名（批量）；失败也保留实现位置作为 evidence。"""
    import akshare as ak

    evidence = _lib_evidence(ak.stock_individual_fund_flow_rank)
    try:
        df = ak.stock_individual_fund_flow_rank(indicator="今日")
    except Exception as exc:  # noqa: BLE001 - 探针失败即记录
        return False, {
            "rows": 0,
            "n_columns": 0,
            "error": _truncate(f"{type(exc).__name__}: {exc}"),
            "evidence_line": evidence,
        }
    ok, payload = _df_summary(df)
    payload["evidence_line"] = evidence
    return ok, payload


def probe_akshare_bulk_individual() -> tuple[bool, dict[str, Any]]:
    """同花顺个股资金流（全市场批量快照）。"""
    import akshare as ak

    evidence = _lib_evidence(ak.stock_fund_flow_individual)
    try:
        df = ak.stock_fund_flow_individual(symbol="即时")
    except Exception as exc:  # noqa: BLE001
        return False, {
            "rows": 0,
            "n_columns": 0,
            "error": _truncate(f"{type(exc).__name__}: {exc}"),
            "evidence_line": evidence,
        }
    ok, payload = _df_summary(df)
    payload["evidence_line"] = evidence
    return ok, payload


def probe_akshare_per_stock() -> tuple[bool, dict[str, Any]]:
    """单只个股日线资金流（东财 push2his）。"""
    import akshare as ak

    evidence = _evidence(
        "data_provider/akshare_fetcher.py",
        "def get_individual_fund_flow",
        fallback=_lib_evidence(ak.stock_individual_fund_flow),
    )
    try:
        df = ak.stock_individual_fund_flow(stock="000001", market="sz")
    except Exception as exc:  # noqa: BLE001
        return False, {
            "rows": 0,
            "n_columns": 0,
            "error": _truncate(f"{type(exc).__name__}: {exc}"),
            "evidence_line": evidence,
        }
    ok, payload = _df_summary(df)
    payload["evidence_line"] = evidence
    return ok, payload


def probe_ths_wencai() -> tuple[bool, dict[str, Any]]:
    """问财单次查询；仅当 THSScreenerService 可构造（不需要 LLM）时执行。

    `THSScreenerService.query()` 内部不消费 config，但仍按预注册以 `Config()`
    构造（配置对象只做注入，不读取/不使用任何 LLM key）。
    """
    evidence = _evidence(
        "src/services/ths_screener.py",
        "def query(self, question: str",
        fallback="src/services/ths_screener.py:0",
    )
    try:
        from src.services.ths_screener import THSScreenerService

        cfg: Any
        try:
            from src.config import Config

            cfg = Config()
        except Exception:  # noqa: BLE001 - 配置校验失败不应阻断探测
            from types import SimpleNamespace

            cfg = SimpleNamespace()
        service = THSScreenerService(cfg)
        result = service.query("dde大单净量")
    except Exception as exc:  # noqa: BLE001 - Playwright 缺失等
        return False, {
            "rows": 0,
            "n_columns": 0,
            "error": _truncate(f"{type(exc).__name__}: {exc}"),
            "evidence_line": evidence,
        }

    stocks = list(getattr(result, "stocks", []) or [])
    n_dde = sum(1 for s in stocks if float(getattr(s, "dde_net_pct", 0.0) or 0.0) != 0.0)
    payload: dict[str, Any] = {
        "rows": len(stocks),
        "n_columns": None,
        "dde_field_present": n_dde > 0,
        "n_dde_nonzero": n_dde,
        "error": getattr(result, "error", None),
        "evidence_line": evidence,
    }
    ok = bool(stocks) and not payload["error"]
    return ok, payload


def run_probe(
    *,
    name: str,
    kind: str,
    timeout_s: float,
    deadline: float,
    fn: Callable[[], tuple[bool, dict[str, Any]]],
) -> dict[str, Any]:
    """worker 线程 + 队列超时：超时后放弃线程，进程不被挂住。"""
    remaining = deadline - time.monotonic()
    record: dict[str, Any] = {
        "name": name,
        "kind": kind,
        "status": "skipped",
        "latency_s": None,
        "rows": None,
        "n_columns": None,
        "error": None,
        "evidence_line": None,
        "timeout_s": _round(min(timeout_s, max(remaining, 0.0))),
    }
    if remaining <= 1.0:
        record["error"] = f"global_budget_exhausted: remaining={remaining:.1f}s"
        return record

    effective_timeout = min(timeout_s, remaining)
    record["timeout_s"] = _round(effective_timeout)
    box: queue.Queue = queue.Queue(maxsize=1)

    def _runner() -> None:
        started = time.perf_counter()
        try:
            ok, payload = fn()
            box.put((ok, payload, time.perf_counter() - started, None))
        except BaseException as exc:  # noqa: BLE001 - 探针失败即记录
            box.put(
                (
                    False,
                    {},
                    time.perf_counter() - started,
                    _truncate(f"{type(exc).__name__}: {exc}"),
                )
            )

    thread = threading.Thread(target=_runner, name=f"probe-{name}", daemon=True)
    thread.start()
    try:
        ok, payload, latency, err = box.get(timeout=effective_timeout)
    except queue.Empty:
        record["status"] = "failed"
        record["latency_s"] = _round(effective_timeout)
        record["error"] = (
            f"TimeoutError: probe exceeded {effective_timeout:.1f}s "
            "(daemon worker abandoned; no retry)"
        )
        return record

    record["latency_s"] = _round(latency)
    record["rows"] = payload.get("rows")
    record["n_columns"] = payload.get("n_columns")
    for flag, _token in FIELD_FLAGS:
        if flag in payload:
            record[flag] = payload[flag]
    for extra in ("n_dde_nonzero",):
        if extra in payload:
            record[extra] = payload[extra]
    if payload.get("evidence_line"):
        record["evidence_line"] = payload["evidence_line"]
    if err is None and ok:
        record["status"] = "ok"
        record["error"] = None
    else:
        record["status"] = "failed"
        record["error"] = err or payload.get("error") or "probe returned empty result"
    return record


def _median(values: list[float]) -> Optional[float]:
    vals = sorted(float(v) for v in values)
    if not vals:
        return None
    mid = len(vals) // 2
    if len(vals) % 2:
        return vals[mid]
    return (vals[mid - 1] + vals[mid]) / 2.0


def decide_verdict(sources: list[dict[str, Any]]) -> tuple[str, Optional[float], Optional[float], str]:
    """按 §4 冻结规则返回 (verdict, per_stock_latency_s, extrapolated_5000_s, reason)。"""
    bulk_ok = [
        s
        for s in sources
        if s["status"] == "ok"
        and str(s["kind"]).startswith("bulk")
        and int(s.get("rows") or 0) >= FEASIBLE_BULK_MIN_ROWS
        and float(s.get("latency_s") or 0.0) <= FEASIBLE_BULK_MAX_S
    ]
    per_stock = [
        float(s["latency_s"])
        for s in sources
        if s["status"] == "ok" and s["kind"] == "per_stock" and s.get("latency_s")
    ]
    per_stock_latency = _median(per_stock)
    extrapolated = (
        None if per_stock_latency is None else round(per_stock_latency * EXTRAPOLATION_N, 1)
    )

    if bulk_ok:
        best = min(bulk_ok, key=lambda s: float(s["latency_s"]))
        reason = (
            f"批量接口 {best['name']} 单次 {best['latency_s']}s / {best['rows']} 只"
            f"（≤{FEASIBLE_BULK_MAX_S:.0f}s 且 ≥{FEASIBLE_BULK_MIN_ROWS} 只）"
        )
        return "FEASIBLE", per_stock_latency, extrapolated, reason

    if per_stock_latency is not None and extrapolated is not None:
        if extrapolated <= CONDITIONAL_5000_MAX_S:
            reason = (
                f"无可用批量接口；单只 {per_stock_latency}s × {EXTRAPOLATION_N} = "
                f"{extrapolated}s ≤ {CONDITIONAL_5000_MAX_S:.0f}s"
            )
            return "CONDITIONAL", per_stock_latency, extrapolated, reason
        reason = (
            f"批量接口未达门禁；单只外推 {extrapolated}s > {CONDITIONAL_5000_MAX_S:.0f}s"
        )
        return "INFEASIBLE", per_stock_latency, extrapolated, reason

    if all(s["status"] != "ok" for s in sources):
        return "INFEASIBLE", per_stock_latency, extrapolated, "no reachable source"
    return "INFEASIBLE", per_stock_latency, extrapolated, "批量未达门禁且单只接口无成功样本"


def _fallback_text(verdict: str) -> Optional[str]:
    if verdict == "FEASIBLE":
        return None
    if verdict == "CONDITIONAL":
        return "板块级资金 + 个股量价代理（个股 DDE 仅在高预算下逐只抽样采集）"
    return "板块级资金 + 个股量价代理"


# ----------------------------------------------------------------------
# 主流程
# ----------------------------------------------------------------------
def _bulk_gate_ok(src: dict[str, Any]) -> bool:
    return (
        src.get("status") == "ok"
        and str(src.get("kind", "")).startswith("bulk")
        and int(src.get("rows") or 0) >= FEASIBLE_BULK_MIN_ROWS
        and float(src.get("latency_s") or 0.0) <= FEASIBLE_BULK_MAX_S
    )


def _field_grade(sources: list[dict[str, Any]]) -> Optional[str]:
    cover = next(
        (s for s in sources if s["kind"] == "bulk_individual" and s["status"] == "ok"),
        None,
    )
    if cover is None:
        return None
    if cover.get("dde_field_present"):
        return "dde_big_order_pct"
    if cover.get("big_order_field_present"):
        return "big_order_amount"
    if cover.get("main_net_field_present"):
        return "main_net_amount"
    if cover.get("rows"):
        return "net_amount_only"
    return None


def _build_caveats(
    sources: list[dict[str, Any]], field_grade: Optional[str]
) -> tuple[list[str], Optional[dict[str, Any]]]:
    """字段粒度与精确 DDE 路径的显式说明（不改冻结门禁）。"""
    caveats: list[str] = []
    bulk_rows = next(
        (int(s.get("rows") or 0) for s in sources if s["kind"] == "bulk_individual" and s["status"] == "ok"),
        0,
    )
    if field_grade in ("net_amount_only", "main_net_amount", "big_order_amount"):
        caveats.append(
            f"批量源字段粒度为 {field_grade}：不含 DDE 大单净量(%)；"
            "下游若需要 DDE 口径，须以净额/成交额代理，或走问财精确查询。"
        )
    exact_estimate: Optional[dict[str, Any]] = None
    per_query = next(
        (
            s
            for s in sources
            if s["kind"] == "per_query" and s["status"] == "ok" and s.get("dde_field_present")
        ),
        None,
    )
    if per_query and bulk_rows and int(per_query.get("rows") or 0) > 0:
        page_rows = int(per_query["rows"])
        pages = (bulk_rows + page_rows - 1) // page_rows
        est_s = pages * float(per_query.get("latency_s") or 0.0)
        exact_estimate = {
            "source": per_query["name"],
            "rows_per_query": page_rows,
            "queries_needed": pages,
            "query_latency_s": per_query.get("latency_s"),
            "estimated_total_s": round(est_s, 1),
            "estimated_total_min": round(est_s / 60.0, 1),
            "measured": False,
            "note": "算术外推，未实测；不含限流退避与分页失败风险",
        }
        caveats.append(
            f"问财精确 DDE 单次仅 {page_rows} 行（首屏，无分页）；全市场 {bulk_rows} 只需"
            f" ≈{pages} 次查询 × ≈{per_query.get('latency_s')}s ≈ {est_s / 60.0:.1f}min（算术外推，未实测）。"
        )
    return caveats, exact_estimate


def assemble_report(
    offline: dict[str, Any],
    inventory: list[dict[str, Any]],
    sources: list[dict[str, Any]],
    live_total: Optional[float],
    *,
    generated_at: str,
    assembled_at: Optional[str] = None,
    reused_from: Optional[str] = None,
) -> dict[str, Any]:
    verdict, per_stock_latency, extrapolated, reason = decide_verdict(sources)
    bulk_available = any(_bulk_gate_ok(s) for s in sources)
    field_grade = _field_grade(sources)
    caveats, exact_estimate = _build_caveats(sources, field_grade)

    deviations = [
        "预注册 §4 第 3 项允许单只个股接口测 3 次取中位耗时；本轮每项仅调用 1 次（不重试），"
        "外推用单次耗时。声明偏离：3 次 → 1 次。",
        "预注册 §6 提及「先试采 N 只（如 300 只）」；§4 明确 O(300×latency) 可由外推替代，"
        "故实跑 1 只个股接口，不实跑 300 只。声明偏离：300 只 → 1 只。",
    ]

    return {
        "meta": {
            "generated_at": generated_at,
            "assembled_at": assembled_at or generated_at,
            "script": "scripts/audit_v5_stage2_dde_feasibility.py",
            "script_version": "1.1",
            "prereg": PREREG_REL,
            "upstream_design": "got_v5.md §4/§6",
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "network_allowed": True,
            "llm_used": False,
            "live_probe_total_s": live_total,
            "reused_from": reused_from,
        },
        "parameters": {
            "db_path": offline.get("db_path"),
            "stock_dde_table": "stock_dde",
            "global_budget_s": GLOBAL_BUDGET_S,
            "probe_timeouts_s": dict(PROBE_TIMEOUTS),
            "feasible_bulk_max_s": FEASIBLE_BULK_MAX_S,
            "feasible_bulk_min_rows": FEASIBLE_BULK_MIN_ROWS,
            "conditional_5000_max_s": CONDITIONAL_5000_MAX_S,
            "extrapolation_n": EXTRAPOLATION_N,
            "per_stock_probe_calls": 1,
            "prereg_per_stock_calls": 3,
            "probes_planned": 4,
        },
        "stock_dde": {
            "rows": offline.get("rows"),
            "date_min": offline.get("date_min"),
            "date_max": offline.get("date_max"),
            "error": offline.get("error"),
        },
        "source_inventory": inventory,
        "sources": sources,
        "bulk_available": bulk_available,
        "bulk_field_grade": field_grade,
        "per_stock_latency_s": per_stock_latency,
        "extrapolated_5000_s": extrapolated,
        "verdict": verdict,
        "verdict_reason": reason,
        "verdict_basis": "prereg §4: 批量接口单日 ≤300s 且覆盖 ≥3000 只 → FEASIBLE",
        "fallback": _fallback_text(verdict),
        "caveats": caveats,
        "dde_exact_estimate": exact_estimate,
        "deviations": deviations,
    }


def build_report() -> dict[str, Any]:
    offline = query_stock_dde(DB_PATH)
    offline["db_path"] = DB_PATH.relative_to(ROOT).as_posix()
    inventory = build_source_inventory()

    started = time.monotonic()
    deadline = started + GLOBAL_BUDGET_S
    specs = [
        ("akshare_stock_individual_fund_flow_rank(今日)", "bulk_rank", probe_akshare_bulk_rank),
        ("akshare_stock_fund_flow_individual(即时)", "bulk_individual", probe_akshare_bulk_individual),
        ("akshare_stock_individual_fund_flow(000001,sz)", "per_stock", probe_akshare_per_stock),
        ("ths_wencai_query(dde大单净量)", "per_query", probe_ths_wencai),
    ]
    sources: list[dict[str, Any]] = []
    for name, kind, fn in specs:
        key = {
            "bulk_rank": "akshare_bulk_rank",
            "bulk_individual": "akshare_bulk_individual",
            "per_stock": "akshare_per_stock",
            "per_query": "ths_wencai_dde",
        }[kind]
        sources.append(
            run_probe(
                name=name,
                kind=kind,
                timeout_s=PROBE_TIMEOUTS[key],
                deadline=deadline,
                fn=fn,
            )
        )

    live_total = round(time.monotonic() - started, 2)
    return assemble_report(
        offline,
        inventory,
        sources,
        live_total,
        generated_at=_now_iso(),
    )


def load_reused(path: Path) -> dict[str, Any]:
    """复用既有探测结果重新装配（零网络），保留原始测量时间。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    offline = dict(data.get("stock_dde") or {})
    offline["db_path"] = (data.get("parameters") or {}).get("db_path")
    meta = data.get("meta") or {}
    return assemble_report(
        offline,
        list(data.get("source_inventory") or []),
        list(data.get("sources") or []),
        meta.get("live_probe_total_s"),
        generated_at=meta.get("generated_at") or _now_iso(),
        assembled_at=_now_iso(),
        reused_from=str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path),
    )


def write_json(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )
    tmp.replace(path)


def _print_summary(report: dict[str, Any], out_path: Path) -> None:
    dde = report["stock_dde"]
    print(f"[stock_dde] rows={dde['rows']} date=[{dde['date_min']} ~ {dde['date_max']}]")
    for src in report["sources"]:
        status = src["status"]
        detail = src.get("error") if status == "failed" else f"{src.get('rows')} rows"
        print(
            f"[probe] {src['name']}: {status} "
            f"latency={src.get('latency_s')}s rows={src.get('rows')} {detail or ''}"
        )
    print(f"[verdict] {report['verdict']} — {report['verdict_reason']}")
    if report.get("bulk_field_grade"):
        print(f"[field_grade] {report['bulk_field_grade']}")
    for caveat in report.get("caveats") or []:
        print(f"[caveat] {caveat}")
    if report["fallback"]:
        print(f"[fallback] {report['fallback']}")
    print(f"[json] {out_path.relative_to(ROOT) if out_path.is_relative_to(ROOT) else out_path}")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="GOT v5 Stage 2 个股 DDE 数据源可行性探针")
    parser.add_argument("--json", default=str(DEFAULT_JSON), help="输出 JSON 路径")
    parser.add_argument(
        "--reuse-json",
        default=None,
        help="复用既有探测结果重新装配（零网络，不重新探测）",
    )
    args = parser.parse_args(argv)
    out_path = Path(args.json).resolve()

    report: dict[str, Any]
    try:
        if args.reuse_json:
            report = load_reused(Path(args.reuse_json).resolve())
        else:
            report = build_report()
    except BaseException as exc:  # noqa: BLE001 - 无论如何必须落盘
        report = {
            "meta": {
                "generated_at": _now_iso(),
                "script": "scripts/audit_v5_stage2_dde_feasibility.py",
                "prereg": PREREG_REL,
                "fatal_error": _truncate(f"{type(exc).__name__}: {exc}"),
                "llm_used": False,
            },
            "parameters": {},
            "stock_dde": {"rows": None, "date_min": None, "date_max": None},
            "source_inventory": [],
            "sources": [],
            "bulk_available": False,
            "bulk_field_grade": None,
            "per_stock_latency_s": None,
            "extrapolated_5000_s": None,
            "verdict": "INFEASIBLE",
            "verdict_reason": "no reachable source (probe aborted before completion)",
            "fallback": "板块级资金 + 个股量价代理",
            "caveats": [],
            "deviations": ["探针主流程异常中止，verdict 按最保守口径落盘。"],
        }
    write_json(out_path, report)
    _print_summary(report, out_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
