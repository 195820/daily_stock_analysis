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

## 4A. Node 1 / 3 / 4 / 5 / 7 详细结构

### 4A.1 Node 1：大盘分析

文件：`src/got/nodes/market_analysis.py`（973 行）。

职责：纯技术规则判断风格趋势 + 仓位上限；**当前无 LLM**（展示型 LLM 调用已于 2026-10-30 删除）。

数据源：

- 5 个指数 250 日 K 线：
  - 创业板指 `399006.SZ` + 科创50 `000688.SH` → 科技成长（权重 0.6/0.4）
  - 中证500 `000905.SH` → 中小盘
  - 沪深300 `000300.SH` → 大盘蓝筹
  - 上证指数 `000001.SH` → 纯展示
- 腾讯实时指数涨跌幅（T-0）；
- 市场宽度：涨跌家数、涨停跌停。

核心流程：

1. 取 5 指数 K 线；
2. `calculate_all_indicators()` 算技术指标与 `weighted_score`；
3. 风格组合并：科技成长加权平均 + 一致性折扣（背离 ×0.7）；
4. 多时间框架 mini GOT：
   - short：MA `[5,10,20]`，recent 5；
   - medium：MA `[5,10,20,60]`，recent 20；
   - long：MA `[10,20,60,120,250]`，recent 60；
   - 单框架权重：MA 0.30 / MACD 0.30 / 量价 0.25 / 布林 0.15；
   - 聚合权重：short 0.20 / medium 0.35 / long 0.45；
   - 短-长差 >0.3 判 `short_vs_long`，短-中差 <0.05 判冗余；
   - 置信折扣：一致 1.0、上涨回调 0.85、下跌反弹/下跌回调 0.6、其他 0.7。
5. 支撑/阻力位；
6. 跨指数一致性 + confidence：
   - confidence = 0.35 × 跨指数一致性 + 0.35 × 时间框架置信 + 0.30 × min(ADX/40,1)；
7. 仓位：
   - 实现波动率：20 日对数收益年化；
   - Layer 1：`target_vol/realized_vol`，目标 15%，clip 0.5–1.5；
   - Layer 2：`regime_scale = 0.4×tf_conf + 0.3×cross + 0.3×direction`，clip 0.2–1.0；
   - `position_limit = vol_adjusted × regime_scale`，clip 0.2–1.5；
8. T-0 实时修正 confidence；
9. 市场宽度修正；
10. 规则 reasoning；
11. 构建 `MarketStateSignal`。

重要输出 `MarketStateSignal`：

- `attack_power`：0~1；
  - `momentum_power=(tech_score+1)/2`
  - `mini_power=(unified_score+1)/2`
  - `base_power=0.5×momentum+0.5×mini`
  - `risk_power=(position_limit-0.2)/1.3`
  - `attack_power=0.5×base+0.5×risk`
  - 最弱指数单日 < -3% → `crash_override=True`，attack_power ≤ 0.15；
- `regime`：bull / bear / transition；
- `risk_state`：normal / high / extreme_high（按 realized_vol >0.30 / >0.45）；
- `mini_got_trend/score/confidence`；
- `contradiction_type`。

其他 `MarketContext` 字段：`tech_growth`、`mid_small_cap`、`large_cap`、`position_limit`、`confidence`、`key_levels`、`today_change`、`market_breadth`、`realized_volatility`、`vol_adjusted_position`、`regime_scale`。

注意：schema 注释明确 `vol_adjusted_position` / `regime_scale` 是中间参考值，**当前不直接作为最终 `final_position_limit`**；最终仓位是 `position_limit` 再经 Node 6/Phase 2。

失败语义：

- 无任何指数数据 → `RuntimeError`；
- 单指数失败 → 记录 missing/fetch_failed，其余继续；
- 市场宽度失败 → 仅降级 confidence，不阻断。

---

### 4A.2 Node 3：资金面

文件：`src/got/nodes/capital_analysis.py`（856 行）。

