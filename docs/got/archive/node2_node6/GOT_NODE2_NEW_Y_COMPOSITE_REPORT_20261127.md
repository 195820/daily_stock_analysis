# GOT Node 2 新 Y 复合报告（2026-11-27）

> **注意：本报告为修正前版本（CV 无 purge/embargo；newY 复用 full sample 的 U5 top30）。**
> 修正后的重跑见 `GOT_NODE2_NEW_Y_COMPOSITE_V2_REPORT_20261127.md`。
> 本报告的 newY 数值不再作为确认性读数；保留用于对照。

- 日期：2026-11-27
- 状态：offline only；**不切生产、不改 `_pre_rank_features`、不写 DB/归档**
- 预注册：`docs/got/plans/GOT_NODE2_NEW_Y_COMPOSITE_PREREGISTRATION_20261127.md`
- 上游：
  - `GOT_NODE2_YS_TARGET_VALIDATION_20261127.md`（Y_high = 每日 U5 top30）
  - `GOT_NODE2_FULL_SAMPLE_COMPOSITE_REPORT_20261127.md`（V3 冻结基准）
  - `GOT_NODE2_WEIGHTED_COMPOSITE_V3_REPORT_20261126.md`（V3 已 STOP）

## 1. 直接回答

**做了。** 上一轮只做了“V3 冻结权重”的事后基准；本轮按你的前提重新做了新 Y 复合：

- **只复用 V3 的 9 簇成员表**；
- **不复用** V3 的 reps、weights、IC、λ、holdout 结果；
- 新 Y = 每日 U5 top30；
- train 2024-07-17~2025-12-31（356 日）；OOS 2026-01-01~2026-11-02（199 日）；
- 代表/λ/权重全部只在 train 上选；2026 不参与任何选择。

结论：**新 Y 复合仍然没有超过 ma60**。

- `newY_cluster9`（9 簇均值 + 新 Y 权重）：full 13.22%、train 12.49%、OOS 14.52%；OOS vs ma60 **−2.16pp，CI [−6.73, +2.11]，p_lt0=0.17**；没有正增量。
- `newY_rep9`（9 个 train-only 新 Y 代表 + 新 Y 权重）：full 11.74%、train 11.22%、OOS 12.68%；OOS vs ma60 **−4.00pp，CI [−7.72, −0.60]，p_lt0=0.01**；显著更差。
- ma60 仍为 full 13.48%、train 11.69%、OOS 16.68%。
- **口径审计（2026-11-27）**：full sample panel 与 newY 脚本共用
  `audit_node2_full_sample_factor_panel._load_data()`；两者的 `y_set` 都是每日
  U5 top30。**ma60 的 13.48/16.68 相同是同一 Y 的构造结果，不是两个 Y 的独立读数。**
  新 Y 只在相对 V3 `quiet8` 的意义上是新的；相对 full sample 面板不是。详见
  `GOT_NODE2_COMPOSITE_AUDIT_20261127.md`。
- **Y 更新时间线**：V3 的 Y 是 `quiet8` → YS 定稿 `Y_high = 每日 U5 top30`
  （这一步才是 Y 更新）→ full sample panel 用 `Y_high` → newY composite 仍用
  `Y_high`，只是重拟合 cluster9/rep9 权重。**newY 不是第二次换 Y。**
- 同一 ma60 分数、同窗口、仅换标签时：`quiet5` full precision/recall **3.19%/23.31%**、
  OOS **3.51%/21.00%**；`abs5` full **8.98%/28.88%**、OOS **9.96%/33.35%**。
  V3 quiet8 的 ma60 28.31% 是另一个 44 日 holdout，不能与 U5 的 16.68% 直接比。
- 旧 V3 logit **11.89% 是 V3 冻结权重迁移到 U5 的分数**，不是 V3 自己的 quiet8
  OOS（15.72%）；V3 quiet8 的 ma60 是 28.31%。两者不可直接比较。

