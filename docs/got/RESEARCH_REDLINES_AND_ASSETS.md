# GOT 纯交易数据研究线：红线与可复用资产总纲（2026-12-06）

## 1. 适用范围与效力

本文是下一阶段（接入硬资金数据源，或重设计板块层宽召回 / LLM 语义判别）的**唯一前置约束**。新增研究计划与预注册必须先对照 §2、§3 自检；与 [`../AGENTS.md`](../AGENTS.md) 文档治理条款冲突时，以 AGENTS 为准。

本总纲只登记**已发生**的读数与工程事实；不带「假设」「待验证」结论。所有数字均可在文末出处复算，未落盘的读数单独标记。

## 2. 六条已证伪禁区

| 禁区 | 实测铁证 | 出处 | 终局裁决 |
|---|---|---|---|
| 个股纯量价/行为 Top-K 多头 | v5.1 Gate 1 **0/24**（F0=7 列、F1=9 列；原计划的 47 列是板块面板，不是个股特征）；v6 Phase 2 **48 组策略 Sharpe 全负**（−1.96 .. −0.20）；v7 A/C 正交 D10 年化 **−4.04% .. −14.24%**，Arm1 Top50/100 Sharpe amt65 −1.07..−0.90、amt130 −1.24..−1.01，Arm3 D10 rank=10 | [`plans/GOT_V5_1_HORIZON_SCAN_REPORT.md`](plans/GOT_V5_1_HORIZON_SCAN_REPORT.md)、`data/_replay/v6_intraday_1330_phase2.json`、[`plans/GOT_V7_FINAL_REPORT.md`](plans/GOT_V7_FINAL_REPORT.md) | 停止个股量价多头；路径 C |
| 窄孔径高召回漏斗 + 反向 vol_20d 召回器 | **Recall@50 1.92%、Lift 中位 1.00、119:57 输给 vol_20d（Lift 1.80）、剔除前 10 爆发日后 184 天均值 −1.30%**〔未落盘读数，引用前需复算〕。已落盘的反向证据：v6 `vol_20d` H15 是靠 **D1 负尾**（年化 54.47%）过 Gate 1，多头腿 D10 年化 +7.34% < 7.56% 门槛 | `data/_replay/v6_intraday_1330_phase1.json` | 停止反向召回器；D1 负尾不得冒充多头 |
| 板块技术面窄孔径截断与配额凑数 | ma60 Top30 对 `Y_high` top30 的 K30 召回约 14%；R 评分 `tie_rate=98.12%`（两数出自 v4 预注册 §Context 的汇总陈述）；72 因子 **1023 子集 0 过闸、OOS Δ 全负、BH q=1**；代码现状 `PRE_RANK_K=30`、`GOT_NODE6_CORE` 缺省 `v2`；A6 h5 −0.16pp / 胜率 48.4%〔未落盘读数〕 | [`archive/node2_node6/GOT_NODE6_V4_RECALL_PREREGISTRATION_20261201.md`](archive/node2_node6/GOT_NODE6_V4_RECALL_PREREGISTRATION_20261201.md)、[`archive/node2_node6/GOT_NODE2_FACTOR_CLUSTER_STATUS_20261129.md`](archive/node2_node6/GOT_NODE2_FACTOR_CLUSTER_STATUS_20261129.md)、`src/got/nodes/aggregator.py:146`、`src/got/node6/policy.py:33` | 停止在窄孔径内调技术因子/配额 |
| 板块去技术面召回（v4） | 第一轮 `Recall@Cap60` **9.52%** vs H1 50%；第二轮 H1 仍 FAIL **9.19%**；东财↔通达信映射日均约 **92.6 键/日**；96.4% 赢家首日无确认新闻〔未落盘读数〕 | [`archive/node2_node6/GOT_NODE6_V4_RECALL_REPORT_20261201.md`](archive/node2_node6/GOT_NODE6_V4_RECALL_REPORT_20261201.md)、[`archive/node2_node6/GOT_NODE6_V4_RECALL_REPORT_20261202.md`](archive/node2_node6/GOT_NODE6_V4_RECALL_REPORT_20261202.md) | 不执行 B/C；生产仍 v2 |
| 13:30 板块单日微观脉冲替换（M3 T3） | T3 与 ma60 Top10 重合 **15.15%**、零泄漏 `max|Δ|=0`、覆盖 100%，但风格切换日等容量替换 Recall **−3.69pp**（门禁 ≥+5pp） | [`plans/GOT_V7_5_SECTOR_MICRO_REPORT.md`](plans/GOT_V7_5_SECTOR_MICRO_REPORT.md) | Gate M3 FAIL；不接生产 |
| 滞后全市场宽度自动仓位（M1） | 三池 MDD 收窄 **8.84–20.13pp**，Arm3 Sharpe amt65 **−1.918** vs Arm0 **−1.135**，宏观切换 **13 次 > 12** | [`plans/GOT_V7_5_OVERLAY_REPORT.md`](plans/GOT_V7_5_OVERLAY_REPORT.md) | Gate M1+M2 FAIL；不接生产 |

