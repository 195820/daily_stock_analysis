# GOT v5 Stage 1 报告：个股单引擎三臂基线（2026-12-02）

> 预注册：`docs/got/plans/GOT_V5_ENGINE_PREREGISTRATION_20261202.md` §2（含 §6 运行前勘误，冻结口径）
> 上游设计：`got_v5.md` §3 / §6
> 纪律：零 LLM、零网络、零生产写入；只读 `data/_replay/` 与 `data/board_constituents/`。
> 脚本：`scripts/audit_v5_stage1_stock_baseline.py`（`generated_at=2026-12-02T16:07:03`，`elapsed_s=102.1`，`python 3.10.20`）
> 产物：`data/_replay/v5_stage1_stock_baseline.json`

**Stage 0 前提线（单行）**：`data/_replay/v5_stage0_probe.json` 的 `premise_supported=false`（Δ`pre_ret5`=+0.35pp、Δ`pre_burst_frac`=−4.94pp、4 fold 仅 2 个 `pre_burst_frac` Δ>0）；按 §1 该探针无停止门禁，Stage 1 照跑，本报告全部结论不依赖"个股先动、板块后成"前提。

## 1. 协议（冻结口径）

**样本**：`stock_ohlcv_cache_strict_raw.json` 个股-日 T，日期 ∈ [2026-06-01, 2026-11-05]，T-1 及之前 ≥21 个交易日；T+1/T+5 取自该股自身日期序列。

**标签**：`ret5 = qfq_close(T+5)/qfq_open(T+1) − 1`，`qfq_open(T+1)=raw_open(T+1)×qfq_close(T+1)/raw_close(T+1)`；`bench5 = _bench_fwd(000905.SH, T+1 open, T+5 close)`；`U5=(ret5−bench5)/(vol20×√5)`，`vol20` = T 前 20 个 qfq 日收益的样本标准差。

**特征（T 收盘可得，7 个）**：`vol_ratio_5_20`、`amplitude`、`close_pos`、`ret_5d`、`ret_20d`（当日截面中点分位 `(k+0.5)/n`，缺失→0.5）、`amt_z20`（T-19..T 20 日 amount 的 Z-Score，ddof=1，clip ±5）、`n_missing`。

**板块软上下文（仅 M1，5 个）**：`ctx_ma60_pct`（usable 板块 `close/ma60−1` 的截面分位）、`ctx_x_score`（板块-日面板 `x` 行有限列的**直接均值**；§6 勘误）、`ctx_amt_share_pct`（板块 20 日均额份额的截面分位）、`ctx_n_boards`、`ctx_missing`；个股取所属 usable 板块均值，无板块→三个 pct=0.5、`ctx_n_boards=0`、`ctx_missing=1`。

**三臂**：EW = 流动性闸门后全池等权；M0 = 7 特征 `HistGradientBoostingRegressor(max_depth=3, learning_rate=0.05, max_iter=200, l2_regularization=1.0, early_stopping=False, random_state=42)`，目标 U5；M1 = M0 + 5 个上下文特征。

**Walk-forward**：有效日 D = 单日有效行 ≥100 的日期；测试块 = `np.array_split(D[25:], 4)`；训练 = 块起点前全部日再 embargo 5 日；训练日 <20 → fold 无效。每测试日按预测分取 Top30，日值 = 选中股 U5 均值；有效 <10 只跳过。

**指标与门禁（每个流动性门槛独立）**：`sharpe = mean/std×√252`；`mdd = min(cumsum−cummax(cumsum))`（U5 单位，非百分比）。门禁 = `mean_folds(sharpe_M1−sharpe_M0)>0` 且 `sharpe_M1>sharpe_M0` 的 fold ≥3/4 且 `mean_folds(mdd_M1)≥mean_folds(mdd_M0)`；有效 fold <3 或测试日 <40 → INSUFFICIENT。

## 2. 覆盖与样本（诚实口径）

| 项 | 值 |
| --- | --- |
| 个股缓存声明 / 实际载入 / 有 ≥1 有效行 | 4032 / **3889** / **3740**（143 只零 bar，见 §6.3） |
| 可算个股-日（`n_rows_total`） | **313,504** |
| 有效（eligible）个股-日（`n_rows`） | **301,520**（96.2%） |
| 剔除明细 | ST 11,739；T+1 不可交易 244；标签缺失 1 |
| 有效交易日 D | **81**（2026-07-01 ~ 2026-10-29，单日有效行均 ≥100） |
| test fold 结构 | 4 fold × 14 测试日 = **56** 个测试日；训练日 20/34/48/62 |
| usable 板块 / 映射个股 | **157** / **3889**（与 Stage 0 的 157/358 上限一致） |
| 上下文覆盖（eligible 行） | **100.0%**（`ctx_covered_frac=1.0`，301,520 行） |
| 候选池（测试日日均） | ≥1e8 **2,366.3** 只；≥2e8 **1,554.1** 只；两门槛均选取 30.0 只/日 |
| 特征缺失（`n_missing`） | 均值 **0.0**（6 项特征在全部可算行均可得） |

