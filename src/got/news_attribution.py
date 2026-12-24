# -*- coding: utf-8 -*-
"""Node 4 v2.5：AI 新闻→短名单板块归属（Phase 1）。

定位：**证据供数**，不改变 Node 4 全局 12+8 通道。机械聚簇（`news_retrieval`）后，
把「簇 × K=30 板块白名单」交给 LLM 做粗归属，再按板块批细审；输出
`NewsContext.board_news_evidence` 供 A6（开关 `GOT_A6_BOARD_NEWS`）消费。

护栏（§2.2）：
- 板块/簇 ID 白名单；
- 证据闭包（`evidence_index` 必须指向簇内真实标题）；
- 负面新闻全量判定（禁止因负面省略）；
- 单簇归属上限（默认 6）；
- temperature 0、prompt hash、响应归档；
- 分片失败重试不放大：超预算降级为 `unread_clusters`，全失败判 `day_void`。

本模块不直接读环境变量；参数由调用方（orchestrator/回测脚本）从 policy 注入，
保证回放可复现。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Awaitable, Callable, Iterable, Mapping, Optional, Sequence
from zoneinfo import ZoneInfo

from src.got.board_aliases import sector_name_variants
from src.got.news_retrieval import NewsCluster, index_news_clusters

logger = logging.getLogger(__name__)

# LLM 回调： (task_id, prompt, max_tokens) -> 文本；失败返回空串。
LLMCall = Callable[[str, str, int], Awaitable[str]]

ATTRIBUTION_TASK = "node4.board_attribution"
ATTRIBUTION_REVIEW_TASK = "node4.board_attribution_review"
PRICE_FILTER_TASK = "node4.price_filter"
REVIEW_MAX_TOKENS = 1600
SHARD_MAX_TOKENS = 2400
DIRECTIONS = ("positive", "negative", "neutral")
EVENT_TYPES = ("policy", "earnings", "order", "supply", "price_action", "other")


@dataclass(frozen=True)
class BoardContext:
    """归属白名单的一行（只作标签空间，不作查询过滤）。"""

    code: str
    name: str
    aliases: tuple[str, ...] = ()
    family: str = ""
    description: str = ""


@dataclass
class AttributionResult:
    board_news_evidence: dict[str, list[dict]] = field(default_factory=dict)
    board_attribution_coverage: dict = field(default_factory=dict)
    attribution_trace: dict = field(default_factory=dict)
    unread_clusters: list[str] = field(default_factory=list)
    day_void: bool = False


# =============================================================================
# 机械预处理
# =============================================================================

ROLLING_WINDOW_TZ = "Asia/Shanghai"
ROLLING_WINDOW_START_HOUR = 15
ROLLING_WINDOW_END_HOUR = 13
ROLLING_WINDOW_END_MINUTE = 30
ROLLING_WINDOW_MAX_LOOKBACK_DAYS = 10


def previous_trading_day(
    as_of: date,
    *,
    is_trading_day: Optional[Callable[[date], bool]] = None,
) -> date:
    """返回 `as_of` 之前最近的交易日（不含 `as_of` 当天）。

    日历不可用或调用异常时 fail-open 到 `as_of - 1` 个自然日；周末/节假日
    由 `src.core.trading_calendar.is_market_open("cn", ...)` 向前逐日回退。
    """
    candidate = as_of - timedelta(days=1)
    checker = is_trading_day
    if checker is None:
        try:
            from src.core import trading_calendar

            checker = lambda d: bool(trading_calendar.is_market_open("cn", d))
        except Exception:  # noqa: BLE001 — 日历不可用 fail-open
            return candidate

    for _ in range(ROLLING_WINDOW_MAX_LOOKBACK_DAYS):
        try:
            if checker(candidate):
                return candidate
        except Exception:  # noqa: BLE001 — 日历异常 fail-open
            return as_of - timedelta(days=1)
        candidate -= timedelta(days=1)
    return as_of - timedelta(days=1)


def _to_utc_naive(dt: datetime) -> datetime:
    """aware datetime → UTC-naive（与 node4_raw_news.created_at 存储口径一致）。"""
    if dt.tzinfo is not None and dt.utcoffset() is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.replace(tzinfo=None)


def rolling_window_bounds_utc(
    as_of: date,
    *,
    is_trading_day: Optional[Callable[[date], bool]] = None,
    tz_name: str = ROLLING_WINDOW_TZ,
) -> tuple[datetime, datetime]:
    """返回 rolling 窗口的 UTC-naive 边界：前一交易日 15:00 → `as_of` 13:30（上海时间）。"""
    tz = ZoneInfo(tz_name)
    prev_day = previous_trading_day(as_of, is_trading_day=is_trading_day)
    start_local = datetime.combine(
        prev_day, time(ROLLING_WINDOW_START_HOUR, 0), tzinfo=tz,
    )
    end_local = datetime.combine(
        as_of, time(ROLLING_WINDOW_END_HOUR, ROLLING_WINDOW_END_MINUTE), tzinfo=tz,
    )
    return _to_utc_naive(start_local), _to_utc_naive(end_local)


def _raw_news_row_to_dict(row: Any) -> dict:
    """`node4_raw_news` ORM 行 → 统一回读形状（新旧列均容错）。"""
    from src.got.node4.normalization import infer_source_type

    fetched = getattr(row, "fetched_date", None)
    fetched_iso = fetched.isoformat() if hasattr(fetched, "isoformat") else (fetched or "")
    created_at = getattr(row, "created_at", None)
    if isinstance(created_at, datetime):
        created_at = created_at.strftime("%Y-%m-%d %H:%M:%S")
    else:
        created_at = str(created_at or "")
    raw_id = getattr(row, "id", None)
    source = getattr(row, "source", "") or ""
    title = getattr(row, "title_original", "") or ""
    published_at = getattr(row, "published_at", "") or ""
    return {
        "raw_id": raw_id,
        "id": raw_id,
        "raw_key": getattr(row, "raw_key", None) or "",
        "title": title,
        "title_original": title,
        "title_normalized": getattr(row, "title_normalized", "") or "",
        "source": source,
        "source_type": getattr(row, "source_type", None) or infer_source_type(source),
        "url": getattr(row, "url", "") or "",
        "published_at": published_at,
        "published_date": fetched_iso,
        "created_at": created_at,
        "fetched_date": fetched_iso,
        "snippet": getattr(row, "snippet", "") or "",
        "level": getattr(row, "level", "") or "",
        "is_important": bool(getattr(row, "is_important", 0)),
        "cluster_id": getattr(row, "cluster_id", None) or "",
        "is_digest": bool(getattr(row, "is_digest", 0)),
        "heat": getattr(row, "heat", None),
        "rank": getattr(row, "rank", None),
    }


def _coerce_utc_naive(value: Any) -> Optional[datetime]:
    """datetime 或 'YYYY-MM-DD HH:MM:SS' 字符串 → UTC-naive datetime。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return _to_utc_naive(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return _to_utc_naive(parsed)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def load_raw_news(
    as_of: date,
    *,
    limit: int = 4000,
    start_utc: Optional[datetime] = None,
    end_utc: Optional[datetime] = None,
    is_trading_day: Optional[Callable[[date], bool]] = None,
) -> list[dict]:
    """读 rolling 窗口内 `node4_raw_news`（Node 4 已落库的原始新闻）。

    窗口默认：前一交易日 15:00 → `as_of` 13:30（Asia/Shanghai），覆盖 T-1
    盘后到 T 日午盘落库的滚动新闻；`created_at` 以 UTC-naive 存储。
    旧行 `created_at IS NULL` 时仅按 `fetched_date == as_of` 兜底放行。
    只读；字段映射到 `news_retrieval` / 归属抽取需要的最小形状。表不可用返回 []（fail-open）。
    """
    try:
        from sqlalchemy import and_, or_

        from src.storage import DatabaseManager, Node4RawNewsRecord

        if start_utc is None or end_utc is None:
            computed_start, computed_end = rolling_window_bounds_utc(
                as_of, is_trading_day=is_trading_day,
            )
            start_utc = start_utc if start_utc is not None else computed_start
            end_utc = end_utc if end_utc is not None else computed_end

        with DatabaseManager().session_scope() as session:
            window_condition = and_(
                Node4RawNewsRecord.created_at.isnot(None),
                Node4RawNewsRecord.created_at >= start_utc,
                Node4RawNewsRecord.created_at <= end_utc,
            )
            legacy_null_condition = and_(
                Node4RawNewsRecord.created_at.is_(None),
                Node4RawNewsRecord.fetched_date == as_of,
            )
            rows = (
                session.query(Node4RawNewsRecord)
                .filter(or_(window_condition, legacy_null_condition))
                .order_by(
                    Node4RawNewsRecord.created_at.desc(),
                    Node4RawNewsRecord.id.desc(),
                )
                .limit(int(limit))
                .all()
            )
            return [
                _raw_news_row_to_dict(row)
                for row in rows
                if (getattr(row, "title_original", "") or "").strip()
            ]
    except Exception as exc:  # noqa: BLE001 — 归属是供数旁路，DB 失败不得阻断 GOT
        logger.warning("[Node 4][attribution] 读取 node4_raw_news 失败（返回空）: %s", exc)
        return []


def load_raw_news_window(
    start_utc: Any,
    end_utc: Any,
    limit: int = 8000,
) -> list[dict]:
    """72h 专用窗口回读（含正文/重要性/簇等全量列，fail-open 返回 []）。

    主条件：`published_at BETWEEN start_utc AND end_utc`；
    迟到补采兜底：`created_at BETWEEN start_utc AND end_utc` 且
    `published_at >= start_utc - 24h`。严格使用归一化 UTC-naive 字符串比较。
    """
    try:
        from sqlalchemy import and_, or_

        from src.storage import DatabaseManager, Node4RawNewsRecord

        start_dt = _coerce_utc_naive(start_utc)
        end_dt = _coerce_utc_naive(end_utc)
        if start_dt is None or end_dt is None:
            return []
        start_str = start_dt.strftime("%Y-%m-%d %H:%M:%S")
        end_str = end_dt.strftime("%Y-%m-%d %H:%M:%S")
        late_floor_str = (start_dt - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")

        with DatabaseManager().session_scope() as session:
            published_cond = and_(
                Node4RawNewsRecord.published_at >= start_str,
                Node4RawNewsRecord.published_at <= end_str,
            )
            late_cond = and_(
                Node4RawNewsRecord.created_at >= start_dt,
                Node4RawNewsRecord.created_at <= end_dt,
                Node4RawNewsRecord.published_at >= late_floor_str,
            )
            rows = (
                session.query(Node4RawNewsRecord)
                .filter(or_(published_cond, late_cond))
                .order_by(
                    Node4RawNewsRecord.published_at.desc(),
                    Node4RawNewsRecord.id.desc(),
                )
                .limit(int(limit))
                .all()
            )
            return [
                _raw_news_row_to_dict(row)
                for row in rows
                if (getattr(row, "title_original", "") or "").strip()
            ]
    except Exception as exc:  # noqa: BLE001 — 回读旁路 fail-open
        logger.warning("[Node 4][attribution] 读取 node4_raw_news 72h 窗口失败（返回空）: %s", exc)
        return []


def update_raw_news_cluster_ids(raw_key_to_cluster: Mapping[str, str]) -> int:
    """单事务按 `raw_key` 批量回写 `node4_raw_news.cluster_id`；fail-open 返回 0。"""
    pairs = [
        {"rk": str(raw_key).strip(), "cid": str(cluster_id).strip()}
        for raw_key, cluster_id in (raw_key_to_cluster or {}).items()
        if str(raw_key or "").strip() and str(cluster_id or "").strip()
    ]
    if not pairs:
        return 0
    try:
        from sqlalchemy import text
        from src.storage import DatabaseManager, Node4RawNewsRecord

        table_name = Node4RawNewsRecord.__tablename__
        stmt = text(f"UPDATE {table_name} SET cluster_id = :cid WHERE raw_key = :rk")
        updated_total = 0
        chunk_size = 500
        with DatabaseManager().session_scope() as session:
            for start in range(0, len(pairs), chunk_size):
                res = session.execute(stmt, pairs[start:start + chunk_size])
                rowcount = getattr(res, "rowcount", 0)
                if isinstance(rowcount, int) and rowcount > 0:
                    updated_total += rowcount
        return updated_total
    except Exception as exc:  # noqa: BLE001 — 回写失败不阻断聚类主流程
        logger.warning("[Node 4][attribution] 回写 cluster_id 失败（返回 0）: %s", exc)
        return 0


def build_board_context(shortlist: Sequence[Any]) -> list[BoardContext]:
    """从 Node 2 短名单行构造白名单（canonical ID = `SectorDetail.code`）。

    只收录有 code 的行：§2.3 不允许仅凭名称新建板块。
    """
    boards: list[BoardContext] = []
    seen: set[str] = set()
    for item in shortlist or []:
        code = str(_get(item, "code") or "").strip()
        name = str(_get(item, "name") or _get(item, "sector_name") or "").strip()
        if not code or not name or code in seen:
            continue
        seen.add(code)
        lifecycle = _get(item, "lifecycle")
        lane = _get(item, "lane_hint") or ""
        phase = _get(lifecycle, "continuous_phase") if lifecycle else None
        description = ", ".join(
            part for part in (f"lane={lane}" if lane else "", f"phase={phase}" if phase else "") if part
        ) or "Node 2 短名单"
        boards.append(BoardContext(
            code=code,
            name=name,
            aliases=tuple(sorted(sector_name_variants(name))),
            family=str(_get(item, "frame_group") or ""),
            description=description,
        ))
    return boards


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def cluster_titles(cluster: NewsCluster) -> list[str]:
    """簇内可见标题（代表 + 去重成员，最多 3 条）——证据闭包的合法取值域。"""
    titles = [(cluster.representative.get("title") or "").strip()]
    for member in cluster.members:
        title = (member.get("title") or "").strip()
        if title and title not in titles:
            titles.append(title)
        if len(titles) >= 3:
            break
    return [title for title in titles if title]


def make_attribution_shards(
    clusters: Sequence[NewsCluster],
    *,
    max_clusters: int = 50,
    max_chars: int = 24000,
) -> list[list[NewsCluster]]:
    """机械分片：按 cluster_id 排序后连续切片，**不按关键词/实体/日龄切**。

    保证每个簇恰好被一片读到；单簇超预算时仍独立成片（覆盖优先）。
    """
    ordered = sorted(clusters, key=lambda c: c.cluster_id)
    shards: list[list[NewsCluster]] = []
    current: list[NewsCluster] = []
    chars = 0
    for cluster in ordered:
        cost = sum(len(t) for t in cluster_titles(cluster)) + 80
        if current and (len(current) >= max_clusters or chars + cost > max_chars):
            shards.append(current)
            current, chars = [], 0
        current.append(cluster)
        chars += cost
    if current:
        shards.append(current)
    return shards


def _parse_json(text: str) -> Optional[dict]:
    content = re.sub(r"```(?:json)?\s*", "", (text or "").strip()).strip()
    if not content:
        return None
    try:
        parsed = json.loads(content)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", content, re.DOTALL)
        if not match:
            return None
        try:
            parsed = json.loads(match.group(0))
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None


def _float_between(value: Any, low: float, high: float) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if low <= number <= high else None


def _int_between(value: Any, low: int, high: int) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if low <= number <= high else None


# =============================================================================
# Prompt
# =============================================================================

def build_attribution_prompt(
    shard: Sequence[NewsCluster],
    boards: Sequence[BoardContext],
    *,
    shard_no: int,
    shard_total: int,
    cluster_cap: int = 6,
    strict: bool = False,
    price_filter: bool = False,
) -> str:
    board_lines = []
    for board in boards:
        aliases = "/".join(board.aliases) if board.aliases else "-"
        board_lines.append(
            f"- {board.code} | {board.name} | aliases={aliases} | family={board.family or '-'} | {board.description}"
        )
    cluster_lines = []
    for cluster in shard:
        titles = cluster_titles(cluster) or ["(无标题)"]
        numbered = " | ".join(f"{idx}) {title}" for idx, title in enumerate(titles, 1))
        cluster_lines.append(f"- [{cluster.cluster_id}] {numbered}")
    if strict:
        output_schema = (
            '{"attributions":[{"cluster_id":"...","board_code":"...","relevance":0.0,'
            '"direction":"positive|negative|neutral","impact":1,"confidence":0.0,'
            '"evidence_index":1,"event_type":"policy|earnings|order|supply|price_action|other"}],\n'
            ' "unread_cluster_ids":["..."]}'
        )
        event_rule = (
            "- `event_type` 必填：policy/earnings/order/supply 表示独立催化；"
            "price_action 表示新闻主要报道涨跌/涨停/收评/创新高等价格结果；other 为无法归类。\n"
        )
    else:
        output_schema = (
            '{"attributions":[{"cluster_id":"...","board_code":"...","relevance":0.0,'
            '"direction":"positive|negative|neutral","impact":1,"confidence":0.0,'
            '"evidence_index":1}],\n'
            ' "unread_cluster_ids":["..."]}'
        )
        event_rule = ""
    filter_rule = ""
    if price_filter:
        filter_rule = (
            "- 纯价格报道（仅描述涨跌/涨停/跌停/收评/早盘/资金流/板块走强走低），"
            "且没有具体政策、订单、业绩、供需、产能、审批、宏观数据等事实的，不输出 attribution。\n"
            "- 混合标题只要含具体事实/催化就保留，不要因为提到涨跌就剔除。\n"
            "- 负面催化仍必须保留，不得因负面省略。\n"
        )
    return f"""你是 A 股新闻→板块归属员。任务是把新闻事件簇归属到**给定板块白名单**。

## 板块白名单（只能从下列 board_code 选择，禁止新建）
{chr(10).join(board_lines)}

## 事件簇（第 {shard_no}/{shard_total} 片，共 {len(shard)} 个；方括号内是 cluster_id）
{chr(10).join(cluster_lines)}

## 输出（只输出 JSON）
{output_schema}

## 规则
- `board_code` 必须来自白名单；无可靠归属不要输出。
- 必须判定负面事件（direction=negative），不得因负面而省略；无法判断时 direction=neutral。
- `relevance`/`confidence` 取 0~1；`impact` 取 1~3（3=可能改变板块供需/政策方向）。
- `evidence_index` 指向该簇标题序号（1-based，簇内第一条=1，按 `1) 2) 3)` 编号）；必须真实存在，不是分片行号。
- 每个簇最多归属 {cluster_cap} 个板块；同簇多板块按置信度降序。
- 无法归属的簇写入 `unread_cluster_ids`；不要编造 cluster_id。
- 同题转载已合并为同一簇，不因成员多而提高影响。
{event_rule}{filter_rule}"""


def build_review_prompt(
    batch: Sequence[tuple[BoardContext, Sequence[dict]]],
    *,
    keep_top: int = 2,
    strict: bool = False,
    price_filter: bool = False,
) -> str:
    blocks = []
    for board, evidence in batch:
        lines = []
        for item in evidence:
            if strict:
                lines.append(
                    f"- {item['cluster_id']} | {item['direction']} | impact={item['impact']} "
                    f"| conf={item['confidence']:.2f} | type={item.get('event_type', 'unknown')} "
                    f"| {item['title']}"
                )
            else:
                lines.append(
                    f"- {item['cluster_id']} | {item['direction']} | impact={item['impact']} "
                    f"| conf={item['confidence']:.2f} | {item['title']}"
                )
        blocks.append(
            f"### {board.code} | {board.name} | family={board.family or '-'}\n"
            + "\n".join(lines)
        )
    codes = ", ".join(board.code for board, _ in batch)
    if strict:
        output_schema = (
            '{"decisions":[{"board_code":"...","keep":[{"cluster_id":"...",'
            '"direction":"positive|negative|neutral","impact":1,"confidence":0.0}]}]}'
        )
        reason_rule = "- 不要输出 reason/思维链；只输出 JSON 字段。\n"
    else:
        output_schema = (
            '{"decisions":[{"board_code":"...","keep":[{"cluster_id":"...",'
            '"direction":"positive|negative|neutral","impact":1,"confidence":0.0,"reason":"..."}]}]}'
        )
        reason_rule = "- impact 1~3，confidence 0~1；理由 50 字内。只输出 JSON。\n"
    filter_rule = ""
    if price_filter:
        filter_rule = (
            "- 纯价格报道（仅描述涨跌/涨停/跌停/收评/早盘/资金流/板块走强走低）、"
            "纯评论、券商晨会、期货早报、软新闻，不放进 keep。\n"
            "- 混合标题含具体事实/催化的保留；负面催化保留。\n"
        )
    return f"""你是 A 股板块新闻证据审稿员。对下列每个板块，保留最多 {keep_top} 条最可信证据。

{chr(10).join(blocks)}

输出 JSON（每个板块一条 decision，board_code 必须来自本批）：
{output_schema}

规则：
- 只能保留该板块上面出现过的 cluster_id；没有可靠证据时 `keep` 输出空数组。
- 负面证据同样要保留（direction=negative），不得因负面丢弃。
{reason_rule}{filter_rule}- 本批板块：{codes}。"""


# =============================================================================
# 粗归属 / 合并 / 细审
# =============================================================================

async def attribute_shard(
    shard: Sequence[NewsCluster],
    boards: Sequence[BoardContext],
    llm_call: LLMCall,
    *,
    shard_no: int = 1,
    shard_total: int = 1,
    cluster_cap: int = 6,
    temperature: float = 0.0,
    strict: bool = False,
    price_filter: bool = False,
) -> dict:
    """单片粗归属。非法项丢弃；整片失败返回 `status=failed` + 全片 unread。"""
    cluster_map = {cluster.cluster_id: cluster for cluster in shard}
    board_codes = {board.code for board in boards}
    prompt = build_attribution_prompt(
        shard, boards, shard_no=shard_no, shard_total=shard_total,
        cluster_cap=cluster_cap, strict=strict, price_filter=price_filter,
    )
    result = {
        "shard_no": shard_no,
        "cluster_ids": list(cluster_map),
        "attributions": [],
        "unread_cluster_ids": list(cluster_map),
        "invalid": 0,
        "status": "failed",
        "prompt_chars": len(prompt),
        "prompt": prompt,
    }
    try:
        raw = await llm_call(ATTRIBUTION_TASK, prompt, SHARD_MAX_TOKENS)
    except Exception as exc:  # noqa: BLE001 — 单片失败不拖垮整日
        logger.warning("[Node 4][attribution] 分片 %d 调用失败: %s", shard_no, exc)
        raw = ""
    parsed = _parse_json(raw)
    result["raw_response"] = raw
    if parsed is None:
        return result

    unread = parsed.get("unread_cluster_ids")
    unread_set = {str(x) for x in unread if isinstance(x, str) and x in cluster_map} if isinstance(unread, list) else set()
    attributions: list[dict] = []
    seen: set[tuple[str, str]] = set()
    entries = parsed.get("attributions")
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            result["invalid"] += 1
            continue
        cluster_id = entry.get("cluster_id")
        board_code = entry.get("board_code")
        if cluster_id not in cluster_map or board_code not in board_codes:
            result["invalid"] += 1
            continue
        direction = str(entry.get("direction") or "").lower()
        if direction not in DIRECTIONS:
            result["invalid"] += 1
            continue
        relevance = _float_between(entry.get("relevance"), 0.0, 1.0)
        confidence = _float_between(entry.get("confidence"), 0.0, 1.0)
        impact = _int_between(entry.get("impact"), 1, 3)
        if relevance is None or confidence is None or impact is None:
            result["invalid"] += 1
            continue
        event_type = str(entry.get("event_type") or "").lower()
        if event_type not in EVENT_TYPES:
            event_type = "other" if strict else "unknown"
        titles = cluster_titles(cluster_map[cluster_id])
        # 缺省 evidence_index=1（代表标题），越界才丢弃：证据闭包只认簇内真实标题。
        evidence_index = _int_between(entry.get("evidence_index", 1), 1, len(titles))
        if evidence_index is None:
            result["invalid"] += 1
            continue
        key = (cluster_id, board_code)
        if key in seen:
            continue
        seen.add(key)
        attributions.append({
            "cluster_id": cluster_id,
            "board_code": board_code,
            "relevance": relevance,
            "direction": direction,
            "impact": impact,
            "confidence": confidence,
            "event_type": event_type,
            "evidence_index": evidence_index,
            "evidence_title": titles[evidence_index - 1],
            "title": titles[evidence_index - 1],
            # LLM 只能从 Node 2 code 白名单选择 → 归一化精确级（0.95），≥0.75 可进评分。
            "match_method": "llm_whitelist_code",
            "match_confidence": 0.95,
        })

    if len(attributions) > cluster_cap * max(1, len(cluster_map)):
        result["invalid"] += len(attributions) - cluster_cap * max(1, len(cluster_map))
        attributions = attributions[: cluster_cap * max(1, len(cluster_map))]
    result["attributions"] = attributions
    attributed = {item["cluster_id"] for item in attributions}
    result["unread_cluster_ids"] = [cid for cid in cluster_map if cid not in attributed]
    result["status"] = "ok"
    return result


def merge_attributions(
    shard_results: Iterable[dict],
    *,
    cluster_cap: int = 6,
) -> tuple[dict[str, list[dict]], dict]:
    """合并去重 + 单簇上限 + 冲突标记；返回 (code→证据, stats)。"""
    by_cluster: dict[str, dict[str, dict]] = {}
    conflicts = 0
    dropped_cap = 0
    for shard in shard_results:
        for item in shard.get("attributions") or []:
            cluster = item["cluster_id"]
            board = item["board_code"]
            bucket = by_cluster.setdefault(cluster, {})
            existing = bucket.get(board)
            if existing is None:
                bucket[board] = dict(item)
                continue
            if existing["direction"] != item["direction"]:
                conflicts += 1
                if item["confidence"] <= existing["confidence"]:
                    continue
                item = dict(item)
                item["conflict"] = True
            if item["confidence"] > existing["confidence"]:
                bucket[board] = dict(item)

    by_board: dict[str, list[dict]] = {}
    for cluster_id, boards in by_cluster.items():
        ranked = sorted(
            boards.values(),
            key=lambda row: (-row["confidence"], -row["relevance"], row["board_code"]),
        )
        if len(ranked) > cluster_cap:
            dropped_cap += len(ranked) - cluster_cap
            ranked = ranked[:cluster_cap]
        for item in ranked:
            by_board.setdefault(item["board_code"], []).append(item)
    for code, evidence in by_board.items():
        evidence.sort(key=lambda row: (-row["confidence"], row["cluster_id"]))
    return by_board, {"conflicts": conflicts, "dropped_cap": dropped_cap}


def build_price_filter_prompt(batch: Sequence[dict]) -> str:
    lines = [f"- {item['id']} | {item['title']}" for item in batch]
    return f"""你是 A 股新闻证据过滤器，只做 keep/drop，不做板块归属。

## 保留
政策/监管/审批、订单/合同、业绩/指引、供需/产能/投产/并网、宏观/行业数据、
公司重大事件、技术/产品突破（有具体事实）。

## 剔除
纯价格报道（涨/跌/涨停/跌停/收评/早盘/午评/创新高/新低/反弹/板块走强/走低）、
纯评论（券商晨会/期货早报/分析师观点）、软新闻（奖项/影视/产品八卦）。
混合标题只要含具体事实/催化就保留；不要因为提到涨跌就剔除。
不要用板块名称判断，只看标题事实。

只输出 JSON，不要思维链：
{{"decisions":[{{"id":"...","keep":true,"reason":"20字内"}}]}}
必须为输入中的每一条 id 输出 decision，数量必须等于输入条数；不得遗漏。

新闻：
{chr(10).join(lines)}
"""


async def filter_price_evidence(
    by_board: dict[str, list[dict]],
    llm_call: LLMCall,
    *,
    batch_size: int = 24,
    max_calls: int = 12,
) -> tuple[dict[str, list[dict]], dict]:
    """独立单任务价格过滤器；在 review/top-k 之前调用。

    失败语义分两级：
    - **整批空返回/解析失败**（LLM 网络抖动、空串、非 JSON）：过滤器不可用 → 该批
      fail-open 全部保留，不能把网络故障静默变成“新闻全砍”。
    - **返回了 decisions 列表但漏个别 id**：重试仍缺失 → 按 drop（用户要过滤而不是召回）。
    """
    records: list[tuple[str, str, dict]] = []
    for code, evidence in by_board.items():
        for index, item in enumerate(evidence):
            rid = f"{code}|{item.get('cluster_id')}|{index}"
            records.append((rid, code, item))
    if not records:
        return by_board, {"filter_status": "skipped", "filter_calls": 0,
                          "filter_kept": 0, "filter_dropped": 0, "filter_missing": 0}
    batches = [records[i:i + max(1, batch_size)] for i in range(0, len(records), max(1, batch_size))]
    run_batches = batches[:max(1, max_calls)]
    skipped_records = [record for batch in batches[len(run_batches):] for record in batch]
    keep_by_id: dict[str, bool] = {}
    fail_open_ids: set[str] = set()
    calls = 0
    failed = 0
    unavailable_batches = 0

    async def _call(batch: list[tuple[str, str, dict]]) -> bool:
        nonlocal calls, failed
        payload = [{"id": rid, "title": item.get("title") or ""} for rid, _, item in batch]
        calls += 1
        try:
            raw = await llm_call(PRICE_FILTER_TASK, build_price_filter_prompt(payload), 3000)
        except Exception as exc:  # noqa: BLE001 — 过滤失败 fail-open
            logger.warning("[Node 4][price_filter] 调用失败（整批 fail-open）: %s", exc)
            raw = ""
        parsed = _parse_json(raw)
        decisions = parsed.get("decisions") if isinstance(parsed, dict) else None
        if not isinstance(decisions, list) or not decisions:
            failed += 1
            return False
        for row in decisions:
            if not isinstance(row, dict):
                continue
            rid = str(row.get("id") or "")
            if rid:
                keep_by_id[rid] = bool(row.get("keep"))
        return True

    for batch in run_batches:
        if not await _call(batch):
            unavailable_batches += 1
            fail_open_ids.update(rid for rid, _, _ in batch)
            logger.warning(
                "[Node 4][price_filter] 整批空返回/解析失败，fail-open keep：batch=%d 条",
                len(batch),
            )
    missing_initial = [
        record for record in (r for batch in run_batches for r in batch)
        if record[0] not in keep_by_id and record[0] not in fail_open_ids
    ]
    retry_calls = 0
    if missing_initial:
        retry_batches = [
            missing_initial[i:i + 8] for i in range(0, len(missing_initial), 8)
        ][:4]
        for batch in retry_batches:
            retry_calls += 1
            await _call(batch)
    missing_after = [
        record for record in (r for batch in run_batches for r in batch)
        if record[0] not in keep_by_id and record[0] not in fail_open_ids
    ]
    missing_ids = {record[0] for record in missing_after}
    filtered: dict[str, list[dict]] = {}
    kept = dropped = 0
    for rid, code, item in records:
        if rid in fail_open_ids:
            filtered.setdefault(code, []).append(item)
            kept += 1
            continue
        if rid in missing_ids:
            # 重试后仍缺失：用户要过滤而不是召回，不能 fail-open 放回价格新闻。
            dropped += 1
            continue
        keep = keep_by_id.get(rid, True)  # 仅 skipped batch fail-open
        if keep:
            filtered.setdefault(code, []).append(item)
            kept += 1
        else:
            dropped += 1
    status = "ok" if failed == 0 and not missing_after and not skipped_records else "partial"
    return filtered, {
        "filter_status": status,
        "filter_calls": calls,
        "filter_retry_calls": retry_calls,
        "filter_kept": kept,
        "filter_dropped": dropped,
        "filter_missing_initial": len(missing_initial),
        "filter_missing": len(missing_after),
        "filter_missing_dropped": len(missing_after),
        "filter_fail_open_items": len(fail_open_ids),
        "filter_unavailable_batches": unavailable_batches,
        "filter_skipped_items": len(skipped_records),
        "filter_skipped_batches": len(batches) - len(run_batches),
    }


async def review_board_attributions(
    by_board: dict[str, list[dict]],
    boards: Sequence[BoardContext],
    llm_call: LLMCall,
    *,
    batch_boards: int = 10,
    keep_top: int = 2,
    strict: bool = False,
    price_filter: bool = False,
) -> tuple[dict[str, list[dict]], dict]:
    """按板块批细审（每批一次 LLM 调用）；失败批次 fail-open 保留粗归属。"""
    board_by_code = {board.code: board for board in boards}
    codes = [code for code in by_board if code in board_by_code]
    stats = {"review_calls": 0, "review_status": "skipped", "review_rejected": 0, "invalid": 0}
    if not codes:
        return by_board, stats
    reviewed: dict[str, list[dict]] = dict(by_board)
    failed_batches = 0
    total_batches = 0
    batch_size = max(1, int(batch_boards))
    for start in range(0, len(codes), batch_size):
        total_batches += 1
        batch = codes[start:start + batch_size]
        prompt = build_review_prompt(
            [(board_by_code[code], by_board[code]) for code in batch],
            keep_top=keep_top, strict=strict, price_filter=price_filter,
        )
        stats["review_calls"] += 1
        try:
            raw = await llm_call(ATTRIBUTION_REVIEW_TASK, prompt, REVIEW_MAX_TOKENS)
        except Exception as exc:  # noqa: BLE001 — 单批失败 fail-open
            logger.warning("[Node 4][attribution] 细审批次失败 %s: %s", batch, exc)
            raw = ""
        parsed = _parse_json(raw)
        decisions = parsed.get("decisions") if isinstance(parsed, dict) else None
        if not isinstance(decisions, list):
            failed_batches += 1
            continue
        seen: set[str] = set()
        for decision in decisions:
            if not isinstance(decision, dict):
                stats["invalid"] += 1
                continue
            code = str(decision.get("board_code") or "")
            if code not in batch or code in seen:
                stats["invalid"] += 1
                continue
            seen.add(code)
            allowed = {item["cluster_id"]: item for item in by_board[code]}
            kept: list[dict] = []
            for entry in decision.get("keep") if isinstance(decision.get("keep"), list) else []:
                if not isinstance(entry, dict):
                    stats["invalid"] += 1
                    continue
                cluster_id = entry.get("cluster_id")
                if cluster_id not in allowed:
                    stats["invalid"] += 1
                    continue
                direction = str(entry.get("direction") or "").lower()
                impact = _int_between(entry.get("impact"), 1, 3)
                confidence = _float_between(entry.get("confidence"), 0.0, 1.0)
                if direction not in DIRECTIONS or impact is None or confidence is None:
                    stats["invalid"] += 1
                    continue
                item = dict(allowed[cluster_id])
                item.update({
                    "direction": direction,
                    "impact": impact,
                    "confidence": confidence,
                    "review_reason": str(entry.get("reason") or "")[:100],
                    "reviewed": True,
                })
                kept.append(item)
            stats["review_rejected"] += max(0, len(by_board[code]) - len(kept))
            if kept:
                reviewed[code] = sorted(
                    kept[:keep_top], key=lambda row: (-row["confidence"], row["cluster_id"]),
                )
            else:
                reviewed.pop(code, None)
        # 本批未返回 decision 的板块：fail-open 保留粗归属
    if failed_batches == 0:
        stats["review_status"] = "ok"
    elif failed_batches < total_batches:
        stats["review_status"] = "partial"
    else:
        stats["review_status"] = "failed"
    return reviewed, stats


# =============================================================================
# 编排入口
# =============================================================================

async def run_attribution(
    raw_news: Sequence[dict],
    shortlist: Sequence[Any],
    as_of: date,
    llm_call: Optional[LLMCall],
    *,
    cluster_cap: int = 6,
    shard_clusters: int = 50,
    review_batch_boards: int = 10,
    keep_top: int = 2,
    max_llm_calls: int = 13,
    concurrency: int = 3,
    temperature: float = 0.0,
    prompt_variant: str = "current",
    response_sink: Optional[Callable[[dict], None]] = None,
) -> AttributionResult:
    """Node 2 后 / Node 6 前的归属入口。

    `llm_call=None`（回放未接线/预算关闭）→ `status=not_evaluated`，不伪造证据。
    `prompt_variant="strict"`：无 reason、coarse 增 `event_type` 的严格 JSON 变体。
    """
    strict = str(prompt_variant or "current").lower() == "strict"
    price_filter = str(prompt_variant or "current").lower() == "price_filter"
    price_prefilter = str(prompt_variant or "current").lower() == "price_prefilter"
    boards = build_board_context(shortlist)
    trace: dict[str, Any] = {
        "as_of": as_of.isoformat(),
        "status": "not_evaluated",
        "model": "unspecified",
        "temperature": temperature,
        "prompt_variant": (
            "strict" if strict else
            "price_filter" if price_filter else
            "price_prefilter" if price_prefilter else
            "current"
        ),
        "cluster_count": 0,
        "shard_count": 0,
        "llm_calls": 0,
        "review_calls": 0,
        "prompt_hash": "",
        "unread_clusters": [],
        "budget_exhausted": False,
    }
    empty = AttributionResult(attribution_trace=trace)
    if not raw_news or not boards:
        trace["status"] = "empty_input"
        trace["board_count"] = len(boards)
        return empty
    if llm_call is None:
        trace["status"] = "not_evaluated"
        trace["board_count"] = len(boards)
        return empty

    clusters = index_news_clusters(raw_news)
    trace["cluster_count"] = len(clusters)
    trace["board_count"] = len(boards)
    if not clusters:
        trace["status"] = "no_clusters"
        return empty

    shards = make_attribution_shards(clusters, max_clusters=shard_clusters)
    trace["shard_count"] = len(shards)
    review_calls = (len(boards) + max(1, review_batch_boards) - 1) // max(1, review_batch_boards)
    coarse_budget = max(0, int(max_llm_calls) - review_calls)
    run_shards = shards[:coarse_budget]
    skipped = shards[coarse_budget:]
    if skipped:
        trace["budget_exhausted"] = True

    semaphore = asyncio.Semaphore(max(1, int(concurrency)))

    async def _run(shard: Sequence[NewsCluster], index: int) -> dict:
        async with semaphore:
            return await attribute_shard(
                shard, boards, llm_call,
                shard_no=index + 1, shard_total=len(shards),
                cluster_cap=cluster_cap, temperature=temperature,
                strict=strict, price_filter=price_filter,
            )

    shard_results = await asyncio.gather(*[_run(shard, idx) for idx, shard in enumerate(run_shards)])
    for shard in skipped:
        shard_results.append({
            "shard_no": 0,
            "cluster_ids": [cluster.cluster_id for cluster in shard],
            "attributions": [],
            "unread_cluster_ids": [cluster.cluster_id for cluster in shard],
            "invalid": 0,
            "status": "skipped_budget",
            "prompt_chars": 0,
            "prompt": "",
        })

    llm_calls = sum(1 for shard in shard_results if shard.get("status") != "skipped_budget")
    trace["llm_calls"] = llm_calls
    prompts = [shard.get("prompt") or "" for shard in shard_results if shard.get("prompt")]
    trace["prompt_hash"] = hashlib.sha256("\n".join(prompts).encode("utf-8")).hexdigest() if prompts else ""
    trace["unread_clusters"] = sorted({
        cid for shard in shard_results for cid in (shard.get("unread_cluster_ids") or [])
    })
    trace["invalid"] = sum(int(shard.get("invalid") or 0) for shard in shard_results)
    statuses = [shard.get("status") for shard in shard_results]
    if statuses and all(status == "failed" for status in statuses):
        trace["status"] = "day_void"
        trace["responses"] = [{"shard_no": s.get("shard_no"), "status": s.get("status")} for s in shard_results]
        if response_sink:
            response_sink(trace)
        return AttributionResult(
            board_attribution_coverage=_coverage(boards, {}),
            attribution_trace=trace,
            unread_clusters=trace["unread_clusters"],
            day_void=True,
        )

    by_board, merge_stats = merge_attributions(shard_results, cluster_cap=cluster_cap)
    trace.update(merge_stats)
    filter_stats: dict[str, Any] = {}
    if price_prefilter:
        by_board, filter_stats = await filter_price_evidence(by_board, llm_call)
        trace["price_filter"] = filter_stats
    reviewed, review_stats = await review_board_attributions(
        by_board, boards, llm_call, batch_boards=review_batch_boards, keep_top=keep_top,
        strict=strict, price_filter=price_filter,
    )
    trace.update(review_stats)
    trace["llm_calls"] = llm_calls + int(filter_stats.get("filter_calls") or 0) + review_stats.get("review_calls", 0)
    trace["status"] = "ok" if reviewed else "no_attribution"
    trace["attributed_clusters"] = len({
        item["cluster_id"] for evidence in reviewed.values() for item in evidence
    })
    trace["response_summary"] = [
        {"shard_no": s.get("shard_no"), "status": s.get("status"), "count": len(s.get("attributions") or [])}
        for s in shard_results
    ]
    coverage = _coverage(boards, reviewed)
    if response_sink:
        response_sink({
            "trace": trace,
            "shards": [
                {
                    "shard_no": s.get("shard_no"),
                    "status": s.get("status"),
                    "attributions": s.get("attributions"),
                    "unread_cluster_ids": s.get("unread_cluster_ids"),
                    "raw_response": s.get("raw_response"),
                }
                for s in shard_results
            ],
        })
    return AttributionResult(
        board_news_evidence=reviewed,
        board_attribution_coverage=coverage,
        attribution_trace=trace,
        unread_clusters=trace["unread_clusters"],
        day_void=False,
    )


def _coverage(boards: Sequence[BoardContext], by_board: dict[str, list[dict]]) -> dict:
    covered = [board.code for board in boards if by_board.get(board.code)]
    return {
        "boards": len(boards),
        "covered": len(covered),
        "coverage": round(len(covered) / len(boards), 3) if boards else 0.0,
        "covered_codes": covered,
        "missing_codes": [board.code for board in boards if board.code not in covered],
    }