## 3. 方法论与工程红线

### 3.1 2026 Locked OOS 已消耗

`2026-01-01..2026-11-09`（204 日）已被 v5.1 / v6 / v7 / v7.5 **消耗四次**。禁止在该窗口调参、搜阈值、重跑新公式；任何「在 2026 上再试一次」的请求都按数据窥探处理。新证据必须来自 fresh window（2026-11-09 之后 ≥60 日）或前瞻样本。

### 3.2 单向因果与 PIT

- 禁止拿 2026 测 2025（反向时间穿越）；训练/验证/测试切分必须保持时间单向。
- 离线回测禁止读 `block_gn.dat` 静态概念表；只用 `tdxhy.cfg` 稳定行业分类，或每日归档的 PIT 快照。静态概念表会把「今天的概念归属」灌回历史。

### 3.3 三类统计与工程错觉

1. **尾部裁剪错觉**：「去掉最差 10% 后均值转正」不等于选股有效；必须报告全样本与成本后净值。
2. **特征/门筛错觉**：禁止用 1D RankIC 去门筛条件交互特征；禁止用 D1 负尾冒充多头（v6 `vol_20d` 即为反例）。「$0.195\sigma$ 机械截尾」只是理论陈述，不配实验数字。
3. **LLM 宽表错觉**：禁止把 358 板块原始浮点宽表直接喂 LLM 并要求全量长文本 `strengths`。已发生的工程事实：第一轮 43 个生产日中 **31 日撞 `max_tokens=8000`**；输出被截断时的解析失败不构成「模型判断」。

## 4. 可复用资产 A：离线数据底座

| 资产 | 口径 / 读数 | 位置 |
|---|---|---|
| PIT XDXR 流通股本 | 当前日偏差 >5% **0 / 5,224**；PIT float 有效日占比 **98.04%**；研究截止日偏差 **47 / 5,222**，全部由 11-09 后股本事件解释 | [`plans/GOT_V6_DATA_PROBE_REPORT.md`](plans/GOT_V6_DATA_PROBE_REPORT.md)、`src/got/v6/xdxr.py` |
| 30m Parquet 全市场 | **5,222 / 5,225 只、474 有效日、99.98% 覆盖**；13:30 截断口径 | [`plans/GOT_V6_DATA_PROBE_REPORT.md`](plans/GOT_V6_DATA_PROBE_REPORT.md)、`src/got/v6/store.py` |
| 日线 / 复权缓存 | qfq VWAP、每日 1/99% winsorize、异常价格与收益过滤 | `src/got/v6/features.py`、`src/got/v6/nav.py` |
| 双时点资金流采集 | 13:25 / 15:35 双时点 + `_tail.csv` | `scripts/collect_daily_stock_flow.py` |
| 严格成分股构建器 | raw / ohlcv / 2024-2026 三件套 | `scripts/build_strict_constituent_{raw,ohlcv,2024_2026}.py` |

Parquet 与缓存在 `data/` 下被 `.gitignore` 忽略，**不入库**；复算需先重建缓存。研究截止日之后的股本事件不得回填到历史。

## 5. 可复用资产 B：回测引擎与回归单测

| 资产 | 说明 |
|---|---|
| 回测引擎 | `src/got/v6/nav.py`（确定性 NAV）、`src/got/v7/features.py`、`src/got/v7_5/portfolio.py`（分道组合与成本）、`src/got/v7_5/veto.py`（三维排雷） |
| 离线审计脚本 | `scripts/audit_v7_phase1_discovery.py`、`scripts/audit_v7_phase2_oos.py`、`scripts/audit_v7_5_overlay.py`、`scripts/audit_v7_5_sector_micro.py`、`scripts/audit_v6_intraday_1330.py` |
| 回归单测 | v6 **44** + v7 **45** + v7.5 **11** = **100**；资金流采集另有 41（双时点 19 + 单时点 22）。CHANGELOG 历史条目里的「41」是当时计数，不改写 |

