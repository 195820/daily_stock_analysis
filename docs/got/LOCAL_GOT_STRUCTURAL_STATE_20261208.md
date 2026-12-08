# 本地 GOT 结构状态交接文档（2026-12-08）

> 用途：把本地 GOT 的代码结构、数据流、当前生效开关、最近改动、已知缺口一次性交给另一个 LLM 分析。
>
> 事实基准：本地 `main` HEAD `4c6a6052f2`；工作区有未提交的用户文件（`.env.example`、`read/`、`node_2.md` 等），本文只把**已提交代码**当作事实源。
>
> 服务器边界：本文主要描述本地。ECS 仍保留旧/混合运行时，用户明确要求“服务器端不动”；不要把本地 Node2 定稿误认为已在服务器生效。

---

## 0. 先看结论

| 项目 | 当前本地状态 |
|---|---|
| GOT 架构 | 七节点 Phase 1/Phase 2 完整存在，Node 1–5 并行/串行 → Node 6 → Node 7 |
| Node2 | **本地已定稿 `Ind-1+Con-A2`**，默认 `GOT_NODE2_TIER_SCHEME=ind1_cona2`；只有加载到 supply 快照时才生效 |
| Node2 输出 | `candidate_universe` 只保留 `active_core`；`SectorDetail.supply_tier`、`SectorContext.sector_tiers` 新增 |
| Node6 | 仍以 **v2 为默认核心**；v3 已实现但未默认；`v5_defensive` 仍是影子旁路；**尚未按 `supply_tier` 重接/重设计** |
| A6 glue | 已转正；`GOT_A6_ENABLED` 代码默认 true，glue 不可用会直接报错，不再回退规则评分 |
| 本地最新完整归档 | `data/got_daily/20261118`（22 个文件）；`20261124` 只有 4 个文件，是残缺运行 |
| 本地监控 | `data/got_timeseries/monitoring.json` 的 `last_successful_run=2026-11-18` |
| 数据供数 | 本地有 `data/defensive_supply/2026-11-03.json`、`2026-11-09.json`；本地没有 13:30 fresh/PIT 快照 |
| Stage 3 | 采集脚本与远端 timer 已有；本地 fresh 前瞻样本 **0 / 15–20 日**，Stage 2 的 10 归档日验收仍缺 |
| 测试 | 本轮相关测试 **284 passed**；全量测试未跑 |
| 服务器 | 远端仍旧/混合基线；远端 GOT 曾连续失败，见 §11 |

---

## 1. 运行入口与环境

### 1.1 Python 环境

项目声明主环境为 conda `daily_stock_analysis`（Python 3.12），仓内另有 `.venv`（Python 3.14）用于回归。当前会话实际可用/常用的是：

```text
D:/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe
```

不要用系统 `python`（缺 pydantic 等依赖）。

### 1.2 主入口

`main.py` 中与 GOT 相关的模式：

| 参数 | 作用 |
|---|---|
| `--got` | GOT Phase 1 + Phase 2 全链路 |
| `--got-replay YYYYMMDD` | 回放/glue 变体入口，生产链路零影响 |
| `--got-intraday --intraday-time {0926,1125,1445}` | 盘中闸门 |
| `--got-audit [today|YYYYMMDD]` | 只读决策复盘，独立于主链 |
| `--screener` | GOT 驱动的选股流水线（消费 `data/got_daily/`） |

注意：远端 `main.py` 的 GOT 异常路径曾有 `NonTradingDayError` 未绑定问题，会把真实 ImportError 掩盖成 `UnboundLocalError`；本地修复 Node2 时没有改这个异常处理，分析时需区分“真实导入失败”和“异常处理器二次失败”。

---

## 2. 总体数据流

```text
Phase 1
  tech_path（串行）
    Node 1 大盘
      → MarketContext
    Node 2 板块
      → SectorContext
    Node 3 资金面
      → CapitalContext

  data_path（并行）
    Node 4 消息面 → NewsContext（含 CatalystCalendar）
    Node 5 情绪面 → SentimentContext

  Node 6 聚合
    → UnifiedContext（regime / cross_node_signals / confirmed_sectors /
      ambush_pool / ambush_reservoir / contradictions / glue 产物 / 影子产物）

Phase 2
  Node 7 PortfolioDecision
    → PortfolioDecision（risk_assessment / unified_scoring / allocation /
      ambush_exit_signals / reasoning / warnings）

  decision_plan.py
    → trade_plans 装配 + 昨日对账

归档
  data/got_daily/YYYYMMDD/
```

