# GOT v6 研究预注册：13:30 截断与分钟/筹码升维

> **状态**：Pre-Registration（Phase 0a 实测回填版；本文件先于任何 Phase 1 因子体检冻结）
> **适用范围**：纯离线研究。生产 v2 链路零写入、零 LLM。
> **前置**：v5.1 日频裸 OHLCV 多头线已封存（Gate 1 0/24）。
> **实现**：
> - `scripts/probe_v6_intraday_data.py`（Phase 0a 全市场探针）
> - `scripts/build_v6_intraday_1330_store.py`（Phase 0b Parquet 底座）
> - `scripts/audit_v6_intraday_1330.py`（Phase 1/2 审计）
> - `src/got/v6/{xdxr,store}.py`（PIT 股本、13:30 截断、13:35 VWAP）

---

## 1. 数据源事实与修正

| 能力 | 项目内实现 | 结论 |
| :--- | :--- | :--- |
| 分钟历史 | `mootdx` `bars(frequency=0/2)` 分页；既有证据 `scripts/probe_intraday_capabilities.py`、`scripts/build_replay_intraday_cache.py` | **唯一已实现的分钟源** |
| 分钟实时 | `mootdx` `bars(start=0, offset=N)` | 5m 可用；`offset=0` 取 0 根，必须给正 offset |
| 日线 / 前复权 | `data/_replay/stock_ohlcv_cache_all_2024_2026.json`（TDX XDXR cat1） | 5,225 只、581 日（2024-06-18..2026-11-09） |
| XDXR 股本 | `get_xdxr_info(market, code)` cat5；`panhouliutong` 单位万股 | 已确认字段；×1e4 得原始流通股本 |
| list_date | `get_finance_info(market, code).ipo_date` | 已确认；无效时留空并披露 |
| `efinance` / `baostock` | `EfinanceFetcher` 仅封装 `klt=101` 日线；`BaoStockFetcher` 仅 `frequency='d'` | **不得当作分钟源** |
| `akshare` 分钟 | 当前网络失败；项目未封装分钟路径 | 仅作外源备选，不计入 Phase 0a 通过 |

历史分钟探针口径：同一 `mootdx` 协议，5m=`frequency=0`、30m=`frequency=2`；每页 800 根，`start` 递增分页。单股 600000 的连通性不等于全市场门禁，Phase 0a 必须以日线缓存 5,225 只逐股分页统计。

---

## 2. Phase 0a：数据可行性硬门禁

### 2.1 探针口径

- universe：日线缓存 5,225 只沪深 A 股；逐日分母 = 当日有日线 bar 且名称不含 `ST` 的股票（历史 ST 无 PIT 源，报告显式披露）。
- 5m 完整日：当日 `<=13:30` 的 5m bar 数 `>=30`；30m 完整日：`>=5`。
- 覆盖率：当日完整 bar 的股票数 / 当日非 ST 日线股票数。
- 5m 门禁：全样本有效交易日（覆盖率 `>=90%`）`>=400` 且有效日均覆盖率 `>=90%`；不达标则检查 30m；两者均不达标则进入纯日线兜底轨（仅特征族 4+5）。
- 13:25/13:35 实时：探针同时记录当日最新 5m bar、当日 `<=13:30` bar 数；13:25/15:35 资金落盘由 `collect_daily_stock_flow.py` 双时点验证。

### 2.2 实测回填（Phase 0a 运行后）

| 项 | 5m（500 只分层样本） | 30m（全市场 5,222 只） |
| :--- | :--- | :--- |
| 首个覆盖率 `>=90%` 交易日 | **2024-11-25** | **2024-11-25** |
| 全样本有效交易日 | **474** | **474** |
| 全样本有效日均覆盖率 | **99.99%** | **99.98%** |
| 门禁（>=400 且 >=90%） | **样本 PASS**（不冒充全市场 5m 门禁） | **PASS**（474 >= 400，99.98% >= 90%） |
| 路由 | 30m 精确轨；5m 样本只作一致性校验 | |

> 5m 全市场 30 页/股分页受 TDX 单连接吞吐限制，本次未完成；5m 样本 `n=500` 与 30m 全市场在 `2024-11-25` 同日达到 100% 覆盖，故按预注册“5m 不达标则降级 30m”的规则选择 **30m**。全市场 30m 有数据的股票 5,222/5,225；5m 样本 474/474 个有效日，30m 全市场 474/474 个有效日。

