# GOT Node 2 复合因子审计（2026-11-27）

- 日期：2026-11-27
- 状态：audit / offline only；**生产零改动**
- 触发：复核「不同 Y 给出同样的 ma60 很可疑」
- 范围：ma60 计算、Y 目标复用、复合权重计算、CV 切分、与 V3 的对比口径
- 相关：
  - `GOT_NODE2_NEW_Y_COMPOSITE_REPORT_20261127.md`
  - `GOT_NODE2_FULL_SAMPLE_FACTOR_PANEL_REPORT_20261127.md`
  - `GOT_NODE2_WEIGHTED_COMPOSITE_V3_REPORT_20261126.md`

## 1. 结论

1. **ma60 公式没有算错**。离线 `c_ma60_bias = close/ma60-1`，方向 `+1`；生产
   `_calc_ma60_bias` 同式。见 `scripts/audit_node2_factor_ceiling.py:118`、
   `src/got/node2/features.py:269-285`。
2. **同一个 ma60 分数在不同 Y 下本来就不变**；ma60 是固定特征，不参与 Y 拟合。
   变的是 **precision/recall**，因为标签集合变了。
3. **但全样本面板和新 Y 复合的 ma60 读数完全相同（13.48 / 16.68）不是巧合：
   两者用了同一个 Y。**
   - `audit_node2_full_sample_factor_panel._build_days` 把每日 U5 top30 写成 `y_set`
     （`scripts/audit_node2_full_sample_factor_panel.py:185-209`）。
   - `audit_node2_new_y_composite.main` 直接调用同一个 `_load_data()`
     （`scripts/audit_node2_new_y_composite.py:199-202`），再用 `days` 的 `y_set` 生成
     `y = _labels_for(days, ...)`；它**没有**构造第二个 Y。
   - 所以 full sample 与 newY 是**同一 Y_high**；ma60 相同是构造使然。
4. **“新 Y”只在相对 V3 `quiet8` 的意义上成立，不是相对全样本面板的新 Y。**
   V3 使用 `quiet8`（`build_dataset` 的 `labels[n]["quiet"]`），ma60 在那里的
   主读数是 28.31%（44 日 holdout），与 U5 top30 的 16.68% 不可直接比。
   时间线：V3 `quiet8` → YS 定稿 `Y_high = U5 top30` → full sample panel 使用
   `Y_high` → newY composite 仍使用 `Y_high`，只重拟合权重；**newY 不是第二次换 Y**。
5. **V3 logit 的 11.89% 是“V3 冻结权重迁移到 U5 的分数”，不是 V3 自己的
   quiet8 OOS（15.72%）；V3 的 ma60 quiet8 是 28.31%。** 报告需要分开标注。
6. **真正的方法问题：newY 的 CV 没有 purge/embargo，且代表选择用了全部 train
   再做 CV；这会使 λ/代表选择的 CV 读数偏乐观。** 本轮 OOS 仍是事后 OOS，
   只能 exploratory；下一轮必须先修切分再谈确认。
7. **复合权重方法本身是可解释的**：簇内等权均值 + 非负 logistic + L2；
   没有发现矩阵、梯度或符号错误。但它不是“IC/ICIR 加权”，也没有做嵌套 CV；
   不应当把 14.52% / 13.22% 当成对 ma60 的确认性失败或成功。

## 2. 联网核对：复合权重的常见计算方式

这一节只列与本项目相关的做法；不是“最优方法”排名。

