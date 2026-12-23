"""
催化剂日历构建器

板块级前瞻日历：财报/解禁/宏观（规则映射）+ 叙事型催化（LLM 增强）+ 全球→A股映射。
输出 CatalystCalendar，嵌入 NewsContext 供 Node 6 埋伏通道消费。

刷新节奏：每 5 交易日全量重建 + 每交易日增量更新。
"""

import asyncio
import hashlib
import json
import logging
import os
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from src.got.schemas import CatalystEvent, CatalystCalendar, NewsEvent
from src.got.node4.normalization import (
    infer_source_type as _infer_source_type,
    normalize_title as _normalize_match_title,
)
from src.got.catalyst_config import (
    GLOBAL_TO_A_SHARE_MAP,
    CATALYST_WINDOW_DAYS,
    CATALYST_DRIFT_TAIL_TRADE_DAYS,
    CATALYST_CONFIDENCE_GATE,
    CATALYST_FULL_REFRESH_INTERVAL,
    IMPACT_WEIGHT,
    MACRO_CALENDAR_RULES,
    CATALYST_SOURCE_TIER,
    CATALYST_TIER_DEFAULT,
    GOT_MACRO_FANOUT_ENABLED,
    MACRO_FANOUT_LEGACY_BOARDS,
    GOT_MACRO_CALENDAR_ENABLED,
    GOT_NARRATIVE_FERMENTING_INPUT,
    FERMENTING_INPUT_MAX,
    FERMENTING_RECENCY_DAYS,
    FERMENTING_MIN_TITLE_LEN,
)
from src.got.board_aliases import normalize_sector_name as _normalize_sector_name
from src.got.global_events_manual import active_manual_events

logger = logging.getLogger(__name__)

# 日期确定型事件类型（2026-10-22）：这类映射必须有 anchor_keywords（财报/会议/数据语义），
# 否则公司名/实体裸命中会伪造事件日期（实测：三星 8nm 工艺新闻被映射成 SK 海力士财报，
# source_news 是工艺新闻、标题却是「财报及 HBM 指引」）。产物/大宗/地缘型事件本身即突发，
# 无确定日期可伪造，允许无锚定词。
_ANCHOR_REQUIRED_EVENT_TYPES = ("earnings", "policy", "data", "macro")
# fail-closed 跳过只提示一次（静态配置，进程内不重复刷日志）
_WARNED_UNANCHORED_MAPS: Set[int] = set()


# =============================================================================
# 工具函数
# =============================================================================

def resolve_macro_fanout_sectors(
    raw_sectors: List[str],
    concept_set: Set[str],
    *,
    fanout_enabled: bool,
    normalize=_normalize_sector_name,
) -> List[str]:
    """宏观扇出目标解析（归一 + 门控）——纯函数，供 _full_build 与单测复用。

    1. 每个扇出名先过 normalize（唯一归一入口，防第二套口径）。
    2. 仅保留命中 concept_set 的名称。
    3. fanout_enabled=False 时只保留 MACRO_FANOUT_LEGACY_BOARDS（行为同项一前）；
       True 时保留全部命中项（启用资源/周期/消费类扩扇出）。
    去重保序返回。
    """
    out: List[str] = []
    for raw in raw_sectors:
        sector = normalize(raw)
        if sector not in concept_set:
            continue
        if not fanout_enabled and sector not in MACRO_FANOUT_LEGACY_BOARDS:
            continue
        out.append(sector)
    return list(dict.fromkeys(out))


def _flatten_concept_universe() -> Set[str]:
    """展开 CONCEPT_UNIVERSE 为板块名集合（用于匹配过滤）"""
    from src.got.nodes.sector_analysis import CONCEPT_UNIVERSE
    names = set()
    for subcats in CONCEPT_UNIVERSE.values():
        for board_list in subcats.values():
            names.update(board_list)
    # 增加 Node 2 板块名别名（东财板块名 vs CONCEPT_UNIVERSE 命名差异）
    # Node 2 使用东财原始板块名（如"半导体"），CONCEPT_UNIVERSE 中可能是"半导体概念"
    # 双向映射：两个名字都加入集合，确保任一方都能匹配
    aliases = {
        "半导体概念": "半导体", "芯片概念": "芯片",
        "PCB概念": "PCB", "CPO概念": "CPO",
        "EDA概念": "EDA", "OLED概念": "OLED",
        "算力概念": "算力", "液冷概念": "液冷",
        "数据中心概念": "数据中心",
        # A-2 (2026-10-11)：TDX 候选名 ↔ 东财/THS 板名双向别名（词表命中率 27/35 缺失 → <10）。
        # Node 4 事件提取/叙事 LLM 会输出 TDX 侧候选名，闸门需双向可命中。
        "有色": "有色金属",
        "煤炭": "煤炭概念", "焦炭加工": "焦炭",
        "乳制品": "乳业",
        "港口": "港口航运", "航运": "航运概念", "运输服务": "港口航运",
        "电信运营": "通信服务",
        "影视音像": "影视院线", "传媒娱乐": "文化传媒",
        "人形机器": "人形机器人",
        "折叠屏": "柔性屏",
        "动力电池": "动力电池回收",
        "水力发电": "电力", "水务": "水利",
        "旅游服务": "旅游", "酿酒": "白酒", "软饮料": "饮料制造", "超市连锁": "零售",
        "电气设备": "电网设备",
        "农用机械": "农机", "机床制造": "工业母机",
        "专用机械": "专用设备", "通用机械": "通用设备",
        "生物制药": "生物制品", "免疫治疗": "细胞免疫治疗",
        "铁路": "高铁", "综合类": "综合",
        "汽车服务": "汽车服务及其他", "医药": "中药",
    }
    # 双向：原集合有"半导体概念"→加"半导体"；若有"半导体"→加"半导体概念"
    all_names = set(names)
    for formal, alias in aliases.items():
        if formal in all_names:
            names.add(alias)
        if alias in all_names:
            names.add(formal)
    return names


# 板块名规范化映射统一使用公共别名表（同花顺口径 → Node 2 东财口径），
# _normalize_sector_name 由 src.got.board_aliases 提供（见顶部 import）


def _make_event_id(source: str, event_type: str, sector: str, event_date: date) -> str:
    """确定性 event_id：同 source+type+sector+date → 同 ID → UPSERT 去重"""
    raw = f"{source}|{event_type}|{sector}|{event_date.isoformat()}"
    return hashlib.md5(raw.encode()).hexdigest()



def _identity_key(global_event: str) -> str:
    """事件身份键：与日期/板块无关，同一真实事件的多次新闻命中共享同一身份。"""
    return hashlib.md5(f"global_identity|{global_event}".encode()).hexdigest()


class _IdentityAnchorStore:
    """global_map 身份锚定存储（SQLite 懒加载）。

    所有方法吞异常并降级（返回 None / -1 / False）——日历构建绝不能因本表故障而失败。
    """

    def load(self, identity_key: str) -> Optional[dict]:
        """返回 None 或 {"first_anchor_date": date, "catalyst_date": date, "anchor_count": int}"""
        try:
            from src.storage import DatabaseManager, CatalystIdentityRecord
            db = DatabaseManager()
            with db.get_session() as session:
                row = (
                    session.query(CatalystIdentityRecord)
                    .filter(CatalystIdentityRecord.identity_key == identity_key)
                    .first()
                )
                if row is None:
                    return None
                return {
                    "first_anchor_date": row.first_anchor_date,
                    "catalyst_date": row.catalyst_date,
                    "anchor_count": row.anchor_count,
                }
        except Exception as exc:
            logger.debug("[IdentityAnchorStore] load 失败,降级: %s", exc)
            return None

    def touch(self, identity_key: str) -> int:
        """原子 anchor_count += 1，返回新计数；失败返回 -1"""
        try:
            from src.storage import DatabaseManager, CatalystIdentityRecord
            db = DatabaseManager()
            with db.get_session() as session:
                row = (
                    session.query(CatalystIdentityRecord)
                    .filter(CatalystIdentityRecord.identity_key == identity_key)
                    .first()
                )
                if row is None:
                    return -1
                row.anchor_count += 1
                session.commit()
                return row.anchor_count
        except Exception as exc:
            logger.debug("[IdentityAnchorStore] touch 失败,降级: %s", exc)
            return -1

    def upsert(self, identity_key: str, news_date: date, catalyst_date: date, source_news: str) -> bool:
        """首次锚定写入；若身份已存在则覆写并重置 anchor_count=1。返回是否成功。"""
        try:
            from src.storage import DatabaseManager, CatalystIdentityRecord
            db = DatabaseManager()
            with db.get_session() as session:
                row = (
                    session.query(CatalystIdentityRecord)
                    .filter(CatalystIdentityRecord.identity_key == identity_key)
                    .first()
                )
                if row is None:
                    session.add(CatalystIdentityRecord(
                        identity_key=identity_key,
                        first_anchor_date=news_date,
                        catalyst_date=catalyst_date,
                        source_news=source_news,
                    ))
                else:
                    row.first_anchor_date = news_date
                    row.catalyst_date = catalyst_date
                    row.source_news = source_news
                    row.anchor_count = 1
                session.commit()
                return True
        except Exception as exc:
            logger.debug("[IdentityAnchorStore] upsert 失败,降级: %s", exc)
            return False

def _is_cn_trading_day(d: date) -> bool:
    """单日 A 股交易日判定（WI-P1-9 真实交易日历）。

    降级契约：真实交易日必不为周末，故叠加 weekday 硬约束——
    - exchange-calendars 可用：weekend-only 约束 × 日历（自动排除节假日）；
    - exchange-calendars 不可用：is_market_open 会 fail-open 恒返回 True，
      weekday 约束使其自动降级为 weekend-only，**绝不会把周末误判为交易日**；
    - 日历模块/查询异常：except 分支同样回退 weekend-only（warning 一次）。
    """
    if d.weekday() >= 5:  # 周六/周日恒非交易日（先短路，兼作 fail-open 守卫）
        return False
    try:
        from src.core.trading_calendar import is_market_open
        return bool(is_market_open("cn", d))
    except Exception as exc:  # 日历模块/依赖异常 → 降级 weekday-only，不阻断构建
        if not getattr(_is_cn_trading_day, "_warned", False):
            logger.warning("[catalyst_calendar] 真实交易日历不可用，降级为 weekend-only: %s", exc)
            _is_cn_trading_day._warned = True
        return d.weekday() < 5


def _trade_days_offset(base: date, days: int) -> date:
    """交易日偏移。

    WI-P1-9：GOT_REAL_TRADE_CAL=1 时按真实交易日历（跳过周末+节假日）；
    默认（开关关）保持 weekend-only 旧口径，逐字节不变。
    """
    use_real = os.getenv("GOT_REAL_TRADE_CAL", "0") == "1"
    result = base
    added = 0
    while added < days:
        result += timedelta(days=1)
        if _is_cn_trading_day(result) if use_real else result.weekday() < 5:
            added += 1
    return result


def _previous_trading_day(day: date) -> date:
    """严格早于 ``day`` 的上一个交易日（确定性，基于 ``_is_cn_trading_day``）。

    供 T+1 留存地板使用：事件日仍等于上一交易日时保留，早于该日才剔除。
    极端情况下连续 30 日无交易日时回退 ``day - 1``（fail-safe 且确定性）。
    """
    cursor = day - timedelta(days=1)
    for _ in range(30):
        if _is_cn_trading_day(cursor):
            return cursor
        cursor -= timedelta(days=1)
    return day - timedelta(days=1)


