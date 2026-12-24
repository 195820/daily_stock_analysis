# GOT 待验证 / 影子期清单

> 更新：2026-12-24。旧版已退役影子线与历史读数已清理；当前保留生效中的验证事项与 2026-12-10 基线、2026-12-17 复盘修复验证、2026-12-21 四包实施验证、2026-12-23 Node 4 v3.0 实施验证、2026-12-24 Node 4 v3 影子期双跑。

## 当前生效影子（登记真源：`src/got/shadow_registry.py`）

| 键 | 类型 | 状态 | 判据 / 到期 |
|---|---|---|---|
| `GOT_HOLDINGS_LLM_REVIEW_SHADOW` | gate / forward_only | **shadow**（缺省 `1`） | Node 7 对 `alert/reduce` 且未硬止损的持仓做局部 LLM 复核，只留痕不改决策；目标 ≥15 样本 / 15–20 新鲜日，对比触发后 5 日回撤规避与误杀率；expiry `2027-01-31` |
| `GOT_THEME_LEDGER` | trace / backtestable | trace（缺省 `off`，生产可设 shadow） | `theme_ledger.json` + `theme_watch_shadow` 主题观察提醒；不参与评分/候选/仓位 |
| `GOT_ATTENTION_SHADOW` | trace / forward_only | trace | 新热榜元数据多平台同题抽检；纯观测 |
| `GOT_ANTIBIAS_SHADOW` | trace / backtestable | trace | 反偏见层 `counter_thesis` 留痕；纯观测 |
| `GOT_AUDIT_ENABLED` | trace / n/a | trace | `--got-audit` 只读复盘，不是决策 gate |
| `GOT_NODE4_V3_DUAL_SHADOW` | trace / replayable | trace（缺省 `false`；2026-12-24 本地与 ECS `.env` 均已设 `true`） | 主 v2 不变，隔离 SQLite 副本跑 v3 落 `node4_v3_dual_shadow.json` + `node4_v3_trace.json`（逐板/行级/woken diff，`decision_impact=none`）；15 交易日双跑审核 + Top5 单盲 A/B/C；回滚设 `false` |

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

## 2026-12-23 Node 4 v3.0 实施验证

