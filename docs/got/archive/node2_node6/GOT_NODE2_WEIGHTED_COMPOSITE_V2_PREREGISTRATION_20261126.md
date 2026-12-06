# Node 2 加权多因子复合 V2 预注册（2026-11-26）

> 状态：**已执行（2026-11-26）：stop @ §8.1 簇代表率（content Jaccard 0.8409 通过；launch/accel 簇 7 代表率 10/20 < 16/20）；未拟合、未读 holdout、未切生产（exploratory）**。
> 执行报告见 [`GOT_NODE2_WEIGHTED_COMPOSITE_V2_REPORT_20261126.md`](GOT_NODE2_WEIGHTED_COMPOSITE_V2_REPORT_20261126.md)。
> 以下为执行前的冻结原文；§3.3 的修订已在全量执行前披露，门限数值未放宽。
>
> 性质：Node 2 **孔径召回**研究（探索性复验），不是 Node 6 alpha 研究，不是生产切换记录。
> 约束：不跑 v2 GOT、不新增 LLM 调用、不补 A6；全部离线消费已有缓存。
>
> 前序：[`GOT_NODE2_WEIGHTED_COMPOSITE_PREREGISTRATION_20261126.md`](GOT_NODE2_WEIGHTED_COMPOSITE_PREREGISTRATION_20261126.md)
> 与 [`..._REPORT_20261126.md`](GOT_NODE2_WEIGHTED_COMPOSITE_REPORT_20261126.md)（V1：stop @ 跨折 Jaccard 0.500）。

---

## 0. 为什么开 V2

V1 在因子确认闸停止：5 折代表集仅 2/2/4/5/5，两两 Jaccard 中位数 0.500 < 0.60。
根因不是因子无效，而是三个设计选择叠加：

1. **逐折重选代表**：同一经济簇在不同折由不同成员代表（覆盖率 tie-break）；
2. **稀疏二分类筛选**：`quiet8` N=5 全样本仅 2,252 正例（约 4/日），单因子分 regime AUC
   在 0.5 附近抖动（大动量簇 `c_mom10` 熊 AUC 0.480/0.483/0.572/0.501/0.522），
   跨过门线就决定整簇“有/无代表”；
3. **精确因子名 Jaccard**：同一簇换代表（`c_mom10` ↔ `c_mom60`）会被判为不稳定。

V2 只改 §3 因子确认与 §4 稳定性闸，其余口径沿用 V1，避免把失败归因于模型或标签。

## 1. 数据与标签（沿用 V1 §1）

- 板块日线：`data/_replay/board_ohlcv_cache.json`（358 板，581 个共同日历日）。
- 指数日线：`data/_replay/index_ohlcv_cache.json`。
- 标签收益：T+1 开盘 → T+N 收盘；不使用 T 日收盘之后才可知的信息。
- 主标签：`quiet8` = T+N 绝对收益 ≥8%，且 T+1..T+N 无单日 close-to-close ≥4% 暴涨。
- 副标签：`abs8`，只报告。
- **筛选标签（V2 新增）**：N=5 的连续前向收益（同一 `OhlcvCache` 口径），只用于 §3 因子确认，
  不参与权重拟合与最终判定。
- 模型样本与 V1 相同：561 个可用截面日（前 20 个熊市日不足 21 根），bull 324 / bear 237；
  牛/熊 dev = 259/190，holdout = 65/47。

## 2. Regime（沿用 V1 §2）

- `000300.SH` close > MA60 → bull，否则 bear；MA60 未就绪日不参与。
- regime **只用于分层/评估**，不作 Node 2 特征。

## 3. 因子确认（V2 唯一改动之一）

### 3.1 因子集

- 47 个：52 冻结因子剔除 5 个 `e_family_*`。
- train（完整 80% dev）覆盖率 ≥80%。
- 方向：按经济方向调整，值越大越好；缺失统一填 0.5（仅拟合/评分时，IC/覆盖率只用有值行）。

### 3.2 全局一次确认

- **只在完整 80% dev 上做一次**；不逐折重做，不用 holdout。
- 确认集 = dev 中「N=5 标签窗口不触达 holdout」的日期（首个 holdout 日前 5 个交易日截断），
  防止因子确认读取 holdout 价格。
- 相似度：日截面 signed Spearman（方向调整后），跨日平均（缺失成对排除）。
- 聚类：average linkage；按 dendrogram 切到 9–12 簇，优先 10。
- 每簇代表：
  - 覆盖率优先；
  - **连续收益筛选**：该因子在 dev 上的日截面 rank IC（对 N=5 前向收益）满足
    pooled > 0、bull > 0、bear > 0；
  - 同分时取公式更简单、缺失更少的代表；
  - 不看 holdout、不看训练集 recall 强度。
- 某簇无合格成员 → **整簇淘汰**。

### 3.3 稳定性闸（V2 唯一改动之二）

