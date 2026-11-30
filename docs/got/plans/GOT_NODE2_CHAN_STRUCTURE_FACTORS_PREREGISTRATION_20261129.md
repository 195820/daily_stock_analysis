# GOT Node 2 缠论结构因子预注册（2026-11-29）

- 日期：2026-11-29
- 状态：**preregistered**（本文件先于任何计算结果落盘）
- 性质：offline / exploratory；不切生产、不改 `_pre_rank_features`、不写 DB/归档、不开 shadow
- 上游：
  - `GOT_NODE2_FACTOR_CLUSTER_STATUS_20261129.md`（当前暂停点：72 因子 0/1023 过闸）
  - `GOT_NODE2_YS_TARGET_VALIDATION_20261127.md`（Y_high 冻结）
  - `scripts/audit_node2_unified72_cluster.py`（评估口径复用）
- 触发：用户在 72 因子零增量后，要求**先尝试新增因子**，而不是先做因子宇宙去重；
  新增来源限定为项目内已有 skill（`strategies/*.yaml`：缠论 / 波浪 / 箱体 / 一阳夹三阴 / 缩量回踩）。

## 0. 问题

72 因子三套实验（9 簇 / 8 簇 / 10 簇）全部 0 过闸，但因子宇宙从未包含
**价格结构/拓扑类信息**（分型、笔、中枢、背驰、三买、回踩形态）。
本实验只回答：

> 从现有 skill 提炼的 11 个结构因子，在冻结 `Y_high=U5 top30` 上
> 有没有单因子或预注册组合能超过 ma60？

这不是：
- 不是完整缠论实现（不做多级别、不做笔的严格包含处理）；
- 不是新因子全子集搜索（不做 2^11）；
- 不是权重学习 / λ / 停止点；
- 不是 OOS 选因子或调阈值。

## 1. Target 与切分（沿用冻结口径，不得改）

| 项 | 冻结值 |
|---|---|
| Target | `Y_high = 每日 U5 top30`，K=30 |
| U5 | `(ret5 - bench5) / (vol20 × √5)`，bench=`000905.SH` |
| 训练段 | 2024-07-17 ～ 2025-12-31（356 日；fit 351 日，尾部 purge 5 日） |
| OOS | 2026-01-05 ～ 2026-11-02（199 日） |
| 数据 | `data/_replay/node2_single_ranking_dataset.npz` + `board_ohlcv_cache.json` |
| 缺失填充 | 日截面 rank pct 后缺失填 **0.5** |
| 方向翻转 | 按每个因子的预注册经济方向翻转（`1 - pct`） |
| top30 并列 | 按 code 升序（`_top_rows` 口径） |
| ma60 基线 | npz `x[:, c_ma60_bias]`，OOS precision@30 必须复现 **16.6834%** |

## 2. 11 个结构因子（先冻结定义，后写代码）

全部只用到 bar `t` 及之前的 OHLCV；分型确认滞后 1 根，笔/中枢用 `confirmed = end_idx + 1`，
**不允许未来函数**。ATR 为 14 日 EMA(TR)，MACD 为 12/26/9 的 DIF-DEA 柱。

| key | 方向 | 定义 |
|---|---|---|
| `z_pen_net_dir_20` | +1 | 最近 20 根内确认的笔中 `(上笔数-下笔数)/笔数`；无笔=NaN |
| `z_swing_slope_atr` | +1 | 最近 5 笔端点回归斜率（每 bar）÷ ATR14；不足 5 笔=NaN |
| `z_zs_pos` | +1 | 最近有效中枢：`clip((close-ZD)/(ZG-ZD), -1, 2)`；中枢形成 >30 日=NaN |
| `z_zs_width` | -1 | `(ZG-ZD)/close`；中枢形成 >30 日=NaN |
| `z_zs_break_up` | +1 | 中枢形成 ≤10 日内且 `close>ZG`：`min(3, (close/ZG-1)/(ATR/close))`，否则 0；无中枢=NaN |
| `z_third_buy` | +1 | 中枢内首次 `close>ZG` 后，后续最低价仍 >ZG 且距今 ≤20 日：`1-age/20`，否则 0；无中枢=NaN |
| `z_div_bottom` | +1 | 最近两个底笔：价格更低 + MACD 负面积更小 → `min(2,ΔP/ATR)×min(2,ΔA/A_prev)`；否则 0；底笔距今 >20 日=NaN |
| `z_div_top` | -1 | 最近两个顶笔：价格更高 + MACD 正面积更小 → 同上；否则 0 |
| `w_fib_retrace` | +1 | 最近完成笔为回调（下笔）、前一笔为上笔：回撤比 `r=(前高-close)/前一笔幅`；`0.2≤r≤0.8` 时 `1-\|r-0.5\|/0.3`，否则 0 |
| `z_yyy_score` | +1 | 一阳夹三阴：6 组条件（大阳/三阴/不破首日开盘/收在首日实体内/缩量/末日突破）满足比例 |
| `z_shrink_pullback` | +1 | 缩量回踩：4 条件（MA5>MA10>MA20 / close≥MA20 / \|close/MA5-1\|≤2% / 量<0.7×5日均量）满足比例 |

