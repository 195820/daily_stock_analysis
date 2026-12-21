# GOT 待验证 / 影子期清单

> 更新：2026-12-21。旧版已退役影子线与历史读数已清理；当前保留生效中的验证事项与 2026-12-10 基线、2026-12-17 复盘修复验证、2026-12-21 四包实施验证。

## 当前生效影子（登记真源：`src/got/shadow_registry.py`）

| 键 | 类型 | 状态 | 判据 / 到期 |
|---|---|---|---|
| `GOT_HOLDINGS_LLM_REVIEW_SHADOW` | gate / forward_only | **shadow**（缺省 `1`） | Node 7 对 `alert/reduce` 且未硬止损的持仓做局部 LLM 复核，只留痕不改决策；目标 ≥15 样本 / 15–20 新鲜日，对比触发后 5 日回撤规避与误杀率；expiry `2027-01-31` |
| `GOT_THEME_LEDGER` | trace / backtestable | trace（缺省 `off`，生产可设 shadow） | `theme_ledger.json` + `theme_watch_shadow` 主题观察提醒；不参与评分/候选/仓位 |
| `GOT_ATTENTION_SHADOW` | trace / forward_only | trace | 新热榜元数据多平台同题抽检；纯观测 |
| `GOT_ANTIBIAS_SHADOW` | trace / backtestable | trace | 反偏见层 `counter_thesis` 留痕；纯观测 |
| `GOT_AUDIT_ENABLED` | trace / n/a | trace | `--got-audit` 只读复盘，不是决策 gate |

已关闭/已退役（不再计转正天数）：`AGENT_STOCK_REVIEW_SHADOW`、`INTRADAY_GATE_SHADOW`、`GOT_REGIME_JUMP_SHADOW`、`GOT_FAMILY_EMBED_FALLBACK`、`GOT_NEWS_SHORTLIST_QUOTA`、`SECTOR_ALIGN_SHADOW`。机器检查：

```bash
python scripts/check_shadow_registry.py --fail-on-expired
```

## 2026-12-10 真实 13:30 快照基线

来源：`data/got_daily/20261210/` 与 Phase 1 smoke 修复后首次真实 13:30 快照（非收益/胜率证据）。

| 项 | 读数 |
|---|---|
| 孔径/分类 | 62；0 actionable / 42 caution / 20 watch / 287 exclude |
| 相位 | probing 25 / climax 22 / fading 11 / silent 4 |
| Step 5 | 32（0 resonance / 12 logic / 20 watch）；30 pre-caution = 20 climax soft + 10 probing cap |
| 唤醒/技术卡 | woken 880361 种植业、880468 港口；dormant 卡 2 张、假 dormant 0 |
| Pull | 10 板 / 18 行 / deduped 3；Step 5 覆盖 4/32 |
| 证据闭包 | 81 allowed = 42 ledger + 32 cap + 7 news；32 verdict 全 kept；证据丢弃/跨板/仅资金/空索引/闭包缺失全 0 |

### 30m 管道（D2，2026-12-10）

- 11-10 至 12-10 回补 5,225 只（5,224 ok / 1 empty）、959,992 bars、119,999 factor rows；主库 11-09 旧 qfq 行保留未改写。
- 12-10 `--mode intraday-1330` 干跑 241.35s，超过 150s 门禁；`run_local_daily_got` 默认 `observed_30m_t1`，仅 `--with-30m-1330` 显式拉 13:30 增量。
- 12-10 供数用主库完整 8 根按 13:30 截断，basis=`observed_30m_1330`、resolved 5,222；11-09 parity 5,207 只，`max|Δ|=0.0`。
- `pct_neg_surge` / `neg_vol_surge_ret_15d` 非空 5,222/5,934；`distribution_risk` 非空 276/339（observed 276、partial 63，63 个 partial 保持 NA 不伪造 0%）；`veto_red` 221/5,934（3.72%）。

### D2 方案 B 切换（2026-12-15）

