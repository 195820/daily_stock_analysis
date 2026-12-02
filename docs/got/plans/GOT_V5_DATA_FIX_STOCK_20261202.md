# GOT v5 数据修复：全 A 股 2024-06-18..2026-11-09 日线缓存重建（2026-12-02）

> 状态：**已完成，全部验收项 PASS**（2026-12-02，含同日 cat9/15 mask 补丁）。本报告与
> [`data/_replay/v5_data_fix_stock_validation.json`](../../../data/_replay/v5_data_fix_stock_validation.json)
> 同源，正文数字均取自该 JSON；不修改任何生产代码、不读取 `.env`、零 LLM 调用。

## 1. 目标与产物

| 产物 | 路径 | 规模 |
|---|---|---|
| 构建脚本 | [`scripts/build_all_stock_ohlcv_2024_2026.py`](../../../scripts/build_all_stock_ohlcv_2024_2026.py) | 单文件，支持 `--limit`/断点续跑/流式装配 |
| 全 A 股日线缓存 | [`data/_replay/stock_ohlcv_cache_all_2024_2026.json`](../../../data/_replay/stock_ohlcv_cache_all_2024_2026.json) | 310,243,677 B（310.2 MB，含 masks +1,787 B），5,225 只，2,971,608 根 bar |
| 校验报告 | [`data/_replay/v5_data_fix_stock_validation.json`](../../../data/_replay/v5_data_fix_stock_validation.json) | 6 项验收逐项 pass/fail + 5 只重点标的除权日明细 + 365 只交叉校验明细 + 4 条 mask 明细 |
| 断点目录 | `data/_replay/_v5_history_parts/` | 每只股票一个 `<code>.json`，含 universe 缓存与 smoke 产物 |

时间区间：**2024-06-18 .. 2026-11-09**（581 个交易日）。构建耗时：抓取 11m19s（8 线程）+ 装配/校验约 3min。

## 2. 口径

### 2.1 universe（5,225 只）

- TDX `get_security_list`：SH 全量 27,826 行、SZ 全量 24,850 行（1000 行/页）；
- 仅保留 A 股前缀：SH `600/601/603/605/688/689`、SZ `000/001/002/003/300/301`；
  排除 B 股（200/900）、基金、债券、指数；
- 结果：**SH 2,320 + SZ 2,905 = 5,225 只**（含 ST，含停牌/新上市）。

### 2.2 raw（未复权）

- 每只股票一次 `client.bars(symbol=code, frequency=9, start=0, offset=800)`（TDX 单页上限 800 根，覆盖 2023-08 至构建日，足够覆盖区间并回溯除权所需的前收盘）；
- 缓存行：`[date, open, high, low, close, volume, amount]`（volume=手，amount=元）；
- 只保留 `2024-06-18 <= date <= 2026-11-09`；不使用 DataFrame 自算的 `pct_chg`。

### 2.3 qfq（真实前复权 = TDX XDXR 事件）

只用 XDXR `category==1`（除权除息）事件；对每个事件取**事件日前最后一根 bar 的 raw close** 作 `prev_close`：

```
f = (prev_close - fenhong/10 + (peigu/10)*peigujia)
    / (prev_close * (1 + songzhuangu/10 + peigu/10))
```

- `fenhong` / `songzhuangu` / `peigu` 为每 10 股口径，`peigujia` 为每股配股价；
- 每根 bar：`adj_factor = Π(f | event_date > bar_date)`，`qfq_close = raw_close × adj_factor`（保留 4 位小数）；
- 无前序 bar 或 `prev_close<=0` 的事件跳过（全库 56,697 个 cat1 事件中 42,689 个为 2023-08 之前、800 根窗口之外的历史事件，不影响窗口内任何 bar；窗口内 cat1 事件 **11,587 个 / 538 个除权日**）；
- 复权锚点 = 构建日已知的最新除权事件，故 `qfq_close` 末值不一定等于 raw 末值（窗口后事件造成**常数缩放**，不改变窗口内任何收益率）；交叉校验按"每日比值"的离散度（MAD）判定，不受锚点影响。

### 2.4 断点与装配

- 每只股票成功即原子写 `_v5_history_parts/<code>.json`（`status=ok/empty/error`）；
- 失败（异常）写 `error` checkpoint，外层重试轮自动重抓；中断后重跑自动跳过 `ok/empty`；
- 装配**流式**写紧凑 JSON（meta 先占位后回填），不把 3M 根 bar 读进内存；失败不覆盖旧产物（`.tmp` → `os.replace`）。

