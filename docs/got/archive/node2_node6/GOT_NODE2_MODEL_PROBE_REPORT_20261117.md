# GOT Node 2 监督模型探针报告（2026-11-17）

> 性质：**只读离线探针，预注册先行**。
> 预注册 [`GOT_NODE2_MODEL_PROBE_PREREGISTRATION_20261117.md`](GOT_NODE2_MODEL_PROBE_PREREGISTRATION_20261117.md)
> 在任何真实 OOS 模型运行前冻结；运行后未改特征、标签、切分、网格、选择规则或闸门。
> 上游计划 `.qoder/plans/Node2因子校准与Node6闸门清理_c80d9a3c.md` §6d。
> 产物 `data/_replay/node2_model_probe.json`（`/data/` 忽略）。

## 0. 结论

**主闸门 0/2：logistic 与 HGB 都没有通过末端 OOS 配对差闸门。**

- **HGB**：in-sample recall **93.1%** → CV **15.8%** → OOS **7.7%**；
  OOS 配对差 **−0.5pp**（CI [−5.9, +5.3]），q=0.570。典型过拟合轨迹，
  但冻结 H3 标签要求 CV 落在基线 ±3pp；本模型 CV 比基线低 4.9pp，
  所以 **H3 flag=false，方向成立但阈值未触发**。
- **logistic**：CV **13.8%**（基线 20.7%，−6.9pp）；OOS **18.0%**
  （+9.7pp，CI [−5.6, +27.4]），q=0.247。OOS 名义正、CV 负、OOS IC **−0.111**
  （CI [−0.218, −0.004]）、top5 超额 −0.9%——方向不一致，CI 跨 0，不能当信号。
- **H1 未坐实**：CV AUC 0.635（logistic）/0.604（HGB），均 >0.52，且 CV recall
  不是「基线附近」；H1 的「CV≈基线 + AUC≈0.5」不成立。
- **H2 未坐实**：两个模型 CV recall 都低于基线，无 +5pp 抬升。
- **可用排序键：无。** 本轮没有模型臂过 OOS 闸门；不产生生产/ shadow 权限。
  这不改写两轮 52 个可测单因子/单复合全 null 的证据，也不证明相位/年龄 null。

## 1. 数据与覆盖

| 项 | 读数 |
|---|---:|
| 特征 | **52**（41 第一轮 + 11 B 残余；注册表运行时 assert） |
| 数据集 | **182,057 行 × 52**；**516 日**；正例 **2,165** |
| 完整宇宙/全宇宙 | **99.65%**（均值 352.8 / 354.0 板日） |
| CV | **451 日**（OOF 194） |
| CV→OOS 边界 embargo | **5 日** |
| 末端 OOS | **60 日**（2026-08-01 ~ 2026-11-09，标签可用范围） |
| 容量日 | CV **95** / OOS **27**（1≤pop≤30） |

- 特征为每日横截面 average-rank 百分位，按注册方向 `-1 → 1-pct`；不使用未来数据。
- 非 E 缺失仍严格 listwise：最大缺失为 `b_ma_order`/`c_ma60_bias`/`b_ambush_low_position_60`
  各 13,962 行（短史板），最终覆盖仍 99.65%。
- **E 族结构性中性**（预注册例外）：非家族成员/家族不足 3 人，6 项 E 百分位记 0.5；
  其中 5 项各中性化 **121,958 行**（`e_market_rs_20` 不需中性）。这不是标签填补。
- 基线在**完整宇宙**上取 top30；全宇宙基线读数与之相同（覆盖率足够高），故不单列差异。

## 2. 切分与模型

- CV：2024-06-18 ~ 2026-07-31；5 折扩张窗；初始训练 252 日；
  每折训练止于 `test_start-6`，前 5 日 embargo，测试首日严格晚于训练标签 exit。
- 末端 OOS：CV 有效段全量拟合，OOS 只预测；OOS 不参与选参。
- Logistic：`C=1.0`、`class_weight=balanced`、`StandardScaler` 只在训练折拟合。
- HGB 16 组网格（depth 3/5、leaves 15/31、lr .05/.1、iter 200/400），
  `min_samples_leaf=50`、`l2=0`、`early_stopping=False`、balanced sample weights；
  **选中 depth=5 / leaves=15 / lr=0.1 / iter=200**（仅按 CV recall 选）。
- BH 主家族 **m=2**（logistic + 选中 HGB）；16 组网格不跑 OOS，避免多次曝光。
  该 m=2 仅限模型探针两臂，不与前两轮 41/11 因子家族合并校正（各自独立预注册家族）。

## 3. 三层读数

### 3.1 基线（同日 `_pre_rank_features`，完整宇宙）

| split | recall@30 | CI95 | 容量日 |
|---|---:|---|---:|
| CV | **20.7%** | [13.8, 28.2] | 95 |
| OOS | **8.2%** | [2.9, 14.5] | 27 |

