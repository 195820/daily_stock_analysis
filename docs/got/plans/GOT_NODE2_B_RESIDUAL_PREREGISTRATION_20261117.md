# GOT Node 2 B 残余单因子探针：预注册（2026-11-17）

> 性质：**只读离线探针，第二轮**。本文件先于 B 残余任何新臂运行冻结；不复用第一轮
> 41 因子的 q 值。前置：第一轮五族 41 因子 **0/41** 过闸（报告
> `GOT_NODE2_FACTOR_CEILING_REPORT_20261117.md`），仅覆盖 B 层 11/约 30 代表指标；
> 本文件只补 **未测的 B 残余单因子/单复合**，不重跑、不改第一轮结论。

## 1. 范围与数据

- 数据/窗口/主指标/基线/闸门与第一轮完全一致：
  `board_ohlcv_cache.json` 358 板 × 581 日；train 58 / OOS 516；T+5 quiet8；
  容量日 `1≤|P_t|≤30`；短名单 `PRE_RANK_K=30`；日等权；block bootstrap 块长 5、
  2000 次、seed 42；主比较=逐日配对差 vs 同日生产 `_pre_rank_features`。
- **独立多重检验家族：11 个残余因子做 BH-FDR（m=11）**，q<0.10；不复用第一轮 41 因子的 p/q。
- 仍不消费 node3/node4；不调 K、不改权重/符号；缺失不填补。
- 相位/年龄：缓存无完整跨日相位链，**本轮不测**，登记为“不可由本缓存重建”，
  不伪造代理、不算 null。

## 2. 因子清单（11 个，全部为 B 层残余；预注册后不增删）

符号：`bb_pct` = `bb_width_percentile`（20 日布林带宽在 trailing 252 的严格小于比例）；
`te_pct` / `bh_pct` = 当日截面百分位（生产 `_apply_cross_sectional_ranking` 的四维
`turnover_expansion` / `breadth_health`）；`ur=up/(up+down)`；
`vol_ratio=volume[t]/mean(volume[t-5..t-1])`；`pos20=(close-min(low,20))/(max(high,20)-min(low,20))`；
`pos60` 同式窗口 60；`ma20_5d_ago` 采用生产 `_calc_trend_alignment_score` 的
`ma20.iloc[-5]` 位置（即 `ma20[t-4]`，保留原函数 off-by-one 口径）。

| key | 公式 / 口径 | 方向 |
|---|---|---|
| `b_launch_composite_score` | 生产 launch **6 维软分**（不含 3 硬门槛）：`0.20*consolidation + 0.25*volume_expansion + 0.15*price_strength + 0.15*trend_alignment + 0.10*breadth + 0.15*ad_confirmation`；各维按 `features.py:_detect_launch_signal` 定义 | + |
| `b_launch_price_position_20` | `pos20` | + |
| `b_launch_breadth_level` | `ur`（tot=0 → 缺失） | + |
| `b_launch_volume_ratio` | `vol_ratio`（前 5 日均量，FAST 量比同源） | + |
| `b_launch_volume_expansion_5` | `mean(volume,5)/mean(volume,20)` | + |
| `b_launch_trigger` | 1 iff `close>max(high[t-20..t-1])*1.005` ∧ `volume≥mean(volume[t-5..t-1])*1.5` ∧ `close>ma20`；否则 0 | + |
| `b_ambush_composite_4d` | 生产 `_compute_ambush_score` 4 维完整分：compression 25% + accumulation 35% + volume_feature 25% + probe 15%，A5 压缩×量能加成 | + |
| `b_ambush_low_position_60` | `pos60`（越低位越高） | − |
| `b_ambush_accumulation_score` | 生产 `indicators.accumulation_score`：AD 20 日斜率 >0.05、|20 日价格变化|<5%、20 日年化波动<30% → `clip(ad_slope*5,0,1)`，否则 0 | + |
| `b_ambush_probe_score` | 1 iff `te_pct>0.7` ∧ `(high-low)/close<0.03` ∧ `0.3<bh_pct<0.7`；否则 0 | + |
| `b_fast_3d_change` | `close[t]/close[t-3]-1`（FAST 3 日累计涨幅） | + |

> 说明：`b_launch_composite_score` 与 `b_ambush_composite_4d` 是**生产函数等价复合**，
> 不是拟合权重；其余为单维拆项。`b_ambush_composite_4d` 的 `te_pct`/`bh_pct` 用当日
> 截面百分位（生产 `_compute_ambush_score` 的 indicators 口径），不是原始比率。
> `b_ambush_accumulation_score` 用原始 A/D 线，不用截面百分位。

## 3. 辅助读数与判定

- 辅助：日 rank IC（方向调整）、top5 选中集超额、覆盖；仅描述，不设闸门。
- 主闸门：OOS 配对差 block CI95 下界 >0 **且** 本轮 11 项 BH-FDR q<0.10。
- 若 0/11 过闸：B 残余单因子/4D 复合仍 null；结合第一轮 A/C/D/E + B 代表子集 null，
  才可触发计划 §6b 风险登记（成分股回补或 80% 前提重谈）。相位/年龄不可测，
  不得写成 null。
- 若有过闸：只登记“候选排序键”，**不接生产、不做混合、不调 K**；第②级另行预注册。
- 任何情况下不改生产代码/权重/符号、不进 shadow。

## 4. 产物

- 脚本：`scripts/audit_node2_b_residual.py`
- 读数：`data/_replay/node2_b_residual.json`（`/data/` 忽略）
- 报告：`docs/got/plans/GOT_NODE2_B_RESIDUAL_REPORT_20261117.md`
- 复现：
  ```bash
  python scripts/audit_node2_b_residual.py \
      --json data/_replay/node2_b_residual.json
  ```
- 运行前锚点：第一轮报告提交 `67d3138`。