- **离线回放**：`scripts/replay_node4_v3.py` 导入 ECS 12-22 实盘 `raw_pool.jsonl`（2242 行，title/source/published_at 非空率 100%）与 `ledger_30d.jsonl`（12831 行），恢复原 `created_at/fetched_date` 并显式传 72h UTC 窗口（2026-12-19 05:34 → 2026-12-22 05:34）；`--with-fixture` 实测：`woken_boards_diff.zero_loss=true`（880710/880361/880312 三行动级休眠唤醒板全保留）、`pension_in_outputs=[]` 且 `pension_in_pull=[]`（当前事件 + 历史台账双口径排除）、GPT-Ada Fixture 原型 Top8 命中 880703+880675、`board_events` 双板、priority≈0.70、`event_primary_board=880703`；`macro_events_diff` v2/v3 均 1 条（kept 1 / removed 0 / added 0）、`major_events` 包含全部 11 条原负面告警（v2 128 / v3 121，kept 112 / removed 16 / added 9，差异为 v3 阈值/去重口径，告警零丢失）；单次迭代 45.3s（冷缓存 1000 条 2.9s）、tracemalloc 峰值 99.4MB（门槛 90s/1200M）；`latency_p95_worst_case` 与 `memory_peak` 为固定输出 8 指标之二。
- **真实 API 审计（P0-3 早期基线，修复前）**：在用户显式授权（`GOT_AUDIT_ALLOW_LLM=1`）下，用临时 SQLite/embed cache/trace 复跑 12-22 replay 数据（真实网络调用，不写生产库/归档；非 LLM 辅助源与 URL 抓取临时跳过）。实测步骤均已执行：`text-embedding-v3` 嵌入 300 条、`embedded_items=302`、`cache_hits=0`、`cancelled=0`、`deadline_exceeded=0`、`embed_ms=4508.65`（当时环境变量 `qwen3.7-text-embedding` 返回 HTTP 400 `AllocationQuota.FreeTierOnly`，本轮改用 `text-embedding-v3`；配额恢复后的 qwen 复跑见下节）；真实精读 6/6 批、`waves=2`、`batch_timeouts=0`、`parse_failures=0`、`output_events=46`（runtime 7/7 ok、28,783 tokens，模型 `deepseek/deepseek-v4-flash`）；全链路 `status=normal`、63.48s、`board_events_boards=6`、`macro_only=43`、`ledger_total_items=11656`。因全链路只有 1 条 eligible direct，Listwise 按契约 `candidates_le_top_k` 跳过；另以 6 条 direct 候选单跑 `rerank_fast_catalysts` 验证真实 LLM：`llm_used=true`、返回 Top5、297 tokens、0 失败。审计证据：`data/got_node4/replay/20261222/live_audit_20261222.json`。
- **定向回归**：前轮全量定向 **642 passed**（2m46s）；复核后补齐 `_load_ledger_rows_30d` 脱钩与 DashScope batch≤10 回归后，指定套件（`tests/test_node4_mode.py` + `tests/test_node4_v3_*.py` + `tests/test_node7_holdings_review.py`）**205 passed**（1m32s），另 `tests/test_news_retrieval.py` **13 passed**。本轮修复包含：negative Top3 成分股守卫、defensive_supply 全正市值分母、30d 台账 session-safe 映射、DashScope embedding batch=10 上限。未在 ECS 执行代码同步/数据库迁移/定时器重启。
- **数据/开关**：`GOT_NODE4_V3_ENABLED` 缺省 `false`（生产继续 v2）；`node4_mode()` 四格矩阵与 `V2=0,V3=1` WARNING 回退已单测；`shadow_registry.py` 登记 gate `status=off`，`scripts/check_shadow_registry.py --fail-on-expired` 通过（entries=12 discovered=12）；`board_prototypes_314.json` 314/314 覆盖且 GPT-Ada 正例 Top8 命中、泛宏观/娱乐负例拒绝。
- **约束**：v3 的 `board_events.confidence` 保持原始值，Node 6 仍按 `confidence >= 0.70` 唤醒；`PriorityScore` 仅排序/独立字段，未接入 Node 6 唤醒；线上切换前仍需完成 ECS 回放 diff 审计与 15 个交易日单盲观察（见 backlog）。

### 召回异常定位与最终真实 API 复跑（2026-12-23）