- **16% 不是新 Y 异常**：Phase 6c 生产短名单的 quiet8 population recall 在 OOS 是 **16.64%**（all 15.76%，CI [11.78, 20.05]，随机 8.47%）；新 Y ma60 OOS 16.68%、full 13.48%，同一量级。旧 V3 的 28.31% 是不同目标/窗口，不能拿来当“从 28 掉到 16”的参照。
- **但按高召回验收，ma60 不合格**：K=30 只 16%，K=50 也只有 23.9%，且 selected raw net 始终在 0 附近（见 §3.5）；16% 是这套排序的常态弱信号，不是可以签收的水平。
- 因此：**复用聚簇、拿新 Y 重选代表和权重复合，这一步本身成立；但重拟合后的复合没有生产价值，不换 ma60。ma60 保留只是 incumbent，不是“合格”。**

## 2. 方法（与预注册一致）

### 特征

- 9 簇来自 V3 `final.cluster_members`，只作为固定分组。
- **Primary `newY_cluster9`**：每簇成员 `x` 等权均值 → 9 维特征；不选代表、不读旧 IC/权重。
- **Secondary `newY_rep9`**：每簇只用 train 356 日选一个代表：
  - 逐日 Spearman(`x_f`, `U5`) → 取 train 日均 rank IC 最高者；tie 按 key 字典序；
  - 完全不看 2026，也不看旧 Y 的 rep/IC。

### 模型

- 标签：每日 U5 top30 = 1，其余 0。
- 非负 logistic，L2 只罚权重，截距自由；全局类别平衡（正/负总权重各 0.5）。
- λ 网格 `0.01/0.1/1/10`；**train-only 4 折 expanding CV**（训练截止 40/55/70/85%，验证紧随 15%）；
- CV 指标：验证日 precision@30；选平均最高 λ（tie 取小）；
- 最终用全部 356 train 日拟合；OOS 只评估，不参与任何选择。
- 分数 = logit；每日 top30；K 不调。

## 3. 结果

### 3.1 主表（train / OOS）

| score | full prec% | train prec% | OOS prec% | OOS Δ vs ma60 [CI95] | p_lt0 | q_BH | Y&S full% | Y&S OOS% |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `ma60` | 13.48 | 11.69 | 16.68 | — | — | — | 6.62 | 6.90 |
| `newY_cluster9` | 13.22 | 12.49 | 14.52 | −2.16 [−6.73, +2.11] | 0.17 | 0.99 | 6.09 | 6.86 |
| `newY_rep9` | 11.74 | 11.22 | 12.68 | **−4.00 [−7.72, −0.60]** | **0.01** | 0.99 | 6.42 | 7.23 |
| `c_mom10` | 14.39 | 13.46 | 16.06 | −0.62 [−3.52, +1.98] | 0.33 | — | 6.76 | 7.34 |
| `v3_logit` | 10.55 | 9.80 | 11.89 | **−4.79 [−9.00, −0.87]** | 0.01 | — | 5.92 | 6.82 |
| `cluster_equal_retained` | 10.56 | 10.10 | 11.37 | **−5.31 [−10.30, −0.80]** | 0.01 | — | 5.18 | 6.31 |

- q 是两个新 Y 复合的正向改善 BH-FDR（full/OOS 分开）；负向看 `p_lt0`/CI，不用 `p_gt0`。
- **召回率口径**：Y_high = 每日 U5 top30，K=30；`recall30 = |top30_candidate ∩ top30_Y| / |top30_Y|`，且 `|top30_Y|=30`，所以 **recall30 ≡ precision30**。上表的 precision 就是高收益板块召回率（full/train/OOS 分别读）。
- `newY_cluster9` full Δ vs ma60 为 **−0.26pp [−2.56, +2.08]，p_lt0=0.43**；OOS −2.16pp，CI 跨 0；既没有正增量，也没有显著更差。
- `newY_rep9` OOS CI 全在 0 以下（显著更差）；full 也偏负（−1.74 [−3.65, +0.10]）。
- `newY_cluster9` 的 full/OOS 都不如 ma60；它的 rankIC 为 **−0.03**，ma60 为 0.015——precision 接近但排序质量更差。

### 3.2 新 Y 的 λ / CV

| model | chosen λ | CV prec@30% | full prec% | OOS prec% |
|---|---:|---:|---:|---:|
| `newY_cluster9` | 0.01 | 11.36 | 13.22 | 14.52 |
| `newY_rep9` | 10.0 | 10.62 | 11.74 | 12.68 |