职责：实时资金流辅助验证；**零 LLM**；当前实际评分只剩“板块资金流”一维。

输入：

- `MarketContext`
- `SectorContext`
- `holdings`（H1 持仓上下文，仅用于持仓资金流索引，不改 institutional_score）

数据源：

- 板块资金流：akshare `stock_fund_flow_concept("即时")` + `stock_fund_flow_industry("即时")`；
- 北向资金分钟级：`stock_hsgt_fund_min_em`（2024-08 起官方停披，永久豁免）；
- DDE 大单净流入：因东财 push2 整域封锁已摘除（缺陷③A）。

维度权重：

```text
sector_flow          0.85
northbound_realtime  0.15（永久豁免，不计缺失）
```

实际参与评分通常只有 `sector_flow`；若仅一维可用 → `single_dimension=True`，`status` 仍可为 normal，但报告需标注单维口径。

流程：

1. `_fetch_all_dimensions()` 并发取板块流 + 北向；
2. `_score_sector_flow()`：
   - `compute_flow_block()` 产出 `sector_flow_all`、`sector_flow_metrics`、`market_flow`、`top_concepts`、`top_industries`；
   - 剔除融资融券/沪深股通等通道聚合项（`is_capital_channel`）；
   - 默认 v2：剔通道 TopN 均值 + 资金宽度微调；
   - `GOT_NODE3_FLOW_SCORE_V1=1` 回退旧口径；
   - 主线加分：主线/launch 板块的资金百分位 × 连续正流入天数 × 0.02，上限 0.15；
   - 多日回读：3d/5d 均值、主线连续天数、市场加速度；
   - z-score：`zscore_20d`（样本标准差、最少 5 个观测）、`streak_days`、`flow_history_days`；
   - 数据新鲜度检查：`_validate_data_freshness`；陈旧只警告。
3. `_score_northbound_realtime()` 可用则加分，缺失不标记 missing；
4. 权重归一化 + clip(-1,1)；
5. 态度：>0.3 bullish，<-0.3 bearish，否则 neutral；
6. 持仓资金流索引 `holdings_flow_index`（三级别名匹配，只留痕）；
7. 位置轴 `evidence.position`：杠杆/机构/游资/大宗个股级净进出，**不进评分**；
8. 规则 reasoning。

输出 `CapitalContext`：

- `status`：normal / degraded / failed；
- `institutional_attitude`；
- `institutional_score`；
- `single_dimension`；
- `evidence.sector_flow`（含 `score_v1/score_v2/sector_flow_metrics/market_flow/channels_excluded/sector_flow_all_3d/5d/mainline_consistency_days/flow_metrics_meta`）；
- `evidence.position`（位置轴）；
- `missing_dimensions`；
- `data_quality`。

已知状态：

- 代码已接 `sector_flow_metrics` 与 `zscore_20d/streak_days`；
- 但本地 11-16/11-18 归档的 `capital.json` 里 `sector_flow_metrics` 仍为空（代码是后接的）；需要 fresh 归档验证。
- 关键回滚：`GOT_NODE3_FLOW_SCORE_V1=1`、`DISABLE_NODE3_MULTIDAY=true`。

---

### 4A.3 Node 4：消息面

文件：`src/got/nodes/news_analysis.py`（2110 行）+ `src/got/news_feeds.py` + `src/got/catalyst_calendar.py`。

职责：采集新闻、LLM 抽事件、事件生命周期、催化剂日历。

数据源（实际 7 源 + Intelligence）：

1. 新浪文章流；
2. 财联社电报；
3. 华尔街见闻；
4. 东财快讯；
5. NewsNow 热榜（多平台）；
6. NGA 论坛；
7. 同花顺热榜话题；
8. Intelligence service（独立通道）。

流程：

