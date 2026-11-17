# GOT Node 2 监督模型探针预注册（2026-11-17，运行前冻结）

> 状态：**冻结**。本文件先于任何真实 OOS 模型运行写入；运行后只回填结果，
> 不改特征、标签、切分、模型网格、选择规则或闸门。
> 上游计划：`.qoder/plans/Node2因子校准与Node6闸门清理_c80d9a3c.md` §6d（用户已裁决启动）。
> 前序证据：`GOT_NODE2_FACTOR_CEILING_REPORT_20261117.md`（41 因子 0/41）、
> `GOT_NODE2_B_RESIDUAL_REPORT_20261117.md`（11 因子 0/11）。两轮合计 52 个
> **可测单因子/单复合**全 null；相位/年龄不可测、未算 null。本探针不再扫单因子，
> 只回答：**52 因子在交互/条件结构里是否存在任何可提取信号**（H1/H2/H3）。

## 0. 问题与判据

| 假设 | 含义 | 诊断读数 |
|---|---|---|
| **H1 信息天花板** | 模型在样本内也拟合不上 | CV 召回≈基线、CV AUC≈0.5；in-sample 也不高 |
| **H2 方法太弱** | 信号在交互里，模型 CV 抬升 | CV 召回 > 基线 +5pp；AUC 只辅助 |
| **H3 过拟合噪声** | in-sample 高、CV/OOS 崩 | in-sample 高，CV 回落至基线附近 |

**主判据（唯一准入）**：末端 OOS 的 `recall@30` 逐日配对差 vs 同日基线，
block bootstrap CI95 下界 >0，且模型臂 BH-FDR `q<0.10`。
**H1 不靠 in-sample 判定**：GBDT 能背样本噪声，in-sample 高不构成信号。
**H2 的 CV 抬升只作诊断**，仍须末端 OOS 过闸才可进入下一阶段；**H3 不产生生产权限**。

**不承诺 80%**：本探针只答「有无可提取信号」；即使 H2，80% node2 准入仍是另一道闸。
**不跨节点**：不消费 node3/node4，不把召回责任搬进 node6，不调 K，不改权重/符号。

## 1. 数据与特征

### 1.1 数据

- `data/_replay/board_ohlcv_cache.json`（358 板 × 581 日，mootdx 板块日线 + 逐日涨跌家数）。
- 只用 `≤t` 数据；收益标签只用于训练/评估，不进入特征。
- 前置过滤：每板至少 `MIN_BARS=61`；每日有效板 `≥20`。
- 目标口径与前两轮完全一致：T+5（T+1 开盘→T+5 收盘），绝对 **≥8%**，
  且窗口内无单日 **≥4%** 暴涨（quiet8）；爆发板为负样本。
- 正例先验：quiet8 正例稀疏；类别不平衡用固定 balanced 权重（见 §4），不调阈值。

### 1.2 特征注册表（52 项，冻结）

**41 项**来自 `audit_node2_factor_ceiling.FACTOR_SPECS`：
A 宽度动态 8 + B Node2 已算层 11 + C 经典价量 12 + D 库函数 4 + E 截面结构 6。
**11 项**来自 `audit_node2_b_residual.RESIDUAL_SPECS`：
launch 6 维/拆项/trigger + ambush 4 维/低位/accumulation/probe + FAST。
脚本运行时 `assert len(FEATURE_SPECS)==52` 且 key 唯一；顺序为
`FACTOR_SPECS + RESIDUAL_SPECS`，与两轮预注册一致。**不新增、不删减、不替换**。

### 1.3 特征变换

1. 每日横截面 **average-rank 百分位**（`_midrank_pct`，0–1，并列取平均秩）。
2. 按注册表 `direction` 调整：`direction=-1` 时取 `1-pct`，使所有特征「越高越优」。
   这是**预注册方向**，不是看 OOS 后改符号。
