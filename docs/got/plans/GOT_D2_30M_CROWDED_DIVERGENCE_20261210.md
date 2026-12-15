# GOT D2 闭环（方案 A：117 根 30m 增量管道）与 `crowded_divergence` 后移实施计划

- **状态**：已实施（2026-12-10），**2026-12-15 由方案 B 覆写生产缺省**：13:30 供数 `vol_surge_ret_15d` 默认改用日线 + 13:30 快照代理（`compute_daily_vol_surge_proxy`，`basis=daily_proxy_1330`），不依赖全市场 30m 库；本文 30m 增量管道保留为显式 `--vol-surge-mode 30m` / 离线 parity 口径。板块位置 MA60 同步改由日线面板现算（`compute_board_position_ma60`）；当前状态见 `../verification.md`
- **基准日期**：2026-12-10
- **适用范围**：
  - 30m 增量采集与存储：`scripts/update_intraday_30m_store.py`（新建）、`scripts/build_v6_xdxr_cache.py`
  - Node 2 因子与供数：`src/got/node2/intraday_30m_factors.py`（新建或复用共享模块）、`scripts/collect_intraday_1330_snapshot.py`、`src/got/node2/defensive_supply.py`
  - Node 6 软信号接线：`src/got/node6/v5_defensive.py`
  - 本地日常串联：`scripts/run_local_daily_got.py`
  - 单测与文档：`tests/test_intraday_30m_vol_surge.py`（新建）、`docs/got/verification.md`、`docs/CHANGELOG.md`
- **目标**：
  1. 立即回补 `2026-11-10 ~ 2026-12-10` 的 30 分钟 K 线空洞，按 v7.5 冻结口径打通 `vol_surge_ret_15d` 与 `pct_neg_surge`，复算 `2026-12-10` 供数完成 **D2 结项**（同时恢复 Node 7 依赖的个股三维排雷 `veto_score` 全权重）；
  2. 将 `crowded_divergence` 计算后移至 Node 6（`v5_defensive.py`），彻底解除 `supply(13:34) -> Node 3(13:40)` 的永久时序倒挂。

---

## 一、核心数据流与口径契约（100% 对齐 v7.5 冻结定义）

### 1.1 117 根 30m 窗口与零泄漏截断
- 单日完整 30m 为 8 根（`10:00 / 10:30 / 11:00 / 11:30 / 13:30 / 14:00 / 14:30 / 15:00`）；T 日截至 `13:30` 为前 5 根。
- 计算 `vol_surge_ret_15d` 严格读取「前 14 个完整交易日（112 根）+ T 日 $\le$ `13:30:00`（5 根）」，物理丢弃 T 日 `13:35–15:00` 全部数据。
- **复用唯一公式，严禁另写一套**：直接复用 `src/got/v7/features.py`（或抽离共享纯函数）的计算实现；所有未复权 30m 收盘价必须先乘以当日 PIT XDXR `adj_factor` 对齐跨日收益，消除除权跳空污染。

### 1.2 双存储隔离（防止半日脏行污染月分区主库）
- **月分区主库（只存收盘完整日）**：`data/_intraday_30m/YYYY-MM.parquet`（沿用 `src/got/v6/store.py` Schema，原库停在 `2026-11-09`）。立即回补 `11-10 ~ 12-10` 完整日；此后每个交易日盘后（`15:10+`）追加当日完整 8 根，按 `(code, datetime)` 去重覆盖。
- **午盘临时库（只存 13:30 截断行）**：`data/_intraday_30m/intraday_1330/YYYY-MM-DD.parquet`。每日 `13:31` 拉取当日最近 1 页 30m（`count=16`）、截断 $\le$ `13:30:00` 落盘此处，供数时与月分区主库的前 14 日内存拼接，绝不往月分区主库写半日残缺数据。

### 1.3 耗时熔断与诚实降级
- `13:30` 增量拉取设硬超时预算（全局上限 `90s`、单股重试上限 `2` 次）。
- **单股缺失不填 0**：北交所 `920`、次新或有效 bar 低于最小门槛（如 $< 40$ 根）的标的，输出 `vol_surge_ret_15d = None`、`pct_neg_surge = None`。
- **全市场异常降级**：若 `13:30` 增量拉取整体超时或 T 日 5 根覆盖率 $< 85\%$，显式回退至“仅用前 14 个完整日 112 根”并打标 `vol_surge_basis = "observed_30m_t1"`（正常为 `"observed_30m_1330"`，彻底失败为 `"missing"`），绝不静默伪造 `0%(安全)`。

