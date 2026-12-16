"""Node 2 持久化（node2.v2）：node2_sector_trends 读写、车道/波次计数器、标定埋点。

v2 口径：
- 趋势行以 **`lane_hint`** 为主键语义（`state` 列停止写入，历史行只读）。
- `dwell_days` = 同一 `lane_hint` 连续天数；`mainline_days` = 主线族
  （mainline/launch/cooling/exhausted）连续天数；`ambush_days` = ambush 车道连续天数。
- `exit_pressure_days` 随状态机退役不再计算（列保留历史值）。
- 连续相位（`lifecycle_*`）继续全量落盘，是 anchor/年龄的唯一跨日来源。
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Optional

from src.got.node2.constants import (
    MAINLINE_FAMILY_STATES,
    WAVE_GAP_MIN_DAYS,
    decide_wave_days,
)
from src.got.schemas import SectorDetail
from src.got.sector_lifecycle import (
    LifecycleEvidence,
    LifecycleState,
    dormant_state,
    map_lifecycle_phase,
    transition_lifecycle,
)
from src.storage import DatabaseManager, Node2SectorTrendRecord

logger = logging.getLogger(__name__)

# 前日 actionable 车道（供给通道：前日在这几条车道 → 今日仍优先拉取，防「蒸发」）
ACTIONABLE_LANES = ("mainline", "launch", "ambush", "cooling")

# 波次锚点车道（出框前平台 = 最近一次主线族日）
ANCHOR_LANES = ("mainline", "launch")

# 降温车道（波次回归判定的前日侧）
COOLING_LANES = ("cooling", "exhausted")


class PersistenceMixin:
    """Node 2 持久化：node2_sector_trends 读写、车道/波次计数器、标定埋点。"""

    def _load_prev_actionable_boards(
        self, as_of: Optional[date] = None,
    ) -> list[tuple[str, str]]:
        """通道 4：从 node2_sector_trends 加载前日 actionable 板块（code, name）。

        板块跌出当日截面候选集 → 不在 analyzed → 无当日记录；此清单保证前日
        处于 actionable 车道的板块仍被 `_discover_boards` 拉回候选（防「蒸发」）。
        as_of: 业务日（缺省 = date.today()）。
        """
        result: list[tuple[str, str]] = []
        try:
            db = DatabaseManager()
            today = as_of or date.today()
            with db.get_session() as session:
                records = (
                    session.query(Node2SectorTrendRecord)
                    .filter(
                        Node2SectorTrendRecord.tracking_date < today,
                        Node2SectorTrendRecord.lane_hint.in_(ACTIONABLE_LANES),
                    )
                    .order_by(
                        Node2SectorTrendRecord.sector_code,
                        Node2SectorTrendRecord.tracking_date.desc(),
                    )
                    .all()
                )
                seen_codes: set[str] = set()
                for rec in records:
                    if rec.sector_code in seen_codes:
                        continue
                    seen_codes.add(rec.sector_code)
                    result.append((rec.sector_code, rec.sector_name))
        except Exception as exc:
            logger.warning("[Node 2] 时间线维护通道加载失败: %s", exc)
        return result

    def _load_all_sector_trends(
        self, sectors_raw: list[dict], as_of: Optional[date] = None,
    ) -> dict[str, dict]:
        """批量加载所有板块的前日趋势记录（分析前调用一次）。

        as_of: 业务日（缺省 = date.today()）。

        Returns:
            {sector_code: {strength_trajectory, trend_direction, lane_hint, dwell_days,
                           rrg_ratio_ema, rrg_momentum_ema, lifecycle_*, ...}}
        """
        result: dict[str, dict] = {}
        try:
            db = DatabaseManager()
            today = as_of or date.today()
            with db.get_session() as session:
                for sector_info in sectors_raw:
                    code = sector_info["code"]
                    history = session.query(Node2SectorTrendRecord).filter(
                        Node2SectorTrendRecord.sector_code == code,
                        Node2SectorTrendRecord.tracking_date < today,
                    ).order_by(
                        Node2SectorTrendRecord.tracking_date.desc()
                    ).limit(7).all()

                    if not history:
                        continue

                    latest = history[0]
                    trajectory = [h.strength_score for h in reversed(history)]
                    momentum_traj = [
                        getattr(h, "rrg_momentum_ema", None)
                        for h in reversed(history)
                    ]
                    result[code] = {
                        "sector_code": code,
                        "sector_name": latest.sector_name,
                        "strength_trajectory": trajectory,
                        "trend_direction": latest.trend_direction,
                        "mainline_days": latest.mainline_days or 0,
                        "ambush_days": latest.ambush_days or 0,
                        "unified_signal": latest.unified_signal,
                        "lifecycle_phase": latest.lifecycle_phase,
                        # v2：车道（旧库缺列时回退历史 state 值，只作连续性输入）
                        "lane_hint": getattr(latest, "lane_hint", None),
                        "state": getattr(latest, "state", None),
                        "dwell_days": int(getattr(latest, "dwell_days", 0) or 0),
                        "rrg_ratio_ema": getattr(latest, "rrg_ratio_ema", None),
                        "rrg_momentum_ema": getattr(latest, "rrg_momentum_ema", None),
                        "momentum_trajectory": momentum_traj,
                        # 波次起始日（连续相位首次 bootstrap 的年龄来源）
                        "wave_start_date": getattr(latest, "wave_start_date", None),
                        # ── 连续相位（2026-11-05）：三者齐备才算「已有新相位历史」──
                        "lifecycle_continuous_phase": getattr(latest, "lifecycle_continuous_phase", None),
                        "lifecycle_anchor_date": getattr(latest, "lifecycle_anchor_date", None),
                        "lifecycle_phase_age": getattr(latest, "lifecycle_phase_age", None),
                        "lifecycle_phase_dwell": getattr(latest, "lifecycle_phase_dwell", None),
                        "lifecycle_healthy_days": getattr(latest, "lifecycle_healthy_days", None),
                        "lifecycle_weak_days": getattr(latest, "lifecycle_weak_days", None),
                        "lifecycle_peak_close": getattr(latest, "lifecycle_peak_close", None),
                        "lifecycle_last_observation_date": getattr(
                            latest, "lifecycle_last_observation_date", None,
                        ),
                        "lifecycle_transition_reason": getattr(latest, "lifecycle_transition_reason", None),
                        "lifecycle_data_status": getattr(latest, "lifecycle_data_status", None),
                        "lifecycle_time_weight": getattr(latest, "lifecycle_time_weight", None),
                        "accumulation_score": getattr(latest, "accumulation_score", None),
                    }

            if result:
                logger.info("[Node 2] 加载 %d 个板块的前日趋势", len(result))
        except Exception as e:
            logger.warning("[Node 2] 批量加载板块趋势失败（首次运行？）: %s", e)

        return result

    @staticmethod
    def _prev_lane(record) -> Optional[str]:
        """历史行的车道（v2 列；旧行回退 state 字符串）。"""
        return getattr(record, "lane_hint", None) or getattr(record, "state", None)

    @classmethod
    def _load_prev_state(
        cls, session, sector_code: str, as_of: Optional[date] = None,
    ) -> tuple[Optional[str], int]:
        """读取板块前一日车道与驻留天数（dwell 记忆源）。

        as_of: 业务日（缺省 = date.today()）。

        Returns:
            (prev_lane, prev_dwell_days)。无历史或旧库缺列时返回 (None, 0)。
        """
        cutoff = as_of or date.today()
        rec = (
            session.query(Node2SectorTrendRecord)
            .filter(
                Node2SectorTrendRecord.sector_code == sector_code,
                Node2SectorTrendRecord.tracking_date < cutoff,
            )
            .order_by(Node2SectorTrendRecord.tracking_date.desc())
            .first()
        )
        if rec is None:
            return None, 0
        return cls._prev_lane(rec), int(getattr(rec, "dwell_days", 0) or 0)

    def _save_sector_trends(
        self,
        sectors: list[SectorDetail],
        lifecycle_override: Optional[dict[str, LifecycleState]] = None,
        as_of: Optional[date] = None,
        bar_complete: bool = True,
    ) -> None:
        """保存板块趋势到 SQLite，支持跨日追踪。

        写入内容：
        - strength_score 日度轨迹（7 天）
        - `lane_hint` 与车道驻留天数（dwell_days）
        - RRG 3日EMA 平滑值（rrg_ratio_ema / rrg_momentum_ema）—— 次日 RRG 前值
        - 连续相位（lifecycle_*）：anchor/age/dwell/peak 全量落盘，
          临时 neutral 也保留 anchor（override 含 dormant），次日可继承

        `lifecycle_override`：传入**全量**原始相位（含未路由板块）。存在但 code 缺失时
        写 dormant/unknown，**不 fallback 到 sector.lifecycle**。
        as_of: 业务日（缺省 = date.today()）。
        bar_complete: 当日 bar 完整性；缺档补写行本身无 K 线，固定按缺失 bar 处理。
        """
        if not sectors:
            return

        try:
            db = DatabaseManager()
            today = as_of or date.today()
            wave_rows: list[dict] = []

            with db.get_session() as session:
                for sector in sectors:
                    # ── 写入侧 NUL 剥离（v3.5 S1：防止幽灵行污染）──
                    sector_name_clean = sector.name.strip().strip('\x00') if sector.name else ""
                    lane = sector.lane_hint or "neutral"
                    trend_data = self._calc_strength_trend(
                        session, sector.code, sector.strength_score, as_of=today,
                    )

                    is_mainline = lane in MAINLINE_FAMILY_STATES
                    mainline_days = self._calc_mainline_days(
                        session, sector.code, is_mainline, as_of=today,
                    )
                    ambush_days = self._calc_ambush_days(
                        session, sector.code, lane == "ambush", as_of=today,
                    )
                    wave_days, wave_start_date, wave_peak_strength = self._calc_wave_days(
                        session, sector.code, lane, sector.strength_score, today,
                    )

                    # 驻留天数：同车道累加、跨车道归 1
                    prev_lane, prev_dwell = self._load_prev_state(
                        session, sector.code, as_of=today,
                    )
                    dwell_days = (prev_dwell + 1) if prev_lane == lane else 1

                    rrg_ratio_ema = sector.rrg.rs_ratio if sector.rrg else None
                    rrg_momentum_ema = sector.rrg.rs_momentum if sector.rrg else None

                    # 回填到 SectorDetail（v2 只剩轨迹/趋势两个落盘字段）
                    sector.strength_trajectory = trend_data["trajectory"]
                    sector.trend_direction = trend_data["trend_direction"]

                    # ── 连续相位列（一次写全）──
                    if lifecycle_override is not None:
                        lc_state = lifecycle_override.get(sector.code)
                        if lc_state is None:
                            lc_state = dormant_state(data_status="unknown")
                        lc_fields = self._lifecycle_db_fields(
                            lc_state, map_lifecycle_phase(lc_state.phase),
                        )
                    else:
                        lc_fields = self._lifecycle_db_fields(None, None)
                    # 吸筹分（v2 载于 indicators）：DB 列供次日冷启动 warmup 连续计数
                    lc_fields["accumulation_score"] = (sector.indicators or {}).get(
                        "accumulation_score",
                    )

                    db_record = session.query(Node2SectorTrendRecord).filter_by(
                        sector_code=sector.code,
                        tracking_date=today,
                    ).first()

                    if db_record:
                        db_record.lane_hint = lane
                        db_record.dwell_days = dwell_days
                        db_record.rrg_ratio_ema = rrg_ratio_ema
                        db_record.rrg_momentum_ema = rrg_momentum_ema
                        db_record.unified_signal = lane
                        db_record.strength_score = sector.strength_score
                        db_record.is_mainline = is_mainline
                        db_record.mainline_days = mainline_days
                        db_record.ambush_days = ambush_days
                        db_record.wave_days = wave_days
                        db_record.wave_start_date = wave_start_date
                        db_record.wave_peak_strength = wave_peak_strength
                        db_record.set_strength_trajectory(trend_data["trajectory"])
                        db_record.trend_direction = trend_data["trend_direction"]
                        for _col, _val in lc_fields.items():
                            setattr(db_record, _col, _val)
                    else:
                        db_record = Node2SectorTrendRecord(
                            sector_code=sector.code,
                            sector_name=sector_name_clean,
                            tracking_date=today,
                            lane_hint=lane,
                            dwell_days=dwell_days,
                            rrg_ratio_ema=rrg_ratio_ema,
                            rrg_momentum_ema=rrg_momentum_ema,
                            unified_signal=lane,
                            strength_score=sector.strength_score,
                            is_mainline=is_mainline,
                            mainline_days=mainline_days,
                            ambush_days=ambush_days,
                            trend_direction=trend_data["trend_direction"],
                            wave_days=wave_days,
                            wave_start_date=wave_start_date,
                            wave_peak_strength=wave_peak_strength,
                            **lc_fields,
                        )
                        db_record.set_strength_trajectory(trend_data["trajectory"])
                        session.add(db_record)

                    if lane in MAINLINE_FAMILY_STATES:
                        wave_rows.append({
                            "sector_code": sector.code,
                            "sector_name": sector_name_clean,
                            "lane_hint": lane,
                            "wave_days": wave_days,
                            "strength": sector.strength_score,
                            "wave_peak": wave_peak_strength,
                        })

                # ── 缺档前行动板块补写（只保连续性，不做驱逐/熄灭）──
                # 目的：前日 actionable 但今日无 K 线的板块，次日仍需有跨日行可继承
                # （`_load_prev_actionable_boards` 的供给通道）。v1 的 exit_pressure
                # 驱逐/熄灭分支随状态机退役删除。
                saved_codes = {s.code for s in sectors}
                gap_count = 0
                for code, name in self._load_prev_actionable_boards(as_of=today):
                    if code in saved_codes:
                        continue
                    existing_today = (
                        session.query(Node2SectorTrendRecord)
                        .filter_by(sector_code=code, tracking_date=today)
                        .first()
                    )
                    if existing_today is not None:
                        continue
                    prev_rec = (
                        session.query(Node2SectorTrendRecord)
                        .filter(
                            Node2SectorTrendRecord.sector_code == code,
                            Node2SectorTrendRecord.tracking_date < today,
                        )
                        .order_by(Node2SectorTrendRecord.tracking_date.desc())
                        .first()
                    )
                    if prev_rec is None:
                        continue
                    prev_lane_val = self._prev_lane(prev_rec) or "neutral"
                    name_clean = name.strip().strip('\x00') if name else ""
                    # 缺档只推进日历年龄（bar_complete=False），保持 phase/anchor/peak
                    gap_lc = transition_lifecycle(
                        self._lifecycle_state_from_record(prev_rec),
                        LifecycleEvidence(trade_date=today, bar_complete=False),
                        self._lifecycle_calendar or [today],
                    )
                    gap_lc_fields = self._lifecycle_db_fields(
                        gap_lc, map_lifecycle_phase(gap_lc.phase),
                    )
                    session.add(Node2SectorTrendRecord(
                        sector_code=code,
                        sector_name=name_clean,
                        tracking_date=today,
                        lane_hint=prev_lane_val,
                        dwell_days=int(getattr(prev_rec, "dwell_days", 0) or 0) + 1,
                        rrg_ratio_ema=getattr(prev_rec, "rrg_ratio_ema", None),
                        rrg_momentum_ema=getattr(prev_rec, "rrg_momentum_ema", None),
                        unified_signal=prev_lane_val,
                        strength_score=getattr(prev_rec, "strength_score", 0),
                        is_mainline=prev_lane_val in MAINLINE_FAMILY_STATES,
                        mainline_days=(
                            int(getattr(prev_rec, "mainline_days", 0) or 0) + 1
                            if prev_lane_val in MAINLINE_FAMILY_STATES else 0
                        ),
                        ambush_days=getattr(prev_rec, "ambush_days", 0),
                        trend_direction=getattr(prev_rec, "trend_direction", None),
                        **gap_lc_fields,
                    ))
                    gap_count += 1
                if gap_count > 0:
                    logger.info(
                        "[Node 2] 缺档板块补写: %d 个前日 actionable 板块（K线获取失败，仅保连续性）",
                        gap_count,
                    )

                session.commit()

            # ── 波次校准埋点（次日补齐涨跌幅，供 S5 校准脚本消费）──
            self._write_wave_calibration(wave_rows, today)

            logger.info("[Node 2] 板块趋势持久化完成: %d 个板块", len(sectors))

        except Exception as e:
            logger.error("[Node 2] 板块趋势持久化失败: %s", e, exc_info=True)

    def _write_wave_calibration(self, rows: list[dict], today: date) -> None:
        """写入波次校准埋点到 JSONL（v3.5 S2）。

        格式：每行 {date, sector_code, sector_name, lane_hint, wave_days, strength, wave_peak}
        埋点保留作历史回放/人工对表；配套校准脚本已随波次折扣系数退役删除
        （`_wave_coeff` 无调用点，2026-11-18），不再有自动消费方。
        """
        import json
        from pathlib import Path

        if not rows:
            return

        try:
            project_root = Path(__file__).resolve().parent.parent.parent.parent
            calibration_path = project_root / "data" / "wave_calibration.jsonl"
            calibration_path.parent.mkdir(parents=True, exist_ok=True)

            # 同日重跑幂等：先剔除当日旧样本，再以本次运行结果为准重写；
            # 损坏行（无法解析）原样保留交人工处理。
            today_str = today.isoformat()
            kept_lines: list[str] = []
            if calibration_path.exists():
                with open(calibration_path, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.rstrip("\n")
                        if not line.strip():
                            continue
                        try:
                            if json.loads(line).get("date") == today_str:
                                continue
                        except (json.JSONDecodeError, AttributeError):
                            pass
                        kept_lines.append(line)

            new_lines = []
            for row in rows:
                record = {
                    "date": today_str,
                    **row,
                }
                new_lines.append(json.dumps(record, ensure_ascii=False))

            with open(calibration_path, "w", encoding="utf-8") as f:
                for line in kept_lines + new_lines:
                    f.write(line + "\n")

            logger.debug(
                "[Node 2] 波次校准埋点: %d 条主线族板块 → %s",
                len(rows), calibration_path,
            )
        except Exception as e:
            logger.warning("[Node 2] 波次校准埋点写入失败（不阻塞主流程）: %s", e)

    def _calc_strength_trend(
        self, session, sector_code: str, current_strength: float,
        as_of: Optional[date] = None,
    ) -> dict:
        """计算强度趋势（最近 7 天）。"""
        # A-P0-5: 排除当天记录，避免同日重跑重复追加 trajectory
        cutoff = as_of or date.today()
        history = session.query(Node2SectorTrendRecord).filter(
            Node2SectorTrendRecord.sector_code == sector_code,
            Node2SectorTrendRecord.tracking_date < cutoff,
        ).order_by(Node2SectorTrendRecord.tracking_date.desc()).limit(7).all()

        trajectory = [h.strength_score for h in reversed(history)] + [current_strength]

        if len(trajectory) >= 3:
            recent_change = trajectory[-1] - trajectory[-3]
            trend = "increasing" if recent_change > 0.05 else \
                    "decreasing" if recent_change < -0.05 else "stable"
        else:
            trend = "stable"

        return {
            "trajectory": trajectory,
            "trend_direction": trend,
            "days_tracked": len(trajectory),
        }

    def _calc_mainline_days(
        self, session, sector_code: str, is_currently_mainline: bool,
        as_of: Optional[date] = None,
    ) -> int:
        """计算连续主线族天数（mainline/launch/cooling/exhausted）。"""
        if not is_currently_mainline:
            return 0

        cutoff = as_of or date.today()
        history = session.query(Node2SectorTrendRecord).filter(
            Node2SectorTrendRecord.sector_code == sector_code,
            Node2SectorTrendRecord.tracking_date < cutoff,
        ).order_by(Node2SectorTrendRecord.tracking_date.desc()).all()

        days = 0
        for record in history:
            if record.is_mainline:
                days += 1
            else:
                break
        return days + 1  # +1 for today

    def _calc_ambush_days(
        self, session, sector_code: str, is_currently_ambush: bool,
        as_of: Optional[date] = None,
    ) -> int:
        """计算连续埋伏车道天数。"""
        if not is_currently_ambush:
            return 0

        cutoff = as_of or date.today()
        history = session.query(Node2SectorTrendRecord).filter(
            Node2SectorTrendRecord.sector_code == sector_code,
            Node2SectorTrendRecord.tracking_date < cutoff,
        ).order_by(Node2SectorTrendRecord.tracking_date.desc()).all()

        days = 0
        for record in history:
            if record.ambush_days and record.ambush_days > 0:
                days = record.ambush_days
                break
            if self._prev_lane(record) == "ambush":
                days += 1
            else:
                break
        return days + 1  # +1 for today

    def _calc_wave_days(
        self,
        session,
        sector_code: str,
        current_lane: str,
        current_strength: float,
        today: date,
    ) -> tuple[int, Optional[date], float]:
        """计算波次计数器（v3.5 S2：以回撤结构判波；v2 车道口径）。

        判定语义全部委托模块级 `decide_wave_days`（与回填脚本共用，禁止分叉实现）。
        本方法只负责两段式取数：
        1) 最近一条历史记录（prev）；
        2) 仅当 prev 为 cooling/exhausted 且今日回归主线族时，
           追查出框前锚点（最近主线族日）与锚点至今的间隙记录（按交易日计）。
        """
        prev_record = (
            session.query(Node2SectorTrendRecord)
            .filter(
                Node2SectorTrendRecord.sector_code == sector_code,
                Node2SectorTrendRecord.tracking_date < today,
            )
            .order_by(Node2SectorTrendRecord.tracking_date.desc())
            .first()
        )

        anchor_record = None
        gap_records: list = []
        if (
            prev_record is not None
            and current_lane in ANCHOR_LANES
            and self._prev_lane(prev_record) in COOLING_LANES
        ):
            anchor_record = (
                session.query(Node2SectorTrendRecord)
                .filter(
                    Node2SectorTrendRecord.sector_code == sector_code,
                    Node2SectorTrendRecord.lane_hint.in_(ANCHOR_LANES),
                    Node2SectorTrendRecord.tracking_date < today,
                )
                .order_by(Node2SectorTrendRecord.tracking_date.desc())
                .first()
            )
            if anchor_record is not None:
                gap_records = (
                    session.query(Node2SectorTrendRecord)
                    .filter(
                        Node2SectorTrendRecord.sector_code == sector_code,
                        Node2SectorTrendRecord.tracking_date > anchor_record.tracking_date,
                        Node2SectorTrendRecord.tracking_date < today,
                    )
                    .all()
                )

        wave_days, wave_start, wave_peak = decide_wave_days(
            current_lane, current_strength, today,
            prev_record, anchor_record, gap_records,
        )

        # 深 V/浅回撤观察埋点：多日间隙但冻结继承（回撤不足 10 分）→ 留日志供复盘（读法 A）
        if (
            anchor_record is not None
            and len(gap_records) >= WAVE_GAP_MIN_DAYS
            and wave_days > 1
        ):
            logger.info(
                "[Node 2] 波次深V观察 %s: 间隙 %d 日未重置（冻结 wave_days=%d，锚点 %s）",
                sector_code, len(gap_records), wave_days, anchor_record.tracking_date,
            )

        return wave_days, wave_start, wave_peak
