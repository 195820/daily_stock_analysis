"""Node 2 取数：概念/行业板块发现、K 线拉取、成分股统计、持仓板块兜底、热度采集。"""

from __future__ import annotations

import asyncio
import bisect
import json
import math
import os
from pathlib import Path
import pandas as pd
from data_provider.tdx_board_mapping import get_boards_by_category
from datetime import date, datetime, timedelta
from src.got.board_filter import is_noise_board as _is_noise_board
from src.got.schemas import DataQuality, MarketContext, SectorDetail
from typing import Any, Mapping, Optional
import logging
from src.got.node2.constants import PHASE_FETCH_BUDGET, _CATEGORY_GROUP, _CONCURRENT_FETCHES, _FRAME_GROUP, _KLINE_LOOKBACK_DAYS, _LAUNCH_MISSING_MAX_RATIO, _LAUNCH_UNIVERSE_MIN, _LIFECYCLE_CAL_LOOKBACK_DAYS, _QUICK_TOP_N, _build_frame_group

logger = logging.getLogger(__name__)

# =============================================================================
# 同花顺板块热度历史（Batch 3 / Item 3）
# =============================================================================

THS_HOT_SECTOR_HISTORY_PATH = Path("data/got_timeseries/ths_hot_sector_history.json")
_THS_HOT_SECTOR_MAX_DATES = 30


def _coerce_iso_date(value: Any) -> date:
    """date/datetime/ISO 字符串 → date；非法值 fail-open 到今日。"""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()[:10]
    if text:
        try:
            return date.fromisoformat(text)
        except ValueError:
            pass
    return date.today()


def _finite_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(out):
        return None
    return out


def _previous_trading_day(
    as_of: date,
    is_trading_day: Any = None,
) -> date:
    """返回 as_of 前最近交易日；默认仅按周末休市（fail-open），可注入日历判定。"""
    checker = is_trading_day
    if checker is None:
        def checker(day: date) -> bool:  # type: ignore[no-redef]
            return day.weekday() < 5
    candidate = as_of - timedelta(days=1)
    for _ in range(30):
        try:
            if bool(checker(candidate)):
                return candidate
        except Exception:  # noqa: BLE001 — 日历判定失败 fail-open 到自然日前一日
            return as_of - timedelta(days=1)
        candidate -= timedelta(days=1)
    return as_of - timedelta(days=1)


def build_ths_hot_sector_snapshot(
    sectors: Any,
    as_of: Any,
    history: Optional[Mapping[str, Any]] = None,
    *,
    is_trading_day: Any = None,
) -> tuple[dict, dict]:
    """构建单日同花顺板块热度快照并合并历史（保留最近 30 个日期）。

    Args:
        sectors: ``[{name, rate/heat}, ...]`` 或 ``{name: heat}`` 映射
        as_of: 快照日期（date / ISO 字符串）
        history: 既有历史 ``{YYYY-MM-DD: {板块名: {heat, rank, consecutive_days, ...}}}``
        is_trading_day: 可选交易日判定函数（默认仅跳过周末）

    Returns:
        ``(snapshot, updated_history)``；snapshot 为 ``{板块名: 指标字典}``，按热度降序排名。
    """
    day = _coerce_iso_date(as_of)
    day_key = day.isoformat()

    # 归一化输入 → {板块名: 热度}
    heat_map: dict[str, float] = {}
    if isinstance(sectors, Mapping):
        for raw_name, raw_value in sectors.items():
            name = str(raw_name or "").strip()
            if not name:
                continue
            if isinstance(raw_value, Mapping):
                raw_value = raw_value.get("heat", raw_value.get("rate"))
            heat = _finite_float(raw_value)
            if heat is not None:
                heat_map[name] = heat
    elif sectors:
        for item in sectors:
            if not isinstance(item, Mapping):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            raw = item.get("rate")
            if _finite_float(raw) is None:
                raw = item.get("heat")
            heat = _finite_float(raw)
            if heat is not None:
                heat_map[name] = heat

    # 仅当历史最新日期恰为「上一交易日」时才做连续/环比计算，否则自然断档重置
    prev_snapshot: Mapping[str, Any] = {}
    if isinstance(history, Mapping):
        earlier: list[tuple[date, Mapping[str, Any]]] = []
        for raw_key, row in history.items():
            if not isinstance(row, Mapping):
                continue
            try:
                row_day = date.fromisoformat(str(raw_key)[:10])
            except ValueError:
                continue
            if row_day < day:
                earlier.append((row_day, row))
        if earlier:
            last_day, last_row = max(earlier, key=lambda item: item[0])
            expected_prev = _previous_trading_day(day, is_trading_day)
            if last_day == expected_prev:
                prev_snapshot = last_row

    snapshot: dict[str, dict] = {}
    ranked = sorted(heat_map.items(), key=lambda item: (-item[1], item[0]))
    for rank, (name, heat) in enumerate(ranked, start=1):
        prev_row = prev_snapshot.get(name)
        prev_heat: Optional[float] = None
        consecutive_days = 1
        if isinstance(prev_row, Mapping):
            prev_consec = _finite_float(prev_row.get("consecutive_days"))
            base = max(1, int(prev_consec)) if prev_consec is not None else 1
            consecutive_days = base + 1
            prev_heat = _finite_float(prev_row.get("heat"))

        heat_change_ratio = None
        heat_change_pct = None
        if prev_heat is not None and prev_heat > 0:
            ratio_raw = _finite_float(heat / prev_heat)
            if ratio_raw is not None:
                heat_change_ratio = round(ratio_raw, 4)
                pct_raw = _finite_float((ratio_raw - 1.0) * 100.0)
                if pct_raw is not None:
                    heat_change_pct = round(pct_raw, 4)

        snapshot[name] = {
            "heat": round(float(heat), 4),
            "rank": int(rank),
            "consecutive_days": int(consecutive_days),
            "heat_change_ratio": heat_change_ratio,
            "heat_change_pct": heat_change_pct,
        }

    updated_history: dict[str, dict] = {}
    if isinstance(history, Mapping):
        for raw_key, row in history.items():
            if not isinstance(row, Mapping):
                continue
            try:
                row_day = date.fromisoformat(str(raw_key)[:10])
            except ValueError:
                continue
            updated_history[row_day.isoformat()] = dict(row)
    updated_history[day_key] = snapshot
    ordered_days = sorted(updated_history.items(), key=lambda item: item[0])
    updated_history = dict(ordered_days[-_THS_HOT_SECTOR_MAX_DATES:])
    return snapshot, updated_history