边界：有效日受"21 根前序日线 + T+5 仍在缓存"共同约束，起点为 07-01（而非 06-01），终点 10-29；结论只覆盖 3,889 只 / 157 个 usable 板块 / 81 个有效交易日，**不可外推为全市场 5000 只或更长周期**。

## 3. 三臂逐 fold 结果

### 3.1 门槛 ≥1e8

| fold | 训练日 | 测试日 | EW sharpe | M0 sharpe | M1 sharpe | Δ(M1−M0) | EW mdd | M0 mdd | M1 mdd | Δmdd |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 (08-05~08-24) | 20 | 14 | 4.130 | 2.057 | 1.478 | **−0.579** | −0.400 | −1.947 | −2.344 | −0.397 |
| 2 (08-25~09-11) | 34 | 14 | 5.494 | 0.391 | 2.602 | **+2.211** | −0.698 | −3.397 | −3.397 | +0.000 |
| 3 (09-14~10-09) | 48 | 14 | 23.909 | 9.954 | 13.277 | **+3.323** | 0.000 | −2.445 | −1.891 | +0.554 |
| 4 (10-12~10-29) | 62 | 14 | 12.621 | 9.459 | 13.324 | **+3.865** | −0.224 | −1.026 | −0.291 | +0.735 |

### 3.2 门槛 ≥2e8

| fold | 训练日 | 测试日 | EW sharpe | M0 sharpe | M1 sharpe | Δ(M1−M0) | EW mdd | M0 mdd | M1 mdd | Δmdd |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 (08-05~08-24) | 20 | 14 | 2.180 | 1.247 | −0.384 | **−1.630** | −0.349 | −2.243 | −2.535 | −0.292 |
| 2 (08-25~09-11) | 34 | 14 | 6.090 | 1.222 | 3.003 | **+1.781** | −0.405 | −3.337 | −3.205 | +0.132 |
| 3 (09-14~10-09) | 48 | 14 | 23.420 | 9.693 | 13.311 | **+3.618** | 0.000 | −2.165 | −1.502 | +0.664 |
| 4 (10-12~10-29) | 62 | 14 | 6.990 | 10.521 | 9.546 | **−0.975** | −0.218 | −1.017 | −0.599 | +0.418 |

> 表中数值为 JSON 的 3 位舍入；`mdd` 为累计 U5 曲线回撤（U5 单位）。逐日序列（56 日/臂/门槛）见 `daily_series`。

## 4. 门禁判定

| 门槛 | 有效 fold | 测试日 | mean sharpe M1 | mean sharpe M0 | mean sharpe EW | mean Δsharpe(M1−M0) | fold 正向 | mean mdd M1 | mean mdd M0 | mean Δmdd | 判定 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| **≥1e8** | 4 | 56 | 7.6699 | 5.4650 | 11.5388 | **+2.2049** | **3/4** | −1.9807 | −2.2038 | **+0.2230** | **PASS** |
| **≥2e8** | 4 | 56 | 6.3688 | 5.6706 | 9.6701 | **+0.6982** | **2/4** | −1.9601 | −2.1907 | **+0.2306** | **FAIL** |

- ≥1e8：三项条件全满足（均值 Δsharpe=+2.204863>0；3/4 fold 正向；均值 Δmdd=+0.223047≥0）→ **PASS**。
- ≥2e8：均值 Δsharpe=+0.698242>0 且 Δmdd=+0.230609≥0，但正向 fold 仅 2/4 → **FAIL**。
- 两门槛均满足"有效 fold=4、测试日=56"，无 INSUFFICIENT。

**M1 / M0 对 EW（次指标）**：

| 门槛 | M1−EW sharpe | M0−EW sharpe | M1−EW mdd | M0−EW mdd |
| --- | ---: | ---: | ---: | ---: |
| ≥1e8 | **−3.8689** | **−6.0737** | −1.6502 | −1.8733 |
| ≥2e8 | **−3.3013** | **−3.9995** | −1.7173 | −1.9479 |

两门槛下 EW 的 Sharpe 与回撤均优于两个模型臂；模型臂的优势只体现在"日均 U5 更高"（≥1e8：EW 0.0437~0.3189/日，M0 最高 1.1883、M1 最高 1.2221，见 §3），代价是波动放大一个量级（由 `daily_series` 重算：≥1e8 日 U5 标准差 EW 0.205 vs M0 1.298 / M1 1.030）。

## 5. 结论与解释边界

