# GOT 架构现状

> 更新：2026-12-24。本文只描述当前代码实际实现；旧版失效架构与历史过程稿不再披露（见 [`archive/README.md`](archive/README.md)）。
> 规则真源：[`../AGENTS.md`](../AGENTS.md)；配置说明：[`.env.example`](../../.env.example)。

## 1. 总览

GOT 是市场级多节点决策系统：Phase 1 并行/串行产出市场、板块、资金、消息、情绪五个上下文，Node 6 聚合为 `UnifiedContext`；Phase 2 由 Node 7 输出 `PortfolioDecision` 与交易计划。

```
                     ┌──────────────────────────────┐
                     │ 数据源：行情 / 板块 / 资金流   │
                     │ 7 源新闻 / 公告 / 商品 / 情绪  │
                     └──────────────┬───────────────┘
                                    │
              ┌─────────────────────┼─────────────────────┐
              │ tech_path（串行）    │ data_path（并行）     │
              │ Node 1 大盘          │ Node 4 消息面         │
              │   ↓                  │ Node 5 情绪面         │
              │ Node 2 板块          │                       │
              │   ↓                  │                       │
              │ Node 3 资金面        │                       │
              └──────────┬───────────┴───────────┬───────────┘
                         ▼                       ▼
                ┌─────────────────────────────────────────┐
                │ Node 6 聚合：v5_defensive 唯一核心        │
                │ 防御/唤醒 + 语义核验 + 持仓旁路           │
                └───────────────────┬─────────────────────┘
                                    ▼
                       archive_daily_run()（Phase 1 归档）
                                    ▼
                ┌─────────────────────────────────────────┐
                │ Node 7 v2.0 风控执行壳                   │
                │ 建档→adapter→risk→holdings_review        │
                │   → selector → allocator                │
                └───────────────────┬─────────────────────┘
                                    ▼
                decision_plan（trade_plans 装配/对账）
                archive_phase2 + P6 兑现追踪 + 通知
```

主入口 `main.py --got` 由 `src/got/orchestrator.py::GOTOrchestrator.run()` 调度；非交易日检查失败会抛 `NonTradingDayError`。

## 2. Phase 1 节点

### Node 1 大盘（`src/got/nodes/market_analysis.py`）
输出 `MarketContext`：趋势/波动率/攻击力、全局 regime、仓位上限与置信度。数据来自指数 K 线、宽度与 T-0 行情。仓位上限采用两层结构：Layer 1 为 70/30 短长期混合相对波动率缩放（`[0.65, 1.20]`，长期基准取当日前 20 日滚动波动率中位数，不足 40 日回退 30%），Layer 2 为方向主轴 + 一致性放大的有向状态缩放（`[0.25, 0.95]`，修复 `broad_decline` 反向抬仓），最终 `position_limit` 裁剪至 `[0.20, 1.00]`；`attack_power` 风险分按 `[0.2, 1.0]` 归一化。`MarketContext` 显式落 `cross_index_consistency`（0 ~ 1）供标定脚本直读，旧归档缺省 `None` 时回退反推。盘中（如 13:30）T-0 指数 bar 尚未收盘时，量价指标口径由 `GOT_NODE1_INTRADAY_BAR_POLICY` 控制：缺省 `exclude` 剔除 T-0 未完成 bar；`scale` 按交易时段进度（13:30≈0.75）折算部分成交量；`keep` 沿用旧口径保留未完成 bar；非法值回退 `exclude`。`orchestrator` 将业务日 `as_of` 与 `bar_complete` 透传 Node 1/Node 2。

### Node 2 板块（`src/got/nodes/sector_analysis.py` → `src/got/node2/`）
- 板块宇宙：314 个有效 `board_code`（108 叶级行业 + 206 概念；排除 21 父级与 4 风格 meta）。
- 供数入口：`node2/defensive_supply.py` 读取每日 PIT 成分与 13:30 快照，生成 `data/defensive_supply/YYYY-MM-DD.json`。
- 分层：`node2/sector_tiers.py` 实现 `Ind-1+Con-A2`，缺省 `GOT_NODE2_TIER_SCHEME=ind1_cona2`；输出 `active_core` / `dormant` / `veto_shell` / `unclassified`。
- 输出 `SectorContext`：`features`、`candidate_universe`、`diagnostics`、`sector_tiers`、`defensive_supply`（数据缺失时 fail-open 并标注）。
- 盘中候选宇宙：`bar_complete=False`（如 13:30 跑批）时 `_build_candidate_universe` 允许 `lifecycle.data_status == "unknown"` 且 `transition_reason in {"missing_bar", "bootstrap_unknown"}` 的板块进入候选宇宙（仍要求有效 K 线 >= 20 根）；收盘后 `bar_complete=True` 或其它 unknown 异常继续剔除。
- `vol_surge_ret_15d`（D2 方案 B）：生产默认由 `node2/defensive_supply.py::compute_daily_vol_surge_proxy` 基于日线 + 13:30 快照计算（最近 15 个交易日、成交额最高 20% 日收益均值，`basis=daily_proxy_1330`），不依赖全市场 30m 库；`node2/intraday_30m_factors.py` 读取 `data/_intraday_30m/` + `src/got/v7/intraday_window.py` 仅作为 `--vol-surge-mode 30m` 显式/离线口径保留，缺失返回 `None` 不填 0。
- 板块位置：`node2/defensive_supply.py::compute_board_position_ma60` 从日线面板现算板块 MA60 偏离（成分股中位数）与截面分位（`ma60_bias_pct`，至少 20 个有效收盘），`build_sector_supply_table` 输出结构化 `ma60_position` / `ma60_bias` / `ma60_bias_pct`；调用方未传 `board_position` 时自动计算。供数 `meta` 记录 `ma60_position_resolved`、`ma60_position_coverage` 与面板缺口信息 `panel_gap_detected` / `panel_missing_trading_day_count` / `panel_missing_trading_days`。
- 成交额分位同时点口径：`node2/defensive_supply.py` 宏观输出 `amount_pct60_basis`（`intraday_1330_same_time` / `completed_days_lagged` / `missing`）、`amount_pct60_days`、窗口起止说明与 `above_ma20_ratio_basis`；collector / build 脚本传入同日同时点历史 `amount_1330_history`。`node2/amount_history.py` 从 `data/_intraday_30m/YYYY-MM.parquet` 中 ≤13:30 的 bars、`data/intraday_1330/*.parquet` 快照与 `data/_replay/v7_panel.parquet` bootstrap 重建 13:30 成交额总额（优先级 快照 > 30m > bootstrap；`v7_panel` 同为 13:30 同时点口径，供 ECS 无 `_intraday_30m` 时补足历史；fail-open 并记录 `sources` / `overlap_latest` / `coverage_note`，12-10 重叠 ratio=1.0219 属覆盖差异非市场放量）。ECS 无 30m 库，实际合并为 v7_panel（07-20..11-09，仅含 `morning_amount`、无 `n_bars/amount`）+ 4 张快照（12-11/15/16/17）→ **60 个可用同日点、非连续 60 交易日**（11-10..12-10 缺档）。`--as-of 2026-12-17` 回放修正 `amount_pct60` 0.0508→0.1356（basis=`intraday_1330_same_time`，60 日），`ice_point` 保持 true 未翻转；事实校准：`v7_panel.parquet` 的 `morning_amount` 为 13:30 同时点口径而非全日。
- 同花顺板块热度历史：`node2/data.py` 采集板块热度时按日落盘 `data/got_timeseries/ths_hot_sector_history.json`（保留最近 30 个日期，快照含 `heat` / `rank` / `consecutive_days` / `heat_change_ratio` / `heat_change_pct`；仅当上一记录为上一交易日时续算连续天数与环比，断档重置）。
- 持久化：板块趋势、车道驻留 `dwell_days` 与波次计数读写统一使用业务日 `as_of`（缺省 `date.today()`），不依赖宿主时钟。

