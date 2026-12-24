#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Node 4 v3.0 影子期双跑（v2 主决策，v3 隔离副本只读观测）。

在 ``main.py --got`` 完成并归档后运行：
- 复制生产 SQLite 到临时文件，所有 v3 写入只落临时库；
- 复用 v2 当天已落库的 ``node4_raw_news`` 72h 窗口，避免重复网络采集导致输入漂移；
- 跨日复用独立影子状态库（默认 ``data/node4_v3_shadow.db``，仅
  ``node4_cluster_registry`` / ``node4_slow_burn_state`` 两张 v3 状态表），
  保证 30d 注册表、Novelty 与慢变量连续，同时绝不写生产主库；
- 完整运行 v3 流水线（Embedding / 精读 / Listwise / 日历/慢变量旁路）；
- 输出 ``data/got_daily/YYYYMMDD/node4_v3_trace.json`` 与
  ``node4_v3_dual_shadow.json``；不改主决策、不写生产 DB。

开关：``GOT_NODE4_V3_DUAL_SHADOW=true``；缺省 false 时直接退出 0。
手动补跑/验证可加 ``--force``，并用 ``--archive-dir`` / ``--output-dir`` 分离样本。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

logger = logging.getLogger(__name__)

SHADOW_STATE_TABLES: tuple[str, ...] = (
    "node4_cluster_registry",
    "node4_slow_burn_state",
)


def _parse_date(text: str) -> date:
    raw = str(text or "").strip()
    try:
        if len(raw) == 8 and raw.isdigit():
            return datetime.strptime(raw, "%Y%m%d").date()
        return date.fromisoformat(raw[:10])
    except ValueError as exc:
        raise SystemExit(f"invalid --date {text!r}; expected YYYY-MM-DD") from exc


def _load_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _resolve_database_path() -> Path:
    raw = str(os.environ.get("DATABASE_PATH") or "./data/stock_analysis.db").strip()
    if raw.startswith("sqlite:///"):
        raw = raw[len("sqlite:///"):]
    path = Path(raw)
    if not path.is_absolute():
        path = Path.cwd() / path
    return path