笔的定义（简化，预注册锁定）：
- 分型：3 根 K 线严格高低点（顶：`high[i]>high[i±1]` 且 `low[i]>min(low[i±1])`；底对称）；
- 同类分型取更极端者替换；异类且相距 ≥4 根才确认一笔；
- 中枢：连续 3 笔的 `[lo,hi]` 区间重叠，`ZG=min(hi)`, `ZD=max(lo)`, `ZG>ZD` 有效；
- 重叠中枢可能多个，按最后一个已形成者使用。

## 3. 预注册分析（只有这 4 项，不追加）

### A. 单因子（家族 A：11 个）

每个因子报告：训练/全样本/OOS 覆盖率、训练段 rank IC vs U5、
train/full/OOS precision@30、OOS 相对 ma60 的配对 Δ、block bootstrap CI95
（block_len=5, n=2000, seed=42）、BH q（家族 A，11 个）。

### B. 冗余诊断（不改结论，只报告）

训练段日截面 Spearman 与现有 47 因子逐日均值，报告每个新因子的 `max|ρ|` 及对应旧因子。
该诊断只用于解释，不用于剔除因子后的二次评估。

### C. 主组合（家族 B，预注册规则，train-only 选入）

入选条件（两条同时满足，只用训练段）：

```text
train_coverage >= 0.50
train_rank_ic_vs_u5 > 0
```

`chan_composite = 入选因子的日 rank pct 等权均值`；若入选为空 → 该实验记 `no_eligible`，不再临时改规则。
评估 `chan_composite` 单独 OOS precision@30，以及

```text
blend = 0.5 × ma60_pct + 0.5 × chan_composite_pct
```

相对 ma60 的 OOS 配对 Δ + CI95 + BH q（家族 B：`chan_composite`、`blend`）。

### D. 无选择对照（家族 B 追加一项）

`blend_all = 0.5 × ma60_pct + 0.5 × mean(11 个因子的 pct)`，不依赖 IC 筛选，
用于检验“入选规则是否只是运气”。同样报 Δ/CI/BH。

## 4. 过闸判定（预注册）

单个标的通过需同时满足：

```text
OOS Δ vs ma60 > 0
CI95 下界 > 0
BH q < 0.10
```

- 家族 A 11 个单因子全报，BH 只在家族 A 内；
- 家族 B 3 项（`chan_composite`、`blend`、`blend_all`）BH 在家族 B 内；
- 不做“挑最好的”声明；没有过闸就写没有过闸。

## 5. 停止线

- 不在同一 OOS 上调笔参数（≥4 根）、中枢有效期（30 日）、三买窗口（20 日）、
  fib 区间（0.2–0.8）或入选阈值（0.50 / IC>0）。
- 不做 2^11 子集搜索；若本实验无增量，下一步仍回到“因子宇宙去重”，
  不允许用结构因子继续在同一 OOS 上刷。
- 零生产改动：不写 DB、不写归档、不开 shadow、不改 `_pre_rank_features`。

## 6. 产物

- 脚本：`scripts/audit_node2_chan_structure_factors.py`
- JSON：`data/_replay/node2_chan_structure_factors.json`
- 报告：`docs/got/plans/GOT_NODE2_CHAN_STRUCTURE_FACTORS_REPORT_20261129.md`（结果出来后写）
