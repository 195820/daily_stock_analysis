# GOT 架构现状

> 更新：2026-12-15。本文只描述当前代码实际实现；旧版失效架构与历史过程稿不再披露（见 [`archive/README.md`](archive/README.md)）。
> 规则真源：[`../AGENTS.md`](../AGENTS.md)；配置说明：[`.env.example`](../../.env.example)。

## 1. 总览

GOT 是市场级多节点决策系统：Phase 1 并行/串行产出市场、板块、资金、消息、情绪五个上下文，Node 6 聚合为 `UnifiedContext`；Phase 2 由 Node 7 输出 `PortfolioDecision` 与交易计划。

```
                     ┌──────────────────────────────┐
                     │ 数据源：行情 / 板块 / 资金流   │
                     │ 7 源新闻 / 公告 / 商品 / 情绪  │
                     └──────────────┬───────────────┘
                                    │
              ┌─────────────────────┼─────────────────────┐
              │ tech_path（串行）    │ data_path（并行）     │
              │ Node 1 大盘          │ Node 4 消息面         │
              │   ↓                  │ Node 5 情绪面         │
              │ Node 2 板块          │                       │
              │   ↓                  │                       │
              │ Node 3 资金面        │                       │
              └──────────┬───────────┴───────────┬───────────┘
                         ▼                       ▼
                ┌─────────────────────────────────────────┐
                │ Node 6 聚合：v5_defensive 唯一核心        │
                │ 防御/唤醒 + 语义核验 + 持仓旁路           │
                └───────────────────┬─────────────────────┘
                                    ▼
                       archive_daily_run()（Phase 1 归档）
                                    ▼
                ┌─────────────────────────────────────────┐
                │ Node 7 v2.0 风控执行壳                   │
                │ adapter → risk → holdings_review        │
                │          → selector → allocator         │
                └───────────────────┬─────────────────────┘
                                    ▼
                decision_plan（trade_plans 装配/对账）
                archive_phase2 + P6 兑现追踪 + 通知
```

主入口 `main.py --got` 由 `src/got/orchestrator.py::GOTOrchestrator.run()` 调度；非交易日检查失败会抛 `NonTradingDayError`。

## 2. Phase 1 节点

### Node 1 大盘（`src/got/nodes/market_analysis.py`）
输出 `MarketContext`：趋势/波动率/攻击力、全局 regime、仓位上限与置信度。数据来自指数 K 线、宽度与 T-0 行情。

### Node 2 板块（`src/got/nodes/sector_analysis.py` → `src/got/node2/`）
- 板块宇宙：314 个有效 `board_code`（108 叶级行业 + 206 概念；排除 21 父级与 4 风格 meta）。
- 供数入口：`node2/defensive_supply.py` 读取每日 PIT 成分与 13:30 快照，生成 `data/defensive_supply/YYYY-MM-DD.json`。
- 分层：`node2/sector_tiers.py` 实现 `Ind-1+Con-A2`，缺省 `GOT_NODE2_TIER_SCHEME=ind1_cona2`；输出 `active_core` / `dormant` / `veto_shell` / `unclassified`。
- 输出 `SectorContext`：`features`、`candidate_universe`、`diagnostics`、`sector_tiers`、`defensive_supply`（数据缺失时 fail-open 并标注）。
- `vol_surge_ret_15d`（D2 方案 B）：生产默认由 `node2/defensive_supply.py::compute_daily_vol_surge_proxy` 基于日线 + 13:30 快照计算（最近 15 个交易日、成交额最高 20% 日收益均值，`basis=daily_proxy_1330`），不依赖全市场 30m 库；`node2/intraday_30m_factors.py` 读取 `data/_intraday_30m/` + `src/got/v7/intraday_window.py` 仅作为 `--vol-surge-mode 30m` 显式/离线口径保留，缺失返回 `None` 不填 0。
- 板块位置：`node2/defensive_supply.py::compute_board_position_ma60` 从日线面板现算板块 MA60 偏离（成分股中位数）与截面分位（`ma60_bias_pct`，至少 20 个有效收盘），供 `build_sector_supply_table` 卡片使用；调用方未传 `board_position` 时自动计算。