### 2.5 缓存结构（兼容 `scripts/audit_node2_board_stock_dilution.load_stock_data`）

```json
{"meta": {"built_at","start","end","n_symbols","n_ashares","calendar_days",
          "qfq_source":"tdx_xdxr","raw_source","adjust_policy",
          "mask_rule","masked_codes","n_zero_bar","n_error","n_missing_part",
          "focus_codes","calendar_first","calendar_last"},
 "symbols": {"600519": {"name": "贵州茅台",
   "raw": [["2024-06-18", 1530.89, 1554.54, 1516.68, 1521.5, 41258.0, 6317591040.0], ...],
   "qfq_close": [["2024-06-18", 1382.5663], ...],
   "adj_factor": [["2024-06-18", 0.90868635], ...],
   "xdxr": [{"date","category","fenhong","songzhuangu","peigu","peigujia"}, ...],
   "raw_source": "MootdxFetcher(未复权)",
   "qfq_source": "TDX XDXR 前复权(close×adj_factor)",
   "factor_stats": {"events_total","events_used","events_skipped"}},
   "000908": {"...": "...",
   "mask_dates": ["2026-03-03", "...", "2026-03-18"],
   "mask_reason": "cr_9_15_unadjusted",
   "mask_event_date": "2026-03-11"}},
 "masks": {"000908": {"event_date": "2026-03-11", "dates": ["..."], "reason": "cr_9_15_unadjusted"}}}
```

`raw` 每行 7 字段（含 amount），满足 loader 的 `len(row)>=6` 且 `row[:6]` 取值；`qfq_close` 每行 `[date, qfq]`。
smoke 缓存已用真实 `load_stock_data()` 跑通；全量按同构逐条校验（见 §4 `loader_compat`）。

### 2.6 cat9/15 事件 mask（2026-12-02 补丁）

TDX 的 `category=9`（转配股上市）与 `category=15`（股本变动）**不属于 cat1 除权除息**，
按本缓存口径不参与前复权，但事件日 raw 价格会出现超过涨跌停上限的缺口。补丁规则：

1. 扫描全部 5,225 只 part 的 raw 序列，找相邻交易日（日历间隔 ≤4d）、`|raw_ret| > 涨跌停上限 +1pp`、
   且 `(prev, cur]` 内无 cat1 事件的缺口，且排除新股前 10 根 bar；
2. **仅对候选股各调用一次 XDXR**（不重抓 5,225 只的 bars），确认事件日存在 `category∈{9,15}`；
   已确认结果缓存在 part 的 `xdxr_cr_9_15`，重跑零网络调用；
3. 对命中的事件日，取**该股自身**交易日序列中事件 bar 前后各 5 根（含事件 bar，共 11 根）写入：
   - 符号级：`mask_dates` / `mask_reason="cr_9_15_unadjusted"` / `mask_event_date`；
   - 顶层：`masks: {code: {event_date, dates[], reason}}`，`meta.masked_codes` 计数；
4. **不** mask cat1 事件，也**不** mask 新股上市前 10 根 bar 的宽幅波动。

mask 是"数据可用日"标记：下游做日收益/标签时应剔除这些日期，其他字段与历史 loader 完全兼容
（loader 只读 `meta`+`symbols`，新增键被忽略）。

## 3. 结果

| 指标 | 值 |
|---|---|
| 覆盖（`n_ashares`） | **5,225** |
| 有 bar 的股票 | 5,222 |
| 总 bar 数 | **2,971,608** |
| 每只股票 bar 中位数 | **581**（满窗口） |
| bar 分布 | 581 根 4,254 只；≥500 根 5,048 只；100–499 根 142 只；10–99 根 31 只；<10 根 1 只 |
| 主日历 | **581 天**（2024-06-18 .. 2026-11-09） |
| 零 bar | **3 只（0.0574%）**：301661 猎奇智能（无任何 bar）、688827 钶锐锶（17 根全部晚于 2026-11-09）、688845 N傲拓（1 根，2026-12-02 上市） |
| mask 股票 | **4 只**（000908 / 002713 / 600165 / 603559），每只 11 个交易日（事件 bar ±5） |

