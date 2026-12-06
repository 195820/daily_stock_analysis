# GOT Node 2 canonical 监督层结果 v2（尺度修正后，2026-11-29）

- 状态：**stop_no_supervised_increment**
- 预注册：`GOT_NODE2_CANONICAL_SUPERVISED_PREREGISTRATION_20261129.md`
- 尺度修正：`GOT_NODE2_CANONICAL_SCALE_FIX_ADDENDUM_20261129.md`
- 脚本：`scripts/audit_node2_canonical_supervised.py`
- JSON：`data/_replay/node2_canonical_supervised.json`（已覆盖为修正后结果）
- 旧报告：`GOT_NODE2_CANONICAL_SUPERVISED_REPORT_20261129.md`（**superseded**）

## 0. 一句话结论

> 修正样本权重尺度后，71 组 L2 logistic 的 **CV 12.267% 低于等权 12.289%**，
> 2026 诊断 **13.719% vs ma60 16.683%（−2.96pp）**。
> 旧“CV 微过 +0.35pp”是**约 n 倍过正则**的伪影；修正后连 CV 都不过。

## 1. 修正了什么

旧实现 `w_pos=0.5/n_pos, w_neg=0.5/n_neg`，权重总和≈1。
sklearn 目标 `½‖w‖² + C·Σ sw_i·loss_i` 因此被整体缩小 n 倍，
等价于有效正则 `C_eff=C/n`。后果：

- L1/EN 全零；
- L2 的 λ=0.1（C=10）实际 C_eff≈8e-5，权重极平（max 0.094），接近等权；
- 旧 CV/ OOS 读数无效。

修正：`w_pos=0.5·n/n_pos, w_neg=0.5·n/n_neg`，权重总和=n。
λ 网格不变（`1/λ∈{100,10,1,0.1}`），重新选 λ。

## 2. CV（修正后）

| λ | C | CV precision@30 |
|---:|---:|---:|
| 0.01 | 100 | 12.2289% |
| 0.1 | 10 | 12.2288% |
| **1.0** | **1** | **12.2668%** |
| 10.0 | 0.1 | 12.2188% |
| ma60 | — | 12.0988% |
| 71 组等权 | — | **12.2887%** |

- 最优 λ=1.0，但 **低于等权 0.02pp**；`pass_vs_baselines=False`。
- 对 ma60 仅 +0.17pp，小于折间波动。

## 3. 2026 诊断（199 日）

| 方案 | precision@30 |
|---|---:|
| 监督 logistic（λ=1.0） | **13.719%** |
| 71 组等权 | 15.812% |
| ma60 | **16.683%** |

| 差 | Δ | CI95 | p |
|---|---:|---|---:|
| vs ma60 | **−2.965pp** | [−7.89, +1.57] | 0.896 |
| vs 等权 | **−2.094pp** | [−5.51, +1.22] | — |

- 样本内 15.755%，CV 12.267%，2026 13.719%：明显过拟合；
- 权重 max |w|=1.064（旧 0.094），模型更有表达力，但泛化更差。

## 4. 决策

- `stop_no_supervised_increment`：修正后 CV 不过等权，OOS 更差；
- 旧报告的“CV 微过”作废；
- 不在 2026 上调 λ/换模型重挑；
- 继续只走“换特征基 + fresh window”。

## 5. 验证

- 首跑 `y_set` 行索引 bug 已修；
- 尺度修正为两处 `_sw`（监督/筛选）；
- 数据集、结构、预注册/修正案 sha256 写入 JSON；
- 2026 未参与 λ 选择。