### Node 3 资金面（`src/got/nodes/capital_analysis.py` → `src/got/node3/`）
- 缺省 `GOT_NODE3_GAME_ENGINE=1`；关闭 (`=0`) 时回退旧单维链路。
- 模块：`flow_base.py`（314 板块成交占比/迁徙/分位/宽度/龙头连续性）、`position_game.py`（机构/游资/杠杆/大宗按板块聚合）、`netflow.py`（同花顺净流映射与背离）、`state_machine.py`（`probing/confirming/climax/fading/silent` 五态 + `semantic_card` + 持仓 alerts）、`margin_cache.py`（SSE 两融 T-1 本地缓存）。
- 水位字段：`zscore_20d` 以 20 日干净历史为基准（归档清洗序列末 20 日 + 当日，总计 ≤21 个观测，至少 5 个观测解锁，样本标准差），同时输出 `zscore_20d_n` / `streak_days` / `flow_history_days`；残缺日（THS 降级/截断）标记 `zscore_blocked` 并禁止写入/清空该读数。
- 状态机跨日字段：`phase_dwell_days`、`phase_path`、`phase_transition` 与 `game_realization`（昨日博弈标签对今日资金/价格的确定性兑现判定：`confirmed` / `diverged` / `missing`）。
- 状态机路由：`climax > fading > confirming > probing > silent`；`confirming` 需 `pct60 < 0.90`，或 `pct60 >= 0.90` 且 `amt_ratio_20d` 存在并 `< 1.3`（高位未放量），其余价格/宽度/去头/龙头/资金确认门不变。语义卡按 `阶段 -> 派发注记 -> 共识 -> 净流 -> 博弈 -> 迁移` 优先级在 80 字内整段截断，优先保留 `净流:Z`。
- 持仓告警分键：`holdings_capital_alerts` 单列承载持仓 alerts，不再写入 `evidence.holdings_flow_index`；无持仓诉求时 `archive.py` 显式渲染 `无持仓诉求 / open thesis 缺失`，独立输出 `flow_alerts` 行；情报超 8 条标注 `展示 8/N`。
- 所有旁路异常 fail-open，不阻断主链。

