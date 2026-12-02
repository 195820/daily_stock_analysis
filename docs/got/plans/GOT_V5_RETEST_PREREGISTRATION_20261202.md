# GOT v5 重测预注册（新数据底座，2026-12-02）

> 前序：`GOT_V5_ENGINE_PREREGISTRATION_20261202.md` + Stage 0–3 报告（旧底座 4,032×107 / 157 板块）。
> **旧读数全部作废，不得引用。** 本文件在重测运行前冻结新口径。
> 数据修复报告：`GOT_V5_DATA_FIX_STOCK_20261202.md`、`GOT_V5_DATA_FIX_TDX_MAPPING_20261202.md`。

## 0. 新数据底座（冻结）

| 资产 | 路径 | 口径 |
| --- | --- | --- |
| 个股 | `data/_replay/stock_ohlcv_cache_all_2024_2026.json` | **5,225 只 × 581 日（2024-06-18~2026-11-09）**；raw 7 字段（含 amount）；`qfq_close` + `adj_factor`；`masks` |
| 板块映射 | `data/_replay/tdx_board_constituents.json` | **339/358** 板块有成分；5,215 只；19 个地区板块无 TDX 可下载成员 |
| 板块行情/标签 | `board_ohlcv_cache.json` + `node2_single_ranking_dataset.npz`（`_load_data()`） | 358 板块 / 561 面板日；仅使用 339 个有映射的板块 |
| 基准 | 000905.SH | 复用 `_bench_maps/_bench_fwd` |

### 0.1 股票池口径（必须按此表述）

- `n_symbols=5,225` 是 **TDX 证券列表按 A 股前缀过滤**（SH 600/601/603/605/688/689；SZ 000/001/002/003/300/301），**包含 ST、停牌、新上市**，不是“正常交易 A 股”严格口径。
- 报告必须同时给出：非 ST、T+1 有量、20 日成交额 ≥1e8 的“正常可交易池”数量（按日统计与末日快照），不得把 5,225 写成可交易池。

### 0.2 复权口径（冻结，禁止事后切换）

- `qfq_close = raw_close × adj_factor`，`adj_factor` 由 TDX XDXR **category=1** 事件按乘性公式计算：
  `f = (prev_close − fenhong/10 + (peigu/10)×peigujia) / (prev_close × (1 + songzhuangu/10 + peigu/10))`；
  每个日期取“所有晚于该日的事件 f 的连乘”。
- 与旧 efinance 纯现金分红等差前复权的差异（000703 最大 MAD 0.4012%）是**方法差异，不是缺陷**；重测统一使用乘性口径，不得在结果出来后切回旧口径。
- 4 只 category 9/15 转配股上市（000908/002713/600165/603559）的 `mask_dates`（事件日 ±5 交易日）在特征、标签、组合选择中**整行剔除**；其余股票不额外掩码。
- 新上市前 10 根 bar 的跳空不掩码（非除权）；ST 历史涨跌幅不按 5% 回推（报告登记）。

## 1. Stage 0 重测：个股先动、板块后成（描述性，无停止门禁）

- 样本：339 个有成分映射的板块 × 2024-06-18~2026-11-09；成分股来自 `tdx_board_constituents.json`；要求该板块-日有 ≥5 只成分股具备 ≥25 根前序 bar。
- 标签：`_load_data()` 的 Y_high top30（当日 U5 截面 Top30）。
- 统计：`pre_ret5`、`pre_burst_frac`（T-5..T-1 任一日 qfq 收益 ≥4% 的成分占比）、`pre_vol_ratio`（同旧口径）；成分股的 `mask_dates` 行剔除。
- 配对：同一板块内 Y 日 vs 非 Y 日（各 ≥5 日），Δ = mean(Y) − mean(non-Y)；汇总板块均值、Δ>0 占比；按板块-日时间序列 6 等分 fold。
- `premise_supported`：`Δ(pre_ret5)>0` 且 `Δ(pre_burst_frac)≥0.05` 且 6 fold 中 ≥4 个 `Δ(pre_burst_frac)>0`。
- 产物：`data/_replay/v5_retest_stage0.json`、`docs/got/plans/GOT_V5_RETEST_STAGE0_20261202.md`。

## 2. Stage 1 重测：个股三臂基线

### 2.1 样本/标签

