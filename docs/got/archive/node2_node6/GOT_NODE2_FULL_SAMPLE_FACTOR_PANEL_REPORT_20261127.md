# GOT Node 2 全样本因子面板报告

- 日期：2026-11-27
- 状态：offline only；**不切生产、不改 `_pre_rank_features`、不改 S/T 门控、不写 DB/归档**
- 预注册：`docs/got/plans/GOT_NODE2_FULL_SAMPLE_FACTOR_PANEL_PREREGISTRATION_20261127.md`
- 上游：`docs/got/plans/GOT_NODE2_YS_TARGET_VALIDATION_20261127.md`
  - Y_high = 每日 U5 top30（K=30，N=5）
  - S_steady = 板块收阳天数比例 ≥ 0.8
  - T 不重跑；104 日联合结果见 `data/_replay/node2_s_t_joint_factor.json`

## 1. 口径与覆盖

- 数据：`data/_replay/node2_single_ranking_dataset.npz`，198,228 行 × 47 因子；数据集 561 日（2024-07-16~2026-11-09）。
- 有效 Y 日：**555 日**（2024-07-17~2026-11-02）。跳过 6 日：
  - **2024-07-16**：`ret5` 343 个有限值，但 `_vol20` 在 `j=20` 返回 `None`（20 日波动 warmup），U5 全 NaN；
  - **2026-11-03~11-09（5 日）**：`ret5` 全 NaN（无 T+5 前向），U5 全 NaN。
- 随机 precision@30 基线：**8.49%**。
- 因子 `x`：每日截面 midrank 百分位，已按 spec direction 调整；缺失填 0.5；本报告不翻符号、不调阈值。
- **方向核对**（2026-06-01，80 板 raw vs x）：`b_vol20`/`c_atr14_pct` direction −1，`rho(x,raw)=−1.000`，top30 raw vol/ATR 低于全体；`c_ma60_bias`/`b_ma20_slope`/`c_mom10` direction +1，`rho=+1.000`。抽查的 9 个方向键与 `WEIGHTED_KEYS` 列序/方向一致；未逐列全验 47 列（列序由 `build_dataset` 按 `WEIGHTED_KEYS` 顺序写入）。`b_vol20`/`c_atr14` 的高 precision 是低波风险因子，不是把高波当低波。
- 因子集合：`WEIGHTED_KEYS` 全部 47 个；JSON 有全量，正文只列 Top 15 + 6 个候选。
- 成本：0.2%；S_up≥0.8；不含 T。

| split | 有效日 |
|---|---:|
| 全样本 | 555 |
| 2024 | 113（仅 H2） |
| 2025 | 243 |
| 2026 | 199（至 11-02） |
| 2024H2 | 113 |
| 2025H1 | 117 |
| 2025H2 | 126 |
| 2026H1 | 116 |
| 2026H2 | 83 |
| bull | 324 |
| bear | 231 |
| train（≤2025-12-31） | 356 |
| OOS（2026-01-01 起） | 199 |

## 2. 全样本 Top 15（按 precision30）

| # | 因子 | prec30% | rankIC | top30 净超额% | Y&S n | Y&S 净超额% | Y&S OOS% |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | `b_vol20`* | 16.85 | −0.04 | −0.36 | 1173 | 4.81 | 6.11 |
| 2 | `c_atr14_pct`* | 15.56 | −0.02 | −0.33 | 1089 | 4.97 | 6.16 |
| 3 | `c_mom10` | 14.39 | 0.01 | −0.09 | 1396 | 6.76 | 7.34 |
| 4 | `c_ma20_bias` | 14.32 | 0.01 | −0.10 | 1382 | 6.79 | 7.18 |
| 5 | `c_ma10_bias` | 13.99 | 0.03 | −0.10 | 1337 | 6.56 | 6.89 |
| 6 | `breadth_ad_slope_20` | 13.90 | −0.00 | −0.10 | 1316 | 6.41 | 6.78 |
| 7 | `b_rrg_ratio_20` | 13.70 | −0.01 | −0.13 | 1379 | 6.82 | 7.12 |
| 8 | `e_market_rs_20` | 13.70 | −0.01 | −0.13 | 1379 | 6.82 | 7.12 |
| 9 | `breadth_balance_20` | 13.66 | −0.00 | −0.11 | 1301 | 6.48 | 6.79 |
| 10 | `c_ma60_bias` | 13.48 | 0.01 | −0.09 | 1382 | 6.62 | 6.90 |
| 11 | `c_accel_5_20` | 13.18 | 0.02 | −0.14 | 1191 | 6.45 | 7.00 |
| 12 | `c_ma5_bias` | 13.07 | 0.02 | −0.19 | 1218 | 6.50 | 6.89 |
| 13 | `b_ma20_slope` | 13.02 | −0.01 | −0.13 | 1326 | 6.93 | 7.29 |
| 14 | `b_fast_3d_change` | 12.71 | 0.01 | −0.19 | 1192 | 6.54 | 6.83 |
| 15 | `breadth_thrust_10` | 12.49 | −0.00 | −0.21 | 1080 | 6.38 | 7.72 |