- cluster9 的 CV 11.36 低于 ma60 train 11.69；虽然 full/train 的 in-sample 12.49 高于 ma60，OOS 没有延续。
- rep9 的 λ=10 把所有 reps 压成接近等权；CV/全样本/OOS 都弱。
- **λ 敏感性（cluster9，同一特征/同一 train）**：λ=0.01/0.1/1/10 的 OOS recall 分别为 **14.52/14.10/14.04/14.02**，full 为 **13.22/12.82/12.72/12.68**；λ=0.01 是网格最低点，CV 仅比 0.1 高 0.37pp，权重幅度变化很大。**召回率结论（均低于 ma60 16.68）对 λ 不敏感，但权重结构不应视为稳定结论**；λ=0.01 可能欠正则。

### 3.3 新 Y 的簇权重（cluster9）

簇标签顺序：`1,2,3,4,5,6,8,9,10`；截距 **−0.412496**。

| 簇 | 权重 | 说明 |
|---:|---:|---|
| 1 | 0 | `c_reversal_5`/`b_ambush_low_position_60` |
| 2 | 0.211982 | 低波/ATR+埋伏（含 `b_vol20`/`c_atr14_pct`） |
| 3 | 0.177931 | `b_vcv20` |
| 4 | 0.012699 | `c_pv_corr_20` |
| 5 | 0.025659 | 广度/背离 |
| 6 | **0.328014** | 动量/价量（含 ma60、c_mom10、b_ma20、e_market） |
| 8 | 0.027905 | `b_ambush_probe_score` |
| 9 | 0.027490 | `b_launch_trigger` |
| 10 | 0 | `d_adx14` |

- 新 Y 重新拟合把主要权重给 **簇 6（动量）> 簇 2（风险/埋伏）> 簇 3（量价一致性）**；簇 8/9 很小，簇 1/10 为 0。
- **权重稳定性警告**：上表是 λ=0.01（网格最低点）的解；λ=0.1/1/10 下权重幅度缩小一个数量级以上（见 §3.2），簇 2/3/6 的相对大小也会变化。**只把这组权重当诊断，不要当成稳定结构/生产权重**；能稳定复现的是“低于 ma60”的召回率结论。
- 这与 V3 的“保留 2/6/8/9 + rep 权重”不同，说明**新 Y 确实改变了权重结构**；但改变后仍不足以超过 ma60。
- 簇 3 在 V3 被“无正 IC 成员”淘汰，新 Y 给了 0.178 权重；但它是单成员 `b_vcv20`，full precision 9.74，权重主要来自 train 的拟合噪声/交互，不能单独当 alpha。

### 3.4 新 Y 代表（rep9）

按簇顺序 `1,2,3,4,5,6,8,9,10`：

`c_reversal_5`、`b_ambush_composite_4d`、`b_vcv20`、`c_pv_corr_20`、`breadth_price_divergence_20`、`b_ma_order`、`b_ambush_probe_score`、`b_launch_trigger`、`d_adx14`

- 这些是 **train-only 新 Y rankIC** 选出的代表，不是 V3 的 reps；说明“前版 Y 的因子结果没有复用”。
- rep9 的 λ 被 CV 选到 10，权重全部约 1e-4；模型近似等权，OOS 12.68，显著低于 ma60。
- 代表选择本身没有带来稳定增量；cluster9 的簇均值反而更稳。

## 3.5 K 敏感性：16% 不是“新 Y 异常”，但确实不够用

同一分数，只改入选数量 K（Y 仍为每日 top30；recall = 命中/30，selected net = 入选板块 raw excess−0.2%）：

| K | ma60 full recall% | ma60 OOS recall% | ma60 full net% | ma60 OOS net% |
|---:|---:|---:|---:|---:|
| 5 | 2.50 | 3.07 | −0.38 | −0.25 |
| 10 | 5.12 | 6.58 | −0.15 | +0.03 |
| 20 | 9.52 | 11.91 | −0.11 | −0.00 |
| 30 | 13.48 | 16.68 | −0.09 | +0.01 |
| 50 | 20.27 | 23.94 | −0.09 | −0.02 |