1. 7 源串行/并发采集 + Intelligence 合并；
2. 原始新闻落库 `node4_raw_news`（标题归一化 + URL 指纹 + 同源相似度 ≥0.45 兜底；跨日 appearance_count）；
3. 标题粗筛（默认开）：
   - 全量标题 → LLM 短名单，上限约 12；
   - `GOT_NEWS_READING_ARCH=cluster` 时可走 cluster 粗筛；
   - 产业召回：按供给侧动作词表补召回；
   - 可回滚 `GOT_NEWS_TITLE_SHORTLIST_ENABLED=false` 到旧 50 条直接细读。
4. 事件抽取（LLM 1 次）：
   - 输入短名单 + 概念列表 + 历史 7 日事件；
   - 输出 `events[{title,summary,event_type,impact_level,sentiment,affected_sectors,affected_stocks,source_type,onset_days,source_index}]`；
   - 概念/风险不再单独 LLM 调用；由 Node 6 A6 回填。
5. 多源确认：标题相似度 ≥0.45 合并，`source_count`≥3 加成；
6. 稳定事件 ID：`normalize_title + 首次来源 + 业务日`；跨日相似度 ≥0.6 复用历史 ID；
7. low 事件板块级救援 `GOT_LOW_SECTOR_RESCUE=1`：
   - 对 `affected_sectors` 非空且非 negative 的 low 事件再做一次 LLM 三维判定；
   - `sector_impact=high` 升级 medium；全量落影子。
8. 事件持久化 `node4_events`：生命周期 emerging→fermenting→peak→fading→archived，7 日归档；
9. impact_score：
   - low 不参与；
   - high=2.0，medium=1.0；
   - source_count≥3 → ×1.5；
   - sentiment positive=+1 / negative=-1 / neutral=0；
   - 加权平均后 clip[-1,1]；
   - >0.15 positive，<-0.15 negative，否则 neutral；
10. 催化剂日历：
    - 14 日窗口；
    - 每 5 交易日全量，其余增量；
    - D1 回声守卫、D2 周末守卫、D3 过期、D4 置信度守卫；
    - T5 语义对齐、T2 叙事校验；
    - `confidence<0.7` 不进评分；
    - `category_tag` drift/fade/binary；
11. attention 影子（`shadow_attention.json`）。

输出 `NewsContext`：

- `overall_impact` / `impact_score`；
- `major_events[]`（含 `event_id/lifecycle_state/mention_count/first_seen/source_url/evidence_tier/catalyst_weight/catalyst_onset_days`）；
- `concept_suggestions`、`key_risks`（A6 回填）；
- `catalyst_calendar`；
- `board_news_evidence` / `board_attribution_coverage` / `attribution_trace`（`GOT_BOARD_NEWS_ATTRIBUTION=1`）；
- `data_quality`。

关键开关：

- `GOT_LOW_SECTOR_RESCUE`（缺省 1）
- `GOT_NEWS_TITLE_SHORTLIST_ENABLED`
- `GOT_NEWS_READING_ARCH`（flat / cluster）
- `GOT_NEWS_FULLTEXT_ENABLED`
- `GOT_ATTENTION_SHADOW`
- `GOT_NEWS_SHORTLIST_QUOTA`
- `GOT_BOARD_NEWS_ATTRIBUTION`

已知限制：

- 新闻源是滚动窗口，中等热度事件可能永久丢失；
- LLM 输出截断/解析失败有 repair，但仍是主要故障点；
- `news_feeds.py` 顶部 docstring 仍写“5 源”，实际代码 7 源；以代码为准。

---

### 4A.4 Node 5：情绪面

文件：`src/got/nodes/sentiment_analysis.py`（1455 行）。

职责：散户情绪、反身性阶段、恐贪、分歧、动量；机构资金（Node 3）的对照面。

数据源（6 源）：

- 东财千股千评；
- 市场宽度；
- NGA 论坛；
- 搜索舆情；
- 雪球热榜（失败时 NewsNow-xueqiu 低保真备份）；
- 东财评论明细（参与意愿）。

5 维评分权重与置信度：

