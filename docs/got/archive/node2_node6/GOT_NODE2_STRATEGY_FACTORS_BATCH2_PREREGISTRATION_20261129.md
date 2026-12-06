# GOT Node 2 策略 skill 因子批 2 预注册（2026-11-29）

- 日期：2026-11-29
- 状态：**preregistered**（本文件先于任何计算结果落盘）
- 性质：offline / exploratory；不切生产、不改 `_pre_rank_features`、不写 DB/归档、不开 shadow
- 上游：
  - `GOT_NODE2_CHAN_STRUCTURE_FACTORS_REPORT_20261129.md`（批 1：结构因子 0/11、0/3）
  - `GOT_NODE2_FACTOR_CLUSTER_STATUS_20261129.md`（72 因子 0/1023）
- 触发：用户指出 skill 提示词不止缠论，要求从其余策略继续提取可计算因子。

## 0. 问题与边界

Skill 全集 17 个（`strategies/*.yaml`），按“能否只用板块日线 OHLCV 计算”分类：

**可计算（本批）**：`bull_trend`、`ma_golden_cross`、`volume_breakout`、`bottom_volume`、
`dragon_head` / `hot_theme` 中的相对强度部分。

**不可计算（本批跳过，不硬造）**：
`event_driven` / `expectation_repricing`（新闻语义）、`growth_quality`（财务）、
`emotion_cycle`（涨停家数/连板高度，板块缓存无此字段）、`dde_low_screener`（DDE 大单）、
`forum_hot_screener`（舆情）、`sector_leader`（个股龙头，非板块指数）、
`hot_theme` 的热榜部分。

本实验只回答：

> 6 个趋势/量能/相对强度因子，在冻结 `Y_high=U5 top30` 上
> 有没有单因子或预注册组合能超过 ma60？

**多重观察声明**：2026 OOS 已被 72 因子、25 因子、9 簇、缠论批 1 看过。
本批是同一 OOS 的**第 5 类观察**，即使过闸也只能算“候选”，必须换新鲜 OOS 才能谈转正。
因此本批过闸阈值比批 1 更严（q<0.05，见 §4）。

## 1. Target 与切分（与批 1 完全一致，不得改）

| 项 | 冻结值 |
|---|---|
| Target | `Y_high = 每日 U5 top30`，K=30 |
| 训练段 / fit / OOS | 356 / 351 / 199 日；OOS=2026-01-05～2026-11-02 |
| 数据 | `node2_single_ranking_dataset.npz` + `board_ohlcv_cache.json` |
| 缺失填充 | 日截面 rank pct 后填 0.5；按方向翻转 |
| ma60 锚点 | OOS precision@30 必须复现 **16.6834%** |

## 2. 6 个因子（先冻结定义，后写代码）

全部只用 bar `t` 及之前数据；滚动窗口均排除当日（除非明确写“当日”）。

| key | 方向 | 定义 | 来源 |
|---|---|---|---|
| `v_golden_cross` | +1 | 最近 5 日内 MA5 上穿 MA10，或 MA10 上穿 MA20：`term=(1-age/5)`，量能确认 `vol[t]>1.2×mean(vol[t-5:t])` 记 1.0 否则 0.5；`max(term_5x10×w, 0.6×term_10x20×w)` | `ma_golden_cross` |
| `v_ma_spread_mom5` | +1 | `(MA5/MA20-1)[t] - (MA5/MA20-1)[t-5]`，均线发散速度 | `bull_trend` |
| `v_breakout_quality` | +1 | 最近 6 日内 `close>max(high,20)shift(1)` 且 `vol>2×mean(vol,5)shift(1)`：`(1-age/5)×(0.5+0.5×close_pos)×(bias5<5%?1:0.5)`，取最大 | `volume_breakout` |
| `v_platform_compression` | +1 | `1 - range20/range60`，`range=(max(high)-min(low))/close`；越接近 1 平台越紧 | `volume_breakout` / `box_oscillation` |
| `v_bottom_volume` | +1 | 4 条件满足比例：20 日高→10 日低跌幅 ≤−10%；当日量 ≥2×前 5 日均量；收阳；低点不破 20 日低 | `bottom_volume` |
| `v_rs_mom5` | +1 | `mom5 - 当日截面均值(mom5)`，短周期相对强度 | `dragon_head` / `hot_theme` |

## 3. 预注册分析（只有这 4 项）

### A. 单因子（家族 C：6 个）

覆盖率（train/full）、训练段 rank IC vs U5（fit 351 日）、train/full/OOS precision@30、
OOS 相对 ma60 配对 Δ + block bootstrap CI95（block_len=5, n=2000, seed=42）+ BH q（家族 C）。

### B. 冗余诊断

训练段日截面 Spearman 与现有 47 因子逐日均值，报告每个新因子 `max|ρ|` 及对应旧因子。
只解释，不用于二次筛选。

### C. 主组合（家族 D）

入选（train-only）：`train_coverage ≥ 0.50` 且 `train_rank_ic_vs_u5 > 0`。
`strategy_composite = 入选因子等权 pct 均值`；`blend = 0.5×ma60 + 0.5×composite`。
入选为空 → 记 `no_eligible`，不改规则。

### D. 无选择对照

`blend_all = 0.5×ma60 + 0.5×mean(6 个 pct)`。

## 4. 过闸判定（比批 1 严：q<0.05）

```text
OOS Δ vs ma60 > 0
CI95 下界 > 0
BH q < 0.05
```

- 家族 C（6 单因子）与家族 D（composite / blend / blend_all）各自 BH；
- 因为同一 OOS 已多次观察，q<0.05 仍不构成转正证据，只算“新鲜 OOS 候选”。

## 5. 停止线

- 不调交叉窗口（5 日）、突破回看（20 日）、量能倍数（2×）、入选阈值（0.50 / IC>0）。
- 不做 2^6 子集搜索；不因“再试一个变体”继续在同一 OOS 上刷。
- 零生产改动。

## 6. 产物

- 脚本：`scripts/audit_node2_strategy_factors_batch2.py`
- JSON：`data/_replay/node2_strategy_factors_batch2.json`
- 报告：`docs/got/plans/GOT_NODE2_STRATEGY_FACTORS_BATCH2_REPORT_20261129.md`