- **修复前定位证据**：`data/got_node4/replay/20261222/live_diagnostic_20261222.json` 显示原型 `prototype_cards=314` 但 `prototype_vectors_by_code=0`（仅 1 次簇文本 embedding 调用，`_embed_prototype_vectors` 未触发/3s 截断且任一缺失向量触发全量词法回退），48 精读池 `P2=48/P3=0/P4=0`（全宏观），46 事件中 `macro_only=42`、`direct=3`、`board_events_boards=6`，三唤醒板均为 false；同时冷缓存只嵌最新 300 条使旧催化簇无向量。
- **代码修复**：原型/簇文本 embedding 并行启动且原型用完整 15s deadline；部分原型向量混合召回（embedding 优先 + 缺失卡 lexical 补齐；不同量纲不混排）；精读池对无成员向量簇补嵌（本次 31 簇，597ms 级、≤5s）；选池前轻量 314 原型词法预筛 + P2 16/P3 12/P4 余量配额 + 主题族 cap 4（P1 优先，负面桶不因政策关键词误保送）；原型卡补充原油/布伦特/霍尔木兹/战略石油储备与厄尔尼诺/拉尼娜/大米/小麦/玉米/大豆/育种/农机/粮食生产/油料等主题语义词；精读 Prompt 明确农业播种/种业/生物育种/农机政策与原油供给冲击直连板块，不因海外产地/价格播报降为间接。
- **真实 API 审计（text-embedding-v3 路径）**（用户显式授权、`GOT_AUDIT_ALLOW_LLM=1`；临时 SQLite/embed cache/trace，非 LLM 辅助源跳过、URL 正文补读开启 30/30 成功）：`text-embedding-v3` 簇文本 300 条 + 原型 314/314 向量 + 精读池补嵌 31/31、0 取消/0 deadline；精读 6/6 批/2 波、48 事件、0 超时/解析失败；`direct=18 / indirect_1hop=18 / macro_only=12`；真实 Listwise 18 候选 `llm_used=true`、Top5；`board_events_rows=38`、`board_events_boards=27`，**880312/880361/880710 三唤醒板全部命中**；端到端 81.0s（embed 5.05s、deepread 34.27s、rerank 0.68s；总 80.61s < 85s deadline），runtime 8/8 ok、50,178 tokens。审计证据：`data/got_node4/replay/20261222/live_audit_20261222.json`；最终诊断：`live_diagnostic_v4_20261222.json`（本地审计资产，`.gitignore` `/data/`）。当时 `qwen3.7-text-embedding` 返回 HTTP 400 `AllocationQuota.FreeTierOnly`，本路径仅进程内使用 `text-embedding-v3`；配额恢复后的生产默认模型复跑见下节。
- **生产默认 qwen3.7-text-embedding 配额恢复复跑（2026-12-23，用户显式授权 `GOT_AUDIT_ALLOW_LLM=1`）**：未覆盖模型环境，使用临时 SQLite/embed cache/trace。
  - **冷缓存**：3 文本探针 8.95s/1024 维/归一化正常；全链路 83.4s（embed 5.50s、deepread 30.04s），3 次 embedding 调用：簇 300、原型 314/314、精读补嵌 31/31，0 取消/0 deadline；`direct=21 / indirect=15 / macro_only=12`、`board_events=28 板/50 行`、三唤醒板 880312/880361/880710 全命中；因 `elapsed>=75s` Listwise 按契约跳过（`llm_unavailable`），仅用于召回验收。证据 `live_diagnostic_qwen_20261222.json`。
  - **预热缓存**：预热 314 原型 + 最新 300 簇文本后，簇 embedding 命中 300/未嵌旧文本、原型命中 314/314、精读池补嵌 21 簇（0.91s）；端到端 **73.63s**（stage 73.37s < 75s Listwise 门、<85s deadline；embed 0.35s、deepread 29.36s、rerank 0.90s）；`direct=22 / indirect=14 / macro_only=12`、`board_events=32 板/51 行`、三唤醒板全命中；真实 Listwise 14 候选 `llm_used=true`、返回 Top5、runtime 8/8 ok、50,532 tokens。证据 `live_diagnostic_qwen_warm2_20261222.json`。
  - **审计期修复**：deepseek-v4-flash 对 `cls:` 前缀会返回无前缀后缀 ID，现 `rerank_fast_catalysts` 对唯一后缀确定性归一（歧义后缀保持拒绝）且 Prompt 要求保留完整 ID；`embed_texts_cached_v3` 的 `max_miss` 仅作用于最新窗口内未命中项，预热后不再向旧文本补嵌。回归：`test_rerank_resolves_unique_suffix_when_llm_drops_prefix`、`test_rerank_rejects_ambiguous_suffix_without_prefix`、`test_max_miss_warm_newest_window_does_not_embed_older_items`。
- **最终定向回归**：`tests/test_node4_mode.py` + `tests/test_node4_v3_*.py` + `tests/test_node4_v2_*.py` + `tests/test_node7_holdings_review.py` + `tests/test_news_retrieval.py` 共 **465 passed**（1m59s）；`py_compile` / shadow registry / 文档链接检查通过。

## 2026-12-24 Node 4 v3 影子期双跑

