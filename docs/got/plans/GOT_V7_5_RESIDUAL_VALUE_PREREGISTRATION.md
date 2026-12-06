# GOT v7.5 底座剩余价值预注册

- 日期：2026-12-04
- 状态：**冻结后执行**；本文件写定所有阈值/权重/池定义/门禁，2026 OOS 只开盒一次。
- 来源方案：[`../archive/research_drafts/got_v7_5.md`](../archive/research_drafts/got_v7_5.md)（v7.5 Draft，原仓库根）。
- 性质：纯离线研究 + 只读雷达；生产 v2 零写入、零 LLM、零网络依赖。

## 0. 数据边界与窗口修正

v7.5 原稿写 Discovery `2024-06 ~ 2025-12`。实际固定资产边界：

| 数据 | 实际起点 | 证据 |
| :--- | :--- | :--- |
| 30m 全市场 Parquet | **2024-11-20** | `data/_intraday_30m/2024-11.parquet` |
| v7 逐股逐日面板 | **2024-11-25** | `data/_replay/v7_panel.parquet` |
| 日线 qfq / XDXR 缓存 | 2024-06 起 | 日线缓存有 2024-06，但 13:30 特征不可得 |

**冻结口径**：

- Discovery：`2024-11-25 .. 2025-12-31`（30m 可用窗口；不再声称 2024-06）。
- OOS：`2026-01-01 .. 2026-11-09`（204 日，与 v6/v7 一致）。
- 模块一宏观分位使用 `T-250..T`、最少 60 日；前 60 个交易日为 warmup，无分数、不参与 Discovery 汇总。
- 模块二/三凡需 60 日回看的指标，同样 warmup；不向前填充到 warmup 之前。
- 不在 2026 OOS 上搜索阈值、权重、池规模或 K。

## 1. 模块一：13:30 宏观宽度与组合仓位择时

### 1.1 当日可交易池

`macro_universe`：

```text
~is_st
& eligible
& close_1330 > 0
& prev_close > 0
& morning_amount > 0
& masked == False
```

不使用 `tier_amt65`，避免把宏观宽度缩成高流动性子样本。

### 1.2 四维原始指标（全部 `T` 日 13:30 前）

1. `breadth_ma20_1330`：`close_1330 > rolling_mean(close_1330, 20)` 的股票占比；均线含当日，只用 T 及以前。
2. `breadth_ma60_1330`：同上，窗口 60。
3. `lu_strength_1330`：`13:30` 涨停家数 ÷ `(涨停 + 跌停 + 1)`。
   - 涨停：`close_1330 >= prev_close * (1 + limit_pct) - 0.005`
   - 跌停：`close_1330 <= prev_close * (1 - limit_pct) + 0.005`
4. `prev_lu_prem_1330`：昨日 13:30 涨停股票在今日 13:30 的平均收益；昨日涨停标记只来自昨日。
5. `mkt_amt_pct60_1330`：全池 `09:30–13:30` 总成交额在过去 60 个交易日（含当日）的滚动分位；最少 20 日。
6. `mkt_vol20_med`：全池 `vol_20d` 截面中位数；反向维度。

### 1.3 平滑、归一化、状态机

- 四维各做 `EMA(span=5, adjust=False)`。
- 每个维度在 `[T-250, T]` 内做当前值百分位，最少 60 个有效点；`mkt_vol20_med` 取 `1 - pct`。
- `macro_score_1330` = 四个百分位的等权均值；有效维度 <3 时记 `NaN`。
- 三档离散仓位：
  - 满仓 `W=1.00`：`score >= 0.50`，由低档升入需连续 2 个交易日满足。
  - 中性 `W=0.50`：`0.30 <= score < 0.50`；满仓降至半仓的触发线为 `score < 0.40`。
  - 防守 `W=0.15`：`score < 0.25` 连续 2 日，或单日极端恐慌熔断。
- 恐慌熔断：`13:30` 跌停家数 / 全池 > 3% **且** `breadth_ma20_1330 < 0.20`；当日立即降至 `W=0.15`。
- 初始状态：第一个有效分数日，`score >= 0.30` → 半仓，否则防守；不在首日直接满仓。
- 仓位成本：对 `|ΔW_t|` 扣双边 0.20%；0.30% 压测。现金收益 0%。
- 执行：`T` 日 14:00 前复权 VWAP 调仓，`W_t` 只作用于 `T` 之后的基础净值日收益。

## 2. 模块二：三维排雷 + 四臂联合审计

### 2.1 三维 `veto_score_1330`

每日在底仓池内做截面 Midrank（`(rank-1)/(n-1)`，缺失不参与排名）：

```text
veto_score =
    0.50 * midrank(vol_20d)
  + 0.25 * midrank(abn_turn_5_60)
  + 0.25 * midrank(-vol_surge_ret_15d)
```

- `abn_turn_5_60`：同一股票 `turnover_1330` 的 5 日均值 / 60 日均值；5 日最少 3 点，60 日最少 20 点，含当日。
- `-vol_surge_ret_15d`：v7 面板已有 15 日 117 根 30m bar 放量激增收益，取负号；高值 = 更负向派发。
- 三项中至少 2 项有效才计算；全缺失或只有 1 项有效的股票 **不剔除**（fail-open）。
- 每个调仓日剔除 `veto_score` 最高的 20%；缺失分数的股票保留。
- 删除 `max_ret_20d`（与 `vol_20d` 相关 +0.860）。

### 2.2 三类底仓池

| 池 | 定义 |
| :--- | :--- |
| `Pool_amt65` | `eligible & tier_amt65` |
| `Active_Top300` | `eligible & ~is_st`；按 `T-1` 前 20 日 `morning_amount` 均值排名前 300 |
| `MidLarge_MV500` | `eligible & ~is_st`；按 `T-1` `float_shares × close_1330` 排名前 500 |