这些测试只保证**口径与管道不变**（PIT 对齐、NAV 日历、截断、成本、排雷规则），不证明任何 alpha。任何新研究必须先让这 100 项保持绿，再谈新读数。

## 6. 可复用资产 C：有效模块与只读工具

### 6.1 三维排雷组件

权重：`vol_20d 0.50 / abn_turn_5_60 0.25 / negative_surge_ret_15d 0.25`。`max_ret_20d` 与 `vol_20d` 相关 **+0.860**，已删除（冗余且放大波动惩罚）。

### 6.2 Phase 3 残余价值（amt65-only）

| 口径 | 年化超额 | MDD（策略 vs 基准） | 折胜 |
|---|---:|---|---:|
| amt65 | **+2.31pp** | 25.24% vs 27.32% | 3/4 |
| amt130 | +2.06pp | 29.82% vs 31.53% | 2/4 |

严格双门禁下 amt65 + amt130 一并通过才算 no-go 解除；本线仍判 no-go（路径 C）。amt65-only 路径 B 需用户另行裁决，不得由研究脚本自行启用。

### 6.3 只读 13:30 风险雷达

`scripts/run_1330_risk_radar.py --date YYYY-MM-DD --symbols ...` 输出三合一面板；顶部硬编码 **M1+M2 FAIL / M3 FAIL**。实测耗时 18 秒（前序会话实测，本次未重跑）。只读、不接生产、不调参。

## 7. 板块层架构坐标

- **base77 基线**：OOS 召回 K=100 **50.1%**、K=150 **65.2%**（同孔径 ma60 为 37.4% / 50.3%）；固定 τ=0.5 时池宽 **128.5**、召回 **59.0%**（[`archive/node2_node6/GOT_NODE2_FACTOR_CLUSTER_STATUS_20261129.md`](archive/node2_node6/GOT_NODE2_FACTOR_CLUSTER_STATUS_20261129.md)）。同目录 [`GOT_NODE2_CAPACITY_REPORT_20261130.md`](archive/node2_node6/GOT_NODE2_CAPACITY_REPORT_20261130.md) 记 50.49% / 65.18%，两处四舍五入不同，两个都保留。
- **Node 2 供数 + 否决定位**：Node 2 只负责宽召回供数；top-K 精度归 Node 6。窄孔径（K=30）不是 Node 2 的能力上限。
- **Node 6 消费边界**：`family_cap=2`；`watch` 旁路不参与新买；先 `apply_vetoes` 后 `fold_to_cap`（`src/got/node6/policy.py:92`、`src/got/node6/output.py:17`、`src/got/node6/recall.py:9`）。

## 8. 已知遗留

1. **glue NameError 已修**（本提交序列第 1 笔）：`_build_glue_prompt` 内的资金方位块改为静态调用。服务器仍停在 11-12 基准、未同步。
2. **ECS 同步钩子自 11-12 起 6 次失败**（`PathNoWritePermission`，均在 `src/got/node2/constants.py`）。本轮 8 笔提交全程物理停用钩子、零上传；下次启用钩子会重试 48 个运行时文件。恢复钩子后不要再提交。
3. **`CLAUDE.md` 镜像行未提交**：与 `docs/AGENTS.md` 同一条 key 边界规则；索引中该文件 mode `120000`（symlink）而磁盘是普通文件，需负责人决定改回 symlink 还是提交类型翻转。
4. **未跟踪非研究文件未处理**：`zhihu_2026.json`、`zhihu_remaining.json`、`read/`、`.qoder/` 不在本次范围。
5. **`tests/test_node6_glue.py::TestGlueReplay0903` 仍按旧基线断言 24**：现行 node2.v2 契约在 0903 归档上产出 31 个候选（CHANGELOG 曾记「24→31」重钉，该测试漏改）。本轮未改该断言，属既有 stale 断言；跑套件时以 `env -u AGENT_SEMANTIC_GLUE_IN_REPLAY` 屏蔽 `.env` 的 replay 开关。
