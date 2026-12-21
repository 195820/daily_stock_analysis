# -*- coding: utf-8 -*-
"""归档端持仓主驱动板三栏展示回归。

覆盖：
- ``archive_phase2`` 的 ``trading_recommendations.md`` 持仓分析按 symbol 输出
  ``主驱动板 / L2 / L3`` 三栏；
- ``_append_phase2_reasoning`` 在 Node 7 段渲染 ``### 持仓主驱动板三栏`` 且同日重跑幂等；
- 影子段 ``holdings_llm_review_shadow`` 每条 item 附加三栏信息，缺失字段显示占位。

全部离线：归档根目录指向 ``tmp_path``。
"""

from __future__ import annotations

import json
from datetime import date

from src.got import archive as archive_module
from src.got.archive import (
    _append_phase2_reasoning,
    _render_shadow_holdings_llm_review,
)
from src.got.schemas import (
    PortfolioDecision,
    PortfolioRiskAssessment,
    UnifiedScoringResult,
)

RUN_DATE = date(2026, 12, 21)
BOARD_COLUMNS = [
    {
        "symbol": "002009",
        "name": "天奇股份",
        "alert_level": "alert",
        "action": "HOLD",
        "reason_code": "watch_alert",
        "primary_board_code": "880703",
        "primary_board_name": "人形机器人",
        "primary_board_status": "located",
        "l2_text": "L2主驱动板告警（880703: fading）",
        "l3_text": "L3辅板提示：单一辅板走弱（880447），仅提示不升级",
    }
]


def _portfolio_decision(columns=None) -> PortfolioDecision:
    return PortfolioDecision(
        status="normal",
        risk_assessment=PortfolioRiskAssessment(
            position_limit=0.5,
            current_position_ratio=0.2,
            constraint_reasoning="测试约束",
        ),
        unified_scoring=[
            UnifiedScoringResult(
                symbol="002009",
                name="天奇股份",
                is_holding=True,
                composite_score=82.5,
                dimension_scores={"capital": 70.0, "sector": 80.0},
                action_recommendation="hold",
                confidence=0.8,
                reasoning="主驱动板位于人形机器人",
            )
        ],
        allocation=[],
        summary="维持现有仓位",
        reasoning="Node 7 测试推理",
        warnings=[],
        holdings_board_columns=BOARD_COLUMNS if columns is None else columns,
    )


def test_append_phase2_reasoning_renders_board_columns_idempotently(tmp_path) -> None:
    day_dir = tmp_path / "20261221"
    day_dir.mkdir(parents=True, exist_ok=True)
    reasoning_path = day_dir / "reasoning.md"
    reasoning_path.write_text(
        "# GOT 运行推理汇总\n\n## Node 6 聚合研判\n\n正文\n", encoding="utf-8"
    )
    decision = _portfolio_decision()

    _append_phase2_reasoning(reasoning_path, decision)
    _append_phase2_reasoning(reasoning_path, decision)
    text = reasoning_path.read_text(encoding="utf-8")

    assert text.count("### 持仓主驱动板三栏") == 1
    expected = (
        "主驱动板: 人形机器人(880703/located) ｜ "
        "L2: L2主驱动板告警（880703: fading） ｜ "
        "L3: L3辅板提示：单一辅板走弱（880447），仅提示不升级"
    )
    assert text.count(expected) == 1
    assert text.index("### 持仓主驱动板三栏") < text.index("## 🧪 影子模式观测")


def test_archive_phase2_trading_md_prints_board_columns_by_symbol(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(archive_module, "_default_base_dir", lambda: tmp_path)
    decision = _portfolio_decision()

    archive_module.archive_phase2(decision, RUN_DATE)

    day_dir = tmp_path / "20261221"
    trading_md = (day_dir / "trading_recommendations.md").read_text(encoding="utf-8")
    assert "### 1. 天奇股份 (002009)" in trading_md
    assert "- **主驱动板:** 人形机器人(880703/located)" in trading_md
    assert "- **L2:** L2主驱动板告警（880703: fading）" in trading_md
    assert "- **L3:** L3辅板提示：单一辅板走弱（880447），仅提示不升级" in trading_md

    payload = json.loads(
        (day_dir / "portfolio_decision.json").read_text(encoding="utf-8")
    )
    assert payload["holdings_board_columns"] == BOARD_COLUMNS
    reasoning_md = (day_dir / "reasoning.md").read_text(encoding="utf-8")
    assert "### 持仓主驱动板三栏" in reasoning_md
    assert "主驱动板: 人形机器人(880703/located)" in reasoning_md


def test_shadow_holdings_review_renders_three_columns_and_placeholders() -> None:
    shadow = {
        "mode": "shadow",
        "enabled": True,
        "reviewed": 2,
        "items": [
            {
                "symbol": "002009",
                "name": "天奇股份",
                "alert_level": "alert",
                "deterministic_action": "HOLD",
                "primary_board_code": "880703",
                "primary_board_name": "人形机器人",
                "primary_board_status": "warning",
                "l2_text": "L2主驱动板告警（880703: fading）",
                "l3_text": "",
                "shadow_action": "HOLD",
                "shadow_reason": "证据充分",
                "error": None,
            },
            {
                "symbol": "600001",
                "name": "600001",
                "alert_level": "alert",
                "deterministic_action": "HOLD",
                "shadow_action": None,
                "shadow_reason": "",
                "error": "timeout",
            },
        ],
    }

    text = "\n".join(_render_shadow_holdings_llm_review(shadow))

    assert (
        "主驱动板: 人形机器人(880703/warning) ｜ "
        "L2: L2主驱动板告警（880703: fading） ｜ L3: —"
    ) in text
    assert "主驱动板: — ｜ L2: — ｜ L3: —" in text
