# -*- coding: utf-8 -*-
"""Node 4 v3.0 Phase 1A：news_feeds 隔夜回溯、wallstreetcn 诊断与早报拆条。"""

from __future__ import annotations

from datetime import datetime

import requests

from src.got import news_feeds


class _FakeResponse:
    def __init__(self, payload=None, status_code=200, http_error=None):
        self._payload = payload
        self.status_code = status_code
        self._http_error = http_error

    def raise_for_status(self):
        if self._http_error is not None:
            raise self._http_error

    def json(self):
        return self._payload


def _ctime(dt: datetime) -> int:
    return int(dt.timestamp())


def _roll_item(title: str, dt: datetime, level: str = "") -> dict:
    return {
        "title": title,
        "content": f"{title}正文",
        "ctime": _ctime(dt),
        "level": level,
    }


def test_fetch_cls_telegraph_backfills_overnight_important(monkeypatch):
    now = datetime(2026, 12, 23, 13, 40)
    regular_roll = [
        _roll_item("当日快讯一", datetime(2026, 12, 23, 13, 0)),
        _roll_item("当日快讯二", datetime(2026, 12, 23, 12, 0)),
    ]
    extra_page_1 = [
        _roll_item("OpenAI发布新模型", datetime(2026, 12, 23, 8, 0)),
        _roll_item("普通快讯", datetime(2026, 12, 23, 7, 30)),
        _roll_item("A级隔夜重磅二", datetime(2026, 12, 23, 6, 0), level="A"),
        _roll_item("A级隔夜重磅", datetime(2026, 12, 22, 22, 0), level="A"),
    ]
    extra_page_2 = [
        _roll_item("A级隔夜重磅", datetime(2026, 12, 22, 22, 0), level="A"),
        _roll_item("早于窗口重磅", datetime(2026, 12, 22, 19, 59), level="A"),
    ]

    calls = []

    def fake_cls_get(url, params):
        calls.append(dict(params))
        if params["last_time"] == "0":
            roll = regular_roll
        elif params["last_time"] == str(_ctime(datetime(2026, 12, 23, 12, 0))):
            roll = extra_page_1
        else:
            roll = extra_page_2
        return _FakeResponse({"errno": 0, "data": {"roll_data": roll}})

    monkeypatch.setattr(news_feeds, "_cls_get", fake_cls_get)

    items = news_feeds.fetch_cls_telegraph(limit=2, now=now)

    titles = [item["title"] for item in items]
    assert titles == [
        "当日快讯一",
        "当日快讯二",
        "OpenAI发布新模型",
        "A级隔夜重磅二",
        "A级隔夜重磅",
    ]
    assert "普通快讯" not in titles
    assert "早于窗口重磅" not in titles
    assert titles.count("A级隔夜重磅") == 1

    assert len(calls) == 3
    assert calls[0]["rn"] == "2"
    assert calls[1]["last_time"] == str(_ctime(datetime(2026, 12, 23, 12, 0)))
    assert calls[2]["last_time"] == str(_ctime(datetime(2026, 12, 22, 22, 0)))


def test_fetch_cls_telegraph_no_backfill_when_window_already_covers(monkeypatch):
    now = datetime(2026, 12, 23, 13, 40)
    roll = [
        _roll_item("当日快讯一", datetime(2026, 12, 23, 9, 20)),
        _roll_item("当日快讯二", datetime(2026, 12, 23, 9, 10)),
    ]
    calls = []

    def fake_cls_get(url, params):
        calls.append(dict(params))
        return _FakeResponse({"errno": 0, "data": {"roll_data": roll}})

    monkeypatch.setattr(news_feeds, "_cls_get", fake_cls_get)

    items = news_feeds.fetch_cls_telegraph(limit=2, now=now)
    assert len(items) == 2
    assert len(calls) == 1


def test_wallstreetcn_diag_error_reports_http_status(monkeypatch):
    err = requests.HTTPError("503 Server Error")
    monkeypatch.setattr(
        news_feeds.requests,
        "get",
        lambda *args, **kwargs: _FakeResponse(status_code=503, http_error=err),
    )

    items, diag = news_feeds.fetch_wallstreetcn_news_with_diag(5)

    assert items == []
    assert diag["status"] == "error"
    assert diag["http_status"] == 503
    assert "503" in diag["error"]
    assert diag["count"] == 0
    assert news_feeds.get_last_feed_diagnostics()["wallstreetcn"]["status"] == "error"


def test_wallstreetcn_diag_empty(monkeypatch):
    monkeypatch.setattr(
        news_feeds.requests,
        "get",
        lambda *args, **kwargs: _FakeResponse(
            payload={"data": {"items": []}}, status_code=200,
        ),
    )

    items, diag = news_feeds.fetch_wallstreetcn_news_with_diag(5)

    assert items == []
    assert diag == {
        "status": "empty",
        "http_status": 200,
        "error": "",
        "count": 0,
    }
    assert news_feeds.get_last_feed_diagnostics()["wallstreetcn"]["status"] == "empty"