抓取韧性：首轮 520 只因某 TDX 节点超时（`全部 9 个节点验活失败`）落 error checkpoint；重试轮全部恢复，最终 `ok=5224 / empty=1 / error=0`。

## 4. 验收项（与 JSON `criteria` 一一对应）

| # | 判据 | 结果 | 值 |
|---|---|---|---|
| 1 | `coverage_gt_4800` | **PASS** | 5,225 > 4,800 |
| 2 | `calendar_days_ge_550` | **PASS** | 581 ≥ 550 |
| 3 | `zero_bar_share_lt_2pct` | **PASS** | 3 / 5,225 = 0.0574% < 2% |
| 4 | `qfq_crosscheck_mad_lt_0p5pct` | **PASS** | 365/365 通过；MAD 中位 0.0%，P90 0.0184%，最大 0.4012% < 0.5% |
| 5 | `loader_compat` | **PASS** | 0 条字段不合规（新增 `mask_*`/`masks` 键被 loader 忽略） |
| 6 | `unadjusted_gap_after_mask` | **PASS** | 0 条未 mask 的非新股缺口；4 个 mask window 全部等于事件 bar ±5 |

`overall_pass = true`。

## 5. 五只重点标的：除权日 raw vs qfq（无假跌）

差值 = raw 当日收益 − qfq 当日收益（负值即 raw 的除权缺口被 qfq 修掉）。全部 25 个除权日 `no_fake_drop=True`。

### 000001 平安银行（581 bars）
| 除权日 | 分红/10股 | raw 当日收益 | qfq 当日收益 | 差值(pp) |
|---|---|---|---|---|
| 2024-10-10 | 2.46 | 2.57% | 4.78% | -2.21 |
| 2025-06-12 | 3.62 | -1.43% | 1.67% | -3.11 |
| 2025-10-15 | 2.36 | -1.47% | 0.58% | -2.05 |
| 2026-06-12 | 3.60 | -0.53% | 2.74% | -3.27 |
| 2026-09-24 | 2.49 | -2.59% | -0.45% | -2.14 |

### 000858 五粮液（581 bars）
| 除权日 | 分红/10股 | raw 当日收益 | qfq 当日收益 | 差值(pp) |
|---|---|---|---|---|
| 2024-07-12 | 46.70 | -2.36% | 1.26% | -3.62 |
| 2025-01-23 | 25.76 | -1.30% | 0.69% | -1.99 |
| 2025-07-18 | 31.69 | -1.62% | 0.92% | -2.54 |
| 2025-12-18 | 25.78 | -2.62% | -0.35% | -2.27 |
| 2026-07-16 | 25.80 | -3.27% | 0.11% | -3.38 |

### 600036 招商银行（581 bars）
| 除权日 | 分红/10股 | raw 当日收益 | qfq 当日收益 | 差值(pp) |
|---|---|---|---|---|
| 2024-07-11 | 19.72 | **-5.13%** | **0.59%** | -5.72 |
| 2025-07-11 | 20.00 | -5.39% | -1.30% | -4.09 |
| 2026-01-16 | 10.13 | -3.47% | -0.96% | -2.50 |
| 2026-07-10 | 10.03 | -1.78% | 0.91% | -2.70 |

### 600519 贵州茅台（581 bars）
| 除权日 | 分红/10股 | raw 当日收益 | qfq 当日收益 | 差值(pp) |
|---|---|---|---|---|
| 2024-06-19 | 308.76 | -1.35% | 0.70% | -2.04 |
| 2024-12-20 | 238.82 | -1.87% | -0.34% | -1.53 |
| 2025-06-26 | 276.73 | -1.10% | 0.84% | -1.94 |
| 2025-12-19 | 239.57 | -1.47% | 0.21% | -1.68 |
| 2026-06-26 | 280.24 | -3.59% | -1.30% | -2.28 |

### 601318 中国平安（581 bars）
| 除权日 | 分红/10股 | raw 当日收益 | qfq 当日收益 | 差值(pp) |
|---|---|---|---|---|
| 2024-07-26 | 15.00 | -3.48% | 0.05% | -3.53 |
| 2024-10-18 | 9.30 | 0.32% | 1.98% | -1.66 |
| 2025-06-30 | 16.20 | -2.60% | 0.25% | -2.85 |
| 2025-10-24 | 9.50 | -1.48% | 0.14% | -1.62 |
| 2026-06-10 | 17.50 | -1.32% | 1.99% | -3.31 |
| 2026-09-10 | 9.80 | -1.32% | 0.43% | -1.75 |