1. **冻结门禁结论**：≥1e8 层 PASS（M1 相对 M0 的 Sharpe 提升 3/4 fold 同号、回撤不恶化）；≥2e8 层 FAIL（2/4 fold 正向）。结论必须按门槛分层，不能表述为"板块软上下文普遍有效"。
2. **单折驱动明显**：fold 3（09-14~10-09）EW Sharpe 23.9、M0 9.95、M1 13.28，是两门槛 M1−M0 正差的主要来源；fold 1 两门槛均为负。仅 4 个 14 日 fold，门禁通过不等于稳健。
3. **EW 全面占优**：流动性闸门后等权池在两门槛的 Sharpe 与 MDD 均优于 Top30 模型组合。模型把日均 U5 从 0.04~0.32 抬到 0.34~1.19，但日 U5 波动放大到 5~6 倍，风险调整后反而落后。这是本轮最值得注意的反向读数。
4. **方法边界**：标签为重叠的 5 日窗口，逐日 U5 序列高度自相关，`√252` 年化 Sharpe 会系统性放大；mdd 为累计 U5 回撤而非资金曲线回撤。门禁按预注册执行，但绝对 Sharpe 量级不应直接与实盘比较。
5. Stage 0 前提未成立（`premise_supported=false`），本轮 PASS/FAIL 不构成对"个股先动、板块后成"的支持证据。

## 6. 勘误与偏离登记

### 6.1 冻结后勘误（运行前，非结果驱动）

- 预注册 §2.3 写作 `x` 为 77 因子；实测 `node2_single_ranking_dataset.npz` 的 `x.shape=(198228, 47)`，47 列为 `audit_node2_weighted_composite.WEIGHTED_KEYS` 的方向对齐 midrank 分位（值域 [0,1]）。
- 因此 `ctx_base77_pct` 按 §6 勘误改为 **`ctx_x_score`** = 该板块当日 `x` 行有限列的**直接均值**（已是分位，不再做二次截面分位）。其余口径不变。
- 已在 §6（勘误段）冻结，本报告不计为结果驱动偏离。

### 6.2 实现细节（规格未明示处，运行前冻结）

- `vol20` = T-19..T 共 20 个 qfq 日收益的样本标准差（ddof=1，≥15 个有效值），`U5` 分母用 `vol20×√5`。
- `amt_z20` 窗口 T-19..T（20 个 `amount=raw_close×vol×100`），ddof=1；`std≤1e-9` 记为该特征缺失（不提名 Z 值），结果 clip 到 ±5。
- 5 个截面分位的分母 = **当日特征可算的全部个股-日**（含 ST 与 T+1 不可交易标的），资格过滤在分位计算之后；中点口径 `(k+0.5)/n`，同值按代码定序，缺失→0.5。
- 20 日日均成交额要求窗口内 20 根 bar 齐全；否则该股-日不进入任一流动性门槛候选（训练行不受门槛约束）。
- 板块级上下文缺失（<60 根 bar 的 ma60、无 20 日成交额、面板缺该板块-日 `x` 行）在**板块层**以 0.5 中性填充；个股上下文取所属 usable 板块均值。
- `coverage.n_rows` 定义为 eligible 行（301,520）；`n_rows_total`（313,504）为全部可算行，二者差异来自 §2 的剔除明细。

### 6.3 数据边界（非口径偏离）

- `strict_raw` 声明 4032 只，实际载入 3,889 只（143 只 `raw` 为空，属缓存 `failed` 列表）；其中 3,740 只至少 1 个 eligible 个股-日。
- 标签要求 T+5 ≤ 2026-11-05，故最后有效信号日 2026-10-29；板块缓存截至 2026-11-09，但标签端先行截断。
- 未做任何历史回填、未调用 LLM/网络、未写 `data/got_daily/`。

## 7. 证据路径

| 项 | 路径 |
| --- | --- |
| 预注册（含 §6 勘误） | `docs/got/plans/GOT_V5_ENGINE_PREREGISTRATION_20261202.md` |
| 上游设计 | `got_v5.md` §3 / §6 |
| 脚本 | `scripts/audit_v5_stage1_stock_baseline.py` |
| 结果 JSON | `data/_replay/v5_stage1_stock_baseline.json` |
| Stage 0 探针 | `data/_replay/v5_stage0_probe.json`、`docs/got/plans/GOT_V5_STAGE0_PROBE_20261202.md` |
| 个股缓存 | `data/_replay/stock_ohlcv_cache_strict_raw.json` |
| 板块缓存 | `data/_replay/board_ohlcv_cache.json` |
| 板块因子面板 | `data/_replay/node2_single_ranking_dataset.npz` |
| 成分映射 | `data/board_constituents/{concept_em,industry_em}.csv`、`data/wencai_board_aliases.json` |
| 基准 | `data/_replay/index_ohlcv_cache.json`（000905.SH） |
