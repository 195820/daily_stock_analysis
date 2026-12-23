# -*- coding: utf-8 -*-
"""Node 4 v3 embedding 阶段：批量并发 + 跨日 SQLite 缓存 + 15s 硬 deadline 离线单测。"""
from __future__ import annotations

import sqlite3
import sys
import threading
import time
import types
from datetime import date, timedelta

import pytest

from src.got import glue_pipeline
from src.got.glue_pipeline import (
    EmbeddingDeadlineExceeded,
    embed_texts_batch,
)
from src.got.news_retrieval import (
    EMBED_STAGE_DEADLINE_S,
    EmbedCacheV3,
    embed_texts_cached_v3,
)


class _Resp:
    def __init__(self, vectors):
        self.data = [{"embedding": list(v)} for v in vectors]


@pytest.fixture(autouse=True)
def _embedding_config(monkeypatch):
    monkeypatch.setattr(glue_pipeline, "GLUE_EMBEDDING_API_KEY", "test-key")
    monkeypatch.setattr(glue_pipeline, "GLUE_EMBEDDING_MODEL", "test-embed")
    monkeypatch.setattr(glue_pipeline, "GLUE_EMBEDDING_BASE_URL", "https://example.invalid/v1")


def _install_fake_litellm(monkeypatch, embedding_fn):
    module = types.SimpleNamespace(embedding=embedding_fn)
    monkeypatch.setitem(sys.modules, "litellm", module)


def _vector_for(text: str):
    return [float(len(text)), float(sum(text.encode("utf-8")) % 97)]


def test_cache_hit_avoids_embedding_calls(tmp_path, monkeypatch):
    cache_path = tmp_path / "embed_cache_v3.sqlite"
    cache = EmbedCacheV3(cache_path)
    cache.put_many({"alpha": [1.0, 2.0]})

    calls = []

    def fake_embedding(**kwargs):
        calls.append(list(kwargs["input"]))
        return _Resp([_vector_for(t) for t in kwargs["input"]])

    _install_fake_litellm(monkeypatch, fake_embedding)

    result, stats = embed_texts_cached_v3(
        ["alpha"], cache_path=cache_path, deadline_seconds=5.0,
    )

    assert result == {"alpha": [1.0, 2.0]}
    assert calls == []
    assert stats["cache_hits"] == 1
    assert stats["misses"] == 0
    assert stats["embedded"] == 0


def test_batch_concurrency_and_input_order(tmp_path, monkeypatch):
    texts = [f"t{i}" for i in range(5)]
    expected = {t: [float(i), float(i * 10)] for i, t in enumerate(texts)}
    lock = threading.Lock()
    counter = {"n": 0}
    barrier = threading.Barrier(2)

    def fake_embedding(**kwargs):
        with lock:
            call_no = counter["n"]
            counter["n"] += 1
        if call_no < 2:
            # 串行实现会在此超时（BrokenBarrierError），并发实现立即通过
            barrier.wait(timeout=2.0)
        return _Resp([expected[t] for t in kwargs["input"]])

    _install_fake_litellm(monkeypatch, fake_embedding)
    cache_path = tmp_path / "embed_cache_v3.sqlite"

    result, stats = embed_texts_cached_v3(
        texts,
        cache_path=cache_path,
        deadline_seconds=5.0,
        batch_size=2,
        max_workers=2,
    )

    assert list(result.keys()) == texts
    assert result == expected
    assert stats["embedded"] == len(texts)
    assert stats["cache_hits"] == 0
    # 缓存落盘后二次调用全部命中且顺序一致
    cached = EmbedCacheV3(cache_path).get_many(texts)
    assert cached == expected


def test_missing_key_fail_open_keeps_partial_cache(tmp_path, monkeypatch):
    cache_path = tmp_path / "embed_cache_v3.sqlite"
    EmbedCacheV3(cache_path).put_many({"cached": [9.0, 8.0]})
    monkeypatch.setattr(glue_pipeline, "GLUE_EMBEDDING_API_KEY", "")

    result, stats = embed_texts_cached_v3(
        ["cached", "missing"], cache_path=cache_path, deadline_seconds=1.0,
    )

    assert result == {"cached": [9.0, 8.0]}
    assert stats["cache_hits"] == 1
    assert stats["misses"] == 1
    assert stats["embedded"] == 0
    assert stats["deadline_exceeded"] == 0
    assert EmbedCacheV3(cache_path).get_many(["missing"]) == {}


def test_max_miss_limits_to_first_newest_texts(tmp_path, monkeypatch):
    texts = [f"news{i}" for i in range(5)]

    def fake_embedding(**kwargs):
        return _Resp([_vector_for(t) for t in kwargs["input"]])

    _install_fake_litellm(monkeypatch, fake_embedding)
    cache_path = tmp_path / "embed_cache_v3.sqlite"

    result, stats = embed_texts_cached_v3(
        texts,
        cache_path=cache_path,
        deadline_seconds=5.0,
        batch_size=2,
        max_workers=2,
        max_miss=2,
    )

    assert list(result.keys()) == texts[:2]
    assert stats["misses"] == 5
    assert stats["skipped"] == 3
    assert stats["embedded"] == 2
    assert EmbedCacheV3(cache_path).get_many(texts[2:]) == {}