3. **缺失不填补**：除 E 族结构性例外外，52 项中任一项缺失（NaN/无穷）→ 该板该日不入模型。
   E 族 6 项是「家族内相对量」，对非家族成员/当日家族不足 3 人无定义；
   预注册规则：这些行不丢弃，E 族截面百分位统一记 **0.5 中性**（不是按 0 参与排名，
   也不使用标签）。其余 46 项仍严格 listwise 不填补。覆盖率按日/因子报告；
   训练、CV、OOS 使用同一规则。
4. 特征只在当日截面内计算；不使用未来日期、标签或全样本统计量。

### 1.4 评估宇宙

- **模型主宇宙**：52 项特征完整且 T+5 收益可得的板日。
- 同日基线也在**同一完整宇宙**上取 top30（`_pre_rank_features`），
  以隔离「特征缺失导致候选变少」的混淆；另报告全宇宙生产基线（描述性，不参与主配对）。
- 主召回 population = 该日完整宇宙内的 quiet8 正例；容量日定义 `1≤pop≤30`。
- 覆盖率（完整宇宙/全宇宙）写入报告；若覆盖显著偏低，结果只解释为完整宇宙结论。

## 2. 时间切分（净化扩张窗 + 末端 OOS）

- 缓存窗口：2024-06-18 ~ 2026-11-14；按自然交易日排序，**禁 shuffle**。
- **CV 段**：2024-06-18 ~ 2026-07-31（约 516 日）。
- **末端 OOS holdout**：2026-08-01 ~ 2026-11-14（约 58 日；不参与任何拟合/选参）。
- **CV→OOS 边界 embargo**：CV 最后 5 个交易日不进入 CV 评估、选参或最终拟合；
  最后一个 CV 训练日的 T+5 标签 exit 严格早于 OOS 首日。实际 `cv_end` 以缓存日历为准。
- CV 内 **5 折扩张窗**：
  - 初始训练 252 日；
  - 第一个测试块从 `initial_train + 5`（即初始训练后 5 个 embargo 日）开始；
  - 第 `i` 折测试块起点 = `first_test + i*fold_size`，长度 `fold_size`（末折收余数）；
  - 每折训练集 = CV 首日到 `test_start - 6`；
  - `test_start - 5 … test_start - 1` 为 **5 个 embargo 日**（不训练、不测试），
    确保训练样本 T+5 标签的 exit 日严格早于测试首日（`t+5 < test_start`），
    即真正无标签重叠；等价于「embargo=5 + 边界日」。
- 每折只用训练日拟合；测试日只预测。CV 指标为 5 折 OOF 拼接。
- 末端 OOS：用**全部 CV 有效日（截至 cv_end）**拟合最终模型，预测 OOS；
  OOS 不参与选参或早停。

## 3. 模型

### 3.1 线性基线

`LogisticRegression(C=1.0, class_weight="balanced", solver="lbfgs",
max_iter=2000, random_state=20261117)`；`StandardScaler` 只在训练折拟合。

### 3.2 梯度提升

`HistGradientBoostingClassifier`，固定网格（16 组）：

| 参数 | 值 |
|---|---|
| `max_depth` | 3, 5 |
| `max_leaf_nodes` | 15, 31 |
| `learning_rate` | 0.05, 0.1 |
| `max_iter` | 200, 400 |
| `min_samples_leaf` | 50（固定） |
| `l2_regularization` | 0.0（固定） |
| `early_stopping` | False（固定，避免验证集泄漏） |
| `random_state` | 20261117 |

类别权重：训练折内按 `n/(2*n_pos)` / `n/(2*n_neg)` 生成 `sample_weight`（balanced；
不依赖 sklearn 版本的 `class_weight` 参数）。HGB 不标准化。

### 3.3 选参与模型臂

- **只按 CV 选参**：16 组 HGB 各自跑 5 折 OOF；主选择指标 =
  CV 容量日 `recall@30` 的日等权均值；并列时依次比 CV AUC、较低 `max_depth`、
  较低 `max_leaf_nodes`、较低 `learning_rate`、较低 `max_iter`。