### Node 3 资金面（`src/got/nodes/capital_analysis.py` → `src/got/node3/`）
- 缺省 `GOT_NODE3_GAME_ENGINE=1`；关闭 (`=0`) 时回退旧单维链路。
- 模块：`flow_base.py`（314 板块成交占比/迁徙/分位/宽度/龙头连续性）、`position_game.py`（机构/游资/杠杆/大宗按板块聚合）、`netflow.py`（同花顺净流映射与背离）、`state_machine.py`（`probing/confirming/climax/fading/silent` 五态 + `semantic_card` + 持仓 alerts）、`margin_cache.py`（SSE 两融 T-1 本地缓存）。
- 所有旁路异常 fail-open，不阻断主链。

### Node 4 消息面（`src/got/nodes/news_analysis.py` → `src/got/node4/`）
- 缺省 `GOT_NODE4_V2_ENABLED=true`；`=0` 保留旧链路回滚。
- 模块：`vocabulary.py`（314 词表白名单）、`lexicon.py`、`buckets.py`（四桶抽取 + 证据闭包 `evidence_ids`）、`ledger.py`（`node4_board_ledger` 30 天台账、发酵簇、查询）、`negative.py`（`holding_direct/sector_wide/leader_spillover/suppressed_to_ledger` 四档）、`announcements.py`（结构化公告）、`commodity.py`（商品期货映射，硬排除阈值 `GOT_NODE4_COMMODITY_HARD_EXCLUDE_PCT=8.0`）、`pull.py`（Pull 回拉，`GOT_NODE4_PULL_MAX_BOARDS=40`）、`pipeline.py`。
- 输出 `NewsContext`（事件、证据、日历、负面事件）并落 `node4_v2_trace.json`；日历事件写入 `catalyst_events`，原始新闻写入 `node4_raw_news`。

### Node 5 情绪面（`src/got/nodes/sentiment_analysis.py`）
输出 `SentimentContext`：情绪评分/阶段状态机、持续性、恐贪指数、分化与动量。

## 3. Node 6 聚合（`src/got/nodes/aggregator.py` → `src/got/node6/`）

- **唯一核心：`v5_defensive.py`**，配合 `semantic_verify.py`、`regime.py`、`policy.py`，以及 `evidence.py` / `identity.py` / `flow_lookup.py` / `output.py` / `score.py`。
- **硬删只有两类**：`tier == "veto_shell"` 与 Node 4 实质利空（`sector_wide` / `leader_spillover` 且置信度达门槛）。高位/过热/拥挤只做软 caution，不硬杀。
- **双轴小池**：第一梯队 = `confirming` ∪ 高置信正向 Push/发酵簇唤醒 ∪ 持仓；第二梯队 = `active_core` 的 `probing` 按 `up_breadth`/`amt_share_delta_3d` 确定性截断；`climax` 与软降级仅 caution；`fading`/`silent`（未唤醒）出池。
- **持仓旁路**：`HoldingBrief.board_codes` 穿透 dormant / veto_shell，输出 `watch_alerts`；Node 3 缺失与供数缺失显式区分。
- **Fail-Closed**：只有 `resonance_confirm` 可进入 `actionable`；LLM 缺失/异常/解析失败时 `actionable=0` 并落失败状态。
- 输出 `UnifiedContext`：`node6_v5_meta`、`watch_alerts`、`confirmed_sectors`、`holdings_intel`、`narrative_context` 等；写 `data/got_daily/YYYYMMDD/node6_v5_defensive.json`。
- 主题观察账本：`GOT_THEME_LEDGER` 缺省 `off`；`shadow`/`enabled` 时写 `theme_ledger.json` 并挂 `theme_watch_shadow`（trace，不参与决策）。

## 4. Phase 2：Node 7 统一决策（`src/got/nodes/portfolio_decision.py` → `src/got/node7/`）

Node 7 v2.0 是薄壳编排层，不读取 Node 1–5 原始字段：

1. `adapter.Phase2InputAdapter`：只读提取 `market_regime` / `final_position_limit`、`node6_v5_meta.watch_alerts`、`confirmed_sectors` 的 actionable `sector_code`、PIT tier members、`defensive_supply["stocks"]`。
2. `risk.build_risk_plan`：回撤分级缩放、负权益防护、买入冻结、单股 15% / 单板块 30% 硬上限；空账户无持仓且权益/现金 ≤0 时用 10 万元演示预算并标 `default_cash`。
3. `holdings_review.review_holdings`：100% 确定性动作表（硬止损 EXIT > reduce 减半/不足 1 手清仓 > alert HOLD+冻结加仓 > hold）；thesis 四态状态机；局部 LLM 复核影子（只留痕）。
4. `selector.select_candidates`：PIT 板块成分内纯本地粗选容量中军（先剔除 `defensive_supply` 排雷票）。
5. `allocator.allocate`：等权整手配仓与下游兼容投影。