| 方法 | 典型计算 | 优点 | 风险 |
|---|---|---|---|
| 等权复合 | `S_i,t = (1/F) Σ_f z_f,i,t` | 不估计权重，稳健；预测组合文献里很难被稳定打败 | 忽略因子 IC、相关性和时变 |
| IC 加权 | `w_f ∝ mean_t IC_f,t` | 把历史预测力放进权重 | IC 噪声大；正负/共线性未处理 |
| ICIR 加权 | `w_f ∝ mean(IC_f)/std(IC_f)` | 同时看稳定性 | 分母小会放大；仍需滚动/收缩 |
| 回归/非负回归 | `y = α + Σ β_f x_f + ε`，`β_f≥0`，加 L2/L1 | 可联合估计；可约束经济方向 | 过拟合、多重共线、样本外衰减 |
| PCA / 风险模型 | 先提主成分或风险因子，再加权 | 降相关；可解释性较弱 | 主成分不稳定；解释成本 |
| 聚类后复合 | 先按相关性分簇，簇内等权/代表，再簇间加权 | 降低共线性；保留组结构 | 簇结构随样本变；簇数需冻结 |
| 动态/滚动权重 | 滚动 ICIR、滚动线性回归、状态切换 | 适应因子失效/风格切换 | 换手、过拟合、权重噪声 |
| 约束/收缩 | 非负、和为一、向等权收缩、Lasso | 降低估计误差 | 约束错会引入偏差 |

文献侧的关键结论：