### Node 4 消息面（`src/got/nodes/news_analysis.py` → `src/got/node4/`）
- 开关矩阵唯一入口 `catalyst_config.node4_mode() -> "v1"|"v2"|"v3"`：`V2=1,V3=0` → v2（生产缺省）；`V2=1,V3=1` → v3；`V2=0` → v1（`V3=1` 时记 WARNING 并强制退回 v1）。`GOT_NODE4_V3_ENABLED` 缺省 `false`，已在 `shadow_registry.py` 登记为可回放 gate（`status=off`，artifact `node4_v3_trace.json`）。
- 模块：`vocabulary.py`（314 词表白名单）、`lexicon.py`（`is_macro_digest_title` / `is_commodity_price_digest_title` 标题门禁；已删除 `extract_board_mentions` 规则映射）、`buckets.py`（全量标题批扫约 150 条/批 + 四桶分流 + 4 机制枚举 + 证据闭包 `evidence_ids`）、`ledger.py`（`node4_board_ledger` 30 天台账、发酵簇、查询）、`negative.py`（`holding_direct/sector_wide/leader_spillover/suppressed_to_ledger` 四档）、`announcements.py`（结构化公告）、`commodity.py`（商品期货映射，硬排除阈值 `GOT_NODE4_COMMODITY_HARD_EXCLUDE_PCT=8.0`）、`pull.py`（Pull 回拉，`GOT_NODE4_PULL_MAX_BOARDS=40`）、`pipeline.py`。
- 原始新闻读取与覆盖：`news_attribution.py::load_raw_news` 按时间戳滚动窗口读取 `node4_raw_news`（前一交易日 15:00 → 当日 13:30 上海时间，UTC-naive `created_at`；旧行 `created_at IS NULL` 时仅按 `fetched_date == as_of` 兜底放行）；新闻采集快照在 `stats`/返回结果记录 `source_coverage`（预期滚动源 `sina` / `cls` / `wallstreetcn` / `eastmoney` / `newsnow`，含缺失源与财联社低覆盖告警）。v3 新增 `load_raw_news_window(start_utc, end_utc)` 显式 72h UTC 窗口（`published_at BETWEEN` + `created_at` 迟到补采兜底）；`node4_raw_news` 幂等新增 `raw_key/source_type/snippet/level/is_important/cluster_id/is_digest`，全部 `published_at/created_at` 归一化为 UTC-naive；`raw_key = sha1(source|published_at_utc|normalize_title)[:16]` 为跨机稳定业务键。
- Pull 证据：`pull.py` 仅消费调用方显式注入的 `return_provider`（自身不懒加载涨跌追踪器），为带 `first_seen`/`first_seen_date` 的台账证据行补充 `first_seen_date`、`trading_days_since_first_seen`、`sector_return_pct`、`benchmark_return_pct`、`sector_excess_return_pct` 与 `priced_in`（首见满 3 交易日且板块超额 ≥8% 判已计价；缺失输入为 `None`）；合并台账时按 `(board_code, direction, normalize_title)` 折叠 `news:llm_extracted:*` 与 `evt:ev:*` 双行（保留字段更完整行，并列优先 `evt:ev:*`），读端按 `is_negative_announcement_title` 过滤旧误标公告。
- 事件时点：`catalyst_calendar.py` 将事件留存至 T+1（`_expiry_for` 至少覆盖 `event_date` 下一交易日，`_load_active_events` 下限为上一交易日）并完整保留 `direction` / `confidence` / `impact_level`；`annotate_event_timing` 为 `CatalystEvent` 标注 `days_to_event` 与 `event_phase`（交易日距离：1–5 → `pre_run`，0 → `landing`，-1 → `post_surprise`，>5 → `far`，更早 → `past`），供 Node 6 渲染与领涨/滞后判定。
- 商品期货：`commodity.py` 基于最近 **60 个历史日期**（`_HISTORY_MAX_DATES=60`，历史 JSON 以 `_root_code()` 为键，旧全合约键由幂等 `migrate_commodity_history_file()` 归一化）计算 1d/3d/5d 窗口与 `continuous_days`，事件携带 `window_days` / `change_pct` / `window_changes` / `continuous_days` / `coverage` 及 `root_code` / `board_codes` / `impact_level`，经 `to_commodity_signals` 写入独立 `NewsContext.commodity_signals`（不再混入 `board_events` 文本 push）；`build_commodity_events` 保持 `(events, status)` 契约，新增结构化 `feed_detail`（`raw_rows` / `valid_rows` / `null_count` / `exact_coverage` / `root_coverage` / `reason` / `history_gap_days`）写入 meta/trace；同根多合约只由最大绝对变动主合约代表产事件；`rise_and_fall` 全 null 重试 1 次、仍全 null 标 `degraded(reason=payload_null)` 并 warning；覆盖率门禁按根品种代码（剥月份）的 `root_coverage` 判定以解除换月死锁，`exact_coverage` 留痕，缺口记 `history_gap_days`；空/截断 LLM 输出标 `truncated` / `llm_error` 并降级。
- 噪音门禁：`pipeline.py` 前置过滤宏观摘要（`is_macro_digest_title`：盘前/早盘行情复述、午评/收评/涨停分析/盘前要闻一览等拦截，纯海外临床/技术突破与美联储/CPI 等宏观事实放行）与纯期货涨跌播报（`is_commodity_price_digest_title`），并按方向分组调用 `news_feeds._deduplicate`（不跨方向合并）；`lexicon.extract_board_mentions` 规则映射已删除，`ledger` 只接受显式 board 字段。发酵簇只聚合非宏观摘要标题，并输出 `direction_counts` / `positive_ratio`；`v5_defensive` 仅允许 `direction == "positive"` 且 `positive_ratio > 0.5` 的簇唤醒休眠板块；台账行规模按 `ceil(rows / 500)` 抬高提及门槛。公告解析豁免中介机构对问询函的程序性回复/核查意见/法律意见/评估报告，按 `(股票, 事件类型, 公告日)` 去重同日簇，并用公共 `announcements.is_negative_announcement_title` 否定豁免（期限届满未减持 / 提前终止 / 取消减持计划；“…及后续拟减持”仍负面）；`node4_raw_news` 台账挂载过滤谣言/传闻标记、低信任社媒/热搜源及今日头条疑问式标题。
- 宏观摘要软标：`ledger.py` / `pull.py` 按修订后的 `is_macro_digest_title` 对盘前/早盘行情复述、`午评` / `收评` / `涨停分析` / `盘前要闻一览` / `投资避雷针` / `股市午报` / `14点快评` 及程序性问询回复落 `content_tag=macro_digest`（归档行保留 DB），读端即时过滤旧未打标标题；`fermenting_clusters` 与 `pull` 排除该标签，pull 摘要输出 `macro_digest_filtered`。
- 买端公告否决：`NewsContext.blocked_symbols` 仅由公告流窗口 `[as_of-1, as_of]` 的净化后负面公告事件计算（不含 30 天台账旧公告），经 `node7/adapter.py` 注入 `Phase2Inputs`，`selector.py` 保持纯函数仅过滤 `blocked_symbols`。
- 全量标题批扫与四桶：`buckets.py` 按约 150 条/批（显式输入字符/输出 token 上限）批送 LLM，一次性完成初筛、314 板块归属（支持跨界多挂）与四桶分流（`macro_policy` / `supply_shock` / `earnings_breakthrough` / `negative_risk`），跨批稳定事件 ID，`evidence_ids` 闭包校验，单批 JSON 失败/截断按批降级；`novelty_type` / `economic_driver` / `driver_layer` / `pricing_horizon` 四枚举统一归一为白名单（非法/缺失为 `unknown`）并贯穿 `NewsEvent` 与 `board_news_evidence`；metrics/trace 新增 `unmapped_rate`；pipeline 在批扫后一次性 `mount_raw_news` 回填 board 归属（取代先写 unmapped 再补挂），A 股公告仍走 `stock_code → PIT` 零损耗直挂。`news_analysis._calculate_impact_score` 旧路径移除 `source_count>=3 × 1.5` 加成。
- 输出 `NewsContext`（事件、证据、日历、负面事件、`commodity_signals`）并落 `node4_v2_trace.json`；日历事件写入 `catalyst_events`，原始新闻写入 `node4_raw_news`。
- **Node 4 v3.0（`mode=v3`，`src/got/node4/v3_pipeline.py` + `v3_clusters.py` / `v3_extract.py` / `v3_scoring.py` / `v3_anchors.py`）**：四阶段「采集补盲 → 72h 聚类 → 314 原型精读 → 三轨一锚输出」。
  - 采集/持久化：CLS 隔夜 `level=A`/海外科技宏观灾害词典回溯；`wallstreetcn` 结构化 feed 诊断写入 `NewsContext.feed_diagnostics`；早报先拆条后过滤；新增独立 `global_tech` RSS（48h 上限 30 条，`<untrusted_news>` 定界 + HTML/脚本剥离 + 800 字截断）；`defensive_supply` 13:30 预计算流通市值加权 `board_day_change_pct`。
  - 聚类/精读：仅复用 `news_retrieval.index_news_clusters` 内核，不调用 `read_news()`；72h 窗口 + 30 天稳定 `node4_cluster_registry`（`cluster_id=cls:...`，成员存 `raw_key`）两步归并；跨日 embedding 缓存 `data/got_node4/embed_cache_v3.sqlite`（15s 硬超时、冷缓存优先最新 300 条、取消后禁止孤儿写盘，失败降级 Jaccard≥0.45）；代表条目按近 24h → `SourceQuality×FulltextBonus`；精读池硬上限 48（6 批 × 8 簇，并发 3 严格 2 波，全局 85s deadline，20s/批），URL 正文补读 ≤12s。
  - 输出：`PriorityScore = Gate(Relevance) × Magnitude × Novelty(ENS 30d) × Tradability(13:30)`；`board_events.confidence` 保持原始值、`v3_priority_score` 独立字段；全量过门槛 `direct` 产出 `board_events`，`fast_catalysts` 为受控 Listwise Top5（≤5 跳过、失败确定性补齐）；`macro_events` 为 L3/L4 无板块实质宏观；`macro_only` 泛表态强制空板且只落 trace，经 `macro_only_cluster_ids` / `macro_only_normalized_titles` 双口径排除 `node4_board_ledger` 与 `ledger_pull`；每日 `supply_shock` 保底只补入不改标签；`major_events` 合并 board + macro + negative alerts；轨 B 日历 5 列持久化、既有事件富化/明确未来日程新建 `node4_event`（清理白名单豁免）、轨 C `node4_slow_burn_state` 冷启动 14 交易日 + `slow_burn_radar`、商品锚 `commodity_snapshot`（1d/5d/20d/σ20）仅落 trace 并保留 `commodity_signals`。
  - 兼容：`NewsContext` 新增 7 个可选字段（`feed_diagnostics/fast_catalysts/slow_burn_radar/commodity_snapshot/macro_only_cluster_ids/macro_only_normalized_titles/node4_v3_meta`）；v3 trace 落 `data/got_daily/YYYYMMDD/node4_v3_trace.json` 并登记 `archive.PRE_ARCHIVE_ARTIFACTS`；负面 `trigger_board` 先于外溢判定（停牌/权重缺失回退并记 trace），Node 7 `holdings_review` 在 alert 缺失明细时回退 L2/L3 文本且去重，保持 `adapter._ALERT_LEVELS` 不变。

  - 召回/选池复核修复（2026-12-23）：原型向量嵌入与簇文本嵌入并行启动并使用完整 15s deadline；`prototype_recall_for_clusters` 支持部分向量 cosine + 缺失卡词法补召回；精读池无成员向量簇补嵌（≤48、独立 ≤5s）；rank 前用 314 原型确定性词法预筛，48 池按 P2 16 / P3 12 / P4 余量配额 + 每主题族 cap 4（P1 绝对优先）截断；原型卡补充原油/布伦特/霍尔木兹与厄尔尼诺/大米/生物育种/粮食生产等主题语义词；精读 Prompt 明确农业政策/供给冲击与原油事件直连板块、不因海外产地或价格播报降为间接。
  - 影子期双跑（2026-12-24，`GOT_NODE4_V3_DUAL_SHADOW=true`，缺省 false）：v2 主链路与 Node 6/7 决策完全不变；`dsa-intraday-1330.service` 在 `main.py --got` 归档后调用 `scripts/run_node4_v3_dual_shadow.py`，复制生产 SQLite 到临时目录、复用主跑 `node4_raw_news` 72h 窗口在隔离库跑 v3，写 `data/got_daily/YYYYMMDD/node4_v3_trace.json` + `node4_v3_dual_shadow.json`（逐板/行级/major/fast_catalysts/woken diff，`decision_impact=none`）。跨日状态由独立 `data/node4_v3_shadow.db`（`--shadow-db`）承载，仅恢复/保存 `node4_cluster_registry` 与 `node4_slow_burn_state`，生产库不落 v3 状态；无 actionable woken 时 `woken_boards.zero_loss=null`、`status="not_applicable"`。历史补跑可传 `--raw-pool-jsonl`；人工审核用 `python scripts/review_node4_v3_dual_shadow.py --days 15`，15 日 Top5 单盲评分复用 `scripts/eval_node4_v3_observational.py`。