## 6. 与旧 efinance qfq 的交叉校验（365 只重叠标的）

- 重叠标的：365 / 365（旧缓存 2026-06-01..11-05，107 个交易日）；
- **365 只全部 MAD < 0.5%**，无失败标的；
- MAD（`median(|ratio−median|)/median`）：中位数 **0.0%**，均值 0.0059%，P90 0.0184%，最大 **0.4012%**；
- 297 只比值逐日完全一致（MAD=0），353 只 MAD<0.05%，364 只 MAD<0.10%；
- 每只股票的 median ratio 在 0.9813..1.0020 之间，逐日离散度才是 MAD 判据；两处系统性偏移均有明确证据：
  - `000703 恒逸石化`（MAD 0.4012%）：raw 逐日完全一致；efinance 对**纯现金分红**采用"等差"前复权（`raw−Σ分红`），本缓存按题设用"等比"乘性因子，二者收益率差随当日涨跌幅成比例，MAD 仍 <0.5%。
  - `600908 无锡银行`（median ratio 0.9813，MAD 0.0005%）、`600377 宁沪高速`（0.9829，MAD 0.0003%）：TDX 已含 2026-11-25 / 2026-12-07 的除权事件，旧 efinance 快照（11-05）没有，故整段呈常数缩放，逐日比值几乎不变。
- 全部 365 只的 `median_ratio`/`mad_pct`/`n` 见 JSON `crosscheck.per_stock`。

## 7. 异常标记（不参与 pass/fail，均为可解释样本）

### 7.1 qfq 单日 |收益| > 20%：275 条 / 2,971,608 个日收益（0.0093%）

| 分类 | 条数 | 说明 |
|---|---|---|
| 上市前 10 根 bar | 63 | 新股上市初期无/宽涨跌幅限制 |
| 相邻 bar 间隔 >4 自然日 | 23 | 停牌复牌跳空（如 000525 红太阳 2024-11-08→12-13 +27.5%） |
| 除权日 | 3 | 大比例送转导致 qfq 收益≠raw（300873、603007、688368） |
| 涨跌停板取整 | 181 | 创业板/科创板/ST 20% 涨跌停，实测 20.05%–20.20% |
| cat9/15 mask | 4 | 见 §7.3；已写入 `mask_dates` |
| 其它 | 1 | `688496 *ST清越 2026-09-10 -20.55%`（ST 20% 跌停 + 取整） |

"其它"原 5 条中的 4 条为 **TDX 非 cat1 公司行为**（同一日有 `category=9 转配股上市` + `category=15`，
无 cat1，故按题设不复权），本轮已按 §2.6 以 mask 标记，不再计入"其它"：

| 代码 | 名称 | 日期 | raw/qfq 当日收益 | TDX 事件 |
|---|---|---|---|---|
| 000908 | 石药景峰 | 2026-03-11 | -28.10% | cat9 转配股上市 + cat15 |
| 002713 | 东易日盛 | 2025-12-30 | -22.27% | cat9 转配股上市 + cat15 |
| 600165 | 宁科生物 | 2025-12-11 | -26.24% | cat9 转配股上市 + cat15 |
| 603559 | 中通国脉 | 2024-12-26 | -27.52% | cat9 转配股上市 + cat15 |

### 7.2 raw 跳空无 cat1 事件解释：105 条

| 分类 | 条数 | 说明 |
|---|---|---|
| 上市前 10 根 bar | 101 | 新股无涨跌幅限制 |
| masked_cr_9_15 | 4 | 即 §7.3 的 4 只 cat9/15 公司行为，已用 `mask_dates` 标记 |
| 其它 | 0 | 无残余 |

规则：相邻交易日（日历间隔 ≤4d）、|raw 收益| > 涨跌停近似上限+1pp、且 `(prev, cur]` 内无 cat1 事件；
落在 `masks[code].dates` 内的缺口归入 `masked_cr_9_15`，**不再计入残余**。

### 7.3 mask 明细（4 只，每只 11 个交易日）

window = 该股自身 raw 交易日序列中事件 bar 前后各 5 根（含事件 bar）。完整日期见缓存
`masks[code].dates` 与 validation `masks.entries`。