输出 `PortfolioDecision` 落 `portfolio_decision.json` / `trading_recommendations.md`；`decision_plan.py` 完成昨日 reconcile 与当日 `trade_plans` assemble；`P6` 由 `catalyst_realization.py` 做兑现追踪。

## 5. 数据供给、归档与派生

| 路径 | 写入方 | 内容 |
|---|---|---|
| `data/pit/tdx/YYYY-MM-DD/` | `scripts/archive_pit_tdx_snapshot.py --refresh` | TDX PIT 成分与 `_manifest.json` |
| `data/intraday_1330/YYYY-MM-DD.parquet` | `scripts/collect_intraday_1330_snapshot.py --build-supply` | 13:30 全市场快照 |
| `data/defensive_supply/YYYY-MM-DD.json` | 同上 | Node 2 供数快照（卫生分层、排雷、宏观只读） |
| `data/_intraday_30m/` | `scripts/update_intraday_30m_store.py` | 月度 30m qfq Parquet + 13:30 快照（仅 `--vol-surge-mode 30m` 显式/离线口径；生产缺省走日线 + 13:30 快照代理） |
| `data/got_daily/YYYYMMDD/` | `archive.py` | 各节点 JSON、`unified.json`、`portfolio_decision.json`、`node6_v5_defensive.json`、`reasoning.md`、`trading_recommendations.md` 等 |
| `data/aggregator_contexts/` | `persistence.py` | EMA 基线、前日 `UnifiedContext`、时序监控 |
| `data/stock_analysis.db` | 各节点/服务 | `trade_plans`、`holding_thesis_snapshots`、`node4_board_ledger`、`catalyst_events`、`node4_events`、`node4_raw_news`、`catalyst_realizations` 等 |

部署链路：`deploy/systemd/dsa-intraday-1330.service` 在交易日 13:30 执行 collector → `main.py --got`；`dsa-pit-tdx` 在 13:15 归档 PIT 成分。

## 6. 关键配置（详见 `.env.example`）

| 键 | 缺省 | 说明 |
|---|---|---|
| `GOT_NODE2_TIER_SCHEME` | `ind1_cona2` | Node 2 分层口径；`v2` / `off` 可回退 |
| `GOT_NODE3_GAME_ENGINE` | `1` | Node 3 v2.0 资金博弈引擎；`0` 回退旧链路 |
| `GOT_NODE4_V2_ENABLED` | `true` | Node 4 v2.0 事实催化引擎；`0` 回退 |
| `GOT_NODE4_PULL_MAX_BOARDS` | `40` | Node 4 Pull 板块上限 |
| `GOT_NODE4_COMMODITY_HARD_EXCLUDE_PCT` | `8.0` | 商品期货硬排除幅度 |
| `GOT_DEFENSIVE_SUPPLY_DATE` | 当日 | 回放/历史供数指定日期 |
| `GOT_THEME_LEDGER` | `off` | 主题观察账本 trace（`off/shadow/enabled`） |
| `GOT_HOLDINGS_LLM_REVIEW_SHADOW` | `1` | Node 7 持仓 LLM 复核影子（到期 2027-01-31） |

## 7. 影子与观测

- 登记唯一真源：`src/got/shadow_registry.py`；机器检查：`scripts/check_shadow_registry.py --fail-on-expired`。
- 当前生效 gate 影子：`GOT_HOLDINGS_LLM_REVIEW_SHADOW`（15–20 新鲜日对比触发后回撤规避与误杀率，缺省 1）。
- 当前 trace：`GOT_THEME_LEDGER`（`theme_ledger.json` / `theme_watch_shadow`）、`GOT_ATTENTION_SHADOW`、`GOT_ANTIBIAS_SHADOW`、`GOT_AUDIT_ENABLED`；其余条目为 off / converted。
- `reasoning.md` 末尾「🧪 影子模式观测」只渲染主题观察提醒、持仓数据供给与 Node 7 持仓 LLM 复核影子。
