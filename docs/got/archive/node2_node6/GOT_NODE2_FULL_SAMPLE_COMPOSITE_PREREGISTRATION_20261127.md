# GOT Node 2 全样本复合 / 聚簇基准 — 预注册

- 日期：2026-11-27
- 状态：offline only；**不拟合新模型、不切生产、不改 `_pre_rank_features`**
- 上游：
  - `GOT_NODE2_YS_TARGET_VALIDATION_20261127.md`（Y/S/T 定稿）
  - `GOT_NODE2_FULL_SAMPLE_FACTOR_PANEL_REPORT_20261127.md`（单因子全样本面板）
  - `GOT_NODE2_WEIGHTED_COMPOSITE_V3_REPORT_20261126.md`（V3 复合已 STOP；簇结构冻结）
- 目的：回答“只做了单因子？多因子权重复合 / 之前的聚簇是否完全没用？”——用**既有 V3 簇与冻结权重**做全样本、新 Y 的事后基准；不是新模型，不改变 V3 的 STOP 结论。

## 1. 数据与已解决问题

### 数据

- `data/_replay/node2_single_ranking_dataset.npz`：198,228 行 × 47 因子；561 数据集日（2024-07-16~2026-11-09）。
- 有效 Y 日 **555**：
  - **2024-07-16**：`ret5` 有 343 个有限值，但 `_vol20` 在该日 `j=20` 返回 `None`（20 日波动 warmup），U5 全为 NaN；
  - **2026-11-03~11-09（5 日）**：`ret5` 全为 NaN（无 T+5 前向），U5 全为 NaN；
  - 其余 555 日 U5 有限值 ≥30。
- 有效区间：2024-07-17~2026-11-02；2024 仅 H2；2026H2 至 11-02。

### 方向 / 列序核对

- `build_dataset` 中 `x` 按 `WEIGHTED_KEYS` 顺序写入，且 `spec.direction < 0` 时执行 `1 - midrank`（`audit_node2_weighted_composite.py`）。
- 抽样 2026-06-01（80 板，逐板 `compute_board_factors` 对比）：
  - `b_vol20` direction −1：`rho(x, raw) = −1.000`，x top30 的 raw vol 均值 0.1715 < 全体 0.2647（低波）；
  - `c_atr14_pct` direction −1：`rho = −1.000`，top30 raw ATR 0.0196 < 全体 0.0274；
  - `c_ma60_bias` / `b_ma20_slope` / `c_mom10` direction +1：`rho = +1.000`。
- 结论：**方向与列序无错位**；`b_vol20`/`c_atr14` 的高 precision 是“低波/低 ATR + U 的波动分母”造成，不是把高波当低波；其 rankIC/原始净超额为负，不能当 alpha。

### S / T

- S：`_board_metrics` 的 `up_day_ratio >= 0.8`；`max_dd` 用同函数返回值。
- T：不重跑；104 日 T 联合结果仍引用 `node2_s_t_joint_factor.json`；本面板不含 T。

## 2. 参与比较的分数（运行前冻结）

所有分数均使用同一 `x`（方向已对齐、缺失 0.5）、同一 Y/S、同一 555 日：

### 单因子 / 生产基线

- `ma60`：`c_ma60_bias`（生产 `_pre_rank_features` 主键）
- `c_mom10`
- `b_ma20_slope`
- `e_market_rs_20`
- `c_mom60`
- `d_bollinger_score`

### 既有 V3 簇 / 复合（不重新拟合）

冻结来源：`data/_replay/node2_weighted_composite_v3.json`。

- `v3_logit`：`intercept + Σ w_i x_i`，rep/权重/intercept 完全取 V3 `final`：
  - `d_volume_price_score` 0.0174736
  - `b_ambush_probe_score` 0.0119783
  - `b_ambush_accumulation_score` 0
  - `b_launch_trigger` 0
  - intercept −0.0148634
  - 单调变换不影响排序；top30 按 logit。
- `cluster_equal_retained`：V3 保留簇 **2/6/8/9**；每个簇先取成员 `x` 均值，再对 4 个簇等权平均。
- `cluster_equal_all9`：V3 全部 9 个簇（含被淘汰的 1/3/4/5/10）等权平均；仅作对照。
- `rep_equal`：V3 四个 rep 等权均值；仅作对照。
- `cluster_1...cluster_10`：每个簇成员 `x` 均值，逐簇评估；用于回答“聚簇本身有没有信息”。

### 明确排除

- 不重新拟合 logistic/权重，不搜索新因子，不调 S/T 阈值，不改方向，不用 2026 结果反向选簇。
- V3 的 STOP 结论不变；`v3_logit` 在本面板只是**已被拒绝模型的事后读数**，不是新候选。

## 3. 指标与切分

- 逐日：factor/composite top30（有限 U 的板块内）；Y_high top30；precision30、recall30、日 Spearman rankIC、top30 净超额（ret5−bench5−0.2%）。
- Y&S：top30 ∩ Y ∩ `up_day_ratio>=0.8` 的 n、净超额、2026 段净超额、maxDD、留存。
- 切分：full 555；年 2024/2025/2026；半年（含 2025H2/2026H2）；bull/bear；2026 段。
- **2026 段口径**：单因子为 OOS（2026-01-01 起）；V3/v3_logit 的 2026 曾是 V3 holdout，**不是新鲜 OOS**，表中标注 `post-hoc`，不做生产外推。

## 4. 不确定性（强制）

- 主指标日等权；对每个“候选 − ma60”的**逐日 precision 差**做 moving-block bootstrap：
  - `block_len=5`（N=5 持有期）、`n_bootstrap=2000`、seed 42；
  - 输出 mean、CI95、单侧 p（`p_gt0`）。
- 主要比较家族（6 个）：`v3_logit`、`cluster_equal_retained`、`rep_equal`、`c_mom10`、`b_ma20_slope`、`e_market_rs_20` vs `ma60`；full 与 2026 段分别做 BH-FDR（6 个 q）。
- `cluster_equal_all9`、逐簇、`c_mom60`、`d_bollinger_score` 为 secondary，不进主 FDR；只报点估计/CI 描述。
- 任何 CI 跨 0 / q 不显著 → 只能写“未观察到稳定增量”，不能写“替代/失效”。

## 5. 判定

- 本面板是**事后描述**；不设“换因子/换复合”闸门。
- 若 `v3_logit` / cluster 复合在 full 或 2026 段对 ma60 无正 CI，则确认 V3 STOP 与“聚簇未被生产采用”的事实；若出现正 CI，也必须另开前瞻预注册，不能直接上线。
- 不因 2025H2↔2026H2 的排序变化写“因子失效”；只写“排序重排/regime 依赖”；Spearman −0.189 无 CI，不作为显著性结论。
- 生产零改动。

## 6. 输出

- 脚本：`scripts/audit_node2_full_sample_composite.py`
- JSON：`data/_replay/node2_full_sample_composite.json`
- 报告：`docs/got/plans/GOT_NODE2_FULL_SAMPLE_COMPOSITE_REPORT_20261127.md`
- 终端：复合/簇/候选的 full + 2026 表，block CI + q 值，逐簇表
- 复现：

```bash
python scripts/audit_node2_full_sample_composite.py \
  --json data/_replay/node2_full_sample_composite.json
```

## 7. 运行后约束

- 只回填读数；不改 §2–§4 定义。
- 实现 bug 先记录、修脚本、重跑；报告注明修正。
- `git status` 只应有研究脚本/报告/JSON；生产代码零改动。