def load_ths_hot_sector_history(path: Any = None) -> dict:
    """读取同花顺板块热度历史；缺失/损坏/异常 fail-open 返回 {}。"""
    p = Path(path) if path is not None else THS_HOT_SECTOR_HISTORY_PATH
    try:
        if not p.exists():
            return {}
        payload = json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 — 旁路历史读取失败不阻断 Node 2
        logger.warning("[Node 2] 同花顺板块热度历史读取失败（fail-open）: %s", exc)
        return {}
    if not isinstance(payload, Mapping):
        return {}
    history: dict[str, dict] = {}
    for raw_key, row in payload.items():
        if not isinstance(row, Mapping):
            continue
        try:
            row_day = date.fromisoformat(str(raw_key)[:10])
        except ValueError:
            continue
        history[row_day.isoformat()] = {
            str(name): dict(metrics) if isinstance(metrics, Mapping) else metrics
            for name, metrics in row.items()
        }
    return history


def save_ths_hot_sector_history(history: Mapping[str, Any], path: Any = None) -> bool:
    """原子写盘（tmp + os.replace），保留最近 30 个日期；失败 fail-open 返回 False。"""
    p = Path(path) if path is not None else THS_HOT_SECTOR_HISTORY_PATH
    tmp: Optional[Path] = None
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        clean: dict[str, dict] = {}
        if isinstance(history, Mapping):
            for raw_key, row in history.items():
                if not isinstance(row, Mapping):
                    continue
                try:
                    row_day = date.fromisoformat(str(raw_key)[:10])
                except ValueError:
                    continue
                clean[row_day.isoformat()] = dict(row)
        ordered_days = sorted(clean.items(), key=lambda item: item[0])
        clean = dict(ordered_days[-_THS_HOT_SECTOR_MAX_DATES:])
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(
            json.dumps(clean, ensure_ascii=False, sort_keys=True, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp, p)
        return True
    except Exception as exc:  # noqa: BLE001 — 旁路历史写盘失败不阻断 Node 2
        logger.warning("[Node 2] 同花顺板块热度历史写入失败（fail-open）: %s", exc)
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                pass
        return False


class DataMixin:
    """Node 2 取数：概念/行业板块发现、K 线拉取、成分股统计、持仓板块兜底、热度采集。"""

    async def _fetch_sector_data(
        self, quality: DataQuality,
    ) -> list[dict[str, Any]]:
        """获取概念板块数据（两阶段动态发现）。

        Phase A（快筛）：mootdx stock_all() → 全量概念板块 → 2天K线算涨跌 → Top N
        Phase B（完整评分）：Top N 涨 + Top N 跌 + registry → 90天K线 → 5维评分
        降级：stock_all() 失败 → 退回 TDX_BOARD_REGISTRY 硬编码列表
        """
        days = _KLINE_LOOKBACK_DAYS
        matched = await self._discover_boards(quality)

        if not matched:
            quality.missing_fields.append("concept_universe_match")
            return []

        quality.available_fields.append("concept_universe_match")
        logger.info(f"[Node 2] 候选板块: {len(matched)} 个（含动态发现）")

        # Phase B: 并发获取完整 K 线（mootdx TCP P0）
        semaphore = asyncio.Semaphore(_CONCURRENT_FETCHES)

        async def fetch_one(m: dict) -> Optional[dict]:
            async with semaphore:
                try:
                    kline_df = await asyncio.to_thread(
                        self.fetcher.get_board_kline,
                        m["code"], "concept", days,
                    )
                    if kline_df is None or len(kline_df) < 5:
                        return None

                    if len(kline_df) >= 2:
                        latest_close = float(kline_df.iloc[-1]["close"])
                        prev_close = float(kline_df.iloc[-2]["close"])
                        if prev_close > 0:
                            m["change_pct"] = round(
                                (latest_close - prev_close) / prev_close * 100, 2
                            )

                    last_row = kline_df.iloc[-1]
                    if "up_count" in last_row:
                        m["up_count"] = int(last_row.get("up_count", 0))
                    if "down_count" in last_row:
                        m["down_count"] = int(last_row.get("down_count", 0))

                    klines = self._df_to_klines(kline_df, m["name"])
                    if not klines:
                        return None
                    m["klines"] = klines
                    return m
                except Exception as e:
                    logger.info(f"板块 {m['name']}({m['code']}) K线获取失败: {e}")
                    return None

        results = await asyncio.gather(*(fetch_one(m) for m in matched))
        sectors = [r for r in results if r is not None]
        failed = [m for m, r in zip(matched, results) if r is None]

        if failed:
            logger.info(f"[Node 2] K线失败 {len(failed)} 个，3s 后重试: {[m['name'] for m in failed]}")
            await asyncio.sleep(3)
            retry_results = await asyncio.gather(*(fetch_one(m) for m in failed))
            retry_ok = [r for r in retry_results if r is not None]
            retry_fail = [m for m, r in zip(failed, retry_results) if r is None]
            sectors.extend(retry_ok)
            if retry_ok:
                logger.info(f"[Node 2] 重试成功 {len(retry_ok)} 个: {[r['name'] for r in retry_ok]}")
            if retry_fail:
                logger.info(f"[Node 2] 重试仍失败 {len(retry_fail)} 个: {[m['name'] for m in retry_fail]}")
                for m in retry_fail:
                    quality.fetch_failed_fields.append(f"kline_{m['code']}")

        if not sectors:
            quality.fetch_failed_fields.append("all_sector_klines")
        else:
            quality.available_fields.append("sector_klines")

        # T-0 涨跌幅：从板块 K 线最后两根 bar 直接计算（覆盖所有有 K 线的板块）
        # mootdx index_bars 盘中最后一根 bar 即为当日实时数据
        t0_count = 0
        for s in sectors:
            klines = s.get("klines", [])
            if len(klines) >= 2:
                today_close = klines[-1].get("close", 0)
                prev_close = klines[-2].get("close", 0)
                if prev_close > 0 and today_close > 0:
                    s["today_change"] = round(
                        (today_close - prev_close) / prev_close * 100, 2
                    )
                    t0_count += 1

        logger.info(
            f"[Node 2] T-0 涨跌幅: {t0_count}/{len(sectors)} 个板块（K线计算）"
        )

        # 启动候选复核（enabled）：快筛只给分位线索，完整 90 日 K 线才是启动证据。
        # 失败板块已进 quality.fetch_failed_fields，绝不用前一交易日数据冒充当日。
        if any(s.get("launch_candidate_hint") for s in sectors):
            launch_after_kline = 0
            for s in sectors:
                if not s.get("launch_candidate_hint"):
                    continue
                df = self._klines_to_df(s.get("klines") or [])
                tw = self._measure_trend_window(df) if df is not None else {}
                ok = bool(
                    tw.get("above_ma20")
                    and tw.get("r10") is not None and tw["r10"] > 0
                    and tw.get("ma20_slope") is not None and tw["ma20_slope"] > 0
                )
                s["launch_candidate"] = ok
                if ok:
                    launch_after_kline += 1
            self._phase_data_quality["launch_after_kline"] = launch_after_kline
            logger.info(
                "[Node 2] 启动候选完整 K 线复核: %d/%d 通过",
                launch_after_kline,
                sum(1 for s in sectors if s.get("launch_candidate_hint")),
            )

        logger.info(
            f"[Node 2] 完成: {len(sectors)}/{len(matched)} 个板块获取成功",
        )
        return sectors

    async def _discover_boards(
        self, quality: DataQuality,
    ) -> list[dict[str, Any]]:
        """四通道板块发现（B-lite 方案 + 时间线维护）。

        Phase A: stock_all() → 652 概念板块 → 快筛 11天K线
        通道 1: 当日涨跌幅 Top 30 涨 + Top 30 跌
        通道 2 (B-lite): 3日>0 ∧ 5日>0 ∧ 无单日暴跌 → 按5日累计涨幅 Top 20
        通道 3: registry 保底
        通道 4（时间线维护，2026-08-31）：前日 actionable 板块强制并入候选集，
        防止板块因跌出截面排名而"蒸发"（煤炭 0831 根因修复）
        降级: stock_all() 失败 → 仅用 registry
        """
        # 每轮重置（同一实例重跑不得残留上一轮读数）
        self._phase_data_quality = self._empty_phase_data_quality("enabled")

        # 基础盘：TDX_BOARD_REGISTRY 硬编码
        registry_boards = self._build_registry_boards()
        registry_codes = {b["code"] for b in registry_boards}

        # Phase A: 全量发现
        all_boards = await asyncio.to_thread(self.fetcher.get_all_concept_boards)
        if not all_boards:
            logger.warning("[Node 2] stock_all() 失败，降级为 registry 硬编码")
            quality.available_fields.append("concept_board_list")
            return registry_boards

        quality.available_fields.append("concept_board_list")

        # 过滤噪声板块（统计指数/风格指数/行业指数）
        all_boards = [b for b in all_boards if not _is_noise_board(b["name"])]
        logger.info(f"[Node 2] 过滤后概念板块: {len(all_boards)} 个")

        # 快筛：批量取 11天 K线（B-lite 需要多时间框架数据）
        all_codes = [b["code"] for b in all_boards]
        code_name_map = {b["code"]: b["name"] for b in all_boards}

        quick_data = await asyncio.to_thread(
            self.fetcher.get_board_quick_change, all_codes,
        )

        if not quick_data:
            logger.warning("[Node 2] 快筛全部失败，降级为 registry")
            return registry_boards

        logger.info(f"[Node 2] 快筛成功: {len(quick_data)}/{len(all_codes)} 个板块")

        # === 通道 1: 当日涨跌幅 Top 30 涨 + Top 30 跌 ===
        sorted_by_1d = sorted(
            quick_data.items(),
            key=lambda x: x[1]['change_1d'],
            reverse=True,
        )
        top_up_1d = sorted_by_1d[:_QUICK_TOP_N]
        top_down_1d = sorted_by_1d[-_QUICK_TOP_N:] if len(sorted_by_1d) > _QUICK_TOP_N else []

        # === 通道 2 (B-lite): 累计动量通道 ===
        # 条件：3日>0 ∧ 5日>0 ∧ 近5日无单日跌幅>5%
        # 排序：5日累计涨幅
        B_LITE_TOP_N = 20
        b_lite_candidates = []
        for code, data in quick_data.items():
            if (data['change_3d'] > 0 and
                data['change_5d'] > 0 and
                not data['has_crash']):
                b_lite_candidates.append((code, data['change_5d']))

        # 按5日累计涨幅排序，取 Top N
        b_lite_candidates.sort(key=lambda x: x[1], reverse=True)
        top_b_lite = b_lite_candidates[:B_LITE_TOP_N]

        logger.info(
            f"[Node 2] B-lite 通道: {len(b_lite_candidates)} 个满足条件，"
            f"取 Top {len(top_b_lite)}"
        )

        # === 合并候选集（去重，registry 保底）===
        candidate_codes: dict[str, str] = {}  # code → name

        # 通道 1: 当日涨跌幅 Top
        for code, _ in top_up_1d + top_down_1d:
            name = code_name_map.get(code, code)
            candidate_codes[code] = name

        # 通道 2: B-lite 累计动量 Top
        for code, _ in top_b_lite:
            if code not in candidate_codes:
                name = code_name_map.get(code, code)
                candidate_codes[code] = name

        # Registry 保底（也需噪声过滤，防止硬编码列表混入统计指数）
        for b in registry_boards:
            if b["code"] not in candidate_codes and not _is_noise_board(b["name"]):
                candidate_codes[b["code"]] = b["name"]

        # === 通道 4（时间线维护，2026-08-31）===
        # 根因修复：板块跌出当日截面候选集 → 不在 analyzed → 状态机跳过 → "蒸发"
        # 从 node2_sector_trends 取前日 actionable 板块，强制并入候选集
        timeline_boards = self._load_prev_actionable_boards()
        timeline_count = 0
        for code, name in timeline_boards:
            if code in candidate_codes:
                continue
            # 噪声过滤：统计指数/行情事件/财务标签等不应参与主线分析
            if _is_noise_board(name):
                continue
            if timeline_count >= self._TIMELINE_SUPPLY_MAX:
                break
            candidate_codes[code] = name
            timeline_count += 1
        if timeline_count > 0:
            logger.info(
                f"[Node 2] 时间线维护通道: 补入 {timeline_count} 个前日 actionable 板块"
            )

        # === 启动供给通道（P2 前置底座 2026-11-05）===
        # 通道 5：全宇宙 5 日分位 + 3/5 日同向 + 无暴跌，**不设数量上限**。
        pct_map: dict[str, float] = {}
        launch_boards, dq = self._discover_launch_boards(all_boards, quick_data, quality)
        pct_map = dq.pop("_r5_pct", {}) or {}
        launch_by_code = {b["code"]: b for b in launch_boards}
        for code, board in launch_by_code.items():
            candidate_codes.setdefault(code, board["name"])
        self._phase_data_quality = dq

        # 构建候选板块列表（动态 frame_group）
        matched: list[dict] = []
        for code, name in candidate_codes.items():
            frame_group = _build_frame_group(name)
            is_from_registry = code in registry_codes
            # 获取该板块的快筛数据（如果有）
            data = quick_data.get(code, {})
            entry = {
                "code": code,
                "name": name,
                "category": "dynamic" if not is_from_registry else "registry",
                "group": frame_group,
                "frame_group": frame_group,
                "change_pct": data.get('change_1d', 0.0),
                "change_3d": data.get('change_3d', 0.0),
                "change_5d": data.get('change_5d', 0.0),
                "up_count": 0,
                "down_count": 0,
                "turnover_rate": 0.0,
            }
            # 全宇宙分位随候选行走：任何通道进来的板块都能判启动，不只通道 5
            entry["r5_pct"] = pct_map.get(code)
            entry["launch_candidate_hint"] = code in launch_by_code
            matched.append(entry)

        dynamic_count = sum(1 for m in matched if m["category"] == "dynamic")
        b_lite_count = len(top_b_lite)
        logger.info(
            f"[Node 2] 候选集: {len(matched)} 个 "
            f"(通道1: {len(top_up_1d) + len(top_down_1d)} + "
            f"B-lite: {b_lite_count} + "
            f"registry: {len(matched) - dynamic_count - timeline_count} + "
            f"时间线: {timeline_count}"
            + (f" + 启动供给: {len(launch_by_code)}" if launch_by_code else "")
            + ")",
        )
        return matched

    def _discover_launch_boards(
        self, all_boards: list[dict], quick_data: dict, quality: DataQuality,
    ) -> tuple[list[dict], dict]:
        """启动供给通道（enabled）：3/5 日同向 + 无暴跌，按涨幅排序取抓取预算。

        2026-11-09 废弃分位阈值（0.80）：分位是拟合型门槛，样本外无可测预测力。
        这里只剩**成本预算**——
        `PHASE_FETCH_BUDGET` 是每日完整 K 线抓取上限，不是信号门槛；真正的
        启动判定在 `_fetch_sector_data` 的结构条件（站上 MA20 + MA20 上行 + r10>0）。
        """
        dq = self._empty_phase_data_quality("enabled")
        dq["quick_universe_count"] = len(all_boards)
        pct_map, pct_dq = self._r5_percentile_map(quick_data, all_boards)
        dq["quick_valid_count"] = pct_dq["quick_valid_count"]
        dq["unavailable_reasons"] = list(pct_dq["unavailable_reasons"])
        dq["_r5_pct"] = pct_map
        if pct_dq["data_status"] != "ok":
            quality.fetch_failed_fields.append("launch_quick_universe")
            logger.warning(
                "[Node 2] 启动供给通道不可用: %s（分母 %d/%d）",
                dq["unavailable_reasons"], pct_dq["quick_valid_count"], len(all_boards),
            )
            return [], dq

        selected: list[dict] = []
        for board in all_boards:
            code = board.get("code")
            data = quick_data.get(code) or {}
            try:
                c3 = float(data.get("change_3d"))
                c5 = float(data.get("change_5d"))
            except (TypeError, ValueError):
                continue
            if c3 <= 0 or c5 <= 0 or data.get("has_crash"):
                continue
            pct = pct_map.get(code)
            selected.append({
                "code": code,
                "name": board.get("name") or code,
                "r5_pct": None if pct is None else round(float(pct), 4),
                "change_3d": c3,
                "change_5d": c5,
                "launch_candidate_hint": True,
            })
        selected.sort(key=lambda x: x["change_5d"], reverse=True)
        selected = selected[:PHASE_FETCH_BUDGET]
        dq["launch_candidates"] = len(selected)
        logger.info(
            "[Node 2] 启动供给通道: %d 个候选（分母 %d，抓取预算 %d，结构门槛在完整 K 线）",
            len(selected), pct_dq["quick_valid_count"], PHASE_FETCH_BUDGET,
        )
        return selected, dq

    def _prefetch_constituent_stats(
        self, sectors_raw: list[dict], prev_trends: dict[str, dict],
    ) -> None:
        """对候选板块批量预取成分股涨跌幅统计，注入 sector_info。

        注入字段：max_stock_change_pct / max_stock_code / pct_stocks_up_gt5
        候选范围：前日 actionable（主线/埋伏/高位降温）+ 今日涨 ≥3%，上限 25 个。
        降级策略：获取失败不注入（D7 回退 today_change 代理、D9 回退宽度代理），
        方向安全：0 = 无过热，不会触发冷启动评分倒挂。
        """
        from src.got.board_aliases import sector_name_variants

        # 1) 筛选候选板块（控制 IO，计划 §4.1 只对 ~20 个板块获取）
        targets: list[dict] = []
        for s in sectors_raw:
            prev = prev_trends.get(s.get("code", "")) or {}
            prev_actionable = prev.get("state") in (
                "active_mainline", "ambush", "high_position_cooling",
            )
            top_gainer = (s.get("change_pct") or 0) >= 3.0
            if prev_actionable or top_gainer:
                targets.append(s)
        if not targets:
            return
        targets = targets[:25]

        # 2) 东财板块排行一次请求，构建名称 → BK 代码映射（含别名双向归一）
        try:
            boards_df = self.fetcher.get_board_constituents("concept", n=300)
        except Exception as e:
            logger.warning(f"[Node 2] 成分股统计预取降级：东财板块排行获取失败 ({e})")
            boards_df = None
        if boards_df is None or boards_df.empty:
            logger.warning("[Node 2] 成分股统计预取降级：东财板块排行为空")
            return
        em_map: dict[str, str] = {}
        for _, row in boards_df.iterrows():
            bname = str(row.get("板块名称", "")).replace("\u0000", "").strip()
            bcode = str(row.get("板块代码", ""))
            if bname and bcode:
                em_map[bname] = bcode

        # 3) 逐板块拉成分股并计算统计（当日缓存）
        ok_cnt = 0
        for s in targets:
            name = str(s.get("name", "")).replace("\u0000", "").strip()
            bk_code = ""
            for variant in sector_name_variants(name):
                if variant in em_map:
                    bk_code = em_map[variant]
                    break
            if not bk_code:
                continue
            stats = self._fetch_board_constituent_stats(bk_code)
            if stats:
                s["max_stock_change_pct"] = stats["max_stock_change_pct"]
                s["max_stock_code"] = stats["max_stock_code"]
                s["pct_stocks_up_gt5"] = stats["pct_stocks_up_gt5"]
                ok_cnt += 1
        logger.info(f"[Node 2] 成分股统计预取: {ok_cnt}/{len(targets)} 个板块成功")

    def _fetch_board_constituent_stats(self, bk_code: str) -> Optional[dict]:
        """拉取东财 BK 板块成分股（按涨幅降序），计算 D7/D9 统计。

        返回 {max_stock_change_pct, max_stock_code, pct_stocks_up_gt5}；失败返回 None。
        注：一页 100 条按涨幅降序，涨 >5% 的票全在头部，计数不受截断影响；
        分母用 API 报告的成分股总数。
        """
        today = date.today()
        cached = self._constituent_cache.get(bk_code)
        if cached and cached[0] == today:
            return cached[1]

        from data_provider.em_rate_limiter import em_get

        url = "https://push2delay.eastmoney.com/api/qt/clist/get"
        params = {
            "pn": "1", "pz": "100", "po": "1", "np": "1",
            "fltt": "2", "invt": "2", "fid": "f3",
            "fs": f"b:{bk_code}+f:!50",
            "fields": "f2,f3,f12,f14",
        }
        try:
            resp = em_get(url, params=params)
            data = resp.json()
            inner = data.get("data") or {}
            diff = inner.get("diff") or []
            total = inner.get("total") or len(diff)
        except Exception as e:
            logger.debug(f"[Node 2] 成分股获取失败 {bk_code}: {e}")
            return None
        if not diff:
            return None

        def _num(v) -> float:
            try:
                return float(v)
            except (TypeError, ValueError):
                return 0.0

        first = diff[0]
        stats = {
            "max_stock_change_pct": _num(first.get("f3")),
            "max_stock_code": str(first.get("f12", "")),
            "pct_stocks_up_gt5": (
                sum(1 for it in diff if _num(it.get("f3")) > 5.0) / total
                if total > 0 else 0.0
            ),
        }
        self._constituent_cache[bk_code] = (today, stats)
        return stats

    @staticmethod
    def _df_to_klines(df: pd.DataFrame, board_name: str) -> list[dict]:
        """将 Manager 返回的 DataFrame 转换为 Node 2 期望的 kline 格式。"""
        klines = []
        for _, row in df.iterrows():
            klines.append({
                "date": str(row.get("date", "")),
                "open": float(row.get("open", 0)),
                "high": float(row.get("high", 0)),
                "low": float(row.get("low", 0)),
                "close": float(row.get("close", 0)),
                "volume": float(row.get("volume", 0)),
                "amount": float(row.get("amount", 0)),
                "name": board_name,
            })
        return klines

    @staticmethod
    def _count_valid_closes(klines: list[dict]) -> int:
        """有效收盘根数（node2.v2 候选宇宙门槛口径）。

        只数 `close` 可转为正数的 bar；缺失/NaN/非法值跳过（不补 0，不插值）。
        """
        count = 0
        for bar in klines or []:
            try:
                value = float(bar.get("close"))
            except (TypeError, ValueError):
                continue
            if value != value or value <= 0:  # NaN / 非正价：无效
                continue
            count += 1
        return count

    @staticmethod
    def _klines_to_df(klines: list[dict]) -> Optional[pd.DataFrame]:
        """K 线列表 → DataFrame。"""
        try:
            df = pd.DataFrame(klines)
            for col in ("open", "close", "high", "low", "volume", "amount"):
                if col in df.columns:
                    df[col] = pd.to_numeric(df[col], errors="coerce")
            return df.dropna(subset=["close", "volume"])
        except Exception as e:
            logger.debug(f"K线转 DataFrame 失败: {e}")
            return None

    async def _track_holdings_sectors(
        self,
        *,
        holdings,
        sectors_raw: list[dict[str, Any]],
        all_raw_metrics: list[dict[str, float]],
        all_scores_today: list[float],
        prev_trends: dict[str, dict],
        market_context: MarketContext,
        quality: DataQuality,
        ths_hot_sectors: dict[str, float],
        market_direction: str,
    ) -> tuple[list[SectorDetail], Optional[dict]]:
        """持仓诉求板块兜底追踪：未被当日候选集覆盖的板块单独补拉并评分。

        设计取舍（为什么不是「把诉求板块塞进候选集」）：
        - 候选集参与截面百分位排名，塞进去会改变**所有**板块的排名分母 → 主线选择漂移。
        - 这里改为「合并截面只取补拉行的排名」：原 analyzed 仍用原排名结果（逐字节不变），
          补拉板块得到与本日全市场同量纲的百分位，可比。
        - 补拉板块不写 node2_sector_trends、不进 strength_lookup/overheat_lookup，
          因此不会影响 Node 6 的段位分类、埋伏池与 Phase 2 选股通道。

        Returns:
            (holdings_details, holdings_coverage)
        """
        wishes: list[str] = []
        for raw_wish in (getattr(holdings, "sector_wishes", None) or []):
            wish = (raw_wish or "").strip()
            if wish and wish not in wishes:
                wishes.append(wish)
        if not wishes:
            return [], None

        from src.got.board_aliases import normalize_sector_name, sector_name_variants

        covered_names: set[str] = set()
        for sector_info in sectors_raw:
            name = (sector_info.get("name") or "").strip()
            if not name:
                continue
            covered_names.add(name)
            covered_names |= sector_name_variants(name)
        covered_norm = {normalize_sector_name(n) for n in covered_names}

        pending = [
            w for w in wishes
            if w not in covered_names and normalize_sector_name(w) not in covered_norm
        ]
        coverage: dict[str, Any] = {
            "wishes": wishes,
            "covered": [w for w in wishes if w not in pending],
            "tracked": [],
            "missing": [],
            "status": "full",
            "note": "",
        }
        if not pending:
            logger.info("[Node 2] 持仓板块诉求 %d 个，全部已被当日候选集覆盖", len(wishes))
            return [], coverage

        # 板块名 → 代码解析（registry 免费先行，不足再拉全量板块列表）
        registry_map: dict[str, str] = {
            b["name"]: b["code"] for b in self._build_registry_boards() if b.get("name")
        }
        wish_codes: dict[str, str] = {}
        unresolved: list[str] = []
        for wish in pending:
            code = self._match_board_code(wish, registry_map)
            if code:
                wish_codes[wish] = code
            else:
                unresolved.append(wish)

        if unresolved:
            all_boards = None
            try:
                all_boards = await asyncio.to_thread(self.fetcher.get_all_concept_boards)
            except Exception as exc:  # noqa: BLE001 — 解析降级不阻断
                logger.warning("[Node 2] 持仓板块名解析降级（全量板块列表不可用）: %s", exc)
            full_map = dict(registry_map)
            for board in (all_boards or []):
                name = (board.get("name") or "").strip()
                code = board.get("code")
                if name and code and name not in full_map:
                    full_map[name] = code
            still_unresolved: list[str] = []
            for wish in unresolved:
                code = self._match_board_code(wish, full_map) if all_boards else None
                if code:
                    wish_codes[wish] = code
                else:
                    still_unresolved.append(wish)
            unresolved = still_unresolved

        if unresolved:
            coverage["missing"].extend(unresolved)
            logger.info("[Node 2] 持仓板块无法解析代码（不造数据，留痕）: %s", unresolved)

        details: list[SectorDetail] = []
        if not wish_codes:
            coverage["status"] = "partial"
            coverage["note"] = "诉求板块均未解析到板块代码"
            return details, coverage

        # 补拉 K 线（与原候选集同一口径：mootdx TCP + 90 日）
        days = _KLINE_LOOKBACK_DAYS
        semaphore = asyncio.Semaphore(_CONCURRENT_FETCHES)

        async def fetch_one(wish: str, code: str) -> Optional[dict[str, Any]]:
            async with semaphore:
                try:
                    kline_df = await asyncio.to_thread(
                        self.fetcher.get_board_kline, code, "concept", days,
                    )
                    if kline_df is None or len(kline_df) < 5:
                        return None
                    change_pct = 0.0
                    if len(kline_df) >= 2:
                        latest_close = float(kline_df.iloc[-1]["close"])
                        prev_close = float(kline_df.iloc[-2]["close"])
                        if prev_close > 0:
                            change_pct = round((latest_close - prev_close) / prev_close * 100, 2)
                    klines = self._df_to_klines(kline_df, wish)
                    if not klines:
                        return None
                    return {
                        "code": code,
                        "name": wish,
                        "category": "holdings",
                        "group": _build_frame_group(wish),
                        "frame_group": _build_frame_group(wish),
                        "change_pct": change_pct,
                        "change_3d": 0.0,
                        "change_5d": 0.0,
                        "up_count": 0,
                        "down_count": 0,
                        "turnover_rate": 0.0,
                        "klines": klines,
                    }
                except Exception as exc:  # noqa: BLE001
                    logger.info("[Node 2] 持仓板块 %s(%s) K线获取失败: %s", wish, code, exc)
                    return None

        pairs = list(wish_codes.items())
        fetched = await asyncio.gather(*(fetch_one(w, c) for w, c in pairs))
        extras: list[dict[str, Any]] = []
        for (wish, _code), info in zip(pairs, fetched):
            if info is None:
                coverage["missing"].append(wish)
            else:
                extras.append(info)

        if not extras:
            coverage["status"] = "partial"
            coverage["note"] = "诉求板块 K 线均拉取失败"
            return details, coverage

        # T-0 涨跌幅（与 _fetch_sector_data 尾部同口径）
        for info in extras:
            klines = info.get("klines", [])
            if len(klines) >= 2:
                today_close = klines[-1].get("close", 0)
                prev_close = klines[-2].get("close", 0)
                if prev_close > 0 and today_close > 0:
                    info["today_change"] = round((today_close - prev_close) / prev_close * 100, 2)

        # 原始指标 + 合并截面排名（只消费补拉行的排名结果）
        extra_raw: list[dict[str, float]] = []
        for info in extras:
            df = self._klines_to_df(info.get("klines", []))
            if df is None or len(df) < 15:
                extra_raw.append({})
                continue
            extra_raw.append(self._calculate_raw_metrics(df, info))

        combined_ranked = self._apply_cross_sectional_ranking(list(all_raw_metrics) + extra_raw)
        base_n = len(all_raw_metrics)
        extra_scores = [
            self._calc_strength_score(ranked_row)
            for ranked_row in combined_ranked[base_n:]
        ]
        scores_for_rrg = list(all_scores_today) + extra_scores

        for idx, info in enumerate(extras):
            ranked_indicators = combined_ranked[base_n + idx] if combined_ranked[base_n + idx] else None
            detail = self._analyze_single_sector(
                info, market_context, quality,
                prev_trend=prev_trends.get(info.get("code", "")),
                ranked_indicators=ranked_indicators,
                ths_hot_sectors=ths_hot_sectors,
                market_direction=market_direction,
                all_scores_today=scores_for_rrg,
            )
            if detail is None:
                coverage["missing"].append(info.get("name", ""))
                continue
            details.append(detail)
            # v2：车道标签由 `_analyze_single_sector` 经 `derive_labels` 直接写入，
            # 补拉板块不需要二次盖章（H1 守卫读 lane_hint + phase）。
            coverage["tracked"].append(detail.name)

        if coverage["missing"]:
            coverage["status"] = "partial"
            coverage["note"] = (
                f"补拉 {len(extras)} 个持仓板块，"
                f"{len(coverage['missing'])} 个未取到有效数据（不造数据）"
            )
        logger.info(
            "[Node 2] 持仓板块兜底追踪: 诉求 %d / 已覆盖 %d / 补拉 %d / 缺失 %d",
            len(wishes), len(coverage["covered"]), len(details), len(coverage["missing"]),
        )
        return details, coverage

    async def _fetch_ths_hot_sectors(self, as_of: Optional[date] = None) -> dict[str, float]:
        """获取同花顺板块热度排行，返回 {板块名: 热度值} 字典。

        作为板块强度评分的辅助维度：高热度板块获得情绪加成。
        旁路：按日写入板块热度历史（含排名/连续天数/热度环比），失败 fail-open。
        降级：采集失败返回空字典（不影响主流程）。
        """
        try:
            from src.services.ths_hot_list import fetch_hot_sectors

            sectors = await asyncio.to_thread(fetch_hot_sectors, top_n=30)
            if not sectors:
                logger.warning("[Node 2] 同花顺板块热度: 0 条")
                return {}

            # 转为 {板块名: 热度值} 字典
            hot_map = {s["name"]: s["rate"] for s in sectors if s.get("name")}
            logger.info("[Node 2] 同花顺板块热度: %d 条", len(hot_map))
        except Exception as exc:
            logger.warning("[Node 2] 同花顺板块热度采集失败: %s", exc)
            return {}

        # 历史快照旁路：任何异常都不影响 raw hot_map 返回
        try:
            day = as_of or date.today()
            history = load_ths_hot_sector_history()
            _snapshot, updated_history = build_ths_hot_sector_snapshot(
                sectors, day, history=history,
            )
            save_ths_hot_sector_history(updated_history)
        except Exception as exc:  # noqa: BLE001 — 历史旁路 fail-open
            logger.warning("[Node 2] 同花顺板块热度历史快照失败（fail-open）: %s", exc)
        return hot_map

    @staticmethod
    def _match_board_code(name: str, name_to_code: dict[str, str]) -> Optional[str]:
        """板块名 → 板块代码：精确 → 别名变体 → 归一化 → 受控子串（≥3 字且唯一）。

        与 Phase 2 `_match_sector` 同思路但更保守：子串匹配命中多个即放弃，
        宁可留痕 missing 也不猜（持仓供数不允许造数据）。
        """
        if not name or not name_to_code:
            return None
        from src.got.board_aliases import normalize_sector_name, sector_name_variants

        if name in name_to_code:
            return name_to_code[name]
        for variant in sector_name_variants(name):
            if variant in name_to_code:
                return name_to_code[variant]
        canon = normalize_sector_name(name)
        for key, code in name_to_code.items():
            if normalize_sector_name(key) == canon:
                return code
        if len(name) < 3:
            return None
        hits = [
            code for key, code in name_to_code.items()
            if (name in key or key in name)
        ]
        if len(hits) == 1:
            return hits[0]
        return None

    def _build_registry_boards(self) -> list[dict[str, Any]]:
        """从 TDX_BOARD_REGISTRY 构建基础板块列表。"""
        boards_by_cat = get_boards_by_category()
        matched: list[dict] = []
        for cat_name, boards in boards_by_cat.items():
            for board in boards:
                matched.append({
                    "code": board["code"],
                    "name": board["name"],
                    "category": cat_name,
                    "group": _CATEGORY_GROUP.get(cat_name, cat_name),
                    "frame_group": _FRAME_GROUP.get(cat_name, cat_name),
                    "change_pct": 0.0,
                    "up_count": 0,
                    "down_count": 0,
                    "turnover_rate": 0.0,
                })
        return matched

    @staticmethod
    def _limit_up_pct_for_code(stock_code: str) -> float:
        """按个股代码前缀确定涨停口径：主板 10 / 创业板·科创板 20 / 北交所 30。

        复用 stock_screener.py 轮次 0 _is_limit_up 的前缀判断模式（计划 §3.1）。
        """
        code = str(stock_code or "")
        if code.startswith(("300", "301", "688", "689")):
            return 20.0
        if code.startswith(("920", "43", "83", "87")):  # 北交所
            return 30.0
        return 10.0

    @staticmethod
    def _compute_vol20(df) -> Optional[float]:
        """20 日收益波动率（日收益标准差，P1 的 vol20 原值）。

        与 `scripts/search_node2_launch_params.py` 的 `vol20` 同口径
        （近 20 个日收益的标准差，ddof=0）。不足 21 根 K 线返回 None，
        不伪造波动率——None 的板块不参与截面分位、不启动。
        """
        if df is None or len(df) < 21:
            return None
        rets = df["close"].astype(float).pct_change().dropna().tail(20)
        return float(rets.std()) if len(rets) >= 20 else None

    @staticmethod
    def _r5_percentile_map(
        quick_data: dict, all_boards: list[dict],
    ) -> tuple[dict[str, float], dict]:
        """全宇宙 5 日涨幅分位（与 launch 通道 pct5 同口径）。

        分母 = 本次 `get_board_quick_change` 成功返回且 `change_5d` 可用的全部非噪声概念板块。
        分母 <50 或缺失比例 >20% → 返回空映射 + `data_status="unavailable"`，不伪造分位。
        """
        values: dict[str, float] = {}
        total = len(all_boards)
        for board in all_boards:
            code = board.get("code")
            data = quick_data.get(code) or {}
            raw = data.get("change_5d")
            if raw is None:
                continue
            try:
                values[code] = float(raw)
            except (TypeError, ValueError):
                continue
        dq = {
            "quick_universe_count": total,
            "quick_valid_count": len(values),
            "data_status": "ok",
            "unavailable_reasons": [],
        }
        if len(values) < _LAUNCH_UNIVERSE_MIN:
            dq["data_status"] = "unavailable"
            dq["unavailable_reasons"].append("quick_universe_below_min")
            return {}, dq
        missing_ratio = 1.0 - len(values) / max(total, 1)
        if missing_ratio > _LAUNCH_MISSING_MAX_RATIO:
            dq["data_status"] = "unavailable"
            dq["unavailable_reasons"].append("quick_missing_ratio_exceeded")
            return {}, dq
        ordered = sorted(values.values())
        n = len(ordered)
        pct_map = {code: bisect.bisect_right(ordered, v) / n for code, v in values.items()}
        return pct_map, dq

    @staticmethod
    def _build_trading_calendar(start: date, end: date) -> list[date]:
        """构造 [start, end] 的 A 股交易日序列（一次构造，全板块复用）。"""
        from src.core.trading_calendar import is_market_open

        days: list[date] = []
        cur = start
        while cur <= end:
            try:
                if is_market_open("cn", cur):
                    days.append(cur)
            except Exception:  # noqa: BLE001 — 日历失败 fail-open，不阻断主链
                days.append(cur)
            cur += timedelta(days=1)
        return days

    def _ensure_lifecycle_calendar(self, anchors: list[Optional[date]], trade_date: date) -> list[date]:
        """确保日历覆盖「最早锚日 .. trade_date」；一次构造后整轮复用。

        不逐板块扫描日历：锚日集合在加载趋势时已全部已知。
        """
        if self._lifecycle_calendar is not None:
            return self._lifecycle_calendar
        start = trade_date - timedelta(days=_LIFECYCLE_CAL_LOOKBACK_DAYS)
        for anchor in anchors:
            if anchor is not None and anchor < start:
                start = anchor - timedelta(days=7)
        self._lifecycle_calendar = self._build_trading_calendar(start, trade_date)
        return self._lifecycle_calendar

    @staticmethod
    def _empty_phase_data_quality(mode: str) -> dict:
        """启动供给通道质量骨架（legacy 只写 mode=legacy 零计数）。"""
        return {
            "mode": mode,
            "quick_universe_count": 0,
            "quick_valid_count": 0,
            "launch_candidates": 0,
            "launch_after_kline": 0,
            "unavailable_reasons": [],
        }
