"""Node 4 新闻快照定时采集（GOT 执行之外，零 LLM）。

复用 NewsAnalysisNode 的采集+持久化路径，只采滚动新闻线
（新浪/CLS/华尔街见闻/东财/NewsNow），跳过 NGA/同花顺热榜与 Intelligence 热榜——
后三者不是按小时失效的时效源，高频抓取只会增加反爬风险，仍由每日 GOT 全量采集。
落库行由 GOT 运行时 _load_unabsorbed_titles 补读。

P0-1：快照同样落热榜元数据（`platform`/`platforms`/`rank`/`heat`/`snapshot_count`）——
NewsNow 8 平台不在跳过清单内，每小时快照即形成「盘中在榜轨迹」（当日多快照的
snapshot_count + 名次变化）。同花顺热榜仍跳过（反爬先例），其轨迹只随每日 GOT 采集一次。
"""
import logging
from typing import Any, Dict

logger = logging.getLogger(__name__)

# 快照跳过的源：论坛/热榜/情报热榜（非时效源，反爬风险高）
SNAPSHOT_SKIP_SOURCES = ("nga_forum", "ths_hot")

# 快照预期覆盖的滚动新闻线（与 fetch_all_news_pool 的统计键一致）
EXPECTED_ROLLING_SOURCES = ("sina", "cls", "wallstreetcn", "eastmoney", "newsnow")

# 滚动源命名别名：落库行 source 可能是中文平台/媒体名，source_type 保留源键
_SOURCE_ALIASES = {
    "sina": ("sina", "sina_feed", "新浪"),
    "cls": ("cls", "cls_telegraph", "财联社", "财联社电报"),
    "wallstreetcn": ("wallstreetcn", "wallstcn", "华尔街见闻"),
    "eastmoney": ("eastmoney", "eastmoney_kuaixun", "东方财富", "东方财富网"),
    "newsnow": (
        "newsnow", "newsnow_hot",
        "微博", "百度热搜", "知乎", "澎湃新闻", "今日头条",
        "财联社热门", "抖音", "B站热搜",
    ),
}
_SOURCE_ALIAS_LOOKUP = {
    alias.lower(): canonical
    for canonical, aliases in _SOURCE_ALIASES.items()
    for alias in aliases
}

# 财联社电报是 1-3h 高频流：低于该条数视为覆盖不足（典型一次 60-120 条）
CLS_MIN_EXPECTED_COUNT = 3


def _normalize_rolling_source(item: Dict[str, Any]) -> str:
    """把条目归一化到 EXPECTED_ROLLING_SOURCES 的源键；无法识别返回空串。"""
    for key in ("source_type", "source"):
        raw = item.get(key)
        if not isinstance(raw, str) or not raw.strip():
            continue
        canonical = _SOURCE_ALIAS_LOOKUP.get(raw.strip().lower())
        if canonical:
            return canonical
    return ""


def compute_rolling_source_coverage(items: Any) -> Dict[str, Any]:
    """统计滚动源覆盖情况（纯观测，不抛错；异常输入忽略）。"""
    counts = {source: 0 for source in EXPECTED_ROLLING_SOURCES}
    for item in items or ():
        if not isinstance(item, dict):
            continue
        canonical = _normalize_rolling_source(item)
        if canonical in counts:
            counts[canonical] += 1

    missing = [source for source in EXPECTED_ROLLING_SOURCES if counts[source] <= 0]
    cls_count = counts.get("cls", 0)
    cls_gap = cls_count < CLS_MIN_EXPECTED_COUNT
    warnings = []
    if missing:
        warnings.append(f"missing rolling sources: {','.join(missing)}")
    if cls_gap:
        warnings.append(
            f"cls low/absent: {cls_count} < {CLS_MIN_EXPECTED_COUNT}"
        )
    return {
        "expected": list(EXPECTED_ROLLING_SOURCES),
        "counts": counts,
        "missing": missing,
        "cls_count": cls_count,
        "cls_gap": cls_gap,
        "warnings": warnings,
    }


def _safe_source_coverage(items: Any) -> Dict[str, Any]:
    try:
        return compute_rolling_source_coverage(items)
    except Exception as exc:  # noqa: BLE001 — 覆盖监控不得影响采集
        logger.warning("[news-collect] 滚动源覆盖统计失败（忽略）: %s", exc)
        counts = {source: 0 for source in EXPECTED_ROLLING_SOURCES}
        return {
            "expected": list(EXPECTED_ROLLING_SOURCES),
            "counts": counts,
            "missing": list(EXPECTED_ROLLING_SOURCES),
            "cls_count": 0,
            "cls_gap": True,
            "warnings": ["coverage monitor failed"],
        }


def _warn_source_coverage(coverage: Dict[str, Any]) -> None:
    missing = coverage.get("missing") or []
    if missing:
        logger.warning(
            "[news-collect] 滚动源缺失: missing=%s counts=%s",
            ",".join(missing), coverage.get("counts"),
        )
    if coverage.get("cls_gap"):
        logger.warning(
            "[news-collect] 财联社电报覆盖不足: cls_count=%s（阈值 %d）",
            coverage.get("cls_count", 0), CLS_MIN_EXPECTED_COUNT,
        )


async def collect_news_snapshot() -> Dict[str, Any]:
    """单次快照：5 个滚动新闻源采集 → node4_raw_news 落库（零 LLM）。

    Returns:
        {"raw": int, "persisted": int, "updated": int,
         "available_fields": list[str], "missing_fields": list[str],
         "source_coverage": dict}
    Raises:
        采集整体异常向上抛（main.py 分支转退出码 1）。
    """
    from src.got.nodes.news_analysis import NewsAnalysisNode

    node = NewsAnalysisNode(use_mock=False)
    raw_news, raw_pool, data_quality = await node._fetch_news(
        skip_sources=SNAPSHOT_SKIP_SOURCES,
        include_intelligence=False,
    )

    coverage_items = raw_pool if raw_pool else raw_news
    source_coverage = _safe_source_coverage(coverage_items)
    _warn_source_coverage(source_coverage)

    if not raw_news:
        logger.warning("[news-collect] 未获取到任何新闻（全部源失败）")
        return {"raw": 0, "persisted": 0, "updated": 0,
                "available_fields": [], "missing_fields": [],
                "source_coverage": source_coverage}
    # 落库用未截断的全量池（含 NewsNow 热榜：无发布时间 → 不在 merged 的 weight 前 150）
    persisted, updated = node._persist_raw_news(raw_pool)
    return {
        "raw": len(raw_pool),
        "persisted": persisted,
        "updated": updated,
        "available_fields": data_quality.available_fields,
        "missing_fields": data_quality.missing_fields,
        "source_coverage": source_coverage,
    }
