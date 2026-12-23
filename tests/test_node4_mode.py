# -*- coding: utf-8 -*-
"""Node 4 模式开关矩阵（V2 × V3）与 v3 配置默认值契约测试（2026-12-22）。"""
from __future__ import annotations

import importlib
import logging
import os

import pytest

import src.got.catalyst_config as catalyst_config

_V3_ENV_KEYS = (
    "GOT_NODE4_V2_ENABLED",
    "GOT_NODE4_V3_ENABLED",
    "GOT_NODE4_V3_MIN_PRIORITY",
    "GOT_NODE4_V3_DEEPREAD_MAX",
)


@pytest.mark.parametrize(
    ("v2", "v3", "expected"),
    [
        (False, False, "v1"),
        (False, True, "v1"),
        (True, False, "v2"),
        (True, True, "v3"),
    ],
)
def test_node4_mode_matrix(monkeypatch, v2, v3, expected):
    monkeypatch.setattr(catalyst_config, "GOT_NODE4_V2_ENABLED", v2)
    monkeypatch.setattr(catalyst_config, "GOT_NODE4_V3_ENABLED", v3)
    assert catalyst_config.node4_mode() == expected


def test_v3_without_v2_warns_and_falls_back_to_v1(monkeypatch, caplog):
    monkeypatch.setattr(catalyst_config, "GOT_NODE4_V2_ENABLED", False)
    monkeypatch.setattr(catalyst_config, "GOT_NODE4_V3_ENABLED", True)
    with caplog.at_level(logging.WARNING, logger="src.got.catalyst_config"):
        assert catalyst_config.node4_mode() == "v1"
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "GOT_NODE4_V3_ENABLED" in message and "GOT_NODE4_V2_ENABLED" in message
        for message in messages
    )


def test_v3_default_false_and_config_defaults():
    saved = {key: os.environ.pop(key, None) for key in _V3_ENV_KEYS}
    try:
        mod = importlib.reload(catalyst_config)
        assert mod.GOT_NODE4_V3_ENABLED is False
        assert mod.GOT_NODE4_V2_ENABLED is True
        assert mod.GOT_NODE4_V3_MIN_PRIORITY == pytest.approx(0.18)
        assert mod.GOT_NODE4_V3_DEEPREAD_MAX == 48
        assert mod.node4_mode() == "v2"
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        importlib.reload(catalyst_config)