- 生产缺省 `vol_surge_ret_15d` 改由 `defensive_supply.compute_daily_vol_surge_proxy` 基于日线 + 13:30 快照计算（最近 15 个交易日、成交额最高 20% 日收益均值；`basis=daily_proxy_1330`，历史不足 `missing`/`None` 不填 0）；collector `--vol-surge-mode` 缺省 `daily_proxy`，30m 库仅在显式 `--vol-surge-mode 30m` / 离线 parity 使用，不再作为 13:30 生产依赖。
- 供数自动计算板块 MA60 位置（`compute_board_position_ma60`：成分股 60 日收盘偏离中位数 + 截面 midrank，至少 20 个有效收盘）；`meta` 落 `status=ok`、`board_position_source=daily_ma60`（调用方传入为 `caller`）、`vol_surge_basis`、`vol_surge_resolved`。

## 2026-12-17 复盘修复验证（P0/P1/P2）

### P0-1 13:30 成交额同时点回放

`scripts/replay_ice_point_basis.py --as-of 2026-12-17`：

| 指标 | 原始归档 | 修正后 | 说明 |
|---|---|---|---|
| `amount_pct60` | 0.0508 | 0.1356 | basis=`intraday_1330_same_time`，60 个日期；来源优先级 快照 > 30m > `v7_panel` bootstrap（`morning_amount` 同为 13:30 同点，ECS 无 `_intraday_30m` 时补足历史）；本地 30m 库止于 2026-12-10，快照可用 12-10/12-16/12-17，缺失归档日 12-11/12-15；12-10 重叠 30m 1.2671T vs 快照 1.2948T（ratio=1.0219）属覆盖差异非市场放量；ECS 实际合并为 v7_panel（2026-07-20..11-09）+ 4 张快照（12-11/15/16/17）→ **60 个可用同日点、非连续 60 交易日**（11-10..12-10 缺档，元数据保留 dates/warnings） |
| `amount_pct60`（回退） | 0.0508 | 0.0508 | basis=`completed_days_lagged` |
| `above_ma20_ratio` | 0.2623 | 0.2582 | 按可用面板/快照日期 |
| `ice_point` | true | true | `flipped=false`，未翻转 |

事实校准：本地 `v7_panel.parquet` 的 `morning_amount` 为 13:30 同时点口径（`n_bars=5`，11-09 求和等于 30m ≤13:30 求和），不是全日成交额；ECS `v7_panel.parquet` 为 2026-07-20..11-09、390,305 行、仅含 `morning_amount`（**无 `n_bars`/`amount`**），11-09 合计 `1,123,247,658,172.0781` 与同时点 30m 一致，bootstrap reader 仅读取 `trade_date` + `morning_amount`。原 `0.0508` 来自陈旧/缺档的 60 日窗口组成，不将全日与 13:30 混算作为根因。

### P1-A 持仓主驱动板 PIT 回放

`scripts/replay_primary_board_attribution.py --symbols 002009`：4 个 PIT 日期（12-07/09/10/17）；板块缓存止于 2026-11-09，滞后 28–38 天 > 10 天策略上限 → 自动归因降级 `unknown_primary`/`method=stale_metrics`（coverage=0.0，`attribution_basis=stale_cache`），`preview_primary_board_code=880703 人形机器人` 仅诊断、不自动落库；`legacy_alias_hit_rate=0.0`（旧 sector `动力电池` 无法精确匹配 PIT 板块）；人工覆写须 ∈ 个股 PIT `board_codes`。ECS 实测 `board_ohlcv_cache.json` 最新日期同为 2026-11-09，明日线上自动归因不会应用陈旧双窗口结果。本地真实库未改，副本迁移已验（20 行/18 行回填、0 open；`node4_board_ledger.content_tag` 同步补齐）。回滚开关 `GOT_HOLDING_PRIMARY_BOARD_READ=0` 时返回 `unknown_primary` 且不触发 L2 硬告警。

### P0-2 / P1-B / P2 验证要点

