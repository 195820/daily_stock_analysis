# GOT v5.1 个股多周期扫描预注册（2026-12-02）

> 状态：**冻结（运行前）**。本文件在 Phase 1 扫描启动前写成；运行后只追加结果，不改口径。
> 范围：离线研究。零生产写入、零 LLM 调用、零 `policy.py` / `aggregator.py` / v2 链路改动。
> 数据：`data/_replay/stock_ohlcv_cache_all_2024_2026.json`（2024-06-18 ~ 2026-11-09，581 个自然交易日、555 个有效交易日、5,225 只 A 股、TDX XDXR 乘性前复权）。

---

## 0. 立项纠偏（与 Stage 1 四项切片的关系）

Stage 1 已证伪「ST/新股污染」和「Top-30 集中度」为主因：

- D10 年化 U5 −10.86 vs EW −1.95，D10 排 10/10，RankIC +0.0076 → 头部反转/无截面 Alpha；
- ST 0、新股 0.66%；剔除后 M1−EW Sharpe 反而 −1.149 → −1.288；
- Top200 / 1/vol20 加权仍低于 EW；
- M0 6/6 折输 EW，M1 仅 3/5 折赢 EW。

本方案把「训练标签」与「实盘级净值评价」解耦，检验三件事：

1. 拉长预测窗口到 10–15 日，5 日头部反转是否消失；
2. 换掉无界 `U_H` 标签，改为截面超额秩，是否解除低波/小微盘 Beta 绑架；
3. 用 H 份滚动子仓位的真实日度净值（扣双边 0.20%）替代 `mean(U_H)` 累加，是否仍能跑赢同池 EW。

### 0.1 关键事实纠正：F0 不是 47 列

计划文本写「F0 现行 47 列 OHLCV Midrank」，与仓库实现不符：

- 现行 **个股** Stage 1 基线 M0 实际是 **7 列**：`vol_ratio_5_20`、`amplitude`、`close_pos`、`ret_5d`、`ret_20d`、`amt_z20`、`n_missing`；
- **47 列**是**板块面板 `x`**（`_load_data()` 的 `p_x`），不是个股特征；它只通过 `ctx_x_score`（板块 47 列均值）进入 M1 上下文。

本预注册以**实际旧基线 7 列**为 F0，避免把板块面板当个股特征。F2 的「板块软上下文」使用现行 5 列（3 连续 + `ctx_n_boards` + `ctx_missing`），其中 `ctx_x_score` 就是 47 列面板向个股的映射。若后续要展开 47 列逐列上下文，另立预注册。

---

## 1. 数据底座与清洗（冻结）