def _count_trade_days(start: date, end: date) -> int:
    """两日期间的交易日数（含首尾交易日）。

    WI-P1-9：GOT_REAL_TRADE_CAL=1 时按真实交易日历计数（节假日不计入），
    供 drift 超时(20)/衰竭(10)/binary 宽限等埋伏退出计数使用；
    默认保持 weekend-only 旧口径。
    """
    use_real = os.getenv("GOT_REAL_TRADE_CAL", "0") == "1"
    count = 0
    current = start
    while current <= end:
        if _is_cn_trading_day(current) if use_real else current.weekday() < 5:
            count += 1
        current += timedelta(days=1)
    return count


def _signed_trading_day_distance(target_date: date, event_date: date) -> int:
    """目标日到事件日的带符号交易日距离（0=同日，正=未来，负=过去）。

    统一使用 `_is_cn_trading_day`（周末硬拦截 + 真实日历可用时排除节假日，
    不可用时 fail-open weekday），不读取 GOT_REAL_TRADE_CAL 开关。
    """
    if event_date == target_date:
        return 0
    step = timedelta(days=1)
    if event_date > target_date:
        count = 0
        current = target_date + step
        while current <= event_date:
            if _is_cn_trading_day(current):
                count += 1
            current += step
        return count
    count = 0
    current = target_date
    while current > event_date:
        if _is_cn_trading_day(current):
            count += 1
        current -= step
    return -count


def _event_phase_for_distance(days_to_event: Optional[int]) -> Optional[str]:
    """事件相对目标日的相位：T-5..T-1 pre_run / T0 landing / T+1 post_surprise /
    >T-5 far / 更早 past（None=距离未知）。"""
    if days_to_event is None:
        return None
    if 1 <= days_to_event <= 5:
        return "pre_run"
    if days_to_event == 0:
        return "landing"
    if days_to_event == -1:
        return "post_surprise"
    if days_to_event > 5:
        return "far"
    return "past"


def annotate_event_timing(
    events: List[CatalystEvent], target_date: date
) -> List[CatalystEvent]:
    """为事件列表原地标注 days_to_event / event_phase，并返回同一列表。

    event_date 缺失（None）→ 距离与相位均为 None。
    """
    for event in events:
        event_date = getattr(event, "event_date", None)
        if event_date is None:
            days = None
        else:
            days = _signed_trading_day_distance(target_date, event_date)
        event.days_to_event = days
        event.event_phase = _event_phase_for_distance(days)
    return events


def _parse_json_str_list(value: Any) -> List[str]:
    """解析 JSON 字符串列表（NULL/损坏 → 空列表；已是 list → 去空转字符串）。"""
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        raw = value
    else:
        try:
            raw = json.loads(value)
        except (TypeError, ValueError):
            return []
    if not isinstance(raw, (list, tuple)):
        return []
    out: List[str] = []
    for item in raw:
        text = str(item).strip()
        if text and text not in out:
            out.append(text)
    return out