### Node 5 情绪面（`src/got/nodes/sentiment_analysis.py`）
输出 `SentimentContext`：情绪评分/阶段状态机、持续性、恐贪指数、分化与动量。旁路归档两类 JSON-safe 快照（缺失/异常 fail-open 为 `{}`）：
- `sector_heat_series`：读取 Node 2 写入的 `data/got_timeseries/ths_hot_sector_history.json` 最新一日快照（`{as_of, sectors}`）。
- `hard_sentiment_series`：写入 `data/got_timeseries/hard_sentiment_series.json`（历史保留最近 30 日），输出 `{as_of, latest, history}`（`history` 取最近 ≤10 日）；记录昨日涨停溢价、涨停池开板占比、最高连板与涨跌停计数。`broken_board_rate` 为涨停池封板后开板（reopened）占比代理（`broken_board_basis=reopened_ratio`），不是全市场炸板率。

## 3. Node 6 聚合（`src/got/nodes/aggregator.py` → `src/got/node6/`）

- **唯一核心：`v5_defensive.py`**，配合 `semantic_verify.py`、`regime.py`、`policy.py`，以及 `evidence.py` / `identity.py` / `flow_lookup.py` / `output.py` / `score.py`。
- **硬删只有两类**：`tier == "veto_shell"` 与 Node 4 `impact_scope=sector` 且 `alert_scope=sector_wide`（置信度达门槛）的实质利空；缺失 `impact_scope` 时仅 `sector_wide` 推断为 sector，其余按 company，非法值按 company；`company + leader_spillover` 降级为软 caution/分组提示，`holding_direct` 仅限本股。高位/过热/拥挤只做软 caution，不硬杀。
- **双轴小池**：第一梯队 = `confirming` ∪ 高置信正向 Push/发酵簇唤醒 ∪ 持仓；第二梯队 = `active_core` 的 `probing` 按 `up_breadth`/`amt_share_delta_3d` 确定性截断；`climax` 与软降级仅 caution；`fading`/`silent`（未唤醒）出池。
- **发酵簇唤醒门**：仅 `direction == "positive"` 且 `positive_ratio > 0.5` 的发酵簇可唤醒；旧测试/兼容簇缺比例时仅 `positive` 方向视为全正向，tie 方向归 `neutral`。
- **持仓旁路**：`HoldingBrief.board_codes` 穿透 dormant / veto_shell，输出 `watch_alerts`；Node 3 缺失与供数缺失显式区分。
- **结构化 watch_alerts**：`v5_defensive._build_watch_alerts` 按板块输出 `board_facts`（`board_code` / `board_name` / `capital_phase` / `fading` / `crowded_divergence` / `distribution_risk` / `sector_negative` / `sector_veto_shell` / `capital_distributing` / `capital_alert` / `capital_alert_high` / `reasons`），顶层 `sector_name` 仅取 `spec.sector_name`，废除 15 板平权 OR 出顶层 `reduce`。
- **层 3 覆盖与唤醒去重**：`layer3_zscore_available` / `layer3_zscore_total` / `layer3_zscore_coverage` 改由 Node 3 `board_capital_state` 真实统计，`flow_metrics_missing` 不再恒 `True`；aggregator 报告头展示 `layer3_zscore=<available>/<total>`；`_positive_wake` 按规范化事件 token + `normalize_title` 去重，排除原因保留统一 `negative_catalyst:` 外层并剥离内部重复前缀（兼容 Node 7 `sector_negative` 判断）。
- **商品防二次共振**：商品信号经 `evidence.py` 辅助按板块匹配；板块 `climax` 或同期 5 日收益 ≥8% 时标 `priced_in`，不叠加正向唤醒/催化加分，仅放行“商品先动、股票滞后”；极端负向商品（≥8%）进 `negative_reasons`。
- **T-k 时间线与机制枚举**：`_calendar_rows_for` 补 `days_to_event` / `event_phase`；时间线展示 `cal:<dir>:T-k:标题`（T-1/T+1 不再被 `normalize_title` 误合并），`_event_timeline` 跨来源去重；Step 5 语义卡与 prompt 携带 4 枚举（仅参考，不硬写扣分公式）。
- **Fail-Closed**：只有 `resonance_confirm` 可进入 `actionable`；LLM 缺失/异常/解析失败时 `actionable=0` 并落失败状态。
- **核验后排序与 Top K 封顶**：`_rank_and_cap_actionable()` 在语义核验后按「`composite_score` → 催化新鲜度（Tier-A 当日正向 push/ferment/cal > Tier-B ledger/中性事件 > Tier-C 无催化）→ 核验前 `selection_rank` → `sector_code`」确定性排序，默认封顶 `GOT_NODE6_V5_ACTIONABLE_CAP=8`（`0` 不封顶）；被裁板块落 `watch` 并追加 `actionable_cap_trimmed`，`node6_v5_meta` 留痕 `actionable_cap` / `actionable_cap_trimmed` / `actionable_pre_cap_codes`，归档候选行带 `selection_rank`；Node 7 `adapter` 将其作为同分板块排序次级键。
- **语义核验失败可见性**：Step 5 语义核验按 `VERIFY_BATCH_SIZE=30` 分批调用（`verify.batches` 留痕、合并 `verdicts`/`counters`），单次 `max_tokens=8000`；任一子批失败/截断/无 verdict 时整体 Fail-Closed；`finish_reason=length` 透传为 `verify.reason` 中的 `finish_reason=length`（区别于真实 `empty_response`）；`reasoning.md` Level 1 表 `verify.status=failed` 且无 `verify_label` 时在「说明」列渲染 `LLM核验失败(Fail-Closed)`。
- **聚合 reasoning 精简**：排除原因剥离每板独立 `; negative_alert:<hash>` 后缀按主题归并计数；唤醒/软降级仅展示前 10 并标总数；确认板块明细展示 `#selection_rank`、技术/资金卡、前 2 条催化与热榜热度（不再输出长判定链），其余只给 caution/watch 概览，完整判定链保留在 `node6_v5_defensive.json`。
- **跨日 board memory 与唤醒回合**：`board_memory` 结构为 `{as_of, boards}`，每板块记录 `classification` / `group` / `capital_phase` / `lead_lag_tag` / `wake_episode`；启动时 `load_previous_board_memory` 读取严格早于 `as_of` 的最近归档，`wake_episode` 记录 `active` / `start_date` / `no_followup_days` 与 `seen_event_hashes`（稳定内容 hash，去日期）；仅当日 `board_events` 全新正向高影响 Push（confidence ≥0.80 且 impact ≥3）重置 `no_followup_days=1`、`start_date=today`，0.78/低 impact/次日同内容不重置，旧例连续 3 个交易日无 followup 自动到期（仅剩消息唤醒时抑制）；语义核验降级后 `_sync_board_memory` 同步结果供次日续读。
- **时序证据与卡片**：`lead_lag` 按 `price_ahead_priced_in` > `news_first_early` > `capital_first_confirm` > `unclear` 输出标签及 `news_age_days` / `priced_in` / `sector_excess_return_pct` / `days_to_event` / `event_phase` / `capital_phase` / `phase_dwell_days` / `phase_transition` / `game_realization_status` 等证据；节点卡片渲染事件时点与 `lead_lag`；板块 MA60 位置优先取结构化 `ma60_position`，缺失回退 `ma60_bias_pct` / `ma60_bias`。
- **时序规则收紧**：`price_ahead_priced_in` 只由 `priced_in=true` 或预计算 `trading_days_since_first_seen>=3 且 sector_excess_return_pct>=8.0` 触发，不再因 `event_phase=landing` 且资金 `climax/fading` 单独推断；orchestrator Step 2.15 用共享 `CatalystRealizationTracker` 注入 `return_provider` 在 Node 6 前预计算 `sector_excess_return_pct` / `priced_in`（`pull.py` 移除内部懒加载），Node 6 `_lead_lag` 只消费预计算字段；`CatalystRealizationTracker` 解包 `get_daily_data()` 返回的 `(df, source)` 并按 symbol 内存缓存 `000300.SH` 基准（统一 60 日窗口、单轮只拉 1 次，空/异常 warning fail-open）。
- 输出 `UnifiedContext`：`node6_v5_meta`、`watch_alerts`、`confirmed_sectors`、`holdings_intel`、`narrative_context` 等；写 `data/got_daily/YYYYMMDD/node6_v5_defensive.json`。
- 主题观察账本：`GOT_THEME_LEDGER` 缺省 `off`；`shadow`/`enabled` 时写 `theme_ledger.json` 并挂 `theme_watch_shadow`（trace，不参与决策）。

