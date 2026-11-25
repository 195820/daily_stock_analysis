# -*- coding: utf-8 -*-
"""Node 6 F0 融合模型：rank/方向/缺失/覆盖率/模型卡。"""

from __future__ import annotations

import pytest

from src.got.node6.fusion import FusionModel
from src.got.node6.fusion_features import ALL_FEATURES


def _one_feature_model(feature: str = "t_ma60_bias") -> FusionModel:
    return FusionModel(
        model_version="test",
        feature_version="test",
        groups={"T": (feature,)},
        weights={"T": 1.0},
        directions={feature: 1.0},
        coverage_floor=0.6,
        min_coverage=0.4,
    )


def test_rank_order_and_centering():
    model = _one_feature_model()
    scores = model.score_rows({
        "A": {"t_ma60_bias": 0.3},
        "B": {"t_ma60_bias": 0.1},
        "C": {"t_ma60_bias": -0.2},
    })
    assert [scores[code].rank for code in ("A", "B", "C")] == [1, 2, 3]
    assert scores["A"].score > scores["B"].score > scores["C"].score
    assert abs(scores["B"].score) < 1e-9
    assert scores["A"].coverage == 1.0


def test_missing_is_neutral_and_coverage_shrinks():
    model = FusionModel(
        model_version="test",
        feature_version="test",
        groups={"T": ("t_ma60_bias", "t_relative_strength")},
        weights={"T": 1.0},
        directions={"t_ma60_bias": 1.0, "t_relative_strength": 1.0},
        coverage_floor=0.6,
        min_coverage=0.4,
    )
    scores = model.score_rows({
        "A": {"t_ma60_bias": 1.0},
        "B": {"t_ma60_bias": 2.0, "t_relative_strength": 1.0},
    })
    # A 只有 1/2 覆盖：组覆盖 0.5 -> shrink 0.5/0.6，score 被收缩但仍可比较。
    assert scores["A"].coverage == 0.5
    assert "t_relative_strength" in scores["A"].missing
    assert scores["B"].coverage == 1.0
    assert scores["B"].score > scores["A"].score


def test_min_coverage_marks_unselectable():
    model = _one_feature_model()
    scores = model.score_rows({
        "A": {},
        "B": {"t_ma60_bias": 0.0},
    })
    assert scores["A"].selectable is False
    assert scores["A"].score == 0.0
    assert scores["B"].selectable is True


def test_negative_direction_is_flipped():
    model = FusionModel(
        model_version="test",
        feature_version="test",
        groups={"T": ("t_overheat_severity",)},
        weights={"T": 1.0},
        directions={"t_overheat_severity": -1.0},
    )
    scores = model.score_rows({
        "HOT": {"t_overheat_severity": 0.9},
        "COOL": {"t_overheat_severity": 0.1},
    })
    assert scores["COOL"].score > scores["HOT"].score


def test_group_ablation_renormalizes_weights():
    model = FusionModel.default()
    ablated = model.subset(["T", "C"])
    assert set(ablated.groups) == {"T", "C"}
    assert abs(sum(ablated.weights.values()) - 1.0) < 1e-9
    assert ablated.weights["T"] == pytest.approx(0.5)


def test_model_card_roundtrip_and_tamper():
    model = FusionModel.default()
    card = model.to_card()
    loaded = FusionModel.from_card(card)
    assert loaded.model_version == model.model_version
    assert loaded.features == model.features
    assert loaded.sha256 == card["sha256"]
    tampered = dict(card)
    tampered["coverage_floor"] = 0.99
    with pytest.raises(ValueError):
        FusionModel.from_card(tampered)


def test_no_a6_strength_in_main_features():
    assert "a6_strength" not in FusionModel.default().features
    assert "a6_strength_diag" not in ALL_FEATURES
