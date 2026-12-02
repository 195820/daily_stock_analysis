# GOT v5 实施预注册（Stage 0/1/2/3，2026-12-02）

> 上游设计：`got_v5.md`（单引擎选股 + 叙事仓位调节器）。
> 本文件在**运行任何探针与回测之前**冻结口径。冻结后偏离必须在对应报告逐条登记。
> 纪律：全程零 LLM、零生产路径写入；所有产物落 `data/_replay/`，报告落 `docs/got/plans/`。

## 0. 数据资产（冻结）

| 资产 | 路径 | 口径 |
| --- | --- | --- |
| 个股 OHLCV | `data/_replay/stock_ohlcv_cache_strict_raw.json` | 4032 只 × 2026-06-01 ~ 2026-11-05；`raw=[d,o,h,l,c,vol]`，`qfq_close` 逐日复权收盘 |
| 板块 OHLCV | `data/_replay/board_ohlcv_cache.json` | 358 块 × 2024-06-18 ~ 2026-11-09；含 open/high/low/close/volume/amount |
| 板块因子面板 | `data/_replay/node2_single_ranking_dataset.npz` | `dates/codes/ret5/x(77 因子)/regime`；`_load_data()` 提供 Y_high top30 标签 |
| 板块成分映射 | `data/board_constituents/{concept_em,industry_em}.csv` + `data/wencai_board_aliases.json` | 复用 `scripts/audit_node2_board_stock_dilution.py` 的 `mapping_coverage()`，仅 `usable` 板块 |
| 资金流归档 | `data/got_daily/<YYYYMMDD>/capital.json` | `evidence.sector_flow.sector_flow_all`（绝对净流入，亿元） |
| r2 缓存 | `data/_replay/node6_v4_recall_r2.json` + `node6_v4_recall_r2/*.json` | 63 日（2026-07-24 ~ 10-30），提供冻结日集与关系缓存 |
| 基准 | 000905.SH | 复用 `scripts/audit_node2_single_ranking_lane.py` 的 `_bench_maps/_bench_fwd` |

统一 Python：`D:/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe`。
复用既有加载器，禁止另写第二套缓存解析：`audit_node2_full_sample_factor_panel._load_data()`、`audit_node2_board_stock_dilution.{load_stock_data,load_em_boards,load_aliases,mapping_coverage,_one_word,_limit_threshold}`、`audit_node2_single_ranking_lane.{_bench_maps,_bench_fwd,_board_indices,_vol20}`、`src/got/node6/recall.{map_flows_to_codes,t2_zscore_nominees,ma60_bias_pct}`、`audit_node6_v4_recall.{load_flow_history}`。

## 1. Stage 0 探针：个股先动、板块后成（描述性，无停止门禁）

**目的**：为 Stage 1 的板块软上下文提供前提读数。探针不设停止门禁；若前提反向，Stage 1 照跑，但结论必须注明"前提未成立"。

**样本**：`_load_data()` 的板块-日，日期 ∈ [2026-06-01, 2026-11-05]，且该板块 `usable` 映射成分股 ∩ `strict_raw` ≥ 5 只。Y 定义沿用面板：当日板块 U5 截面 Top30 进入 `y_set`。

**成分股统计（每板块-日）**：
- `pre_ret5`：成分股 T-1 收盘（qfq）相对 T-6 收盘的 5 日收益，取成分均值；
- `pre_burst_frac`：成分股在 T-5 ~ T-1 任一日 qfq 日收益 ≥ 4% 的占比；
- `pre_vol_ratio`：成分股 `mean(vol[T-5:T-1]) / mean(vol[T-25:T-6])` 的均值。

**配对检验**：同一板块内比较 Y 日与非 Y 日（各需 ≥5 日），Δ = mean(Y) − mean(non-Y)；汇总 Δ 的板块均值、Δ>0 板块占比；按板块-日时间序列 4 等分 fold，统计各 fold Δ 的符号。

**premise_supported（冻结）**：`Δ(pre_ret5) > 0` 且 `Δ(pre_burst_frac) ≥ 0.05` 且 4 fold 中 ≥3 个 `Δ(pre_burst_frac) > 0`。

**产物**：`data/_replay/v5_stage0_probe.json`、`docs/got/plans/GOT_V5_STAGE0_PROBE_20261202.md`。

## 2. Stage 1：个股单引擎三臂基线（主实验）

