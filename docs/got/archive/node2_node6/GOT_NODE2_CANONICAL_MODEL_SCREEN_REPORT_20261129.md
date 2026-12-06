# GOT Node 2 canonical 模型筛选结果（2026-11-29）

- 状态：**cv_candidate_found**（仅 GBDT 为正诊断；**未确认**）
- 预注册：`GOT_NODE2_CANONICAL_MODEL_SCREEN_PREREGISTRATION_20261129.md`
- 尺度修正：`GOT_NODE2_CANONICAL_SCALE_FIX_ADDENDUM_20261129.md`
- 脚本：`scripts/audit_node2_canonical_model_screen.py`
- JSON：
  - 宽网格（L2/L1/EN/regime/top-k）：`data/_replay/node2_canonical_model_screen_wide.json`
  - GBDT 修正（early_stopping=False）：`data/_replay/node2_canonical_gbdt_fixed.json`
- 性质：exploratory screen；2026 仅诊断；无生产改动

## 0. 一句话结论

> 6 个模型族里，只有 **HistGBDT** 的 2026 诊断为正：
> **18.694% vs ma60 16.683%（+2.01pp）**，但 CI95 [−2.53, +6.20] 跨 0；
> vs 71 组等权 +2.88pp，CI [0.07, +5.54]，刚过 0。
> 线性/稀疏/子集模型全部 OOS 为负。
> GBDT 是 **CV 选出的候选**，不是确认结果；需要 fresh window。

## 1. 尺度修正

旧样本权重总和≈1，使有效正则≈C/n；L1/EN 全零、L2 近等权。
修正为总和=n 后重跑；旧监督层读数作废（见 V2 报告）。
GBDT 额外修正 `early_stopping=False`，确保按 200 轮固定训练。

## 2. CV（4 折 purged，embargo 5）

| 家族 | 最优配置 | 非零 | CV precision@30 |
|---|---|---|---:|
| **hist_gbdt** | depth3 / lr0.05 / 200 / l2=1 | — | **12.906%** |
| elasticnet | alpha=1e-4 | 64.8 | 12.859% |
| topk_l2 | k=20 | 20 | 12.336% |
| l2_logistic | C=1 | 71 | 12.270% |
| l1_logistic | C=0.01 | 40.2 | 12.270% |
| regime_l2 | C=1 | 142 | 11.396% |
| ma60 | — | — | 12.099% |
| 71 组等权 | — | — | 12.289% |

GBDT 对等权 +0.62pp；EN 对等权 +0.57pp；其余不超等权。

## 3. 2026 诊断（199 日）

| 家族 | OOS precision@30 | Δ vs ma60 | CI95 | Δ vs 等权 |
|---|---:|---:|---|---:|
| **hist_gbdt（fixed）** | **18.694%** | **+2.010pp** | [−2.53, +6.20] | **+2.881pp** |
| l1_logistic | 14.104% | −2.580pp | [−7.96, +2.21] | −1.709pp |
| elasticnet | 13.786% | −2.898pp | [−7.67, +1.56] | −2.027pp |
| l2_logistic | 13.719% | −2.965pp | [−7.89, +1.57] | −2.094pp |
| topk_l2 (k=20) | 13.283% | −3.400pp | [−8.54, +1.27] | −2.529pp |
| regime_l2 | 12.881% | −3.802pp | [−8.90, +1.04] | −2.931pp |
| ma60 | 16.683% | — | — | — |
| 71 组等权 | 15.812% | — | — | — |

- GBDT vs ma60 的 p=0.196；vs 等权 CI 下界 +0.07pp，边缘。
- 宽网格 GBDT（early_stopping=auto）为 CV 12.982% / OOS 18.057%（+1.37pp）；
  固定 200 轮后 CV 略降、OOS 略升，结论方向不变。

## 4. 判定

- `cv_candidate_found`：GBDT 是 CV 最优，2026 诊断唯一为正；
- **不是确认**：2026 已烧、6 个家族多重比较、vs ma60 CI 跨 0；
- GBDT 标记 `eligible_for_fresh_confirmation`：
  冻结配置（71 组、depth3/lr0.05/200/l2=1/early_stopping=False），
  等 2026-11-09 之后 ≥60 交易日（或未参与选择的 walk-forward）；
- 确认窗口到达前：不改生产、不进 shadow、不改 `_pre_rank_features`；
- 不在 2026 上调参/换种子重挑。

## 5. 线性与子集模型的结论

- L1 选 ~40–46 个特征、EN 选 ~65 个、top-20 子集：**OOS 全负**；
- 子集拟合没有救回线性模型；信号不在“选哪些组”上；
- 非线性/交互（GBDT）是唯一正诊断，但样本外证据仍弱。

## 6. 下一步

1. 冻结 GBDT 配置与 71 组结构，等待 fresh window；
2. 若要提高把握，可预注册一个 GBDT 集成（多种子/深度）作为**同一候选**的稳健性检查，
   但不得用 2026 选；
3. 或换特征基（DDE/涨停/舆情/行业相对），而不是继续在 71 组上筛模型。

## 7. 验证

- 尺度修正：两处 `_sw` 总和=n；L1/EN 不再全零；
- GBDT `early_stopping=False`，200 轮固定；
- CV 按日 purged；2026 未参与选择；
- 旧宽网格 JSON 改名 `_wide`，未被覆盖。