核心编排入口：

- `src/got/orchestrator.py::GOTOrchestrator.run()`
- 技术路：`_run_tech_path()`
- 数据路：`_run_data_path()`
- 聚合：`AggregatorNode.run()`
- Phase 2：`PortfolioDecisionNode.run()`
- 归档：`src/got/archive.py::archive_daily_run()` / `archive_phase2()`

---

## 3. 模块结构

### 3.1 节点层

| 文件 | 节点 | 职责 |
|---|---|---|
| `src/got/nodes/market_analysis.py` | Node 1 | 大盘：4 维技术评分、多时间框架、跨指数一致性、波动率仓位、regime |
| `src/got/nodes/sector_analysis.py` | Node 2 | re-export/入口；实现拆在 `src/got/node2/` |
| `src/got/nodes/capital_analysis.py` | Node 3 | 资金面：板块流、DDE、北向永久豁免、降级 |
| `src/got/nodes/news_analysis.py` | Node 4 | 消息面：7 源新闻、事件生命周期、催化剂日历 |
| `src/got/nodes/sentiment_analysis.py` | Node 5 | 情绪面：6 维置信度加权、反身性、恐贪、时序动量 |
| `src/got/nodes/aggregator.py` | Node 6 | 聚合/regime/mini-GOT/A6/埋伏/T3/分歧/影子 |
| `src/got/nodes/portfolio_decision.py` | Node 7 | Phase 2：风险→统一打分→组合优化→轮动→规则推理 |
| `src/got/nodes/intraday_confirm.py` | 盘中闸门 | `--got-intraday` 用 |

### 3.2 Node 2 子模块

| 文件 | 职责 |
|---|---|
| `src/got/node2/engine.py` | `SectorAnalysisNode.run()`：取数→特征→路由→输出 |
| `src/got/node2/data.py` | 板块/行业数据获取 |
| `src/got/node2/features.py` | 4 维原始指标、截面百分位、强度、吸筹、过热 |
| `src/got/node2/scoring.py` | 评分/权重 |
| `src/got/node2/output.py` | `candidate_universe` / `launch_watch` / v2 输出 |
| `src/got/node2/routing.py` | `risk/lane_hint/tier_hint` 推导 |
| `src/got/node2/lifecycle.py` | 连续相位机（dormant/launch/expansion/mature/decline） |
| `src/got/node2/persistence.py` | `node2_sector_trends` 跨日轨迹 |
| `src/got/node2/diagnostics.py` | launch/accumulation/near_miss/top_by_strength |
| `src/got/node2/theme.py` | 主线家族聚合 |
| `src/got/node2/industry.py` | 行业板块双视角 |
| `src/got/node2/constants.py` | 阈值/常量/入口距离 |
| `src/got/node2/defensive_supply.py` | 个股卫生、板块三分类、只读宏观、供数快照 IO |
| `src/got/node2/sector_tiers.py` | **2026-12-08 新增**：生产版 Ind-1+Con-A2 纯计算 |
| `src/got/node2/legacy_v1.py` | v1 归档只读投影 |

### 3.3 Node 6 子模块

| 文件 | 职责 |
|---|---|
| `src/got/node6/policy.py` | `v2/v3/v5_defensive` 版本解析、v3 policy、veto pack |
| `src/got/node6/engine.py` | v3 选择引擎：孔径→身份→选择 |
| `src/got/node6/select.py` | v3 选择结果 |
| `src/got/node6/recall.py` | v4 recall / relations-only / strict 语义 |
| `src/got/node6/aperture.py` | 孔径枚举/持仓穿透 |
| `src/got/node6/evidence.py` | BoardEvidence 装配 |
| `src/got/node6/risk.py` | veto / 风险字段 |
| `src/got/node6/score.py` | v3 评分 |
| `src/got/node6/fusion.py` | 特征融合 |
| `src/got/node6/fusion_features.py` | 资金/位置/流向特征 |
| `src/got/node6/fusion_labels.py` | 标签 |
| `src/got/node6/identity.py` | 板块身份匹配 |
| `src/got/node6/output.py` | v3 输出 |
| `src/got/node6/v5_defensive.py` | v5 defensive 旁路 |
| `src/got/node6/semantic_verify.py` | v5 小池语义核验 |