### 1.4 解除 `crowded_divergence` 时序倒挂
- `build_defensive_supply.py`（`13:34`）不再强求反读当日尚未生成的 `capital.json`，当日缺 `zscore_20d` 时 `crowded_divergence` 保持 `None`。
- 将 `crowded_divergence = (turnover_share_pct60 >= 0.90) and (zscore_20d < 0)` 后移至 `src/got/node6/v5_defensive.py`（消费 Node 2 供数 + Node 3 `layer3_netflow.zscore_20d`）；在 `clean_days < 5`（`zscore_20d` 为 `None`）期间保持 `None`，满 5 个干净日后自动激活。

---

## 二、分步实施计划（立即执行）

### Step 1 · 更新 XDXR 缓存 + 回补 `11-10 ~ 12-10` 30m 主库 + 测速
1. **刷新 PIT XDXR 缓存**：运行 `scripts/build_v6_xdxr_cache.py`（全量或增量），覆盖 `11-10 ~ 12-10` 期间发生除权/股本变动的标的，确保 `adj_factor` 与 `float_shares` 对齐到 `2026-12-10`。
2. **新建增量更新脚本 `scripts/update_intraday_30m_store.py`**（复用 `src/got/v6/store.py` 写入规范与 `mootdx` 连接池）：
   - `--mode backfill --start 2026-11-10 --end 2026-12-10`：全市场 ~5,200–5,600 只 A 股拉取 `count=240`（23 个交易日 $\times$ 8 = 184 根，每只股票仅 1 次请求、无需深分页），按月份合并入 `data/_intraday_30m/2026-11.parquet` 与 `2026-12.parquet`，按 `(code, datetime)` 去重排序。
   - `--mode intraday-1330 --date YYYY-MM-DD`：全市场拉取 `count=16`，过滤 `date == YYYY-MM-DD and time <= 13:30:00`，写出 `data/_intraday_30m/intraday_1330/YYYY-MM-DD.parquet`。
   - `--mode eod --date YYYY-MM-DD`：每日盘后拉取 `count=16`，过滤当日全部 8 根并合并入当月主库。
3. **立刻执行 `13:30` 并发耗时压测**：回补完成后干跑一次 `--mode intraday-1330 --date 2026-12-10`，记录全市场单页 `count=16` 真实耗时与覆盖率。
   - **门禁判定**：耗时 $\le 90\text{s}$ 且覆盖率 $\ge 90\%$ 则直接按方案 A 接入次日 `13:30`；若耗时显著超标（如 $> 150\text{s}$），`run_local_daily_got.py` 默认走 `observed_30m_t1`（保留 `--with-30m-1330` 显式开关）。

### Step 2 · 代码接线：打通 `vol_surge_ret_15d` $\rightarrow$ `pct_neg_surge` $\rightarrow$ `distribution_risk`
| 文件 | 改动内容 |
| :--- | :--- |
| `src/got/node2/intraday_30m_factors.py` | 抽离共享纯函数 `compute_vol_surge_ret_15d(as_of, codes, *, cutoff="13:30:00", allow_t1_fallback=True)`：读取 `data/_intraday_30m/` 前 14 完整日 + 可选当日 `intraday_1330` 截断表，应用 PIT XDXR `adj_factor`，调用与 v7 一致的 `vol_surge_ret_15d` 算法，返回 `(dict[code, float \| None], meta)` |
| `scripts/collect_intraday_1330_snapshot.py` | ① `BOOTSTRAP_COLUMNS` 补入 `vol_surge_ret_15d`（保留 74 日历史行原有值）；<br>② 为当日 fresh 快照行写入现算的 `vol_surge_ret_15d`（并在 sidecar meta 记录 `vol_surge_basis` 与覆盖率） |
| `src/got/node2/defensive_supply.py` | ① `prepare_panel` / `build_stock_hygiene` 消费 `vol_surge_ret_15d` 派生 `neg_vol_surge_ret_15d` 与截面 Midrank `pct_neg_surge`，保证三维 `veto_score`（0.50 / 0.25 / 0.25）全权重激活且缺失株保持 `None`；<br>② `build_sector_supply_table` 维持显式 `NA` 语义：分母 `float_mv` 与分子有效覆盖达标时输出真实 `distribution_risk` 与 `basis="observed"`，否则输出 `None` 与 `basis="missing"` |
| `src/got/node6/v5_defensive.py` | 内存现算 `crowded_divergence`（Node 2 `turnover_share_pct60 >= 0.90` 且 Node 3 `zscore_20d < 0`），接入 `_sector_soft` 与技术卡展示；`zscore_20d` 为 `None` 时输出 `None` |
| `scripts/run_local_daily_got.py` | 在 `collect_intraday_1330_snapshot.py` 之前串联 `update_intraday_30m_store.py --mode intraday-1330 --date {today}`（支持 `--skip-30m-fetch` 回退开关），并将触发时机对准 `13:31` 确保 `13:30` 根 bar 已闭合 |