class CatalystCalendarBuilder:
    """催化剂日历构建器

    使用方式：
        builder = CatalystCalendarBuilder()
        calendar = await builder.build_calendar(target_date=date.today())
    """

    def __init__(self, got_runtime=None):
        self.got_runtime = got_runtime
        self._run_date: Optional[date] = None
        self._concept_set: Optional[Set[str]] = None
        # 身份锚定存储（None 禁用锚定——单测钩子）
        self._identity_store: Optional[_IdentityAnchorStore] = _IdentityAnchorStore()
        self._identity_hits: Dict[str, int] = {}  # 本轮 identity 再命中计数（供日志）

    @property
    def concept_set(self) -> Set[str]:
        if self._concept_set is None:
            self._concept_set = _flatten_concept_universe()
        return self._concept_set

    async def _call_llm_async(
        self, prompt: str, *, system: str, temperature: float, max_tokens: int,
        task_id: str,
    ) -> str:
        """Run-scoped semantic call (no independent adapter)."""
        runtime = getattr(self, "got_runtime", None)
        legacy = getattr(self, "_llm", None)
        if runtime is None and legacy is not None:
            resp = await asyncio.to_thread(
                legacy.call_text,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                temperature=temperature,
                max_tokens=max_tokens,
            )
            return (getattr(resp, "content", "") or "").strip()
        from src.got.agent_runtime import ensure_runtime

        runtime = ensure_runtime(self, getattr(self, "_run_date", None))
        full_prompt = f"{system}\n\n{prompt}" if system else prompt
        step = await runtime.call_text(
            task_id=task_id,
            prompt=full_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            max_retries=2,
            timeout=90.0,
        )
        if step.status == "ok" and isinstance(step.output, str):
            return step.output.strip()
        if step.status == "failed":
            logger.warning("[CatalystCalendar] LLM 调用未成功（%s）: %s", task_id, step.error)
        return ""

    # =================================================================
    # 主入口
    # =================================================================

    async def build_calendar(
        self, target_date: Optional[date] = None, force_full: bool = False, bar_complete: bool = True
    ) -> CatalystCalendar:
        """构建催化剂日历（全量或增量）

        force_full=True 跳过刷新节奏判断强制全量重建（守卫修复验证/残留清理场景）。
        bar_complete: 数据完整性标记（True=收盘后数据, False=盘中快照）
        """
        target_date = target_date or date.today()
        self._run_date = target_date
        end_date = target_date + timedelta(days=CATALYST_WINDOW_DAYS)

        try:
            full_refresh = force_full or self._should_full_refresh(target_date)
            mode = "full" if full_refresh else "incremental"

            if full_refresh:
                events = await self._full_build(target_date, end_date)
            else:
                events = await self._incremental_update(target_date, end_date)

            # 逻辑事件去重（只做 llm_narrative，±3 日、同 source_news+同板块）：
            # event_id 仍按 (sector,event_date) 独立，P6 外键不合并；重复只丢新入行，
            # 保留最早 event_date / 同日最高 confidence。global_map 合法多板块扇出不动。
            events = self._dedupe_logical_narrative_events(events, target_date)

            # 按日期排序
            events.sort(key=lambda e: e.event_date)

            # 相对基准日标注交易日距离与时间相位（确定性，不落库，仅内存消费）
            annotate_event_timing(events, target_date)

            # 持久化（全量模式先清理本次未再生成的残留记录）
            if full_refresh:
                self._cleanup_stale_events(events, target_date)
            self._save_events(events, target_date, bar_complete=bar_complete)
            self._update_refresh_tracker(mode, target_date)

            # 统计
            trade_days = self._get_trade_days_since_refresh(target_date)

            calendar = CatalystCalendar(
                status="normal" if events else "degraded",
                target_date=target_date,
                window_days=CATALYST_WINDOW_DAYS,
                events=events,
                last_full_refresh=target_date if full_refresh else self._get_last_refresh(),
                refresh_mode=mode,
                total_trading_days_since_refresh=trade_days,
            )

            logger.info(
                "[CatalystCalendar] 构建完成: %d 事件, mode=%s, window=%s~%s",
                len(events), mode, target_date, end_date,
            )
            return calendar

        except Exception as exc:
            logger.error("[CatalystCalendar] 构建失败: %s", exc, exc_info=True)
            return CatalystCalendar(
                status="failed",
                target_date=target_date,
                window_days=CATALYST_WINDOW_DAYS,
            )

    # =================================================================
    # 刷新节奏
    # =================================================================

    def _should_full_refresh(self, target_date: date) -> bool:
        """距上次全量刷新 ≥ 5 交易日 → 全量"""
        last = self._get_last_refresh()
        if last is None:
            return True
        trade_days = _count_trade_days(last, target_date)
        return trade_days >= CATALYST_FULL_REFRESH_INTERVAL

    def _get_last_refresh(self) -> Optional[date]:
        from src.storage import DatabaseManager, CatalystRefreshTracker
        db = DatabaseManager()
        with db.get_session() as session:
            row = session.query(CatalystRefreshTracker).first()
            return row.last_full_refresh if row else None

    def _get_trade_days_since_refresh(self, target_date: date) -> int:
        last = self._get_last_refresh()
        if last is None:
            return 0
        return _count_trade_days(last, target_date)

    def _update_refresh_tracker(self, mode: str, target_date: date) -> None:
        from src.storage import DatabaseManager, CatalystRefreshTracker
        db = DatabaseManager()
        with db.get_session() as session:
            row = session.query(CatalystRefreshTracker).first()
            if row is None:
                row = CatalystRefreshTracker(
                    id=1,
                    last_full_refresh=target_date,
                    trading_days_since_refresh=0,
                )
                session.add(row)
            else:
                if mode == "full":
                    row.last_full_refresh = target_date
                    row.trading_days_since_refresh = 0
                else:
                    row.trading_days_since_refresh += 1
            session.commit()

    # =================================================================
    # 全量构建
    # =================================================================

    async def _full_build(self, start: date, end: date) -> List[CatalystEvent]:
        """全量构建：宏观规则 + 全球映射 + LLM 叙事

        个股级结构化事件不入历（2026-10-08 收口）：财报披露与限售解禁同案——
        个股事件扇出到板块层属层次错配，稀释信息密度（1008 实测：7 条 drift 财报
        挤占 22 格日历，飞龙股份一只扇出 4 板块）。财报/减持/解禁的个股级消费
        走基本面 bundle → RiskAgent（仅持仓与推荐票）。历史取证：0825–0930 财报
        通道因取数失真恒为零，下游无一处报缺，证明该通道无真实依赖。
        """
        all_events: List[CatalystEvent] = []

        # ── 宏观日历（纯规则，无 IO） ──
        macro_raw = self._generate_macro_calendar(start, end)

        # 宏观事件直接生成（板块已在规则中指定）
        # 【项一② 2026-10-11】扇出名过 normalize 归一 + concept_set 命中；扩扇出（资源/周期/消费类）
        # 受 GOT_MACRO_FANOUT_ENABLED 门控（2026-10-15 拍板缺省 true，扩扇出生效；回滚设 false→仅旧白名单）；affected_sectors 回填消 NULL。
        for raw in macro_raw:
            for sector in resolve_macro_fanout_sectors(
                raw.get("affected_sectors", []), self.concept_set,
                fanout_enabled=GOT_MACRO_FANOUT_ENABLED,
            ):
                all_events.append(CatalystEvent(
                    event_id=_make_event_id("macro_rule", "macro", sector, raw["event_date"]),
                    event_date=raw["event_date"],
                    event_type="macro",
                    title=raw["title"],
                    sector=sector,
                    impact_level=raw.get("impact_level", 2),
                    direction=raw.get("direction", "binary"),
                    confidence=1.0,
                    consensus_expectation="宏观经济数据发布，影响待确认",
                    source="macro_rule",
                    category_tag=raw.get("category_tag", "binary"),
                    affected_sectors=[sector],
                ))

        # ── 全球映射 + LLM 叙事（消费 Node 4 历史事件） ──
        news_events = self._load_recent_news_events(days=7)

        global_events = self._map_global_events(news_events, start, end)
        global_events.extend(self._manual_global_events(start, end))
        all_events.extend(global_events)

        narrative = await self._llm_extract_narrative_catalysts(news_events, start, end)
        all_events.extend(narrative)

        # 宏观扇出：仅 macro_rule 走确定性规则映射（T5 LLM 对齐已删除）。
        all_events = self._align_macro_rule_events(all_events, self.concept_set)

        # 去重：叙事/全球事件（同 sector+date 保留最高 impact）；宏观事件不参与
        # （原结构化白名单分支随财报/解禁入历路径一并退役，akshare_* 已无生成入口）
        dedup_pool = [e for e in all_events if e.source != "macro_rule"]
        all_events = [e for e in all_events if e.source == "macro_rule"] + self._deduplicate(dedup_pool)

        logger.info(
            "[CatalystCalendar] 全量构建: macro=%d%s global=%d narrative=%d → 去重后 %d（个股级不入历）",
            len(macro_raw),
            "" if GOT_MACRO_CALENDAR_ENABLED else "(已退出)",
            len(global_events), len(narrative), len(all_events),
        )
        return all_events

    # =================================================================
    # 增量更新
    # =================================================================

    async def _incremental_update(self, start: date, end: date) -> List[CatalystEvent]:
        """增量：加载 DB 有效事件 + 新增（全球映射 + LLM 叙事）"""
        # 加载 DB 中仍有效的旧事件
        existing = self._load_active_events(start)
        existing_ids = {e.event_id for e in existing}

        new_events: List[CatalystEvent] = []

        # 全球映射增量（近 1 天新闻）
        news_events = self._load_recent_news_events(days=1)
        global_events = self._map_global_events(news_events, start, end)
        global_events.extend(self._manual_global_events(start, end))
        for e in global_events:
            if e.event_id not in existing_ids:
                new_events.append(e)

        # LLM 叙事增量
        narrative = await self._llm_extract_narrative_catalysts(news_events, start, end)
        for e in narrative:
            if e.event_id not in existing_ids:
                new_events.append(e)

        # 宏观扇出：仅 macro_rule 走确定性规则映射（T5 LLM 对齐已删除）。
        new_events = self._align_macro_rule_events(new_events, self.concept_set)

        # 合并
        all_events = existing + new_events
        all_events = self._deduplicate(all_events)

        logger.info(
            "[CatalystCalendar] 增量更新: existing=%d, new=%d → 合计 %d",
            len(existing), len(new_events), len(all_events),
        )
        return all_events

    def _generate_macro_calendar(self, start: date, end: date) -> List[Dict]:
        """宏观日历：规则内置（PMI/CPI/社融/LPR）

        2026-10-22 用户裁决：例行宏观无事件日波动（macro 已兑现 12 条仅 1 条
        |收益|>2%，PMI 两条 ±0.5%），退出催化剂日历。开关
        `GOT_MACRO_CALENDAR_ENABLED`（缺省 false）关闭生成；回滚置 true 恢复。
        """
        if not GOT_MACRO_CALENDAR_ENABLED:
            return []
        results = []

        # 遍历窗口内的每个月
        current = start
        while current <= end:
            year, month = current.year, current.month

            for rule in MACRO_CALENDAR_RULES:
                event_date = self._resolve_macro_date(year, month, rule["day_rule"])
                if event_date and start <= event_date <= end:
                    results.append({
                        "event_date": event_date,
                        "title": rule["title"],
                        "impact_level": rule.get("impact_level", 2),
                        "affected_sectors": rule.get("affected_sectors", []),
                        "direction": rule.get("direction", "binary"),
                        "category_tag": rule.get("category_tag", "binary"),
                    })

            # 跳到下个月
            if month == 12:
                current = date(year + 1, 1, 1)
            else:
                current = date(year, month + 1, 1)

        return results

    @staticmethod
    def _resolve_macro_date(year: int, month: int, day_rule: str) -> Optional[date]:
        """解析宏观事件日期规则"""
        import calendar as cal_mod
        if day_rule == "month_end":
            last_day = cal_mod.monthrange(year, month)[1]
            return date(year, month, last_day)
        elif day_rule == "mid_month":
            return date(year, month, 10)
        elif day_rule == "mid_month_late":
            return date(year, month, 13)
        elif day_rule == "day_20":
            return date(year, month, 20)
        return None

    # =================================================================
    # 全球事件映射
    # =================================================================

    def _map_global_events(
        self, news_events: List[NewsEvent], start: date, end: date
    ) -> List[CatalystEvent]:
        """匹配 GLOBAL_TO_A_SHARE_MAP → 生成映射后的 CatalystEvent

        跨日去重（2026-08-28）：同一真实事件的多日跟踪新闻（如英伟达财报发布、
        次日市值暴涨）若各自按 first_seen 偏移，会生成不同 catalyst_date → 不同
        event_id → 日历出现跨日重复。此处先按 mapping 聚合命中，锚定最早新闻日期，
        每个 (mapping, sector) 只生成一条事件；event_id 幂等，UPSERT 自然去重。

        反应新闻守卫（2026-08-31）：+1 交易日偏移的前提是事前新闻；事后反应报道
        （市值暴涨等）再 +1 属传导链双重计算，聚合前先过滤（复用 D3 时态标记口径）。

        身份锚定（2026-10-21）— 同一 global_event 身份在首次锚定后 CATALYST_WINDOW_DAYS
        个日历日内不重锚；增量路径（start=today, days=1）因此不会每日滚动；到期实例
        由窗口谓词淘汰，超窗再现才视为新事件实例。

        事件目录治理（2026-10-22）— 日期确定型映射（earnings/policy/data/macro）缺
        `anchor_keywords` 时 fail-closed 跳过：这类事件有确定日期，实体裸命中会把工艺/
        行情/合作新闻伪造成财报/数据事件。产物/大宗/地缘型（product/commodity/geo）允许
        无锚定词（事件本身即突发）。新增锚定词即可恢复某条映射，无需回滚开关。
        """
        active_mappings: List[Dict[str, Any]] = []
        for mapping in GLOBAL_TO_A_SHARE_MAP:
            if (
                not mapping.get("anchor_keywords")
                and mapping.get("event_type_fixed") in _ANCHOR_REQUIRED_EVENT_TYPES
            ):
                map_id = mapping.get("id")
                if map_id not in _WARNED_UNANCHORED_MAPS:
                    _WARNED_UNANCHORED_MAPS.add(map_id)
                    logger.warning(
                        "[CatalystCalendar] 映射 #%s「%s」缺 anchor_keywords"
                        "（event_type_fixed=%s），fail-closed 跳过（补锚定词后恢复）",
                        map_id, mapping.get("global_event"),
                        mapping.get("event_type_fixed"),
                    )
                continue
            active_mappings.append(mapping)

        # 聚合命中：key = global_event 名 → (mapping, 最早新闻日期, 锚定新闻标题)
        hits: Dict[str, Tuple[Dict[str, Any], date, str]] = {}
        for news in news_events:
            # 事后反应报道不产生新的催化剂日期（如财报已发布后的市值暴涨报道）
            if self._is_reaction_news(news.title):
                logger.debug(
                    "[CatalystCalendar] 全球映射反应新闻跳过: %s", news.title[:40]
                )
                continue
            title_lower = news.title.lower()
            for mapping in active_mappings:
                keywords = mapping["global_keywords"]
                if not any(kw.lower() in title_lower for kw in keywords):
                    continue
                # 锚定词守卫：配置了 anchor_keywords 时，新闻须额外命中财报等事件语义，
                # 防止公司名裸命中（合作伙伴表态/投资动态）伪造事件日期
                anchor_kws = mapping.get("anchor_keywords")
                if anchor_kws and not any(
                    kw.lower() in title_lower for kw in anchor_kws
                ):
                    continue
                news_date = date.fromisoformat(news.first_seen) if news.first_seen else date.today()
                # 锚定可行性守卫（2026-10-21）：+1 交易日锚定已落在窗口前的旧跟踪新闻，
                # 不参与聚合。否则 hits 的「最早 first_seen」会被仍在发酵的旧行钉死
                # （实测：10-16 的财报跟踪行 + 10-22 的新财报 → 聚合取 10-16 → 锚定 10-19
                # < start → 整条 mapping 被 continue 丢弃，真正的新事件永远上不来）。
                if min(_trade_days_offset(news_date, 1), end) < start:
                    continue
                key = mapping["global_event"]
                if key not in hits or news_date < hits[key][1]:
                    hits[key] = (mapping, news_date, news.title)

        results = []
        for _key, (mapping, news_date, anchor_title) in hits.items():
            # 估算事件日期（新闻日期 + 1 交易日传导）
            fresh_anchor = min(_trade_days_offset(news_date, 1), end)
            catalyst_date = fresh_anchor
            ikey = _identity_key(mapping["global_event"])
            store = self._identity_store
            if store is not None:
                existing = store.load(ikey)
                # 重锚判据（2026-10-21 修正）：只看「首次锚定距今是否已超窗口」。
                # 不可用「catalyst_date 是否仍在窗口」——增量路径 start=today 且只载 1 天新闻，
                # 该判据会在锚定到期次日必然重锚（新 event_id → 新 P6 行），等于没修。
                stale = (
                    existing is not None
                    and (news_date - existing["first_anchor_date"]).days >= CATALYST_WINDOW_DAYS
                )
                if existing is not None and not stale:
                    # 同一事件实例：沿用首次锚定日期，日期永不滚动；
                    # 已过窗口的实例由下面的 `if catalyst_date < start: continue` 自然落历（不重锚）
                    # （Tetlock 2011：重复报道 = stale news，无增量信息只会稀释 P6 样本）
                    catalyst_date = existing["catalyst_date"]
                    n = store.touch(ikey)
                    self._identity_hits[ikey] = n if n >= 0 else existing["anchor_count"] + 1
                    logger.info(
                        "[CatalystCalendar] 身份已锚定,不再滚动: %s (anchor#%d, catalyst=%s)",
                        mapping["global_event"], self._identity_hits[ikey], catalyst_date,
                    )
                elif fresh_anchor >= start:
                    # 首次锚定，或首次锚定已超窗口（真实新事件，如明年 FOMC）→ 写入/覆写
                    store.upsert(ikey, news_date, fresh_anchor, anchor_title or "")
            if catalyst_date < start:
                continue

            # 处理油价异动的正反向映射
            sectors_positive = mapping.get("a_share_sectors", [])
            sectors_negative = mapping.get("a_share_sectors_negative", [])

            # 正向映射
            for sector_hint in sectors_positive:
                matched = self._match_sector_hint(sector_hint)
                for sector in matched:
                    results.append(CatalystEvent(
                        event_id=_make_event_id("global_map", "global", sector, catalyst_date),
                        event_date=catalyst_date,
                        event_type="global",
                        title=f"[全球] {mapping['global_event']}",
                        sector=sector,
                        impact_level=mapping["base_impact_level"],
                        direction=mapping.get("direction", "binary"),
                        confidence=0.8,
                        consensus_expectation=f"全球事件传导: {mapping['global_event']}",
                        source="global_map",
                        category_tag=mapping.get("category_tag", "binary"),
                        is_global=True,
                        source_news=anchor_title,
                    ))

            # 反向映射（利空板块）
            for sector_hint in sectors_negative:
                matched = self._match_sector_hint(sector_hint)
                for sector in matched:
                    results.append(CatalystEvent(
                        event_id=_make_event_id("global_map", "global", sector, catalyst_date),
                        event_date=catalyst_date,
                        event_type="global",
                        title=f"[全球·利空] {mapping['global_event']}",
                        sector=sector,
                        impact_level=mapping["base_impact_level"],
                        direction="negative",
                        confidence=0.8,
                        consensus_expectation=f"全球事件利空传导: {mapping['global_event']}",
                        source="global_map",
                        category_tag=mapping.get("category_tag", "binary"),
                        is_global=True,
                        source_news=anchor_title,
                    ))

        return results

    def _manual_global_events(self, start: date, end: date) -> List[CatalystEvent]:
        """人工单列大事件 → CatalystEvent（`src/got/global_events_manual.py` 登记）。

        与关键词映射的分工：map 只收固定事件目录，一次性大事件单列一条登记，避免
        「蹭名称的旁支新闻」把无关条目顶成事件（2026-10-22 治理）。字段逐项取人工
        登记值（impact_level/confidence/title/source_news 不回退 map 缺省），有效期
        以 `start`（=target_date）判定：过期即不产事件；存量行由全量重建的残留清理
        （produced_sources 含 global_manual）与 `expires_at` 到期兜底，不留永久残留。
        板块名仍需命中 CONCEPT_UNIVERSE（未命中不产事件，不猜）。
        """
        results: List[CatalystEvent] = []
        for entry in active_manual_events(start):
            catalyst_date = min(_trade_days_offset(entry["occurred_date"], 1), end)
            if catalyst_date < start:
                # 事件日已过（catalyst_date 落在窗口前）→ 与 global_map 同口径落历
                continue
            for sector_hint in entry["sectors"]:
                for sector in self._match_sector_hint(sector_hint):
                    results.append(CatalystEvent(
                        event_id=_make_event_id(
                            "global_manual", "global", sector, catalyst_date,
                        ),
                        event_date=catalyst_date,
                        event_type="global",
                        title=entry["title"],
                        sector=sector,
                        impact_level=entry["impact_level"],
                        direction=entry["direction"],
                        confidence=entry["confidence"],
                        consensus_expectation=entry["a_share_linkage"],
                        source="global_manual",
                        category_tag=entry["category_tag"],
                        is_global=True,
                        source_news=entry["source_news"],
                    ))
        return results

    def _match_sector_hint(self, sector_hint: str) -> List[str]:
        """板块关键词 → CONCEPT_UNIVERSE 中匹配的板块名"""
        # 精确匹配
        if sector_hint in self.concept_set:
            return [sector_hint]

        # 模糊匹配：板块名包含关键词
        matched = [name for name in self.concept_set if sector_hint in name]
        return matched if matched else []

    # =================================================================
    # LLM 叙事型催化剂提取
    # =================================================================

    def _format_fermenting_section(self, today: Optional[date] = None) -> str:
        """跨日发酵原始新闻段（2026-10-22）：`_detect_fermenting_events` 的首个调用方。

        背景：`NewsAnalysisNode._detect_fermenting_events()`（appearance_count>=3 且
        跨日>=2 天）是全仓唯一直接实现「跨日发酵」信号的机制，此前零调用、从未进入
        任何 prompt。厄尔尼诺×农业反例正属此类：8-24 起 37 条原始新闻反复出现
        （"超强厄尔尼诺持续发酵"9-01 出现 3 次），但 Node 4 只抽出 3 条二手转述事件。

        **不新写第二套检测**：直接复用该方法；本函数只负责过滤、排序（appearance_count
        降序）、截断（FERMENTING_INPUT_MAX）与 prompt 渲染。输出侧不变——仍走
        `_parse_llm_narrative` 的 D1–D4 守卫与窗口/周末校验（新来源一视同仁）。

        调用侧边界（2026-10-22 真库核查，见 catalyst_config 注释）：
        - 时效：`last_seen_date ∈ [today-N, today]`（N=FERMENTING_RECENCY_DAYS）——
          检测器无时效上界且 `node4_raw_news.lifecycle_state` 恒 active，不加则注入
          8 月以来的陈旧论坛长文；上界 `<= today` 同时守住回放前视。
        - 形态：标题长度 < FERMENTING_MIN_TITLE_LEN 的裸实体（「中际旭创」「宁德时代」）
          不含事件信息，不构成发酵信号。

        开关 GOT_NARRATIVE_FERMENTING_INPUT=false → 返回 ""（prompt 逐字节回现状）。
        """
        if not GOT_NARRATIVE_FERMENTING_INPUT:
            return ""
        try:
            from src.got.nodes.news_analysis import NewsAnalysisNode
            rows = NewsAnalysisNode()._detect_fermenting_events()
        except Exception as exc:  # noqa: BLE001 — 旁挂输入，失败只丢该段
            logger.warning("[CatalystCalendar] 发酵原始新闻读取失败（跳过该段）: %s", exc)
            return ""

        anchor = today or date.today()
        cutoff = anchor - timedelta(days=FERMENTING_RECENCY_DAYS)
        kept = []
        for r in (rows or []):
            title = (getattr(r, "title_original", "") or "").strip()
            if len(title) < FERMENTING_MIN_TITLE_LEN:
                continue
            last_seen = getattr(r, "last_seen_date", None)
            if not isinstance(last_seen, date) or not (cutoff <= last_seen <= anchor):
                continue
            kept.append(r)

        stale_dropped = len(rows or []) - len(kept)
        kept.sort(key=lambda r: int(getattr(r, "appearance_count", 0) or 0), reverse=True)
        kept = kept[:FERMENTING_INPUT_MAX]
        if not kept:
            if stale_dropped:
                logger.info(
                    "[CatalystCalendar] 发酵原始新闻 %d 条全部超出时效/形态边界（跳过该段）",
                    stale_dropped,
                )
            return ""

        lines: List[str] = []
        for r in kept:
            try:
                span = (r.last_seen_date - r.first_seen_date).days + 1
            except (TypeError, AttributeError):
                span = 1
            lines.append(
                f"- {r.title_original.strip()}"
                f"（出现 {int(getattr(r, 'appearance_count', 0) or 0)} 次，跨 {span} 天）"
            )
        logger.info(
            "[CatalystCalendar] 发酵原始新闻入 prompt: %d 条（原始 %d 条，过滤 %d）",
            len(lines), len(rows or []), stale_dropped,
        )
        return (
            "\n## 跨日发酵信号（原始新闻，非事件）\n"
            + "\n".join(lines)
            + "\n以上条目是**尚未被抽成事件**的原始新闻，若其中已有明确未来节点"
              "（政策落地/发布/招标/披露），可同样输出为催化剂；没有则忽略。\n"
        )

    async def _llm_extract_narrative_catalysts(
        self, news_events: List[NewsEvent], start: date, end: date
    ) -> List[CatalystEvent]:
        """从 Node 4 历史事件中筛选前瞻性事件，LLM 判断板块映射与置信度"""
        # 时效锚（A3，零新字段）：以 NewsEvent.first_seen 为锚，first_seen 超 72h（≈3 日）的新闻
        # 不再作为**新**催化剂锚定（仅滤新增锚定，不改已入日历事件生命周期）；first_seen 缺失/不可
        # 解析 → stale_unknown 观测标记（仅日志，不淘汰，避免烧毁叙事通道）。
        cutoff = start - timedelta(days=3)
        def _anchor_ok(e: NewsEvent) -> bool:
            fs = getattr(e, "first_seen", None)
            if not fs:
                return True  # first_seen 缺失：保留（已计入 stale_unknown 观测）
            try:
                d = datetime.strptime(fs[:10], "%Y-%m-%d").date()
            except (ValueError, TypeError):
                return True
            return d >= cutoff
        _stale_unknown = sum(1 for e in news_events if not getattr(e, "first_seen", None))
        if _stale_unknown:
            logger.info("[催化剂日历] stale_unknown 观测：%d 条新闻无 first_seen（保留不淘汰）", _stale_unknown)

        # 筛选有价值的输入事件（emerging/fermenting/peak 状态，且未超 72h 锚定窗）
        candidates = [
            e for e in news_events
            if e.lifecycle_state in ("emerging", "fermenting", "peak")
            and e.impact_level in ("high", "medium")
            and _anchor_ok(e)
        ]

        # 时效锚定 start（=target_date，回放即回放日），非 date.today()：守前视纪律
        fermenting_section = self._format_fermenting_section(start)
        if not candidates and not fermenting_section:
            return []

        # 构建 prompt
        concept_list = sorted(self.concept_set)
        events_summary = "\n".join(
            f"- [{e.lifecycle_state}] {e.title} (影响={e.impact_level}, "
            f"情感={e.sentiment}, 首次={e.first_seen}, 提及={e.mention_count})"
            for e in candidates[:30]  # 限制输入量
        ) or "（今日无已抽事件候选）"

        today = start  # start 即 target_date（今日）
        prompt = f"""你是一个 A 股市场催化剂分析师。你的任务是识别未来 {CATALYST_WINDOW_DAYS} 天内**尚未发生**的催化剂事件。

**今天是 {today}**。你需要输出 {start} ~ {end} 之间**真正前瞻性的事件**。

## 候选新闻事件
{events_summary}
{fermenting_section}
## 合法板块列表（只允许映射到以下板块）
{json.dumps(concept_list, ensure_ascii=False)}

## 输出要求
输出 JSON 数组，每项为一个催化剂事件：
```json
[
  {{
    "date": "YYYY-MM-DD",
    "title": "事件描述",
    "sector": "板块名（必须在合法列表中）",
    "impact_level": 2,
    "direction": "positive/negative/binary",
    "confidence": 0.8,
    "consensus_expectation": "市场对此事件的共识预期是什么",
    "category_tag": "drift/fade/binary",
    "source_news": "来源于哪条新闻的标题"
  }}
]
```

## 时态判断（核心）

**禁止输出已发生事件的回声**。区分两种情况：

| 情况 | 示例 | 是否允许输出 |
|------|------|--------------|
| **事件本身已发生**（禁止） | "美股存储板块重挫"、"某公司暴跌"、"政策已落地" | ❌ 禁止 |
| **已发生事件的后续影响**（允许，需指出具体未来节点） | "制裁生效后 9-15 落地第二批清单"、"财报发布后 9-10 分析师下调评级" | ✅ 允许，date 必须是具体未来节点 |

**判断标准**：
- 如果候选新闻描述的是**已经发生的事后状态**（"重挫/暴跌/崩盘/已落地/已公布"），且你无法指出一个**具体的未来触发节点**，则不要输出。
- 如果候选新闻描述的是**未来将发生的事**（"即将发布/下周落地/预计公布"），则可以输出。
- 如果候选新闻是**盘中/事后报道**（含"早盘/收盘/涨超/暴增/完成"等表述），禁止直接改写成前瞻事件，除非能指出具体的未来触发节点。

## Few-shot 示例

**✅ 正确示例（前瞻性事件）**：
```json
{{
  "date": "2026-09-05",
  "title": "英伟达 Q2 财报发布（盘后）",
  "sector": "半导体",
  "impact_level": 3,
  "direction": "binary",
  "confidence": 0.9,
  "consensus_expectation": "市场预期 HBM 收入环比 +50%，若 miss 则 A 股算力板块承压",
  "category_tag": "binary",
  "source_news": "英伟达将于 9-5 盘后发布 Q2 财报"
}}
```

**❌ 错误示例（已发生事件回声，禁止输出）**：
```json
{{
  "date": "2026-08-29",
  "title": "美股存储光通信板块重挫，A 股相关板块承压",
  "sector": "存储芯片",
  "impact_level": 2,
  "direction": "negative",
  "confidence": 0.7,
  "consensus_expectation": "美股重挫传导",
  "category_tag": "drift",
  "source_news": "美股存储光通信板块重挫，A 股相关板块或承压"
}}
```
**错误原因**：source_news 和 title 几乎逐字重复，描述的是**已经发生的重挫**，不是未来事件。8-29 是周六，更加不可能发生美股事件。

## 严格约束
1. date 必须是 {start} ~ {end} 之间的具体日期，且**不能是周末**（周六/周日 A 股不开盘）
2. confidence 必须给出（0-1），不确定则给低分（<0.7 的不入评分但会标"参考"）
3. consensus_expectation 必填——"市场预期什么？"，说不出则 confidence 给 0.5
4. category_tag 必须标注：drift（量化基本面，事件后继续漂移）/ fade（软叙事，事件日即退）/ binary（高不确定二元事件）
4b. direction 只标注**价格方向**（positive=看涨 / negative=看跌 / binary=结果决定方向的二元事件），
    **严禁填 drift/fade**（那是事件类型，归 category_tag）。结果未知的财报/数据发布→ binary。
5. sector 必须来自合法列表，不编造板块名
6. **宁缺毋滥**：没有高置信前瞻性催化剂就输出空数组
7. **不要输出已发生事件的回声**（参见时态判断表格）
8. 只输出 JSON，不要其他文字"""

        try:
            content = await self._call_llm_async(
                prompt,
                system="你是 A 股催化剂分析师，只输出 JSON。",
                temperature=0.3,
                max_tokens=3000,
                task_id="catalyst.narrative_extract",
            )
            if not content:
                logger.warning("[CatalystCalendar] LLM 叙事提取返回空")
                return []

            events = self._parse_llm_narrative(content, start, end)

            return events

        except Exception as exc:
            logger.warning("[CatalystCalendar] LLM 叙事提取失败: %s", exc)
            return []

    def _parse_llm_narrative(self, text: str, start: date, end: date) -> List[CatalystEvent]:
        """解析 LLM 输出的 JSON，过滤非法条目

        过滤规则：
        1. 板块合法性检查
        2. 日期范围检查
        3. D2 周末守卫：event_date 落在周末直接丢弃
        4. D1 回声检测：title 与 source_news 高度相似（全方向） → 已发生事件回声，丢弃
        5. D3 时态守卫：source_news 为过去时报道且 title 无未来标记 → 事后改写，丢弃
        6. D4 实体一致性：title 中头衔+人名未出现于 source_news → LLM 幻觉，丢弃
        """
        # 兼容 markdown code block
        cleaned = text.strip()
        if cleaned.startswith("```"):
            lines = cleaned.split("\n")
            cleaned = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])

        try:
            items = json.loads(cleaned)
        except json.JSONDecodeError:
            logger.warning("[CatalystCalendar] LLM 输出 JSON 解析失败")
            return []

        if not isinstance(items, list):
            return []

        results = []
        for item in items:
            try:
                event_date = date.fromisoformat(str(item["date"])[:10])
                sector = item.get("sector", "")
                # 规范化板块名（"半导体概念"→"半导体"等，与 Node 2 对齐）
                canonical_sector = _normalize_sector_name(sector)

                if sector not in self.concept_set and canonical_sector not in self.concept_set:
                    continue
                if not (start <= event_date <= end):
                    continue

                # D2 周末守卫：日期落在周末直接丢弃
                if event_date.weekday() >= 5:
                    logger.debug(
                        "[CatalystCalendar] 周末守卫丢弃: %s (date=%s, weekday=%d)",
                        item.get("title", "")[:30], event_date, event_date.weekday()
                    )
                    continue

                confidence = float(item.get("confidence", 0.5))
                impact = int(item.get("impact_level", 1))
                impact = max(1, min(3, impact))

                title = item.get("title", "叙事型催化")
                direction = item.get("direction", "positive")
                # OPEN-D10 字段分工守卫：direction 只允许价格语义，LLM 若仍回填
                # drift/fade（事件类型）则强制降为 binary，类型保留在 category_tag，
                # 防污染 _check_direction / _determine_pead_direction 的兑现判定。
                if direction in ("drift", "fade"):
                    logger.debug(
                        "[CatalystCalendar] direction 污染修正: %s→binary (title=%s)",
                        direction, title[:30],
                    )
                    direction = "binary"
                source_news = item.get("source_news")

                # D1 回声检测：title 与 source_news 高度相似（全方向，2026-08-28 移除 negative 限制）
                if self._is_echo_event(title, source_news, direction):
                    logger.debug(
                        "[CatalystCalendar] 回声检测丢弃: title=%s, source_news=%s",
                        title[:30], (source_news or "")[:30]
                    )
                    continue

                # D3 时态守卫：源新闻为过去时报道且 title 未指向未来节点 → 事后改写回声
                if self._is_past_echo(title, source_news):
                    logger.debug(
                        "[CatalystCalendar] 时态守卫丢弃: title=%s, source_news=%s",
                        title[:30], (source_news or "")[:30]
                    )
                    continue

                # D4 实体一致性：头衔+人名必须可溯源到 source_news（拦截鲍威尔式幻觉）
                if self._has_unsourced_entity(title, source_news):
                    logger.debug(
                        "[CatalystCalendar] 实体一致性丢弃: title=%s, source_news=%s",
                        title[:30], (source_news or "")[:30]
                    )
                    continue

                results.append(CatalystEvent(
                    event_id=_make_event_id("llm_narrative", "narrative", canonical_sector, event_date),
                    event_date=event_date,
                    event_type="narrative",
                    title=title,
                    sector=canonical_sector,
                    impact_level=impact,
                    direction=direction,
                    confidence=confidence,
                    consensus_expectation=item.get("consensus_expectation", ""),
                    source="llm_narrative",
                    category_tag=item.get("category_tag", ""),
                    source_news=source_news,
                ))
            except (ValueError, KeyError, TypeError) as exc:
                logger.debug("[CatalystCalendar] 跳过非法 LLM 条目: %s", exc)
                continue

        return results

    # =================================================================
    # 确定性宏观扇出（T5 LLM 对齐已退役）
    # =================================================================

    def _align_macro_rule_events(
        self, events: List[CatalystEvent], concept_set: Set[str],
    ) -> List[CatalystEvent]:
        """只对 macro_rule 执行既有规则扇出；不解释叙事/全球事件（A6 负责）。

        叙事/global_map 的 affected_sectors 由 Node 4/Node 6 共享证据回填；
        此处不得再用 LLM 二次解释同一事件。
        """
        from src.got.catalyst_config import (
            GOT_MACRO_FANOUT_ENABLED,
            GOT_MACRO_SECTOR_ALIGN_ENABLED,
        )

        if not GOT_MACRO_SECTOR_ALIGN_ENABLED:
            return events
        for event in events:
            if event.source != "macro_rule":
                continue
            fanout = resolve_macro_fanout_sectors(
                list(event.affected_sectors or [event.sector]),
                concept_set,
                fanout_enabled=GOT_MACRO_FANOUT_ENABLED,
            )
            event.affected_sectors = list(dict.fromkeys([event.sector] + fanout))
        return events

    @staticmethod
    def _is_echo_event(title: str, source_news: Optional[str], direction: str) -> bool:
        """判断是否为已发生事件的回声（D1）

        条件：
        1. source_news 存在
        2. title 与 source_news 高度相似（字符级 Jaccard >= 0.7 或互相包含）

        2026-08-28 起移除 direction=="negative" 前置限制（positive 回声同样漏检过），
        阈值提高到 0.7 避免误杀合理引用源新闻标题的事件。
        direction 参数保留仅为签名兼容，不再参与判定。
        """
        if not source_news:
            return False

        # 互相包含：一个完全包含另一个
        if source_news in title or title in source_news:
            return True

        # 字符级 Jaccard 相似度
        title_chars = set(title)
        source_chars = set(source_news)
        if not title_chars or not source_chars:
            return False

        intersection = title_chars & source_chars
        union = title_chars | source_chars
        jaccard = len(intersection) / len(union) if union else 0

        return jaccard >= 0.7

    # D3 时态守卫标记词：出现于 source_news 即视为事后/盘中报道；
    # title 必须含未来标记才保留（宁缺毋滥）
    _PAST_TENSE_MARKERS = (
        "已完成", "已落地", "已公布", "已生效",
        "涨超", "暴增", "暴涨", "重挫", "大跌",
        "早盘", "收盘", "完成", "落地",
    )
    _FUTURE_TENSE_MARKERS = (
        "将", "即将", "预计", "定于", "计划", "下周", "待", "有望", "拟",
    )

    @classmethod
    def _is_past_echo(cls, title: str, source_news: Optional[str]) -> bool:
        """时态守卫（D3）：源新闻为过去时报道且 title 无未来标记 → 事后改写回声"""
        if not source_news:
            return False
        if not any(marker in source_news for marker in cls._PAST_TENSE_MARKERS):
            return False
        return not any(marker in title for marker in cls._FUTURE_TENSE_MARKERS)

    @classmethod
    def _is_reaction_news(cls, title: str) -> bool:
        """全球映射守卫：含过去时标记且无未来标记 → 事后反应报道（复用 D3 标记口径）

        global_map 的 +1 交易日偏移面向事前新闻（今日宣布 → A 股次日反应）；
        反应报道（"市值暴涨"等）是对已兑现事件的传导，再锚定 +1 会双重计算
        传导链（如 08-27 财报 → 08-28 暴涨新闻被错锚成 08-31 的前瞻催化剂）。
        """
        if not title:
            return False
        if not any(marker in title for marker in cls._PAST_TENSE_MARKERS):
            return False
        return not any(marker in title for marker in cls._FUTURE_TENSE_MARKERS)

    # D4 实体一致性：头衔后紧邻的 2-3 字中文人名（中文头衔通常前置：美联储主席鲍威尔）
    _TITLE_ENTITY_RE = re.compile(r"(?:主席|行长|总裁|首席执行官|CEO|财长|部长)([\u4e00-\u9fa5]{2,3})")

    @classmethod
    def _has_unsourced_entity(cls, title: str, source_news: Optional[str]) -> bool:
        """实体一致性（D4）：title 提取的头衔+人名未出现于 source_news → 判定 LLM 幻觉"""
        if not source_news:
            return False
        for match in cls._TITLE_ENTITY_RE.finditer(title):
            if match.group(1) not in source_news:
                return True
        return False

    # =================================================================
    # 持久化
    # =================================================================

    def _dedupe_logical_narrative_events(
        self, events: List[CatalystEvent], target_date: date,
    ) -> List[CatalystEvent]:
        """同一叙事逻辑事件在 ±3 日内只保留一行（llm_narrative only）。

        key = source + normalize_title(source_news or title)，再叠加 canonical sector。
        与 DB 活动行冲突→丢弃本次新入行（历史身份/event_date 不动）；
        本次批内冲突→最早 event_date 优先，同日取最高 confidence。
        """
        from src.got.board_aliases import normalize_sector_name
        from src.storage import CatalystEventRecord, DatabaseManager

        def key_of(ev: CatalystEvent) -> tuple[str, str]:
            logical = f"{ev.source}:{normalize_sector_name(ev.source_news or ev.title)}"
            return (normalize_sector_name(ev.sector), logical)

        def in_window(a: date, b: date) -> bool:
            return abs((a - b).days) <= 3

        # DB 活动行（同 source，窗口覆盖 target_date ± 3）
        active: dict[tuple[str, str], date] = {}
        try:
            db = DatabaseManager()
            with db.get_session() as session:
                rows = (
                    session.query(CatalystEventRecord)
                    .filter(
                        CatalystEventRecord.source == "llm_narrative",
                        CatalystEventRecord.event_date >= target_date - timedelta(days=3),
                        CatalystEventRecord.event_date <= target_date + timedelta(days=CATALYST_WINDOW_DAYS),
                    )
                    .all()
                )
            for row in rows:
                active.setdefault(
                    (normalize_sector_name(row.sector), f"llm_narrative:{normalize_sector_name(row.source_news or row.title)}"),
                    row.event_date,
                )
        except Exception as exc:  # noqa: BLE001 — 读失败时退化为仅批内去重
            logger.warning("[CatalystCalendar] 逻辑事件读取失败（仅批内去重）: %s", exc)

        kept: list[CatalystEvent] = []
        batch: dict[tuple[str, str], CatalystEvent] = {}
        dropped = 0
        for ev in events:
            if ev.source != "llm_narrative":
                kept.append(ev)
                continue
            key = key_of(ev)
            existing_date = active.get(key)
            if existing_date is not None and in_window(existing_date, ev.event_date):
                dropped += 1
                continue
            prior = batch.get(key)
            if prior is not None and in_window(prior.event_date, ev.event_date):
                if ev.event_date < prior.event_date:
                    batch[key] = ev
                elif ev.event_date == prior.event_date and ev.confidence > prior.confidence:
                    batch[key] = ev
                dropped += 1
                continue
            batch[key] = ev
            kept.append(ev)

        if dropped:
            logger.info("[CatalystCalendar] 逻辑事件去重: 丢弃 %d 条 llm_narrative 重复行", dropped)
        # 批内替换：kept 中保留最后一次选中的对象
        kept_ids = {id(ev) for ev in batch.values()}
        return [
            ev for ev in kept
            if ev.source != "llm_narrative" or id(ev) in kept_ids
        ]

    def _save_events(self, events: List[CatalystEvent], target_date: date, bar_complete: bool = True) -> None:
        """UPSERT 事件到 catalyst_events 表

        落库口径：给定事件全部写盘并注册 P6，不再做 T2 叙事批判过滤。
        """
        if not events:
            return

        from src.storage import DatabaseManager, CatalystEventRecord

        db = DatabaseManager()

        # 缺陷②：到期锤定到"首次入库日"（anchor），增量重跑命中的 UPDATE 分支不再续期，
        # 否则旧传导每日被刷新 expires_at → 霸屏不退出。drift 型（个股/全球传导类）
        # 额外把尾巴压到 3 交易日，其余沿用 14 日历日窗口。
        # T+1 留存（施工包 4.3）：至少覆盖 event_date 的下一个交易日，避免锚定日晚于
        # anchor+窗口时事件在发生前就被过期清理。
        def _expiry_for(event: CatalystEvent, anchor: date) -> date:
            t1_expiry = _trade_days_offset(event.event_date, 1)
            if event.category_tag == "drift":
                return max(
                    _trade_days_offset(anchor, CATALYST_DRIFT_TAIL_TRADE_DAYS),
                    t1_expiry,
                )
            return max(anchor + timedelta(days=CATALYST_WINDOW_DAYS), t1_expiry)

        with db.get_session() as session:
            for event in events:
                # A2 证据档：按 source 静态映射（一期未接 LLM 逐事件 tier，global/narrative=reported）。
                # 已知 source 一律按表赋值（否则 CatalystEvent 默认 reported 会掩盖 macro→confirmed）；
                # 未知 source 保留事件自带值（二期 LLM 逐事件 tier 接入后生效）。
                # 同时回写内存 event，供同轮 aggregator 排序消费（_compute_catalyst_score 读 evidence_tier）。
                eff_tier = CATALYST_SOURCE_TIER.get(
                    event.source, event.evidence_tier or CATALYST_TIER_DEFAULT
                )
                # Node 4 v3 日历行按条目标注证据档（官媒/交易所/一手发布 confirmed），
                # 其余 source 仍以静态 source→tier 表为准（不改变既有路由权重）。
                if event.source == "node4_event" and event.evidence_tier in (
                    "confirmed", "reported", "rumor",
                ):
                    eff_tier = event.evidence_tier
                event.evidence_tier = eff_tier
                # T5 扇出序列化（空列表 → NULL，表示未对齐）
                sectors_payload = (
                    json.dumps(event.affected_sectors, ensure_ascii=False)
                    if event.affected_sectors else None
                )
                # Node 4 v3 日历契约列（空列表 → NULL）
                matched_evidence_payload = (
                    json.dumps(list(event.matched_evidence_ids), ensure_ascii=False)
                    if event.matched_evidence_ids else None
                )
                # 查询是否已存在
                existing = (
                    session.query(CatalystEventRecord)
                    .filter(CatalystEventRecord.event_id == event.event_id)
                    .first()
                )

                if existing:
                    # 更新现有记录（同日重跑幂等刷新）
                    existing.event_type = event.event_type
                    existing.source = event.source
                    existing.sector = event.sector
                    existing.title = event.title
                    existing.event_date = event.event_date
                    existing.category_tag = event.category_tag
                    existing.impact_level = event.impact_level
                    existing.consensus_expectation = event.consensus_expectation
                    existing.direction = event.direction
                    existing.confidence = event.confidence
                    existing.is_global = event.is_global
                    existing.source_news = event.source_news
                    existing.affected_sectors = sectors_payload
                    existing.evidence_tier = eff_tier
                    existing.source_url = event.source_url
                    existing.is_scheduled = bool(event.is_scheduled)
                    existing.is_quantified = bool(event.is_quantified)
                    existing.schedule_basis = event.schedule_basis or None
                    existing.last_matched_cluster_id = event.last_matched_cluster_id
                    existing.matched_evidence_ids = matched_evidence_payload
                    # 缺陷②：不再刷新 expires_at——保留首次入库时的到期日，
                    # 使旧事件按原窗口自然过期（仅靠 INSERT 设定到期日）。
                    existing.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
                else:
                    # 创建新记录
                    new_record = CatalystEventRecord(
                        event_id=event.event_id,
                        event_type=event.event_type,
                        source=event.source,
                        sector=event.sector,
                        title=event.title,
                        event_date=event.event_date,
                        category_tag=event.category_tag,
                        impact_level=event.impact_level,
                        consensus_expectation=event.consensus_expectation,
                        direction=event.direction,
                        confidence=event.confidence,
                        is_global=event.is_global,
                        source_news=event.source_news,
                        affected_sectors=sectors_payload,
                        evidence_tier=eff_tier,
                        source_url=event.source_url,
                        is_scheduled=bool(event.is_scheduled),
                        is_quantified=bool(event.is_quantified),
                        schedule_basis=event.schedule_basis or None,
                        last_matched_cluster_id=event.last_matched_cluster_id,
                        matched_evidence_ids=matched_evidence_payload,
                        expires_at=_expiry_for(event, target_date),
                    )
                    session.add(new_record)

            session.commit()

        logger.debug("[CatalystCalendar] 持久化 %d 事件", len(events))

        # P6: 同步注册到兑现归档表（与落库同口径）
        try:
            from src.got.catalyst_realization import CatalystRealizationTracker
            tracker = CatalystRealizationTracker()
            for event in events:
                tracker.register_event(event, source_type="forward", bar_complete=bar_complete)
        except Exception as exc:
            logger.warning("[CatalystCalendar] P6 注册失败（已降级）: %s", exc)

    def _cleanup_stale_events(self, events: List[CatalystEvent], target_date: date) -> None:
        """全量重建清理：删除过期记录 + 本次未再生成的 global_map/llm_narrative 残留

        来源降级护栏（2026-08-31）：某来源本次产出为 0 可能是降级（如 LLM 模块缺失）
        而非"无事件"，此时删除该来源存量会误伤有效日历；只清理本次有产出的来源。
        例外（2026-10-21 实测）：`global_map` 是纯规则映射、`global_manual` 是静态人工
        目录，产出 0 = 当日无命中而非降级——两者无条件参与残留清理，否则全量重建后
        旧行仍留在库中，同一交易日再跑（增量 `_load_active_events`）会把它们原样载回。
        结构化事件（akshare_*）event_id 幂等，不在此主动删除；`macro_rule` 仅在
        宏观日历退出（`GOT_MACRO_CALENDAR_ENABLED=false`）时纳入清理（P6 兑现记录
        在 catalyst_realizations 另一张表，不受影响）。
        """
        from src.storage import DatabaseManager, CatalystEventRecord
        db = DatabaseManager()
        valid_ids = {e.event_id for e in events}

        # 本次有产出的非结构化来源（未产出来源的存量跳过清理）
        produced_sources = sorted({
            e.source for e in events
            if e.source in ("global_map", "global_manual", "llm_narrative")
        })
        # 确定性来源无条件纳入（见 docstring 例外说明）。
        # node4_event（Node 4 v3 日历写入）显式豁免自动残留清理：其行由 Node 4 全量簇匹配
        # 维护，只按 expires_at < target_date 过期淘汰；不参与「本次未再生成」删除。
        source_set = set(produced_sources) | {"global_map", "global_manual"}
        source_set.discard("node4_event")
        produced_sources = sorted(source_set)
        # 宏观日历退出是配置级动作：即使当轮日历零产出（下面 skip_stale_cleanup
        # 护栏会跳常规残留清理），存量 macro_rule 也必须清掉，不能等下一次有产出。
        macro_disabled = not GOT_MACRO_CALENDAR_ENABLED

        # R4 护栏：重建结果为空（数据源全面降级）时不清理残留，
        # 否则 ~event_id.in_(空集) 恒真，会把全部 global_map/llm_narrative 删光；
        # 过期记录仍正常清理（与旧行为一致）
        skip_stale_cleanup = not valid_ids
        if skip_stale_cleanup:
            logger.warning(
                "[CatalystCalendar] 全量重建结果为空，跳过残留清理（防误删全表）"
            )

        with db.get_session() as session:
            expired_count = session.query(CatalystEventRecord).filter(
                CatalystEventRecord.expires_at < target_date
            ).delete(synchronize_session=False)

            macro_disabled_count = 0
            if macro_disabled:
                macro_disabled_count = session.query(CatalystEventRecord).filter(
                    CatalystEventRecord.source == "macro_rule"
                ).delete(synchronize_session=False)

            if skip_stale_cleanup or not produced_sources:
                stale_count = 0
            else:
                stale_count = session.query(CatalystEventRecord).filter(
                    CatalystEventRecord.source.in_(produced_sources),
                    ~CatalystEventRecord.event_id.in_(valid_ids),
                ).delete(synchronize_session=False)
            session.commit()

        logger.info(
            "[CatalystCalendar] 全量重建清理: 过期=%d, 残留=%d, 宏观退出=%d",
            expired_count, stale_count, macro_disabled_count,
        )

    def _load_active_events(self, target_date: date) -> List[CatalystEvent]:
        """加载前瞻窗口内的有效事件：expires_at >= target_date 且
        event_date >= 上一交易日（T+1 留存地板）。

        2026-10-21 修正：旧口径只按 expires_at 过滤，**已过事件日**的记录会继续留在
        前瞻日历里（1021 归档实测：社融 10-13 ×2、LPR 10-20 ×2 仍出现在 10-21 日历，
        且增量路径每日原样重发，用户读到的就是「持续传导的旧事件还在」）。
        日历是前瞻窗口（target_date ~ +CATALYST_WINDOW_DAYS），已过事件属 P6 兑现追踪
        范畴；剔除后同一事件只在事件日当天出现，次日即落历。

        施工包 4.3（T+1 留存）：事件日次日的增量/全量加载仍需可见一次（T+1），
        故保留 `event_date >= _previous_trading_day(target_date)`；早于上一交易日才剔除。
        """
        from src.storage import DatabaseManager, CatalystEventRecord
        db = DatabaseManager()

        with db.get_session() as session:
            rows = (
                session.query(CatalystEventRecord)
                .filter(CatalystEventRecord.expires_at >= target_date)
                .all()
            )

        floor = _previous_trading_day(target_date)
        records = [r for r in rows if r.event_date >= floor]
        dropped = len(rows) - len(records)
        if dropped:
            logger.info(
                "[CatalystCalendar] T+1 窗口剔除早于上一交易日记录: %d/%d"
                "（target=%s, floor=%s）",
                dropped, len(rows), target_date, floor,
            )
        if not GOT_MACRO_CALENDAR_ENABLED:
            kept = [r for r in records if getattr(r, "source", "") != "macro_rule"]
            if len(kept) != len(records):
                logger.debug(
                    "[CatalystCalendar] 宏观日历已退出，增量加载跳过 %d 条 macro_rule",
                    len(records) - len(kept),
                )
            records = kept

        events = [
            CatalystEvent(
                event_id=r.event_id,
                event_date=r.event_date,
                event_type=r.event_type,
                title=r.title,
                sector=r.sector,
                impact_level=r.impact_level,
                direction=r.direction,
                confidence=r.confidence,
                consensus_expectation=r.consensus_expectation or "",
                source=r.source,
                category_tag=r.category_tag or "",
                # A1 回读：旧记录无 evidence_tier 列/NULL → 默认 reported（向后兼容）
                evidence_tier=(getattr(r, "evidence_tier", None) or CATALYST_TIER_DEFAULT),
                source_url=getattr(r, "source_url", None),
                is_global=r.is_global or False,
                source_news=r.source_news,
                # T5 扇出回填：旧记录无该列/空值 → 空列表，增量路径不会重复对齐已有值的事件；
                # 对齐层只处理 affected_sectors 为空的事件，因此旧记录仍可被后续全量对齐补齐。
                affected_sectors=(
                    json.loads(r.affected_sectors)
                    if getattr(r, "affected_sectors", None) else []
                ),
                # Node 4 v3 日历契约列回读：legacy 行缺列/NULL → 默认值
                is_scheduled=bool(getattr(r, "is_scheduled", False)),
                is_quantified=bool(getattr(r, "is_quantified", False)),
                schedule_basis=(getattr(r, "schedule_basis", None) or ""),
                last_matched_cluster_id=getattr(r, "last_matched_cluster_id", None),
                matched_evidence_ids=_parse_json_str_list(
                    getattr(r, "matched_evidence_ids", None)
                ),
            )
            for r in records
        ]
        return annotate_event_timing(events, target_date)

    # =================================================================
    # 辅助
    # =================================================================

    def _load_recent_news_events(self, days: int = 7) -> List[NewsEvent]:
        """从 Node4EventRecord 加载最近 N 天的事件（供全球映射和 LLM 消费）"""
        from src.storage import DatabaseManager, Node4EventRecord
        db = DatabaseManager()
        cutoff = date.today() - timedelta(days=days)

        with db.get_session() as session:
            records = (
                session.query(Node4EventRecord)
                .filter(
                    Node4EventRecord.last_seen >= cutoff,
                    Node4EventRecord.lifecycle_state.in_(["emerging", "fermenting", "peak"]),
                )
                .all()
            )

        return [
            NewsEvent(
                event_type=r.category or "industry",
                title=r.title,
                summary=r.title,
                impact_level="high" if (r.significance_score or 0) > 0.5 else "medium",
                sentiment="neutral",
                event_id=r.event_id,
                lifecycle_state=r.lifecycle_state,
                mention_count=r.mention_count,
                first_seen=str(r.first_seen) if r.first_seen else None,
                # NewsEvent.source_count 有 ge=1 约束；历史行 sources_seen 为空时不得让整条
                # 加载失败（否则 global_map/Node 4 昨日补读会被一行 legacy 数据静默禁用）
                source_count=max(1, len(r.get_sources_seen())),
            )
            for r in records
        ]

    @staticmethod
    def _deduplicate(events: List[CatalystEvent]) -> List[CatalystEvent]:
        """同 sector+date 保留 impact_level 最高的事件（宏观事件不参与，由调用侧分流）"""
        best: Dict[Tuple[str, date], CatalystEvent] = {}
        for event in events:
            key = (event.sector, event.event_date)
            if key not in best or event.impact_level > best[key].impact_level:
                best[key] = event
        return list(best.values())