### 3.4 共享/支撑模块

| 文件 | 职责 |
|---|---|
| `src/got/schemas.py` | `MarketContext` / `SectorContext` / `CapitalContext` / `NewsContext` / `SentimentContext` / `UnifiedContext` / `PortfolioDecision` |
| `src/got/archive.py` | 每日归档、`reasoning.md`、影子产物、`PRE_ARCHIVE_ARTIFACTS` |
| `src/got/persistence.py` | EMA 基线、跨日 context、timeseries/monitoring |
| `src/got/catalyst_calendar.py` | 催化剂日历 D1–D4/T5/T2 |
| `src/got/catalyst_config.py` | 催化剂/影子/闸门开关 |
| `src/got/decision_plan.py` | `trade_plans` 装配/对账 |
| `src/got/holdings_context.py` | 全账户持仓上下文 |
| `src/got/shadow_registry.py` | 影子登记单一真源（32 条） |
| `src/got/semantic_memory.py` | 语义记忆/run_card |
| `src/got/disagreement.py` | 3b 分歧摘要 |
| `src/got/market_theme.py` | 市场结构主题 |
| `src/got/agent_runtime.py` | GOT 运行级 LLM runtime |
| `src/got/glue_pipeline.py` | C-P13 接地管线（replay + 开关，生产休眠） |

---

## 4. Node 2 当前结构（重点）

### 4.1 v2 原有流程

`SectorAnalysisNode.run(market_context, holdings)`：

1. 取同花顺板块热度；
2. 并发获取板块 K 线/成分数据；
3. 加载跨日 `node2_sector_trends`；
4. 构建连续相位机日历；
5. 预取成分股涨跌幅；
6. 计算 4 维原始指标 + 截面百分位；
7. 计算 strength/吸筹/过热/RRG；
8. 逐板块 `SectorDetail`；
9. 主线家族、embedding 兜底、拥挤检测；
10. `phase_lookup`；
11. `candidate_universe`；
12. 行业双视角、持仓兜底；
13. 诊断、持久化、reasoning。

v2 的契约：

- `features`：全量特征，不截断；
- `candidate_universe`：`bars>=20` 且 `lifecycle.data_status=="ok"` 的高召回池；
- `lane_hint` 只是描述标签，Node6 可无视；
- Node6 `_pre_rank_features` 默认池 = `candidate_universe ∩ features`。

### 4.2 2026-12-08 本地定稿：Ind-1+Con-A2

新增文件：`src/got/node2/sector_tiers.py`。

输入：

- `data/defensive_supply/YYYY-MM-DD.json` 的 `sectors` / `stocks`；
- `data/_replay/tdx_board_constituents.json`（保留 `join.key`）；
- `data/_replay/_v5_tdx_parts/tdxhy.cfg`（叶级行业代码）。

分级语义：

```text
叶级行业 Ind-1
  108 个 leaf industry
  veto_shell 保持硬删
  非空壳按 total_morning_amt_20d 切后 30%
  <= 分位阈值 → dormant
  其余 → active_core

概念 Con-A2
  206 个 concept
  Con-0 veto_shell 保持硬删
  Con-0 dormant 保持 dormant（零放回）
  非空壳按 eff_morning_amt_20d 切后 40%
  <= 分位阈值且不满足保护 → dormant
  保护 A：healthy_ratio_tradable >= .45
         且 median_morning_amt_20d >= 1e8
         且 eff_healthy_count >= 3.5
  保护 B：eff_healthy_count >= 5.0
         且 healthy_ratio_tradable >= .30
```

`eff_morning_amt_20d` 使用每股 `avg_amt_20d / k`，`k` = 该股票被多少概念板包含。

2026-11-09 实测：

```text
Ind-1: 59 active / 26 dormant / 23 veto_shell = 108 leaf
Con-A2: 144 active / 62 dormant / 0 veto_shell = 206 concept
Combined active = 203
Con-A2 new dormant vs Con-0 = 27
restored_dormant_count = 0
```

注意：**203 超出当前文件里的 120–200 硬门禁 3 个**；2026-12-08 用户裁决登记放行。

### 4.3 Node2 接线点

`src/got/node2/engine.py`：