```text
eastmoney  weight .25  confidence .90
breadth    weight .15  confidence .85
nga        weight .20  confidence .80
news       weight .15  confidence .70
detail     weight .10  confidence .60
```

有效权重 = `weight × confidence`；缺失维度自动重分配，最后归一化。

各维口径：

- 东财：综合得分均值，`(avg-50)/50`；
- 宽度：`0.6×breadth_score + 0.4×(涨停-跌停)/(涨停+跌停)`；
- NGA：`market_sentiment` 已在 [-1,1]；
- 搜索：正/负关键词计数 + 否定词翻转；
- 明细：参与意愿变化均值 / 30，clip[-1,1]。

派生：

- `fear_greed_index = (sentiment_score+1)/2`；
- `sentiment_stage`：euphoria / optimism / neutral / pessimism / capitulation；
  - 阈值：>0.5 且关注度>0.75 → euphoria；>0.2 → optimism；|score|≤0.2 → neutral；<-0.5 且关注度>0.5 → capitulation；<-0.2 → pessimism；
- `stage_state`：跨日 dwell、previous_stage、momentum_direction、近 10 日 transitions、contrarian_alert；
- `contrarian_signal` 唯一来源 = `stage_state.contrarian_alert`；
- `sentiment_momentum`：当前 score 与 EMA5 偏差；
- `sentiment_dispersion` / `sentiment_dispersion_state`；
- `persistence_regime`：近 20 日 score AR(1) >0.7 high，<0.3 low。

反向信号规则：

- 连续 3 日升温/降温；
- euphoria 持续 >5 日；
- capitulation 持续 >3 日；
- 近 10 日 ≥5 次切换 → 震荡标记，不触发。

输出 `SentimentContext`：

- `overall_sentiment` / `sentiment_score` / `sentiment_stage`；
- `forum_mood` / `hot_stocks` / `hot_topics`；
- `retail_attention_count` / `market_temperature` / `news_drift`；
- `fear_greed_index` / `sentiment_dispersion` / `sentiment_dispersion_state` / `sentiment_momentum`；
- `contrarian_signal` / `stage_state` / `persistence_regime`。

LLM：

- `_generate_reasoning` 一次 LLM 文本调用；失败回退规则 reasoning。
- 不写自有 DB；读取 `load_previous_stage_state()` 与 `load_sentiment_score_history()`。

回滚：

- `DISABLE_SENTIMENT_STAGE_STATE=true` 跳过阶段状态机。

---

### 4A.5 Node 7：统一决策 / Phase 2

文件：`src/got/nodes/portfolio_decision.py`（6215 行）。

职责：把 Phase 1 的上下文转成可执行交易建议；规则为主，LLM 只用于板块身份仲裁/持仓审查等局部。

输入：

- `UnifiedContext`
- `MarketContext`
- `SectorContext`
- `CapitalContext`
- `NewsContext`
- `SentimentContext`
- `bar_complete`、`as_of`、`semantic_relations`

主流程：

1. **reconcile**：上一交易日 `trade_plans` 对账回填（不阻断）；
2. **Step 1 风险评估**：
   - `position_limit = unified.final_position_limit`；
   - 当前回撤保护；
   - 止损：bear -5%，bull -10%，transition -7%；
   - 板块暴露 `sector_exposure_limits`：
     - `base × regime_mult × role_mult × confidence × catalyst_coeff`
     - base：actionable 主线 .40 / 埋伏 .20；caution 主线 .12 / 埋伏 .06；
     - regime_mult：bull 1.0 / transition .65 / bear .35；
     - catalyst_coeff：drift 1.0 / fade .7 / binary .4；
   - 风险预算：`0.03 + (regime.risk_budget-0.2)×0.05/0.6`。