- **实现**：新增 `GOT_NODE4_V3_DUAL_SHADOW`（缺省 `false`，`shadow_registry.py` 登记 `kind=trace/status=trace`，artifact `node4_v3_dual_shadow.json`）与 `scripts/run_node4_v3_dual_shadow.py`。`GOT_NODE4_V3_ENABLED` 仍保持 `false`；v2 主链路与 Node 6/7 决策不变。`dsa-intraday-1330.service` 在 `main.py --got` 成功后调用 runner（失败不阻断 unit）；runner 复制生产 SQLite 到临时目录、复用主跑 `node4_raw_news` 72h 窗口（空窗口/历史补跑可用 `--raw-pool-jsonl`），在隔离库运行 v3，写 `node4_v3_trace.json` + `node4_v3_dual_shadow.json`，`node4_v3_dual_shadow.json` 已登记 `archive.PRE_ARCHIVE_ARTIFACTS`。本地 `.env` 已设置 `GOT_NODE4_V3_DUAL_SHADOW=true`；2026-12-24 已提交 `dfa4a8b` 并同步 ECS（33 个运行时文件 + `board_prototypes_314.json` + systemd unit），ECS `.env` 已设 `GOT_NODE4_V3_DUAL_SHADOW=true`（`GOT_NODE4_V3_ENABLED` 未启用、`node4_mode()=v2`），自 13:30 定时链起生效。
- **12-22 样本端到端演练**（`--raw-pool-jsonl data/got_node4/replay/20261222/raw_pool.jsonl`，输出 `data/got_node4/dual_shadow/20261222/`）：v2 主链 59 板/108 行/51 major；v3 33 板/62 行（`status=normal`，`window_items=2259`，`clusters=1957`，精读 48 事件，`direct=20 / indirect=18 / macro_only=10`，`major_events=18`，`fast_catalysts=5`，`rerank.candidates=15 / llm_used=true`，runtime 8/8 ok）。**880312/880361/880710 三唤醒板 `v3_present` 全命中、`v3_missing=[]`、`zero_loss=true`**；`review.auto_status=ok`、`decision_impact=none`。stage `62.6s`（embed 1.44s / deepread 20.56s / rerank 0.52s），进程 wall ~73s。
- **每日审核文件**（`data/got_daily/YYYYMMDD/`）：
  - `node4_v3_dual_shadow.json`：主审核入口（`primary`、`shadow`、`board_diff`、`row_diff`、`major_events_diff`、`woken_boards`、`fast_catalysts`、`review.flags/auto_status`）。
  - `node4_v3_trace.json`：v3 深挖（`node4_v3_meta` 的 `embedding/deepread/rerank/feed_detail/cluster_rank`、`macro_only_cluster_ids`）。
  - `news.json` / `node4_v2_trace.json` / `unified.json`：v2 主链与 Node 6 唤醒基线。
- **审核命令**：
  ```bash
  python scripts/review_node4_v3_dual_shadow.py --days 15
  python scripts/eval_node4_v3_observational.py --end YYYY-MM-DD --output-dir data/got_node4/v3_observational --write-template
  ```
- **人工检查清单**：① `decision_impact == "none"` 且 `mode=="dual_shadow_v2_primary"`（确认未改主决策）；② `shadow.status=="normal"`、`window_items>0`、`deepread.batches_total>0`；③ `woken_boards.v3_missing==[]` 且 `zero_loss==true`；④ `board_diff.v3_only/v2_only`、`row_diff` 与 `major_events_diff` 逐项抽检，解释 v2_only 与 v3_only 的板块/标题；⑤ `review.flags` 为空（否则按 flag 查 trace：`woken_missing` / `v3_no_board_events` / `v3_status_*` / `v3_deepread_error` / `v3_macro_only_gt_50pct`）；⑥ `shadow.fast_catalysts` Top5 标题与 `v3_priority_score` 复检，15 交易日累计后用 `eval_node4_v3_observational.py` 做单盲评分。任何异常先保持 `GOT_NODE4_V3_ENABLED=false`；关闭双跑只设 `GOT_NODE4_V3_DUAL_SHADOW=false`。
- **定向回归**：`tests/test_node4_v3_dual_shadow.py`（7 项）+ `tests/test_shadow_registry.py` + `tests/test_archive_pre_archive_artifacts.py` 共 **20 passed**；`py_compile` 通过；`scripts/check_shadow_registry.py --fail-on-expired` OK（entries=13 discovered=13）。

