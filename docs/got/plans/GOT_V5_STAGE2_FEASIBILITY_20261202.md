# GOT v5 Stage 2：个股 DDE 数据源可行性报告（2026-12-02）

> 预注册：`docs/got/plans/GOT_V5_ENGINE_PREREGISTRATION_20261202.md` §4
> 上游设计：`got_v5.md` §4/§6
> 产物：`data/_replay/v5_stage2_dde_feasibility.json`
> 脚本：`scripts/audit_v5_stage2_dde_feasibility.py`
> 纪律：零 LLM；每个活体探测仅调用 1 次、无重试；全局预算 90s；只写 `data/_replay/`。

## 1. 协议（冻结口径）

1. **离线证据**：`stock_dde` 全库行数与日期范围；盘点 `src/services/ths_screener.py`、
   `src/services/stock_screener.py`、`data_provider/efinance_fetcher.py`、
   `data_provider/akshare_fetcher.py`、`src/storage.py` 是否存在全市场批量入口。
2. **活体探测**：批量接口优先（当日全市场个股资金流），其次单只个股接口，最后问财单次
   查询；逐项 `try/except`，worker 线程 + 队列超时，记录耗时/行数/列数/错误。
3. **判定（冻结）**：批量接口单日 ≤300s 且覆盖 ≥3000 只 → **FEASIBLE**；
   否则单只接口外推 5000 只 ≤3600s 且无封禁 → **CONDITIONAL**；
   否则 **INFEASIBLE**（全无活体成功时判语 `no reachable source`），降级为
   「板块级资金 + 个股量价代理」。
4. **不实跑 300 只**：按 §4 以 O(300×latency) 外推替代，偏离见 §6。

环境：Windows 10，Python 3.10.20（`D:/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe`），
akshare 1.18.54。宿主无可用 HTTP 代理（`USE_PROXY=false`，直连），东财 push2 直连被对端断开。

## 2. 离线证据

`stock_dde` 以只读 URI（`mode=ro`）查询：

| 项 | 结果 |
| --- | --- |
| 全库行数 | **3** |
| 日期范围 | **2026-06-13 ~ 2026-06-13**（单日） |
| 写入方 | 无：`StockDdeRecord` 仅 ORM 定义（`src/storage.py:986`），全仓无写入调用 |

源码盘点（逐条 file:line，均为本仓真实行号）：

| 文件 | 证据 | 形态 | 批量能力 |
| --- | --- | --- | --- |
| `src/services/ths_screener.py` | `:73`（问财 URL）、`:285`（`get_dde_screener`） | 问财 Playwright 单次自然语言查询 | 否（无全市场分页翻页；单查询返回首屏） |
| `src/services/stock_screener.py` | `:1657`（`_fetch_stock_flow_3d`） | 逐只 fanout（ThreadPoolExecutor，O(N) 请求） | 否 |
| `src/services/stock_screener.py` | `:1259`（`dde_condition`） | 按板块问财查询成分股 DDE | 否（粒度=板块） |
| `data_provider/akshare_fetcher.py` | `:2831`（`get_individual_fund_flow`） | 单只日线资金流 | 否 |
| `data_provider/akshare_fetcher.py` | `:2791`（`get_sector_fund_flow_concept`） | 板块级资金流快照 | 是（仅板块级） |
| `data_provider/efinance_fetcher.py` | 无 `fund_flow` 命中（`:0`） | 无任何资金流方法 | 否 |
| `src/storage.py` | `:986`（`__tablename__ = 'stock_dde'`） | 表定义、零写入方 | 否 |

结论：仓内现有个股资金流入口全部是「逐只」或「按板块问财」，**没有全市场个股 DDE 批量管道**；
`stock_dde` 是孤儿表（3 行、单日、无写入方），与 `got_v5.md` §7 的描述一致。

## 3. 活体探测结果（各 1 次，无重试）

| # | 接口 | 状态 | 耗时 | 行数 | 列数 | 错误（原文，截断） | 证据 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `akshare.stock_individual_fund_flow_rank(indicator="今日")`（东财排名） | failed | 2.11s | — | — | `ConnectionError: ('Connection aborted.', RemoteDisconnected('Remote end closed connection without response'))` | 错误即证据 |
| 2 | `akshare.stock_fund_flow_individual(symbol="即时")`（同花顺个股资金流，全市场） | **ok** | **12.59s** | **5218** | 10 | — | `akshare/stock_feature/stock_fund_flow.py:41` |
| 3 | `akshare.stock_individual_fund_flow(stock="000001", market="sz")`（东财单只） | failed | 0.23s | — | — | `ConnectionError: ('Connection aborted.', RemoteDisconnected('Remote end closed connection without response'))` | 错误即证据 |
| 4 | `THSScreenerService(Config()).query("dde大单净量")`（问财，Playwright） | **ok** | **15.04s** | **30** | — | — | `src/services/ths_screener.py:86` |

