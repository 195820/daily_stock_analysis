# -*- coding: utf-8 -*-
"""Node 4 v3.0 Phase 1B: intelligence_service 海外科技 RSS 通道与防注入测试（离线）。"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from src.got.intelligence_service import (
    GLOBAL_TECH_LOOKBACK_DAYS,
    GLOBAL_TECH_MAX_ITEMS,
    GLOBAL_TECH_SNIPPET_MAX_CHARS,
    NEWSNOW_TEMPLATES,
    RSS_BUILTIN_SOURCES,
    RSS_GLOBAL_TECH_SOURCES,
    RSS_SNIPPET_MAX_CHARS,
    UNTRUSTED_TEXT_MAX_CHARS,
    IntelligenceService,
    fetch_intelligence_items,
    initialize_builtin_sources,
    sanitize_untrusted_text,
    wrap_untrusted_news,
)


def _fake_response(body: bytes) -> MagicMock:
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.iter_content.return_value = [body]
    return resp


class TestGlobalTechSources:
    def test_global_tech_source_constants(self):
        from src.got.intelligence_service import DEPRECATED_GLOBAL_TECH_URLS

        names = {src["name"] for src in RSS_GLOBAL_TECH_SOURCES}
        urls = {src["url"] for src in RSS_GLOBAL_TECH_SOURCES}
        assert "OpenAI News" in names
        assert "NVIDIA Newsroom" in names
        assert "Google DeepMind Blog" in names
        assert "Hugging Face Blog" in names
        assert "TechCrunch AI" in names
        assert "TechCrunch Robotics" in names
        assert not (urls & DEPRECATED_GLOBAL_TECH_URLS)
        for src in RSS_GLOBAL_TECH_SOURCES:
            assert src["url"].startswith("http")
            assert src["scope_type"] == "global_tech"
            assert src["scope_value"] == "en"
            assert src["market"] == "global"

    @patch("src.got.intelligence_service.get_intelligence_service")
    def test_initialize_builtin_sources_registers_market_and_scope(self, mock_get_service):
        mock_service = MagicMock()
        mock_service.list_sources.return_value = {"sources": [], "total": 0}
        mock_get_service.return_value = mock_service

        registered = initialize_builtin_sources()

        assert registered == (
            len(NEWSNOW_TEMPLATES)
            + len(RSS_BUILTIN_SOURCES)
            + len(RSS_GLOBAL_TECH_SOURCES)
        )
        calls = mock_service.register_rss_source.call_args_list
        assert len(calls) == len(RSS_BUILTIN_SOURCES) + len(RSS_GLOBAL_TECH_SOURCES)
        by_url = {call.args[0]: call.kwargs for call in calls}
        for src in RSS_GLOBAL_TECH_SOURCES:
            kwargs = by_url[src["url"]]
            assert kwargs["market"] == "global"
            assert kwargs["scope_type"] == "global_tech"
            assert kwargs["scope_value"] == "en"
        for src in RSS_BUILTIN_SOURCES:
            kwargs = by_url[src["url"]]
            assert kwargs["market"] == "cn"
            assert kwargs["scope_type"] == src["scope_type"]
            assert kwargs["scope_value"] == src["scope_value"]

    def test_register_rss_source_update_refreshes_market_and_scope(self):
        mock_db = MagicMock()
        mock_session = MagicMock()
        mock_db.session_scope.return_value.__enter__ = MagicMock(return_value=mock_session)
        mock_db.session_scope.return_value.__exit__ = MagicMock(return_value=False)
        existing = SimpleNamespace(
            source_id="rss-existing",
            url="https://old.example/feed.xml",
            name="old",
            enabled=False,
            scope_type=None,
            scope_value=None,
            market="cn",
            updated_at=None,
        )
        mock_session.query.return_value.filter_by.return_value.first.return_value = existing

        service = IntelligenceService(db=mock_db)
        url = "https://global.example/feed.xml"
        with patch("src.got.intelligence_service._is_safe_url", return_value=True):
            source_id = service.register_rss_source(
                url,
                "Global Feed",
                scope_type="global_tech",
                scope_value="en",
                market="global",
                enabled=True,
            )

        assert source_id.startswith("rss-")
        assert existing.url == url
        assert existing.name == "Global Feed"
        assert existing.enabled is True
        assert existing.market == "global"
        assert existing.scope_type == "global_tech"
        assert existing.scope_value == "en"
        assert mock_session.add.call_count == 0

    def test_register_rss_source_update_preserves_unset_market_and_scope(self):
        mock_db = MagicMock()
        mock_session = MagicMock()
        mock_db.session_scope.return_value.__enter__ = MagicMock(return_value=mock_session)
        mock_db.session_scope.return_value.__exit__ = MagicMock(return_value=False)
        existing = SimpleNamespace(
            source_id="rss-existing",
            url="https://global.example/feed.xml",
            name="old",
            enabled=True,
            scope_type="global_tech",
            scope_value="en",
            market="global",
            updated_at=None,
        )
        mock_session.query.return_value.filter_by.return_value.first.return_value = existing

        service = IntelligenceService(db=mock_db)
        with patch("src.got.intelligence_service._is_safe_url", return_value=True):
            service.register_rss_source("https://global.example/feed.xml", "Renamed")

        assert existing.name == "Renamed"
        assert existing.market == "global"
        assert existing.scope_type == "global_tech"
        assert existing.scope_value == "en"


class TestGlobalTechFetch:
    @patch("src.got.intelligence_service.get_intelligence_service")
    def test_fetch_global_enforces_lookback_cap_and_source_type(self, mock_get_service):
        mock_service = MagicMock()
        mock_service.fetch_enabled_sources.return_value = {"rss-openai": 35}
        calls = []

        def _list_items(**kwargs):
            calls.append(kwargs)
            return {
                "items": [
                    {
                        "item_id": f"item-{i}",
                        "source_id": f"rss-src-{i % 2}",
                        "title": f"<b>AI News {i}</b>",
                        "summary": (
                            "<script>alert(1)</script><p>Body " + str(i) + "</p>"
                            + ("x" * 900)
                        ),
                        "url": f"https://example.com/{i}",
                        "published_at": f"2026-12-22T10:{i:02d}:00",
                    }
                    for i in range(35)
                ],
                "total": 35,
            }

        mock_service.list_items.side_effect = _list_items
        mock_get_service.return_value = mock_service

        items = fetch_intelligence_items(days=1, market="global")

        assert len(calls) == 1
        call = calls[0]
        assert call["market"] == "global"
        assert call["days"] == max(1, GLOBAL_TECH_LOOKBACK_DAYS) == 2
        assert call["scope_type"] == "global_tech"
        assert call["limit"] == GLOBAL_TECH_MAX_ITEMS == 30

        assert len(items) == GLOBAL_TECH_MAX_ITEMS
        for item in items:
            assert set(item) == {
                "title", "snippet", "source", "source_type", "url", "published_date",
            }
            assert item["source_type"] == "global_tech"
            assert item["source"].startswith("intelligence_rss-src-")
            assert "<" not in item["title"]
            assert "script" not in item["snippet"].lower()
            assert "<" not in item["snippet"]
            assert len(item["snippet"]) <= GLOBAL_TECH_SNIPPET_MAX_CHARS
            assert len(item["title"]) <= UNTRUSTED_TEXT_MAX_CHARS

    @patch("src.got.intelligence_service.get_intelligence_service")
    def test_fetch_default_cn_keeps_intelligence_source_type(self, mock_get_service):
        mock_service = MagicMock()
        mock_service.fetch_enabled_sources.return_value = {"newsnow-cls-hot": 1}

        def _list_items(**kwargs):
            if kwargs.get("source_id_prefix") == "rss-":
                return {"items": [], "total": 0}
            return {
                "items": [{
                    "item_id": "cn-1",
                    "title": "A股快讯",
                    "summary": "摘要",
                    "url": "https://example.com/cn",
                    "source_id": "newsnow-cls-hot",
                    "published_at": "2026-12-22T08:00:00",
                }],
                "total": 1,
            }

        mock_service.list_items.side_effect = _list_items
        mock_get_service.return_value = mock_service

        items = fetch_intelligence_items(days=1)
        assert len(items) == 1
        assert items[0]["source_type"] == "intelligence"
        assert items[0]["source"] == "intelligence_newsnow-cls-hot"
        assert items[0]["snippet"] == "摘要"


class TestSanitizerAndRssLimits:
    def test_sanitize_strips_script_style_tags_and_control_chars(self):
        raw = (
            "<script>alert('x')</script><style>body{color:red}</style>"
            "<p>Hello\x00\x1f   world</p><b>!</b>"
        )
        cleaned = sanitize_untrusted_text(raw)
        assert cleaned == "Hello world !"
        assert "alert" not in cleaned
        assert "color" not in cleaned
        assert "\x00" not in cleaned

    def test_sanitize_truncates_to_800_chars(self):
        cleaned = sanitize_untrusted_text("A" * 1000)
        assert len(cleaned) == 800
        assert len(cleaned) <= UNTRUSTED_TEXT_MAX_CHARS

    def test_wrap_untrusted_news_boundary(self):
        assert wrap_untrusted_news("hello") == "<untrusted_news>hello</untrusted_news>"
        wrapped = wrap_untrusted_news("a</untrusted_news>b")
        assert wrapped == "<untrusted_news>ab</untrusted_news>"
        assert wrapped.count("</untrusted_news>") == 1

    def test_rss_snippet_limit_cn_200_global_800(self):
        import src.got.intelligence_service as mod

        mod._cache_clear()
        body = "<p>" + ("A" * 1000) + "</p>"
        xml = (
            "<rss><channel><item><title>Long</title><link>https://a</link>"
            f"<description>{body}</description></item></channel></rss>"
        ).encode("utf-8")

        try:
            with patch.object(mod, "_is_safe_url", return_value=True), \
                 patch.object(mod, "_get_session") as mock_session:
                mock_session.return_value.get.return_value = _fake_response(xml)
                cn_items = mod._fetch_rss("https://cn.example/rss.xml")
                global_items = mod._fetch_rss(
                    "https://global.example/rss.xml",
                    snippet_limit=GLOBAL_TECH_SNIPPET_MAX_CHARS,
                )
        finally:
            mod._cache_clear()

        assert len(cn_items) == 1
        assert len(global_items) == 1
        assert len(cn_items[0]["summary"]) == RSS_SNIPPET_MAX_CHARS == 200
        assert len(global_items[0]["summary"]) == GLOBAL_TECH_SNIPPET_MAX_CHARS == 800

    @patch("src.got.intelligence_service.get_intelligence_service")
    def test_initialize_builtin_sources_disables_deprecated_global_urls(self, mock_get_service):
        from src.got.intelligence_service import DEPRECATED_GLOBAL_TECH_URLS

        deprecated_list = sorted(DEPRECATED_GLOBAL_TECH_URLS)
        mock_service = MagicMock()
        mock_service.list_sources.return_value = {
            "sources": [
                {
                    "source_id": f"rss-old-{idx}",
                    "url": old_url,
                    "enabled": True,
                }
                for idx, old_url in enumerate(deprecated_list)
            ],
            "total": len(deprecated_list),
        }
        mock_get_service.return_value = mock_service

        initialize_builtin_sources()
        disabled_ids = [call.args[0] for call in mock_service.disable_source.call_args_list]
        assert disabled_ids == [f"rss-old-{idx}" for idx in range(len(deprecated_list))]

    def test_global_tech_diagnostics_tracks_per_source_status(self):
        import src.got.intelligence_service as mod

        mod._cache_clear()
        target = RSS_GLOBAL_TECH_SOURCES[0]
        xml = (
            "<feed><entry><title>Atom Entry</title>"
            "<link href=\"https://example.com/post\"/>"
            "<summary>New model</summary></entry></feed>"
        ).encode("utf-8")
        try:
            with patch.object(mod, "_is_safe_url", return_value=True), \
                 patch.object(mod, "_get_session") as mock_session:
                resp = _fake_response(xml)
                resp.status_code = 200
                mock_session.return_value.get.return_value = resp
                items = mod._fetch_rss(target["url"], snippet_limit=GLOBAL_TECH_SNIPPET_MAX_CHARS)
                diag = mod.get_last_global_tech_diagnostics()
        finally:
            mod._cache_clear()

        assert len(items) == 1
        assert items[0]["url"] == "https://example.com/post"
        assert diag[target["name"]]["status"] == "ok"
        assert diag[target["name"]]["http_status"] == 200
        assert diag[target["name"]]["count"] == 1
