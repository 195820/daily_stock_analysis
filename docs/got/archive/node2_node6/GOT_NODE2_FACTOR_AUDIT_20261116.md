# GOT Node 2 四维强度因子审计（2026-11-16）

> 性质：**只读审计 + 回测证据归档**（2026-11-16 由仓库根移入 `docs/got/plans/`）。本文不含任何代码改动，因子调整另行实施。
> 关联：`docs/got/verification.md` 2026-11-16 条、`docs/CHANGELOG.md` 同日条、`local://node2-feature-universe-refactor-plan.md` §9。

## 0. 结论（四条）

1. **这四个因子不是从理论里选出来的**，而是 2026-08-04 Node 2 v2 重设计中「砍掉两个被数据证伪的维度 + 补两个可用替代」的**继承集**。
2. **权重 0.30/0.25/0.25/0.20 是工程先验，从未标定**：全仓库无脚本引用 `STRENGTH_WEIGHTS`，无前向收益优化记录，当年验收标准是「维度有效/不再 40% 权重报废」，不是「能预测收益」。
3. **全宇宙回测（344 板块/日、57 个归档日）显示强度因子在 5/10/20 日窗口方向全部为负**。T+10 最强 20% 组超额 −0.69%（CI95 [−1.25%, −0.13%]），T+20 最强 3 板块 −2.59%（CI95 [−4.10%, −0.88%]，胜率 22.7%）。
4. 因此 Node 2 v2 cutover 的**准入闸门**（top-k 超额 CI95 下界 > 0）未通过 → 代码保留、停在「因子校准」阶段，**不进入 shadow、不切换生产**。

## 1. 因子清单（生产口径）

代码：`src/got/node2/features.py:_calculate_raw_metrics`、`src/got/node2/constants.py:STRENGTH_WEIGHTS`

| 因子 | 公式 | 窗口 | 数据来源 | 权重 |
|---|---|---|---|---|
| `price_momentum` | `close[t] / close[t-4] − 1` | 5 日 | 板块指数日线 close（mootdx TCP） | **0.30** |
| `turnover_expansion` | `mean(amount[t-4..t]) / mean(amount[t-19..t])` | 5d / 20d | 板块成交额 | **0.25** |
| `relative_strength` | `close[t] / close[t-19] − 1` | 20 日 | 板块指数日线 close | **0.25** |
| `breadth_health` | `up_count / (up_count + down_count)` | 当日 | 成分股涨跌家数；无数据 → 0.5 | **0.20** |

归一化链：

1. `_apply_cross_sectional_ranking()` 把四个原始值各自转成**同日截面百分位**
   （`src/got/indicators.py:cross_sectional_rank`，口径为**去重值**排序 `(i+1)/n_unique`）。
2. `_calc_strength_score()` 按上表加权 **×100**，得到 `strength_score ∈ [0,100]`。

即 `strength_score` 是「四维百分位的加权和」，不是原始值、也不是最终 composite
（`composite` 在 Node 6 还要再乘一次 `lifecycle.time_weight`）。

## 2. 为什么是这四个：继承 + 修补

### 2.1 前身：旧 5 维（commit `ac76b8d` 删除前）

```python
STRENGTH_WEIGHTS = {
    "volume_price":       0.30,
    "price_momentum":     0.30,
    "market_breadth":     0.10,
    "relative_strength":  0.20,
    "capital_flow":       0.10,
}
```

### 2.2 两条量化诊断（2026-07-27 ~ 08-04，7 天真实运行）

| 旧维度 | 诊断结论 | 后果 |
|---|---|---|
| `volume_price` | mootdx 板块 K 线的 `volume` 是**指数型加总**，波动率极低，`vol_ratio` 全部 < 1.2 → 对所有概念板块**恒定 0.3** | **30% 权重报废** |
| `capital_flow` | 概念板块成交额日变化轻松超 5 亿，固定 `clip(±1.0)` → **全部饱和** | **10% 权重报废** |

