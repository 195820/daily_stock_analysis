# -*- coding: utf-8 -*-
"""Node 2 监督模型探针：契约冻结 + 净化切分 + 权重/选参纯函数测试。"""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np

from scripts.audit_node2_factor_ceiling import FACTOR_SPECS
from scripts.audit_node2_b_residual import RESIDUAL_SPECS
from scripts.audit_node2_model_probe import (
    FEATURE_KEYS,
    balanced_weights,
    purged_folds,
    temporal_split,
    _select_hgb,
    _top_recall,
)


def _days(n: int) -> list[str]:
    start = date(2024, 1, 1)
    return [(start + timedelta(days=i)).isoformat() for i in range(n)]


def test_feature_registry_is_frozen_52():
    expected = tuple(s.key for s in (*FACTOR_SPECS, *RESIDUAL_SPECS))
    assert len(expected) == 52
    assert FEATURE_KEYS == expected
    assert len(set(FEATURE_KEYS)) == 52
    assert not any(k.startswith(("phase", "age")) for k in FEATURE_KEYS)


def test_e_structural_neutral_keeps_non_family_rows(monkeypatch):
    """非家族成员不因 E 族缺失被 listwise 丢弃；5 项家族 E 记 0.5 中性。"""
    from types import SimpleNamespace

    import scripts.audit_node2_model_probe as probe

    dates = _days(5)
    codes = [f"S{i:02d}" for i in range(probe.MIN_UNIVERSE + 1)]
    payload = {
        code: {
            "name": "其他",
            "dates": dates,
            "close": [1.0] * len(dates),
            "up_count": [1.0] * len(dates),
            "down_count": [1.0] * len(dates),
        }
        for code in codes
    }
    base = {
        key: np.ones(len(dates), dtype=float)
        for key in probe.FACTOR_KEYS
    }
    residual = {
        key: np.ones(len(dates), dtype=float)
        for key in probe.RESIDUAL_KEYS
    }
    features = [
        SimpleNamespace(
            code=code,
            strength_score=50.0,
            indicators={},
            lifecycle=SimpleNamespace(data_status="ok"),
        )
        for code in codes
    ]
    monkeypatch.setattr(probe, "compute_board_factors", lambda _entry: base)
    monkeypatch.setattr(
        probe, "compute_board_residual", lambda _entry, base=None: residual
    )
    monkeypatch.setattr(
        probe,
        "_daily_value",
        lambda key, components, j, _ind: (
            float(components[key][j]) if key in components else None
        ),
    )
    monkeypatch.setattr(
        probe,
        "_family_raw",
        lambda *_args, **_kwargs: {"e_market_rs_20": {code: 0.0 for code in codes}},
    )
    monkeypatch.setattr(probe, "_has_burst", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(
        probe, "_features_at", lambda *_args, **_kwargs: (features, {}, [])
    )
    monkeypatch.setattr(
        probe.OhlcvCache, "forward_return", lambda *_args, **_kwargs: 0.01
    )

    dataset = probe.build_dataset(payload)

    # 21 板 × 5 日；若 E 缺失触发 listwise，行数会归零。
    assert dataset["X"].shape == (len(codes) * len(dates), len(probe.FEATURE_KEYS))
    expected_neutral = len(codes) * len(dates)
    for key in probe.FEATURE_KEYS:
        if key.startswith("e_") and key != "e_market_rs_20":
            assert dataset["feature_neutral"][key] == expected_neutral
            col = probe.FEATURE_INDEX[key]
            assert np.allclose(dataset["X"][:, col], 0.5)
    assert dataset["feature_neutral"]["e_market_rs_20"] == 0


def test_purged_folds_have_no_label_overlap():
    days = _days(100)
    idx = {d: i for i, d in enumerate(days)}
    folds = purged_folds(days, initial_train=60, n_folds=3, embargo=5)
    assert len(folds) == 3
    for fold in folds:
        train_end = max(idx[d] for d in fold.train_days)
        test_start = min(idx[d] for d in fold.test_days)
        # T+5 label exit 严格早于测试首日
        assert train_end + 5 < test_start
        assert set(fold.train_days).isdisjoint(fold.test_days)
        assert len(fold.train_days) >= 60


def test_temporal_split_embargoes_cv_oos_boundary():
    days = _days(200)
    idx = {d: i for i, d in enumerate(days)}
    split = temporal_split(days, oos_start=days[150])
    assert len(split["boundary_embargo"]) == 5
    assert max(idx[d] for d in split["cv_days"]) + 5 < min(
        idx[d] for d in split["oos_days"]
    )
    assert set(split["cv_days"]).isdisjoint(split["oos_days"])


def test_balanced_weights_equal_class_mass():
    y = np.array([0, 0, 0, 1])
    w = balanced_weights(y)
    assert w[y == 1].sum() == w[y == 0].sum()
    assert np.allclose(w, [4 / 6, 4 / 6, 4 / 6, 4 / 2])


def test_hgb_selection_reads_cv_only():
    candidates = [
        {"cv_recall": 0.10, "cv_auc": 0.60, "params": {"max_depth": 3,
         "max_leaf_nodes": 15, "learning_rate": 0.05, "max_iter": 200}},
        {"cv_recall": 0.20, "cv_auc": 0.51, "params": {"max_depth": 5,
         "max_leaf_nodes": 31, "learning_rate": 0.10, "max_iter": 400}},
    ]
    # 故意放入 OOS 反向字段；选择必须只看 CV
    candidates[0]["oos_recall"] = 1.0
    candidates[1]["oos_recall"] = 0.0
    selected = _select_hgb(candidates)
    assert selected is candidates[1]


def test_top_recall_capacity_and_topk():
    codes = [f"S{i:02d}" for i in range(40)]
    y = np.zeros(40, dtype=int)
    y[:2] = 1
    scores = np.linspace(1.0, 0.0, 40)
    assert _top_recall(scores, codes, y, k=30) == 1.0
    # population >30 时不算容量日
    y2 = np.ones(40, dtype=int)
    assert _top_recall(scores, codes, y2, k=30) is None


def test_metrics_use_global_row_slices():
    from scripts.audit_node2_model_probe import _metrics_for_predictions

    dates = ["2026-01-01", "2026-01-02"]
    codes = ["A", "B", "C", "D", "A", "B", "C", "D"]
    y = np.array([1, 0, 0, 0, 1, 0, 0, 0], dtype=int)
    ret = np.zeros(8, dtype=float)
    day_slices = {"2026-01-01": (0, 4), "2026-01-02": (4, 8)}
    pred = np.array([0.9, 0.1, 0.2, 0.3, 0.8, 0.1, 0.2, 0.3], dtype=float)
    m = _metrics_for_predictions(
        pred, dates, day_slices, codes, y, ret, {d: 0.0 for d in dates}
    )
    assert m["recall_by_day"] == {"2026-01-01": 1.0, "2026-01-02": 1.0}
    assert m["n_rows"] == 8


def test_in_sample_cv_oos_prediction_masks_are_separate():
    from scripts.audit_node2_model_probe import Fold, _oof_predictions, _predict_all

    # 3 天 × 2 行；用全局行切片验证预测只落在评估日
    days = ["2026-01-01", "2026-01-02", "2026-01-03"]
    dataset = {
        "X": np.arange(12, dtype=float).reshape(6, 2),
        "y": np.array([0, 1, 0, 1, 0, 1], dtype=int),
        "day_slices": {days[0]: (0, 2), days[1]: (2, 4), days[2]: (4, 6)},
    }
    fit = lambda X, y: (lambda x: np.full(len(x), 0.5))
    fold = Fold(train_days=(days[0],), test_days=(days[1],), test_start=1, test_end=2)
    oof = _oof_predictions(dataset, days[:2], [fold], fit)
    assert np.all(np.isnan(oof[:2]))
    assert np.all(np.isfinite(oof[2:4]))
    assert np.all(np.isnan(oof[4:]))

    all_pred = _predict_all(dataset, [days[0]], [days[2]], fit)
    assert np.all(np.isnan(all_pred[:4]))
    assert np.all(np.isfinite(all_pred[4:]))