### 2.3 缩短后的样本划分

- **发现集（Discovery）**：**`2024-11-25` 至 `2025-12-31`**；交易日 **270** 天（有效 **270** 天，日均覆盖率 99.97%）。
- **封存 OOS**：**`2026-01-01` 至 `2026-11-09`**；交易日 **204** 天（有效 **204** 天，日均覆盖率 100.00%）。
- 该缩短是对 30m 可获取历史的接受，不是缩小研究范围：Phase 1 只允许在 Discovery 上体检；OOS 在 Phase 2 前禁读。
- 5m 样本与 30m 全市场的首个有效日一致；5m 仅作为 bar 数/历史起点的一致性校验，不作为全市场 5m 门禁通过声明。
- **热身窗口**：30m store 从 `2024-11-01` 起（首根 30m 约 `2024-11-20`），日线缓存从 `2024-06-18` 起。族 1/2/3 的 20 日滚动与族 4/5 的 60 日滚动在 Discovery 最前若干日覆盖不足；Gate 1 只使用特征有效覆盖日，并报告 coverage。热身期只使用 T 日及以前的数据，不使用 T 日 13:30 之后的行。
- 日线兜底轨保留为失败路径：若 30m 门禁不达标，Discovery=`2024-06-18..2025-12-31`（377 日），OOS=`2026-01-01..2026-11-09`（204 日），仅启用特征族 4+5。

---

## 3. Phase 0b：底座与交易时点

### 3.1 复权与存储

- 5m/30m 价格 OHLC 逐日乘日线 XDXR `adj_factor`；`amount` 保持原始人民币金额；`volume` 保持原始股数。
- 强制 Parquet 按月分区：`data/_intraday_5m/YYYY-MM.parquet`（30m 为 `data/_intraday_30m/`）；行含 `code, trade_date, datetime, open, high, low, close, volume, amount, freq`。
- 不得用 JSON 承载全量分钟行（1.38 亿行级）。

### 3.2 13:30 物理隔离

- 特征构造器只接收 `datetime.time() <= 13:30` 的行（`src/got/v6/store.py::truncate_1330`）。
- 单测：篡改任意 `13:35–15:00` 行后，T 日特征与资格池输出 `max|Δ| = 0`。

### 3.3 PIT 股本 / 换手 / list_date

- `src/got/v6/xdxr.py`：**cat2/3/5/9** 股本事件（送配股上市/非流通股上市/股本变化/转配股上市；`panhouliutong × 1e4` 为事件后流通股本；cat15 为哨兵，忽略）→ `pit_raw_float_shares`；`turnover_rate = raw_volume / pit_raw_float_shares`；`list_date` 来自 `ipo_date`。
- **2026-12-03 修正**：首版只解析 cat5，全量核对发现 431/5,222 只 PIT 股本与当前 `liutongguben` 偏差 >5%（如 000520 缺 2014 cat9、000020 缺 2015 cat3、000565 缺 2015 cat2）。改为 cat2/3/5/9（忽略 cat15 哨兵）并重建缓存后：**当前日 2026-12-03 偏差 >5% 为 0/5,224**；2026-11-09 的 47 只偏差全部由 11-09 之后的股本事件解释。10 只送转/解禁股终端逐日核对仍为人工验收项；项目内以 `get_finance_info().liutong` 对照替代。
- 上市不足 60 个交易日的次新股用 `days_since_list` 剔除。
- `float_mv = raw_close * pit_raw_float_shares`；Phase 0b 抽查 10 只送转/解禁股，误差目标 `<0.5%`；`float_mv` 有效日覆盖率目标 `>=98%`。
- 退市股幸存者偏差清单显式披露；不得用当前 `block_gn.dat` 做长周期历史板块中性化，历史行业中性化只用 `tdxhy.cfg`。

### 3.4 13:35 撮合与净值