- 在生成 `candidate_universe` 之前加载 supply；
- 调用 `_apply_sector_tier_scheme()`；
- 给每个 `SectorDetail` 写 `supply_tier`；
- `candidate_universe` 只保留 `active_core`；
- 若 active 与候选零交集，保留旧 v2 池并留警告，避免清空；
- `features` 仍然保留全量，不删除 dormant/veto 行（供 Node6 后续重接/持仓查看）。

新增 schema：

```text
SectorDetail.supply_tier
  active_core / dormant / veto_shell / unclassified / None

SectorContext.sector_tiers: dict[code, tier]
SectorContext.sector_tier_counts: dict[str,int]
SectorContext.supply_tier_scheme: str|None
```

环境开关：

| 变量 | 缺省 | 说明 |
|---|---|---|
| `GOT_NODE2_TIER_SCHEME` | `ind1_cona2` | `v2`/`off` 回退旧候选池 |
| `GOT_NODE2_BOARD_MEMBERS` | `data/_replay/tdx_board_constituents.json` | 成分表路径 |
| `GOT_NODE2_TDXHY` | `data/_replay/_v5_tdx_parts/tdxhy.cfg` | 叶级行业路径 |
| `GOT_DEFENSIVE_SUPPLY_DATE` | 今天 | supply 快照日期 |
| `GOT_NODE2_TIER_DATE` | 今天 | supply 日期备用键 |

关键限制：

- supply 快照缺失 → **no-op**，保持旧 v2；
- 13:20 的 Node2 通常早于 13:30 的 supply 生成；正常定时链路不会自动拿到当日 supply；
- 要做本地定稿运行，需要显式指定历史 supply 日期，或在 13:30 落盘后跑。

---

## 5. Node 6 当前结构

### 5.1 版本

`src/got/node6/policy.py`：

```text
GOT_NODE6_CORE=v2          默认；当前生产行为
GOT_NODE6_CORE=v3          V3_IMPLEMENTED=True；不默认
GOT_NODE6_CORE=v5_defensive  v5 防御/唤醒旁路
```

v5 的 shadow 语义：

```text
GOT_NODE6_CORE=v5_defensive
GOT_NODE6_SHADOW=1（缺省）
  → 只写 shadow_node6_v5_defensive.json，effective 仍 v2

GOT_NODE6_SHADOW=0
  → v5 生效
```

`GOT_NODE6_SEMANTIC_VERIFY_SHADOW=1` 只在 v5 + 显式开启时调用 LLM；缺省 0。

### 5.2 v2 选择路径

- `AggregatorNode._pre_rank_features()`：
  - 池 = `candidate_universe ∩ features`；
  - `PRE_RANK_K=30`；
  - 缺省主键 `ma60_bias`（`GOT_NODE2_MA60_RANKING=1`）；缺失回退 `strength_score + PRE_RANK_FACTORS` 等权融合。
- `_build_groups_from_features()`：
  - 只收 `lane_hint=="mainline"` 的特征；
  - 家族键 `frame_group or _build_frame_group(name)`；
  - 每家族最多 3 个成员；
  - tier S/A/B。
- A6 glue：
  - 已转正；
  - `GOT_A6_ENABLED=true` 时 glue status=ok 直接替换板块评分四件套；
  - 不可用直接 raise，不再回退规则评分。
- 埋伏/超额/regime/T3 等仍在 `aggregator.py`。

### 5.3 v2 与 Ind-1+Con-A2 的当前关系

**尚未真正重接。**

当前 Node2 只做了两件事：

1. `candidate_universe` 被 active_core 过滤；
2. 把 `supply_tier` 写进 `SectorDetail`。

Node6 v2 仍然：

- `_pre_rank_features` 会受 `candidate_universe` 影响；
- `_build_groups_from_features` 仍按原 `lane_hint=="mainline"` 从 **全量 features** 取组，不读 `supply_tier`；
- 埋伏通道仍按原 `lane_hint=="ambush"`；
- 持仓/行业视角未按新 tier 重接。

因此当前是“Node2 候选池替换 + 分级字段暴露”，不是“Node6 全链路替换”。

---

## 6. 持久化与归档

### 6.1 每日归档

`data/got_daily/YYYYMMDD/` 典型文件：

```text
market.json
sector.json
capital.json
news.json
sentiment.json
unified.json
portfolio_decision.json
reasoning.md
trading_recommendations.md
meta.json
agent_glue.json
run_card.json
shadow_*.json
```

本地最新：

