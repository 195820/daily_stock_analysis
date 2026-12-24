# -*- coding: utf-8 -*-
"""Node 4 v3.0 Phase 2：聚类 / 30d 注册表归并 / BurstScore / 原型召回 / 精读池粗排。"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from src.got.node4.normalization import compute_raw_key, normalize_title
from src.got.node4.v3_clusters import (
    cluster_items,
    cluster_text,
    compute_burst_scores,
    embed_cluster_items,
    merge_with_registry,
    normalize_cluster_items,
    prototype_recall_for_clusters,
    rank_deepread_pool,
    select_representative,
    write_cluster_ids,
)


# --------------------------------------------------------------------------- #
# 测试夹具
# --------------------------------------------------------------------------- #
@pytest.fixture()
def isolated_db(tmp_path):
    from src.storage import DatabaseManager

    DatabaseManager.reset_instance()
    db = DatabaseManager(db_url=f"sqlite:///{tmp_path / 'node4_clusters_v3.db'}")
    try:
        yield db
    finally:
        DatabaseManager.reset_instance()


def _item(
    title: str,
    *,
    source: str = "cls",
    source_type: str = "",
    published_at: str = "2026-12-22 09:00:00",
    snippet: str = "",
    raw_key: str = "",
    level: str = "",
    is_digest: bool = False,
    url: str = "",
) -> dict:
    item = {
        "title": title,
        "source": source,
        "published_at": published_at,
        "snippet": snippet,
        "level": level,
        "is_digest": is_digest,
        "url": url,
    }
    if source_type:
        item["source_type"] = source_type
    if raw_key:
        item["raw_key"] = raw_key
    return item


def _insert_raw_news(
    session,
    *,
    title: str,
    raw_key: str,
    published_at: str,
    source: str,
    cluster_id: str | None = None,
    fetched_date: date = date(2026, 12, 22),
):
    from src.storage import Node4RawNewsRecord

    row = Node4RawNewsRecord(
        title_normalized=normalize_title(title),
        title_original=title,
        source=source,
        fetched_date=fetched_date,
        first_seen_date=fetched_date,
        last_seen_date=fetched_date,
        published_at=published_at,
        raw_key=raw_key,
        source_type=None,
        snippet="",
        level="",
        cluster_id=cluster_id,
    )
    session.add(row)
    return row


# --------------------------------------------------------------------------- #
# 代表条目
# --------------------------------------------------------------------------- #
def test_select_representative_prefers_recent_then_fulltext_then_global_tech():
    # 1) 近 24h 优先：更早的高质量长文不敌近 24h 条目
    old_global = _item(
        "旧闻", source="openai_blog", source_type="global_tech",
        published_at="2026-12-20 09:00:00", snippet="长" * 300, raw_key="old",
    )
    recent = _item(
        "新近", source="sina", published_at="2026-12-22 08:00:00",
        snippet="短", raw_key="recent",
    )
    rep, score = select_representative(
        [old_global, recent], window_end_utc="2026-12-22 12:00:00",
    )
    assert rep["raw_key"] == "recent"
    assert score == pytest.approx(1.0)

    # 2) 同为近 24h：FulltextBonus 1.2 可让 eastmoney(0.9*1.2) 胜过 cls(1.0)
    cls_short = _item(
        "财联社快讯", source="cls", published_at="2026-12-22 10:00:00",
        snippet="短正文", raw_key="cls",
    )
    em_long = _item(
        "东财长文", source="eastmoney", published_at="2026-12-22 09:00:00",
        snippet="长" * 200, raw_key="em",
    )
    rep, score = select_representative(
        [cls_short, em_long], window_end_utc="2026-12-22 12:00:00",
    )
    assert rep["raw_key"] == "em"
    assert score == pytest.approx(1.08)

    # 3) source_type=global_tech 覆盖陌生 source，SourceQuality=1.0
    unknown = _item(
        "陌生源", source="some_feed", published_at="2026-12-22 11:00:00",
        snippet="短", raw_key="unknown",
    )
    global_tech = _item(
        "海外科技", source="some_feed", source_type="global_tech",
        published_at="2026-12-22 10:00:00", snippet="短", raw_key="gt",
    )
    rep, score = select_representative(
        [unknown, global_tech], window_end_utc="2026-12-22 12:00:00",
    )
    assert rep["raw_key"] == "gt"
    assert score == pytest.approx(1.0)


# --------------------------------------------------------------------------- #
# 归一化 / 嵌入 / 聚类
# --------------------------------------------------------------------------- #
def test_normalize_cluster_items_fills_raw_key_utc_and_filters_empty():
    raw = [
        _item(
            "  标题 A  ", source="cls",
            published_at="2026-12-22T09:00:00+08:00",
        ),
        _item("   ", source="cls", published_at="2026-12-22 09:00:00"),
    ]
    normalized = normalize_cluster_items(raw)
    assert len(normalized) == 1
    item = normalized[0]
    assert item["title"] == "标题 A"
    assert item["published_at"] == "2026-12-22 01:00:00"
    assert item["raw_key"] == compute_raw_key("cls", "2026-12-22 01:00:00", "标题 A")
    assert cluster_text(item) == "标题 A\n" + item["snippet"][:300]


def test_embed_cluster_items_maps_texts_back_to_raw_key(monkeypatch, tmp_path):
    calls = []

    def fake_embed(texts, **kwargs):
        calls.append(list(texts))
        return (
            {text: [float(i + 1), 1.0] for i, text in enumerate(texts)},
            {"cache_hits": 0, "misses": len(texts), "embedded": len(texts)},
        )

    monkeypatch.setattr("src.got.news_retrieval.embed_texts_cached_v3", fake_embed)

    items = [
        _item("旧标题", published_at="2026-12-22 08:00:00", raw_key="old"),
        _item("新标题", published_at="2026-12-22 10:00:00", raw_key="new"),
        _item("重复标题", published_at="2026-12-22 09:00:00", raw_key="dup-a"),
        _item("重复标题", published_at="2026-12-22 07:00:00", raw_key="dup-b"),
    ]
    vectors, stats = embed_cluster_items(items, cache_path=str(tmp_path / "cache.sqlite"))
    # 唯一文本按 published_at 倒序传入
    assert calls == [["新标题\n", "重复标题\n", "旧标题\n"]]
    assert set(vectors) == {"old", "new", "dup-a", "dup-b"}
    assert vectors["dup-a"] == vectors["dup-b"]
    assert stats["embedded_items"] == 4
    assert stats["missing_items"] == 0


def test_cluster_items_vector_mode_and_jaccard_fallback():
    # 向量模式：A/B 相似 → 同簇；C 异向量 → 单独簇
    items = [
        _item("A公司发布新芯片", published_at="2026-12-22 09:00:00", raw_key="a"),
        _item("A公司正式发布新芯片", published_at="2026-12-22 10:00:00", raw_key="b"),
        _item("其他完全无关事件", published_at="2026-12-22 09:30:00", raw_key="c"),
    ]
    vectors = {"a": [1.0, 0.0], "b": [0.99, 0.05], "c": [0.0, 1.0]}
    clusters = cluster_items(items, vectors_by_raw_key=vectors)
    grouped_sets = [{m["raw_key"] for m in cluster["members"]} for cluster in clusters]
    assert {"a", "b"} in grouped_sets
    assert {"c"} in grouped_sets
    for cluster in clusters:
        assert cluster["representative"]["raw_key"] in {m["raw_key"] for m in cluster["members"]}
        assert cluster["centroid"] is not None

    # 无向量：Jaccard ≥0.45 兜底
    j_items = [
        _item("宁德时代发布新电池", published_at="2026-12-22 09:00:00", raw_key="j1"),
        _item("宁德时代发布新电池产品", published_at="2026-12-22 09:30:00", raw_key="j2"),
        _item("完全无关的海外娱乐新闻", published_at="2026-12-22 09:40:00", raw_key="j3"),
    ]
    j_clusters = cluster_items(j_items)
    j_sets = [{m["raw_key"] for m in cluster["members"]} for cluster in j_clusters]
    assert {"j1", "j2"} in j_sets
    assert {"j3"} in j_sets


def test_cluster_items_partial_vectors_merge_by_representative_title():
    items = [
        _item("宁德时代发布新电池", published_at="2026-12-22 09:00:00", raw_key="v1"),
        _item("宁德时代发布新电池产品", published_at="2026-12-22 09:10:00", raw_key="u1"),
        _item("完全无关事件", published_at="2026-12-22 09:20:00", raw_key="u2"),
    ]
    vectors = {"v1": [1.0, 0.0]}
    clusters = cluster_items(items, vectors_by_raw_key=vectors)
    sets = [{m["raw_key"] for m in cluster["members"]} for cluster in clusters]
    assert any({"v1", "u1"} <= group for group in sets)
    assert any(group == {"u2"} for group in sets)


def test_cluster_items_splits_overlong_cluster_by_72h():
    items = [
        _item("GPT-Ada发布", published_at="2026-12-18 08:00:00", raw_key="d1"),
        _item("GPT-Ada发布", published_at="2026-12-20 08:00:00", raw_key="d2"),
        _item("GPT-Ada发布", published_at="2026-12-22 08:00:00", raw_key="d3"),
        _item("GPT-Ada发布", published_at="2026-12-22 10:00:00", raw_key="d4"),
    ]
    clusters = cluster_items(items)
    assert len(clusters) == 2
    sets = [{m["raw_key"] for m in cluster["members"]} for cluster in clusters]
    assert {"d1", "d2"} in sets
    assert {"d3", "d4"} in sets
    for cluster in clusters:
        times = sorted(m["published_at"] for m in cluster["members"])
        delta = datetime.strptime(times[-1], "%Y-%m-%d %H:%M:%S") - datetime.strptime(
            times[0], "%Y-%m-%d %H:%M:%S"
        )
        assert delta <= timedelta(hours=72)


# --------------------------------------------------------------------------- #
# 30d 注册表归并与 cluster_id 回写
# --------------------------------------------------------------------------- #
def test_registry_creates_and_merges_stable_id_across_four_days(isolated_db):
    from src.storage import Node4ClusterRegistryRecord, Node4RawNewsRecord

    with isolated_db.get_session() as session:
        _insert_raw_news(
            session, title="OpenAI发布GPT-Ada", raw_key="k1",
            published_at="2026-12-18 08:00:00", source="cls",
            fetched_date=date(2026, 12, 18),
        )
        _insert_raw_news(
            session, title="OpenAI发布GPT-Ada", raw_key="k2",
            published_at="2026-12-22 08:00:00", source="sina",
        )
        session.commit()

    day1 = cluster_items([
        _item("OpenAI发布GPT-Ada", source="cls", published_at="2026-12-18 08:00:00", raw_key="k1"),
    ])
    merged1 = merge_with_registry(day1, as_of="2026-12-18", db=isolated_db)
    assert merged1[0]["registry_matched"] is False
    cluster_id = merged1[0]["cluster_id"]
    assert cluster_id.startswith("cls:")
    assert len(merged1[0]["cluster_id"]) == 16
    assert write_cluster_ids(merged1) == 1

    day5 = cluster_items([
        _item("OpenAI发布GPT-Ada", source="sina", published_at="2026-12-22 08:00:00", raw_key="k2"),
    ])
    merged2 = merge_with_registry(day5, as_of="2026-12-22", db=isolated_db)
    assert merged2[0]["cluster_id"] == cluster_id
    assert merged2[0]["registry_matched"] is True
    assert write_cluster_ids(merged2) == 1

    with isolated_db.get_session() as session:
        reg = session.get(Node4ClusterRegistryRecord, cluster_id)
        assert reg is not None
        assert reg.first_seen_date == "2026-12-18"
        assert reg.last_seen_date == "2026-12-22"
        assert reg.first_member_title == "OpenAI发布GPT-Ada"
        member_ids = set(__import__("json").loads(reg.member_ids))
        sources = set(__import__("json").loads(reg.sources_seen))
        assert member_ids == {"k1", "k2"}
        assert sources == {"cls", "sina"}
        assert reg.mention_count_30d == 2
        raw_cluster = {
            row.raw_key: row.cluster_id
            for row in session.query(Node4RawNewsRecord).all()
        }
        assert raw_cluster == {"k1": cluster_id, "k2": cluster_id}


def test_registry_centroid_weighted_average_and_member_union(isolated_db):
    from src.storage import Node4ClusterRegistryRecord

    # 第 1 天：单成员，向量 [1, 0]
    first_items = [
        _item("事件甲", published_at="2026-12-20 08:00:00", raw_key="a1", source="cls"),
    ]
    first_vecs = {"a1": [1.0, 0.0]}
    day1 = cluster_items(first_items, vectors_by_raw_key=first_vecs)
    merged1 = merge_with_registry(day1, as_of="2026-12-20", db=isolated_db)
    cluster_id = merged1[0]["cluster_id"]

    # 第 5 天：两成员，向量均值 [0.8, 0.6]（cos([1,0]) = 0.8 ≥ 0.78 命中注册表）
    second_items = [
        _item("完全不同标题乙", published_at="2026-12-22 08:00:00", raw_key="b1", source="sina"),
        _item("完全不同标题乙", published_at="2026-12-22 09:00:00", raw_key="b2", source="eastmoney"),
    ]
    second_vecs = {"b1": [0.8, 0.6], "b2": [0.8, 0.6]}
    day5 = cluster_items(second_items, vectors_by_raw_key=second_vecs)
    merged2 = merge_with_registry(day5, as_of="2026-12-22", db=isolated_db)
    assert merged2[0]["cluster_id"] == cluster_id
    assert merged2[0]["registry_matched"] is True

    with isolated_db.get_session() as session:
        reg = session.get(Node4ClusterRegistryRecord, cluster_id)
        assert reg is not None
        # 旧权重 1、新权重 2：((1*[1,0]) + 2*[0.8,0.6]) / 3
        centroid = __import__("json").loads(reg.centroid_embedding)
        assert centroid[0] == pytest.approx((1.0 + 2 * 0.8) / 3)
        assert centroid[1] == pytest.approx((0.0 + 2 * 0.6) / 3)
        member_ids = set(__import__("json").loads(reg.member_ids))
        sources = set(__import__("json").loads(reg.sources_seen))
        assert member_ids == {"a1", "b1", "b2"}
        assert sources == {"cls", "sina", "eastmoney"}
        assert reg.mention_count_30d == 3
        assert reg.first_seen_date == "2026-12-20"
        assert reg.first_member_title == "事件甲"
        assert reg.last_seen_date == "2026-12-22"


def test_registry_fail_open_returns_generated_ids(monkeypatch):
    def _boom(*args, **kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(
        "src.got.node4.v3_clusters._resolve_session",
        lambda session, db: (_boom(), True),
    )
    clusters = cluster_items([
        _item("事件一", published_at="2026-12-22 08:00:00", raw_key="x1"),
    ])
    merged = merge_with_registry(clusters, as_of="2026-12-22")
    assert len(merged) == 1
    assert merged[0]["cluster_id"].startswith("cls:")
    assert merged[0]["registry_matched"] is False


# --------------------------------------------------------------------------- #
# BurstScore
# --------------------------------------------------------------------------- #
def test_compute_burst_scores_formula_noise_digest_and_null_fallback(isolated_db):
    from src.storage import Node4RawNewsRecord

    end = "2026-12-22 12:00:00"
    with isolated_db.get_session() as session:
        # 近 6h 内 2 条
        for i in range(2):
            _insert_raw_news(
                session, title=f"催化{i}", raw_key=f"c{i}",
                published_at=f"2026-12-22 1{i}:00:00", source="cls",
                cluster_id="cls:normal",
            )
        # 7d 更早 8 条（其中 1 条落在 6h 窗口外）
        base = datetime(2026, 12, 21, 10, 0, 0)
        for i in range(8):
            ts = (base - timedelta(hours=i)).strftime("%Y-%m-%d %H:%M:%S")
            _insert_raw_news(
                session, title=f"旧催化{i}", raw_key=f"o{i}",
                published_at=ts, source="sina", cluster_id="cls:normal",
            )
        session.commit()

    clusters = [
        {
            "cluster_id": "cls:normal",
            "representative": {
                "title": "常规一手催化",
                "source": "cls",
                "snippet": "正文",
                "is_digest": False,
            },
            "members": [],
            "sources_seen": ["cls", "sina"],
        },
        {
            "cluster_id": "cls:digest",
            "representative": {
                "title": "不可拆综述",
                "source": "cls",
                "snippet": "",
                "is_digest": True,
            },
            "members": [],
            "sources_seen": ["cls"],
        },
    ]
    stats = compute_burst_scores(clusters, window_end_utc=end, session=None, db=isolated_db)
    assert stats["db_available"] is True
    assert stats["null_cluster_rows_7d"] == 0
    normal = clusters[0]
    assert normal["mentions_6h"] == 2
    assert normal["mentions_7d"] == 10
    assert normal["unique_sources"] == 2
    assert normal["noise_penalty"] == pytest.approx(1.0)
    expected_ratio = min(2 / max(10 / 28.0, 1.0), 5.0)
    assert normal["burst_ratio"] == pytest.approx(expected_ratio)
    assert normal["burst_score"] == pytest.approx(
        math.log(3) * expected_ratio * 1.0
    )
    digest = clusters[1]
    assert digest["mentions_6h"] == 0
    assert digest["mentions_7d"] == 0
    assert digest["noise_penalty"] == pytest.approx(0.2)
    assert digest["burst_score"] == pytest.approx(0.0)

    # 少量（<20%）过滤/综述父行 cluster_id IS NULL 不应废掉全局 BurstRatio
    with isolated_db.get_session() as session:
        _insert_raw_news(
            session, title="被前置过滤的热榜行", raw_key="null1",
            published_at="2026-12-22 05:00:00", source="cls",
            cluster_id=None,
        )
        session.commit()

    stats_minor = compute_burst_scores(clusters, window_end_utc=end, db=isolated_db)
    assert stats_minor["null_cluster_rows_7d"] == 1
    assert stats_minor["null_fallback"] is False
    assert normal["burst_ratio"] == pytest.approx(expected_ratio)

    # 冷启动期大量（>=20%）历史行 cluster_id IS NULL → BurstRatio 强制回退 1.0
    with isolated_db.get_session() as session:
        for idx in (2, 3):
            _insert_raw_news(
                session, title=f"历史空簇行{idx}", raw_key=f"null{idx}",
                published_at=f"2026-12-22 0{idx}:00:00", source="cls",
                cluster_id=None,
            )
        session.commit()

    stats2 = compute_burst_scores(clusters, window_end_utc=end, db=isolated_db)
    assert stats2["null_cluster_rows_7d"] == 3
    assert stats2["null_fallback"] is True
    assert normal["burst_ratio"] == pytest.approx(1.0)
    assert normal["burst_score"] == pytest.approx(math.log(3) * 1.0 * 1.0)
    digest = clusters[1]
    assert digest["noise_penalty"] == pytest.approx(0.2)
    assert digest["burst_score"] == pytest.approx(0.0)


def test_compute_burst_scores_falls_back_to_member_timestamps(isolated_db):
    # DB 无该簇行 → 用成员 published_at 计数
    clusters = [{
        "cluster_id": "cls:missing",
        "representative": {
            "title": "普通事件", "source": "cls", "snippet": "", "is_digest": False,
        },
        "members": [
            {"published_at": "2026-12-22 10:00:00", "raw_key": "m1"},
            {"published_at": "2026-12-22 11:00:00", "raw_key": "m2"},
            {"published_at": "2026-12-19 11:00:00", "raw_key": "m3"},
        ],
        "sources_seen": ["cls"],
    }]
    stats = compute_burst_scores(
        clusters, window_end_utc="2026-12-22 12:00:00", db=isolated_db,
    )
    assert stats["member_fallback_clusters"] == 1
    cluster = clusters[0]
    assert cluster["mentions_6h"] == 2
    assert cluster["mentions_7d"] == 3
    # 7d 内存在空 cluster_id 行（fixture 无）不触发，按公式
    baseline = max(3 / 28.0, 1.0)
    assert cluster["burst_ratio"] == pytest.approx(min(2 / baseline, 5.0))


# --------------------------------------------------------------------------- #
# 原型召回
# --------------------------------------------------------------------------- #
def test_prototype_recall_gpt_ada_lexical_hits_robot_boards_in_top8():
    from src.got.node4.prototypes import load_board_prototypes

    cards = load_board_prototypes()
    assert cards
    clusters = [{
        "cluster_id": "cls:gptada",
        "representative": {
            "title": "OpenAI GPT-Ada 灵巧操作/机器人硬件/减速器/人形机器人",
            "source": "openai_blog",
            "source_type": "global_tech",
            "snippet": "",
        },
        "members": [],
        "prototype_candidates": [],
    }]
    prototype_recall_for_clusters(clusters, cards)
    candidates = clusters[0]["prototype_candidates"]
    codes = [c["code"] for c in candidates]
    assert "880703" in codes[:8]
    assert "880675" in codes[:8]
    assert all(c["method"] == "lexical" for c in candidates)
    assert all(c["score"] >= 1.6 for c in candidates)


def test_prototype_recall_embedding_path_and_threshold():
    prototypes = {
        "880703": {"code": "880703", "name": "人形机器人"},
        "880675": {"code": "880675", "name": "减速器"},
    }
    proto_vecs = {"880703": [1.0, 0.0], "880675": [0.2, 0.98]}
    clusters = [{
        "cluster_id": "cls:embed",
        "representative": {"title": "人形机器人订单", "snippet": ""},
        "members": [{"title": "人形机器人订单", "raw_key": "r1"}],
    }]
    prototype_recall_for_clusters(
        clusters,
        prototypes,
        prototype_vectors_by_code=proto_vecs,
        cluster_vectors_by_raw_key={"r1": [1.0, 0.0]},
        cos_threshold=0.35,
    )
    candidates = clusters[0]["prototype_candidates"]
    assert candidates[0]["code"] == "880703"
    assert candidates[0]["method"] == "embedding"
    assert candidates[0]["score"] == pytest.approx(1.0)
    assert all(c["method"] == "embedding" for c in candidates)


# --------------------------------------------------------------------------- #
# 精读池粗排
# --------------------------------------------------------------------------- #
def _cluster(
    cid: str,
    *,
    title: str = "普通事件",
    source: str = "eastmoney",
    source_type: str = "eastmoney",
    level: str = "",
    snippet: str = "",
    candidates: list[dict] | None = None,
    burst: float = 0.0,
    rep_score: float = 1.0,
) -> dict:
    return {
        "cluster_id": cid,
        "representative": {
            "title": title,
            "source": source,
            "source_type": source_type,
            "level": level,
            "snippet": snippet,
        },
        "members": [{
            "title": title,
            "source": source,
            "source_type": source_type,
            "level": level,
            "snippet": snippet,
        }],
        "prototype_candidates": candidates or [],
        "burst_score": burst,
        "rep_score": rep_score,
        "admission_tier": "P4",
    }


def test_rank_deepread_pool_p1_only_matches_primary_board_and_holding_text():
    positions = [SimpleNamespace(
        name="宁德时代",
        symbol="300750",
        primary_board_code="880703",
        board_codes=["880675", "999999"],
    )]
    holdings = SimpleNamespace(
        positions=positions,
        primary_board_coverage={
            "positions_total": 1,
            "primary_board_present": 1,
            "coverage": 1.0,
        },
    )
    active_events = [
        SimpleNamespace(title="国务院常务会议部署专项政策", source_news=""),
    ]
    clusters = [
        # 仅命中次级 board_codes(880675)，不是 primary_board_code → 非 P1
        _cluster("cls:secondary", title="普通公司公告", candidates=[{"code": "880675"}]),
        # 命中 primary_board_code → P1
        _cluster("cls:primary", title="普通公司公告", candidates=[{"code": "880703"}]),
        # 持仓名称命中文本 → P1
        _cluster("cls:name", title="宁德时代发布新一代电池"),
        # global_tech → P2
        _cluster("cls:global", title="海外科技动态", source="openai_blog", source_type="global_tech"),
        # CLS level A → P2
        _cluster("cls:cls-a", title="财联社电报", source="cls", source_type="cls", level="A"),
        # 顶层政策关键词 → P2
        _cluster("cls:policy", title="国务院印发产业规划"),
        # 供给冲击 → P3
        _cluster("cls:supply", title="某矿山因事故停产"),
        # 普通 → P4
        _cluster("cls:normal", title="某公司发布季度报告"),
        # 日历活跃事件相似度 ≥0.55 → P1
        _cluster("cls:calendar", title="国务院常务会议部署专项政策"),
    ]
    selected, meta = rank_deepread_pool(
        clusters,
        holdings_context=holdings,
        active_events=active_events,
        max_pool=48,
    )
    tiers = {cluster["cluster_id"]: cluster["admission_tier"] for cluster in clusters}
    assert tiers["cls:secondary"] == "P4"
    assert tiers["cls:primary"] == "P1"
    assert tiers["cls:name"] == "P1"
    assert tiers["cls:global"] == "P2"
    assert tiers["cls:cls-a"] == "P2"
    assert tiers["cls:policy"] == "P2"
    assert tiers["cls:supply"] == "P3"
    assert tiers["cls:normal"] == "P4"
    assert tiers["cls:calendar"] == "P1"
    assert meta["deepread_overflow"] == 0
    assert meta["total_clusters"] == len(clusters)
    assert meta["holding_primary_board_coverage"] == {
        "positions_total": 1,
        "primary_board_present": 1,
        "coverage": 1.0,
    }
    # 排序：P1 > P2 > P3 > P4
    ordered_tiers = [cluster["admission_tier"] for cluster in selected]
    assert ordered_tiers == sorted(ordered_tiers)


def test_rank_deepread_pool_caps_at_48_and_reports_overflow():
    clusters = []
    for i in range(60):
        clusters.append(_cluster(
            f"cls:{i:03d}",
            title=f"普通事件{i}",
            burst=float(i),
            rep_score=1.0,
        ))
    # 额外注入一个高优先级簇，虽 ID 靠后但必须进入池
    clusters.append(_cluster("cls:zzz", title="宁德时代公告", burst=0.0))
    holdings = SimpleNamespace(
        positions=[SimpleNamespace(
            name="宁德时代", symbol="300750",
            primary_board_code="880703", board_codes=["880675"],
        )],
    )
    selected, meta = rank_deepread_pool(
        clusters, holdings_context=holdings, max_pool=48,
    )
    assert len(selected) == 48
    assert meta["deepread_overflow"] == 13
    assert meta["total_clusters"] == 61
    assert selected[0]["cluster_id"] == "cls:zzz"
    assert selected[0]["admission_tier"] == "P1"
    # 其余 47 个按 burst_score 降序
    rest_bursts = [c["burst_score"] for c in selected[1:]]
    assert rest_bursts == sorted(rest_bursts, reverse=True)
    assert meta["holding_primary_board_coverage"]["positions_total"] == 1


def test_prototype_recall_partial_vectors_keeps_embedding_and_lexical_fill():
    from src.got.node4.prototypes import load_board_prototypes

    cards = load_board_prototypes()
    cluster = {
        "cluster_id": "cls:partial",
        "representative": {
            "title": "创新药 种业 粮食",
            "snippet": "",
        },
        "members": [{"title": "创新药 种业 粮食", "raw_key": "r1"}],
    }
    prototype_recall_for_clusters(
        [cluster],
        cards,
        prototype_vectors_by_code={"880652": [1.0, 0.0]},
        cluster_vectors_by_raw_key={"r1": [1.0, 0.0]},
        cos_threshold=0.35,
    )
    candidates = cluster["prototype_candidates"]
    by_code = {item["code"]: item for item in candidates}
    assert by_code["880652"]["method"] == "embedding"
    assert by_code["880710"]["method"] == "lexical"
    assert by_code["880710"]["score"] >= 1.6


def test_rank_deepread_pool_prototypes_applies_quotas_and_family_cap():
    prototypes = {
        "880652": {
            "code": "880652",
            "name": "创新药",
            "family": "医药",
            "aliases": [],
            "cache_name": "",
            "family_keywords": ["创新药"],
        },
        "880312": {
            "code": "880312",
            "name": "石油加工",
            "family": "",
            "aliases": [],
            "cache_name": "",
            "family_keywords": ["原油", "布伦特"],
        },
    }
    clusters = []
    for i in range(10):
        clusters.append(_cluster(
            f"cls:policy-{i}", title=f"国务院稳市政策{i}",
            source="cls", source_type="cls", level="A",
        ))
    for i in range(10):
        clusters.append(_cluster(
            f"cls:supply-{i}", title=f"某矿山事故停产{i}",
        ))
    for i in range(6):
        clusters.append(_cluster(
            f"cls:drug-{i}", title=f"创新药首发定价调整{i}",
        ))
    for i in range(4):
        clusters.append(_cluster(
            f"cls:oil-{i}", title=f"原油布伦特油价上行{i}",
        ))
    selected, meta = rank_deepread_pool(
        clusters, prototypes=prototypes, max_pool=12,
    )
    assert len(selected) == 12
    assert meta["selection"]["strategy"] == "prototype_prefilter_quota"
    assert meta["selection"]["tier_quotas"] == {"P2": 4, "P3": 3}
    assert meta["selection"]["family_cap"] == 4
    assert meta["selection"]["selected_tier_counts"] == {
        "P1": 0, "P2": 4, "P3": 3, "P4": 5,
    }
    selected_ids = {c["cluster_id"] for c in selected}
    assert any(cid.startswith("cls:oil-") for cid in selected_ids)
    medicine = [
        c for c in selected
        if c.get("prototype_prefilter_family") == "医药"
    ]
    assert len(medicine) <= 4


def test_merge_partial_groups_bigram_index_matches_similarity_and_scales():
    import time
    from src.got.node4.v3_clusters import _merge_partial_groups

    bases = [
        {"title": "国家发改委发布新能源储能专项补贴政策"},
        {"title": "国家发改委发布新能源储能专项补贴政策细则"},
        {"title": "完全无关的某公司季度财报电话会纪要"},
    ]
    # 再追加 600 个互不相关标题，验证倒排索引在较大规模下耗时极短。
    # 不能用共享模板的编号字符串：仅数字不同的标题 character-bigram Jaccard
    # 仍会高于 0.45（如 A0000/A0001 约 0.74），会被正确归并。
    import hashlib

    for idx in range(600):
        digest = hashlib.sha1(f"unrelated-seed-{idx}".encode()).hexdigest()[:24]
        bases.append({"title": f"短讯{digest}独立"})
    groups = [[i] for i in range(len(bases))]

    started = time.monotonic()
    merged = _merge_partial_groups(bases, groups)
    elapsed = time.monotonic() - started

    assert merged[0] == [0, 1]
    assert len(merged) == len(bases) - 1
    assert elapsed < 2.0


def test_registry_index_matches_vector_member_key_and_title_similarity():
    import json
    from src.got.node4.v3_clusters import _RegistryIndex

    rows = [
        SimpleNamespace(
            cluster_id="cls:vec",
            first_seen_date="2026-12-20",
            first_member_title="无关标题A",
            centroid_embedding=json.dumps([1.0, 0.0]),
            member_ids=json.dumps(["rk-vec"]),
        ),
        SimpleNamespace(
            cluster_id="cls:key",
            first_seen_date="2026-12-21",
            first_member_title="无关标题B",
            centroid_embedding=None,
            member_ids=json.dumps(["rk-shared"]),
        ),
        SimpleNamespace(
            cluster_id="cls:title",
            first_seen_date="2026-12-22",
            first_member_title="工信部印发算力基础设施高质量发展行动计划",
            centroid_embedding=None,
            member_ids=json.dumps(["rk-title"]),
        ),
    ]
    index = _RegistryIndex(rows)

    vec_hits = index.match({
        "representative": {"title": "新标题"},
        "centroid": [0.99, 0.01],
        "member_ids": ["rk-new-1"],
    })
    assert [row.cluster_id for row, _ in vec_hits] == ["cls:vec"]

    key_hits = index.match({
        "representative": {"title": "新标题"},
        "centroid": None,
        "member_ids": ["rk-shared"],
    })
    assert [row.cluster_id for row, _ in key_hits] == ["cls:key"]

    title_hits = index.match({
        "representative": {"title": "工信部印发算力基础设施高质量发展行动计划通知"},
        "centroid": None,
        "member_ids": ["rk-new-2"],
    })
    assert [row.cluster_id for row, _ in title_hits] == ["cls:title"]