- 入场：T 日 `13:35–13:45` 5m VWAP（`vwap_window`）；若封死涨停/无成交，记为不可成交，保留现金或按确定性排序补位，**不剔除训练样本**。
- 出场：T+H 日 `13:35–13:45` VWAP；停牌/一字跌停顺延至首个可交易 5m bar，计入尾部回撤。
- 净值：`H-Tranche 13:35 Daily NAV`；排序 `(-pred, code)`；重放 `max|Δ|=0`。
- NAV 口径：序列以 `1.0` 起始；每个 cohort 在入场首日按 `(1+gross)*(1-cost)-1` 扣成本（首日 gross=0 也扣）；序列止于最后一个 cohort 的最后一个持有日；`daily_returns` 从 `nav[0]` 起算，不产生伪首日 0。
- 成本：默认双边 `0.20%`，附 `0.30%` 压力测试。

### 3.5 双时点前瞻资金

- `scripts/collect_daily_stock_flow.py`：`13:25` 与 `15:35` 两个快照，文件名带 `_1325` / `_1535`，meta 带 `snapshot_time`、`snapshot_at`；盘后 `--compute-tail` 生成 `_tail.csv`。
- 门禁：连续 10 日零失败；单日有效行 `>=5,000`、非空率 `>=95%`；跨日内容哈希不重复；攒满 60 日后再另立预注册入模。

---

## 4. 特征体系（入模前冻结 25–30 个）

> 诚实声明：五族仍是分钟/日线量价与股本变迁的高分辨率升维，不是完全独立的非量价正交源。Discovery 上计算截面相关性，`|ρ|>0.70` 的冗余项剔除或正交化。

### 族 1：T 日 09:30–13:30 实时状态
`ret_overnight`、`ret_intraday_1330`、`vol_ratio_1330`、`vwap_dev_1330`、`pm_open_strength`。

### 族 2：分钟级主动资金流代理
5m bar 权重 `w_k=(2c_k-h_k-l_k)/(h_k-l_k)`；平价/一字板用 `sign(c_k-c_{k-1})` 兜底。
`dde_proxy_1330`、`dde_proxy_5d/10d`、`dde_price_div_5d`。

### 族 3：日内微观结构与高阶矩
`smart_money_spread_5d/10d`、`pv_corr_5m_10d`、`rskew_5m_10d`、`down_vol_ratio_10d`。

### 族 4：真实筹码换手与风险
`turn_1330`、`abn_turn_5_60`、`turn_cv_20d`、`ln_float_mv`、`vol_20d`。

### 族 5：日线筹码/行为结构（日线兜底轨）
- 筹码成本：`Cost_d=(1-τ_d)Cost_{d-1}+τ_d VWAP_d`；`chip_cost_dev_1330`、`chip_profit_ratio_20d`。
- 理想反转：按换手/振幅中位数切分高/低活跃组；`ideal_rev_turn_20d`、`ideal_rev_amp_20d`。
- 隔夜 vs 日内：`roll_overnight_10d`、`roll_intraday_10d`、`overnight_intraday_diff_10d`。
- 均线压缩/流动性：`ma_conv_5_20_60`、`amihud_20d`、`amihud_chg_5_20`。

**中性化**：除 `ln_float_mv` 外，按日截面 `~ ln(float_mv) + pit_safe 行业哑变量` 取残差；保留未中性化对照臂。

---

## 5. 标签、资格与评价