- **P0-2**：否定短语剥离后精确原标题（开普检测 `期限届满未减持`）豁免；`cluster_3plus` 仅写入触发板块；`company + leader_spillover` 不再硬删而降级软 caution，`sector + sector_wide` 照常硬删，`holding_direct` 仅限本股，`003008` 不扩散且不穿透 `002009`。
- **P1-B**：宏观摘要归档行保留 DB 并落 `content_tag=macro_digest`，旧未打标标题读取端即时过滤，pull 摘要输出 `macro_digest_filtered`；`blocked_symbols` 仅由公告流窗口 `[as_of-1, as_of]` 净化后的负面公告事件计算（不含 30 天台账旧公告），经 adapter 注入 `Phase2Inputs`，`selector.py` 保持纯函数仅过滤该集合。
- **P2**：Node 3 alerts 与 `evidence.holdings_flow_index` 分键（保留 `holdings_capital_alerts`），无持仓诉求渲染 `无持仓诉求 / open thesis 缺失`，`flow_alerts` 单独成行，情报超 8 条显示 `展示 8/N`；Node 7 在 `buy_budget<=0` 时输出只读 `frozen_buy_watchlist`（不入 `allocation` / `trade_plans` / 可执行通知）。归档事实：`880505 稀缺资源` 为 `sector.json.features.lane_hint=ambush`、`confirmed_sectors` `classification=caution/role=ambush`（非 actionable）；24/26 actionable 为 `lane_hint=exhausted`（其余 `880733 人脑工程`=None、`880688 新型工业化`=neutral）；`news.json.node4_v2_meta.feed_status.commodity=degraded` 已确认，原因未推断（待查）。
- **检查**：Node 2/3/4/6/7 + shadow + thesis 定向 pytest 合计 **481** 项通过；`py_compile` 通过；`scripts/check_shadow_registry.py --fail-on-expired` OK（entries=11 discovered=11）；文档死链自检通过。**未执行全量测试套件**；`tests/test_holdings_board_codes.py` 5 个 setup error 为预存在旧单测残债（monkeypatch 已删除的 `_load_ambush_symbols`）。
- **ECS 实盘前核对（2026-12-17/18）**：ECS `/opt/dsa/venv/bin/python` 3.14.4 + `pyarrow 26.0.1` 可用；`/opt/dsa/data/_intraday_30m` 不存在；`/opt/dsa/data/_replay/v7_panel.parquet` 存在（2026-07-20..11-09、390,305 行、仅含 `morning_amount`，无 `n_bars`/`amount`；11-09 合计 1,123,247,658,172.0781 与同时点 30m 一致，可作 bootstrap 补足；快照目录仅含 12-11/12-15/12-16/12-17，ECS 合并为 **60 个可用同日点、非连续 60 交易日**，11-10..12-10 缺档）；`board_ohlcv_cache.json` 最新日期同为 2026-11-09（过期策略生效，线上自动归因降级 `unknown_primary`，不应用陈旧双窗口结果）；`.env` 未设置 `GOT_HOLDING_PRIMARY_BOARD_READ` / `GOT_HOLDINGS_LLM_REVIEW_SHADOW`（均走缺省 1）；DB 已备份 `/opt/dsa/data/stock_analysis.db.bak_20261217_190013`（md5 一致）；提交前本地 shell 无 `DSA_DISABLE_ECS_SYNC=1`。ECS 首次启动将幂等迁移 `holding_thesis_snapshots` / `node4_board_ledger` 新列。

## 2026-12-21 四包实施验证

> 范围：施工包 1–4（提交 `8e43a272` / `2f6c44ae4a` / `b53a81bfd6` / `262309167f`）。以下仅记录实际执行的检查与读数；未执行真实 LLM 在线调用、全量 pytest 与 ECS 同步/定时器重启。

### 定向回归（本地仓内 pytest）