活体总耗时 29.98s（≤90s 预算）。未发生超时/挂起。

### 字段粒度（关键限定）

- 源 #2 为金额口径（10 列：流入/流出/净额/成交额等），**无大单拆解、无 DDE 大单净量(%)**；
  标记 `bulk_field_grade="net_amount_only"`。可作为个股资金流代理，但不是 DDE 大单净量。
- 源 #4 返回真实 `dde大单净量` 字段（30 只全部非零），但单次仅首屏 30 行，仓内实现无分页。
  以 5218 只目标、30 行/次、15.04s/次算术外推：≈174 次查询 × 15.04s ≈ **43.6min**
  （`dde_exact_estimate`，**未实测**，不含限流退避与分页失败风险）。
- 源 #1/#3（东财 push2 排名与单只）在本机直连不可达，未取得任何行；因此单只中位耗时与
  5000 只外推均为 `null`。

## 4. 门禁判定

**verdict = FEASIBLE**（依据预注册 §4 冻结规则）

- 批量接口 #2：单次 12.59s ≤ 300s，覆盖 5218 只 ≥ 3000 只 → 满足 FEASIBLE 门禁；
  `bulk_available=true`。
- 单只接口路径（#1/#3）不可达，故不进入 CONDITIONAL 分支；`per_stock_latency_s=null`，
  `extrapolated_5000_s=null`。
- `fallback=null`（FEASIBLE 不触发降级）。

**口径说明**：冻结门禁只校验「可达性 + 覆盖 + 耗时」，未把字段必须为 `DDE 大单净量(%)`
写入门禁。本判定严格按冻结口径执行；若后续把门禁解释为「批量源必须含 DDE 大单净量字段」，
则本结果不足以判 FEASIBLE（批量源仅金额口径，精确 DDE 仅问财首屏 30 行），应按 §4 的降级
路径改用代理口径。该解释分歧不影响「全市场个股资金流批量采集可行」这一事实。

**限定与建议**（不改冻结门禁，供 Stage 2 铺开时裁决）：

1. 若下游选股只需要「个股资金流强度」代理，直接用 #2：单日全市场 ~13s，远低于 1h。
2. 若下游硬性要求 `DDE 大单净量(%)` 口径，#2 不足；两条可选路径：
   (a) 净额/成交额代理（与「板块级资金 + 个股量价代理」同源思路，个股层）；
   (b) 问财分页采集（外推 ≈43.6min/日，未实测，存在限流与首屏 30 行/页的实现缺口）。
3. `stock_dde` 表当前无写入方，铺开采集需新增写入路径；本轮不改 `src/` 生产代码。

## 5. 证据路径

| 产物 | 路径 |
| --- | --- |
| 探针 JSON（meta/parameters/stock_dde/sources/verdict/fallback/caveats） | `data/_replay/v5_stage2_dde_feasibility.json` |
| 探针脚本（支持 `--json`、`--reuse-json` 零网络重装配） | `scripts/audit_v5_stage2_dde_feasibility.py` |
| 预注册 | `docs/got/plans/GOT_V5_ENGINE_PREREGISTRATION_20261202.md` §4 |
| 上游设计 | `got_v5.md` §4/§6 |

## 6. 偏离登记

1. **单只接口 3 次 → 1 次**：预注册 §4 第 3 项允许单只接口测 3 次取中位耗时；本轮每个
   接口仅调用 1 次（不重试），外推用单次耗时。
2. **试采 300 只 → 1 只**：预注册 §6 提及「先试采 N 只（如 300 只）」；§4 明确
   O(300×latency) 可由外推判定，故实跑 1 只个股接口，不实跑 300 只。
3. **额外批量端点**：预注册示例为「akshare/efinance 的当日全市场个股资金流排名」；本轮
   额外探测同花顺个股资金流批量端点（#2）作为批量可行性候选，东财排名（#1）同时保留探测。
4. **JSON 装配**：活体结果落盘后以 `--reuse-json` 零网络重装配（补齐 `caveats` /
   `dde_exact_estimate` / `verdict_basis`），探测样本未重跑；`meta.generated_at` 为原始
   测量时间，`meta.assembled_at` 为重装配时间。

## 7. 复现命令

```bash
cd E:/daily_stock_analysis
PY=D:/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe

# 离线证据（只读）
$PY -c "import sqlite3; c=sqlite3.connect('file:data/stock_analysis.db?mode=ro', uri=True); \
print(c.execute('select count(*), min(date), max(date) from stock_dde').fetchone())"

# 活体探测（一次性，无重试；硬预算 90s）
$PY scripts/audit_v5_stage2_dde_feasibility.py

# 零网络重装配（复用已测样本）
$PY scripts/audit_v5_stage2_dde_feasibility.py \
  --reuse-json data/_replay/v5_stage2_dde_feasibility.json
```