### 5.1 13:30 资格过滤（只用 `<=13:30` 数据）
- 剔除 ST/*ST、停牌（09:30–13:30 零成交）、上市不足 60 个交易日、`mask_dates`。
- 分板涨跌停：主板 10%、创业板/科创板 20%、北交所 30%；剔除 13:30 已触板及 `pct_chg_1330 >= 0.7*limit_pct`。
- 流动性双档：`amt_1330 >= 6,500 万` 与 `>= 1.3 亿` 分别报告。

### 5.2 双主标签
`r_H = VWAP_1335(T+H)/VWAP_1335(T) - 1`；`r_ex = r_H - mean(r_H)`。
- 标签 A `L_zscore_excess`：1%/99% 缩尾后截面 Z-Score（首选）。
- 标签 B `L_rank`：截面 Midrank 到 [0,1]（与 v5.1 可比）。
- `H ∈ {10,15}` 主攻，`H=5` 参照；Embargo = H 个交易日。

> **2026-12-03 标签 QA 修正（Phase 1 前）**：`r_H` 改为 qfq VWAP（`entry_vwap × adj_factor`，`close_1330` 源直接用已复权价），价格 `<0.01` 或 `|r_H|>10` 置 NaN；每日截面 excess 先做 1%/99% winsorize，再进 RankIC / decile / leg。首跑 1e36 级标签爆炸作废；修复后全量 Phase 1（5,138/5,225 只、255 日、1,297,268 行）Gate 1 PASS：`vol_20d` H15（IC −0.098，D1 负尾年化 54.5%）+ `ideal_rev_amp_20d` H15（IC −0.078，D1 负尾年化 5.52%），3/3 子折同向。Phase 2 的 `_cohort_daily_returns` / `_style_matched_returns` / NAV pivot 已改用 `entry_adj`；100 只 smoke 通过，**全量 OOS 已完成：Gate 2 FAIL**（5,215 只 / 474 日；`fold_wins` H5/H10/H15 = 3/3/4 L_zscore、2/2/3 L_rank，未达 ≥4/6；Top50/100 Sharpe/Calmar 全负，0.30% 仍负）。强制臂失败，D10/CI 无需再算 → 路径 C。

### 5.3 模型与基准
- `HistGradientBoostingRegressor(max_depth=3, max_iter=200, learning_rate=0.05, l2_regularization=1.0)`；OOS 禁网格调参。
- 基准：全池等权（Pool EW）+ 市值/行业匹配等权（Style-Matched EW）。
- 组合：`H-Tranche 13:35 Daily NAV`；Top-50/100；默认双边 0.20%，压力 0.30%。

---

## 6. 阶段门禁

| 阶段 | 产物 | 硬门禁 |
| :--- | :--- | :--- |
| Phase 0a | `GOT_V6_DATA_PROBE_REPORT.md` + `data/_replay/v6_data_probe_*.json` | 5m 或 30m 有效日 `>=400` 且覆盖率 `>=90%`，否则日线兜底 |
| Phase 0b | Parquet 底座、XDXR PIT 宽表、13:30 截断、13:35 净值 | 单测全过；篡改 13:35–15:00 变化为 0；重放 `max|Δ|=0`；10 股流通市值误差 `<0.5%` |
| Phase 1 | Discovery 单因子/相关性 | **Gate 1**：至少 2 个 `|ρ|<0.60` 的独立族在 H=10/15 满足 `|RankIC|>=0.025` 且 D10（或 D1）单侧年化毛超额 `>=1.5×` 换手成本（`>=2/3` 发现期子折同向） |
| Phase 2 | 封存 OOS WF | **Gate 2**：D10 前 2 桶、`D2<=D10`、95% CI 下界 `>0`、毛超额 `>=1.8×` 成本；扣 0.20% 后 Top-50/100 Sharpe/Calmar 在 `>=4/6` 折跑赢基准，MDD 不劣于基准 `>1.5pp`；0.30% 仍正超额 |

---

> **2026-12-03 Phase 2 判定：Gate 2 FAIL → 路径 C（stop）**。强制条件 ②（Top-50/100 Sharpe/Calmar ≥4/6 折跑赢双基准）已失败：H5/H10/H15 的 `fold_wins` 仅 3/3/4（L_zscore）与 2/2/3（L_rank），且 Top50/100 的 Sharpe/Calmar 在 0.20% 与 0.30% 成本下均为负；D10/CI 无需再算。路径 B 的“D1 负尾 -18% 且跨折稳定”只在 Discovery 看到 `vol_20d` −54.5%，OOS D1 负尾未量化，故不宣称 B；按路径 C 停止量价个股选股。

## 7. 结束后三叉路

- **A 过关**：13:30 离线影子试跑 `>=15` 个交易日；13:25 真实净额攒满 60 日后另立预注册，评估替代/叠加 `dde_proxy`。
- **B 多头不达标但 D1 负尾加深**：冻结多头 Top-K，转向“低换手分散底仓 + 13:30 过热排雷 + 结构化负面公告拦截”。
- **C 全败**：封存量价维度，研发 100% 转向非量价正交源（业绩预告/盈利修正、两融、龙虎榜、交易所负面公告）。

---

## 8. 交付物

1. 本预注册文档。
2. `GOT_V6_DATA_PROBE_REPORT.md`。
3. `scripts/build_v6_intraday_1330_store.py` + `tests/test_v6_intraday_1330.py`。
4. `scripts/audit_v6_intraday_1330.py`。
5. `data/_replay/v6_intraday_1330_*.json`（不入 git）。
6. `scripts/collect_daily_stock_flow.py` 双时点定时配置与 `_tail.csv`。
