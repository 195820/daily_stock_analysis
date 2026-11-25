# -*- coding: utf-8 -*-
"""Node 6 融合评分模型（F0 固定权重 rank 复合）。

F0 是**零训练**模型：每日在孔径内对每个特征做横截面百分位排名（中心化），
组内等权、组间按模型卡权重聚合；缺失 = 0（中性），覆盖率不足按比例收缩。
输出只用于排序，不直接当期望收益；仓位/风控仍走现有层。

模型卡是唯一配置真源，含特征清单、组权重、方向、覆盖率参数与 sha256。
生产推理只做 rank + 点积，不调用 LLM。
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from src.got.node6.fusion_features import (
    ALL_FEATURES,
    FEATURE_DIRECTIONS,
    FEATURE_GROUPS,
    FEATURE_VERSION,
)

MODEL_VERSION = "fusion_v0"
DEFAULT_COVERAGE_FLOOR = 0.60
DEFAULT_MIN_COVERAGE = 0.40
DEFAULT_GROUP_WEIGHT = 0.20


def _as_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _centered_ranks(values: Mapping[str, float]) -> dict[str, float]:
    """横截面百分位排名，中心化到 [-0.5, 0.5]；并列取平均名次。"""
    if not values:
        return {}
    ordered = sorted(values.items(), key=lambda kv: (kv[1], kv[0]))
    n = len(ordered)
    if n == 1:
        return {ordered[0][0]: 0.0}
    result: dict[str, float] = {}
    index = 0
    while index < n:
        end = index
        while end + 1 < n and ordered[end + 1][1] == ordered[index][1]:
            end += 1
        rank = ((index + end) / 2.0 + 0.5) / n - 0.5
        for slot in range(index, end + 1):
            result[ordered[slot][0]] = rank
        index = end + 1
    return result


def _shrink(coverage: float, floor: float) -> float:
    if floor <= 0:
        return 1.0 if coverage > 0 else 0.0
    return max(0.0, min(1.0, coverage / floor))


def _card_digest(payload: Mapping[str, Any]) -> str:
    body = {key: value for key, value in payload.items() if key != "sha256"}
    raw = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class FusionScore:
    """单个板块的融合分。`score` 为组加权后的中心化值，rank=1 最优。"""

    code: str
    score: float
    raw_score: float
    rank: Optional[int]
    coverage: float
    group_scores: dict[str, float] = field(default_factory=dict)
    group_coverage: dict[str, float] = field(default_factory=dict)
    contributions: dict[str, float] = field(default_factory=dict)
    feature_ranks: dict[str, float] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    selectable: bool = True


@dataclass(frozen=True)
class FusionModel:
    """F0/F1/F2 共用接口；当前只实现 F0 固定权重。"""

    model_version: str
    feature_version: str
    groups: dict[str, tuple[str, ...]]
    weights: dict[str, float]
    directions: dict[str, float] = field(default_factory=dict)
    coverage_floor: float = DEFAULT_COVERAGE_FLOOR
    min_coverage: float = DEFAULT_MIN_COVERAGE
    transform: str = "cross_section_rank"
    training: Any = None
    sha256: str = ""

    def __post_init__(self) -> None:
        if not self.groups:
            raise ValueError("融合模型至少需要一组特征")
        if set(self.groups) != set(self.weights):
            raise ValueError("groups 与 weights 的组名不一致")
        if any(not features for features in self.groups.values()):
            raise ValueError("融合模型存在空特征组")
        total = sum(float(value) for value in self.weights.values())
        if total <= 0 or abs(total - 1.0) > 1e-6:
            raise ValueError(f"组权重必须归一化到 1.0，当前={total:.6f}")
        if not (0.0 < self.coverage_floor <= 1.0):
            raise ValueError("coverage_floor 必须在 (0,1]")
        if not (0.0 <= self.min_coverage <= 1.0):
            raise ValueError("min_coverage 必须在 [0,1]")
        for group, features in self.groups.items():
            for feature in features:
                if feature not in ALL_FEATURES:
                    raise ValueError(f"未知融合特征: {group}.{feature}")

    @property
    def features(self) -> tuple[str, ...]:
        return tuple(feature for group in self.groups.values() for feature in group)

    def feature_group(self, feature: str) -> str:
        for group, features in self.groups.items():
            if feature in features:
                return group
        raise KeyError(feature)

    def subset(self, groups: Iterable[str]) -> "FusionModel":
        """消融用：只保留指定组，权重重归一化。"""
        selected = [group for group in groups if group in self.groups]
        if not selected:
            raise ValueError("消融至少保留一个特征组")
        total = sum(self.weights[group] for group in selected)
        return replace(
            self,
            groups={group: self.groups[group] for group in selected},
            weights={group: self.weights[group] / total for group in selected},
            sha256="",
        )

    def score_rows(self, rows: Mapping[str, Mapping[str, Any]]) -> dict[str, FusionScore]:
        """对单日孔径行打分；`rows` 的 key 为 canonical board code。"""
        if not rows:
            return {}
        feature_ranks: dict[str, dict[str, float]] = {}
        for feature in self.features:
            values: dict[str, float] = {}
            for code, row in rows.items():
                value = _as_float(row.get(feature))
                if value is not None:
                    values[code] = value
            feature_ranks[feature] = _centered_ranks(values)

        preliminary: dict[str, FusionScore] = {}
        for code in rows:
            group_scores: dict[str, float] = {}
            group_coverage: dict[str, float] = {}
            contributions: dict[str, float] = {}
            missing: list[str] = []
            row_feature_ranks: dict[str, float] = {}
            for group, features in self.groups.items():
                present = 0
                values: list[float] = []
                for feature in features:
                    rank_map = feature_ranks.get(feature) or {}
                    if code in rank_map:
                        present += 1
                        direction = self.directions.get(
                            feature, FEATURE_DIRECTIONS.get(feature, 1.0)
                        )
                        value = rank_map[code] * direction
                        values.append(value)
                        row_feature_ranks[feature] = value
                    else:
                        # 缺失 = 中性 0；固定分母，不重归一化。
                        values.append(0.0)
                        missing.append(feature)
                coverage = present / len(features)
                group_score = sum(values) / len(features)
                group_scores[group] = group_score
                group_coverage[group] = coverage
                contributions[group] = (
                    self.weights[group] * group_score * _shrink(coverage, self.coverage_floor)
                )
            overall_coverage = sum(
                self.weights[group] * group_coverage[group] for group in self.groups
            )
            raw_score = sum(contributions.values())
            selectable = overall_coverage >= self.min_coverage
            preliminary[code] = FusionScore(
                code=code,
                score=raw_score if selectable else 0.0,
                raw_score=raw_score,
                rank=None,
                coverage=round(overall_coverage, 4),
                group_scores={key: round(value, 6) for key, value in group_scores.items()},
                group_coverage={key: round(value, 4) for key, value in group_coverage.items()},
                contributions={key: round(value, 6) for key, value in contributions.items()},
                feature_ranks=row_feature_ranks,
                missing=missing,
                selectable=selectable,
            )

        ordered = sorted(preliminary, key=lambda code: (-preliminary[code].score, code))
        return {
            code: replace(preliminary[code], rank=index)
            for index, code in enumerate(ordered, start=1)
        }

    def to_card(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model_version": self.model_version,
            "feature_version": self.feature_version,
            "groups": {
                group: {
                    "weight": round(self.weights[group], 6),
                    "features": list(features),
                }
                for group, features in self.groups.items()
            },
            "directions": {
                feature: self.directions.get(feature, FEATURE_DIRECTIONS.get(feature, 1.0))
                for feature in self.features
            },
            "transform": {
                "type": self.transform,
                "missing": 0.0,
                "center": True,
            },
            "coverage_floor": self.coverage_floor,
            "min_coverage": self.min_coverage,
            "training": self.training,
        }
        payload["sha256"] = _card_digest(payload)
        return payload

    def save(self, path: Path | str) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(self.to_card(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return target

    @classmethod
    def from_card(cls, payload: Mapping[str, Any]) -> "FusionModel":
        body = dict(payload)
        expected = str(body.pop("sha256", "") or "")
        if expected and expected != _card_digest(body):
            raise ValueError("融合模型卡 sha256 校验失败")
        groups: dict[str, tuple[str, ...]] = {}
        weights: dict[str, float] = {}
        raw_groups = body.get("groups") or {}
        if not isinstance(raw_groups, Mapping):
            raise ValueError("模型卡 groups 必须是对象")
        for group, spec in raw_groups.items():
            if isinstance(spec, Mapping):
                features = spec.get("features") or []
                weight = spec.get("weight")
            else:
                features = spec or []
                weight = body.get("weights", {}).get(group) if isinstance(body.get("weights"), Mapping) else None
            groups[str(group)] = tuple(str(feature) for feature in features)
            if weight is None:
                raise ValueError(f"模型卡缺少组权重: {group}")
            weights[str(group)] = float(weight)
        directions = dict(FEATURE_DIRECTIONS)
        raw_directions = body.get("directions") or {}
        if isinstance(raw_directions, Mapping):
            directions.update({str(key): float(value) for key, value in raw_directions.items()})
        model = cls(
            model_version=str(body.get("model_version") or MODEL_VERSION),
            feature_version=str(body.get("feature_version") or FEATURE_VERSION),
            groups=groups,
            weights=weights,
            directions=directions,
            coverage_floor=float(body.get("coverage_floor", DEFAULT_COVERAGE_FLOOR)),
            min_coverage=float(body.get("min_coverage", DEFAULT_MIN_COVERAGE)),
            transform=str((body.get("transform") or {}).get("type") or "cross_section_rank"),
            training=body.get("training"),
            sha256=expected,
        )
        if not expected:
            model = replace(model, sha256=_card_digest(body))
        return model

    @classmethod
    def load(cls, path: Path | str) -> "FusionModel":
        return cls.from_card(json.loads(Path(path).read_text(encoding="utf-8")))

    @classmethod
    def default(cls) -> "FusionModel":
        groups = {group: tuple(features) for group, features in FEATURE_GROUPS.items()}
        weights = {group: DEFAULT_GROUP_WEIGHT for group in groups}
        return cls(
            model_version=MODEL_VERSION,
            feature_version=FEATURE_VERSION,
            groups=groups,
            weights=weights,
            directions=dict(FEATURE_DIRECTIONS),
        )