# =============================================================================
# Node 4 v3.0 日历匹配 / 富化 / 新建（Phase 3 轨 B）
# =============================================================================

_CALENDAR_MATCH_COSINE_THRESHOLD = 0.82
_CALENDAR_MATCH_TEXT_THRESHOLD = 0.50
_V3_CONFIRMED_SOURCE_TYPES = frozenset({"gov", "stats", "announcement", "global_tech"})
_V3_MACRO_SUBSTANTIVE_TIERS = frozenset({"L3", "L4"})
_V3_IMPACT_BY_MAGNITUDE = {"L4": 3, "L3": 2, "L2": 1, "L1": 1}


def _v3_text(value: Any) -> str:
    return str(value or "").strip()


def _v3_unique_strs(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        items: List[Any] = [value]
    elif isinstance(value, Mapping):
        items = list(value.values())
    else:
        try:
            items = list(value)
        except TypeError:
            items = [value]
    out: List[str] = []
    for item in items:
        text = _v3_text(item)
        if text and text not in out:
            out.append(text)
    return out


def _v3_confidence(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return max(0.0, min(1.0, float(default)))
    if number != number:  # NaN
        return max(0.0, min(1.0, float(default)))
    return max(0.0, min(1.0, number))


def _v3_cosine_similarity(a: Any, b: Any) -> float:
    try:
        va = [float(x) for x in a]
        vb = [float(x) for x in b]
    except (TypeError, ValueError):
        return 0.0
    if not va or len(va) != len(vb):
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for x, y in zip(va, vb):
        if x != x or y != y:
            return 0.0
        dot += x * y
        norm_a += x * x
        norm_b += y * y
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    return dot / ((norm_a ** 0.5) * (norm_b ** 0.5))


def _v3_jaccard_similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    bigrams_a = {a[i:i + 2] for i in range(len(a) - 1)}
    bigrams_b = {b[i:i + 2] for i in range(len(b) - 1)}
    if not bigrams_a or not bigrams_b:
        return 0.0
    return len(bigrams_a & bigrams_b) / len(bigrams_a | bigrams_b)


def _v3_event_match_text(event: CatalystEvent) -> str:
    source_news = _normalize_match_title(getattr(event, "source_news", "") or "")
    if source_news:
        return source_news
    return _normalize_match_title(
        f"{getattr(event, 'title', '') or ''} {getattr(event, 'sector', '') or ''}"
    )


def _v3_event_embedding(event: CatalystEvent, index: int, event_embeddings: Any) -> Any:
    if event_embeddings is None:
        return None
    if isinstance(event_embeddings, Mapping):
        return event_embeddings.get(event.event_id)
    if isinstance(event_embeddings, Sequence) and not isinstance(
        event_embeddings, (str, bytes)
    ):
        if 0 <= index < len(event_embeddings):
            return event_embeddings[index]
    return None


def match_calendar_event(
    text: Any,
    existing_events: Optional[Sequence[CatalystEvent]],
    *,
    cluster_embedding: Optional[Sequence[float]] = None,
    event_embeddings: Any = None,
) -> Optional[CatalystEvent]:
    """全量簇 → 已有 CatalystEvent 匹配。

    优先复用聚类 embedding 余弦相似度（阈值 0.82）；无可比 embedding 时降级为
    归一化标题 Jaccard（char bigram，阈值 0.50）。事件侧文本优先
    ``normalize_title(source_news)``，为空回退 ``normalize_title(f"{title} {sector}")``。
    仅按标题/行业文本匹配，不使用 ``board_code``。
    """
    events = [event for event in (existing_events or []) if event is not None]
    if not events:
        return None

    if cluster_embedding is not None and event_embeddings:
        best_event: Optional[CatalystEvent] = None
        best_score = -1.0
        any_vector = False
        for index, event in enumerate(events):
            vector = _v3_event_embedding(event, index, event_embeddings)
            if vector is None:
                continue
            any_vector = True
            score = _v3_cosine_similarity(cluster_embedding, vector)
            if score >= _CALENDAR_MATCH_COSINE_THRESHOLD and score > best_score:
                best_score = score
                best_event = event
        if any_vector:
            return best_event

    normalized = _normalize_match_title(text or "")
    if not normalized:
        return None
    best_event = None
    best_score = 0.0
    for event in events:
        candidate = _v3_event_match_text(event)
        if not candidate:
            continue
        score = _v3_jaccard_similarity(normalized, candidate)
        if score >= _CALENDAR_MATCH_TEXT_THRESHOLD and score > best_score:
            best_score = score
            best_event = event
    return best_event


def enrich_existing_event(
    existing_event: CatalystEvent, v3_event: Mapping[str, Any]
) -> CatalystEvent:
    """用命中的 v3 簇富化已有日历事件（返回副本，不改原对象）。

    更新 ``source_news``（非空 title）、``source_url``（存在时）、
    ``confidence = max(old, raw)``、``last_matched_cluster_id``、
    ``matched_evidence_ids`` 与 ``is_scheduled/is_quantified/schedule_basis``（提供时）；
    保留 ``event_id / event_date / sector / direction``。
    """
    raw = v3_event if isinstance(v3_event, Mapping) else {}
    updates: Dict[str, Any] = {}

    title = _v3_text(raw.get("title")) or _v3_text(raw.get("source_news"))
    if title:
        updates["source_news"] = title

    source_url = _v3_text(raw.get("source_url")) or _v3_text(raw.get("url"))
    if source_url:
        updates["source_url"] = source_url

    if raw.get("confidence") is not None:
        old_confidence = _v3_confidence(getattr(existing_event, "confidence", 0.0), 0.0)
        new_confidence = _v3_confidence(raw.get("confidence"), old_confidence)
        updates["confidence"] = max(old_confidence, new_confidence)

    cluster_id = _v3_text(raw.get("cluster_id"))
    if cluster_id:
        updates["last_matched_cluster_id"] = cluster_id

    if "evidence_ids" in raw and raw.get("evidence_ids") is not None:
        updates["matched_evidence_ids"] = _v3_unique_strs(raw.get("evidence_ids"))

    if raw.get("is_scheduled") is not None:
        updates["is_scheduled"] = bool(raw.get("is_scheduled"))
    if raw.get("is_quantified") is not None:
        updates["is_quantified"] = bool(raw.get("is_quantified"))
    schedule_basis = _v3_text(raw.get("schedule_basis"))
    if schedule_basis:
        updates["schedule_basis"] = schedule_basis

    return existing_event.model_copy(update=updates)


def _v3_parse_event_date(value: Any) -> Optional[date]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = _v3_text(value)
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _v3_representative_title(raw: Mapping[str, Any]) -> str:
    for key in (
        "source_news",
        "representative_title",
        "first_title",
        "cluster_representative_title",
    ):
        text = _v3_text(raw.get(key))
        if text:
            return text
    for key in ("titles", "member_titles"):
        value = raw.get(key)
        if isinstance(value, str):
            text = _v3_text(value)
            if text:
                return text
        elif isinstance(value, (list, tuple)):
            for item in value:
                text = _v3_text(item)
                if text:
                    return text
    return ""


def _v3_is_macro_policy(raw: Mapping[str, Any]) -> bool:
    return _v3_text(raw.get("event_bucket")).lower() == "macro_policy"


def _v3_category_tag(raw: Mapping[str, Any], title: str) -> str:
    bucket = _v3_text(raw.get("event_bucket")).lower()
    event_type = _v3_text(raw.get("event_type")).lower()
    haystack = f"{title} {_v3_text(raw.get('summary'))}"
    if bucket == "macro_policy" or event_type in ("macro", "policy", "meeting"):
        return "binary"
    if any(
        keyword in haystack
        for keyword in ("发布会", "政策", "会议", "表决", "听证", "宏观")
    ):
        return "binary"
    return "drift"


def _v3_direction(raw: Mapping[str, Any]) -> str:
    direction = _v3_text(raw.get("direction")).lower()
    if direction in ("positive", "negative", "binary"):
        return direction
    if direction == "neutral":
        # 中性政策/会议类事件按二元事件处理
        return "binary"
    return "positive"


def _v3_event_type(raw: Mapping[str, Any], source_type: str) -> str:
    if _v3_is_macro_policy(raw):
        return "macro"
    if source_type in ("global_tech", "global"):
        return "global"
    return "narrative"


def _v3_impact_level(raw: Mapping[str, Any]) -> int:
    magnitude = _v3_text(raw.get("magnitude_tier")).upper()
    return _V3_IMPACT_BY_MAGNITUDE.get(magnitude, 1)


def _v3_evidence_tier(raw: Mapping[str, Any], source_type: str) -> str:
    effective = source_type or _infer_source_type(raw.get("source")).lower()
    if effective in _V3_CONFIRMED_SOURCE_TYPES:
        return "confirmed"
    return "reported"


def _v3_build_calendar_event(
    raw: Mapping[str, Any], event_date: date
) -> Optional[CatalystEvent]:
    title = _v3_text(raw.get("title")) or _v3_text(raw.get("summary"))
    if not title:
        return None
    cluster_id = _v3_text(raw.get("cluster_id"))
    if not cluster_id:
        return None

    board_codes = _v3_unique_strs(raw.get("board_codes"))
    board_names_raw = raw.get("board_names")
    board_names: Dict[str, str] = {}
    if isinstance(board_names_raw, Mapping):
        for code, name in board_names_raw.items():
            code_text = _v3_text(code)
            name_text = _v3_text(name)
            if code_text and name_text:
                board_names[code_text] = name_text
    primary_board = _v3_text(raw.get("event_primary_board")) or (
        board_codes[0] if board_codes else ""
    )
    bucket = _v3_text(raw.get("event_bucket")).lower()
    is_macro_row = bucket == "macro_policy" and not board_codes

    sector_name = board_names.get(primary_board, "") if primary_board else ""
    if not sector_name:
        if board_names:
            sector_name = next(iter(board_names.values()))
        elif is_macro_row:
            sector_name = "宏观"
        elif primary_board:
            sector_name = primary_board
        else:
            sector_name = "宏观" if _v3_is_macro_policy(raw) else "未映射"

    affected_sectors = (
        [] if is_macro_row else list(dict.fromkeys(board_names.values()))
    )
    source_type = _v3_text(raw.get("source_type")).lower()
    if not source_type:
        source_type = _infer_source_type(raw.get("source")).lower()

    source_news = _v3_representative_title(raw) or title
    consensus = _v3_text(raw.get("consensus_expectation")) or title
    return CatalystEvent(
        event_id=f"node4:{cluster_id}:{event_date.isoformat()}",
        event_date=event_date,
        event_type=_v3_event_type(raw, source_type),
        title=title,
        sector=sector_name,
        board_code=None if is_macro_row else (primary_board or None),
        impact_level=_v3_impact_level(raw),
        direction=_v3_direction(raw),
        confidence=_v3_confidence(raw.get("confidence"), 0.0),
        consensus_expectation=consensus,
        source="node4_event",
        category_tag=_v3_category_tag(raw, title),
        is_global=source_type == "global_tech",
        source_news=source_news,
        evidence_tier=_v3_evidence_tier(raw, source_type),
        source_url=_v3_text(raw.get("source_url")) or _v3_text(raw.get("url")) or None,
        affected_sectors=affected_sectors,
        is_scheduled=True,
        is_quantified=bool(raw.get("is_quantified")),
        schedule_basis=_v3_text(raw.get("schedule_basis")) or "llm_narrative",
        last_matched_cluster_id=cluster_id,
        matched_evidence_ids=_v3_unique_strs(raw.get("evidence_ids")),
    )


def _v3_replace_event(events: List[CatalystEvent], replacement: CatalystEvent) -> None:
    for index, item in enumerate(events):
        if item.event_id == replacement.event_id:
            events[index] = replacement
            return
    events.append(replacement)


def apply_v3_calendar_events(
    events: Optional[Sequence[Mapping[str, Any]]],
    *,
    target_date: date,
    bar_complete: bool = True,
    existing_events: Optional[Sequence[CatalystEvent]] = None,
    builder: Any = None,
) -> Dict[str, Any]:
    """应用 Node 4 v3 全量簇到催化剂日历（轨 B）。

    - 全量簇匹配已有日历（标题/行业文本，不使用 ``board_code``）：命中即富化并回写；
    - 未命中且 ``is_scheduled``、明确未来日期（``event_date > target_date``）、
      非 ``macro_only``、满足板块或 L3/L4 实质宏观政策 → 新建 ``node4_event`` 行；
    - 持久化复用 ``builder._save_events``；异常 fail-open 返回 ``status="degraded"``；
    - ``priced_in_watch`` 仅 trace：``is_scheduled`` 且相位 ``landing``。
    """
    summary: Dict[str, Any] = {
        "status": "ok",
        "created": 0,
        "enriched": 0,
        "skipped_existing": 0,
        "skipped_macro_only": 0,
        "skipped_no_future_date": 0,
        "priced_in_watch": [],
    }
    if isinstance(target_date, datetime):
        target_date = target_date.date()
    if not isinstance(target_date, date):
        summary["status"] = "degraded"
        logger.warning("[CatalystCalendar] v3 日历应用缺少合法 target_date（已降级跳过）")
        return summary

    active_builder = builder
    try:
        if existing_events is None:
            if active_builder is None:
                active_builder = CatalystCalendarBuilder()
            current_existing = list(active_builder._load_active_events(target_date) or [])
        else:
            current_existing = [event for event in existing_events if event is not None]

        existing_by_id = {event.event_id: event for event in current_existing}
        enriched_by_id: Dict[str, CatalystEvent] = {}
        created_events: List[CatalystEvent] = []
        created_ids: Set[str] = set()
        priced_seen: Set[Tuple[str, str]] = set()

        for raw in events or []:
            if not isinstance(raw, Mapping):
                continue
            cluster_id = _v3_text(raw.get("cluster_id"))
            raw_date = _v3_parse_event_date(raw.get("event_date"))
            is_scheduled = bool(raw.get("is_scheduled"))

            if is_scheduled and raw_date is not None and cluster_id:
                days = _signed_trading_day_distance(target_date, raw_date)
                phase = _event_phase_for_distance(days)
                if phase == "landing":
                    dedupe_key = (cluster_id, raw_date.isoformat())
                    if dedupe_key not in priced_seen:
                        priced_seen.add(dedupe_key)
                        summary["priced_in_watch"].append({
                            "cluster_id": cluster_id,
                            "event_date": raw_date.isoformat(),
                            "event_phase": phase,
                        })

            match_text = (
                _v3_text(raw.get("title"))
                or _v3_text(raw.get("source_news"))
                or _v3_text(raw.get("summary"))
            )
            matched = match_calendar_event(match_text, current_existing)
            if matched is not None:
                enriched = enrich_existing_event(matched, raw)
                _v3_replace_event(current_existing, enriched)
                existing_by_id[enriched.event_id] = enriched
                if matched.event_id in created_ids:
                    _v3_replace_event(created_events, enriched)
                else:
                    enriched_by_id[enriched.event_id] = enriched
                if is_scheduled:
                    summary["skipped_existing"] += 1
                continue

            if not is_scheduled:
                continue
            if raw_date is None or raw_date <= target_date:
                summary["skipped_no_future_date"] += 1
                continue
            if _v3_text(raw.get("relevance_tier")).lower() == "macro_only":
                summary["skipped_macro_only"] += 1
                continue

            board_codes = _v3_unique_strs(raw.get("board_codes"))
            bucket = _v3_text(raw.get("event_bucket")).lower()
            magnitude = _v3_text(raw.get("magnitude_tier")).upper()
            substantive_macro = (
                bucket == "macro_policy" and magnitude in _V3_MACRO_SUBSTANTIVE_TIERS
            )
            if not board_codes and not substantive_macro:
                continue

            new_event = _v3_build_calendar_event(raw, raw_date)
            if new_event is None:
                continue
            if new_event.event_id in existing_by_id or new_event.event_id in created_ids:
                summary["skipped_existing"] += 1
                continue
            created_ids.add(new_event.event_id)
            created_events.append(new_event)
            existing_by_id[new_event.event_id] = new_event
            current_existing.append(new_event)

        annotate_event_timing(created_events, target_date)
        summary["created"] = len(created_events)
        summary["enriched"] = len(enriched_by_id)

        to_save: List[CatalystEvent] = list(enriched_by_id.values()) + [
            event for event in created_events if event.event_id not in enriched_by_id
        ]
        if to_save:
            if active_builder is None:
                active_builder = CatalystCalendarBuilder()
            active_builder._save_events(to_save, target_date, bar_complete=bar_complete)
        return summary
    except Exception as exc:
        logger.warning("[CatalystCalendar] v3 日历应用失败（已降级）: %s", exc)
        summary["status"] = "degraded"
        return summary

