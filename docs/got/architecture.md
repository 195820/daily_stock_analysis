# A股智能分析系统 GOT 架构设计文档 v2.0
> **原位置**：`仓库根 `agent_cot_design.md``（2026-09-17 文档结构重排移入当前位置）

> **版本**: v2.0（2026-08-31）  
> **基于代码实际实现**（反映 2026-08-31 代码状态）  
> **架构**: 半 GOTT 前半段图结构并行 + 后半段线性流水线决策 + 催化剂前瞻系统  
> **时效注记（末次刷新 2026-11-18；初版 2026-09-29）**：本文正文基线为 **0831 快照**，未覆盖其后变更（只追清单、不改正文各节）；**2026-11-16 已局部重写 §3 Node 2（node2.v2 契约 + 文件拆分）与 §1.4 代码规模**，其余章节仍按下述快照阅读：
> - **2026-11-18**：Node 2 短名单主键转正 `ma60_bias`（审计键 `c_ma60_bias`，`close/ma60-1`）；`AggregatorNode._pre_rank_features` 缺省按该因子原始值降序，缺失/<60 根回退旧 `strength_score + PRE_RANK_FACTORS` 等权；`GOT_NODE2_MA60_RANKING=0` 回滚。Node 2-only 召回闸通过，但绝对召回仍 <80%，top5 alpha 归 Node 6，见 [`verification.md`](verification.md) 2026-11-18 条。
> - **2026-11-16**：Node 2 切 `node2.v2`（`features`/`candidate_universe`/`diagnostics`，删除十个硬桶），实现拆到 `src/got/node2/` 13 模块；`GOT_NODE2_LIFECYCLE` 与 legacy 状态机删除，连续相位为唯一路径；Node 6 改读 `_pre_rank_features` / `_build_groups_from_features`；选股 `sector_type` 改用 `lane_hint` 词表（mainline/launch/ambush；launch 自 2026-11-16 降级观察，不进选股池）。**v2 因子未过回测闸门（top3 CI 下界 < 0），生产 cutover 停在因子校准**，见 [`verification.md`](verification.md) 2026-11-16 条。
> **历史变更（2026-11-16 之前）**：
> - **0917–0929**：A6 glue 转正与接线、选股胜率优化 4 步、audit_20260922 两轮审核修复、规则评分模式退役（0926，`_cross_check_*` 三件套已删，漏命中改 neutral 垫底）、§7.1 regime 振荡修复（0926，迟滞豁免 + `transition_events`）、排期轮批 1–5 影子态（0928：`market_theme.py` Step 2 / `disagreement.py` / Step 1.5 超限减仓 / `funnel_stats` / `tradability.py` GATE-1）、C-P12/C-P13（`glue_pipeline.py` 休眠）、批次 5 审查修复（0929：`aggregator.run()` 缺 `import os` 使 3b/4b 影子字段自 0928 起从未真正产出，读数起算作废重起）。
> - **10-01**：入场分道与持仓延续性工作流 A/B/C（commit `4be371b`：G4 缺资金流冻结放行 `GOT_AMBUSH_G4_FREEZE`、Node 1 熊市收手闸门、持仓延续性退出）。
> - **10-06～07**：M3 人工抽查结案转正（误配率 2.8%，放弃 `--sample-mode full` 前置）；prompt 家族白名单同源化（`PROMPT_EXPOSED_FAMILIES`）；WI-P1-7(b) 家族兜底 embedding 首批 shadow 读数坐实现值不可达（enabled 冻结）；WI-P1-11 基本面取数修复（按报告期取全市场表 + 进程内缓存 + 新增 `earnings.forecast_type`，选行改净利润口径）。
> - **10-08**：个股级结构化事件（财报披露/解禁）**退出催化剂日历**，退役 9 个取数与映射函数（净 −332 行）。
> - **10-09～10**：买入侧三道新闸门 **MEG / FTS / FXG**（FXG 已切 veto），判据与产物登记在 [`verification.md`](verification.md) 顶部。
> - **10-30**：**语义运行时收敛**——新增 `src/got/agent_runtime.py`，Node 1–7/T1/T1-H/catalyst builder 共用 run 级 runtime（证据闭包、usage、`agent_run.json`/`agent_steps.jsonl` trace）；A6 扩为 Node 6 内唯一语义层（relations/strengths/families + narrative/concepts/key_risks/hot_topics/cross_sector_risks/evidence_ids），Node 4 concepts/key_risks 与 Node 5 hot_topics 由 A6 回填；删除 Node 1/2/3/4/7 展示型 LLM 与 Node 6 refine；T5 LLM 对齐退役（macro 改确定性扇出）；事件改稳定 ID + `llm_narrative` 逻辑去重；选股消息面直读 A6 relations；新增身份/涨跌归因窄 Agent、`semantic_memory.py`、只读复盘 `audit_agent.py`、回放 `scripts/replay_got_agent.py` 与 `run_card.json`。现行行为以代码 + [`../CHANGELOG.md`](../CHANGELOG.md) `[Unreleased]` 为准。
>
> **已知重点脱节区**（读本文时先看上述四档）：Node 6 规则侧三件套已删（正文仍描述其计算）、Phase 2 买入侧闸门未入文、催化剂日历不再含个股级事件、§12 开关清单与 `GOT_*` 实际环境变量已大幅滞后。现行行为以**代码 + [`backlog.md`](backlog.md) / [`verification.md`](verification.md) / [`../CHANGELOG.md`](../CHANGELOG.md) `[Unreleased]`** 为准；现状速览另见根 `CLAUDE.md`。

---

## 目录