| 项 | 冻结口径 |
| --- | --- |
| 个股缓存 | `data/_replay/stock_ohlcv_cache_all_2024_2026.json`；`raw` 未复权成交/涨跌停，`qfq_close` = close×adj_factor（TDX XDXR 事件前复权） |
| 板块 | `data/_replay/board_ohlcv_cache.json` + `data/_replay/tdx_board_constituents.json`（339 个有成分板块） |
| 基准 | L_rank/L_vol_clip **不扣指数**：超额 = 个股 H 日收益 − 同日同流动性池全池等权均值；000905 仅作报告旁注，不参与标签 |
| 可交易 | T 日盘后判定：非 ST/*ST、T+1 成交量 > 0、T+1 非一字涨停；T+H 在个股自身交易日序列内 |
| 次新 | 缓存内可用 bar 数 ≥ 60（代理「上市满 60 个交易日」）。缓存起点 2024-06-18，对 2024-06 前上市股前 60 日会被多剔；测试期从 `D[120:]` 开始，实际影响仅限样本头部 |
| 异常 | `mask_dates` 在特征回看 20 日或标签窗口 T+1..T+H 内任一触碰 → 整行剔除 |
| 流动性 | `amt20` = T 前 20 个交易日均成交额；分别跑 `≥1e8` 与 `≥2e8` 两档，独立报告 |
| 确定性 | 全链路排序 `(-score, code)`；禁止不稳定 `argsort`；重放同输入逐日 `max|Δ|=0` |

---

## 2. 标签（冻结）

对信号日 T、窗口 H：

```
retH_i,T = qfq_close_i,T+H / (raw_open_i,T+1 × adj_factor_i,T+1) − 1
```

- 只使用个股自身交易日序列：T+1 是下一根可交易 bar；停牌股自然顺延。
- 标签在 T+H 收盘才知道；特征只用 T 及之前。

同日同门槛可交易池（非 ST、T+1 可交易、bar≥60、H 窗口可用、mask 通过）：

```
r_ex_i,T = retH_i,T − mean_pool(retH_T)
```

### 2.1 主标签 L_rank

1. 当日 `r_ex` 截面 1% / 99% 缩尾；
2. 截面平均秩 Midrank：`(avg_rank − 0.5) / n`，范围 (0,1)，同值取平均秩；
3. GBDT 回归目标 = 该值。

### 2.2 对照标签 L_vol_clip

```
vol_clip_i,T = max(vol20_i,T, CS_P25(vol20_T))
r_vol_i,T  = r_ex_i,T / vol_clip_i,T
```

`vol20` = T 前 20 个 qfq 日收益样本标准差（ddof=1，T-19..T）；`CS_P25` 为同日同池 25 分位；若 P25 ≤0/缺失，用 `1e-6` 兜底。`r_vol` 同样 1%/99% 缩尾后 Midrank。L_vol_clip 为对照，不参与 Gate 1。

---

## 3. 特征（冻结）

所有特征在 T 日盘后计算；缺失不参与当日分位分母，填 0.5，并计入 `n_missing`。分位在当日**全部候选行**上计算（与旧 Stage 1 的 `pct_rank_by_day` 一致），再按流动性门槛过滤。

### F0（旧基线，7 列）

| 列 | 定义 |
| --- | --- |
| `vol_ratio_5_20` | 5 日均量 / 20 日均量（Midrank） |
| `amplitude` | (high_T − low_T) / close_{T−1}（Midrank） |
| `close_pos` | (close_T − low_T) / (high_T − low_T)，range=0 → 0.5（Midrank） |
| `ret_5d` | qfq_close_T / qfq_close_{T−5} − 1（Midrank） |
| `ret_20d` | qfq_close_T / qfq_close_{T−20} − 1（Midrank） |
| `amt_z20` | (amt_T − mean20)/std20，截断 ±5（**不 rank**，与旧实现一致） |
| `n_missing` | 上述 6 项中缺失个数（原始计数） |

### F1（中短期纠偏，9 列）

剔除 F0 的 5 个短线过热/高换手追涨项（`vol_ratio_5_20`、`amplitude`、`close_pos`、`ret_5d`、`amt_z20`），保留并新增：

| 列 | 定义 |
| --- | --- |
| `ret_10d` | qfq_close_T / qfq_close_{T−10} − 1 |
| `ret_20d` | qfq_close_T / qfq_close_{T−20} − 1 |
| `ret_60d` | qfq_close_T / qfq_close_{T−60} − 1 |
| `range_pos_20` | (qfq_close_T − min(qfq_low_{T−19..T})) / (max(qfq_high_{T−19..T}) − min(...))，clip [0,1] |
| `range_pos_60` | 同上，60 日窗口 |
| `vol_contraction_20_60` | vol20 / vol60（qfq 日收益样本标准差；vol60≤0 → 缺失） |
| `pv_div_20` | −corr(日 qfq 收益, 日成交额变化) over T−19..T；≥15 个有效对；值越高=量价越背离 |
| `amt_exp_20_60` | amt20 / amt60，clip [0.5, 2.0]；温和放量 |
| `n_missing` | 上述 8 项缺失个数（原始计数） |

除 `n_missing` 外，其余 8 列均做当日截面 Midrank；`pv_div_20` 的 raw 值先算再 rank。

### F2（F1 + 板块软上下文，14 列）

仅在 **F1 L_rank 通过 Gate 1** 后启动。追加 5 列（个股取 339 板块映射均值；无映射 → `ctx_missing=1`）：

- `ctx_ma60_pct`（板块 60 日偏离度分位）
- `ctx_x_score`（板块 47 列 `x` 均值）
- `ctx_amt_share_pct`（板块 20 日均额分位）
- `ctx_n_boards`（映射板块数）
- `ctx_missing`（无上下文 = 1，否则 0）

---

## 4. 模型与切分（冻结）

- `HistGradientBoostingRegressor(max_depth=3, max_iter=200, learning_rate=0.05, l2_regularization=1.0, early_stopping=False, random_state=42)`。
- 全量截面样本，不做额外的中间带剔除（nogap）；训练日 < 测试首日 − H（embargo=H）。
- 6 折扩张窗口：`D` = 单日有效行 ≥100 的交易日；`array_split(D[120:], 6)`；每折测试块为连续测试日；训练日 < 测试首日 − H 且 ≥100 天，否则该折无效。
- 每折独立训练/预测；同一折内不跨折重训。
- `MIN_TEST_DAYS=200` 为**总 OOS 测试日**下限；6 折必须全部有效，否则该组合 `INSUFFICIENT`。

---

## 5. 预测力层（冻结）

- 每日 RankIC = Spearman(pred, `r_ex`)；OOS 日均 RankIC、ICIR = mean/std×√252、6 折正 IC 折数。
- 十分位：每日按 `(-pred, code)` 排序，`array_split` 成 10 桶（D10 最高分）；输出 D1..D10 的 `r_ex` 均值、年化值 `mean(r_ex)×252/H`、D10−D1、桶序 Spearman、D10 排名。
- **D10 vs EW 显著性**：EW 的 `r_ex` 均值恒为 0；对每日 D10 均值序列做 circular block bootstrap（block=max(H,20)，1000 次，seed=42），取 95% CI。CI 下界 >0 记为显著。
- D1 尾部同理，CI 上界 <0 记为显著负超额。

## 6. 实盘组合层：H 份滚动日度净值（冻结）

### 6.1 结构

- 总资金分 H 份；信号日 T 的 Top-K 在 **T+1 开盘**等权买入，**T+H 收盘**卖出，持满 H 个交易日。
- 每个交易日一个子仓位到期；到期子仓位在 T+H 收盘卖出（扣卖出成本），现金过夜，次日 T+H+1 开盘用该笔资金买入新子仓位（扣买入成本）。
- 启动期：前 H 个信号日依次建仓，每份用初始资金的 1/H；未建仓部分为现金（0 收益）。之后新子仓位用到期子仓位的净回款。
- 子仓位内**不调仓**；等权只在建仓时成立；停牌用最后收盘价 carry；建仓日无开盘价的股票剔除。
- 同池 EW：同一信号日、同一可交易池，等权买入全部池内股票，其余规则与 Top-K 完全相同。

### 6.2 成本

- 单边 0.10%（佣金+滑点+印花税综合）；建仓/卖出各一次。
- 滚动一次 = 到期卖出 0.10% + 新仓买入 0.10% = 滚动资金的 0.20%；首次建仓与最终清仓各 0.10%。
- 成本在 NAV 内扣，报告「扣费后」口径。

### 6.3 指标

- 每折独立 NAV：从该折首个建仓日收盘起，到该折信号对应的最后一个 T+H 收盘（必要时最终清仓）止；逐日收益非重叠。
- Sharpe = mean(R_t)/std(R_t)×√252；MDD = min(NAV/cummax−1)；年化 = (NAV_end/NAV_start)^(252/n)−1。
- 相对 EW：年化差、日均差×252、逐折胜率。
- K ∈ {30, 50, 100}；Gate 只看 50/100（计划原文），30 为报告。

### 6.4 边界

- 标签 T+1 open→T+H close 与子仓位 T+1 open→T+H close **完全对齐**；唯一现金缺口是到期日收盘到次日的过夜现金（0 收益），已在 NAV 中体现。
- 每折尾部子仓位允许在 T+H 收盘自然退出；若 T+H 超出缓存末日，该信号不进入组合（与标签可用性一致）。
- EW 基准与模型使用同一信号日、同一成本、同一建仓/退出规则；不做「买入持有指数」的美化。

---

## 7. Gate 1 与三叉路（冻结）

### 7.1 扫描网格

- 主实验（Gate 依据）：F1 × L_rank × H{5,10,15,20} × liq{1e8,2e8} = 8。
- 旧基线参照（不参与 Gate）：F0 × L_rank × H{5,10,15,20} × liq{1e8,2e8} = 8。
- 对照标签（不参与 Gate）：L_vol_clip × {F0,F1} × H{10,15} × liq{1e8,2e8} = 8。
- F2：仅当 F1 L_rank 在某个 H 通过 Gate 1 后，追加 F2 × L_rank × H* × liq{1e8,2e8} = 2（Phase 2）。

### 7.2 Gate 1（F1 L_rank 任一 H/liq 组合全部满足）

1. OOS 日均 RankIC ≥0.025 且 ≥4/6 折为正；
2. D10 `r_ex` 均值显著 >0（block bootstrap 95% CI 下界 >0）且 D10 在 10 桶中排名 ≤2；
3. 扣费后 Top-50 与 Top-100：Sharpe 均跑赢同池 EW（≥4/6 折），且 MDD 均不恶化（≥4/6 折）。

`INSUFFICIENT`（有效折 <6 或总测试日 <200）不算通过。

### 7.3 路径裁决

- **A**：Gate 1 在 H∈{10,15} 通过 → 进入 Phase 2（Top-K 排序损失 / F2）。
- **A′**：Gate 1 仅在 H∈{5,20} 通过 → 报告为非目标周期通过；Phase 2 需用户显式批准，不自动推进。
- **B**：无 Gate 1，但任一 H 的 D1 `r_ex` 均值显著 <0（CI 上界 <0）→ 切换「宽基/等权底仓 + 排雷」，不追 Alpha。
- **C**：四个 H 的 F1 L_rank 日均 RankIC 全 <0.015 → 冻结纯日频 OHLCV 建模，接受 EW/流动性池为底仓，转向正交数据（资金流/财务/预期修正）与 Node 7/LLM 负面事件排雷。
- **no-go**：以上都不满足 → 停止，不接线生产；记录「无 Alpha、无尾部可利用性」。

---

## 8. 交付物与命令

- 预注册：本文件。
- 脚本：`scripts/audit_v5_1_horizon_scan.py`；单测 `tests/test_v5_1_horizon_scan.py`。
- 离线结果：`data/_replay/v5_1_horizon_scan_{5,10,15,20}d.json`（不入 git）。
- 报告：`docs/got/plans/GOT_V5_1_HORIZON_SCAN_REPORT.md`。
- 命令示例：
  - `python scripts/audit_v5_1_horizon_scan.py --grid phase1`
  - `python scripts/audit_v5_1_horizon_scan.py --grid f2 --h 10`（仅 Gate 1 通过后）
- **不接线生产**：不修改 `src/got/nodes/aggregator.py`、`src/got/node6/policy.py`、v2 链路；不写 `data/got_daily/`。

---

## 9. 已知限制（冻结披露）

1. 标签为 H 日重叠前向收益；RankIC/十分位的逐日序列存在 H−1 重叠，ICIR 与 bootstrap 用 block≥H 缓解，不能当独立样本。
2. 缓存起点 2024-06-18；「上市满 60 日」用缓存 bar 数代理，2024-06 前上市股在样本头部会被多剔；测试期从 D[120:] 开始，影响有限。
3. 日频 open/close 成交假设；未建模涨跌停排队、冲击成本、融券/借券；0.10% 单边为研究假设。
4. EW 基准每 H 日全额换仓，成本按 0.20%/次计；这是保守上限，不是指数复制成本。
5. 标签 `r_ex` 用同日全池等权均值去 Beta，仍残留行业/风格暴露；F2 只做软上下文，不做中性化。
6. 5 折/6 折的逐折结果不构成统计独立；Gate 的 4/6 是稳健性门槛，不是显著性证明。
7. 不包含 2026-11-09 之后的样本；不包含盘中数据、龙虎榜、北向、财务数据。

---

## 10. 变更控制

- 本文件冻结后，Phase 1 只追加 JSON/报告结果；任何口径改动（标签、特征、NAV、Gate）必须另开预注册并标注日期，不得回头改本文件。
- 若运行失败/数据缺失，报告写 `INSUFFICIENT` 或 `FAILED`，不补造结果。
