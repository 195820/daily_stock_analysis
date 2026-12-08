# -*- coding: utf-8 -*-
"""Node 6 消费 Node 3 v2.0 板级资金状态（纯观测，零决策改动）。

覆盖：
1. `_build_capital_game_view`：phase_counts / top_confirming / top_fading / 告警排序 / 迁移摘要透传
2. 无 `board_capital_state` → None（旧归档与降级路径不产生该键）
3. `_build_holdings_intel` 挂载 capital_phase / capital_semantic_card / capital_alert，
   且旧字段（sector_code / tech_score / classification / selection_source）不变
4. `capital=None` 时持仓情报行为保持原样（新增字段为 None）
"""

from src.got.nodes.aggregator import AggregatorNode
from src.got.schemas import (
    BoardCapitalState,
    CapitalContext,
    HoldingsContext,
    HoldingBrief,
    SectorContext,
    SectorDetail,
)


def _state(
    code: str,
    name: str,
    phase: str,
    *,
    delta3=None,
    pv=None,
    flow_ratio=None,
    divergence_tag=None,
    game_tag=None,
    card: str = "",
) -> BoardCapitalState:
    return BoardCapitalState(
        board_code=code,
        board_name=name,
        capital_phase=phase,
        layer1_flow={"amt_share_delta_3d": delta3, "pv_confirm_score": pv},
        layer2_game={"position_game_tag": game_tag},
        layer3_netflow={"flow_ratio": flow_ratio, "divergence_tag": divergence_tag},
        semantic_card=card,
    )


def _capital(
    states=None,
    alerts=None,
    migration=None,
    metrics=None,
) -> CapitalContext:
    return CapitalContext(
        status="normal",
        institutional_attitude="neutral",
        institutional_score=0.0,
        single_dimension=True,
        board_capital_state=states or {},
        migration_summary=migration,
        holdings_capital_alerts=alerts or [],
        data_quality_metrics=metrics or {},
    )


def _alerts() -> list[dict]:
    return [
        {
            "symbol": "600000",
            "name": "浦发银行",
            "board_code": "881101",
            "board_name": "半导体",
            "trigger": "margin_chasing_risk",
            "severity": "warn",
            "detail": "两融余额增长快于机构买入",
        },
        {
            "symbol": "300750",
            "name": "宁德时代",
            "board_code": "881103",
            "board_name": "白酒",
            "trigger": "distribution_watch",
            "severity": "info",
            "detail": "量能萎缩",
        },
    ]


def _three_state_capital() -> CapitalContext:
    return _capital(
        states={
            "881101": _state(
                "881101", "半导体", "confirming",
                delta3=0.05, pv=0.40, flow_ratio=1.5, game_tag="inst_led",
                card="机构连买，量价确认",
            ),
            "881102": _state(
                "881102", "银行", "confirming",
                delta3=0.02, pv=0.20, flow_ratio=1.1, game_tag="neutral",
            ),
            "881103": _state(
                "881103", "白酒", "fading",
                delta3=-0.04, flow_ratio=0.6, divergence_tag="distributing",
            ),
        },
        alerts=_alerts(),
        migration={"inflow": ["881101"], "outflow": ["881103"]},
        metrics={"board_coverage": 0.98},
    )


class TestCapitalGameView:
    def test_phase_counts_and_top_lists(self):
        view = AggregatorNode._build_capital_game_view(_three_state_capital())
        assert view is not None
        assert view["phase_counts"] == {"confirming": 2, "fading": 1}
        assert [r["board_code"] for r in view["top_confirming"]] == ["881101", "881102"]
        assert view["top_confirming"][0]["pv_confirm_score"] == 0.40
        assert view["top_confirming"][0]["capital_phase"] == "confirming"
        assert [r["board_code"] for r in view["top_fading"]] == ["881103"]
        assert view["top_fading"][0]["divergence_tag"] == "distributing"

    def test_alerts_sorted_and_migration_passthrough(self):
        view = AggregatorNode._build_capital_game_view(_three_state_capital())
        assert [a["symbol"] for a in view["holdings_alerts"]] == ["300750", "600000"]
        assert view["migration_summary"] == {"inflow": ["881101"], "outflow": ["881103"]}
        assert view["data_quality_metrics"] == {"board_coverage": 0.98}

    def test_empty_states_returns_none(self):
        assert AggregatorNode._build_capital_game_view(_capital()) is None
        assert AggregatorNode._build_capital_game_view(None) is None


def _sector() -> SectorContext:
    return SectorContext(
        features=[
            SectorDetail(code="881101", name="半导体", strength_score=77.0),
        ],
    )


def _holdings() -> HoldingsContext:
    return HoldingsContext(
        status="normal",
        symbols=["600000"],
        positions=[
            HoldingBrief(
                symbol="600000",
                name="浦发银行",
                quantity=100,
                avg_cost=10.0,
                last_price=11.0,
                market_value=1100.0,
                sector_name="半导体",
            ),
        ],
        sector_wishes=["半导体"],
    )


class TestHoldingsIntelCapitalFields:
    def test_attaches_phase_card_alert(self):
        node = AggregatorNode()
        intel = node._build_holdings_intel(
            _sector(), [], _holdings(), capital=_three_state_capital(),
        )
        assert len(intel) == 1
        row = intel[0]
        assert row.capital_phase == "confirming"
        assert row.capital_semantic_card == "机构连买，量价确认"
        assert row.capital_alert == "600000:margin_chasing_risk"
        # 旧字段保持
        assert row.sector_code == "881101"
        assert row.sector_role == "holding"
        assert row.tech_score == 77.0
        assert row.classification == "watch"
        assert row.selection_source == "holdings"

    def test_alert_joined_when_match_by_board_name_only(self):
        capital = _capital(
            states={
                "881101": _state(
                    "881101", "半导体", "probing",
                    delta3=0.03, pv=0.10, card="试探性放量",
                ),
            },
            alerts=[{
                "symbol": "600000",
                "name": "浦发银行",
                "board_code": "",
                "board_name": "半导体",
                "trigger": "margin_growth_watch",
                "severity": "info",
                "detail": "",
            }],
        )
        node = AggregatorNode()
        intel = node._build_holdings_intel(_sector(), [], _holdings(), capital=capital)
        assert intel[0].capital_phase == "probing"
        assert intel[0].capital_alert == "600000:margin_growth_watch"

    def test_capital_none_keeps_legacy_shape(self):
        node = AggregatorNode()
        intel = node._build_holdings_intel(_sector(), [], _holdings())
        assert len(intel) == 1
        row = intel[0]
        assert row.capital_phase is None
        assert row.capital_semantic_card is None
        assert row.capital_alert is None
        assert row.sector_code == "881101"
        assert row.classification == "watch"
        assert row.selection_source == "holdings"