| 代码 | 名称 | 事件日 | 事件前收盘→事件日收盘 | raw 当日收益 | mask 首日 | mask 末日 |
|---|---|---|---|---|---|---|
| 000908 | 石药景峰 | 2026-03-11 | 2026-03-09 → 2026-03-11 | **-28.10%** | 2026-03-03 | 2026-03-18 |
| 002713 | 东易日盛 | 2025-12-30 | 2025-12-26 → 2025-12-30 | **-22.27%** | 2025-12-22 | 2026-01-08 |
| 600165 | 宁科生物 | 2025-12-11 | 2025-12-09 → 2025-12-11 | **-26.24%** | 2025-12-03 | 2025-12-18 |
| 603559 | 中通国脉 | 2024-12-26 | 2024-12-24 → 2024-12-26 | **-27.52%** | 2024-12-18 | 2025-01-03 |

mask 后 `unadjusted_gap_after_mask = 0`（排除新股前 10 根 bar）；4 个 window 与
`_mask_window(raw_dates, event_date)` 逐日一致，symbol 级 `mask_dates/mask_reason/mask_event_date`
与顶层 `masks` 完全对应。

## 8. 复现

```bash
PY=D:/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe

# smoke（20 只，含 5 只重点标的；产物写到断点目录，不覆盖正式缓存）
$PY scripts/build_all_stock_ohlcv_2024_2026.py --limit 20 --workers 6 \
  --cache-out data/_replay/_v5_history_parts/_smoke_cache.json \
  --validation-out data/_replay/_v5_history_parts/_smoke_validation.json

# 全量（断点续跑；已完成的 code 自动跳过）
$PY scripts/build_all_stock_ohlcv_2024_2026.py --workers 8

# 仅用现有 checkpoint 重装配 + 重校验（含 mask）
$PY scripts/build_all_stock_ohlcv_2024_2026.py --skip-fetch

# 离线重装配（复用 part 内已缓存的 cat9/15，不再发起 XDXR）
$PY scripts/build_all_stock_ohlcv_2024_2026.py --skip-fetch --no-mask-fetch
```

## 9. 偏离与已知局限

1. **缓存 raw 行含 amount（7 字段）**：任务流程图示例写 6 字段，但 §2 明确要求 `[date,o,h,l,c,vol,amount]`；7 字段同时满足 loader 的 `row[:6]` 取值，信息更完整。
2. **复权锚点**：`adj_factor` 按题设"事件严格晚于 bar 日期"对**全部已知 cat1 事件**连乘，包含 2026-11-09 之后至构建日（及 TDX 已预告）的除权事件。效果是每只股票窗口内整体乘一个常数，**不改变任何窗口内收益率**，但 `qfq_close` 末值可能不等于 raw 末值。
3. **cat9/cat15 公司行为不复权（已用 mask 处理）**：TDX 将"转配股上市/股本变化"记在 category 9/15，题设限定只用 category 1，因此 4 只股票（000908/002713/600165/603559）在事件日存在未修复的 raw 价格缺口。本轮不改变复权口径，改为在缓存中写入 `mask_dates`（事件 bar ±5 根，共 11 个交易日）与 `mask_reason="cr_9_15_unadjusted"`，下游做日收益/标签时应剔除；`unadjusted_gap_after_mask=0` 即残余为 0。不再需要"另立复权口径"。
4. **ST 5% 涨跌停未按当前名称回溯**：缓存只保存当前证券名称，历史 ST 状态未归档；若直接按当前名称套用 5% 上限，193 只含 ST 名称的股票会产生 7,342 条 >5% 的相邻日变动（多数发生在非 ST 期间，如 *ST美丽 的 10% 涨跌停段）。因此 mask 检测与残余判据沿用板块上限（主板 10% / 创业板科创板 20%），4 只 mask 标的均非 ST；待有历史 ST 状态源时再收紧。
5. **新股零 bar**：3 只零 bar 均为 2026-11-09 之后上市/无数据，占比 0.0574%，不影响主统计。
6. **仅 TDX 单源**：未用 efinance/akshare 回填缺失日；某只股票某日 TDX 无 bar 即视为停牌，不插值。
7. **抓取连接**：`MootdxFetcher` 每只股票一个会话（含验活探针），8 线程；单节点超时会触发 520 只 error checkpoint，重试轮全部恢复，产物无缺口。