def _copy_sqlite(source: Path, target: Path) -> None:
    if not source.is_file():
        raise FileNotFoundError(f"生产 SQLite 不存在: {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(str(source), timeout=10)
    try:
        dst = sqlite3.connect(str(target))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _atomic_copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    shutil.copyfile(source, tmp)
    os.replace(tmp, target)


def _default_shadow_state_db() -> Path:
    return ROOT / "data" / "node4_v3_shadow.db"


def _restore_shadow_state(state_db: Path, target_db: Path) -> dict[str, int]:
    """把跨日影子状态表从 state_db 注入本次临时库；不触碰生产库。"""
    restored: dict[str, int] = {}
    if not state_db.is_file() or state_db.stat().st_size == 0:
        return restored
    conn = sqlite3.connect(str(target_db))
    try:
        conn.execute("ATTACH DATABASE ? AS state_db", (str(state_db),))
        for table in SHADOW_STATE_TABLES:
            try:
                exists = conn.execute(
                    "SELECT 1 FROM state_db.sqlite_master WHERE type='table' AND name=?",
                    (table,),
                ).fetchone()
                if not exists:
                    continue
                target_exists = conn.execute(
                    "SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=?",
                    (table,),
                ).fetchone()
                if not target_exists:
                    schema_row = conn.execute(
                        "SELECT sql FROM state_db.sqlite_master WHERE type='table' AND name=?",
                        (table,),
                    ).fetchone()
                    if schema_row and schema_row[0]:
                        conn.execute(schema_row[0])
                conn.execute(f'DELETE FROM main."{table}"')
                cursor = conn.execute(
                    f'INSERT INTO main."{table}" SELECT * FROM state_db."{table}"'
                )
                restored[table] = int(cursor.rowcount) if cursor.rowcount >= 0 else 0
            except sqlite3.Error as exc:
                logger.warning("[Node4 dual-shadow] 恢复影子状态表 %s 失败: %s", table, exc)
        conn.commit()
        conn.execute("DETACH DATABASE state_db")
    except sqlite3.Error as exc:
        logger.warning("[Node4 dual-shadow] 恢复影子状态库失败（降级空状态）: %s", exc)
    finally:
        conn.close()
    return restored


def _save_shadow_state(work_db: Path, state_db: Path) -> dict[str, int]:
    """从本次临时库原子保存 v3 状态表到跨日影子状态库（不保存生产数据）。"""
    state_db.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_db.with_name(state_db.name + ".tmp")
    saved: dict[str, int] = {}
    try:
        if tmp.exists():
            tmp.unlink()
        conn = sqlite3.connect(str(tmp))
        try:
            conn.execute("ATTACH DATABASE ? AS work_db", (str(work_db),))
            for table in SHADOW_STATE_TABLES:
                schema_row = conn.execute(
                    "SELECT sql FROM work_db.sqlite_master WHERE type='table' AND name=?",
                    (table,),
                ).fetchone()
                if not schema_row or not schema_row[0]:
                    continue
                conn.execute(schema_row[0])
                cursor = conn.execute(
                    f'INSERT INTO main."{table}" SELECT * FROM work_db."{table}"'
                )
                saved[table] = int(cursor.rowcount) if cursor.rowcount >= 0 else 0
            conn.commit()
            conn.execute("DETACH DATABASE work_db")
        finally:
            conn.close()
        os.replace(tmp, state_db)
    except (OSError, sqlite3.Error) as exc:
        logger.warning("[Node4 dual-shadow] 保存影子状态库失败（不影响本次观测）: %s", exc)
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    return saved


def _load_jsonl_rows(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            item = json.loads(line)
            if isinstance(item, dict):
                rows.append(item)
    return rows


def _parse_dt(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        parsed = None
    if parsed is None:
        return None
    return parsed.replace(tzinfo=None)


def _insert_raw_rows_bulk(business_date: date, rows: Sequence[dict[str, Any]]) -> int:
    """把注入的 raw_pool JSONL 批量写入临时库（不走逐行去重慢路径）。"""
    from src.got.node4.normalization import (
        compute_raw_key,
        infer_source_type,
        normalize_published_at,
        normalize_title,
    )
    from src.storage import DatabaseManager, Node4RawNewsRecord

    mappings: list[dict[str, Any]] = []
    for raw in rows:
        title = str(raw.get("title") or "").strip()
        if not title:
            continue
        source = str(raw.get("source") or "").strip() or "unknown"
        source_type = str(raw.get("source_type") or "").strip() or infer_source_type(source)
        published_at = str(raw.get("published_at") or "").strip()
        if not published_at:
            published_at = normalize_published_at(
                raw.get("published_date"), source=source, source_type=source_type,
            )
        if not published_at:
            continue
        raw_key = str(raw.get("raw_key") or "").strip() or compute_raw_key(
            source, published_at, title,
        )
        try:
            fetched = date.fromisoformat(str(raw.get("fetched_date") or "")[:10])
        except ValueError:
            fetched = business_date
        created = _parse_dt(raw.get("created_at")) or _parse_dt(published_at)
        mappings.append(
            {
                "title_normalized": normalize_title(title),
                "title_original": title,
                "source": source,
                "source_type": source_type,
                "fetched_date": fetched,
                "first_seen_date": fetched,
                "last_seen_date": fetched,
                "appearance_count": 1,
                "appearance_count_run_based": 0,
                "lifecycle_state": "active",
                "url": str(raw.get("url") or "") or None,
                "published_at": published_at,
                "raw_key": raw_key,
                "snippet": str(raw.get("snippet") or "") or None,
                "level": str(raw.get("level") or "") or None,
                "is_important": bool(raw.get("is_important")),
                "cluster_id": None,
                "is_digest": bool(raw.get("is_digest")),
                "snapshot_count": 1,
                "created_at": created,
                "updated_at": created,
            }
        )
    if not mappings:
        return 0
    with DatabaseManager().get_session() as session:
        stmt = Node4RawNewsRecord.__table__.insert().prefix_with("OR IGNORE")
        session.execute(stmt, mappings)
        session.commit()
    return len(mappings)


def _raw_rows_from_db(business_date: date) -> list[dict[str, Any]]:
    """从已复制的临时库读取 72h 窗口原始新闻（与 v2 主跑同输入）。"""
    try:
        from src.got.node4.v3_pipeline import _fmt, _window_bounds_utc
        from src.got.news_attribution import load_raw_news_window

        window_start, window_end = _window_bounds_utc(business_date)
        rows = load_raw_news_window(_fmt(window_start), _fmt(window_end), limit=8000)
        return [dict(row) for row in (rows or []) if isinstance(row, dict)]
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node4 dual-shadow] 读取主跑原始新闻失败: %s", exc)
        return []


async def _run_v3_isolated(
    *,
    business_date: date,
    archive_dir: Path,
    output_dir: Path,
    trace_root: Path,
    source_db: Path,
    raw_pool_rows: Optional[list[dict[str, Any]]] = None,
    allow_live_fetch: bool = False,
) -> dict[str, Any]:
    """在临时 DB 副本上运行 v3 并返回 (report, trace_path)。"""
    from src.config import Config
    from src.got.agent_runtime import ensure_runtime
    from src.got.node4 import dual_shadow
    from src.got.node4 import v3_pipeline
    from src.got.nodes.news_analysis import NewsAnalysisNode
    from src.got.schemas import DataQuality
    from src.storage import DatabaseManager

    v2_news = _load_json(archive_dir / "news.json")
    v2_unified = _load_json(archive_dir / "unified.json")

    node = NewsAnalysisNode(use_mock=False)
    node._as_of = business_date
    runtime = ensure_runtime(node, business_date)
    node.got_runtime = runtime
    try:
        runtime._get_adapter()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node4 dual-shadow] runtime adapter 初始化失败（由 LLM 调用兜底）: %s", exc)

    rows = list(raw_pool_rows or [])
    if rows:
        raw_source = "raw_pool_jsonl"
        _insert_raw_rows_bulk(business_date, rows)
    else:
        db_rows = _raw_rows_from_db(business_date)
        rows = db_rows
        raw_source = "primary_node4_raw_news" if db_rows else "live_fetch_fallback"
    if rows:
        from src.got.node4.normalization import compute_raw_key, infer_source_type, normalize_published_at

        known_keys = {
            str(item.get("raw_key") or "").strip()
            or compute_raw_key(
                str(item.get("source") or "unknown"),
                normalize_published_at(
                    item.get("published_at") or item.get("published_date"),
                    source=str(item.get("source") or "unknown"),
                    source_type=infer_source_type(
                        str(item.get("source") or "unknown"), item.get("source_type")
                    ),
                ),
                str(item.get("title") or ""),
            )
            for item in rows
            if str(item.get("title") or "").strip()
        }
        original_persist = node._persist_raw_news

        def _persist_extras(pool, *, as_of=None):  # noqa: ANN001
            extras = []
            for item in pool or []:
                key = str(item.get("raw_key") or "").strip() or compute_raw_key(
                    str(item.get("source") or "unknown"),
                    normalize_published_at(
                        item.get("published_at") or item.get("published_date"),
                        source=str(item.get("source") or "unknown"),
                        source_type=infer_source_type(
                            str(item.get("source") or "unknown"), item.get("source_type")
                        ),
                    ),
                    str(item.get("title") or ""),
                )
                if key not in known_keys:
                    extras.append(item)
            if not extras:
                return (0, 0)
            return original_persist(extras, as_of=as_of)

        async def _fetch_from_rows(skip_sources=(), include_intelligence=True):  # noqa: ANN001
            return (
                list(rows),
                list(rows),
                DataQuality(available_fields=["node4_raw_news"], missing_fields=[]),
            )

        node._fetch_news = _fetch_from_rows
        node._persist_raw_news = _persist_extras
    elif not allow_live_fetch and business_date != date.today():
        raise RuntimeError(
            "主跑 node4_raw_news 72h 窗口为空；历史补跑请用 --raw-pool-jsonl，"
            "当天运行可加 --allow-live-fetch"
        )
    else:
        logger.warning("[Node4 dual-shadow] 主跑原始新闻窗口为空，回退真实采集")

    # 不在影子进程重复写 attention 旁路（避免影响当天归档）。
    node._write_attention_shadow = lambda: None

    original_trace_dir = v3_pipeline.TRACE_DIR
    v3_pipeline.TRACE_DIR = trace_root
    try:
        context = await v3_pipeline.run_v3(
            node,
            bar_complete=True,
            as_of=business_date,
            holdings_context=None,
        )
    finally:
        v3_pipeline.TRACE_DIR = original_trace_dir

    trace_file = trace_root / business_date.strftime("%Y%m%d") / dual_shadow.TRACE_FILENAME
    trace = _load_json(trace_file)
    if trace_file.is_file():
        _atomic_copy(trace_file, output_dir / dual_shadow.TRACE_FILENAME)

    report = dual_shadow.build_dual_shadow_report(
        business_date=business_date,
        v2_news=v2_news,
        v2_unified=v2_unified,
        v3_context=context,
        v3_trace=trace,
        v3_runtime=runtime.summary() if hasattr(runtime, "summary") else {},
        raw_news_source=raw_source,
        holdings_context_provided=False,
    )
    report["inputs"]["source_db"] = str(source_db)
    report["inputs"]["archive_dir"] = str(archive_dir)
    return report


def run_dual_shadow(
    *,
    business_date: date,
    archive_dir: Path,
    output_dir: Path,
    force: bool = False,
    allow_live_fetch: bool = False,
    raw_pool_jsonl: Optional[Path] = None,
    shadow_state_db: Optional[Path] = None,
) -> dict[str, Any]:
    from src.got import catalyst_config

    if not force and not bool(catalyst_config.GOT_NODE4_V3_DUAL_SHADOW):
        return {"skipped": True, "reason": "GOT_NODE4_V3_DUAL_SHADOW=false"}
    mode = catalyst_config.node4_mode()
    if mode != "v2" and not force:
        return {"skipped": True, "reason": f"node4_mode={mode} (dual shadow requires v2 primary)"}

    output_dir.mkdir(parents=True, exist_ok=True)
    source_db = _resolve_database_path()
    state_db = Path(shadow_state_db) if shadow_state_db else _default_shadow_state_db()

    with tempfile.TemporaryDirectory(prefix="node4_v3_dual_") as tmp_name:
        tmp = Path(tmp_name)
        tmp_db = tmp / "shadow.db"
        trace_root = tmp / "trace"
        _copy_sqlite(source_db, tmp_db)
        restored_state = _restore_shadow_state(state_db, tmp_db)

        raw_pool_rows = _load_jsonl_rows(raw_pool_jsonl) if raw_pool_jsonl else None
        old_db_env = os.environ.get("DATABASE_PATH")
        os.environ["DATABASE_PATH"] = str(tmp_db)
        try:
            from src.config import Config
            from src.storage import DatabaseManager

            Config.reset_instance()
            DatabaseManager.reset_instance()
            report = asyncio.run(
                _run_v3_isolated(
                    business_date=business_date,
                    archive_dir=archive_dir,
                    output_dir=output_dir,
                    trace_root=trace_root,
                    source_db=source_db,
                    raw_pool_rows=raw_pool_rows,
                    allow_live_fetch=allow_live_fetch,
                )
            )
            saved_state = _save_shadow_state(tmp_db, state_db)
            report.setdefault("inputs", {})["shadow_state_db"] = str(state_db)
            report["inputs"]["shadow_state_restored"] = dict(restored_state)
            report["inputs"]["shadow_state_saved"] = dict(saved_state)
        finally:
            try:
                from src.config import Config
                from src.storage import DatabaseManager

                DatabaseManager.reset_instance()
                Config.reset_instance()
            except Exception:  # noqa: BLE001
                pass
            if old_db_env is None:
                os.environ.pop("DATABASE_PATH", None)
            else:
                os.environ["DATABASE_PATH"] = old_db_env

    from src.got.node4 import dual_shadow

    path = dual_shadow.write_dual_shadow_artifact(output_dir, report)
    report["artifact_path"] = str(path)
    return report


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 4 v3 shadow dual-run (v2 primary, v3 isolated)")
    parser.add_argument("--date", default=None, help="业务日 YYYY-MM-DD（缺省今天）")
    parser.add_argument("--archive-dir", default=None, help="v2 归档目录（默认 data/got_daily/YYYYMMDD）")
    parser.add_argument("--output-dir", default=None, help="双跑产物输出目录（默认同 archive-dir）")
    parser.add_argument("--force", action="store_true", help="忽略 GOT_NODE4_V3_DUAL_SHADOW 与 mode 检查（人工补跑）")
    parser.add_argument("--allow-live-fetch", action="store_true", help="主跑 raw_news 为空时允许真实重新采集")
    parser.add_argument("--raw-pool-jsonl", type=Path, default=None, help="历史补跑注入 raw_pool.jsonl（替代 DB 窗口）")
    parser.add_argument(
        "--shadow-db",
        type=Path,
        default=None,
        help="跨日影子状态库（默认 data/node4_v3_shadow.db；仅保存 v3 registry/slow_burn）",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # 读取 .env 进入进程环境（只走应用配置，不打印/不借用密钥）。
    from src.config import setup_env

    setup_env()

    business_date = _parse_date(args.date) if args.date else date.today()
    compact = business_date.strftime("%Y%m%d")
    archive_dir = Path(args.archive_dir) if args.archive_dir else Path("data/got_daily") / compact
    output_dir = Path(args.output_dir) if args.output_dir else archive_dir

    from src.got.node4 import dual_shadow

    try:
        report = run_dual_shadow(
            business_date=business_date,
            archive_dir=archive_dir,
            output_dir=output_dir,
            force=bool(args.force),
            allow_live_fetch=bool(args.allow_live_fetch),
            raw_pool_jsonl=args.raw_pool_jsonl,
            shadow_state_db=args.shadow_db,
        )
    except Exception as exc:  # noqa: BLE001 — 影子失败不得影响主链
        logger.exception("[Node4 dual-shadow] 失败: %s", exc)
        failure = dual_shadow.build_failure_report(
            business_date=business_date,
            error=str(exc),
            archive_dir=archive_dir,
            output_dir=output_dir,
        )
        dual_shadow.write_dual_shadow_artifact(output_dir, failure)
        return 1

    if report.get("skipped"):
        logger.info("[Node4 dual-shadow] 跳过: %s", report.get("reason"))
        return 0

    review = report.get("review") or {}
    print(
        json.dumps(
            {
                "date": report.get("as_of"),
                "auto_status": review.get("auto_status"),
                "v2_boards": (report.get("primary") or {}).get("board_count"),
                "v3_boards": (report.get("shadow") or {}).get("board_count"),
                "woken_missing": (report.get("woken_boards") or {}).get("v3_missing"),
                "flags": review.get("flags"),
                "artifact": report.get("artifact_path"),
            },
            ensure_ascii=False,
            default=str,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
