# GOT Node 2 自有信息天花板探针：预注册（2026-11-17）

> 性质：**只读离线探针**。本文件先于任何新臂运行冻结；运行后只回填读数，不改因子定义、
> 不改方向、不增删臂。产物落 `data/_replay/`（`/data/` 已忽略，不入库）。
>
> 前置：Phase 6c 正式探针（锚点 `9b78688`）主验收不通过——quiet8 日加权召回
> 15.8% [11.8%, 20.1%] vs 80%，raw abs8 23.5%，安静赢家是主缺口。本探针回答：
> **node2 自有信息集（OHLCV + 逐日涨跌家数 + 家族映射）内，是否存在能把 quiet8 召回
> 抬过现行短名单的单因子排序键。** 这是 Phase 6b 三级管线的第①级：单因子、零拟合。

## 1. 数据与窗口

- 数据：`data/_replay/board_ohlcv_cache.json`（358 板 × 581 交易日，
  2024-06-18 ~ 2026-11-09；字段 `open/high/low/close/volume/amount/up_count/down_count`）。
- 每板按**自己的日期索引**取值（沿用 Phase 5 修复；禁止全局索引切短史板块）。
- `train` = 归档日 `2026-08-01~2026-11-14` ∩ 缓存日历；
  `oos` = 缓存日历 `2024-06-18~2026-07-31`；`all` = 两段并集。
- 因子只用 `<= t` 的数据；前向收益 = `T+1 open → T+5 close`；两者不重叠。
- 缺失值**不填补**：窗口不足或任一输入为 NaN → 该板该日该因子为缺失，不参与当日截面。
- 单因子至少需要 61 根本板历史（60 日均线）。

## 2. 主指标（验收口径）

对每个因子，每日：

1. 当日有该因子值的板做截面百分位（average-rank / N；并列取平均秩）；
2. 按因子方向调整：`direction=+1` 取高百分位，`direction=-1` 取低百分位；
3. 取调整后前 **K=30**（不足 30 则全取；并列按 code 升序）；
4. `P_t` = 当日可入选板中 **T+5 绝对收益 ≥8% 且 T+1..T+5 无单日 close-to-close ≥4%**
   的 population（Phase 6c `quiet8` 同口径）；
5. 仅当 `1 ≤ |P_t| ≤ 30`（容量充足日）计入：
   `recall_t = |P_t ∩ top30_t| / |P_t|`；
6. 主读数 = 容量充足日的日等权均值；block bootstrap（block_len=5，
   n_bootstrap=2000，固定 seed=42）给 CI95；train/all 只作描述。

**基线**：同一日、同一 `P_t`，生产 `AggregatorNode._pre_rank_features(features)`
（K=30）的召回。主比较是**逐日配对差**：`delta_t = recall_factor_t - recall_baseline_t`。

**主闸门（唯一）**：

- OOS 配对差 `block_ci95` 下界 **> 0**；且
- OOS 单侧 `p_gt0`（bootstrap 均值 ≤0 的概率）经 **BH-FDR q < 0.10**（41 个因子一个家族）；
- 绝对召回只作读数，不单独作为通过条件；node2 的 80% 总验收不变。

未过闸的因子不得进入第②级混合，不得 due diligence 后改符号重跑。

## 3. 辅助读数（不设闸门）

- **日 rank IC**：因子原始值（方向调整后取正号）与 T+5 收益的 Spearman 相关；
  按日聚合，block CI95；用于归因，不用于挑选。
- **选中集超额**：因子 top5 等权 T+5 收益 − 同日全宇宙等权基准；block CI95。
- **覆盖**：每日因子有效板数、容量日数、因子 top30 实际数量。

## 4. 因子清单（41 个，五族；预注册后不增删）

符号：`u=up_count`，`d=down_count`，`tot=u+d`，`ur=u/tot`（tot=0 → 缺失）；
`mom_h=close[t]/close[t-h]-1`；`ma_h=mean(close[t-h+1..t])`；
`ad_b=cumsum(u-d)`；`ad_pv=cumsum(CLV*volume)`，
`CLV=((close-low)-(high-close))/(high-low)`（high=low 时缺失）；
`r1=close[t]/close[t-1]-1`。

### A 族：宽度动态（8；最高优先，逐日涨跌家数是此前未用于排序的信息集）

| key | 公式 | 方向 |
|---|---|---|
| `breadth_ad_slope_20` | `(ad_b[t]-ad_b[t-20]) / mean(tot[t-19..t]) / 20` | + |
| `breadth_ratio_mom_5` | `ur[t]-ur[t-5]` | + |
| `breadth_ratio_mom_10` | `ur[t]-ur[t-10]` | + |
| `breadth_thrust_10` | `mean(ur[t-9..t]) - mean(ur[t-19..t-10])` | + |
| `breadth_persistence_20` | `mean(1[ur>0.5] over t-19..t)` | + |
| `breadth_price_divergence_20` | `(ur[t]-ur[t-20]) - mom_20` | + |
| `breadth_price_divergence_5` | `(ur[t]-ur[t-5]) - mom_5` | + |
| `breadth_balance_20` | `mean((u-d)/tot over t-19..t)` | + |

### B 族：Node 2 已算但从未作截面排序键的指标（11）