| 日期 | 状态 |
|---|---|
| `20261118` | 完整，22 个文件；`unified.market_regime= bear`，`final_position_limit=0.373`，`node6_policy_version=v2` |
| `20261116` | 完整 |
| `20261124` | 残缺，仅 4 个文件 |

`monitoring.json`：

```text
last_successful_run = 2026-11-18
node1 status=healthy
node3 status=healthy; flow_5d_non_null_rate_20d=1.0; mainline_consistency_avg=0.0
node5 status=healthy
```

### 6.2 跨日/基线

- `data/aggregator_contexts/previous_context_YYYYMMDD.json`
- `data/aggregator_contexts/ema_baseline.json`
- `data/got_timeseries/monitoring.json`
- `data/defensive_supply/2026-11-03.json`、`2026-11-09.json`
- `data/_replay/v7_panel.parquet`（661 MB，2024-11-25 → 2026-11-09）
- `data/_replay/stage3_bootstrap.parquet`（75 日，2026-07-20 → 2026-11-09）
- `data/_replay/tdx_board_constituents.json`
- `data/_replay/_v5_tdx_parts/tdxhy.cfg`
- `data/_replay/node2_sector_debias_census_v2_a2*.json`

### 6.3 SQLite 关键表

- `node2_sector_trends`
- `node4_events`
- `node4_raw_news`
- `catalyst_events`
- `catalyst_refresh`
- `ambush_position_snapshots`
- `catalyst_realizations`
- `trade_plans`
- `holding_thesis_snapshots`

数据库：`data/stock_analysis.db`。

---

## 7. 影子与闸门状态

`src/got/shadow_registry.py` 当前 32 条：

```text
shadow=8
trace=8
off=6
enabled=4
frozen=3
converted=2
retire_pending=1
```

需要特别留意的到期项：

| 影子 | 到期 | 状态 |
|---|---|---|
| `GOT_DISAGREEMENT_SHADOW` | 2026-11-30 | 已过期，仍 shadow |
| `NARRATIVE_CRITIC_SHADOW` | 2026-11-30 | 已过期，仍 shadow |

v5 相关：

| 影子 | 缺省 | 到期 | 说明 |
|---|---|---|---|
| `GOT_NODE6_SHADOW` | 1 | 2027-01-20 | v5 只写影子；min 15 日 |
| `GOT_NODE6_SEMANTIC_VERIFY_SHADOW` | 0 | 2027-01-20 | 仅显式开启时 LLM 核验 |

A6 / 埋伏：

- `GOT_A6_ENABLED` 已转正；
- `GOT_AMBUSH_SPLIT_ACTIVE=1` 已转正；
- bear 闸埋伏道豁免已转正。

---

## 8. 关键开关速查

> 以下为代码/`.env.example` 的缺省语义，不代表生产 `.env` 实际值；不要读取 `.env` 中的 API key。

| 开关 | 缺省 | 作用 |
|---|---|---|
| `GOT_NODE2_TIER_SCHEME` | `ind1_cona2` | Node2 定稿分级；`v2/off` 回退 |
| `GOT_NODE2_MA60_RANKING` | `1` | Node6 短名单 `ma60_bias` 主键 |
| `GOT_NODE2_TIME_WEIGHT_RANKING` | `0` | Node6 排序是否乘生命周期 time_weight |
| `GOT_NODE6_CORE` | `v2` | `v2/v3/v5_defensive` |
| `GOT_NODE6_SHADOW` | `1` | v5 是否只写影子 |
| `GOT_NODE6_SEMANTIC_VERIFY_SHADOW` | `0` | v5 小池语义核验 |
| `GOT_A6_ENABLED` | `true` | A6 glue 直读；false 会 raise |
| `GOT_AMBUSH_SPLIT_ACTIVE` | `1` | 埋伏道 action lift |
| `GOT_SELL_SOURCE_SHADOW` | 影子 | Step 1.5 超限减仓观测 |
| `GOT_DISAGREEMENT_SHADOW` | `1` | 3b 分歧摘要；已过期 |
| `GOT_MARKET_THEME_SHADOW` | `1` | 4b 市场结构影子/已 enabled 记录 |
| `GOT_FAMILY_EMBED_FALLBACK` | off | 家族 embedding 兜底 |

---

## 9. 测试与验证

本轮 Node2 改动后跑过：