`Active_Top300` 与 `MidLarge_MV500` 都只使用 `T-1` 及以前；T 日不参与排名。

### 2.3 H-Tranche 与四臂

- `H=15`；每日部署 1/15 资金，持有 15 个交易日；入场首日扣双边 0.20%。
- 组合日收益 = 当日活跃 cohort 收益 / 15；未部署资金收益 0。
- Arm 0：纯底仓满仓。
- Arm 1：纯底仓 + 三维排雷（剔除最高 20%）。
- Arm 2：宏观三档仓位 × 纯底仓。
- Arm 3：宏观三档仓位 × 排雷后底仓。
- Arm 2/3 的宏观仓位只缩放基础净值日收益；仓位变动成本按 `|ΔW| × 0.20%` 单独扣除。

### 2.4 Gate M1+M2（硬门禁）

必须在 `Pool_amt65` 与 `Active_Top300` 两池**同时**满足：

1. `Arm3` 相对 `Arm0` 最大回撤绝对收窄 **≥ 8pp**。
2. `Arm3` 的聚合年化、Sharpe、Calmar 严格优于 `Arm0`；且 `Arm3` 在 **≥3/4** 个 2026 季度折 Sharpe 优于 `Arm0`。
3. 0.30% 成本压测下，`Arm3` 对 `Arm0` 的收益优势与回撤收窄仍同向；全年宏观仓位切换单边次数 **≤12**。
4. `Arm3` 的 Calmar 严格优于 `Arm1` 与 `Arm2`。

任一条件不满足 → Gate M1+M2 FAIL，不封装为日常建议。

## 3. 模块三：板块微观聚合与 T3 触发

### 3.1 行业与防泄漏

- 历史审计只用 `tdxhy.cfg` 稳定行业表（`IndustryMap`，`tdxhy.cfg` + `incon.dat`），**不用** `block_gn.dat` 历史回推。
- 板块至少 5 只当日可交易成分股才纳入截面。
- 所有输入只用 `T` 日 13:30 前字段；`entry_vwap`、`daily_vwap_adj`、13:35 后 30m 行一律禁用。
- 13:30 qfq VWAP：`(morning_amount / morning_volume) × adj_factor`；`adj_factor` 来自日线缓存，按 `(code, trade_date)` 精确匹配。
- 输出宽表保留全量字段；前瞻供数只是旁路 Parquet，不写生产。

### 3.2 四维指标

1. `pioneer_density`：行业内 `13:30` 涨停或 `pct_1330 >= 0.7 × limit_pct` 的成分股占比。
2. `pioneer_z20`：`pioneer_density` 相对过去 20 个交易日（shift 1，不含当日）的 Z-Score；最少 10 日。
3. `leader_top2_excess`：行业内当日涨幅前 2 与 `morning_amount` 前 2 的并集，等权平均收益 − 全市场等权平均收益。
4. `sector_turn_surprise`：以 `float_mv = float_shares × close_1330` 加权的行业 `turnover_1330`，除以过去 20 日（shift 1）同口径加权换手的均值。
5. `sector_vwap_breadth`：行业内 `close_1330 > vwap_1330_qfq` 的成分股占比。
6. `crowded_penalty`：行业内 `ma60_bias = close_1330 / MA60(close_1330) - 1` 处于全市场前 15% 的成分股占比。

### 3.3 T3 触发分数（冻结）

每日行业截面 `z_cs`（均值/标准差，至少 5 个行业）：

```text
t3_score =
    mean(
        z_cs(pioneer_z20),
        z_cs(leader_top2_excess),
        z_cs(sector_turn_surprise),
        z_cs(sector_vwap_breadth)
    )
    - 0.25 * z_cs(crowded_penalty)
```

等权四维，拥挤度只做 0.25 惩罚；不搜索其他权重。

### 3.4 标签、基线、K

- 行业日收益：行业内 `eligible` 成分股 `pct_1330` 等权平均。
- `Y_high`：未来 5 日行业收益减全市场等权收益，除以 `sigma20 × sqrt(5)`，截面排名前 15%。
- `ma60_bias` 基线：行业等权净值 / 其 60 日均线 − 1；同日截面 Top-K。
- 主 K=10；敏感性 K=20。
- 风格切换日：当日行业收益排名与 5 日前排名的 Spearman 相关系数最低的 20% 交易日；至少 20 个交易日。

### 3.5 Gate M3（硬门禁）

1. **异质性**：`T3` Top10 与 `ma60_bias` Top10 的日均重合度 **< 40%**。
2. **风格切换日补盲**：等容量替换组合（保留 `ma60` Top5 + 从 `T3` 中选 5 个不在 `ma60` Top10 的行业）的 Recall 相对纯 `ma60` Top10 净提升 **≥ +5pp**；同容量，不用并集扩容。
3. **无损/零泄漏**：把 `13:35–15:00` 的 30m 行篡改后，13:30 聚合宽表 `max|Δ| = 0`；有效行业覆盖率（≥5 只）**100%**。

任一失败 → Gate M3 FAIL，不接入 Node 6 `[T3 微观触发]`。

## 4. 执行边界

- 先跑 Discovery-only 冻结检查；确认无未来函数、阈值不变后，2026 OOS 只跑一次。
- 所有脚本输出写 `data/_replay/**`、`docs/got/plans/**`；不改生产表、GOT 归档、通知链路。
- 报告必须同时给出绝对收益/回撤，不得只报相对超额。
- 若 Gate 失败，不调参重跑；记录失败原因并封存本线。