| 测试组 | 结果 |
|---|---|
| 施工包 4 目标 17 个测试文件 | **353 passed**（32.97s） |
| Node 4 全套 `tests/test_node4*.py` | **284 passed** |
| Node 6/7 全套 `tests/test_node6*.py tests/test_node7*.py` | **338 passed** |
| catalyst / orchestrator / aggregator / shadow / cache 组 | **96 passed** |
| archive / holdings / trade_plan / decision_plan 组 | **81 passed, 5 errors** |
| thesis / holding_name / intraday / backfill / news_weight 组 | **59 passed** |
| `tests/test_phase2_exit_code.py` | **3 passed**（需 `-s`） |

- 5 errors 均为既有文档已登记的 `tests/test_holdings_board_codes.py` 旧单测残债（monkeypatch 已删除的 `_load_ambush_symbols`），非本次引入。
- `tests/test_phase2_exit_code.py` 不带 `-s` 时因 `main.py` 顶层重包 `sys.stdout` 与 Windows pytest capture 冲突抛 `ValueError: I/O operation on closed file`，属既有环境问题。
- 全部改动 Python 文件 `py_compile` 通过；`scripts/check_shadow_registry.py --fail-on-expired` OK（entries=11 discovered=11）。
- 未执行真实 LLM 在线调用（遵守 `.env` API key 禁用于临时调用规则）；未执行全量 pytest suite；未在 ECS 执行同步与定时器重启。

### 2026-12-18 归档离线 Node 6 重放

参数：`enforce_verify=False`、`pull_ledger=False`、不注入 holdings。

| 项 | 读数 |
|---|---|
| `layer3_zscore_available / total / coverage` | **123 / 314 / 0.3917** |
| `flow_metrics_missing` | **False**（不再恒 True） |
| 唤醒去重 | `880904 机器人概念` 正常唤醒且 `woken:` 无重复（九部门人形机器人标准体系指南） |
| 唤醒到期 | `880491 半导体` 维持 `excluded=wake_episode_expired` |
| `watch_alerts` | **0**（本次重放未注入 holdings） |

## 待验证事项

1. **Node 2/3/4/6 v2.0 运行期验收**：使用 fresh 13:30 快照连续运行，确认 Node 3 资金博弈供数、Node 4 台账/证据闭包、Node 6 `v5_defensive` 硬删/软 caution/唤醒与 `watch_alerts` 稳定；不以 2026 OOS 调参。
2. **Node 7 持仓 LLM 复核影子**：按 `GOT_HOLDINGS_LLM_REVIEW_SHADOW` 判据积累 15–20 个新鲜交易日；缺省关闭键 `=0` 零 LLM 调用。
3. **30m 13:30 增量性能（可选口径）**：241s > 150s 门禁；D2 方案 B 切换后不再作为生产缺省依赖，仅在显式 `--vol-surge-mode 30m` / 离线 parity 场景评估。
4. **2026-12-21 四包 ECS 上线步骤与回滚**：上线前备份 `data/stock_analysis.db`（首次启动将幂等迁移 `trade_plans.base_quantity` 与 `holding_thesis_snapshots` 新建档列）；ECS 首次无缓存先运行 `scripts/build_board_ohlcv_cache.py` 全量首建（已有缓存则跑 `scripts/update_board_ohlcv_cache.py` 增量），确认 `data/_replay/board_ohlcv_cache.json` 最新日期未落后于 10 自然日过期阈值，再启用 `dsa-board-ohlcv.timer`（Mon..Fri 13:05，错开 13:15 PIT 与 13:30 GOT）；回滚设 `GOT_HOLDINGS_ONBOARDING_AGENT=0` 关闭建档 Agent 的 LLM 调用、`GOT_NODE4_V2_ENABLED=0` 回退 Node 4 旧链路；上线后观察 Node 4 trace/metrics 的 `unmapped_rate` 与 `feed_detail`（`root_coverage` / `history_gap_days`）。本次未在 ECS 执行同步、定时器重启与真实 LLM 在线调用。

## 口径提醒

- 本页只记录待验证事项与实测读数，不做达标判定；达标/退役由项目负责人裁决。
- 旧版影子线（3b/4.1/GATE-1/4b/T1/T1-H/MEG/FTS/FXG/GATE-2 等）已随 Node 6/7 v2.0 退役并从渲染/登记清理，不再累计或披露。