> 与本轮前两轮报告的 15.8%/16.6% 不可直接比：这里 CV 是 2024-06~2026-07 的
> 时间外推段、OOS 是末端 2026-08~11，且为 52 特征完整宇宙。

### 3.2 主表

| 模型 | split | recall@30 | Δ vs 基线 | CI95 | AUC | rank IC | top5 超额 |
|---|---|---:|---:|---|---:|---:|---:|
| logistic | in-sample | 17.1% | — | [11.1, 23.7] | 0.716 | +0.001 | +0.22% |
| logistic | CV | 13.8% | −6.9pp | [−16.3, +3.0] | 0.635 | −0.012 | −0.14% |
| logistic | **OOS** | **18.0%** | **+9.7pp** | **[−5.6, +27.4]** | 0.560 | **−0.111** | −0.91% |
| HGB | in-sample | **93.1%** | — | [89.8, 96.2] | **0.988** | +0.074 | +1.98% |
| HGB | CV | 15.8% | −5.0pp | [−14.2, +3.9] | 0.604 | +0.020 | +0.45% |
| HGB | **OOS** | **7.7%** | **−0.5pp** | **[−5.9, +5.3]** | 0.567 | −0.084 | −0.27% |

- 主闸门：logistic q=0.2468、CI 下界 −5.59%；HGB q=0.5702、CI 下界 −5.86%。
  **两者 pass=false。**
- OOS 容量日 27，block bootstrap 实际只有 6 个 block、有效日 5.4；
  按预注册 `capacity_days<10` 的 `underpowered` 规则未触发，但 CI 宽度说明功效很低。
- logistic OOS 的「+9.7pp」没有 CV 支持，且 OOS IC 显著为负、top5 为负；
  HGB OOS 与基线持平略低。两者都不构成稳定排序键。

## 4. H1/H2/H3（冻结阈值）

| 模型 | H1 信息天花板 | H2 方法抬升 | H3 过拟合 | 说明 |
|---|:---:|:---:|:---:|---|
| logistic | false | false | false | CV 远低于基线；OOS 名义正但 IC 负、CI 跨 0 |
| HGB | false | false | **flag=false** | in-sample 93.1 → CV 15.8 → OOS 7.7；CV 比基线低 4.9pp，超出冻结 ±3pp |

冻结规则：
- H1 = `|CV − 基线| ≤3pp` 且 CV AUC≤0.52；
- H2 = CV recall > 基线 +5pp；
- H3 = in-sample−CV ≥10pp 且 CV 在基线 ±3pp。

HGB 的 **overfit 方向**非常明确（in-sample 93.1%，CV 15.8%，OOS 7.7%），
但严格 H3 标签因 CV 比基线低 4.9pp 而不触发。报告同时保留原始三层读数，
不把 `flag=false` 读成「没有过拟合」。

## 5. 判定

1. **不能把任何模型当排序键**：主闸门 0/2；logistic 的 OOS 正差没有 CV/IC 支持，
   HGB 是 in-sample 记忆而非可外推信号。
2. **不能宣称 H1 已坐实**：CV AUC 0.60–0.64、CV recall 高于随机 8.5%，
   只是低于基线；「信息天花板」需要 CV 与基线持平且 AUC≈0.5，本轮不满足。
3. **不能宣称 H2**：没有 CV 抬升；OOS 单点正差不能替代 CV 与 OOS 闸门。
4. **HGB 过拟合方向成立**，但冻结 H3 标签未触发；后续不得用 OOS 反复调参。
5. 两轮 52 个可测单因子/单复合全 null 的结论不变；相位/年龄仍不可测、未算 null。
   本探针没有为 node2 找到可外推的监督排序键。
6. **生产零改动**：不进 shadow、不切生产、不调 K/权重/符号；不跨 node3/4。

## 6. 产物与复现

- 预注册：`docs/got/plans/GOT_NODE2_MODEL_PROBE_PREREGISTRATION_20261117.md`
- 脚本：`scripts/audit_node2_model_probe.py`
- 读数：`data/_replay/node2_model_probe.json`（`/data/` 忽略）
- 单测：`tests/test_node2_model_probe.py`（**9 passed**）：注册表 52 冻结/
  净化折与 CV→OOS 边界无标签重叠/balanced 权重/仅 CV 选参/
  三层预测掩码分离/全局行切片 recall/E 结构性中性保留非家族行。
- 全量耗时：约 **619s**（含 358 板因子序列、182k 行、16×5 HGB CV、最终拟合）。
- 复现：
  ```bash
  python scripts/audit_node2_model_probe.py \
      --json data/_replay/node2_model_probe.json
  ```
- 环境：daily_stock_analysis conda（Python 3.10）；`scikit-learn 1.7.2`（用户批准，
  仅离线探针，不进生产依赖）。
