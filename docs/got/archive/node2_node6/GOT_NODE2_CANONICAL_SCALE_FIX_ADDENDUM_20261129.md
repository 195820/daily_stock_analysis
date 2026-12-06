# GOT Node 2 canonical 模型筛选：样本权重尺度修正（2026-11-29）

- 状态：**preregistered_amendment**
- 触发：模型筛选首跑发现 L1/ElasticNet 全部系数为 0，L2 权重极平；
  定位为**样本权重尺度 bug**，不是数据/特征问题。

## 1. bug

原实现使用 class-balanced 权重：

```text
w_pos = 0.5 / n_pos
w_neg = 0.5 / n_neg
```

权重总和 ≈ 1。sklearn 的目标是：

```text
min_w  1/2 ||w||^2 + C * Σ_i sw_i * loss_i
```

权重总和为 1 时，损失项被整体缩小约 **n 倍**，等价于有效正则 **C_eff = C / n**。
后果：

- L1 / ElasticNet 在 C≤1 / alpha≥1e-5 下把全部系数压成 0；
- L2 的 λ=0.1（C=10）实际 C_eff≈8e-5，模型接近等权；
- 旧监督层 `CV 12.445% / OOS 15.628%` 是在**约 n 倍过正则**下得到的，
  其 λ=0.1 选择无效。

## 2. 修正

权重改为总和 = n：

```text
w_pos = 0.5 * n / n_pos
w_neg = 0.5 * n / n_neg
```

这样 `C * Σ sw_i loss_i = C * n * mean_loss`，与无权重的标准尺度一致，
class balance 仍为 0.5/0.5。

## 3. 网格调整

旧网格是在 1/n 尺度下设计的，修正后按标准尺度扩网格：

| 家族 | 新网格 |
|---|---|
| L2 | C ∈ {0.1, 1, 10, 100} |
| L1 | C ∈ {0.01, 0.1, 1, 10, 100} |
| ElasticNet | alpha ∈ {1e-2, 1e-3, 1e-4, 1e-5, 1e-6} |
| Regime L2 | C ∈ {1, 10, 100} |
| top-k L2 | C=10，k ∈ {10, 20, 40} |

监督层 L2 的 λ 网格不变（`1/λ ∈ {100,10,1,0.1}`），修正后重新选 λ。

## 4. 失效与重跑

- 旧监督层 JSON/报告：**superseded**（尺度 bug）；
- 旧模型筛选 JSON：**superseded**（L1/EN 全零、L2 过正则）；
- 两个脚本修正权重后重跑；
- 选择规则不变：train purged CV；2026 仅 diagnostic；不做 2026 重选；
- fresh window 确认要求不变。

## 5. 影响声明

这是**实现 bug 修复**，不是看到 2026 结果后的调参：
L1/EN 全零是先验不可接受的退化，定位到权重尺度，修正后按标准尺度重跑。
旧结果保留为历史，不再引用。
