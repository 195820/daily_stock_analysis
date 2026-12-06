# GOT Node 2 Gap Filter 预注册（2026-11-30）

- 性质：offline exploratory；不切生产、不改 `_pre_rank_features`、不写 DB/归档。
- 问题：训练时剔除中间带（top30/top20 与 bottom50 之间），能否在相同池大小下提高 top30 召回？

## 变体

| 变体 | 正样本 | 负样本 | 剔除 |
|---|---|---|---|
| `nogap` | top30（现有 Y_high） | 其余全部 | 无 |
| `gap30` | top30 | bottom 50% | 排名 30%–50% |
| `gap20` | top 20% | bottom 50% | 排名 20%–50% |

## 固定协议

- 同一面板、47 旧因子 + 25 经典因子、80 单元、4 folds、embargo 5、同一 seed、同一 GBDT 参数；
- **训练掩码只影响拟合**；评估用全部 valid 行（中间带仍参与评估，只是不参与训练）；
- 指标：
  - `τ=0.5` 的 top30 recall / 池大小 / precision；
  - 固定 `K=100/150` 的 top30 recall；
  - top20 recall 作为次指标（`gap20` 的正样本）；
- 2026 是 diagnostic；生产零改动。

## 假设（先冻结）

- **H1**：`gap30` 的 OOS top30 recall@K=100 或 K=150 相对 `nogap` 提升 **≥2pp**；
- **H2**：`gap20` 的 top30 recall 不劣于 `gap30`（差 ≤1pp），且 top20 recall 更高。

## 决策

- H1 成立且分月方向一致 → 作为下一轮候选；否则不采纳；
- H2 只作解释，不单独触发采纳；
- fresh window（2026-11-09 之后 ≥60 日）才能确认。