```bash
D:/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe -m pytest -q \
  tests/test_node2_*.py \
  tests/test_node6_v5_wiring.py \
  tests/test_node6_v5_defensive.py \
  tests/test_node6_feature_consumption.py \
  tests/test_node6_candidates.py
# 284 passed
```

新增：

```text
tests/test_node2_sector_tiers.py  7 passed
```

覆盖：

- 叶级行业/raw/concept/meta 分裂；
- Ind-1 30% 切分；
- Con-A2 零放回；
- Con-A2 高纯度/独立宽度保护；
- 合并报告只含 leaf+concept；
- 元数据 loader 保留 `join`；
- engine `_apply_sector_tier_scheme` 接线与 `v2` 回退。

未跑全量测试。已知历史 stale：

- `tests/test_node6_glue.py::TestGlueReplay0903` 曾按旧基线断言 24，现行 node2.v2 在 0903 归档上产出 31；本次未改该断言。运行套件时可能需要 `env -u AGENT_SEMANTIC_GLUE_IN_REPLAY` 屏蔽 `.env` 的 replay 开关。

---

## 10. 研究/纪律背景

`docs/got/RESEARCH_REDLINES_AND_ASSETS.md` 记录的已证伪方向仍然有效：

- 个股纯量价/行为 Top-K 多头；
- 窄孔径高召回漏斗 + 反向 vol_20d 召回器；
- 板块技术面窄孔径截断与配额凑数；
- 72 因子 1023 子集；
- 等。

当前工作重心不是重新搜 alpha，而是：

1. 防御/供数；
2. Node2 板块分级；
3. Stage3 fresh 数据；
4. Node6 重接。

`node_2_v2_unblocked.md` 记录：

- 行业 129 → 108 叶级折叠；
- 21 个 raw hierarchy 不参与选臂；
- 概念同义只诊断，不合并；
- `cross=452` 真跨界保留；
- 11-09 `Con-A2=144/62/0`，`Ind-1+Con-A2=203`；
- 120 日审计 `Ind-1` P50=63、mean=63.06。

---

## 11. 服务器/远端边界（重要）

用户明确：**本地替换，服务器端不动**。

远端已知状态（截至本轮交接）：

- 实例 `i-uf6bi5wzzb9lqh27mkgf`，代码 `/opt/dsa/code`；
- 远端 `src/got` 是混合基线，既有旧 `aggregator.py`，又有新 `defensive_supply.py`；
- 远端 `dsa-got.service` 曾连续 15 次失败（2026-11-17..12-07）：
  - 根因：`aggregator.py` 仍 import `GOT_AMBUSH_EXIT_GRACE_SHADOW`，`catalyst_config.py` 没有；
  - `main.py` 的 `except NonTradingDayError` 二次抛 `UnboundLocalError`，掩盖真实 ImportError；
  - 已对远端 `catalyst_config.py` 做兼容常量热修并 `import_ok`；
  - 最终是否恢复需看下一次 `dsa-got` 成功归档，不能仅凭 import smoke 判定。
- 远端最后完整 GOT 归档：`2026-11-16`；
- 远端 Stage3 timer：
  - `dsa-pit-tdx.timer` 工作日 13:15；
  - `dsa-intraday-1330.timer` 工作日 13:30；
  - `dsa-got.timer` 工作日 13:20 未改；
  - 未新增每日 15:35 GOT。
- 远端 PIT 手工样本：339 板/5215 股；bootstrap 75 日；efinance dry-run 5933 raw/5932 kept。

不要把本地 `4c6a605` 的 Node2 定稿说成“服务器已生效”。

---

## 12. 已知缺口 / 需要另一个 LLM 分析的问题

### 12.1 结构问题

1. **Node6 未按 `supply_tier` 重接**
   - 当前 `candidate_universe` 过滤了，但 `_build_groups_from_features`/ambush/holdings 仍按旧 `lane_hint`。
   - 需要决定：Node6 是否应直接用 `supply_tier` 作为硬门，还是只用于候选池/分组权重？

2. **`features` 保留全量 vs 只保留 active**
   - 当前保留全量，便于持仓/解释；但 Node6 仍可能从全量 features 里看到 dormant/veto。
   - 需要决定是否在 Node6 入口统一过滤，而不是 Node2 删除。

3. **203 > 200**
   - 当前登记放行；是否调整门禁/切 Ind-2/改 Con-A2 阈值，需要负责人拍板。