def test_max_miss_warm_newest_window_does_not_embed_older_items(tmp_path, monkeypatch):
    texts = [f"news{i}" for i in range(5)]
    cache_path = tmp_path / "embed_cache_v3.sqlite"
    EmbedCacheV3(cache_path).put_many({texts[0]: [1.0, 0.0], texts[1]: [0.0, 1.0]})

    def _must_not_embed(**kwargs):  # pragma: no cover - 调用即失败
        raise AssertionError(f"最新窗口已缓存，不应补嵌更早文本: {kwargs}")

    _install_fake_litellm(monkeypatch, _must_not_embed)
    result, stats = embed_texts_cached_v3(
        texts,
        cache_path=cache_path,
        deadline_seconds=5.0,
        batch_size=2,
        max_workers=2,
        max_miss=2,
    )

    assert list(result.keys()) == texts[:2]
    assert stats["cache_hits"] == 2
    assert stats["misses"] == 3
    assert stats["embedded"] == 0
    assert stats["skipped"] == 3
    assert EmbedCacheV3(cache_path).get_many(texts[2:]) == {}


def test_embed_cache_v3_evicts_entries_older_than_30_days(tmp_path):
    cache_path = tmp_path / "embed_cache_v3.sqlite"
    cache = EmbedCacheV3(cache_path)
    cache.put_many({"old": [1.0], "recent": [2.0]})

    old_date = (date.today() - timedelta(days=31)).isoformat()
    recent_date = (date.today() - timedelta(days=29)).isoformat()
    with sqlite3.connect(str(cache_path)) as conn:
        conn.execute(
            "UPDATE embeddings SET last_access_date=? WHERE key=?",
            (old_date, EmbedCacheV3._key("old")),
        )
        conn.execute(
            "UPDATE embeddings SET last_access_date=? WHERE key=?",
            (recent_date, EmbedCacheV3._key("recent")),
        )
        conn.commit()

    removed = cache.evict_older_than(30)

    assert removed == 1
    assert cache.get_many(["old", "recent"]) == {"recent": [2.0]}


def test_batch_deadline_sets_cancel_event_and_blocks_on_vectors(monkeypatch):
    started = threading.Event()
    release = threading.Event()
    written = []
    written_event = threading.Event()

    def slow_embedding(**kwargs):
        started.set()
        release.wait(timeout=3.0)
        return _Resp([_vector_for(t) for t in kwargs["input"]])

    _install_fake_litellm(monkeypatch, slow_embedding)
    cancel_event = threading.Event()

    def on_vectors(batch_texts, vectors):
        written.append((list(batch_texts), vectors))
        written_event.set()

    deadline = time.monotonic() + 0.2
    try:
        with pytest.raises(EmbeddingDeadlineExceeded):
            embed_texts_batch(
                ["slow-text"],
                batch_size=1,
                max_workers=1,
                timeout=5.0,
                max_retries=0,
                deadline_monotonic=deadline,
                cancel_event=cancel_event,
                on_vectors=on_vectors,
            )
        assert started.wait(timeout=1.0)
        assert cancel_event.is_set()

        # 释放仍在运行的 worker：它在返回后必须检查 cancel_event，不得调用 on_vectors
        release.set()
        assert not written_event.wait(timeout=0.3)
        assert written == []
    finally:
        release.set()


def test_batch_per_batch_timeout_triggers_deadline(monkeypatch):
    release = threading.Event()

    def slow_embedding(**kwargs):
        release.wait(timeout=3.0)
        return _Resp([_vector_for(t) for t in kwargs["input"]])

    _install_fake_litellm(monkeypatch, slow_embedding)
    on_vectors_calls = []
    cancel_event = threading.Event()
    try:
        with pytest.raises(EmbeddingDeadlineExceeded):
            embed_texts_batch(
                ["a", "b"],
                batch_size=1,
                max_workers=2,
                timeout=0.1,
                max_retries=0,
                cancel_event=cancel_event,
                on_vectors=lambda batch, vecs: on_vectors_calls.append(batch),
            )
        assert cancel_event.is_set()
        assert on_vectors_calls == []
    finally:
        release.set()


def test_cached_v3_deadline_no_orphan_cache_write(tmp_path, monkeypatch):
    release = threading.Event()
    started = threading.Event()

    def slow_embedding(**kwargs):
        started.set()
        release.wait(timeout=3.0)
        return _Resp([_vector_for(t) for t in kwargs["input"]])

    _install_fake_litellm(monkeypatch, slow_embedding)
    cache_path = tmp_path / "embed_cache_v3.sqlite"

    try:
        result, stats = embed_texts_cached_v3(
            ["slow-news"],
            cache_path=cache_path,
            deadline_seconds=0.2,
            batch_size=1,
            max_workers=1,
            timeout=5.0,
            max_retries=0,
        )
        assert started.wait(timeout=1.0)
        assert result == {}
        assert stats["deadline_exceeded"] == 1
        assert stats["cancelled"] == 1
        assert stats["embedded"] == 0

        # 超时后放行 worker，确认延迟返回不会补写缓存
        release.set()
        time.sleep(0.15)
        assert EmbedCacheV3(cache_path).get_many(["slow-news"]) == {}
    finally:
        release.set()


def test_embed_stage_deadline_constant_is_15s():
    assert EMBED_STAGE_DEADLINE_S == 15.0


def test_dashscope_embedding_batches_are_capped_to_ten(monkeypatch):
    monkeypatch.setattr(
        glue_pipeline,
        "GLUE_EMBEDDING_BASE_URL",
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
    )
    calls = []

    def fake_embedding(**kwargs):
        calls.append(len(kwargs["input"]))
        return _Resp([_vector_for(t) for t in kwargs["input"]])

    _install_fake_litellm(monkeypatch, fake_embedding)
    texts = [f"batch-{i}" for i in range(25)]
    vectors = embed_texts_batch(texts, batch_size=25, max_workers=4, timeout=5.0)
    assert len(vectors) == 25
    assert max(calls) <= 10
    assert sum(calls) == 25
