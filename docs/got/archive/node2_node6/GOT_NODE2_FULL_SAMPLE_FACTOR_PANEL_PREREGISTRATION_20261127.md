# GOT Node 2 全样本因子面板 — 预注册

- 日期：2026-11-27
- 状态：offline only；**不切生产、不改 `_pre_rank_features`、不写 DB/归档**
- 上游：`GOT_NODE2_YS_TARGET_VALIDATION_20261127.md` 已冻结
  - Y_high = 每日 U5 top30（K=30）
  - S_steady = 板块收阳天数比例 ≥80%
  - T 只在 2026-06-01~11-05 的 strict 成分股缓存可用；本面板**不重跑 T**，T 联合结果沿用 `data/_replay/node2_s_t_joint_factor.json`

## 1. 目标

把此前 104 日重叠窗口的 10 因子面板扩到**全样本 561 日**，按年/regime 检查排序稳定性；回答：

1. `c_ma60_bias` 的领先是否只在 2026H2/104 日窗口成立？
2. `b_ma20_slope`、`c_mom10`、`e_market_rs_20` 的相对强弱是否跨年/跨 regime 稳定？
3. 全样本上是否出现可稳定替代 ma60 的因子？（只做描述，不直接换因子）

**不**做：新因子搜索、因子符号翻转、阈值调参、生产排序改动、S/T 门控改动。

## 2. 数据与口径（运行前冻结）

### 数据

- `data/_replay/node2_single_ranking_dataset.npz`
  - 198,228 行 × 47 因子；561 日；2024-07-16 ~ 2026-11-09
  - `x`：每日截面 midrank 百分位，**已按 spec direction 调整**（缺失填 0.5）；高值=好，**不再翻符号**
  - `regime`：`000300.SH` MA60 二分类，逐行 bull/bear；561 日均为单 regime
  - `ret5`、`abs5`、`quiet5`；日期/代码
- `data/_replay/board_ohlcv_cache.json`（S 的 OHLCV）
- `data/_replay/index_ohlcv_cache.json`（000905 基准）
- 因子集合：`scripts.audit_node2_weighted_composite.WEIGHTED_KEYS` 的 **47 个**；全量报告，不筛选
- 成本：0.2%；N=5；K=30；S 阈值 0.8

### Y_high

\[
U5=(ret5 - bench5)/(vol20\cdot\sqrt5)
\]

- `ret5` 来自 cache（T+1 open→T+5 close；与 `node2_target_definition.py` 一致）
- `bench5` = 000905 同窗；`vol20` = 20 日已实现日波动
- 每日按 U5 降序取 **top30**；仅当当日 U5 有限值 ≥30 时计入
- 不按年/regime 重新定义 Y；所有 split 共用同一 Y

### S_steady（全样本可算的板块层）

- `up_day_ratio >= 0.8`（5 日收阳比例；用 `audit_node2_s_t_gates._board_metrics` 同口径）
- S 只用于 `Y&S` 的最终净超额/回撤描述；**本面板不含 T**
- T 联合（`Y&S&T`）只在 104 日重叠窗口，沿用既有 JSON，不重跑

## 3. 指标（运行前冻结）

对每个因子 `f`：

### 3.1 主面板

- `precision30`：逐日 `|top30_f ∩ top30_Y| / 30`，日等权平均
- `recall30`：逐日 `|top30_f ∩ top30_Y| / |top30_Y|`，日等权平均（Y=30 时与 precision 相同；保留以兼容不足 30 的边界）
- `rank_ic`：逐日 Spearman(`x_f`, `U5`)，日等权平均；仅用 U5 有限且当日 ≥10 行
- `top30_net_excess`：因子 top30 全部行（不要求命中 Y）的 `ret5 - bench5 - 0.002` 均值
- `y_hit_n`：因子 top30 ∩ Y 的总行数（跨日累计）

### 3.2 Y&S 最终

- 对因子 top30 ∩ Y 的行，再筛 `S_up>=0.8`：
  - `ys_n`：累计行数
  - `ys_net_excess`：`ret5 - bench5 - 0.002` 均值
  - `ys_oos`：2026-01-01 之后同口径均值
  - `ys_max_dd`：板块 5 日 maxDD 均值
  - `ys_retention`：`ys_n / y_hit_n`（因子命中 Y 后 S 的留存）
- 不计算 T；T 的 104 日结果引用既有 JSON

### 3.3 Split

- 全样本：2024-07-16~2026-11-09
- 年：2024（仅 H2）、2025、2026（至 11-09）
- 半年：2024H2、2025H1、2025H2、2026H1、2026H2
- Regime：bull / bear（按行 `regime`；561 日单 regime）
- OOS：2026-01-01 起；Train/IS：2024-07-16~2025-12-31（仅用于 `ys_oos` 描述，不训练）

## 4. 排序稳定性（运行前冻结）

- 每个 split 得到 47 因子的 `precision30` 向量
- **年稳定性**：2024/2025/2026 三向量两两 Spearman；`top10_overlap` = 各年 precision 排名前 10 的因子集合两两 Jaccard/交集大小
- **Regime 稳定性**：bull/bear 两向量 Spearman；top10 交集
- **近端稳定性**：2025H2 vs 2026H2 的 Spearman/top10 交集（回答“是否只在 2026H2 成立”）
- **Rank IC 稳定性**：按年/regime 的 `rank_ic` 均值、正比例；只描述，不设阈值
- 候选因子固定报告：`c_ma60_bias`、`b_ma20_slope`、`c_mom10`、`e_market_rs_20`、`c_mom60`、`d_bollinger_score`
- 全 47 因子的 precision 排名与逐年/逐 regime 明细全部落 JSON；正文只展示 Top 15 + 候选行，**不得只报最好因子**

## 5. 判定与边界

- 本面板是**描述性**，不做 BH-FDR、不设“换因子”闸门；不得用本面板直接改生产权重/排序
- 只有在**全样本 + 年 + regime**均不出现“ma60 稳定落后且替代因子稳定领先”时，才保留 ma60；若出现，另开专门预注册再评估替换
- 任何 split n<20 日的不做结论，只列读数
- 不因为某因子 precision 高就排除 ma60；不因单一 split 反向就改符号
- 所有结果写入 `data/_replay/node2_full_sample_factor_panel.json` 与独立报告；不写生产

## 6. 复现

```bash
python scripts/audit_node2_full_sample_factor_panel.py \
  --json data/_replay/node2_full_sample_factor_panel.json
```

输出：
- 终端：全样本 / 年 / 半年 / regime 的 Top15 + 候选；稳定性矩阵
- JSON：全部 47 因子 × 全样本/年/半年/regime 的指标，及稳定性汇总
- 报告：`docs/got/plans/GOT_NODE2_FULL_SAMPLE_FACTOR_PANEL_REPORT_20261127.md`

## 7. 运行后约束

- 只回填读数，不改本文件 §2-§4 定义
- 若发现实现 bug：先记录 bug、修脚本、重跑，并在报告注明修正前后的口径
- 生产代码零改动；`git status` 只应出现新增研究脚本/报告/JSON