- Wang/Hyndman/Li/Kang 的预测组合综述：简单等权在大量实证中很难被复杂权重稳定打败；
  “forecast combination puzzle” 的核心就是最优权重的估计误差。非负约束、收缩、
  按表现/聚类加权都被讨论。见 [arXiv:2205.04216](https://arxiv.org/abs/2205.04216)。
- AlphaForge：用 IC/ICIR、RankIC/RankICIR 评价因子，并做**动态线性组合**；
  论文明确指出固定权重在风格切换下不够。见 [arXiv:2406.18394](https://arxiv.org/abs/2406.18394)。
- Dichtl/Drobetz/Wendt (2021)：在多重检验框架下，**naive equally weighted factor
  portfolio 不能被更复杂的配置策略稳定超过**。见
  [RePEc](https://ideas.repec.org/a/bla/eufman/v27y2021i1p20-58.html)。
- DeMiguel/Garlappi/Uppal (2009)：1/N 组合在估计误差下是强基准。见
  [RFS](https://academic.oup.com/rfs/article-abstract/22/5/1915/1592901)。
- OECD/JRC 复合指标手册：权重可以等权、PCA、回归、DEA 等；没有“唯一正确”的
  权重体系，必须报告敏感性。见
  [Step 6: Weighting](https://knowledge-for-policy.ec.europa.eu/composite-indicators/toolkit_en/navigation-page/10-step-guide_en/step-6-weighting_en)。

对本项目的含义：

- ma60 是**单因子基准**，不是复合权重；它不需要因为 Y 改变而改变分数。
- 复合模型（cluster9/rep9）才是 Y 依赖的；不同 Y 应改变它们的拟合权重。
- 如果目标是“高召回”，单因子 ma60 和当前 9 簇 logistic 都没有达到；
  这是能力问题，不是 ma60 公式错误。

## 3. 代码审计

### 3.1 ma60 公式与方向

```python
# scripts/audit_node2_factor_ceiling.py:118
FactorSpec("c_ma60_bias", "C_price_volume", +1, "close/ma60-1")

# src/got/node2/features.py:269-285
close = df["close"].iloc[-60:]
ma60 = float(close.mean())
return float(last / ma60 - 1.0)
```

- `+1` 方向：高乖离为高分；生产 `_pre_rank_features` 按 `ma60_bias` 降序。
- 离线 `x` 是截面 midrank（0-1），缺失填 0.5；midrank 单调变换不改变排序。
- 生产用原始值排序，离线用 midrank；并列/缺失时可能有极小差异，但不是符号或公式错误。
- `U5` 使用 T+1 open → T+5 close，benchmark 000905，20 日波动标准化；
  `Y_high` 是每日 U5 top30，不是 8% 绝对收益。

### 3.2 同一 Y 的证据

`newY` 的 Y 不是独立构造：

```python
# scripts/audit_node2_new_y_composite.py:199-202
dates, codes, ret, b, U, x, regime, days = _load_data()
train_days = [d for d in days if d["date"] <= TRAIN_END]
oos_days = [d for d in days if d["date"] >= OOS_START]
y = _labels_for(days, len(dates))
```

`_load_data()` 来自 full sample panel；其中 `_build_days` 已经定义：

```python
# scripts/audit_node2_full_sample_factor_panel.py:193-205
rank_rows = rows[ok]
order = np.argsort(-U[rank_rows])[:K]
y_rows = rank_rows[order]
...
"y_set": set(int(i) for i in y_rows.tolist()),
```

因此 full sample 与 newY 的 Y 集合完全一致；ma60 的 13.48/16.68 相同是预期。

### 3.3 真正换 Y 时 ma60 会变：同一分数、不同标签

同一 `c_ma60_bias` 分数、同一 555 日、同一 top30 选股，仅换标签集合
（同窗口，避免“不同窗口不可比”）：

| 标签 | full precision@30 | full recall | OOS precision@30 | OOS recall | 容量日 full/OOS |
|---|---:|---:|---:|---:|---:|
| `Y_high = U5 top30` | 13.48% | 13.48% | 16.68% | 16.68% | 555/199 |
| `quiet5`（旧 V3 风格） | 3.19% | 23.31% | 3.51% | 21.00% | 234/90 |
| `abs5`（≥8%） | 8.98% | 28.88% | 9.96% | 33.35% | 394/159 |

- 三行的 **ma60 分数和每日 top30 名单相同**；差异只来自标签。
- 所以“不同 Y 给出同样的 ma60”如果是说**分数**，这是设计；如果是说
  **precision/recall**，只有 Y 相同才会相同。
- V3 的 quiet8 ma60 28.31% 是另一个 44 日 holdout，不是这里的 23.31%；
  不能拿来和 U5 的 16.68% 直接比较。

### 3.4 与 V3 的对比口径

- V3：`quiet8` 目标；ma60 holdout **28.31%**；V3 logit holdout **15.72%**。
- newY 报告中的 `v3_logit`：把 V3 冻结权重直接应用到 **U5 top30**，得到 11.89%；
  这是**迁移测试**，不是 V3 自己的 quiet8 OOS。
- 因此：
  - 不要写“旧 V3 OOS 11.89%”；应写“V3 权重迁移到 U5 的分数 11.89%”。
  - 不要写“ma60 在 Y 变化后仍是 16.68%”；应写“full sample 与 newY 共用 U5，
    ma60 相同；V3 quiet8 的 ma60 是 28.31%，窗口/标签都不同”。

### 3.5 复合权重实现的核对

`fit_weighted_logistic`（`scripts/audit_node2_weighted_composite.py:575-618`）：

- 目标：加权 logistic NLL + `0.5*λ*||w||²`；
- 梯度：`Xᵀ(w_sample*(sigmoid(z)-y)) + λw`，截距梯度为残差和；
- 约束：`w≥0`，截距自由；L-BFGS-B；
- 评分：`z = Xw + b`，每日取 top30。

数学上没有发现梯度/符号错误。newY 的 `cluster9` 是 9 个簇均值的非负 logistic；
`cluster6` 含 30 个成员（包括 ma60），簇内等权；这是有效的“聚类 + 约束回归”方案，
但不是 IC/ICIR 加权，也不保证 OOS 优于单因子。

### 3.6 发现的真实方法问题

1. **CV 没有 purge/embargo**：
   - `_cv_model` 直接 `tr_days = train_days[:cut]`、`val_days = train_days[cut:end]`
     （`scripts/audit_node2_new_y_composite.py:100-115`）。
   - U5 标签覆盖 T+1..T+5；训练日末尾的标签会伸进验证日。V3 有 `purge_around`，
     newY 没有复用。
   - 最终 train 到 OOS 边界同样没有 drop 最后 5 个训练日；OOS 读数可能被
     边界重叠轻微抬高。
2. **代表选择的 CV 泄漏**：
   - `_select_reps` 用全部 356 个 train 日选代表（`:222`），然后同一 train 做 CV；
     `newY_rep9` 的验证折在代表选择时已被看过。`cluster9` 不涉及代表选择，但仍
     受 CV 未 purge 影响。
3. **precision = recall**：
   - `Y_high` 每日恰好 30 个正例，K=30；`precision@30 = recall@30`。报告把它们
     当两个指标读会误导；它们只是同一个命中率的两个名字。
4. **簇结构复用旧 Y**：
   - V3 的簇成员由旧 `quiet8` 研究得到；newY 复用簇结构，不是完全干净的
     “新 Y 独立结构”。这一点报告已在限制里写了，但结论仍应降级为 exploratory。

## 4. 判定

- **不是 ma60 因子计算 bug**：公式、方向、生产同式；同一分数在不同 Y 下不变是预期。
- **是实验口径/报告 bug**：
  - full sample 与 newY 共用 U5；不能说它们代表两个 Y；
  - V3 quiet8 与 newY U5 的 ma60 28.31 vs 16.68 不是“同一读数”；
  - V3 logit 11.89 是权重迁移，不是 V3 OOS。
- **是方法缺陷**：CV 无 purge、代表选择非嵌套、训练/OOS 边界未 embargo；
  当前 newY 的 OOS 只能作 exploratory，不能当确认性证据。
- **生产不变**：`ma60` 仍是 `_pre_rank_features` 主键；本轮没有改生产代码。

## 5. 下一步（如果要继续）

1. 把 newY 实验改名为 **U5 re-fit composite**，避免“新 Y”与 full sample 的 U5 混淆。
2. 若要测试真正的“不同 Y”，给 `_load_data` 增加 target 参数，分别构造
   `Y_high`、`quiet5`、`abs5`；不能用同一个 `days` 冒充两个 Y。
3. CV 改 nested：
   - 每折先用训练段选代表，再在训练段内选 λ；
   - 训练/验证之间 purge `N=5` 个交易日，最终 train/OOS 也 drop 最后 5 日。
4. 报告 V3 quiet8 的 15.72/28.31 与 V3→U5 的 11.89/16.68 分开；不要混用。
5. 重新跑后若仍无正增量，结论不变：当前 selector 不合格；不要在旧 OOS 上调参。
6. **已执行（v2）**：`scripts/audit_node2_new_y_composite_v2.py` 已按上述 target/purge/
   nested 口径重跑；U5 cluster9 OOS 14.29%、rep9 12.88%，均低于 ma60 16.68%；
   quiet5/abs5 的 ma60 分别为 3.51/9.96，模型无稳定正增量。详见
   `GOT_NODE2_NEW_Y_COMPOSITE_V2_REPORT_20261127.md`。生产未动。

## 6. 复现

```bash
# 现有 full sample / newY 脚本
python scripts/audit_node2_full_sample_factor_panel.py \
  --json data/_replay/node2_full_sample_factor_panel.json

python scripts/audit_node2_new_y_composite.py \
  --json data/_replay/node2_new_y_composite.json

# V3 quiet8 旧口径
python scripts/audit_node2_weighted_composite.py \
  --json data/_replay/node2_weighted_composite_v3.json
```

同 Y/不同 Y 的 ma60 对照使用 `node2_single_ranking_dataset.npz` 的
`quiet5`/`abs5` 与 `scripts.audit_node2_full_sample_factor_panel._load_data()`；
结果见 §3.3。

## 7. 参考

- Timmermann, Wang, Hyndman, Li, Kang, *Forecast combinations: an over 50-year review*,
  [arXiv:2205.04216](https://arxiv.org/abs/2205.04216)。
- Shi et al., *AlphaForge: A Framework to Mine and Dynamically Combine Formulaic
  Alpha Factors*, [arXiv:2406.18394](https://arxiv.org/abs/2406.18394)。
- Dichtl, Drobetz, Wendt, *How to build a factor portfolio: Does the allocation
  strategy matter?*, European Financial Management 27(1), 2021,
  [RePEc](https://ideas.repec.org/a/bla/eufman/v27y2021i1p20-58.html)。
- DeMiguel, Garlappi, Uppal, *Optimal Versus Naive Diversification: How Inefficient
  is the 1/N Portfolio Strategy?*, RFS 22(5), 2009,
  [OUP](https://academic.oup.com/rfs/article-abstract/22/5/1915/1592901)。
- OECD/JRC, *Handbook on Constructing Composite Indicators* / Step 6 Weighting,
  [EC Knowledge4Policy](https://knowledge-for-policy.ec.europa.eu/composite-indicators/toolkit_en/navigation-page/10-step-guide_en/step-6-weighting_en)。