## 4. Phase 2：Node 7 统一决策（`src/got/nodes/portfolio_decision.py` → `src/got/node7/`）

Node 7 v2.0 是薄壳编排层，不读取 Node 1–5 原始字段：

1. `adapter.Phase2InputAdapter`：只读提取 `market_regime` / `final_position_limit`、`node6_v5_meta.watch_alerts`、`confirmed_sectors` 的 actionable `sector_code`、PIT tier members、`defensive_supply["stocks"]`。
2. `risk.build_risk_plan`：基础仓位上限先经无交易缓冲带（默认半宽 0.08，`GOT_NODE7_POSITION_BUFFER` 覆写，`<=0` 关闭，0.0 硬停机/失败直接穿透）平滑，再做回撤分级缩放、负权益防护、买入冻结、单股 15% / 单板块 30% 硬上限；空账户无持仓且权益/现金 ≤0 时用 10 万元演示预算并标 `default_cash`。持续超配追踪：总市值 > 2× 有效仓位上限 × 总权益时累计连续天数（状态持久化至 `data/got_node7/risk_state.json`，可用 `GOT_NODE7_RISK_STATE_PATH` 覆盖；`as_of` 早于状态日期或文件异常 fail-open），连续 ≥3 交易日后由 `apply_overweight_trim` 启动渐进降仓（每日 10%，累计上限 30%，`reason_code=overweight_trim`）。
3. `holdings_review.review_holdings`：100% 确定性动作表（严格顺序：硬止损 EXIT > 时间止损 EXIT > 漂移超时 EXIT > reduce 减半/不足 1 手清仓 > 板块衰减减半/清仓 > 催化过期减半/清仓 > alert HOLD+冻结加仓 > hold）；时间维度含 `time_stop`（持有满 20 交易日且 `pnl<=0`）、`drift_timeout`（进入 `drift_watch` 满 5 交易日）、`sector_decay_*`（板块连续走弱 ≥3 交易日且浮亏）、`catalyst_stale_*`（thesis 绑定催化不在当日日历且浮亏）；thesis 四态状态机；局部 LLM 复核影子（只留痕）。硬止损清仓标的进入 5 交易日冷却（当日硬止损 + DB 近 5 交易日 `holding_exit`/`immediate` 有效清仓计划），由 `selector` 从候选中剔除；Phase 2 在持仓快照可靠时调用 `close_orphan_theses` 关闭已清仓的孤立 open thesis。
4. `selector.select_candidates`：PIT 板块成分内纯本地粗选容量中军（先剔除 `defensive_supply` 排雷票与冷却标的）。
5. `allocator.allocate`：等权整手配仓与下游兼容投影。

