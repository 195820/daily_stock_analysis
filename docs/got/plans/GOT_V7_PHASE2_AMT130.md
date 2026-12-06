# GOT v7 Phase 2 OOS 审计摘要

- 面板：`E:\daily_stock_analysis\data\_replay\v7_panel.parquet`（2433045 行 / 5222 只 / 474 日）
- OOS：`2026-01-01 ~ 2026-11-09`，204 个交易日
- 折叠：4 折 `calendar_quarter`（embargo=H）；全周期 6 折仅 v6 对齐
- Gate 2：**FAIL**
- Phase 3：**FAIL**

## Gate 2 明细

| Arm | H | Label | Pass | 失败条件 |
| :--- | :--- | :--- | :--- | :--- |
| arm1 | 10 | L_zscore_excess | FAIL | c1_absolute_positive_utility, c2_head_monotonic_cost_thickness, c3_fold_robustness_mdd_cost_stress |
| arm1 | 10 | L_rank | FAIL | c1_absolute_positive_utility, c2_head_monotonic_cost_thickness, c3_fold_robustness_mdd_cost_stress |
| arm1 | 15 | L_zscore_excess | FAIL | c1_absolute_positive_utility, c2_head_monotonic_cost_thickness, c3_fold_robustness_mdd_cost_stress |
| arm1 | 15 | L_rank | FAIL | c1_absolute_positive_utility, c2_head_monotonic_cost_thickness, c3_fold_robustness_mdd_cost_stress |
| arm2 | - | - | skip | ['Phase 1 selected_features 精简包；同配置浅层 GBDT', 'selected_features_lt_2'] |
| arm3 | 10 | L_zscore_excess | FAIL | c1_absolute_positive_utility, c2_head_monotonic_cost_thickness, c3_fold_robustness_mdd_cost_stress |
| arm3 | 10 | L_rank | FAIL | c1_absolute_positive_utility, c2_head_monotonic_cost_thickness, c3_fold_robustness_mdd_cost_stress |
| arm3 | 15 | L_zscore_excess | FAIL | c1_absolute_positive_utility, c2_head_monotonic_cost_thickness, c3_fold_robustness_mdd_cost_stress |
| arm3 | 15 | L_rank | FAIL | c1_absolute_positive_utility, c2_head_monotonic_cost_thickness, c3_fold_robustness_mdd_cost_stress |

## Phase 3 独立排雷（H=15）

- 剔除比例：20%（实际保留 79.99%）
- 年化超额：2.06pp（门槛 +1.5pp）
- MDD：kept 0.2982362246284519 / pool 0.31528949922916527
- 折内 Sharpe 占优：[True, False, False, True]

## 关键配置

- 模型：`{"max_depth": 3, "max_iter": 200, "learning_rate": 0.05, "l2_regularization": 1.0, "random_state": 0}`（不调参）
- 成本：[0.002, 0.003]；Top-K：[30, 50, 100]
- 宇宙：`eligible & tier_amt130`
- 主/次标签：`L_zscore_excess` / `L_rank`

## 口径披露

- 固定 HistGradientBoostingRegressor(max_depth=3, max_iter=200, learning_rate=0.05, l2_regularization=1.0, random_state=0)，OOS 不调参
- 4 个非重叠季度扩张 OOS 折，embargo=H；全周期 6 折仅与 v6 横向对齐，不参与门禁
- Arm3 不训练任何树模型；Arm2 在 Phase 1 精简包缺失或 <2 维时整臂跳过
- H-Tranche 净值：每日部署 1/H 资金、持有 H 日、入场首日扣双边成本；排序 (-pred, code)
- 净值递推与 nav.tranche_nav 同口径（day=position+k，k=0 扣成本）；>H 个 cohort 逐日滚动，不漏计后续 cohort
- 年化毛超额口径：H 日 cohort 均值 × 252 / H（Gate 1/2 阈值同尺度，1.8×0.002×252/H）
- Style-Matched EW = 行业 × 市值三档，单元格 <5 只跳过，单元格收益等权平均
- 双流动性门槛：正式 v7 已分别运行 tier_amt65 与 tier_amt130；本报告为 **amt130** 档，另一档见 `GOT_V7_PHASE2_AMT65.md`；两档 Gate 2 均 FAIL。
- Arm3 B 指示项：高压缩（top 1/3）× 温和冲击（P50–P85）；A/C 方向因子按 NEGATIVE_FEATURES 翻转
- Phase 3 独立排雷：H=15，剔除综合风险最差 20%，成本 0.20%，不占用多头名额
- 截面行业归属为静态 tdxhy.cfg 快照（非历史 PIT）；30m 入场价 14:00 VWAP 代理
- 全部输出写 data/_replay/**；不触碰生产表、GOT 归档与通知链路
