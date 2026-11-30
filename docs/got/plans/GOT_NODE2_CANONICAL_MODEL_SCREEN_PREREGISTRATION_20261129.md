# GOT Node 2 canonical 模型筛选预注册（2026-11-29）

- 状态：**executed_exploratory**（结果见 `GOT_NODE2_CANONICAL_MODEL_SCREEN_REPORT_20261129.md`）
- 性质：**exploratory model screen**；不是确认性评估
- 上游：`GOT_NODE2_CANONICAL_SUPERVISED_REPORT_20261129.md`（线性 L2 无增量）
- 目的：在冻结的 71 组 canonical 分数上，比较 5 类模型 + top-k 子集，
  看是否存在**CV**优于 ma60/等权的候选；2026 只作诊断。

## 0. 约束

- 71 组、80 canonical 单元、结构全部冻结；不做 2^71 子集搜索；
- 子集只通过 **L1/EN 内嵌**或 **within-fold top-k** 产生；
- 模型/超参/子集**只用 train purged CV 选**；
- 2026 不参与任何选择；所有 2026 读数标 `diagnostic_only`；
- 确认仍需 2026-11-09 之后 ≥60 交易日或未参与选择的 walk-forward。

## 1. 模型族（固定）

| 家族 | 实现 | 网格 |
|---|---|---|
| `l2_logistic` | LogisticRegression(l2, lbfgs) | C ∈ {10, 1, 0.1}（λ=1/C） |
| `l1_logistic` | LogisticRegression(l1, liblinear) | C ∈ {0.01, 0.1, 1} |
| `elasticnet` | SGDClassifier(log_loss, elasticnet, l1_ratio=0.5) | alpha ∈ {1e-5, 1e-4, 1e-3} |
| `hist_gbdt` | HistGradientBoostingClassifier(depth=3, lr=0.05, 200 iters, l2=1) | 固定 |
| `regime_l2` | L2 logistic on [X, X·1(bear)] | C ∈ {10, 1} |
| `topk_l2` | 折内按 \|coef\| 取 top-k，再拟合 L2(C=10) | k ∈ {10, 20, 40} |

- 全部 class-balanced 0.5/0.5；
- 特征为 71 组分数，缺失填 0.5；当日可用组 <80% 的样本剔除；
- 71 全特征 L2 对应 `topk_l2 k=71` 的参照。

## 2. CV

- 4 折按日 purged，embargo 5 日；与监督层预注册一致；
- 指标：验证日逐日 precision@30 的均值；
- 每个家族取 CV 最优超参；家族间取 CV 最优；
- 并列：特征数少者优先，再取较大正则（较小 C / 较大 alpha）。

## 3. 2026 诊断

- 每个家族的 CV 最优配置在 `fit_days` 重拟合，报 2026 precision@30；
- 同时报 vs ma60 / 71 组等权的 Δ、CI95、p；
- **不据 2026 重选**；跨家族取 max 的 2026 数字有选择偏差，报告中明示。

## 4. 判定

- `cv_candidate_found`：存在家族 CV > max(ma60, 等权)；
- `no_cv_candidate`：全部不超；
- 任何情况都**不是确认**；状态只能是 `exploratory_screen`。
- 若 CV 候选的 2026 也为正，仅标记 `eligible_for_fresh_confirmation`；
  fresh window 未到之前不改生产、不进 shadow。

## 5. 风险

1. 6 个家族 × 多超参 = 多重比较；CV 最大值本身有乐观偏差；
2. 2026 已烧；即使某家族 2026 为正，也不能当确认；
3. GBDT 在 351 个有效交易日上易过拟合；CV 会显示，但不能靠 2026 救；
4. top-k 的折内排序仍是有偏选择，CV 只降低不消除。

## 6. 产物

- 脚本：`scripts/audit_node2_canonical_model_screen.py`
- JSON：`data/_replay/node2_canonical_model_screen.json`
- 报告：`GOT_NODE2_CANONICAL_MODEL_SCREEN_REPORT_20261129.md`