### Step 3 · 立即验收 D2 结项（复算 `2026-12-10`）
1. **历史口径零漂移对账（硬前提）**：拿 `compute_vol_surge_ret_15d("2026-11-09")` 与 `data/_replay/v7_panel.parquet` 及 `data/defensive_supply/2026-11-09.json` 逐股比对，要求 $\max|\Delta| < 10^{-6}$，确认与 v7.5 验证口径无漂移。
2. **重跑 `2026-12-10` 供数**：利用补好的 30m 主库按 `2026-12-10 13:30:00` 截断重算 `data/defensive_supply/2026-12-10.json`，核验以下 4 项读数：
   - `vol_surge_ret_15d` / `pct_neg_surge` 非空数从 `0 / 5,934` 恢复至 $\ge 5,000 / 5,934$（北交所 `920` 与次新仍保持 `None`）；
   - `veto_red`（`veto_score >= 0.80`）比例回到合理区间（对照 `11-09` 为 223 / 5,216 $\approx 4.3\%$）；
   - `distribution_risk` 非空板块从 `0 / 339` 恢复至约 `200+ / 339`（对照 `11-03` 为 229、`11-09` 为 239），`basis="observed"` 生效；
   - 抽查技术卡，真实派发板块显示 `派发占比:XX%(安全/警戒)`，缺失板块仍如实显示 `NA(缺失)`。
3. **单测、文档与安全提交**：
   - 新增 `tests/test_intraday_30m_vol_surge.py`：① 篡改 T 日 `14:00 / 14:30 / 15:00` bar 断言 $\max|\Delta| = 0$；② `2026-11-09` 与参考值对账；③ 缺失股保持 `None` 不伪造 `0`；④ `v5_defensive` 中 `crowded_divergence` 在 `zscore_20d=None` 时不触发、在 `pct60 >= 0.90` 且 `zscore < 0` 时准确触发。
   - 更新 `docs/got/verification.md`（正式勾选 **D2 结项** 并登记 `12-10` 覆盖率与 `13:30` `mootdx` 压测耗时）及 `docs/CHANGELOG.md`。
   - **ECS 零误传红线**：本地 `git commit` 前必须在当前 Shell 显式导出 `DSA_DISABLE_ECS_SYNC=1`，提交后核对 `.git/dsa_sync_state.json` 仍停在 `348d51e8`。

### Step 4 · 次日（`2026-12-11`）实盘窗口与盘后闭环
- **`13:15`**：PIT 成分快照（本地或从 ECS 同步）。
- **`13:31`**：运行 `scripts/run_local_daily_got.py`（`margin_cache -> 30m 13:30 增量 -> efinance 13:30 快照 -> defensive_supply -> Phase 1`），现场验收 D2 `observed` 路径、第 3 行 `board_capital_state`（D7 脱离 `single_point`）、10 个发酵簇唤醒板真实标题、Pull 32/32 与商品 8% 软负面，并跑 `audit_node3_game_engine.py --days 5` 核验 `clean_days`（`1 -> 2`）。
- **`15:10+`**：执行 `update_intraday_30m_store.py --mode eod --date 2026-12-11`，将当日完整 8 根写入 `2026-12.parquet`，形成每日闭环。