- 股票池：5,225 只（含 ST/停牌/新上市，按 §0.1 表述）；训练与组合均要求：非 ST、T+1 `vol>0`、T+1 非一字涨停、T 前 ≥21 根 bar、标签 T+5 落在窗口内、不在 `mask_dates`。
- `ret5 = qfq_close(T+5)/qfq_open(T+1) − 1`，`qfq_open(T+1)=raw_open(T+1)×adj_factor(T+1)`；`bench5 = 000905 T+1 open→T+5 close`；`U5=(ret5−bench5)/(vol20×√5)`，`vol20` 为 T 前 20 个 qfq 日收益的样本标准差。
- 单日有效行 <100 的日期剔除；标签缺失剔除。

### 2.2 特征（与旧口径一致，冻结）

- 6 个 OHLCV：`vol_ratio_5_20`、`amplitude`、`close_pos`、`ret_5d`、`ret_20d`（当日截面中点分位）、`amt_z20`（用 raw amount 字段，20 日 Z，clip ±5）；`n_missing`。
- 板块上下文（仅 M1）：`ctx_ma60_pct`、`ctx_x_score`（47 列 x 行有限列直接均值）、`ctx_amt_share_pct`（20 日均额份额截面分位）、`ctx_n_boards`、`ctx_missing`；个股取 339 映射板块均值；无映射→0.5/0/1。
- 特征缺失→0.5（amt_z20 缺失→0）；截面分位分母为当日全部可算个股（资格过滤在分位之后，与旧口径一致）。

### 2.3 三臂与 walk-forward

- EW = 流动性闸门后全池等权；M0 = 7 特征 GBDT；M1 = M0 + 5 上下文特征 GBDT。GBDT 超参与旧口径一致（max_depth=3, lr=0.05, max_iter=200, l2=1.0, early_stopping=False, random_state=42）。
- 有效日 D（单日有效行 ≥100）；测试块 = `np.array_split(D[120:], 6)`；训练 = 块起点前全部日再 embargo 5 日；训练日 <100 → fold 无效。
- 组合：每测试日按预测分取 Top30，日值 = 选中股 U5 均值（缺失标签剔除，有效 <10 只跳过）；流动性门槛 ≥1e8 / ≥2e8 分开跑；训练行不受门槛限制。
- 指标：Sharpe = mean/std×√252；MDD = min(cumsum−cummax)（U5 单位）。

### 2.4 门禁（冻结）

- 每个门槛独立：`mean_folds(Sharpe_M1−Sharpe_M0)>0` 且 `Sharpe_M1>Sharpe_M0` 的 fold ≥4/6 且 `mean_folds(MDD_M1)≥mean_folds(MDD_M0)` → PASS；有效 fold <4 或测试日 <200 → INSUFFICIENT；否则 FAIL。
- 次指标：M1/M0 vs EW；逐 fold 明细；按“正常可交易池”口径报告覆盖率；每日序列落盘。
- 产物：`data/_replay/v5_retest_stage1.json`、`docs/got/plans/GOT_V5_RETEST_STAGE1_20261202.md`。

## 3. Stage 3 状态（本轮不重跑）

- 资金流归档仍只有 54 个有流日（2026-08-11~11-18），r2 日集下 35 个可用日；股票/板块映射修复**不改变**该数据源。
- 旧 Stage 3 读数（ma60 Δ−2.85pp、amt_share Δ−1.15pp，均 FAIL）继续有效，但只覆盖 35 日、9–10 月；不得因“数据已修复”而把它当新底座结果。
- 要扩展 Stage 3，必须先补历史板块资金流（≥2024-06），另立预注册；本轮不做。

## 4. Stage 2 状态（不重跑）

DDE/资金流可行性结论不变：`stock_dde` 3 行单日；同花顺批量资金流可行但仅净额；精确 DDE 需问财首屏 30 行/次。数据底座修复不改变该结论。

## 5. 偏离与产物纪律

- 冻结后任何口径改动写入对应报告「偏离登记」；不得静默改参数重跑。
- 零 LLM、零生产写入；脚本只读 `data/_replay` 与 `data/board_constituents`；报告落 `docs/got/plans/`。
- 报告格式：协议 → 覆盖（含 5,225 vs 正常可交易池）→ 结果表 → 门禁 → 偏离 → 证据路径。
