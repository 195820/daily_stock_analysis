# GOT Node 2 新 Y 复合 v2 报告（2026-11-27）

- 日期：2026-11-27
- 状态：offline / exploratory；**不切生产、不改 `_pre_rank_features`、不写 DB/归档**
- 预注册：`docs/got/plans/GOT_NODE2_NEW_Y_COMPOSITE_V2_PREREGISTRATION_20261127.md`
- 审计：`docs/got/plans/GOT_NODE2_COMPOSITE_AUDIT_20261127.md`
- 上一版：`docs/got/plans/GOT_NODE2_NEW_Y_COMPOSITE_REPORT_20261127.md`（未 purge；不再作为确认性读数）

## 1. 修正内容

与原版相比，只改三处口径：

1. **CV/最终训练 purge = 5 个交易日**：验证段前的最后 5 个训练日剔除；最终 train 用
   `train_days[:-5]`（U5: 351 日），OOS 不参与选择。
2. **代表选择嵌套**：`rep9` 在每折训练段内重选代表，最终代表只用 purge 后的 train。
3. **target 显式化**：同一脚本分别跑 `u5_top30`（primary）、`quiet5`、`abs5`；
   每个 target 只用同 target 的 ma60 对照；不把不同 target 的 ma60 混读。

## 2. `u5_top30`（primary，U5 top30）

- 555 日；train 356、最终 fit 351、OOS 199；purge 5。
- λ：cluster9=0.01，rep9=0.01。

| score | full prec@30 | OOS prec@30 | full recall | OOS recall | OOS Δ vs ma60 | OOS CI |
|---|---:|---:|---:|---:|---:|---:|
| `cluster9` | 13.22% | 14.29% | 13.22% | 14.29% | **−2.40pp** | [−7.05, +2.05] |
| `rep9` | 12.10% | 12.88% | 12.10% | 12.88% | **−3.80pp** | [−7.59, −0.47] |
| `ma60` | 13.48% | **16.68%** | 13.48% | 16.68% | — | — |
| `c_mom10` | 14.39% | 16.06% | 14.39% | 16.06% | — | — |
| `v3_logit`（V3 权重→U5） | 10.55% | 11.89% | 10.55% | 11.89% | — | — |
| `cluster_equal_retained`（V3→U5） | 10.56% | 11.37% | 10.56% | 11.37% | — | — |

- **修正后仍没有正增量**：cluster9 OOS 14.29 < ma60 16.68；rep9 12.88，且 CI 全在 0 以下。
- 与未 purge 版相比：cluster9 OOS 14.52→14.29，rep9 12.68→12.88；结论不变。
- `v3_logit` 仍是 V3 冻结权重迁移到 U5 的分数，不是 V3 自己的 quiet8 OOS。

## 3. `quiet5`（旧 V3 风格 control）

- 252 日；train 157、最终 fit 152、OOS 95；purge 5。
- λ：cluster9=10，rep9=1。

| score | full prec@30 | OOS prec@30 | full recall | OOS recall | OOS Δ vs ma60 | OOS CI |
|---|---:|---:|---:|---:|---:|---:|
| `cluster9` | 3.08% | 2.91% | 14.07% | 14.20% | −0.60pp | [−1.93, +0.81] |
| `rep9` | 4.02% | 3.68% | 18.26% | 16.41% | +0.18pp | [−0.81, +1.40] |
| `ma60` | 3.19% | 3.51% | **23.31%** | **21.00%** | — | — |
| `c_mom10` | 2.87% | 2.67% | 18.73% | 16.71% | — | — |
| `v3_logit`（V3→quiet5） | 2.43% | 1.68% | 12.57% | 13.82% | — | — |

- 这是 **control**：ma60 的 precision 只有 3.19/3.51，但 recall 23.31/21.00；rep9
  precision 略高、recall 更低；没有稳定正增量。
- 与 U5 不可直接比；这里只证明“换 Y 后读数会变”。

## 4. `abs5`（≥8% control）

- 448 日；train 289、最终 fit 284、OOS 159；purge 5。
- λ：cluster9=1，rep9=0.01。

| score | full prec@30 | OOS prec@30 | full recall | OOS recall | OOS Δ vs ma60 | OOS CI |
|---|---:|---:|---:|---:|---:|---:|
| `cluster9` | 7.46% | 7.17% | 22.64% | 25.44% | **−2.79pp** | [−6.56, −0.06] |
| `rep9` | 9.05% | 9.37% | 26.59% | 30.00% | −0.59pp | [−1.82, +0.59] |
| `ma60` | 8.98% | **9.96%** | **28.88%** | **33.35%** | — | — |
| `c_mom10` | 8.32% | 7.80% | 28.86% | 30.69% | — | — |
| `v3_logit`（V3→abs5） | 5.56% | 4.63% | 14.70% | 15.81% | — | — |

- rep9 full precision 9.05 略高于 ma60 8.98，但 OOS 9.37 < 9.96、recall 更低；
  不构成替代。cluster9 OOS 显著为负。

## 5. 结论

- **CV purge 修正后，newY 复合仍无正增量**：U5 cluster9 OOS 14.29、rep9 12.88，
  都低于 ma60 16.68；rep9 的 OOS CI 下界 <0。
- **Y 口径已显式化**：U5/quiet5/abs5 分别用同 target 的 ma60；ma60 在不同 target 下
  的读数确实不同（13.48/16.68 vs 3.19/3.51 vs 8.98/9.96），证明之前“same ma60”
  是同一 Y 的复用，不是因子公式 bug。
- **ma60 仍是 incumbent，但按高召回验收不合格**：U5 OOS 16.68，K=50 23.94；
  quiet5/abs5 的 recall 分别 21.00/33.35；没有模型稳定超过它。
- **不切生产**；不换 c_mom10（OOS 16.06 < 16.68）；不复用 v3_logit。
- 修正版仍 exploratory：2026 是事后 OOS；簇结构来自 V3 旧 Y；controls 不报 Y&S；
  没有新数据前瞻验证。

## 6. 限制

- `cluster9/rep9` 的簇成员仍来自 V3 `quiet8` 聚类；newY 的权重/代表是 target-specific
  重拟合，但结构不是完全独立。
- U5 的 precision=recall（每日恰好 30 个正例、K=30）；control 的 precision/recall
  不同，表中分别列出。
- `quiet5`/`abs5` 未重算 S；不报 Y&S，避免把 U5 的 S 当成 control 的 S。
- 2026 已被前序研究看过；OOS 是事后 OOS。
- 不含 T；T 联合仍是 104 日数据，不可外推到全样本。

## 7. 复现

```bash
python scripts/audit_node2_new_y_composite_v2.py \
  --json data/_replay/node2_new_y_composite_v2.json \
  --targets u5_top30,quiet5,abs5 \
  --purge-days 5
```

JSON：`data/_replay/node2_new_y_composite_v2.json`