### 2.1 样本与标签

- 个股-日：`strict_raw` 中日期 T ∈ [2026-06-01, T-5 仍在缓存内]；要求 T-1 及之前 ≥21 个交易日、`vol20 > 0`。
- `ret5 = qfq_close(T+5) / qfq_open(T+1) − 1`，其中 `qfq_open(T+1) = raw_open(T+1) × qfq_close(T+1)/raw_close(T+1)`。
- `bench5 = _bench_fwd(000905.SH, T+1 open, T+5 close)`；`U5 = (ret5 − bench5) / (vol20 × sqrt(5))`；`vol20` = T 前 20 个日 qfq 收益的样本标准差。
- 训练/测试行均要求：非 ST（名称含 ST 剔除）、T+1 `vol>0`、T+1 非一字涨停（`_one_word(..., "up")`）。
- 单日有效行 < 100 的日期剔除。

### 2.2 特征（冻结，全部在 T 收盘可得）

| 特征 | 定义 | 变换 |
| --- | --- | --- |
| `vol_ratio_5_20` | mean(vol[T-4..T]) / mean(vol[T-19..T]) | 当日截面分位 |
| `amplitude` | (high_T − low_T)/close_{T-1}（raw） | 当日截面分位 |
| `close_pos` | (close_T − low_T)/(high_T − low_T)（raw；区间 0 → 0.5） | 当日截面分位 |
| `ret_5d` | qfq_close_T/qfq_close_{T-5} − 1 | 当日截面分位 |
| `ret_20d` | qfq_close_T/qfq_close_{T-20} − 1 | 当日截面分位 |
| `amt_z20` | (amount_T − mean20)/std20，amount=raw_close×vol×100 | clip[-5,5] |
| `n_missing` | 上述 6 项缺失个数 | 原值 |

截面分位在**当日全部有效个股**上计算（中点口径，缺失→0.5）。

### 2.3 板块软上下文（仅 M1 臂）

- 映射：`mapping_coverage()` 的 `usable` 板块 → 反查每只成分股所属板块列表（多板块取均值）。
- 板块-日量：`ctx_ma60_pct`（`ma60_bias` 截面分位）、`ctx_base77_pct`（`x` 77 因子当日均值再取截面分位）、`ctx_amt_share_pct`（板块 20 日成交额占全体板块份额的截面分位）。
- 个股上下文：`ctx_ma60_pct/ctx_base77_pct/ctx_amt_share_pct` 取所属板块均值；`ctx_n_boards`=所属板块数；`ctx_missing`=1 若无可用板块。
- 无映射个股：三个 pct 填 0.5，`ctx_n_boards=0`，`ctx_missing=1`（不删样本）。

### 2.4 三臂与 walk-forward

- 臂：EW（流动性闸门后全池等权，无模型）、M0（6+1 特征 GBDT）、M1（M0 + 5 个上下文特征 GBDT）。
- GBDT：`HistGradientBoostingRegressor(max_depth=3, learning_rate=0.05, max_iter=200, l2_regularization=1.0, early_stopping=False, random_state=42)`，目标 U5。
- Fold：有效日序列 4 个连续测试块（`np.array_split(D[25:], 4)`）；训练 = 测试块起点前的全部日再 embargo 5 日；训练日 <20 的 fold 无效。
- 组合：每个测试日按预测分数取 Top30（通过流动性闸门与可交易过滤）；不足 30 取全部。日收益 = 选中股 U5 均值（缺失标签剔除；有效 <10 只则跳过该日）。
- 流动性分层：20 日日均成交额 ≥1e8、≥2e8 各跑一遍（训练同用该门槛筛候选？**否**：训练用全量有效行，仅组合选择用门槛）。

### 2.5 指标与门禁（冻结）

- `sharpe = mean(daily U5)/std(daily U5) × sqrt(252)`；`mdd = min(cumsum(daily U5) − cummax(cumsum(daily U5)))`。
- 主门禁（每个流动性门槛独立判定）：`mean_folds(sharpe_M1 − sharpe_M0) > 0` 且 `sharpe_M1 > sharpe_M0` 的 fold 数 ≥3/4 且 `mean_folds(mdd_M1) ≥ mean_folds(mdd_M0)`。
- 次指标：M1/M0 各自 vs EW；逐 fold 明细、覆盖率（映射个股占比、上下文缺失占比）、每日序列全部落盘。
- 结论三态：PASS / FAIL / INSUFFICIENT（有效 fold <3 或测试日 <40）。