`*` `b_vol20` / `c_atr14_pct` 是风险/低波防御向因子（direction-adjusted 后高值=低波/低 ATR）；它们 precision 高，但 **rankIC 为负、top30 原始净超额为负、Y&S 净超额只有 4.81/4.97**。这是 Y 用波动归一化（U=excess/vol）造成的“风险因子命中”，**不能当作 alpha 因子选入组合**。

## 3. 候选因子

### 3.1 precision30（%）

| 因子 | 全样本 | 2024 | 2025 | 2026 | bull | bear | 2026H2 | 全样本排名 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `c_ma60_bias` | 13.48 | 10.00 | 12.47 | 16.68 | 14.50 | 12.05 | 12.25 | 10 |
| `b_ma20_slope` | 13.02 | 11.74 | 11.38 | 15.75 | 14.73 | 10.62 | 10.72 | 13 |
| `c_mom10` | 14.39 | 12.95 | 13.69 | 16.06 | 14.25 | 14.59 | 12.77 | 3 |
| `e_market_rs_20` | 13.70 | 12.15 | 12.20 | 16.42 | 14.51 | 12.57 | 11.69 | 8 |
| `c_mom60` | 12.18 | 7.61 | 12.35 | 14.57 | 13.45 | 10.40 | 9.48 | 19 |
| `d_bollinger_score` | 11.63 | 10.80 | 10.16 | 13.89 | 10.81 | 12.77 | 13.09 | 26 |

### 3.1b 近端半年（precision30，%）

| 因子 | 2025H2 | 2026H2 | Δpp |
|---|---:|---:|---:|
| `c_ma60_bias` | 14.44 | 12.25 | −2.20 |
| `b_ma20_slope` | 14.39 | 10.72 | −3.67 |
| `c_mom10` | 13.52 | 12.77 | −0.75 |
| `e_market_rs_20` | 14.82 | 11.69 | −3.13 |
| `c_mom60` | 14.05 | 9.48 | −4.57 |
| `d_bollinger_score` | 9.13 | 13.09 | +3.96 |

`c_mom10`/`c_ma60` 的半年降幅 <2.2pp，都仍高于随机 8.49%；`b_ma20`/`e_market` 降 3–4pp，但也不是“失效”。近端变化是**排序重排**，不是候选因子崩塌；−0.189 的 Spearman 未经 CI 检验。

### 3.2 rankIC、top30 净超额、Y&S

| 因子 | rankIC | top30 净超额% | Y&S n | Y&S 留存 | Y&S 净超额% | Y&S OOS% | Y&S maxDD% |
|---|---:|---:|---:|---:|---:|---:|---:|
| `c_ma60_bias` | 0.015 | −0.09 | 1382 | 0.616 | 6.62 | 6.90 | −1.08 |
| `b_ma20_slope` | −0.006 | −0.13 | 1326 | 0.612 | 6.93 | 7.29 | −1.14 |
| `c_mom10` | 0.014 | −0.09 | 1396 | 0.583 | 6.76 | 7.34 | −1.06 |
| `e_market_rs_20` | −0.005 | −0.13 | 1379 | 0.605 | 6.82 | 7.12 | −1.13 |
| `c_mom60` | 0.018 | −0.20 | 1293 | 0.638 | 6.62 | 7.07 | −1.05 |
| `d_bollinger_score` | 0.015 | −0.20 | 1069 | 0.552 | 5.81 | 6.95 | −0.92 |

- 6 个候选的 top30 原始净超额全部为负；**是 Y 选择 + S 过滤把净超额拉正**，不是单因子自身有正 raw alpha。
- `b_ma20_slope` 的 Y&S 净超额最高（6.93%）但全样本 precision 仅 13.02%（第 13），2026H2 10.72%；`c_mom10` 全样本 precision 最高（14.39%，第 3），Y&S 6.76%，2026H2 12.77%；`c_ma60_bias` 13.48%（第 10），2026H2 12.25%。
- 候选间 Y&S 净超额差 0.31pp（6.93 vs 6.62）、OOS 差 0.39pp（7.34 vs 6.90），在当前样本下**不足以支持换因子**。