合计 **40% 权重失效 → 连续两天分数四舍五入后完全相同**。这是 v2 重设计的直接触发点（`docs/CHANGELOG.md` Node 2 v2 重设计段）。

### 2.3 替换映射

| 旧 | 新 | 替换理由 |
|---|---|---|
| `volume_price`（0.30） | `turnover_expansion`（0.25） | 改用 `amount`（成交额）的 5d/20d 比，绕开「板块 volume 为加总指数」的坑 |
| `market_breadth`（0.10） | `breadth_health`（0.20） | 改为**成分股**涨跌家数口径，表达板块内部参与度 |
| `capital_flow`（0.10） | 删除 | 资金流判断移交 Node 3（`institutional_score` / 板块流 / DDE） |
| `price_momentum`（0.30） | 保留 0.30 | — |
| `relative_strength`（0.20） | 保留，升至 0.25 | — |

同时把全部维度改为**截面排名百分位**（参考 STMS 模型 / sector-rotation-v2），实现无量纲、自适应牛熊、抗离群。

### 2.4 结构覆盖与职责边界

四维覆盖三族：**价格**（5 日 + 20 日）× **量能** × **宽度**。

不在四维内、但在系统别处单独计算的维度：

| 维度 | 位置 |
|---|---|
| 资金流 | Node 3 `institutional_score` |
| 过热 / 拥挤 | `_detect_overheat_signal`（9 维）、`crowded_families` |
| 动量衰竭 | RRG 四象限、`momentum_state`（MEG） |
| 波动率 | 仅用于启动条件（`vol20` 分位） |
| 生命周期相位 | `lifecycle` 相位机（`src/got/sector_lifecycle.py`） |

所以四维是「Node 2 内部自足的最小集」，**不是全系统因子全集**。

## 3. 权重与归一化：工程先验，未标定

三条证据：

1. `ac76b8d`（2026-08-04）直接在常量里写下 0.30/0.25/0.25/0.20，commit message 与 CHANGELOG 均**无回测/优化段落**。
2. `grep -rn "STRENGTH_WEIGHTS" scripts/` 返回空——`calibrate_sector_thresholds.py` 等标定脚本只碰阈值，不碰因子权重。
3. v2 验收标准是「四维全部有效（不再恒定、不再饱和）、两天分数不再相同、行业/概念双视角分离」，属**数据质量验收**，而非**预测力验收**。

旁证：Node 4 的因子权重走过 BH-FDR 多重检验校准；Node 2 这四维没有。

## 4. 下游消费口径（易混淆点）

Node 6 `_pre_rank_features()` 融合的**四个输入**与 Node 2 的**四维因子不是同一组**：

| Node 6 输入 | 来源 |
|---|---|
| `strength_score` | 上表四维的加权结果（**内部已含 turnover_expansion**） |
| `indicators["price_momentum"]` | 四维之一的百分位值 |
| `indicators["breadth_health"]` | 四维之一的百分位值 |
| `indicators["relative_strength"]` | 四维之一的百分位值 |

- **`turnover_expansion` 不在其中**，只通过 `strength_score` 间接进入（被稀释到约 0.25/4 ≈ 6%）。
- 融合为**等权平均**（非上表权重），百分位口径用中点 `(k+0.5)/n`（Node 2 用去重值 `(i+1)/n_unique`，两者在 ties 上略有差异）。
- 取前 `PRE_RANK_K = 30`；实测 `universe` 臂与 `strength` 臂**逐日完全相同** → K 只决定 A6 prompt 规模，对 top-5 无影响，调 K 无收益。

## 5. 前向收益检验

### 5.1 方法（`scripts/backtest_node2_v2_universe.py`）