- Logistic 无网格；同样 5 折 OOF。
- **主家族 m=2**：logistic + CV 选出的 HGB。BH-FDR 只对这两个主臂计算；
  16 组全网格只在 CV 内选参，不跑全网格 OOS（避免 OOS 多次曝光），
  OOS 只跑选中的 HGB 与 logistic。
- 最终模型：CV 全段重拟合（logistic 重新拟合 scaler；HGB 用选中超参）。
- 不做 stacking、不做特征选择、不做 OOS 早停/调参；不因 OOS 结果换模型。

## 4. 指标

- **主**：容量日（`1≤pop≤30`）的 `recall@30`，日等权；同日配对差 = 模型 − 基线。
- 辅：AUC（pooled）、日 rank IC（模型分数 vs T+5 收益，Spearman 后按日平均）、
  top5 选中集超额（相对当日等权 bench，block CI）。
- 三层读数：**in-sample**（CV 全段拟合、CV 全段预测）、**CV**（5 折 OOF）、
  **OOS**（CV 全段拟合、末端 OOS 预测）。
- 覆盖率：每日完整宇宙/全宇宙；特征逐项非缺失率。
- 随机参照：`30/358≈8.4%`（报告用 8.5%）。
- H1/H2/H3 诊断阈值（只作标签，不替代主闸门）：
  - **参照是同日基线，不是随机 8.5%**：容量日 top30 的随机期望约 8.5%，但基线
    （现行 `_pre_rank_features`）已能抓 ~15.8%；无信号模型应落在基线附近。
  - H1：`|CV recall − 基线 CV recall| ≤3pp` **且** CV AUC ≤0.52；
  - H2：CV recall > 基线 CV recall +5pp（AUC 只作辅助读数，不单独触发 H2）；
  - H3：in-sample recall − CV recall ≥10pp **且** CV recall 在基线 ±3pp 内。
  阈值在运行前冻结；结果连续报告，不因落点改阈值。

## 5. 主闸门与统计

- 末端 OOS 容量日逐日配对差 → `block_bootstrap_stats(block_len=5, n_bootstrap=2000)`；
- 两个主臂的 `p_gt0` → `bh_fdr`（m=2）；
- **pass** = `q<0.10` **且** CI95 下界>0。
- OOS 容量日 <10 时标记 `underpowered=true`，仍按公式报告，不因样本少改判据。
- CV 配对差/CI 只作 H1/H2 诊断；不作为准入。
- 若 OOS 无容量日：结论为「无法检验」，不写成 null 或阳性。

## 6. 产物

- 脚本：`scripts/audit_node2_model_probe.py`
- 预注册：本文件
- 读数：`data/_replay/node2_model_probe.json`（`/data/` 忽略）
- 报告：`docs/got/plans/GOT_NODE2_MODEL_PROBE_REPORT_20261117.md`
- 测试：`tests/test_node2_model_probe.py`（特征注册表 52 冻结/净化折无标签重叠/
  balanced 权重/in-sample-CV-OOS 分离/无 OOS 选参）
- 命令：
  ```bash
  python scripts/audit_node2_model_probe.py \
      --json data/_replay/node2_model_probe.json
  ```
- 依赖：`scikit-learn`（用户 2026-11-17 批准；仅离线探针，不进生产依赖）。
- 回滚：纯离线脚本；生产零改动。

## 7. 预期与停止规则

- 若 H1：可测 52 因子在监督交互下也无信号 → 触发 §6b 成分股回补或 80% 前提重谈。
- 若 H2：模型作为候选排序键，仍须过 80% 准入 + 独立 OOS 复现；不得直接进 shadow/生产。
- 若 H3：判为过拟合，不产生候选键；不得用 OOS 反复挑参。
- 无论结果正负，报告归档；不在本轮后追加特征/模型臂。