## 4. 年 / regime 排名

### 年 Top10

- **2024**：`b_vol20`, `c_atr14_pct`, `b_ad_slope_20`, `c_accel_5_20`, `breadth_ad_slope_20`, `b_ambush_low_position_60`, `breadth_balance_20`, `c_mom10`, `c_ma20_bias`, `c_ma5_bias`
- **2025**：`c_mom10`, `c_ma10_bias`, `c_accel_5_20`, `b_rrg_momentum_5`, `c_ma20_bias`, `b_vol20`, `c_ma5_bias`, `breadth_thrust_10`, `c_ma60_bias`, `b_fast_3d_change`
- **2026**：`b_vol20`, `c_atr14_pct`, `c_ma20_bias`, `breadth_ad_slope_20`, `breadth_balance_20`, `c_ma60_bias`, `b_rrg_ratio_20`, `e_market_rs_20`, `c_mom10`, `c_ma10_bias`

### Regime Top10

- **bull**：`b_vol20`, `breadth_ad_slope_20`, `breadth_balance_20`, `b_ma20_slope`, `b_rrg_ratio_20`, `e_market_rs_20`, `c_ma60_bias`, `c_mom10`, `c_ma20_bias`, `c_atr14_pct`
- **bear**：`b_vol20`, `c_atr14_pct`, `c_ma20_bias`, `c_mom10`, `c_ma10_bias`, `c_accel_5_20`, `b_high20_dist`, `c_ma5_bias`, `b_launch_price_position_20`, `b_fast_3d_change`

### 近端

- **2025H2**：`b_rrg_ratio_20`, `e_market_rs_20`, `c_ma60_bias`, `b_ma20_slope`, `c_mom60`, `c_mom10`, `c_ma20_bias`, `d_adx14`, `breadth_balance_20`, `breadth_ad_slope_20`
- **2026H2**：`b_vol20`, `c_atr14_pct`, `b_high20_dist`, `b_ambush_composite_4d`, `b_ambush_accumulation_score`, `b_ambush_low_position_60`, `breadth_thrust_10`, `c_accel_5_20`, `d_macd_score`, `breadth_ratio_mom_5`
- **2025H2 ↔ 2026H2：Spearman = −0.189，Top10 交集 = 0。**

## 5. 排序稳定性

| 维度 | Spearman | Top10 交集 |
|---|---:|---:|
| 2024 ↔ 2025 | 0.437 | 5 |
| 2024 ↔ 2026 | 0.432 | 6 |
| 2025 ↔ 2026 | 0.631 | 5 |
| 年三对均值 | 0.500 | — |
| bull ↔ bear | 0.564 | 4 |
| 2025H2 ↔ 2026H2 | **−0.189** | **0** |

- 年维度中等相关（0.43~0.63），不是稳定排序；regime 维度也仅 0.564。
- 最近两个半年是**排序重排，不是因子失效**：候选 precision 2025H2→2026H2：`c_mom10` 13.52→12.77（−0.75pp）、`c_ma60_bias` 14.44→12.25（−2.20pp）、`b_ma20_slope` 14.39→10.72（−3.67pp）、`e_market_rs_20` 14.82→11.69（−3.13pp）；四者都仍高于随机 8.49%。Top10 交集 0 是 47 因子排序换位，不是候选崩塌；−0.189 未经 CI 检验，只作排序描述。
- 2026H2 的 Top10 换成低波/ATR/埋伏/广度；2025H2 的领先组全部掉出 Top10。这直接回答“104 日面板的 ma60/b_ma20 排序是否可外推”：**不能直接外推**。104 日面板（2026-06~11、T-mapped 宇宙）的 `b_ma20_slope` 9.19 vs `ma60` 7.74 是 Y&S&T 最终净超额，且宇宙/窗口不同；全样本 2026H2 的 precision 反而是 `c_ma60_bias 12.25` > `b_ma20_slope 10.72`，但两者都未进 2026H2 Top10。**两个面板不能直接互证，均不构成换因子依据。**

## 6. 结论