| 项 | 设定 |
|---|---|
| 候选 | `data/_replay/board_ohlcv_cache.json` **全量板块**，median **344/日**（不碰归档桶） |
| 因子 | 按生产函数逐日重算四维原始值 → 直接调 `_apply_cross_sectional_ranking` + `_calc_strength_score` |
| 短名单 | 调**真实** `AggregatorNode._pre_rank_features()`（K=30） |
| 收益 | T+1 **open** → T+k **close**（默认 k=5） |
| 基准 | 同日全宇宙等权 |
| 显著性 | `date_cluster_bootstrap_ci`（按日期簇） |
| 前视 | 无（因子 ≤ t，收益 t+1..） |
| 窗口 | 2026-08-01 ~ 11-30，57 个归档日（T+10/T+20 因尾部不足分别为 53/44 天） |

### 5.2 主结果（T+5，基准 −0.45%）

| 臂 | top1 | top3 | top5 | top3 CI95 | 胜率 |
|---|---|---|---|---|---|
| `universe`（v2 阳性路径） | −0.55% | **−0.33%** | −0.19% | [−1.11%, +0.44%] | 45.6% |
| `gated`（结构门 heuristic） | −0.32% | −0.35% | −0.13% | [−1.23%, +0.50%] | 49.1% |
| `inverse`（取最弱 k） | −0.05% | **+0.26%** | +0.23% | [−0.49%, +0.96%] | 54.4% |
| `archive`（旧桶，对照） | −1.57%（CI [−2.65%, −0.43%] 显著负） | −0.71% | −0.60% | [−1.48%, +0.14%] | 44.6% |

`archive` 臂显著为负，印证「旧桶候选 = 强度筛过的强侧」在本轮反转里压在亏损端；旧口径把问题放大了约 1pp（top1）／0.38pp（top3）。

### 5.3 分组单调性与 IC（T+5）

按 `strength_score` 等频 5 组（Q1 最弱 → Q5 最强）超额：

| Q1 | Q2 | Q3 | Q4 | Q5 |
|---|---|---|---|---|
| +0.26% | +0.12% | −0.05% | −0.07% | −0.27% |

- 单调递减，日 rank IC = **−0.075**，按日期簇 CI95 **[−0.153%, −0.001%]**（显著负）。
- Q5 内部：rank1-3 −0.33% / rank4-10 −0.46% / rank11+ −0.24%
  → **中段最差，不是「越极端越惨」**；单调性只成立于组均值。

### 5.4 跨持有窗口复核（同因子、同 universe）

| 持有 | 天数 | 基准 | IC（CI95） | Q1 最弱 | Q5 最强 | universe top3 |
|---|---|---|---|---|---|---|
| T+5 | 57 | −0.45% | −0.075（[−0.153, −0.001]） | +0.26% | −0.27% | −0.33%（[−1.11, +0.44]） |
| T+10 | 53 | −1.50% | −0.126（[−0.204, −0.042]） | **+0.62%（[+0.08, +1.23]）** | **−0.69%（[−1.25, −0.13]）** | −0.09%（[−1.37, +1.27]） |
| T+20 | 44 | −2.97% | −0.102（[−0.175, −0.028]） | +0.51%（[−0.15, +1.19]） | **−0.85%（[−1.58, −0.16]）** | **−2.59%（[−4.10, −0.88]，胜率 22.7%）** |

方向在三个窗口一致为负；**T+10 的 Q1 是本轮唯一 CI 下界 > 0 的信号（+0.62%）**，但属反转侧。

### 5.5 产物

- `data/_replay/node2_v2_universe_backtest_h5.json`
- `data/_replay/node2_v2_universe_backtest_h10.json`
- `data/_replay/node2_v2_universe_backtest_h20.json`
- 旧桶口径对照：`data/_replay/node2_v2_backtest_20260801_20261130.json`（**仅对照，其 CI 不作为主证据**）

## 6. 判定

1. **不是「v2 选股差」**。v2 的 universe 扩张本身没有增加负 alpha；`universe` 臂与 `strength` 臂逐日相同，说明问题不在候选池大小、不在 K。
2. **是「四维强度在 5–20 日方向为负」**。这是因子方向/性质问题，不是工程实现问题。
3. **唯一显著正超额（T+10 最弱 20% 等权，+0.62%）属反转策略**，不能为 cutover 背书。
4. 按计划 §9：准入闸门未过 → 不进入 shadow、不切换生产；代码停在因子校准。