1. [架构总览](#1-架构总览)
2. [Node 1: 大盘分析](#2-node-1-大盘分析)
3. [Node 2: 板块分析](#3-node-2-板块分析)
4. [Node 3: 资金面分析](#4-node-3-资金面分析)
5. [Node 4: 消息面分析](#5-node-4-消息面分析)
6. [Node 5: 情绪面分析](#6-node-5-情绪面分析)
7. [Node 6: 聚合节点](#7-node-6-聚合节点)
8. [催化剂系统](#8-催化剂系统)
9. [Phase 2: 统一决策节点](#9-phase-2-统一决策节点)
10. [GOT 选股流水线](#10-got-选股流水线)
11. [持久化与存储层](#11-持久化与存储层)
12. [配置与开关](#12-配置与开关)
13. [附录 A: LLM 调用总结](#附录-a-llm-调用总结)
14. [附录 B: 关键常量速查](#附录-b-关键常量速查)
15. [附录 C: 学术参考](#附录-c-学术参考)

---

## 1. 架构总览

### 1.1 系统架构图

```
                          ┌─────────────────────────────────────────────┐
                          │              数据源层                        │
                          │  5指数K线 · 板块K线 · 资金流 · 7源新闻      │
                          │  雪球/东财评论 · 热榜 · 问财                 │
                          └────────────────────┬────────────────────────┘
                                               │
                  ┌────────────────────────────┼──────────────────────────┐
                  │                            │                          │
     ┌────────────┴────────────┐  ┌────────────┴────────────┐            │
     │  技术分析路（串行）      │  │  独立数据路（并行）      │            │
     │  Node 1 → Node 2 → N3  │  │  Node 4 ‖ Node 5        │            │
     └─────────────────────────┘  └─────────────────────────┘            │
                  │                            │                          │
                  └──────────┬─────────────────┘                          │
                             ↓                                            │
              ┌──────────────────────────────┐                           │
              │  Node 6: 聚合                 │◄── 催化剂日历(嵌入NewsCtx)│
              │  L0: 全局环境(regime)         │                           │
              │  L1: 板块mini-GOT             │                           │
              │  L1': 埋伏通道(4层闸门/G2注意力闸+G3未启用+蓄水池)  │                           │
              │  L2: 组合级决策               │                           │
              │  + 跨节点时序共振信号         │                           │
              └──────────────┬───────────────┘                           │
                             ↓                                            │
              ┌──────────────────────────────┐                           │
              │  Phase 2: 统一决策             │                           │
              │  风险评估→统一打分→组合优化    │                           │
              │  →轮动检测→规则推理            │                           │
              │  + 埋伏退出信号(P4)           │                           │
              └──────────────┬───────────────┘                           │
                             ↓                                            │
                    PortfolioDecision                                     │
                                                                         │
              ┌──────────────────────────────┐                           │
              │  P6: 催化兑现追踪              │                           │
              │  事后验证 + PEAD多窗口        │                           │
              │  + 故事寿命统计               │                           │
              └──────────────────────────────┘                           │
```

### 1.2 编排流程

**入口**: `GOTOrchestrator.run()`

**两路并行** (`asyncio.gather`):
- **tech_path**: Node 1 → Node 2(消费 market_ctx) → Node 3(消费 market+sector_ctx)
- **data_path**: Node 4 ‖ Node 5 (并行独立采集)

**汇合后串行**:
1. Node 6 聚合（消费全部 5 个 context）
2. 归档（`archive_daily_run()`，仅生产模式）
3. Phase 2 统一决策（消费 6 个 context）
4. 归档（`archive_phase2()`）
5. P6 催化兑现追踪（`check_and_record_realization()`，失败不阻塞）

### 1.3 关键设计决策

| 决策 | 选择 | 理由 |
|------|------|------|
| **数据源优先级** | mootdx TCP P0 → efinance HTTP P0 → akshare P1 | TCP 不受 HTTP 反爬影响 |
| **评分归一化** | 截面百分位排名(Node 2) | 自适应牛熊市，避免硬阈值 |
| **矛盾检测** | 规则决策树 + LLM 仲裁(T3, medium/high) | 规则稳定 + LLM 语义补充 |
| **仓位计算** | 两层: 波动率目标 × 状态缩放 | Moreira & Muir 2017 |
| **行情相位** | 连续相位机 dormant/launch/expansion/mature/decline（v2 唯一路径，`state` 标签由相位派生） | 行情年龄与交易状态解耦；旧 6 态 Markov 已退役（2026-11-16） |
| **埋伏检测** | 6 维加权评分(非 AND 闸门) | 消除硬闸门归零陷阱 |
| **催化剂排序** | B 公式(影响×临近×置信+冗余封顶 40%) | 前瞻维度注入选股 |
| **板块名解析** | 四层: 清洗→别名→模糊→统一入口 | TDX/THS 不一致是常见故障源 |

### 1.4 代码规模总览

| 模块 | 文件 | 行数 | LLM 调用 |
|------|------|------|---------|
| Node 1 大盘 | market_analysis.py | 973 | 0（展示型 LLM 已于 10-30 删除） |
| Node 2 板块 | `node2/`（13 模块） | 10,462 | 0 |
| Node 3 资金 | capital_analysis.py | 710 | 0 |
| Node 4 消息 | news_analysis.py | 2,110 | 3-5（标题粗筛/事件提取/概念/风险/low 复审） |
| Node 5 情绪 | sentiment_analysis.py | 1,455 | 1 |
| Node 6 聚合 | aggregator.py | 6,889 | 1-6（A6 + 条件性 override/T3/nominate） |
| Node 7 决策 | portfolio_decision.py | 6,215 | 0-3（板块身份校验；T3 在 Node 6） |
| 催化剂日历 | catalyst_calendar.py | 1,803 | 0-1（叙事提取；T5 已退役） |
| 催化剂兑现 | catalyst_realization.py | 784 | 0 |
| 新闻采集 | news_feeds.py + news_retrieval.py | 2,043 | 0 |
| 选股流水线 | stock_screener.py | 4,241 | 0-2（T1） |
| **总计** | | **~36,500** | **5-18** |

---

## 2. Node 1: 大盘分析

**文件**: `src/got/nodes/market_analysis.py` (973 行)

**职责**: 5 指数 250 日 K 线分析 + 多时间框架 mini-GOT + 仓位上限计算

**输入**: 无（根节点）  
**输出**: `MarketContext`

### 2.1 核心 Schema 字段

**MarketContext**:
- `tech_growth`: TechGrowthSignal（创业板 0.6 + 科创 50 0.4 加权）
- `mid_small_cap`: StyleSignal（中证 500）
- `large_cap`: StyleSignal（沪深 300）
- `market_state`: MarketStateSignal — **核心条件变量**，下游消费
  - `attack_power` (0~1): 主线数量限制的依据
  - `regime`: bull/bear/transition
  - `mini_got_*`: 时间框架 mini-GOT 结果
  - `crash_override`: 单日暴跌>-3%→强制 attack_power≤0.15
- `position_limit` (0.2~1.5): 两层系统
  - Layer 1: 波动率目标 `target_vol/realized_vol`, range [0.5, 1.5]
  - Layer 2: 状态缩放 `tf_confidence×0.4 + cross_consistency×0.3 + direction×0.3`, range [0.2, 1.0]
  - Final = L1 × L2, clip [0.2, 1.5]
- `confidence`: 3 因子加权（跨指数 35% + 跨时间框架 35% + ADX 强度 30%）
- `market_breadth`: 涨跌家数/涨停跌停
- `realized_volatility`, `vol_adjusted_position`, `regime_scale`

### 2.2 核心算法

**1. ADX 自适应权重** (`indicators.py`):

| 状态 | ADX 范围 | MA 排列 | MACD | 量价 | 布林 |
|------|---------|--------|------|------|------|
| 强趋势 | >30 | 0.24 | **0.35** | 0.29 | 0.12 |
| 温和 | 20-30 | 0.29 | 0.29 | 0.24 | 0.18 |
| 震荡 | ≤20 | **0.12** | 0.24 | 0.24 | **0.40** |

极端波动: 布林+0.10（封顶 0.50）

**2. 时间框架 mini-GOT**: short(5d)×0.20 + medium(20d)×0.35 + long(60d)×0.45
- 矛盾检测: |short-long| > 0.3 → 分数级（非类别级）
- 模式分类: pullback_in_uptrend / rally_in_downtrend / broad_decline / broad_advance / mixed_signals

**3. attack_power 合成**:
- momentum_power = (tech_score + 1) / 2
- mini_got_power = (unified_score + 1) / 2
- base = 0.5 × momentum + 0.5 × mini
- risk_power = (position_limit - 0.2) / 1.3
- attack_power = 0.5 × base + 0.5 × risk
- crash_override: 最弱指数<-3% → 强制≤0.15

### 2.3 关键常量

- 趋势阈值: ±0.3
- 仓位范围: [0.2, 1.5]
- 波动率目标: 0.15（年化）
- 波动率回看: 20 日
- 暴跌阈值: -3%
- 置信度下限: 0.05

### 2.4 LLM 使用

1 次调用，temp=0.3，max_tokens=200，≤100 字市场摘要

### 2.5 DataQuality

追踪 5 指数 K 线、市场宽度的可用性，缺失维度权重重分配

---

## 3. Node 2: 板块分析

**文件**: `src/got/nodes/sector_analysis.py`（39 行，仅 re-export）+ `src/got/node2/`（13 模块，10,462 行；`legacy_v1.py` 只读投影历史 v1 归档）

| 模块 | 职责 |
|---|---|
| `engine.py` | `SectorAnalysisNode` 编排 + 单板块装配 |
| `data.py` | 板块/指数/成分股取数与 K 线转换 |
| `features.py` | 4 维原始指标、截面百分位、RRG、过热、吸筹分 |
| `lifecycle.py` | 连续相位包装、状态→风险/车道标签（`derive_labels`） |
| `scoring.py` | S/A/B 分级、6 维吸筹、防守判定、家族拥挤 |
| `theme.py` / `industry.py` | 家族聚类 / 行业板块视角 |
| `persistence.py` | `node2_sector_trends` 读写（`lane_hint` 主语义） |
| `output.py` / `diagnostics.py` | `candidate_universe` / 观察清单 / 降级留痕 |
| `routing.py` | `derive_labels`：风险、车道提示、tier |
| `constants.py` | 词表、常量、共享纯函数 |

**职责**: 板块特征供给（4 维截面百分位强度 + 连续行情相位 + 风险/车道标签 + 诊断）；**不产硬桶、不做候选截断**。分组、短名单与 A6 词表由 Node 6 在同一 release 内融合。

**输入**: `MarketContext`（today_change→弱市检测）、板块 K 线/注册表/THS 热度、可选 `HoldingsContext`（持仓板块兜底追踪，不参与截面排名）  
**输出**: `SectorContext`（`schema_version="node2.v2"`）

### 3.1 核心 Schema 字段

**SectorContext（node2.v2）**:
- `schema_version`: 固定 `"node2.v2"`
- `features`: list[SectorDetail] 全量特征行（不截断、不分桶）
- `candidate_universe`: 高召回候选 code（≥20 根有效 K 线 + `lifecycle.data_status=ok`；
  **不施加** strength/lane/吸筹阈值，按 code 升序）
- `diagnostics`: `Node2Diagnostics` — `launch_watch`（全部 launch 相位逐条留痕）/
  `accumulation_watch`（吸筹 Top16）/ `near_miss`（0.21≤分<0.30，Top10）/
  `top_by_strength`（Top5）/ `phase_data_quality` / `degradation_notes`（**只观察**）
- `phase_lookup`: 板块名→`LifecycleInfo` 原始字典（供 Node 6 回填年龄）
- `industry_top`: 行业板块 Top 10（881xxx 宇宙，独立于概念板块）
- `theme_families`: 题材家族（K 线聚类：最近 60 日**残差**收益相关，剔除截面市场因子 +
  complete linkage@0.65；≥10 成员的大簇在 0.88 下二级切分。`GOT_FAMILY_CLUSTER_BASIS/WINDOW/SPLIT*` 可调）
- `strength_lookup`: dict[板块名→强度分]（全量 analyzed，供 Node 6 升格/持仓回填）
- `holdings_sectors` / `holdings_coverage`: 持仓诉求板块兜底追踪（不参与主线/埋伏分类）
- `market_direction` / `confidence_level` / `status` / `data_quality`

**SectorDetail（特征行）**:
`code` / `name` / `strength_score(0-100 技术强度，非最终 composite)` / `indicators{}` /
`lifecycle{phase, continuous_phase, anchor_date, phase_age, time_weight, data_status, ...}` /
`risk`（normal/cooling/exhausted/defensive，**描述标签**）/
`lane_hint`（mainline/launch/ambush/cooling/exhausted/defensive/neutral，**仅描述，不构成候选资格**）/
`tier_hint`（S/A/B）/ `is_defensive` / `today_change` / `rrg` / `overheat_severity` /
`momentum_state` / `rs_mom_decay_2d` / `break_signals{}` / `strength_trajectory[]` 等。

> v1 的 `active_mainline`/`exhausted_mainline`/`ambush`/`near_miss_ambush`/`defensive_rotation`/`cooling_down`/`top_by_score`/`early_watch`/`launch_watch`/`accumulation_watch` 十个硬桶，以及 `SectorDetail.state/lane/tier/mainline_quality/recommended_action/entry_role` 等字段均已删除。历史 v1 `sector.json` 由 `node2/legacy_v1.sector_context_from_v1()` 只读投影，`archive.load_daily_contexts` 与选股读档自动转换。

### 3.2 评分体系（4 维截面百分位）

| 维度 | 权重 | 原始指标 |
|------|------|---------|
| 价格动量 | 0.30 | 5 日涨幅 |
| 换手扩张 | 0.25 | 5d 均量/20d 均量 |
| 相对强度 | 0.25 | 20 日涨幅 |
| 宽度健康 | 0.20 | 上涨家数/(上涨+下跌) |

原始值 → 截面百分位排名(0-1) → 加权和×100 = strength_score(0-100)  
THS 热榜加分: Top10 +5, Top20 +3, Top30 +1

### 3.3 RRG 相对旋转图

- RS-Ratio: strength_score 的截面百分位（3 日 EMA, α=0.5）
- RS-Momentum: 3-5 日强度轨迹斜率，归一化 [0,1]
- 四象限: Leading(≥0.5,≥0.5) / Improving / Weakening / Lagging
- 阈值: 0.5/0.5

### 3.4 连续行情相位状态机（`src/got/sector_lifecycle.py`）

**五个行情相位**（行情年龄，不等于交易状态）：

| 相位 | 年龄 | 权重（只在 Node 6 composite 计一次） |
|---|---|---|
| `dormant` | 未开段 | 1.00 |
| `launch` | 1–3 日 | 1.00 |
| `expansion` | 4–10 日 | `1.00 − 0.02×(age−4)` |
| `mature` | ≥11 日（无硬死线） | `max(0.50, 0.85 − 0.03×(age−11))` |
| `decline` | 硬破位或连续 3 个真实弱观测 | 0.50（仅诊断排序，禁止新开仓） |

- 锚点 = 趋势启动日，跨旧 state（ambush→active_mainline→cooling）继承；日内 RRG 变化只改**风险状态**，不改相位。
- 启动条件 **P1**：`above_ma20 ∧ high20_dist ∈ [−10%, −5%] ∧ r5 ∈ [2%, 5%] ∧ vol20_pct ≥ 0.70`（`vol20` = 20 日收益 std 的当日截面分位）。P1 **未通过 BH-FDR**（t=2.64、p=0.0082、检验族 N=318、临界 p=0.0077），只作结构相位供给/回调兜底，**不作 alpha 声明**。
- decline 后需 ≥2 个观测日才允许重新启动；缺 bar 只推进日历年龄，不推进确认计数。
- `LifecycleInfo.phase` 做一层下游适配：`launch→launch`、`expansion→acceleration`、`mature→mature`、`decline→mature_exhausted`、`dormant→None`。
- **`GOT_NODE2_LIFECYCLE` 开关与 legacy 状态机已删除**（2026-11-16）。相位机是唯一路径；`_apply_lifecycle_state_machine` 仅把相位 + 当日风险证据映射成内部 route_state，再经 `derive_labels` 落 `risk`/`lane_hint`/`tier_hint`，不产生任何列表/桶。

### 3.5 9 维过热检测

- D1-D6（背离型，需 price_near_peak 在 60 日高点的 10% 内）:
  D1: MACD 背离，D2: 量能背离，D3: 宽度极端，D4: 换手极端，D5: A/D 分配，D6: 量能停滞
- D7-D9（高潮型，无前提条件）:
  D7: 龙头极端，D8: 主线疲劳，D9: 成分股追涨
- severity >0.5=exhausted，>0.3=warning

### 3.6 6 维低位吸筹评分（`accumulation_score`）

> v2 起该分数是**特征/观察量**，不是路由或候选门槛：只写入 `indicators["accumulation_score"]`，
> 并在 `lane_hint="ambush"` 时表达「dormant + 吸筹达标」。Node 6 埋伏通道仍独立执行 G1–G4 闸门；
> 选股埋伏道（G-A1~G-A4）再消费 `lane_hint`。

| 维度 | 权重 | 逻辑 |
|------|------|------|
| RS-Ratio(低) | 0.20 | 越低→分越高 |
| RS-Momentum | 0.15 | >0.3 给分，>0.65 半分，1.0 满分 |
| 转向检测 | 0.15 | momentum 从下方穿越 0.5（1 天=1.0，2 天=0.7，3 天=0.4） |
| 吸筹确认 | 0.25 | 布林收窄+A/D 线+VCV+试探（4 子维加权） |
| 仓位位置 | 0.15 | 低价+高量=吸筹 |
| 强度上限 | 0.10 | 强度越低→上涨空间越大 |

- 冷启动惩罚: 轨迹<5 天→线性渐入 `len/5.0`
- 方向惩罚: 近 3 日累计跌幅每 1%→总分×0.9（下限 0.3）
- 斜率约束: 3+ 天单调递减→额外惩罚（0.8/0.6/0.4）
- 标注阈值: `ACCUMULATION_WATCH_FLOOR=0.30`（`lane_hint=ambush`）；近失 `0.21≤分<0.30` 落 `diagnostics.near_miss`；Top16 落 `accumulation_watch`。**均不截断候选**。

### 3.7 噪声过滤（222 条精确集合 + 语义模式）

- `_NOISE_BOARD_EXACT`: 222 条（7 族: 统计指数/行情事件/财务标签/机构持仓/风格市值/公司动作/ST 杂项）
- `_is_noise_pattern()`: 统计后缀（主板/创业/科创+总值/流通等），事件前缀（昨日/近期/最近/历史/即将/连续/预计），TDX 前缀
- 不设白名单——新产业概念自动发现

### 3.8 主线家族（FAMILY_KEYWORDS, 12 族）

AI 硬件/AI 软件/机器人/智能驾驶/新能源/医药/金融/周期资源/军工/消费/华为生态/前沿科技

### 3.9 板块发现（4 通道）

1. 日涨幅 Top30+ 跌幅 Top30
2. B-lite 累积动量（3d>0 ∧ 5d>0 ∧ 非暴跌 → Top20）
3. 注册表兜底
4. 时间线维护（前日可操作板块强制入，max 50）

### 3.10 主线分级（S/A/B）

政策支持+3，家族成员≥3+2，换手扩张>0.6+2，连续强势+1  
S≥5, A≥3, B<3 → `SectorDetail.tier_hint`（只对主线风险状态有意义；Node 6 `_build_groups_from_features` 取家族内最高 tier 作 `MainlineGroup.tier`）。

### 3.11 LLM 使用

**0 次**。2026-10-30 语义运行时收敛后 Node 2 不再调用 LLM；`reasoning` 由规则 `_fallback_reasoning` 生成。A6 语义粘合在 Node 6（§7.0）。

### 3.12 DataQuality 与诊断

- `data_quality.board_fetch_stats`（total/success/failed）、`effective_dimensions`（如 breadth 缺数）、`degradation_summary`。
- 板块获取失败 >30% → `confidence_level="low"`。
- 数据不足/无法进入 `candidate_universe` 的板块逐条写入 `diagnostics.degradation_notes`（**只留痕，不静默消失**）。

### 3.13 Node 6 消费契约（同 release）

- `_pre_rank_features`：池 = `candidate_universe` ∩ `features`（未给 universe 时回退 `lifecycle.data_status=="ok"`，再回退全量）；2026-11-18 起缺省主键 = `ma60_bias`（审计键 `c_ma60_bias`，原始值降序，`PRE_RANK_K=30`），不足 60 根/缺失的板块由旧 `strength_score` + `PRE_RANK_FACTORS`（`node2.constants` 消费契约）同日横截面**中点百分位** `(k+0.5)/n` 等权补足；`GOT_NODE2_MA60_RANKING=0` 完全回退旧融合。`lane_hint` **不参与池过滤**。
- `_build_groups_from_features`：候选 = `lane_hint in {mainline, launch}` + 贴高入口约束；分组键 `frame_group or _build_frame_group(name)`；`group_score=max(strength×time_weight)`；`tier=max(tier_hint)`；`mainline_quality=strong` 当 tier∈{S,A}；每家族最多 3 名成员；attack_power 五档裁剪 + 独立行情豁免（≥90 分且 ≥2 个 S/A，最多 2 组）。
- 短名单池 = `candidate_universe`（7 车道全进，`lane_hint` 不截断）；角色映射：`mainline`/`ambush`/`cooling` 各归其道，`exhausted`/`defensive`/`neutral`/`launch` → `watch`（只进 A6 语义聚合）。`launch` 自 2026-11-16 起降级观察（P1 未过 BH-FDR + 代理链前向无正超额），不进选股池/主线分组。A6 prompt 候选硬上限 `MAX_GLUE_CANDIDATES=40`。
- 选股直接消费 `features[].lane_hint` 作 `sector_type`（`mainline`/`launch`/`ambush`），并按 `candidate_universe` 与 Phase 2 `actionable_names` 过滤；v1 词表 `active_mainline` 已不再出现。

---

## 4. Node 3: 资金面分析

**文件**: `src/got/nodes/capital_analysis.py` (783 行) + `capital_flow_metrics.py` (325) + `capital_position.py` (678) + `board_constituents.py` (494) + `scripts/fetch_board_constituents.py` (382)

**职责**: 资金面的三轴产出 —— 流向（板块间净额结构）、位置（谁的钱在进出）、板块方位（类型 × 板块聚合）；评分链路仍是单维 `sector_flow`，位置轴与方位为纯证据层

| 轴 | 落地 | 是否进 `institutional_score` |
|---|---|---|
| 流向 | `capital_flow_metrics.compute_flow_block` → `evidence.sector_flow` | ✅（v2 基础分 + 主线加分） |
| 位置 | `capital_position.compute_position_block` → `evidence.position` | ❌（证据层，`GOT_NODE3_POSITION_ENABLED=0` 关闭） |
| 板块方位 | `board_constituents.rollup_positions` → `position.boards` | ❌（同上） |

**输入**: MarketContext + SectorContext  
**输出**: `CapitalContext`

### 4.1 3 维度评分

| 维度 | 权重 | 数据源 | 评分 |
|------|------|--------|------|
| 板块资金流 | 0.85 | akshare 概念+行业资金流（实时） | v2: 概念 Top20 均/200 亿×0.65 + 行业 Top10 均/100 亿×0.35 + 0.2×(宽度−0.5)（剔通道项）；v1 旧口径见 §4.2.1 |
| DDE | 0.35 | DdeFetcher（Playwright→东财） | total_net/1e11, clip(-1,1) |
| 北向实时 | 0.15 | akshare stock_hsgt_fund_min_em | cumulative/500000 + trend_bonus |

**豁免维度**: `northbound_realtime` 永久豁免（2024-08 起官方停披）
- 缺失北向→不降低 confidence_multiplier，不标记 fetch_failed
- 有效维度=2（板块流+DDE），confidence=available/2

> ⚠️ **2026-10-14 订正（本段为 0831 快照口径，已在两处失效，原文保留供追溯）**：
> ① **DDE 维度已摘除**（东财 push2 整域封锁），`DIMENSION_WEIGHTS` 现为 `sector_flow 0.85 + northbound_realtime 0.15`，计入分母的有效维度=**1**；
> ② **`confidence_multiplier` 字段已删除**（backlog §1.J 二 分侧裁决）——分母被推到 1 后取值恒为 1.0/0.0（`0.0` 只伴随 `status=failed` 整块降级），零决策消费者。降级语义现由 **`status` + `single_dimension`** 承载；旧 `capital.json` 里多出的该键经 Pydantic 缺省 `extra='ignore'` 静默忽略，读取历史归档不受影响。

**降级**: 缺失维度权重归一化；全 3 维失败→status="failed"，score=0

### 4.2 v2.1 多日扩展

- 板块资金流 3d/5d 日均（从归档读）
- DDE 累计 3d/5d + 连续正天数
- 主线一致性: 每条主线板块连续正流入天数
- 市场加速度: (5d 均/1d - 1)
- 主线加分: 百分位×一致性×0.02，上限 0.15
- 回退开关: `DISABLE_NODE3_MULTIDAY=true`

### 4.2.1 资金流结构指标（「流向」轴，2026-11-24）

**文件**: `src/got/capital_flow_metrics.py`（零 LLM、零 IO）。`_score_sector_flow` 不再自带列定位与净额排序，改为调用 `compute_flow_block(concept_df, industry_df)`。

`evidence.sector_flow` 新增字段：

| 字段 | 口径 |
|---|---|
| `sector_flow_metrics[name]` | `net` / `gross`(流入+流出) / `flow_ratio`(net/gross) / `participation`(流入/gross) / `per_stock`(net/家数) / `change_pct` / `divergence`(pct_rank(net)−pct_rank(涨跌幅)) / `source` |
| `market_flow` | `boards` / `breadth`(净流入板块占比) / `total_net` / `total_gross` / `net_to_gross` / `channels`(通道聚合项读数：两融/沪深股通当日净额与总量，**不计入** 板块总量与排名) |
| `channels_excluded` | 被剔除的通道聚合项（融资融券/沪深股通等），与 `src/got/board_filter.CAPITAL_CHANNEL_TERMS` 同源 |
| `score_v1` / `score_v2` / `score_basis` | 双版本基础分（未含 mainline bonus）；v2 = 剔通道 + 资金宽度微调，v1 = 旧口径（含通道、无宽度） |

- 通道项：`CAPITAL_CHANNEL_TERMS` 已从 `AggregatorNode` 类属性下沉到 `src/got/board_filter.py`，Node 3（打分/排名/`sector_flow_all`/3d/5d）与 Node 6（家族资金错位比对）共用一份名单。通道项**不进** `sector_flow_all`/`sector_flow_metrics`/`top_*`/`total_net`/`breadth`，但读数保留在 `market_flow.channels`——它们不是板块（家数 1652~3895 ≈ 全 A），而是「资金类型总量」（融资融券=杠杆盘、沪深股通=北向通道），与「板块方位」正交。
- `_fallback_reasoning` 两个方向分开报背离：正向只在 `net>0` 时才算「吸筹未涨」（净流出板的 +div 是「跌得多但流出较少」的相对位置差，非流入信号），负向报「价涨资金撤」；另报「资金类型净额」（两融/北向通道当日净进出）。
- 同名板块（概念/行业重复）按 `gross` 大者归并；两侧 `gross` 皆缺时按 `|net|` 大者。
- 列缺失（上游改版）时逐项降级为 `None`，不抛错阻断 Node 3；`breadth` 只需净额即可算。
- 回滚：`GOT_NODE3_FLOW_SCORE_V1=1` 恢复旧基础分（evidence 新字段保留）。选股 R2 侧回滚：`GOT_SCREENER_CAPITAL_RATIO=0`（板块内排名回退绝对净额）。

**开关一览（Node 3 相关）**

| 开关 | 缺省 | 作用 |
|---|---|---|
| `GOT_NODE3_FLOW_SCORE_V1` | `0` | `1` → 板块资金流基础分回旧口径（含通道、无资金宽度） |
| `DISABLE_NODE3_MULTIDAY` | 未设 | `true` → 停用 3d/5d 归档回读与加速度 |
| `GOT_NODE3_POSITION_ENABLED` | `1` | `0` → 关闭位置轴整块（杠杆/机构/游资/大宗） |
| `GOT_NODE6_CAPITAL_POSITION_IN_PROMPT` | `0` | `1` → 把「资金类型方位」注入 A6 prompt（默认不进，防 prompt 漂移） |
| `GOT_SCREENER_CAPITAL_RATIO` | `1` | `0` → 选股 R2 板块内排名回退绝对净额 |

### 4.2.2 资金位置轴（「谁的钱」，2026-11-24）

**文件**: `src/got/capital_position.py`（零 LLM）。`evidence.position` 按资金类型拆四类，全部为个股级净进出：

| 类型 | 数据源 | 字段 | 披露时点 |
|---|---|---|---|
| `leverage` 杠杆盘 | `ak.stock_margin_detail_sse/szse` | `net`(Δ融资余额)、`balance`、`buy` | T+1（滞后一日） |
| `institution` 机构 | `ak.stock_lhb_jgmmtj_em` | `net`/`buy`/`sell`/`buy_seats`/`sell_seats` | 当日（收盘后） |
| `hot_money` 游资 | 龙虎榜 − 机构 | `net`(=龙虎榜净买额−机构净买)、`lhb_net`、`reason_count` | 当日 |
| `block_trade` 大宗 | `ak.stock_dzjy_mrtj` | `amount`、`discount`(成交额加权折溢率)、`deals` | 当日 |

- 单位统一为 **亿**（两融/龙虎榜输入为元，大宗输入为万元）。`summary` 给四类合计（缺失类型为 `null` 而非 0）与 `stocks` 只数，`coverage` 给各类覆盖只数 + `fund_excluded`（剔除 ETF/LOF/转债，两融明细含 ~600 只基金标的）+ `truncated`。
- `hot_money` 只在龙虎榜与机构统计**同一交易日**时计算（异日返回 None，不跨日相减）。

#### 跨日契约（`alignment`，核心不变式）

两融是 T+1 披露，而板块净额是当日快照 —— 两者天生不同日，**不得并列对读**。因此 evidence 显式分层：

| 层 | 字段 | 日期 | 语义 |
|---|---|---|---|
| 位置层 | `leverage.balance`（收盘存量）、`leverage.net`（当日增量） | `position_date` = 上一交易日 | `board_flow_date` 开盘时的杠杆**起点** |
| 流量层 | `institution` / `hot_money` / `block_trade` | `flow_dates[类型]`；同日时 `flow_layer_date` | 各类型**当日**成交口径流量 |
| 板块流向 | `sector_flow.market_flow` | `board_flow_date`（运行日） | 板块净额 |

`alignment` 落 `{position_date, board_flow_date, flow_dates, flow_layer_date, lag_trading_days, flow_lag_trading_days, comparable_layers, rule}`，`rule` 明文禁止位置层与流向层相减/相加。

- 日期**从数据取**而非假定运行日：efinance 龙虎榜只返回「最近一次披露」的榜单（读 `上榜日期` 列取最大）；机构/大宗当日取空自动回落上一交易日，并逐类型记录实际 `as_of` —— 避免把 T-1 的流量贴上 T 的标签。
- `positions.leverage`：杠杆存量方位（`total_balance` + `top[20]` 含 `share`），按融资余额降序，**不受 `MAX_STOCKS=120` 截断影响**（先算再截断个股明细）。
- 实测 2026-11-25 运行：`position_date=11-24`、`board_flow_date=11-25`、`flow_layer_date=11-24`（11-25 机构/大宗未披露，已回落）、`lag_trading_days=1`、`flow_lag_trading_days=1`；融资余额合计 **19790.53 亿**（≈1.98 万亿，量级核对通过），11-24 杠杆增量 +14.35 亿。
- 板块方位实测（industry 487 板 + concept 部分并入 ≈ 442 板 / 5519 股）：两融个股覆盖率 **99.2%**（3509/3543）；`boards.exclusive` 杠杆存量合计 **8377.30 亿 ≤ 全市场 19790.53 亿**（加总不变式成立）；Top 行业板 `数字芯片设计` 52 只/937.0 亿、`银行Ⅱ` 40 只/597.3 亿、`证券Ⅱ` 48 只/1180.7 亿；concept 只进 `boards.overlapping` 供家族命中。

- 落盘上限 `MAX_STOCKS=120`：**先保所有有机构/游资/大宗读数的票**（数十只），剩余额度按活跃度补两融-only 票——否则按活跃度截断会把稀缺类型挤掉。

#### 个股→板块成分表（一次性导入，`src/got/board_constituents.py`）

自动源全部不可用（东财 `stock_board_industry_cons_em` 走 push2 被封、本版 akshare 无 THS 成分接口、`get_board_constituents()` 只返回板块列表不含成员），改为**人工导入一次、本地缓存复用**：

| 项 | 约定 |
|---|---|
| 首选路径 | `data/board_constituents/` **目录下所有 `*.csv`/`*.json` 自动发现并合并**（跳过 `.progress_*` 等隐藏文件）；无任何东财 CSV 时才用 `data/_tdx_block_gn.csv` 兜底 |
| 必需列 | 板块名 + 股票代码（中英文列名模糊匹配） |
| 可选列 | `板块类型`（概念/行业）、`股票名称` |
| 类型兜底 | 无类型列时按文件名判型：`industry_*.csv`/`*行业*` → industry，`concept_*.csv`/`*概念*` → concept |
| 有效期 | 无过期机制，仅 `stale_days > 30` 告警（板块归属漂移慢） |
| 过滤 | 非 A 股代码段（B 股 200/900、板块指数 880/399）跳过；`is_noise_board` 噪声板（昨日涨停/ST板块…）与**指数/上市属性板**、**风格/因子/持仓标签板**跳过（判定分层：显式名单 `AH股/B股/含H股/MSCI中国…`；指数名模式 `^(上证|深证|中证|沪深|创业板|科创|国证|央视)\d{2,4}R?$` 覆盖 `深证100R`/`沪深300`；后缀 `成份|成分|_` 覆盖 `创业成份`/`上证50_`；风格后缀 `风格|股|成长|价值|新高|新低|重仓|持股|标的|预增…` 与市值模式 `^(大盘|中盘|小盘)(成长|价值)$` 覆盖 `科技风格`/`高成长股`/`百日新高`/`证金持股`/`大盘成长`）；均计数进 `meta.skipped_non_a` / `meta.skipped_noise_boards` |
| 行业层级 | 东财行业分 I/II/III（`银行` 与 `银行Ⅱ` 成员相同）→ **每股只保留一个行业板，优先级 Ⅱ > Ⅰ > Ⅲ**（Ⅲ 只有 4-6 只成分，聚合后全是小样本噪声；Ⅰ 过粗且与 Ⅱ 成员重复），同层级再按名称长度兜底；`meta.industry_hierarchy_trimmed` 记录被裁股数；不变式：`exclusive` 桶杠杆存量合计 ≤ 全市场合计 |
| 校验 | `python -m src.got.board_constituents`（缺省按目录自动发现；只读：行/股票/板块/类型分布 + 源文件列表 + 样本） |
| 获取 | `python scripts/fetch_board_constituents.py --kinds industry,concept`（东财 push2，多主机退避重试 + 逐板块增量落盘 + 断点续抓；实测 push2 是**时通时断**非硬封锁，`b:BKxxxx` 成分端点稳定可用） |
| 手动兜底 | `--urls` 打印浏览器可用 URL（板块列表 `fs=m:90+t:2/t:3`、成分 `fs=b:BKxxxx`）；浏览器存下的响应放同目录 → `--from-saved <dir>` 解析 |

聚合语义（`position.boards`）：

| 桶 | 类型 | 能否加总 |
|---|---|---|
| `boards.exclusive` | `industry`（一股一行业） | ✅ 金额直接加总 |
| `boards.overlapping` | `concept` / `unknown`（一股多板） | ❌ 会重复计数，标 `overlapping=True`，只用于排序/命中 |

无表时 `boards=null`、`board_mapping=unavailable`，Node 3 照常运行（已验证），板块归属仍可由 Phase 2 用候选/持仓 `sector` join 兜底。
- 纯证据层：**不进** `institutional_score`；`GOT_NODE3_POSITION_ENABLED=0` 关闭整轴，任一源失败只降级该类型。

#### Node 6 消费视图（2026-11-25 接线）

`AggregatorNode._build_capital_position_context(capital)` 把 `evidence.position` 压成紧凑视图，写入 `UnifiedContext.capital_position`：

| 字段 | 内容 |
|---|---|
| `position_date` / `board_flow_date` / `lag_trading_days` | 原样透出跨日契约，避免下游相减 |
| `summary` | 四类合计（缺失类型为 null） |
| `boards_exclusive[8]` | 行业板（可加总）按活跃度降序 |
| `boards_overlapping[5]` | 概念板（会重复计数） |
| `stocks[8]` | 个股按 `activity`=Σ\|四类读数\| 降序，含 `activity` 字段便于核对排序 |
| `coverage` / `note` | 覆盖与「禁止相减 / overlapping 不可加总」提示 |

- **零决策改动**：不进 regime、不进评分、不进仓位；只让 Node 6 归档与 Phase 2 不必回拆 `capital.evidence.position`。
- A6 prompt 可选块：`GOT_NODE6_CAPITAL_POSITION_IN_PROMPT=1`（默认 0）时把 `boards_exclusive` 前 5 条注入 glue prompt，并附「与板块净额不同日、不可相减」提示；默认关闭以免静默改变 LLM 输入。

### 4.3 LLM 使用

**零 LLM 调用**（2026-11-25 现状）。`run()` 的 reasoning 由规则函数 `_fallback_reasoning` 生成，包含：机构态度、板块资金流 Top、市场资金宽度、双向资金-价格背离、通道净额、杠杆位置/增量、资金类型合计与滞后提示。历史文档的「1 次调用」已失效。

### 4.4 DataQuality

追踪 3 维度可用性，缺失→权重归一化+confidence 下调

---

## 5. Node 4: 消息面分析

**文件**: `src/got/nodes/news_analysis.py` (2,110 行)

**职责**: 7 源推送型采集 + 两段式粗筛（flat / cluster）+ 事件提取/概念/风险 + 事件生命周期追踪

**输入**: 无（并行采集）  
**输出**: `NewsContext`

### 5.1 7 源推送型采集（news_feeds.py, 922 行）

| 源 | 函数 | 覆盖 |
|----|------|------|
| S1 新浪 | fetch_sina_news() | 4 栏目，21+ 小时归档 |
| S2 财联社 | fetch_cls_telegraph() | A 股核心快讯，签名 API |
| S3 华尔街见闻 | fetch_wallstreetcn_news() | 全球宏观 |
| S4 东财快讯 | fetch_eastmoney_kuaixun() | 国内媒体聚合 |
| S5 NewsNow | fetch_newsnow_hot() | 8 平台热榜（微博/百度/知乎/澎湃/头条/CLS/抖音/B 站） |
| S6 NGA | fetch_nga_forum_news() | 散户讨论（早期信号） |
| S7 同花顺 | fetch_ths_hot_topics() | 投资者关注 |

**权重**: 来源(30%) + 时效(25%) + 热度关键词(20%) + 跨源确认(25%)  
**去重**: SequenceMatcher ≥ 0.45  
**上限**: MAX_MERGED_NEWS = 150  
**NGA 保底**: ≥5 条 NGA 进入 Top150

### 5.2 LLM 调用（4 次，串行）

| 调用 | temp | max_tokens | 用途 |
|------|------|------------|------|
| 事件提取 | 0.2 | 4000 | 结构化事件（type/impact/sentiment/affected_sectors/stocks） |
| 概念发现 | 0.5 | 800 | 发现新投资概念 |
| 风险总结 | 0.3 | 300 | 3-5 个不确定性因素 |
| 推理 | 0.3 | 400 | 最终分析报告 |

### 5.3 事件生命周期状态机

```
emerging → fermenting → peak → fading → archived
```

- emerging: first_seen=今天，mention_count=1
- fermenting: mention_count≥3，span≥2 天
- peak: mention_count≥10，≥3 独立源，span≥3 天
- fading: last_seen<今天
- archived: last_seen<今天-7 天

### 5.4 原始新闻持久化（P1-1）

- → SQLite `node4_raw_news` 表
- 去重: 精确（normalized_title+source）→ 相似（bigram Jaccard≥0.45，同源，3 日窗口）
- 跨日发酵检测: appearance_count≥3 AND span≥2 天

### 5.5 历史上下文注入

加载 7 天事件历史→LLM prompt，支持跨日关联

### 5.6 DataQuality

追踪 7 源采集成功率，缺失源权重归一化

### 5.7 分层粗筛 cluster（2026-10-29 生产启用）

**文件**: `src/got/news_retrieval.py`（`news_analysis.py` 只替换粗筛入口，四阶段主链不变）

**动机**: 小时快照使单日候选达 1500+ 条，flat 单次粗筛把全部标题塞进一次 prompt（实测 1650 条 / 76.8k 字符），存在位置偏差且同题转载占满 12 条名额（10-28 flat：SK海力士×3、工业利润×2）。

**流程**（`read_news()`）:

1. `normalize_title` 完全同题归并（主行 URL > snippet > 时间较新 > 原顺序），附 `member_titles/sources/member_count`；
2. 标题 embedding（DashScope，复用 `glue_pipeline.embed_texts`，按日缓存 `data/got_daily/_cache/news_title_embed_YYYYMMDD.json`）cosine ≥0.78 连通分量；候选对用 normalized title 的 **character bigram 倒排**（实体 token×日龄桶实测漏 77% 高相似对）；
3. 日龄（今日/昨日/更早）×产业实体形态桶连续切片，`GOT_NEWS_READ_SHARD_SIZE=60`，不跨日龄；
4. 每片一次 LLM（≤20 候选，`importance 1-3 / freshness 0-2 / evidence_index`），并发 `GOT_NEWS_SHARD_CONCURRENCY=3`；
5. `merge_shard_candidates` 同簇/同主题去重 → MMR（`0.55×importance/3 + 0.25×freshness/2 + 0.20×source_quality − 0.60×主题相似度`，同 topic ≤3、同簇 ≤1）至 `GOT_NEWS_FINALIST_LIMIT=36`；
6. 终审一次 LLM（≤12，`merge_with` 仅接受同类目）→ 代表条目原始 dict + `news_cluster_id/member_titles/sources`。

**降级契约**: embedding 不可用 → bigram Jaccard 连通分量（`index_mode=jaccard_fallback`）；单片 LLM 失败 → 跳过该片（连续 3 片失败停止后续调用）；终审空响应/JSON 失败/全非法 ID → MMR 前 12；终审合法空数组 → 当日不产事件（不伪造结论）；归档失败不阻断。

**接入边界**: cluster 路径的 `extraction_pool = 终审 12 + 产业召回 ≤8`；概念发现/风险总结/`all_news_text`/`_apply_source_count`/`_save_events_to_db` 仍吃原始 `raw_news`。`GOT_NEWS_TITLE_SHORTLIST_ENABLED=false` 仍为最高优先级回滚（weight 前 50）。

**产物**: `news_retrieval_trace.json`（簇/片/候选/终审池/入选/失败/降级/耗时；`archive_daily_run` 原子替换白名单已搬运）。**开关**: `GOT_NEWS_READING_ARCH=flat|cluster`（代码缺省 flat，ECS 生产 `.env` 已设 cluster）；回滚设 flat。

**10-28 真库回放（同池 1650）**: flat 12 条/9 主题/3 冗余/4 次 LLM/18.6s；cluster 1199 簇/34 片/392 候选/36 终审/12 入选/12 主题/38 次 LLM/90.6s，归档 11 条事件 11/11 可回连。**10-29 生产**: 池 1089 → 861 簇/31 片/308 候选/36 终审/12 入选，Node 4 82.1s，`llm_failures=0`。

---

## 6. Node 5: 情绪面分析

**文件**: `src/got/nodes/sentiment_analysis.py` (1,455 行)

**职责**: 6 维置信度加权评分 + 反身性 5 阶段 + 情绪分歧度

**输入**: 无（并行采集）  
**输出**: `SentimentContext`

### 6.1 6 维置信度加权评分

| 维度 | 权重 | 置信度 | 数据源 |
|------|------|--------|--------|
| 东财评论 | 0.25 | 0.90 | 千股千评均分→[-1,1] |
| 市场宽度 | 0.15 | 0.85 | 涨跌比 60%+涨停比 40% |
| NGA 论坛 | 0.20 | 0.80 | 市场情绪已[-1,1] |
| 搜索舆情 | 0.15 | 0.70 | 关键词情感+否定检测 |
| 评论详情 | 0.10 | 0.60 | 参与意愿变化/30 |
| 时序动量 | 0.15 | 0.80 | EMA(5)偏差 |

缺失→权重重分配（归一化）

### 6.2 恐贪指数

`(sentiment_score + 1) / 2` → [0, 1]

### 6.3 反身性 5 阶段

| 阶段 | 条件 | 信号 | 置信度 |
|------|------|------|--------|
| euphoria | score>0.5 AND attention>0.75 | contrarian_sell | 0.7 |
| optimism | score>0.2 | trend_following | 0.5 |
| neutral | |score|≤0.2 | neutral | 0.3 |
| pessimism | score<-0.2 | trend_following | 0.5 |
| capitulation | score<-0.5 AND attention>0.5 | contrarian_buy | 0.7 |

### 6.4 阶段状态机（v2.1 跨日记忆）

- `stage_state`: current_stage, dwell_days, momentum_direction, stage_transitions(10d), contrarian_alert
- `persistence_regime`: AR(1) 自回归系数，>0.7=high_persistence（趋势态），<0.3=low_persistence（均值回归）
- 反向信号规则:
  1. 连续 3 天升温→contrarian_sell
  2. 连续 3 天降温→contrarian_buy
  3. euphoria>5 天→contrarian_sell
  4. capitulation>3 天→contrarian_buy
  5. 高频切换（10d≥5 次）→不触发反向

### 6.5 情绪分歧度

- 变异系数: std/|mean| of 综合得分
- 涨跌差: 上涨股均分-下跌股均分
- 反向信号: 分歧度<0.35 AND (mean>70 OR mean<30) → 一致看=反转信号

### 6.6 LLM 使用

1 次调用，temp=0.3，max_tokens=600，JSON 输出（reasoning+hot_topics）

### 6.7 DataQuality

追踪 6 维度可用性，缺失→权重重分配

---

## 7. Node 6: 聚合节点

**文件**: `src/got/nodes/aggregator.py` (6,889 行)

**职责**: 三层 GOT 架构（L0 全局环境 + L1 板块 mini-GOT + L1' 埋伏通道）+ 矛盾检测 + 跨节点时序共振

**输入**: 全部 5 个 context  
**输出**: `UnifiedContext`

### 7.0 A6 语义层（Node 6 内唯一语义调用）

**位置**：`AggregatorNode._agent_semantic_glue`，在 Node 6 收到五路 context 后、`_build_ambush_channel` 之前执行；不是独立节点/自主 Agent。

**输入**：Node 2 候选板块、Node 4 catalyst/major events、Node 3 `sector_flow_all_3d`、Node 5 情绪全局/热榜、可选上一版身份记忆；每项注册为 `EvidenceRef`（`ev_<sha256前16>`），prompt 附证据索引。

**输出**：`SemanticGlueResult` = relations / strengths / families + `narrative` / `concept_suggestions` / `key_risks` / `hot_topics` / `cross_sector_risks` / `evidence_ids`。

**校验**：board_code 必须在候选、relation 必须有 event_id、输出 evidence_ids 必须属于本步证据；伪造 ID → `S2_validate_failed`；空传播路径/无证据 → confidence ≤0.5。生产环境非 ok/degraded → Node 6 抛错。

**应用**：
- strengths → 替换 SectorIntel 四件套（技术/资金/消息/情绪/composite）。
- concepts/key_risks → 回填 `news_ctx` 并重算 Node 4 规则 reasoning；hot_topics → 回填 `sentiment_ctx`。
- relations → 仅改写 `llm_narrative/global_map` 的 `affected_sectors` 并 UPSERT `catalyst_events`；macro_rule、direction、major_events 不动。
- narrative → `UnifiedContext.reasoning`；cross_sector_risks → `UnifiedContext.key_risks`；relations → 内存 `semantic_relations` 供 Phase 2 选股。

**trace**：task_id `node6.semantic_glue`，prompt/raw response/证据/usage 落 `agent_steps.jsonl`；产物 `agent_glue.json`；reasoning.md 渲染关系证据表与共享语义产物。

### 7.1 L0: 全局环境研判（MarketRegime）

**规则决策树**:
- Node 1: ADX + 趋势分（±0.3 权重）
- Node 2: market_direction（普涨+0.3，普跌-0.3，分化 0）
- Node 3: institutional_score × 0.2
- Node 4: news_impact_score × 0.2
- Node 5: fear_greed（>0.7→+0.1，<0.3→-0.1）+ 阶段修正 + momentum×0.1

**regime 判定**: score>0.3=bull，<-0.3=bear，else=transition  
**risk_budget**: bull [0.6-0.8]，bear [0.3-0.5]，transition [0.4-0.6]  
**状态追踪**: dwell_days, previous_regime, transition_count, transition_pending, pinned_days, transition_events, regime_switch_exempt（v2.1 + §7.1 振荡修复 2026-09-26：连续情形 3 钉住 `pinned_days≥3` 当日直接确认 raw 脱钉并标 `regime_switch_exempt=True`；`transition_count` 改统日期区间窗口（含当日）内确认切换事件数，旧归档把输出 diff 迁移种子播种进列表续记；回滚 `DISABLE_REGIME_OSCILLATION_FIX=true`，详见 docs/got/backlog.md §7.1）

### 7.2 L1: 板块 mini-GOT（4 维交叉验证）

> **node2.v2 接入**：Node 6 不再读 Node 2 的硬桶。`_build_groups_from_features` 从 `features` 重建主线组，`_pre_rank_features` 产出 `PRE_RANK_K=30` 短名单；A6 prompt 候选上限 `MAX_GLUE_CANDIDATES=40`。详见 §3.13。

- tech_score（来自 Node 2 `strength_score`）
- capital_check: aligned/divergent/neutral → ±10/-15
- news_check: 分级（high/medium/low × source_count × global × fading × generic）→ ±20/-24
- sentiment_check: high +5，low -5（埋伏除外）
- 生命周期: launch/acceleration +8，late_stage/exhausted -15
- 分类: Top-N(12)=actionable，其余=caution，硬性排除: composite<40 或 late+divergent

### 7.3 L1': 埋伏通道（与 L1 平行）

**4 层闸门（其中 G2 注意力闸 / G3 因无数据源未启用）**:
1. ★★★利空催化剂否决（不可逆）
2. 防买顶: 热榜≥3 只 OR 催化剂出现≥5 天（G2 已发酵子闸活 / 注意力子闸依赖 hot_sectors 恒空 ⇒ 结构性不可达）
3. 拥挤黑名单: 精确名称匹配（G3，依赖 hot_sectors 恒空 ⇒ 结构性不可达）
4. 吸筹确认（3 档）:
   - 强: ≥3 连续正流入+今天正
   - 中: 3d 均正+今天正
   - 弱: 仅今天正
   - 缺失: 数据不可用→蓄水池观察

**B 公式催化剂排序**:  
主催化分 = 影响权重 × 临近系数 × 置信度 + 冗余加成（封顶+40%）

### 7.4 蓄水池系统

- 跨日合并（前日结转+新入）
- 过期: RESERVOIR_EXPIRY_DAYS=10
- 容量上限: RESERVOIR_MAX_SIZE=15（最旧优先驱逐）
- 升格: 驻留≥RESERVOIR_PROMOTION_MIN_DAYS=2 + 合格催化剂 + 强度回升→重走闸门

### 7.5 Agent 提名（Decision 21）

- 仅被吸筹闸拦截的候选
- 单次批量 LLM 调用
- AMBUSH_NOMINATION_MAX=2
- AMBUSH_NOMINATION_MIN_CONFIDENCE=0.6
- 催化剂分数折扣: AMBUSH_NOMINATION_MULTIPLIER=0.6

### 7.6 5 类矛盾检测

1. regime_vs_sectors: bear + ≥3 actionable → medium
2. sector_capital_mainline_mismatch: 资金 Top 板块家族排名≥2 → high
3. tech_composite_rank_divergence: tech vs composite 排名差≥3 → medium
4. capital_vs_sentiment: institutional≥0.6 但 fear_greed∈[0.3,0.6] → medium
5. regime_fresh_switch: dwell<2 → low

### 7.7 T3 矛盾仲裁

- 仅 medium/high，最多 3 个
- 串行 LLM（非并行），各 3 次重试
- 输出: upgrade/downgrade/keep + confidence
- 置信度门槛: <0.6→忽略
- regime dwell<2→跳过仲裁

### 7.8 EMA 基线

- regime_score 随时间追踪（bull=0.5，transition=0，bear=-0.5）
- EMA_ALPHA=0.3，冷启动预热 5 日
- Z-score 检测 sudden_trend_flip: critical>3.0（预热 5.0），high>2.0（预热 3.5）

### 7.9 跨节点时序共振信号（4 模式）

1. bull_confirmation: regime=bull + dwell≤2 + 资金加速度>0.15
2. sentiment_top: contrarian_alert + 降温 + 资金撤退
3. catalyst_confirmation: 3 日回报>5% + 一致性天数≥3
4. range_reversal: transition_count≥5 + 低持久性

### 7.10 LLM 使用

典型 1 次固定 + 条件性调用（全部经 run runtime，`task_id` 见括号）:
- `node6.semantic_glue`: A6 语义粘合，1 次，temp=0，max=16000（GLUE_MAX_TOKENS）
- `node6.news_override`: 条件性 1 次（政策事件覆盖），temp=0.2，max=300
- `node6.t3_arbitrate`: ≤3 次串行（仅 medium/high 矛盾），temp=0.3，max=300
- `node6.nominate`: 条件性 1 次（仅被吸筹闸拦截的候选），temp=0.2，max=400
- 已删除：`got_node6_refine`（原 `_llm_refine_sectors`）

### 7.11 DataQuality

追踪 5 节点输入完整度，缺失维度不参与矛盾检测

---

## 8. 催化剂系统

### 8.1 日历构建（catalyst_calendar.py, 1,803 行）

**事件源**:
- 结构化: 财报（akshare stock_yjyg_em）+ 宏观规则（PMI/CPI/社融/LPR）+ 全球映射（13 组）
- LLM 叙事: 从 Node 4 新闻提取前瞻性催化剂

**刷新节奏**:
- 全量重建: 每 5 交易日（CATALYST_FULL_REFRESH_INTERVAL）
- 增量: 其余日（加载 DB 活跃事件+1 日新闻窗口）

**D1-D4 守卫**:

| 守卫 | 名称 | 逻辑 |
|------|------|------|
| D1 | 回声检测 | title 与 source_news Jaccard≥0.7 或 子串包含 → 丢弃 |
| D2 | 周末守卫 | event_date.weekday()≥5 → 丢弃 |
| D3 | 时态守卫 | 来源含过去标记但标题无未来标记 → 丢弃 |
| D4 | 实体一致性 | 标题中"头衔+人名"在 source_news 找不到 → 幻觉 → 丢弃 |

**过去标记**: 已完成/已落地/涨超/暴增/暴涨/重挫/大跌/早盘/收盘/完成/落地  
**未来标记**: 将/即将/预计/定于/计划/下周/待/有望/拟

**T5 事件→板块语义对齐**:
- LLM 批量映射叙事/全球事件→板块宇宙（≤150 个）
- 一次调用产出多板块扇出（affected_sectors 字段）
- 影子模式: SECTOR_ALIGN_SHADOW=true（默认）

**T2 叙事校验者**:
- 反 Sycophancy 批判角色
- 4 项检查: 时态/方向/板块映射/证据支撑
- 批处理一次调用
- 影子模式: NARRATIVE_CRITIC_SHADOW=true（默认，2 周）

**全局→A 股映射（13 组，v1.2）**:  
FOMC/CPI/PCE/NVIDIA/OpenAI/Google/Meta/Apple/Tesla/TSMC+ASML/Eli Lilly+Novo/Oil(OPEC)/Copper(LME)/Gold/SK Hynix+Samsung/SpaceX  
每组: keywords + sector 映射（正+负）+ impact_level + direction + category_tag

**宏观日历规则（4 月度事件）**:  
PMI（月末），CPI/PPI（月中 10 日），社融/M2（月中 13 日），LPR（20 日）

### 8.2 配置（catalyst_config.py, 808 行）

**关键常量**:

| 常量 | 值 | 用途 |
|------|------|------|
| CATALYST_WINDOW_DAYS | 14 | 前瞻窗口（日历日） |
| CATALYST_CONFIDENCE_GATE | 0.7 | 低于此→不参与评分 |
| CATALYST_FULL_REFRESH_INTERVAL | 5 | 全量重建间隔（交易日） |
| CATALYST_MAX_POOL_SIZE | 10 | 埋伏正式池上限 |
| RESERVOIR_EXPIRY_DAYS | 10 | 蓄水池过期（交易日） |
| RESERVOIR_PROMOTION_MIN_DAYS | 2 | 升格最低驻留 |
| RESERVOIR_MAX_SIZE | 15 | 蓄水池容量 |
| IMPACT_WEIGHT | {1:0.3, 2:0.6, 3:1.0} | 影响级别→权重 |
| ANTICIPATION_DECAY_NEAR | 0.6 | ≤2 交易日→衰减 |
| ANTICIPATION_DECAY_NORMAL | 1.0 | 3-10 交易日 |
| AMBUSH_NOMINATION_MAX | 2 | Agent 提名上限 |
| AMBUSH_NOMINATION_MIN_CONFIDENCE | 0.6 | 提名置信度门槛 |
| AMBUSH_NOMINATION_MULTIPLIER | 0.6 | 催化分数折扣 |

**影子模式开关**:

| 开关 | 环境变量 | 默认 | 用途 |
|------|---------|------|------|
| SECTOR_ALIGN_SHADOW | SECTOR_ALIGN_SHADOW | true | T5 影子（1 周） |
| NARRATIVE_CRITIC_SHADOW | NARRATIVE_CRITIC_SHADOW | true | T2 影子（2 周） |
| AGENT_STOCK_REVIEW_ENABLED | AGENT_STOCK_REVIEW_ENABLED | false | T1 Agent 终审 |
| AMBUSH_NOMINATION_DISABLED | AMBUSH_NOMINATION_DISABLED | "" | 应急回退开关 |
| DISABLE_REGIME_OSCILLATION_FIX | DISABLE_REGIME_OSCILLATION_FIX | "" | §7.1 应急回退：true 恢复旧行为（无迟滞豁免 + 输出 diff 计数）；开启期间不记事件，关闭后事件链从迁移种子重建 |

### 8.3 兑现追踪（catalyst_realization.py, 784 行）

**核心**: `CatalystRealizationTracker`
- register_event: 日历构建时注册到归档表
- check_and_record_realization: 每日运行，检测过期事件，计算 T+1/3/5 回报
- get_realization_stats: 按 event_type/source_type/category_tag 分组兑现率
- get_story_lifetimes: 故事寿命统计
- get_pead_analysis_report: PEAD 多窗口分析（均 T+1/3/5，最大窗口，一致率）

**板块名解析（3 层）**:
- L1: 精确反向映射（name→code from TDX_BOARD_REGISTRY）
- L2: normalize_sector_name + 别名变体 → 反向映射
- L3: difflib 模糊匹配（cutoff 0.68）

**三态 resolution**:
- NULL → 未检查
- "unresolvable" → 不可解析（3 层失败）
- 其他 → 已解决

**PEAD 方向逻辑**:
- positive: 回报>0→一致
- negative: 回报<0→一致
- binary: |回报|>1%→一致
- 3 窗口多数→"aligned"; 零匹配→"counter"; 否则→"neutral"

---

## 9. Phase 2: 统一决策节点

**文件**: `src/got/nodes/portfolio_decision.py` (6,215 行)

**职责**: 风险评估 + 统一打分 + 组合优化 + 轮动检测 + 埋伏退出信号

**输入**: UnifiedContext + 全部 5 个 node context  
**输出**: `PortfolioDecision`

### 9.1 5 步流水线

1. **风险评估**: 仓位上限/止损/板块限制
2. **统一打分**: 持仓+候选一起评（消除循环依赖）
3. **组合优化**: 规则分配（卖→预算→买 Top3）
4. **轮动检测+拥挤检查**
5. **规则推理**: 0 次 LLM 调用（2026-10-30 删除原 LLM 精炼，reasoning 纯规则）

### 9.2 Step 1 风险评估

**仓位上限**: 来自 Node 6 final_position_limit  
**回撤缩放**: 0-5% 无变，5-10%→75-100%，10-15%→50-75%，>15%→50%（下限 20%）  
**止损（按 regime）**: bear -5%，transition -7%，bull -10%  
**板块暴露限制**: base × regime_mult × role_mult × confidence × catalyst_coeff
- Regime: bull 1.0，transition 0.65，bear 0.35
- Role: mainline 1.0，ambush 0.55，cooling 0.3
- Catalyst 类型: drift 1.0，fade 0.7，binary 0.4
- Base: actionable 主线 0.40，caution 主线 0.12，actionable 埋伏 0.20，caution 埋伏 0.06

### 9.3 Step 2 统一打分（5 维）

资金面 15% + 消息面 15% + 板块强度 25% + 技术面（波段）25% + 风险因子 20%  
缺失维度→权重重分配

### 9.4 埋伏退出信号（P4, 6 种触发）

| 类型 | 退出触发 | exit_signal |
|------|---------|-------------|
| fade | 事件日次日 | fade_sell |
| drift | 事件后≥10 日+涨幅<2% | drift_exhausted |
| drift | 破 MA20 | drift_break_ma20 |
| drift | 持有>20 交易日 | drift_timeout |
| binary | 事件日>2 日未发生 | event_cancelled |
| 通用 | P&L<-7% | stop_loss |

### 9.5 仓位快照（P4）

- 买入时写入 ambush_position_snapshots 表
- 退出时更新 is_open=False + exit 字段
- 加载: is_open=True 的活跃快照

### 9.6 生命周期卖出信号

- mature_exhausted → 强制卖出
- overheat_severity > 0.7 → 卖出
- late_stage → 减仓 50%
- mature+day>30 → 减仓 50%
- launch/acceleration → 持有（"吃鱼身"）
- mature+PnL>10% → 减仓（锁利）

### 9.7 生命周期买入优先级

launch(≤10d):95，launch(>10d):85，acceleration:70，mature(<20d):40，mature:20，late_stage:5，exhausted:0  
+ 情绪动量: >0.15→+5，<-0.15→-10  
Final = 0.6×lifecycle_priority + 0.4×composite_score

### 9.8 轮动检测

- 老化持仓（late_stage/exhausted/mature>30d）→ 寻找 ambush/launch 替代
- 情绪动量择时: >0.15→加 launch，<-0.15→减 mature

### 9.9 家族拥挤

- ≥3 只同家族→高严重度警告
- 2 只→中警告
- 建议: 减到≤2

### 9.10 LLM 使用

1 次调用，temp=0.3，max_tokens=500，≤300 字推理

### 9.11 DataQuality

追踪 5 节点输入完整度，缺失→权重重分配

---

## 10. GOT 选股流水线

**文件**: `src/services/stock_screener.py` (4,241 行)

**入口**: `run_got_mode(got_date, top_n)`  
**消费**: `data/got_daily/YYYYMMDD/` 下 6 个节点 JSON

### 10.1 问财初筛 DDE 策略

**Universe 来源（v2）**：`sector_context.features` 中 `lane_hint∈{mainline,launch,ambush}` 且 ∈`candidate_universe`、并受 Phase 2 `actionable_names` 过滤；`sector_type` 直接取 `lane_hint`（不再有 `active_mainline` 词表）。

- 主线板块: `dde 大单净量>=0.5%`（≤2 只时放松至 0.3%）
- 埋伏板块: `近 5 日 DDE 累计>0`
- 概念→行业关键词映射（100+ 条）过滤"概念蹭热点"股

### 10.2 5 轮漏斗

| 轮次 | 逻辑 | 保留数 |
|------|------|--------|
| R0 | 去涨停（无法买入） | ~30-40 |
| R0b | ≥8% 涨幅软过滤（保底 5 只） | ~25-35 |
| R1 | 排除 `lane_hint=exhausted` 板块 + overheat_severity>0.5 排除（保底 5 只） | ~20-30 |
| R1.5 | 停滞过滤（4 死区: 3d 0-2%/5d -2~2%/12d 0-10%/15d 0-10%，≥2 窗口→排除） | ~15-25 |
| R2 | 资金面 Top 20（DDE 百分位+板块资金流百分位） | 20 |
| R3 | 波段技术 Top 15（8 维连续评分） | 15 |
| R4 | 风险 Top 6 主线 + ≤2 只保底(>35) | 8 |
| **P5** | **催化剂重排**（仅 ambush，confidence≥0.7） | 不变 |
| R5 | 板块分散（每板块最多 1 只）→Top N | 2-3 |
| **T1** | **Agent 终审**（默认关，只有否决权） | 不变 |

### 10.3 P5 催化剂关联度

- 个股级（earnings）→title 含股票代码→当事股置顶（score=100，direction=negative 跳过）
- 板块级（narrative/global/macro）→sector 匹配→score=confidence×impact×proximity×direction_coeff×50
- 仅 ambush 板块参与，主线保持原序

### 10.4 T1 Agent 终审

- 默认关闭: AGENT_STOCK_REVIEW_ENABLED=false
- 只有否决权: reject→降级移末位（不删除）
- 预算: AGENT_STOCK_REVIEW_MAX=2 次调用
- 串行+3 次重试

### 10.5 5 维评分权重

资金面 15% + 消息面 15% + 板块强度 25% + 技术面（波段）25% + 风险因子 20%

### 10.6 停滞校准标记

- _STAGNATION_CALIBRATION_DATE: "2026-06-17"
- _STAGNATION_SAMPLE_COUNT: 44
- TODO: 每 3 个月重新校准

---

## 11. 持久化与存储层

### 11.1 SQLite 表（8 张 GOT 相关）

| 表名 | 写入方 | 用途 | 状态 |
|------|--------|------|------|
| node2_sector_trends | Node 2 | 板块轨迹（`lane_hint` + 连续相位列 + RRG EMA + 强度/动量轨迹 JSON；`state` 停写、历史只读） | 活跃 |
| sector_frames | Node 2 | 主线框 | **已废除（2026-08-31）**，保留审计 |
| node4_events | Node 4 | 事件生命周期（emerging→archived，7 日自动归档） | 活跃 |
| catalyst_events | CatalystCalendar | 催化剂事件（event_id UPSERT，14 日窗口） | 活跃 |
| catalyst_refresh | CatalystCalendar | 刷新节奏（单行表，全量 5 日/增量其余） | 活跃 |
| ambush_position_snapshots | Phase 2（P4） | 埋伏仓位快照（买入+退出+复盘） | 活跃 |
| catalyst_realizations | P6 | 催化兑现归档（预期 vs 实际+PEAD+故事寿命） | 活跃 |
| node4_raw_news | Node 4 | 原始新闻（title 归一化+Jaccard 去重+跨日发酵） | 活跃 |

### 11.2 文件持久化

| 路径 | 写入方 | 内容 |
|------|--------|------|
| data/got_daily/YYYYMMDD/ | archive.py | 6 个节点 JSON + reasoning.md + meta.json + portfolio_decision.json + trading_recommendations.md |
| data/aggregator_contexts/previous_context_*.json | persistence.py | Node 6 跨日 UnifiedContext |
| data/aggregator_contexts/ema_baseline.json | persistence.py | EMA 基线（α=0.3，冷启动 5 日） |
| data/got_timeseries/monitoring.json | persistence.py | 生产监控（告警阈值） |

### 11.3 跨日记忆（v2.1）

- 资金流时序: load_capital_flow_series(days=5) → 板块+DDE 日序列
- Regime 状态机: load_previous_regime_state() → dwell_days/transition_count/pinned_days/transition_events
- 情绪阶段: load_previous_stage_state() → current_stage/dwell_days
- 情绪分数历史: load_sentiment_score_history(days=20) → AR(1) 计算
- 最大连续缺失: _MAX_CONSECUTIVE_MISSING=5（超过→序列降级为 None）

### 11.4 生产监控告警

| 指标 | 条件 | 严重度 |
|------|------|--------|
| flow_5d_non_null_rate | <0.8（冷启动保护:total_boards≥10） | 🔴 critical |
| regime_switch_count_20d | >8 | 🟡 warning |
| contrarian_alert_count_30d | >10 | 🟡 warning |
| cross_node_signals 30d | 全零 | 🟡 warning |
| last_successful_run | >3 交易日 | 🔴 critical |

---

## 12. 配置与开关

### 12.1 催化剂系统常量

见 §8.2 配置表

### 12.2 影子模式开关

见 §8.2 影子模式开关表

### 12.3 其他散落配置

**Node 2 常量**:
- AMBUSH_TRACK1_MAX: 16
- AMBUSH_TRACK2_TOP_K: 8
- AMBUSH_GATE_THRESHOLD: 0.30
- RESERVOIR_EXPIRY_DAYS: 10
- RESERVOIR_MAX_SIZE: 15

**Node 3 常量**:
- DISABLE_NODE3_MULTIDAY: false（回退开关）

**Node 6 常量**:
- EMA_ALPHA: 0.3
- EMA_COLD_START_DAYS: 5

**选股流水线常量**:
- _STAGNATION_CALIBRATION_DATE: "2026-06-17"
- _STAGNATION_SAMPLE_COUNT: 44

---

## 附录 A: LLM 调用总结

**典型每轮**: 6 次固定调用（另有条件性审查/仲裁/T1/T1-H 工具循环）

| 节点 | 次数 | temp | max_tokens | 用途 |
|------|------|------|------------|------|
| Node 1 | 0 | — | — | reasoning 规则生成 |
| Node 2 | 0 | — | — | reasoning 规则生成 |
| Node 3 | 0 | — | — | reasoning 规则生成 |
| Node 4 | 2 | 0.2 | 4000 | 标题粗筛 + 事件提取；概念/风险由 A6 回填（条件性 low rescue） |
| Node 5 | 1 | 0.3 | 600 | 情绪 reasoning（hot_topics 由 A6 回填） |
| Node 6 | 1+ | 0-0.3 | 300-16000 | A6 语义粘合固定 1 次；条件性 news override / T3 / nominate |
| Node 7 | 0 | — | — | 推理总结规则生成；条件性 sector verify / T1-H |
| 催化剂 | 2 | 0.2-0.3 | 2000-3000 | 叙事提取 + T2 校验；T5 对齐已删除 |
| T1 候选终审 | 条件性 | — | — | 有界工具循环（run_agent_loop） |
| T1-H 持仓审查 | 条件性 | — | — | 有界工具循环（run_agent_loop） |

---

## 附录 B: 关键常量速查

**Node 1**:
- 趋势阈值: ±0.3
- 仓位范围: [0.2, 1.5]
- 波动率目标: 0.15（年化）
- 波动率回看: 20 日
- 暴跌阈值: -3%
- 置信度下限: 0.05

**Node 2**:
- RRG 阈值: 0.5/0.5
- 埋伏门槛: 0.30
- Track1 上限: 16
- 冷启动惩罚: len/5.0
- 方向惩罚: 0.9^跌幅（下限 0.3）

**Node 3**:
- 豁免维度: northbound_realtime
- 主线加分上限: 0.15

**Node 4**:
- MAX_MERGED_NEWS: 150
- 去重阈值: 0.45
- 事件归档: 7 天

**Node 5**:
- 恐贪指数: (score+1)/2
- 分歧度反向: <0.35 AND (mean>70 OR mean<30)
- AR(1) 高持久: >0.7

**Node 6**:
- EMA_ALPHA: 0.3
- 冷启动预热: 5 日
- Z-score critical: >3.0（预热 5.0）
- Z-score high: >2.0（预热 3.5）

**催化剂**:
- CATALYST_WINDOW_DAYS: 14
- CATALYST_CONFIDENCE_GATE: 0.7
- RESERVOIR_EXPIRY_DAYS: 10
- RESERVOIR_MAX_SIZE: 15

**选股**:
- DDE 主线: ≥0.5%（放松 0.3%）
- 停滞校准: 2026-06-17

---

## 附录 C: 学术参考

- **Moreira & Muir 2017**: 波动率目标仓位
- **Freyberger et al. 2022 (NBER)**: 缺失维度权重重分配
- **Han et al. 2022**: AR(1) 情绪持久性
- **国金证券**: 情绪分歧度选股
- **清华**: 投资者情绪指数
- **fffinstill**: Fear & Greed Index 方法论
- **FINCON (NeurIPS 2024)**: Manager-Analyst 层级决策
- **RAPTOR (NeurIPS 2025)**: 组合构建是优化问题
- **Debate-or-Vote (NeurIPS 2025)**: 投票优于辩论
- **ThinkSum (ACL 2023)**: 概率聚合在 LLM 外部
- **ConsensAgent (ACL 2025)**: 反 Sycophancy
- **VOTING/ISP (2024)**: Surprising Popularity
- **Minervini 2016**: Relative Rotation Graph 四象限
- **Janssen 2020**: RS-Momentum 领先 RS-Ratio
- **Kang 2023**: MACD 背离渐进式
- **Hsu 2016**: 天量滞涨=分配信号
- **O'Neil**: Stall Day（高位放量滞涨=机构派发）
- **Liu & Wang 2017**: 跨节点时间线共振
- **PEAD 文献**: 催化剂兑现多窗口分析

---

**文档结束**