3. **Step 2 统一打分**：
   - 持仓 `_score_holdings` + 候选 `_score_candidates`；
   - 五维：`capital .15 / news .15 / sector .25 / tech .25 / risk .20`；
   - 缺失维度按剩余权重归一化；
   - 候选只从 Node 6 `actionable` 板块 + `ambush_pool` 提取；caution 不选；
   - 复用 `StockScreenerPipeline` 的 GOT 漏斗；
   - 持仓/候选去重；
4. **Step 2.5 T1-H 持仓审查**：
   - 独立 profile；reduce/exit 施加降档惩罚；
   - 失败保留原评分，不击穿；
5. **Step 3 组合优化 `_allocate`**：
   - 生成卖出/减仓；
   - Step 1.5 组合层超限强制减仓（`GOT_SELL_SOURCE_*`，默认 shadow）；
   - 计算买入预算：
     - `min(仓位缺口, 可用现金)`；
     - 高切低轮动：`min(sell_proceeds×0.8, available_cash)`；
     - 超限强平/3b veto → 预算归零；
   - 买入候选按 composite 降序，取 top3；
   - 分道预算 `GOT_LANE_BUDGET_ENABLED=1`：`buy_budget × w(lane)/Σw(lane(top3))`；
   - A 股 100 股整手；
6. **Step 4 轮动 + 拥挤**：
   - `_detect_rotation_opportunity`；
   - `_check_family_crowding`；
7. **P4 埋伏退出**：
   - `_ambush_exit_signals` 来自生命周期/催化/止损；
   - 关闭快照；
8. **快照写入**：
   - `holding_thesis_snapshots`；
   - `ambush_position_snapshots`；
   - 关闭已卖出/已退出；
9. **规则 reasoning/summary/warnings**；
10. **assemble**：`trade_plans` 装配（不阻断）；
11. 返回 `PortfolioDecision`。

输出 `PortfolioDecision`：

- `status`：normal / partial / failed / manual_review_required；
- `risk_assessment`；
- `unified_scoring[]`；
- `allocation[]`；
- `summary` / `warnings` / `reasoning`；
- `rotation_signals` / `crowding_warnings`；
- `ambush_exit_signals`；
- `mainline_endurance`；
- 影子字段：`sell_source_shadow` / `risk_override_shadow` / `tradability_shadow` / `funnel_stats` / `ambush_lane_*` / `lane_budget_split_shadow` / `t3_routing_shadow` / `cross_node_signals_shadow` / `holdings_verdict_shadow` / `holdings_history_shadow`；
- `data_quality`。

关键事实：

- 组合优化以规则为主；原“LLM 精炼 reasoning”已删除（2026-10-30）。
- `sector_exposure_limits` 是“确信度乘数”，不是严格敞口上限；`binding_count` 只观测。
- `bar_complete=false` 时追加盘中快照警告。
- 任何 Step 失败尽量降级为 `partial`，Step 3 失败给空 allocation，不伪造交易。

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

### 5.4 Node 6 详细机制

文件：`src/got/nodes/aggregator.py`（7396 行）。

核心方法：

- `run()`：Level 0 → glue → 埋伏通道 → Level 1 板块选择 → Level 2 组合仓/信号 → 归档。
- `_compute_market_regime()`：5 节点 → `MarketRegime`。
- `_pre_rank_features()` / `_build_groups_from_features()`：v2 特征短名单/主线组。
- `_build_ambush_channel()`：埋伏通道。
- `_agent_semantic_glue()`：A6。
- `_classify_all_sectors()`：TOP-N 分类。
- `_arbitrate_contradictions()`：T3 仲裁。

#### Level 0：市场 regime

输入 5 个节点：

- Node 1：ADX、跨指数一致性、`tech_growth.score`、`attack_power`；
- Node 2：`market_direction`、主线家族数；
- Node 3：`institutional_score`；
- Node 4：`impact_score`；
- Node 5：`fear_greed_index`、`sentiment_stage`、`sentiment_momentum`。

规则决策树大致：