> **修订 2026-11-26（全量执行前；冒烟仅验证机制，未用于读数）**：初稿把「精确代表 key 的
> Jaccard/频率」作为门、簇级匹配作诊断。该度量会惩罚同一簇内的代表 tie-break（V1 已知伪影），
> 与「经济内容稳定」的设计目标不符。改为簇级为主门；门限数值（0.60、16/20）与 V1 相同，未放宽。

- **块 bootstrap**：在 dev 内按 regime 分别做 moving-block 重采样，块长 **20 个交易日**，
  **B=20**，seed 42；每次重采样重做聚类 + 代表选择（用预先缓存的逐日相关矩阵与逐日 IC，
  等价于在重采样日集上重算）。
- 读数：
  - `content_jaccard_median`（**主门**）：每次重采样取「产出代表的所有簇」的成员并集，
    20 个集合两两 Jaccard 的中位数；
  - `cluster_representation`（**主门**）：每个全 dev 代表所在簇，在重采样中经成员重叠
    1-1 贪心匹配后、该簇仍产出代表的比例；
  - 诊断（不设门）：精确代表 key 的 `rep_frequency` 与 `rep_jaccard_median`；
    逐次匹配质量 `matched_cluster_jaccard_median`。
- **门限**：
  - `content_jaccard_median ≥ 0.60`；
  - 每个全 dev 代表所在簇 `cluster_representation ≥ 16/20 (80%)`。
- 不通过 → **停止**，不拟合最终模型。

## 4. 权重拟合（沿用 V1 §4，冻结）

- 二分类 logistic loss，标签 `quiet8`；非负权重；L2 只罚权重不罚截距；
  `scipy.optimize.minimize` + L-BFGS-B；缺失填 0.5。
- 样本权重：每个 regime 总权重相等；regime 内正负类别平衡；无时间衰减。
- `λ ∈ {0.01, 0.1, 1, 10}`；`N ∈ {5, 10, 20}`；内层 CV 按 `recall@30` 选 N/λ，
  log loss 只做 tie-break；top5 alpha 只作 guardrail。

## 5. 交叉验证与 holdout（沿用 V1 §5，冻结）

- 牛、熊各留最近 20% 做 holdout；剩余 80% 每个 regime 切 5 个连续块。
- 每折验证 = 1 牛块 + 1 熊块；训练 = 其余 8 块；验证块前后 purge/embargo N 日。
- 内层 4 折同规则，仅用于选 N/λ。
- **V2 固定使用 §3 的全局代表**，不逐折重选因子。
- 最终模型：完整 80% 上跑内层 CV 选 N/λ，重拟合（剔除标签窗口可触达 holdout 的 dev 日），
  最后读一次 holdout。
- holdout 不参与任何选择。

## 6. 判定（沿用 V1 §6，冻结）

- 主判据：holdout `quiet8` `recall@30` 相对生产 baseline 的**同日配对差**；
  block bootstrap 块长 = N，2000 次，seed 42；**CI95 下界 > 0** 才算通过。
- Guardrail：牛/熊两边配对差 CI95 上界不得 <0；top5 alpha CI95 上界不得 <0；
  `abs8` 只报告。
- N/λ 稳定性：外层 5 折所选 N 与 λ 的众数均 ≥3/5。
- 失败处置：记录 `stop`；不回头用 holdout 调因子、N、λ、权重；不新增影子、不切生产。

## 7. 探索性声明与生产形态（V2 变更）

- 本次 holdout **不是 program-level 新样本**：熊段（2026-08~11）与 model probe 的 OOS 同窗，
  牛段落在 factor ceiling 的 OOS 窗口内。因此即使通过，本轮结论标注 **exploratory**。
- **不自动切生产**：本轮不新增 `GOT_NODE2_WEIGHTED`、不改 `_pre_rank_features`、不写模型卡到
  `src/got/`；是否进入生产由用户在看到报告后单独裁决。
- 若未来切生产，必须重新预注册生产切换与回滚口径（开关、fallback、监控）。

## 8. 停止规则

任一成立即停止，不得继续调参：

1. V2 稳定性闸：`content_jaccard_median < 0.60` 或任一代表所在簇 `cluster_representation < 16/20`；
2. 内层 CV 的 N/λ 选择不稳定（外层众数 <3/5）；
3. OOS 主判据 CI95 下界 ≤0；
4. 牛/熊任一边显著为负；
5. top5 alpha 显著为负；
6. 任何步骤需要看 holdout 才能决定。

## 9. 产物

- 因子确认：cluster map、代表表、覆盖率、pooled/bull/bear IC、bootstrap 读数；
- 权重：每折 N/λ、权重向量、in-sample/CV 指标；
- 评估：逐日 recall、配对差、block CI、regime 分层、`abs8` 对照；
- 测试：V2 稳定性/IC/代表选择口径；
- 文档：执行报告 + CHANGELOG + README 索引。

## 10. 明确不做

- 不跑 v2 GOT；不新增 LLM；不补 A6；
- 不把市场/regime 作为 Node 2 特征（只用于分层/评估）；
- 不搜新因子、不翻符号、不调 K、不回调既有阈值；
- 不用 holdout 做任何迭代选择；
- 本轮不切生产、不新增开关、不写生产模型卡。