- 随机 recall 约 `K/350`：K=30 约 8.5%，K=50 约 14.2%；ma60 K=50 也只有 23.9%。
- **K 放大只能把 recall 从 16% 拉到 24%，selected raw net 始终在 0 附近**；K=5/10 的 precision 15–20% 但 recall 仅 2.5–6.6%，selected net 仍为负。
- 没有哪个 K 同时给出“高召回 + 正 raw 收益”；16% 不是数据 bug，而是这套排序本身的弱信号。

## 4. 为什么仍未超过 ma60

1. **新 Y 的聚类均值特征信息量有限**：cluster9 OOS 14.52；V3 冻结权重迁移到 U5 为 11.89；ma60 16.68；簇 6/2/3 权重已给到，仍差 2pp 以上。
2. **train 拟合有改善、OOS 没有延续**：cluster9 train 12.49 > ma60 11.69，但 OOS 低于 ma60；9 个簇特征在 356 日上仍可能过拟合/regime 偏移。
3. **rankIC 不支持**：cluster9 full rankIC −0.03，ma60 +0.015；precision 接近但排序质量差。
4. **rep9 更差**：train-only rankIC 代表 + L2 λ10 近似等权，OOS 12.68，显著低于 ma60；不能替代。
5. **V3 权重迁移仍差**：V3 logit→U5 11.89、保留簇等权→U5 11.37；这是迁移测试，不是 V3 自己的 quiet8 OOS（15.72）或 V3 quiet8 的 ma60（28.31）。

## 5. 判定

- **ma60 仍是生产 incumbent，但不是合格选择器**：K=30 OOS recall 16.68%、K=50 23.94%，selected raw net 始终在 0 附近；按高召回/收益验收**不合格**。保留它只是因为目前没有验证通过的替代，不是因为它达标。
- **不切新复合**：cluster9 OOS 14.52、rep9 12.68，均低于 ma60，且 cluster9 权重不稳定。
- **不换 c_mom10**：full 14.39 但 OOS 16.06 低于 ma60 16.68；full +0.91pp CI [−0.55,+2.30]，q=0.67；不显著。
- **聚簇可复用，但新 Y 复合未成功**：cluster9 已用新 Y 重选权重；结果没有正增量；rep9 显著更差。
- 若继续，只能**新数据前瞻验证或重新设计 selector/验收口径**；不能用本轮 OOS 反复调代表/λ/簇，也不能把 2026 当新鲜 OOS。
- 生产零改动。

## 6. 限制

- 2026 已被前序研究看过；本 OOS 是**事后 OOS**，不是新鲜独立样本。
- **CV 未 purge/embargo**：`_cv_model` 直接用 `train_days[:cut]`，没有剔除标签窗口伸进验证日的最后 5 日；最终 train/OOS 边界也没有 drop 最后 5 日。`newY_rep9` 的代表还用全部 356 个 train 日选，再做同一 train 的 CV。λ/代表的 CV 读数偏乐观；本报告只能 exploratory。详见 `GOT_NODE2_COMPOSITE_AUDIT_20261127.md`。
- **precision = recall**：`Y_high` 每日恰好 30 个正例且 K=30，两者是同一个命中率，不是两个独立指标。
- 簇成员表来自 V3，可能包含 2026 信息；按用户前提复用，但严格说不是完全干净的先验结构。
- 555 有效日；2024 仅 H2；2026H2 83 日；λ CV 只有 4 折、356 日 train。
- cluster9 是簇均值等权 + 9 维 logistic；没有搜索新因子/新簇数/新 S/T 阈值。
- 不含 T；T 联合仍是 104 日 `node2_s_t_joint_factor.json`，不可外推到全样本。
- 描述性/exploratory；不构成生产变更。

## 7. 复现

```bash
python scripts/audit_node2_new_y_composite.py \
  --json data/_replay/node2_new_y_composite.json
```

- JSON：train/OOS 摘要、CV、λ、簇权重、rep9 代表、full/OOS block CI、BH q、V3 对照。
- 脚本：`scripts/audit_node2_new_y_composite.py`
- 预注册：`GOT_NODE2_NEW_Y_COMPOSITE_PREREGISTRATION_20261127.md`
