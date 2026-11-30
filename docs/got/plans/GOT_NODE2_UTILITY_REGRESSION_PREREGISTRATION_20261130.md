# GOT Node 2 截断效用回归预注册（2026-11-30）

- 性质：offline exploratory；不切生产、不改 `_pre_rank_features`、不写 DB/归档。
- 目的：在 sklearn 内检验“把训练目标从全局二分类改成 Top-K 排序效用”能否
  修正 LogLoss 与截面 Top-K 的优化路径分叉；不装 LightGBM。
- 面板/协议：dedup77；198,228 行；4 折 OOF；2026 OOS；与 base77 完全同折。

## 目标

对每个交易日的 `U5`（`U`，1D 连续收益）做日内截面排序：

| 日内排名 | 目标值 |
|---|---:|
| Top 1–10 | 1.00 |
| Top 11–30 | 0.60 |
| Top 31–60 | 0.15 |
| 其余 | 0.00 |

- `U5` 缺失的板块不参与排名，目标记 0；
- 排序按 `(-U5, code)` 确定性打破平局；
- 不改变 `Y_high` 的评估标签，只改变训练目标。

## 变体（2×2）

| 名称 | 模型 | 缺失处理 | 权重 |
|---|---|---|---|
| `base77` | HGBClassifier | fillna(0.5) | balanced `_sw` |
| `clf_nan` | HGBClassifier | NaN 原生 | balanced `_sw` |
| `reg_fill05` | HGBRegressor | fillna(0.5) | 无 |
| `reg_nan` | HGBRegressor | NaN 原生 | 无 |

公共：`max_depth=3`，`max_iter=200`，`max_leaf_nodes=31`，
`l2_regularization=1.0`，`min_samples_leaf=20`，`early_stopping=False`，
`random_state=42`，`max_features=1.0`。

- `reg_*` 使用 `loss="squared_error"`，不额外加样本权重；目标本身已编码
  Top-K 重要性；
- `clf_nan` 只改变缺失处理，用于隔离 NaN 原生的影响；
- `reg_nan` 同时改变目标与缺失处理；解释时必须与 `clf_nan` 和 `reg_fill05`
  分开归因。

## 评估与判定

- OOS K=100 主指标，K=150 次指标；OOF 支持；
- 主比较：`reg_fill05` vs `base77`（只改目标）；
- 次比较：`reg_nan` vs `clf_nan`（只改目标，NaN 原生）、`clf_nan` vs base
  （只改缺失处理）、`reg_nan` vs `reg_fill05`（NaN 增量）；
- 90% block bootstrap（块长 5，2000 次）；4 个变体对 OOS K=100 做 BH
  （q=0.10）；
- 通过条件：`reg_fill05` OOS K=100 点估计 > base，BH q<0.10，且 OOS K=150
  不低于 base 超过 0.5pp；否则保留 base；
- 若 `reg_nan` 更好但 `reg_fill05` 不通过，只能说明缺失处理有增益，不能
  归因于目标函数；
- 不直接切生产；通过后另做影子/预注册。