## 7. 未证伪的竞争解释：高 beta 补跌

窗口内基准持续下行（−0.45% → −2.97%），「强度高的板块 beta 更高，下跌市里跑输」可以同时解释：① IC 为负；② T+5 不显著、T+10/T+20 显著（beta 暴露需时间兑现）；③ 弱侧只「少亏」不「赚钱」。

**判别实验（待做）**：按基准当日涨跌把交易日分成两组，比较 `Q5 − Q1` spread。

| spread 分布 | 结论 | 校准方向 |
|---|---|---|
| 只在下跌日显著为负 | **beta/择时问题**，不是因子反向 | 不改符号；在 bear regime 把强度降为门控或直接空仓 |
| 涨跌日均为负 | 真反转 | 改符号或换因子 |

## 8. 校准候选（后续实施，本文不落地）

按优先级：

| 优先级 | 动作 | 目的 | 成本 |
|---|---|---|---|
| **P0** | 单因子归因：4 个因子各自 IC + Q1–Q5 + 分窗口 | 定位是「全反向」还是「某一两个拖累」（`price_momentum` + `relative_strength` 占 0.55 权重，是首要嫌疑） | 低（同批数据） |
| **P1** | 基准涨跌分组 spread（见 §7） | 区分「beta」与「反转」 | 低 |
| **P2** | 权重重标定：现权重 vs 等权 vs 只留正 IC 因子 | 若等权≈现权重 → 权重不是问题 | 低 |
| **P3** | 结构性重设计：把 strength 从**排序键**降为**参与门控**，另立排序因子；或加过热/追高惩罚 | 改变假设，而非调参 | 中 |

**明确不做**：改 universe、调 `PRE_RANK_K`、用 shadow 短样本调参。

## 9. 边界与复现

**能力边界**
- 归档只保存候选桶、lookup、capital/news/sentiment 与部分 board OHLCV，**不保存全量 analyzed 板块的原始 K 线 / 成分 / 宽度 / 资金流**。
- 回测覆盖确定性路径（因子/短名单/分组/标签），**不含 A6 glue 与个股层（Phase 2 漏斗、埋伏道、T1 终审均未跑）**。
- 因此本文结论只对「板块层、等权、T+5/10/20」成立；不能外推到「选股收益」。

**与生产的口径差异**
- 截面分母：回测 = 当日有 21+ 根 K 线的全部缓存板块（median 344）；生产 = 当日 matched 候选集（约 161）。分位更细，排序基本不变。

**复现**

```bash
cd /e/daily_stock_analysis
P=D:/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe

# 全宇宙口径（主证据）
$P scripts/backtest_node2_v2_universe.py --window 2026-08-01~2026-11-30
# 跨窗口
$P scripts/backtest_node2_v2_universe.py --window 2026-08-01~2026-11-30 --forward-days 10
$P scripts/backtest_node2_v2_universe.py --window 2026-08-01~2026-11-30 --forward-days 20
# 旧桶口径（仅对照）
$P scripts/backtest_node2_v2.py --window 2026-08-01~2026-11-30
```

## 10. 一次典型误读（供后续讨论对齐）

> 「动量好的票反而跌得惨。」

三处需要校正：

1. **不是「票」**：测的是板块指数，个股层无证据。
2. **不是「动量」单项**：是四维加权分；动量+相对强度占 0.55，量能与宽度尚未拆分（P0 才回答）。
3. **不是「跌得惨」而是「超额为负」**：窗口内绝对收益全为负（基准 −0.45% → −2.97%），强侧只是**多亏**（T+20 最强 3 板块 −5.56% vs 基准 −2.97%），弱侧只是**少亏**。

---

**变更记录**
- 2026-11-16 创建。数据来自 `board_ohlcv_cache` 全宇宙回测（57/53/44 个交易日），代码零改动。