- 持仓主驱动板：`holding_thesis_snapshots` 含 `primary_board_code` / `secondary_driver_codes`（JSON 文本）与新增 `entry_thesis_summary` / `attribution_source` / `manual_override` / `last_onboarding_attempt_date` / `primary_board_drift`，启动时幂等 SQLite 迁移并按别名归一化回填（未解析保持 NULL，人工非空保留）；只读回滚开关 `GOT_HOLDING_PRIMARY_BOARD_READ` 缺省 1，`=0` 时主驱动板返回 `unknown_primary` 且不触发 L2 硬告警。`node7/primary_board.py` 实现 20 日 / 60 日双窗口分位归因、漂移阈值 0.15 与人工覆写（覆写仅接受 ∈ 个股 PIT `board_codes`；`as_of - metrics_as_of > 10` 自然日过期时自动归因降级 `unknown_primary` / `method=stale_metrics`，`preview_*` 仅诊断不自动落库）；`Phase2Inputs` 新增 `holding_board_cards` / `blocked_symbols`；`WatchAlert` 携带结构化 `board_facts`（`BoardAlertFact`）。
- 入库建档 Agent 与三级告警：`node7/holdings_onboarding.py` 在 `close_orphan_theses` 后、`adapter` 前为无 open thesis 或主驱动板为空/不在该股当日 PIT 板块集合的持仓建档（PIT 314 白名单 + 20/60 日收益归因 + 当日 GOT 板块卡），强校验 `primary_board_code ∈ 个股 PIT board_codes`，越界/解析失败/LLM 异常/指标陈旧/无 PIT 一律 fail-closed `unknown_primary` 并写 `last_onboarding_attempt_date`；同日重跑不重复调 LLM，合法 `manual_override` 最高优先且永不覆写，新建记录 `entry_date=as_of` 且已有 open 记录绝不覆写真实 `entry_date`；开关 `GOT_HOLDINGS_ONBOARDING_AGENT` 缺省 1、`=0` 关闭 LLM 调用，失败仅 warning 不阻断。`holdings_review.py` 按 L1 本股直连 > L2 主驱动板（fading/crowded/sector_negative 升级）> L3 辅板（单辅板仅提示，≥2 共振或主驱动切换升级）判定；结构化 `board_facts` 按板合并进持有板块证据，`unknown_primary` 仅在关联板中 ≥2 个含 `fading` 或 `crowded_divergence` 共振时允许 `reduce`（单板仅 `alert`，legacy 无 `board_facts` 告警保持原行为）；`HoldingDecision` 携带 `l2_text` / `l3_text`，`PortfolioDecision.holdings_board_columns` 供归档报告/交易建议/影子段三栏展示；影子 Prompt 增加仅审计三列（主驱动板 / 热度 / 资金证据）。
- 满仓只读观察池：`PortfolioDecision.frozen_buy_watchlist` 在 `buy_budget<=0` 时输出（最多 5 只），不进入 `allocation` / `trade_plans` / 可执行通知；每行含 `board_rank`（`selection_rank`，缺省按排序位次回退）、实时 `ref_price`、`theoretical_stop_loss`（`ref_price*(1+stop_loss_threshold)`）与 `executable=false`；通知摘要、`trading_recommendations.md` 与 `reasoning.md` 同步渲染研究选股观察池（带板块排名/参考价/理论止损），有真实 BUY 时不重复展示。