def test_wallstreetcn_diag_ok_and_list_wrapper(monkeypatch):
    display_time = _ctime(datetime(2026, 12, 23, 9, 15))
    payload = {
        "data": {
            "items": [
                {
                    "content_text": "华尔街见闻快讯正文",
                    "display_time": display_time,
                    "is_important": True,
                    "uri": "12345",
                },
                {"content_text": "   ", "display_time": display_time},
            ],
        },
    }
    monkeypatch.setattr(
        news_feeds.requests,
        "get",
        lambda *args, **kwargs: _FakeResponse(payload=payload, status_code=200),
    )

    items, diag = news_feeds.fetch_wallstreetcn_news_with_diag(5)

    assert diag["status"] == "ok"
    assert diag["http_status"] == 200
    assert diag["error"] == ""
    assert diag["count"] == 1
    assert len(items) == 1
    assert items[0]["source"] == "wallstreetcn"
    assert items[0]["source_type"] == "wallstreetcn"
    assert items[0]["url"] == "https://wallstreetcn.com/articles/12345"
    assert items[0]["level"] == "A"
    assert items[0]["snippet"] == "华尔街见闻快讯正文"

    wrapped = news_feeds.fetch_wallstreetcn_news(5)
    assert wrapped == items


def test_split_digest_items_splits_numbered_and_semicolon():
    title = "财联社12月23日早报：1、央行开展逆回购；2、OpenAI发布新模型；3、新能源汽车销量增长"
    item = {
        "title": title,
        "snippet": title,
        "source": "cls",
        "source_type": "cls",
        "url": "https://example.com/digest",
        "published_date": "2026-12-23 08:00:00",
        "level": "A",
        "is_important": True,
    }

    out = news_feeds.split_digest_items([item])

    assert [child["title"] for child in out] == [
        "央行开展逆回购",
        "OpenAI发布新模型",
        "新能源汽车销量增长",
    ]
    for child in out:
        assert child["is_digest"] is False
        assert child["source"] == "cls"
        assert child["source_type"] == "cls"
        assert child["url"] == "https://example.com/digest"
        assert child["published_date"] == "2026-12-23 08:00:00"
        assert child["level"] == "A"
        assert child["is_important"] is True


def test_split_digest_items_splits_snippet_with_circled_numbers():
    item = {
        "title": "早报",
        "snippet": "①比亚迪发布新电池；②宁德时代签订大单",
        "source": "cls",
        "source_type": "cls",
        "url": "",
        "published_date": "2026-12-23 08:00:00",
        "level": "",
        "is_important": False,
    }

    out = news_feeds.split_digest_items([item])

    assert [child["title"] for child in out] == [
        "比亚迪发布新电池",
        "宁德时代签订大单",
    ]
    assert all(child["is_digest"] is False for child in out)


def test_split_digest_items_marks_unsplittable_macro_digest():
    item = {
        "title": "三大指数集体收涨，两市成交额破万亿",
        "snippet": "三大指数集体收涨，两市成交额破万亿。",
        "source": "eastmoney",
        "source_type": "eastmoney",
        "url": "",
        "published_date": "2026-12-23 15:00:00",
        "level": "",
    }

    out = news_feeds.split_digest_items([item])

    assert len(out) == 1
    assert out[0]["is_digest"] is True
    assert "is_digest" not in item


def test_split_digest_items_passthrough_non_digest_unchanged():
    item = {
        "title": "贵州茅台发布公告",
        "snippet": "贵州茅台发布公告正文",
        "source": "cls",
        "source_type": "cls",
        "url": "",
        "published_date": "2026-12-23 10:00:00",
        "level": "",
    }

    out = news_feeds.split_digest_items([item])

    assert len(out) == 1
    assert out[0] is item
    assert "is_digest" not in out[0]


def test_merge_all_splits_digest_before_dedup_and_weight():
    digest = {
        "title": "财联社早报：1、央行开展逆回购；2、OpenAI发布新模型",
        "snippet": "财联社早报：1、央行开展逆回购；2、OpenAI发布新模型",
        "source": "cls",
        "source_type": "cls",
        "url": "",
        "published_date": "2026-12-23 08:00:00",
        "level": "A",
    }

    merged, pool = news_feeds._merge_all([], [digest], [], [], [])

    assert [item["title"] for item in pool] == ["央行开展逆回购", "OpenAI发布新模型"]
    assert [item["title"] for item in merged] == ["央行开展逆回购", "OpenAI发布新模型"]
    assert all(item["is_digest"] is False for item in pool)