```text
ADX > 25 且 tech_score > 0.3   → +0.3
ADX > 25 且 tech_score < -0.3  → -0.3
ADX <=25                       → tech_score × 0.2
attack_power                   → (attack_power - 0.5) × 0.2
market_direction 普涨/普跌      → ±0.3
institutional_score            → ×0.2
news impact_score              → ×0.2
fear_greed >0.7 / <0.3         → ±0.1
sentiment_stage 修正            → euphoria/pessimism 等
```

阈值/输出：

- `regime`：bull / bear / transition；
- `risk_budget`：0.2–0.8；
- `dwell_days` / `pinned_days` / `transition_count` / `transition_events`；
- 状态机 `_apply_regime_state_machine()`：连续钉住 3 日可迟滞豁免；`transition_count` 只统计确认切换事件；
- `GOT_REGIME_JUMP_PENALTY` 生效时用 jump 模型替代确认层；
- `GOT_REGIME_JUMP_SHADOW` 只算只落盘，不改决策；
- 回滚：`DISABLE_REGIME_STATE_MACHINE=true`。

#### Level 1：v2 板块选择

1. `_collect_sector_candidates()`：
   - 主线组代表 + 成员；
   - `lane_hint=="ambush"` 的 Node2 特征；
   - 持仓补入；
   - 攻击力 5 档裁剪。
2. `_pre_rank_features()`：
   - 池 = `candidate_universe ∩ features`；
   - `PRE_RANK_K=30`；
   - 默认 `ma60_bias` 主键降序；缺失主键回退 `strength_score + PRE_RANK_FACTORS` 等权；
   - `GOT_NODE2_MA60_RANKING=0` 回退旧融合。
3. `_build_groups_from_features()`：
   - 只收 `lane_hint=="mainline"`；
   - 入口距离约束 `get_mainline_entry_max_dist()`；
   - 家族键 `frame_group or _build_frame_group(name)`；
   - 每家族最多 3 个成员；
   - `tier=max(tier_hint)`，S/A → strong，B → weak。
4. `_compute_sector_scores()`：
   - A6 阶段 2 后，规则资金/消息/情绪三件套已退役；
   - 未命中 glue 的板块用技术面中性分垫底；
   - 命中 glue 的板块：`composite=strength×100`，三态由 glue 输出覆写；
   - 之后 `_apply_lifecycle_time_weight()`：`composite *= lifecycle.time_weight` 一次（`GOT_NODE2_TIME_WEIGHT_RANKING` 控制是否实际乘）。
5. `_classify_all_sectors()`：
   - `top_n=12`；
   - 硬拒绝：
     - `composite < 40`；
     - late_stage / mature_exhausted 且资金 divergent 或消息 negative；
   - 过热准入 `overheat > 0.3` 不得 actionable；
   - 同族过热成员 ≥3 → 整组 crowded，成员 caution；
   - 排序取分，score≥50 才 actionable；
   - 组成员继承组分类，不占名额。
6. 输出 `SectorIntel`：
   - `sector_role` / `lane_hint` / `classification`；
   - `composite_score` / `confidence`；
   - `tech_score` / `capital_check` / `news_check` / `sentiment_check`；
   - `lifecycle` / `overheat_severity` / `frame_group` / `momentum_state` / `ma60_bias`；
   - `selection_source` / `shortlist_rank` / `policy_version`。

#### A6 glue

- 生产已转正；`GOT_A6_ENABLED=false` 直接 `RuntimeError`。
- `_agent_semantic_glue()` 产 `SemanticGlueResult`：
  - `status` 必须 `ok`，`degraded` 不允许继续；
  - `relations` 用于板块身份/资金/消息/情绪三态；
  - glue status=ok 时直接替换传统四件套；
  - `_apply_glue_relations_to_calendar()` 回写 Node4 `affected_sectors`；
  - `_backfill_semantic_aggregates()` 回填 Node4 `concept_suggestions/key_risks`、Node5 `hot_topics`；
  - `_semantic_relations` 内存传给 Phase 2，选股消息面不再二次 LLM 解释。