- 输出 `PortfolioDecision` 落 `portfolio_decision.json` / `trading_recommendations.md`；`decision_plan.py` 完成昨日 reconcile 与当日 `trade_plans` assemble：`execution_mode` 对 `holding_exit` 写 `immediate`、其余写 `conditional`；`valid_until` 对 immediate 为当日、conditional 为当日 + 3 交易日；reconcile 时 immediate 不按 `valid_until` 过期，conditional 过期且仍 pending 判 `expired`，legacy `holding_reduce`（`execution_mode=NULL` 且 `target_quantity<=0` 被推断为 immediate）仍按 `valid_until` 过期；装配新卖出计划时自动将同标的更早 pending 卖单置 `expired`；`reconcile_log_lines` 输出计划 `id` 与 `plan_date`；`fill_price` / `executed_at` 为保留列本版不写；存量旧行 `execution_mode=NULL` 按 lane/action 推断。`P6` 由 `catalyst_realization.py` 做兑现追踪。

- 交易计划基线数量与对账：`trade_plans` 新增 `base_quantity`（幂等迁移）；`decision_plan.assemble()` 新建与 UPSERT 均写入（卖出/减仓取 `current_quantity`），自建 session 仅在 commit 成功后返回 `written`、失败 rollback 返回空；reconcile 对带 `base_quantity` 的卖出/减仓按可信非空快照差值结案：`actual_qty==0` 或 `reduced>=target_quantity` → `executed`、`0<reduced<target_quantity` → `partial`（既有枚举直接结案）、`reduced<=0` 仅在快照更新时间晚于计划创建时间或到达 `valid_until` 时 `cancelled`（超 `valid_until` 判 `expired`），否则保持 `pending`；空/不可信/缺失快照保持 `pending`（超 `valid_until` 除外）；卖出/减仓文案 `@触发` 改为 `@参考底价`；`CatalystRealizationTracker` 解包 `get_daily_data()` 的 `(df, source)` 并按 symbol 内存缓存 `000300.SH` 基准（统一 60 日窗口、单轮只拉 1 次，空/异常 warning fail-open）。

## 5. 数据供给、归档与派生

| 路径 | 写入方 | 内容 |
|---|---|---|
| `data/pit/tdx/YYYY-MM-DD/` | `scripts/archive_pit_tdx_snapshot.py --refresh` | TDX PIT 成分与 `_manifest.json` |
| `data/intraday_1330/YYYY-MM-DD.parquet` | `scripts/collect_intraday_1330_snapshot.py --build-supply` | 13:30 全市场快照 |
| `data/defensive_supply/YYYY-MM-DD.json` | 同上 | Node 2 供数快照（卫生分层、排雷、宏观只读） |
| `data/_intraday_30m/` | `scripts/update_intraday_30m_store.py` | 月度 30m qfq Parquet + 13:30 快照（仅 `--vol-surge-mode 30m` 显式/离线口径；生产缺省走日线 + 13:30 快照代理） |
| `data/got_daily/YYYYMMDD/` | `archive.py` | 各节点 JSON、`unified.json`、`portfolio_decision.json`、`node6_v5_defensive.json`、`reasoning.md`、`trading_recommendations.md` 等 |
| `data/aggregator_contexts/` | `persistence.py` | EMA 基线、前日 `UnifiedContext`、时序监控 |
| `data/got_timeseries/ths_hot_sector_history.json` | `node2/data.py`（写）、`nodes/sentiment_analysis.py`（读） | 同花顺板块热度按日快照（最近 30 日；Node 5 输出最新快照） |
| `data/got_timeseries/hard_sentiment_series.json` | `nodes/sentiment_analysis.py` | 硬情绪序列（最近 30 日；Node 5 输出最近 ≤10 日） |
| `data/got_node7/risk_state.json` | `node7/risk.py` | Node 7 持续超配连续天数与仓位缓冲状态（`as_of` / `streak` / `buffered_position_limit` / `prev_buffered_position_limit`；可由 `GOT_NODE7_RISK_STATE_PATH` 覆盖） |
| `data/got_node4/board_prototypes_314.json` | `scripts/build_board_prototypes_314.py` | 314 板块语义原型卡（PIT 成分股 + 13:30 float_mv Top10、别名、家族主题词；本地生成并纳入 ECS 数据同步清单） |
| `data/got_node4/embed_cache_v3.sqlite` | `news_retrieval.EmbedCacheV3` | Node 4 v3 跨日 embedding 缓存（sha1(text) 键 + 30 天淘汰） |
| `data/got_node4/replay/20261222/` | `scripts/replay_node4_v3.py` | ECS 12-22 实盘 raw_pool/30d ledger 快照 + GPT-Ada fixture + 离线回放报告（本地审计资产，不入 git） |
| `data/_replay/board_ohlcv_cache.json` | `scripts/update_board_ohlcv_cache.py`（日更）/ `scripts/build_board_ohlcv_cache.py`（首建） | 板块 OHLCV 缓存，供 Node 7 主驱动板 20/60 日归因；增量合并、单板失败保留旧数据、`.tmp + os.replace` 原子写、坏档不覆写 |
| `data/stock_analysis.db` | 各节点/服务 | `trade_plans`（含 `base_quantity`）、`holding_thesis_snapshots`（含建档归因新列）、`node4_board_ledger`、`catalyst_events`、`node4_events`、`node4_raw_news`、`catalyst_realizations` 等 |

