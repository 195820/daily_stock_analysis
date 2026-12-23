# -*- coding: utf-8 -*-
"""Node 4 v3.0 Phase 1：314 板块语义原型卡与确定性词法召回回归。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.build_board_prototypes_314 import (
    build_board_prototypes_payload,
    compute_boards_hash,
)
from src.got.node4.prototypes import (
    lexical_recall_score,
    load_board_prototypes,
    prototype_embedding_text,
    recall_prototype_candidates,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
PROTOTYPES_PATH = REPO_ROOT / "data" / "got_node4" / "board_prototypes_314.json"
REQUIRED_CARD_FIELDS = {
    "code",
    "name",
    "board_type",
    "family",
    "aliases",
    "cache_name",
    "top10_stocks",
    "top10_stock_codes",
    "family_keywords",
    "prototype_text",
}


def _load_raw_payload() -> dict:
    return json.loads(PROTOTYPES_PATH.read_text(encoding="utf-8"))


def test_board_prototypes_json_covers_all_314_boards_and_required_fields():
    payload = _load_raw_payload()
    assert payload["version"]
    assert payload["built_as_of"] == "2026-12-22"
    boards = payload["boards"]
    assert isinstance(boards, dict)
    assert len(boards) == 314
    assert payload["boards_hash"] == compute_boards_hash(boards)

    for code, card in boards.items():
        assert card["code"] == code
        assert REQUIRED_CARD_FIELDS <= set(card)
        assert card["name"]
        assert card["board_type"] in ("industry", "concept")
        assert isinstance(card["aliases"], list)
        assert isinstance(card["top10_stocks"], list)
        assert isinstance(card["top10_stock_codes"], list)
        assert isinstance(card["family_keywords"], list)
        assert len(card["top10_stocks"]) == len(card["top10_stock_codes"])
        assert len(card["top10_stock_codes"]) <= 10
        assert len(card["top10_stock_codes"]) == len(set(card["top10_stock_codes"]))
        assert card["name"] in card["prototype_text"]
        if card["cache_name"] and card["cache_name"] != card["name"]:
            assert card["cache_name"] in card["aliases"]
            assert card["cache_name"] in card["prototype_text"]

    assert boards["880703"]["name"] == "人形机器人"
    assert boards["880675"]["name"] == "减速器"
    assert boards["880703"]["family"] == "机器人"
    assert boards["880675"]["family"] == "机器人"
    assert boards["880703"]["cache_name"] == "人形机器"
    assert "人形机器" in boards["880703"]["aliases"]
    assert len(boards["880703"]["top10_stock_codes"]) == 10
    assert "人形机器人" in boards["880703"]["family_keywords"]


def test_load_board_prototypes_and_embedding_text_contract():
    cards = load_board_prototypes()
    assert len(cards) == 314
    assert cards["880703"]["name"] == "人形机器人"
    assert cards["880675"]["name"] == "减速器"
    assert prototype_embedding_text(cards["880703"]) == cards["880703"]["prototype_text"]
    assert "减速器" in prototype_embedding_text(cards["880675"])
    assert lexical_recall_score("", cards["880703"]) == 0.0


def test_gpt_ada_lexical_recall_hits_humanoid_robot_and_reducer_in_top8():
    cards = load_board_prototypes()
    text = "OpenAI GPT-Ada 灵巧操作/机器人硬件/减速器/人形机器人"
    candidates = recall_prototype_candidates(text, cards, top_k=12)
    codes = [str(item["code"]) for item in candidates]
    assert "880703" in codes[:8]
    assert "880675" in codes[:8]
    scores = [float(item["score"]) for item in candidates]
    assert scores == sorted(scores, reverse=True)
    assert all(score >= 1.6 for score in scores)


@pytest.mark.parametrize(
    "text",
    [
        "明年养老金将适当提高",
        "两市震荡整理",
        "某明星娱乐热搜",
    ],
)
def test_macro_negative_texts_do_not_hit_food_or_irrelevant_boards(text: str):
    cards = load_board_prototypes()
    candidates = recall_prototype_candidates(text, cards, top_k=12)
    codes = [str(item["code"]) for item in candidates]
    assert "880375" not in codes
    assert candidates == []
    assert lexical_recall_score(text, cards["880375"]) == 0.0


def test_builder_payload_is_idempotent_and_matches_persisted_artifact():
    first = build_board_prototypes_payload(as_of="2026-12-22")
    second = build_board_prototypes_payload(as_of="2026-12-22")
    assert first == second
    assert first["boards_hash"] == compute_boards_hash(first["boards"])
    assert first == _load_raw_payload()