1. **ma60 保留是 incumbent，不是合格**：全样本第 10（13.48%）、2025 第 9、2026 第 6、bull 第 7；没有出现“全样本 + 年 + regime 均稳定落后、替代因子稳定领先”的证据，104 日面板的差异不具外推性。但按新 Y 高召回验收，ma60 OOS recall@30 仅 **16.68%**、K=50 23.94%，selected raw net 始终在 0 附近；Phase 6c quiet8 OOS 也只有 16.64%。**它不是合格选择器，只是当前没有验证通过的替代**；28.31% 是不同 quiet8 窗口，不能当基准。
2. **不换因子**：`c_mom10` 是全样本非风险因子中 precision 最高（14.39%，第 3），bull/bear 也均衡（14.25/14.59），rankIC 为正；但全样本 vs ma60 **+0.91pp，block CI [−0.55, +2.30]，q=0.67**；2026 段 −0.62pp；不显著。2026H2 12.77 只比 ma60 12.25 高 0.52pp。若评估，另开 c_mom10 专门预注册。
3. **`b_ma20_slope` 不构成替代**：Y&S 6.93% 最高，但全样本 precision 第 13、2026H2 10.72%、2026H2 Top10 缺席；全样本 vs ma60 **−0.46pp，CI [−1.47, +0.53]，q=1.00**；与 ma60 的 Y&S 差异仅 0.31pp。
4. **`b_vol20`/`c_atr14_pct` 不是 alpha**：方向核对确认二者 direction −1、x top30 是低波/低 ATR；高 precision 来自 U 的波动分母，rankIC 为负、top30 原始净超额为负、Y&S 只有 4.81/4.97；不得进入加权 composite。
5. **近端排序重排，不是因子失效**：2025H2 vs 2026H2 Spearman −0.189、Top10 交集 0；但 c_mom10/c_ma60 的半年降幅 <2.2pp，b_ma20/e_market 3–4pp，均仍高于随机 8.49%；−0.189 无 CI，不作为显著性结论。任何“最近窗口最优因子”都不能直接上线。
6. **既有 V3 复合/聚簇已补测且仍差；新 Y 重拟合也未超越**：V3 logit 全样本 10.55%、2026 11.89%；保留簇等权 10.56%/11.37%；新 Y `newY_cluster9` OOS 14.52% vs ma60 16.68%，`newY_rep9` 12.68%；均未超过 ma60。详见 `GOT_NODE2_FULL_SAMPLE_COMPOSITE_REPORT_20261127.md` 与 `GOT_NODE2_NEW_Y_COMPOSITE_REPORT_20261127.md`。簇 6 均值 13.42%/15.96% 最接近，但未超过 ma60；簇 8/9 稀释保留簇等权。
7. **生产不动**：本面板不改变 `_pre_rank_features`、ma60 主键、Node 6 分组、S/T 门控；全部为离线描述。

## 7. 限制

- 本面板主表是描述性；block CI/FDR 见 `GOT_NODE2_FULL_SAMPLE_COMPOSITE_REPORT_20261127.md`：`c_mom10` full +0.91pp [−0.55,+2.30] q=0.67、`b_ma20_slope` −0.46pp [−1.47,+0.53] q=1.00、`e_market_rs_20` +0.22pp [−0.73,+1.18] q=0.97；V3/簇复合显著更差。precision 差异 1–2pp、Y&S <0.5pp，仍不足以做统计显著的换因子判断。
- 2025H2↔2026H2 的 −0.189 未经 CI；Top10 交集 0 只说明 47 因子排序重排，不等于候选因子失效。
- Y 为 U5 top30；`b_vol20`/`c_atr14` 等风险因子会因分母波动被放大；方向核对见 §1，precision 必须与 rankIC/原始净超额一起读。
- 全样本 555 有效日；2024 仅 H2，2026H2 仅 83 日；2025H2↔2026H2 的 Top10 交集 0 本身就是小样本+regime 切换的警示。
- 全样本面板用**全板块**；104 日 T 面板用 **T-mapped 子集**，两者口径不同；本面板不含 T。
- 因子 x 是 midrank 百分位、缺失 0.5；不翻符号、不调阈值；结果对 tie/缺失处理敏感。
- 不构成生产变更；生产代码零改动。

## 8. 复现

```bash
python scripts/audit_node2_full_sample_factor_panel.py \
  --json data/_replay/node2_full_sample_factor_panel.json
```

- JSON：47 因子的全样本 / 年 / 半年 / regime / phase 明细 + 稳定性矩阵 + 全量排名。
- 复合 / 聚簇基准：`GOT_NODE2_FULL_SAMPLE_COMPOSITE_REPORT_20261127.md`
- 预注册：`GOT_NODE2_FULL_SAMPLE_FACTOR_PANEL_PREREGISTRATION_20261127.md`
- 上游：`GOT_NODE2_YS_TARGET_VALIDATION_20261127.md`