- `glue_consumed` / `glue_status` 落 `UnifiedContext`，归档可查。
- replay 模式允许 degraded glue；生产不允许。

#### 埋伏通道

`_build_ambush_channel()`：

- 候选：Node2 `lane_hint=="ambush"` + 蓄水池 + 事件唤醒。
- 6 维吸筹分 + 冷启动/方向惩罚。
- 闸门：
  - G1 负面催化；
  - G2 防买顶/注意力；
  - G3 拥挤黑名单；
  - G4 吸筹。
- 催化剂 B 公式：
  - 影响权重 × 临近度 × 置信度 + 冗余加成（封顶 40%）；
  - 只对 ambush 板块重排。
- 蓄水池：
  - 闸门过但无合格催化 → reservoir；
  - ≥20 交易日自动除名；
  - 可升格入池。
- 拆分：
  - `GOT_AMBUSH_SPLIT_ACTIVE=1` 默认；
  - 埋伏道独立于主线 R1–R4；
  - bear 闸埋伏道豁免已转正；
  - `ambush_lane_validation` 是三规则影子（stagnation/catalyst_expiry/family_divergence）。

#### 矛盾/T3/跨节点

- `_detect_contradictions()`：事实/时序/观点三类；
- `_arbitrate_contradictions()`：仅 medium/high 走 LLM T3，LLM 只能 upgrade/downgrade/keep，不可 exclude；
- `_detect_cross_node_temporal_signals()`：跨节点时序共振；
- `_simplified_news_override()`：系统性政策/news override；
- `news_override`、`temporal_inconsistencies`、`key_risks`、`key_opportunities` 落 `UnifiedContext`。

#### v3 / v5

v3：

- `GOT_NODE6_CORE=v3`；
- 孔径：短名单 K ∪ 持仓；
- 评分：R/G/H 互斥；
- 证据缺失中性 0.5、固定分母；
- `veto_pack` 必须冻结，否则报错；
- `select_n`/`family_cap=2`/仓位公式 v3；
- `V3_IMPLEMENTED=True`，但默认仍 v2。

v5_defensive：

- `GOT_NODE6_CORE=v5_defensive`；
- 全量 features + 持仓，无 K30/lane 过滤；
- 硬删仅 `tier=="veto_shell"` 与 Node4 实质 negative（confidence≥0.70）；
- 去 top_n/coverage_floor，保留 family_cap=2；
- 冰点抬门槛，允许 0 actionable；
- 持仓穿透休眠，产出 watch 告警；
- `GOT_NODE6_SHADOW=1` 只写 `shadow_node6_v5_defensive.json`；`=0` 才生效；
- `GOT_NODE6_SEMANTIC_VERIFY_SHADOW=1` 才走 LLM 四档语义核验。

#### 输出与持久化

`UnifiedContext` 关键字段：

- `unified_signal` / `overall_confidence` / `final_position_limit`；
- `market_regime`；
- `confirmed_sectors[]`；
- `holdings_intel[]`；
- `ambush_pool[]` / `ambush_reservoir[]`；
- `contradictions[]` / `temporal_inconsistencies[]` / `news_override`；
- `cross_node_signals[]`；
- `mainline_endurance[]`；
- `glue_consumed` / `glue_status`；
- `node6_policy_version` / `node6_v3_meta` / `node6_v5_meta`；
- 影子字段：`market_theme_shadow` / `conflict_summary_shadow` / `ambush_lane_validation` / `family_cluster_shadow` / `crowded_families` / `capital_divergence` / `ambush_gate_funnel` / `theme_watch_shadow`。

持久化：

- `data/aggregator_contexts/previous_context_YYYYMMDD.json`；
- `ema_baseline.json`；
- `monitoring.json`；
- `data/got_daily/YYYYMMDD/unified.json` + `meta.json` + `reasoning.md`；
- `agent_glue.json`；
- `shadow_node6_v5_defensive.json` 等影子产物。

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