| key | 公式 | 方向 |
|---|---|---|
| `b_rrg_ratio_20` | `mom_20`（RRG ratio 的原始趋势代理） | + |
| `b_rrg_momentum_5` | `mom_20[t]-mom_20[t-5]` | + |
| `b_ma20_slope` | `ma_20[t]/ma_20[t-5]-1` | + |
| `b_high20_dist` | `close/max(high[t-19..t])-1` | + |
| `b_turnover_expansion` | `mean(amount[t-4..t]) / mean(amount[t-19..t])` | + |
| `b_vol20` | `std(r1[t-19..t], ddof=1)*sqrt(252)` | − |
| `b_vcv20` | `std(volume[t-19..t], ddof=1) / mean(volume[t-19..t])` | + |
| `b_ad_confirm` | `ad_pv` 20 日变化与价格 20 日变化：同升 0.9；AD 升价平/跌 0.7；AD 降价升 0.2；其余 0.3 | + |
| `b_ad_slope_20` | `(ad_pv[t]-ad_pv[t-20]) / mean(volume[t-19..t]) / 20` | + |
| `b_bb_width_pct` | `bw[t]` 在过去 `min(252,t+1)` 个 `bw` 中的严格小于比例；`bw=2*std(close20)/ma20` | − |
| `b_ma_order` | `(bull_pairs-bear_pairs)/3`，MA5/10/20/60 三对 | + |

### C 族：经典价量（12）

| key | 公式 | 方向 |
|---|---|---|
| `c_ma5_bias` | `close/ma_5-1` | + |
| `c_ma10_bias` | `close/ma_10-1` | + |
| `c_ma20_bias` | `close/ma_20-1` | + |
| `c_ma60_bias` | `close/ma_60-1` | + |
| `c_mom10` | `mom_10` | + |
| `c_mom60` | `mom_60` | + |
| `c_accel_5_20` | `mom_5 - mom_20/4` | + |
| `c_reversal_5` | `-mom_5` | + |
| `c_atr14_pct` | `mean(TR[t-13..t])/close`；`TR=max(high-low, |high-prev_close|, |low-prev_close|)` | − |
| `c_obv_slope_20` | `(obv[t]-obv[t-20]) / (mean(volume[t-19..t])*20)`；`obv=cumsum(sign(r1)*volume)` | + |
| `c_pv_corr_20` | `corr(r1, volume_pct_change)` 过去 20 日 | + |
| `c_new_high_count_20` | 过去 20 日中 `close >= rolling_max20(close)` 的天数 | + |

### D 族：现成库函数（4；生产 `src/got/indicators.py` 的滚动等价实现）

| key | 公式 | 方向 |
|---|---|---|
| `d_adx14` | `calculate_adx`（Wilder 14；不足 28 根缺失；ADX≤0 → 25） | + |
| `d_macd_score` | `calculate_macd_score`（0 轴/柱动能/金叉三层，clip[-1,1]） | + |
| `d_bollinger_score` | `calculate_bollinger_score`（中轨+带宽方向，[-1,1]） | + |
| `d_volume_price_score` | `calculate_volume_price_score`（放量涨/缩量跌等，[-1,1]） | + |

D 族在探针中使用与库函数逐点等价的滚动实现；单测抽样对拍，容差 1e-9。

### E 族：截面结构（6；家族映射为 `FAMILY_KEYWORDS` 首个命中，未命中“其他”不参与）

只有当日同族成员 ≥3 才计算；族均值/最大值只用当日有效成员。

| key | 公式 | 方向 |
|---|---|---|
| `e_family_rs_20` | `mom_20 - mean(同族 mom_20)` | + |
| `e_family_resid_mom_5` | `mom_5 - mean(同族 mom_5)` | + |
| `e_family_breadth` | `ur - mean(同族 ur)` | + |
| `e_family_breadth_mom_5` | `(ur[t]-ur[t-5]) - mean(同族 ur 5 日变化)` | + |
| `e_family_lead_5` | `mom_5 - max(同族 mom_5)`（越接近族内领先者越高） | + |
| `e_market_rs_20` | `mom_20 - mean(全宇宙 mom_20)` | + |

## 5. 多重检验与停止规则

- 41 个因子全部进入 BH-FDR；不按族分别校正，不做逐步选择。
- 只有 **OOS 配对差 CI 下界 >0 且 q<0.10** 的因子进入第②级“幸存者等权百分位混合”；
  第②级另行预注册，本文件不启动。
- 若 41 个全部不过闸：结论为 **node2 自有信息（A+B+C+D+E）在 quiet8 召回上无可用单因子**，
  触发计划 §6b 风险登记（成分股回补裁决或 80% 前提重谈）；不把“全 null”解释为
  “任何组合都无效”，也不跨 node3/node4。
- 任何情况下：不改生产 `STRENGTH_WEIGHTS`、不调 `PRE_RANK_K`、不进 shadow/生产。

## 6. 产物与复现

- 脚本：`scripts/audit_node2_factor_ceiling.py`
- 读数：`data/_replay/node2_factor_ceiling.json`（`/data/` 忽略）
- 报告：`docs/got/plans/GOT_NODE2_FACTOR_CEILING_REPORT_20261117.md`
- 复现：
  ```bash
  python scripts/audit_node2_factor_ceiling.py \
      --json data/_replay/node2_factor_ceiling.json
  ```
  冒烟：`--max-days 5`（只验管线，不作读数）。
- 运行前代码锚点：`9b78688`；运行后报告记录 `generated_at` 与结果摘要。
