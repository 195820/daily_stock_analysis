# GOT Node 2 组合与信息增量预注册（2026-11-30）

- 性质：offline exploratory；不切生产、不改 `_pre_rank_features`、不写 DB/归档。
- 目的：在**同一张预注册表**里对照“模型/目标微调”与“截面信息增量”，
  控制假设数量（4 个变体），避免多重检验稀释 BH 功效。
- 面板/协议：dedup77；198,228 行；4 折扩张窗口；embargo=5；
  训练 2024-07-16→2025-12-31；OOS 2026-01-05→2026-11-02；
  每日 Top-100/150 召回；`Y_high` 不变。

## 变体（4 个，互为正交对照）

| 名称 | 模型 | 目标/权重 | 新增信息 |
|---|---|---|---|
| `base77` | HGBClassifier depth3/200 | 0/1 + balanced | 无 |
| `reg_d2_150` | HGBRegressor depth2/150 | 截断效用 | 无 |
| `reg_d2_150_decay` | HGBRegressor depth2/150 | 截断效用 + 时间衰减 | 无 |
| `rank_delta` | HGBClassifier depth3/200 | 0/1 + balanced | 15 核心因子 3d/5d 排名增量 |
| `regime_ctx` | HGBClassifier depth3/200 | 0/1 + balanced | 全市场截面状态上下文 |

公共：`l2_regularization=1.0`，`min_samples_leaf=20`，`early_stopping=False`，
`random_state=42`，`max_features=1.0`；缺失值沿用 fillna(0.5)，
除非 `rank_delta`/`regime_ctx` 明确使用过去滚动分位。

### 1) `reg_d2_150`

- `max_depth=2`，`max_iter=150`，`learning_rate=0.05`；
- 截断效用目标：每日 `U5` 排序，Top1–10=1.0、11–30=0.6、31–60=0.15、其余 0；
- 无额外样本权重。

### 2) `reg_d2_150_decay`

- 与 `reg_d2_150` 相同；
- 训练样本权重乘以 $2^{-\Delta t/250}$，$\Delta t$ 为该样本日期与验证折起点
  （OOF）或 OOS 起点（最终 fit）在**面板 unique trading dates 中的序号差绝对值**；
- 半衰期固定 250 个交易日，**不搜索网格**；
- 权重只乘时间衰减，不改变截断效用目标。

### 3) `rank_delta`

- 核心因子选择：仅用 Fold 0 训练段（`_fold(0)` 的训练行，不含验证/embargo），
  对 77 个单元逐个计算“每日横截面 Spearman IC vs `U5`”，取平均 IC 绝对值
  Top 15；每个交易日内至少 10 个有效板块才算一日；选择结果冻结后用于
  所有折/OOS；
- 对每个核心因子 $f$：$\Delta_3 R_{i,t}=R_{i,t}-R_{i,t-3}$，
  $\Delta_5 R_{i,t}=R_{i,t}-R_{i,t-5}$；$R$ 为已有截面百分位；
  **t-3/t-5 按面板 unique trading dates 的序号差取行，同一板块 code**；
  缺失/不足 5 日时填 0；
- 新增 15×2=30 列，构成 107 列；base77 分类器参数不变。

### 4) `regime_ctx`

每日计算 3 个全市场标量，广播到当日所有板块：

1. **收益离散度**：当日全部板块 `ret_t`（`BOARD_CACHE` close 序列
   `c[j]/c[j-1]-1`）的横截面标准差；当日有效板块 <100 则当日为 NaN；
2. **量能水平**：当日全部板块 `b_turnover_expansion` 原始值（面板 `M` 列）
   的横截面均值；有效板块 <100 则 NaN；
3. **头部动量集中度**：当日 `b_rrg_ratio_20` 原始值（面板 `M` 列）
   截面 Top 10% 的均值 − 全市场中位数；有效板块 <100 则 NaN。

每个标量先做**过去 252 日滚动百分位**（`min_periods=60`，仅用 t 及以前），
再作为 3 列上下文特征拼入 base77；滚动分位缺失填 0.5；base77 分类器
参数不变。不使用未来收益、不使用同日收盘后才知道的数据。

## 评估与判定

- 主指标：OOS K=100；次指标：OOS K=150；OOF 支持；
- 基线：`base77` OOS K=100 **50.49%**、K=150 **65.18%**；
- 4 个变体对 base 做 90% block bootstrap（块长 5，2000 次）；
- 4 个变体对 OOS K=100 做 BH（q=0.10）；
- 通过条件：OOS K=100 点估计 > base，BH q<0.10，且 OOS K=150 不低于
  base 超过 0.5pp；否则保留 base；
- 不做事后挑变体；若 `rank_delta`/`regime_ctx` 单独通过，再预注册其与
  `reg_d2_150` 的组合，不在本轮直接叠加；
- lambdarank 不在本轮：仅当上述纯 sklearn 方案仍未通过且明确批准 lightgbm
  依赖时，另开预注册。

## 预注册收敛

本轮只跑 4 个变体，不扩展网格；核心因子选择、时间衰减半衰期、滚动分位窗口
全部固定，避免事后调参。