**产物**：`data/_replay/v5_stage1_stock_baseline.json`、`docs/got/plans/GOT_V5_STAGE1_REPORT_20261202.md`。

## 3. Stage 3：轨 A 零 LLM 四象限回放

**日集**：`node6_v4_recall_r2.json` 的 `days[].date`（63 日）∩ 面板标签日 ∩ 当日 `capital.json` 有 `sector_flow_all`。

**量**：
- 板块资金 Z：复用 `t2_zscore_nominees(top_k=10000, window=20, min_obs=15)` 的 zscore 模式；`t2_mode=="abs"` 的日按缺失处理；同一 code 当日仅取一次。
- `ma60_pct`：`recall.ma60_bias_pct(board_cache, date)`；高位 = 截面分位 ≥ 0.7（主面板）。
- `amt_share60_pct`：板块当日成交额份额在自身过去 60 个板块-日中的时序分位（min 40）；高位 = ≥0.8（次面板，对应 §4.1 最终规则）。

**四象限**：高位 × (Z<0) / 高位 × (Z≥0)；低位两格仅描述。
**指标**：板块-日 pooled Y 命中率 = |Y ∩ 组| / |组|；4 个连续 fold 各算 Δ = hit(高位,Z≥0) − hit(高位,Z<0)。
**门禁（主面板 ma60）**：Δ ≥ 5pp 且 4 fold 中 ≥3 个 Δ > 0；次面板同规则、独立报告。
**产物**：`data/_replay/v5_stage3_quadrant.json`、`docs/got/plans/GOT_V5_STAGE3_QUADRANT_REPORT_20261202.md`。

## 4. Stage 2：个股 DDE 数据源可行性（门禁）

**离线证据**：`stock_dde` 全库行数与日期范围；源码盘点（`src/services/ths_screener.py`、`src/services/stock_screener.py`、`data_provider/{efinance,akshare}_fetcher.py`）确认是否已有全市场批量入口。

**活体探测（无重试，逐项 try/except，记录耗时/行数/错误）**：
1. 优先测批量接口（如 akshare/efinance 的当日全市场个股资金流排名），单次调用；
2. 测问财单次查询（`THSScreenerService.query("dde大单净量")`）耗时与返回行数；
3. 若均不可用，测单只个股接口 3 次取中位耗时。

**可行性判定（冻结）**：批量接口单日 ≤300s 且覆盖 ≥3000 只 → FEASIBLE；单只接口外推 5000 只 ≤3600s 且无封禁 → CONDITIONAL；否则 INFEASIBLE → Stage 2 降级为「板块级资金 + 个股量价代理」。**不实际跑 300 只**（O(300×latency) 可由外推判定），在报告登记该偏离。

**产物**：`data/_replay/v5_stage2_dde_feasibility.json`、`docs/got/plans/GOT_V5_STAGE2_FEASIBILITY_20261202.md`。

## 5. 偏离与产物纪律

- 本文件冻结后，任何口径改动写入对应报告「偏离登记」；不得静默改参数重跑。
- 每个脚本必须支持 `--json` 输出路径，默认值即上表路径；脚本头部 docstring 引用本文件。
- 报告格式：协议 → 覆盖/样本 → 结果表 → 门禁判定 → 偏离 → 证据路径。
- 不写生产归档（`data/got_daily/` 只读）、不调 LLM、不改 `src/` 生产代码；Stage 3 LLM 段与 Stage 4 影子不在本轮范围内。

## 6. 勘误（2026-12-02，Stage 1 出结果前）

- `data/_replay/node2_single_ranking_dataset.npz` 的 `x` 实测为 **47 列方向对齐 midrank 分位**（`audit_node2_weighted_composite.WEIGHTED_KEYS`，值域 [0,1]），不是 77 个原始因子。
- 因此 §2.3 的 `ctx_base77_pct` 修正为 **`ctx_x_score`** = 该板块当日 `x` 行在有限列上的**直接均值**（已是分位，**不再**做二次截面分位）；个股仍取所属板块均值；无可用板块仍填 0.5。
- 本勘误发生在 Stage 1 结果产生之前，不属结果驱动的口径偏离；Stage 1 报告登记为「冻结后勘误」。其余口径不变。