- **2026-12-24 复核修复验证**：聚焦回归 94 passed、扩大 Node4 回归 585 passed；12-24 离线回放（3,892 raw/15,598 ledger，Jaccard 口径）确定性阶段 load 345ms / normalize 95ms / cluster 3.56s / merge 678ms / write ids 168ms / burst 140ms，`_replay_once` 6.67s；`_merge_partial_groups` 3,642 真实标题约 978ms。新增 `node4_v3_shadow.db` 跨日影子状态库（仅 registry/slow_burn）与空集 `zero_loss=null/status=not_applicable` 回归。
- **ECS 12-24 手动双跑验收（同步 `2816c38` + `406f4af` 后）**：`auto_status=ok`、`flags=[]`、`decision_impact=none`；`window_items=3928`、`clusters=3396`、v3 45 板/50 行、48 精读事件（28 direct / 11 indirect_1hop / 9 macro_only）、`major_events=17`、`fast_catalysts=5`、Listwise 15 候选 `llm_used=true`；deepread 6/6 批、2 波、0 超时/解析失败。`timings_ms`：global_tech 4.40s / embed 0.49s / cluster 2.55s / registry 2.30s / write 0.08s / burst 0.06s / rank 1.30s / recall 3.47s / backfill 1.21s / deepread 31.12s / rerank 0.88s / total 55.23s。`global_tech.by_source`：Google DeepMind 30 条 200 OK、NVIDIA 20 条 200 OK、OpenAI News 30 条 200 OK；Hugging Face 连接超时、TechCrunch AI/Robotics 403，已在 ECS 生产 `intelligence_sources` 停用这三源（影子 `by_source` 显示 not_fetched）。`woken_boards.zero_loss=null/status=not_applicable`（当日 v2 actionable woken 为空集）。影子状态库 `/opt/dsa/data/node4_v3_shadow.db`（dsa 1000:1000）保存 registry 3396 / slow_burn 12，生产库两表仍 0；本地已回拉更新后的 `node4_v3_dual_shadow.json` 与 `node4_v3_trace.json`。

## 待验证事项

1. **Node 2/3/4/6 v2.0 运行期验收**：使用 fresh 13:30 快照连续运行，确认 Node 3 资金博弈供数、Node 4 台账/证据闭包、Node 6 `v5_defensive` 硬删/软 caution/唤醒与 `watch_alerts` 稳定；不以 2026 OOS 调参。
2. **Node 7 持仓 LLM 复核影子**：按 `GOT_HOLDINGS_LLM_REVIEW_SHADOW` 判据积累 15–20 个新鲜交易日；缺省关闭键 `=0` 零 LLM 调用。
3. **30m 13:30 增量性能（可选口径）**：241s > 150s 门禁；D2 方案 B 切换后不再作为生产缺省依赖，仅在显式 `--vol-surge-mode 30m` / 离线 parity 场景评估。
4. **2026-12-21 四包 ECS 上线步骤与回滚**：上线前备份 `data/stock_analysis.db`（首次启动将幂等迁移 `trade_plans.base_quantity` 与 `holding_thesis_snapshots` 新建档列）；ECS 首次无缓存先运行 `scripts/build_board_ohlcv_cache.py` 全量首建（已有缓存则跑 `scripts/update_board_ohlcv_cache.py` 增量），确认 `data/_replay/board_ohlcv_cache.json` 最新日期未落后于 10 自然日过期阈值，再启用 `dsa-board-ohlcv.timer`（Mon..Fri 13:05，错开 13:15 PIT 与 13:30 GOT）；回滚设 `GOT_HOLDINGS_ONBOARDING_AGENT=0` 关闭建档 Agent 的 LLM 调用、`GOT_NODE4_V2_ENABLED=0` 回退 Node 4 旧链路；上线后观察 Node 4 trace/metrics 的 `unmapped_rate` 与 `feed_detail`（`root_coverage` / `history_gap_days`）。本次未在 ECS 执行同步、定时器重启与真实 LLM 在线调用。
5. **Node 4 v3.0 影子期双跑与 15 日观察**：本地已开启 `GOT_NODE4_V3_DUAL_SHADOW=true` 并完成 12-22 隔离样本验证；`dfa4a8b` 已提交并同步 ECS（代码/`board_prototypes_314.json`/systemd unit/env 已到位，`GOT_NODE4_V3_ENABLED=false` 保持），自 2026-12-24 13:30 起连续 15 交易日按本页「2026-12-24 Node 4 v3 影子期双跑」检查清单审阅 `node4_v3_dual_shadow.json`，并用 `scripts/eval_node4_v3_observational.py` 做 Top5 单盲 A/B/C 评审（固定分母 75，C 档误报率观察基线 <10%）；通过后再评估是否切 `GOT_NODE4_V3_ENABLED=true`。任何阶段回滚只需保持/恢复 `GOT_NODE4_V3_ENABLED=false` 或设 `GOT_NODE4_V3_DUAL_SHADOW=false`。

## 口径提醒

- 本页只记录待验证事项与实测读数，不做达标判定；达标/退役由项目负责人裁决。
- 旧版影子线（3b/4.1/GATE-1/4b/T1/T1-H/MEG/FTS/FXG/GATE-2 等）已随 Node 6/7 v2.0 退役并从渲染/登记清理，不再累计或披露。