4. **概念重合**
   - 行业父子已折叠；概念同义 11-09 `synonym=0`，真跨界 `cross=452` 未合并。
   - 需要决定 `family_cap=2`/同义簇是否进入 Node6 重设计。

### 12.2 运行时问题

5. **13:20 Node2 与 13:30 supply 的时序**
   - 正常定时链路 Node2 早于 supply；当前定稿分级会 no-op。
   - 需要决定：改 Node2 时间、使用上一交易日 supply、还是只在 13:30 后手动/影子运行。

6. **远端混合基线**
   - 服务器未同步；不要直接 `sync_server.py` 全量覆盖。
   - 需要先做远端/本地 diff 和最小运行时同步方案。

### 12.3 治理问题

7. **两个影子过期**
   - `GOT_DISAGREEMENT_SHADOW`、`NARRATIVE_CRITIC_SHADOW` 到期 2026-11-30，仍 shadow。
   - 需要 enable / retire / waiver 的明确裁决。

8. **Stage2/Stage3 证据**
   - Stage2 10 归档日 dry-run/截断率/evidence_ids 闭包报告未落盘；
   - Stage3 fresh 0/15–20 日；
   - 不能把“本地 203 复算”当成前瞻收益证据。

### 12.4 代码/工作区

9. **未提交文件**
   - `.env.example` 有用户改动；
   - `read/`、`.qoder/`、`node_2.md`、`got_node_2_node_6_v5_defensive.md` 等未跟踪/研究文件；
   - 本交接只以已提交代码 `4c6a605` 为准。

10. **`main.py` 异常掩盖**
    - GOT 导入失败时 `except NonTradingDayError` 会二次抛 `UnboundLocalError`；
    - 建议后续修异常处理，否则远端排障仍会被误导。

---

## 13. 建议另一个 LLM 的阅读顺序

1. 本文；
2. `src/got/node2/sector_tiers.py`；
3. `src/got/node2/engine.py` 的 `run()` 与 `_apply_sector_tier_scheme()`；
4. `src/got/node6/policy.py`；
5. `src/got/nodes/aggregator.py` 的 `_pre_rank_features` / `_build_groups_from_features`；
6. `src/got/schemas.py` 的 `SectorDetail` / `SectorContext`；
7. `node_2_v2_unblocked.md`；
8. `docs/got/RESEARCH_REDLINES_AND_ASSETS.md`；
9. `docs/got/plans/GOT_NODE2_NODE6_V5_DEFENSIVE_20261206.md`。

---

## 14. 复算命令

### 14.1 复算 2026-11-09 Ind-1+Con-A2

```bash
python scripts/census_node2_sector_tiers.py \
  --debias-audit \
  --start 2026-11-09 \
  --end 2026-11-09 \
  --panel data/_replay/v7_panel.parquet \
  --debias-json data/_replay/node2_sector_debias_census_v2_a2_20261109_review.json
```

预期摘要：

```text
Ind-1: 59 active
Con-A2: 144 active / 62 dormant / 0 shell / 0 restored
Combined: 203
```

### 14.2 用生产 supply 快照复算

```bash
python - <<'PY'
from src.got.node2.defensive_supply import load_supply_snapshot
from src.got.node2.sector_tiers import (
    build_sector_tier_report,
    load_board_members_raw,
    load_leaf_industry_codes,
)
s = load_supply_snapshot("2026-11-09")
r = build_sector_tier_report(
    s.sectors,
    s.stocks,
    load_board_members_raw(),
    load_leaf_industry_codes(),
)
print(r.counts)
print(r.industry_counts, r.concept_counts)
print(len(r.active_codes), len(r.downgraded_codes), r.restored_dormant_count)
PY
```

预期：

```text
{'veto_shell': 23, 'dormant': 88, 'active_core': 203}
{'veto_shell': 23, 'dormant': 26, 'active_core': 59} {'veto_shell': 0, 'dormant': 62, 'active_core': 144}
203 27 0
```

---

## 15. 一句话交接

本地 GOT 已把 Node2 的候选池切到 `Ind-1+Con-A2`（203 active，59 行业 + 144 概念，27 个概念新增休眠，零放回），但 Node6 仍主要按旧 v2 的 `lane_hint`/全量 features 运行；服务器未动。下一轮的核心不是再调 Node2 阈值，而是决定 Node6 如何消费 `supply_tier`、13:20/13:30 时序怎么解，以及 203 超门禁和两个过期影子怎么裁决。
