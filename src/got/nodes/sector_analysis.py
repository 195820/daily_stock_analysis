"""Node 2 板块分析（拆分后仅保留 re-export，实现见 `src/got/node2/`）。

模块拆分（2026-11-16）：`node2/engine.py` 编排 + `node2/{data,features,lifecycle,scoring,theme,
industry,persistence,output,diagnostics}.py` 按职责承载方法，`node2/constants.py` 承载模块级常量
与共享纯函数。本文件不再持有实现，避免双份代码漂移；旧调用点（orchestrator / scripts / tests）
的 import 路径保持可用。
"""

from __future__ import annotations

from src.got.node2.constants import (  # noqa: F401
    CONCEPT_UNIVERSE,
    MAINLINE_FAMILY_STATES,
    NON_MAINLINE_RESET_STATES,
    PHASE_FETCH_BUDGET,
    STRENGTH_WEIGHTS,
    WAVE_GAP_MIN_DAYS,
    WAVE_STRENGTH_DRAWDOWN,
    _ALL_KEYWORDS,
    _BOARD_FETCH_LIMIT,
    _CATEGORY_GROUP,
    _CONCURRENT_FETCHES,
    _FRAME_GROUP,
    _FRAME_GROUP_KEYWORDS,
    _KEYWORD_MIN_COVERAGE,
    _KLINE_LOOKBACK_DAYS,
    _LAUNCH_MISSING_MAX_RATIO,
    _LAUNCH_UNIVERSE_MIN,
    _LIFECYCLE_ACTION_MAP,
    _POLICY_SUPPORTED_CHAINS,
    _QUICK_TOP_N,
    _build_frame_group,
    _entry_distance,
    _keyword_matches,
    decide_wave_days,
    get_launch_topn,
    get_mainline_entry_max_dist,
)
from src.got.node2.engine import SectorAnalysisNode  # noqa: F401