部署链路：`deploy/systemd/dsa-board-ohlcv.timer` 在交易日（Mon..Fri）13:05 调用 `scripts/update_board_ohlcv_cache.py` 增量更新板块 OHLCV 缓存（ECS 首次无缓存先跑 `scripts/build_board_ohlcv_cache.py` 全量首建）；`dsa-pit-tdx` 在 13:15 归档 PIT 成分；`dsa-intraday-1330.service` 在 13:30 执行 collector → `main.py --got`。`scripts/sync_server.py` 的 `RUNTIME_SCRIPTS` 纳入 `scripts/update_board_ohlcv_cache.py`。

## 6. 关键配置（详见 `.env.example`）

| 键 | 缺省 | 说明 |
|---|---|---|
| `GOT_NODE1_INTRADAY_BAR_POLICY` | `exclude` | Node 1 盘中未完成 T-0 bar 量价口径（`exclude` / `scale` / `keep`；非法值回退 `exclude`） |
| `GOT_NODE2_TIER_SCHEME` | `ind1_cona2` | Node 2 分层口径；`v2` / `off` 可回退 |
| `GOT_NODE3_GAME_ENGINE` | `1` | Node 3 v2.0 资金博弈引擎；`0` 回退旧链路 |
| `GOT_NODE4_V2_ENABLED` | `true` | Node 4 v2.0 事实催化引擎；`0` 回退 v1（仍为 `node4_mode()` 底座） |
| `GOT_NODE4_V3_ENABLED` | `false` | Node 4 v3.0 引擎（需 `V2=1` 且通过 12-22 离线回放；shadow_registry 已登记，回滚设 `false`） |
| `GOT_NODE4_V3_MIN_PRIORITY` | `0.18` | v3 `PriorityScore` 精排门槛（待回放分位数标定） |
| `GOT_NODE4_V3_DEEPREAD_MAX` | `48` | v3 精读池硬上限（6 批 × 8 簇，严格 2 波） |
| `GOT_NODE4_V3_DUAL_SHADOW` | `false` | 影子期双跑只观测开关：v2 主决策不变，隔离库跑 v3 写 `node4_v3_dual_shadow.json`；回滚设 `false`（2026-12-24 本地与 ECS `.env` 均已开） |
| `GOT_NODE4_PULL_MAX_BOARDS` | `40` | Node 4 Pull 板块上限 |
| `GOT_NODE4_COMMODITY_HARD_EXCLUDE_PCT` | `8.0` | 商品期货硬排除幅度 |
| `GOT_DEFENSIVE_SUPPLY_DATE` | 当日 | 回放/历史供数指定日期 |
| `GOT_THEME_LEDGER` | `off` | 主题观察账本 trace（`off/shadow/enabled`） |
| `GOT_HOLDINGS_LLM_REVIEW_SHADOW` | `1` | Node 7 持仓 LLM 复核影子（到期 2027-01-31） |
| `GOT_HOLDING_PRIMARY_BOARD_READ` | `1` | 持仓主驱动板读取开关；`=0` 回退 `unknown_primary`，不触发 L2 板块级硬告警 |
| `GOT_HOLDINGS_ONBOARDING_AGENT` | `1` | Node 7 持仓入库建档 Agent；`=0` 关闭建档 LLM 调用（回滚） |
| `GOT_BOARD_OHLCV_CACHE_PATH` | `data/_replay/board_ohlcv_cache.json` | 板块 OHLCV 缓存路径（主驱动板归因与建档 Agent 读取） |
| `GOT_NODE7_RISK_STATE_PATH` | `data/got_node7/risk_state.json` | Node 7 跨日风控状态文件路径（超配 streak + 缓冲仓位） |
| `GOT_NODE7_POSITION_BUFFER` | `0.08` | Node 7 目标仓位无交易缓冲带半宽（`<=0` 关闭；0.0 目标直接穿透） |

## 7. 影子与观测

- 登记唯一真源：`src/got/shadow_registry.py`；机器检查：`scripts/check_shadow_registry.py --fail-on-expired`。
- 当前生效 gate 影子：`GOT_HOLDINGS_LLM_REVIEW_SHADOW`（15–20 新鲜日对比触发后回撤规避与误杀率，缺省 1）。
- 当前 trace：`GOT_THEME_LEDGER`（`theme_ledger.json` / `theme_watch_shadow`）、`GOT_ATTENTION_SHADOW`、`GOT_ANTIBIAS_SHADOW`、`GOT_AUDIT_ENABLED`、`GOT_NODE4_V3_DUAL_SHADOW`（`node4_v3_dual_shadow.json` / `node4_v3_trace.json`）；其余条目为 off / converted。
- `reasoning.md` 末尾「🧪 影子模式观测」只渲染主题观察提醒、持仓数据供给与 Node 7 持仓 LLM 复核影子。
- 本版新增 Node 4 v3 双跑 trace（只读观测，非 gate 影子）；`GOT_NODE4_V3_ENABLED` 仍为 `off`；持仓入库建档 Agent 为生产链路（受 `GOT_HOLDINGS_ONBOARDING_AGENT` 开关控制），非影子模式。
