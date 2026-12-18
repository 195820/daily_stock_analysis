# 2026-12-17 GOT 运行复盘与改进意见稿（合规修订版）

* **状态**：已实施（2026-12-17；P0/P1/P2 已落地，验证见 ../verification.md）
* **日期：** 2026-12-17
* **原稿状态：** 合规修订版（P0 可直接派工；P1 需回放与影子治理；新策略提案仅作预注册，不直接上线）
* **核验基线：** 本地 `main` 工作区源码 + `data/got_daily/20261217/` 归档；严格遵循 `docs/AGENTS.md` 与 `docs/got/RESEARCH_REDLINES_AND_ASSETS.md` 研究红线。
* **总体定性：** 12-17 是近期 **链路与 Step 5 完整度最好** 的一次实盘输出（Batch A/B 核心修复生效，49 个送审板块无截断完跑，持仓影子正常触发）。同时需客观注明：当日归档仍存在 `bar_complete=false`、`data_quality.news=partial`、`net_preflight.all_ok=false`（`eastmoney_push2` 与 `xueqiu_status` 异常）及 `git_commit=unknown`。

---

## 一、12-17 运行验收与门控总账

### 1. Batch A/B 修复验收对账（对比 12-16）

| 模块 | 12-16 归档事实 | 12-17 归档事实 | 验收判定 |
| :--- | :--- | :--- | :--- |
| **采集层（新浪 + 腾讯补漏）** | `14:10:11` 晚采（`late_capture=true`），`rows=5580` | `13:30:01` 正常采（缺省 `late_capture`），`rows=5581`，`supplement_codes=['689009']` | **已恢复**（跨日对比需注明时点差异） |
| **Node 2 / D2 `派发占比`** | 70/339 板块 `NA`；`候选宇宙 0` | 95/95 候选全数值（`0` 个 `NA`）；`候选宇宙 141` | **已恢复** |
| **Node 3 相位与语义卡** | `确认 0`；`净流:Z` 0/80 可见 | `确认 41`、`history_rows_max=2`（`2026-12-16`）；`净流:Z` 恢复显示 | **已恢复** |
| **Node 4 发酵簇门禁** | 20 簇（16 中 / 2 正 / 2 负）；16 条 `ferment:neutral` 进 `intels` | 无 `dormant` 发酵簇唤醒（5 个唤醒均为 `capital_confirming`）；20 簇中仍有 2 个 `ferment:positive`（半导体、机器人概念）进入证据 | **已收敛** |
| **Node 6 Step 5 核验** | `max_tokens=1800` 截断失败 | `verify.status=ok`、`llm_status=ok`，49 个送审 verdict 齐全 | **已恢复** |
| **Lead-Lag 口径** | 2 个 `price_ahead_priced_in`（国防军工、黄金概念） | `price_ahead_priced_in=0`（黄金为 `capital_first_confirm`，国防军工为 `unclear`） | **已消除** |
| **Node 7 持仓与对账** | `002311` 重复两条 `executed`；影子 `0` 只 | 无 `pending` 待回填；`002009` 触发 `alert` 后影子复核 `1` 只（`HOLD → REDUCE`） | **已恢复**（单样本暂不作为 Prompt 有效性证明） |

### 2. 门控算术精确对账

* **Node 6 孔径 `95`**：`score=85` 共 `40` 个（`actionable 26` + `watch 8` + `caution 6`）+ `score=80` 共 `9` 个（`watch 7` + `caution 2`）+ `score=60` 持仓 `10` 个（`watch`）+ `score=55` 高潮 `17` 个（`caution`）+ `score=50` 冰点拦截 `19` 个（`caution`）= **`95`**。
* **Step 5 送审 `49`**：`40 + 9 = 49`（`resonance_confirm 26` + `insufficient_evidence_watch 15` + `logic_divergence_downgrade 8`）；未送审 `46` 个（`10 持仓 + 17 高潮 + 19 冰点`）。
* **314 词表闭合校验**：`excluded=277` 扣除 `48` 个 `not_in_314_vocab` 后为 `229` 个；因 `10` 个持仓板块同时出现在 `intels (watch)` 与 `excluded`（双计重叠），精确闭合算式为：
  $$
  95 + (277 - 48) - 10 = 314
  $$

---

## 二、P0 确定性缺陷派工单（立刻可修）

### P0-1 · `ice_point` 成交额时点混算缺陷与反事实回放

* **严重度定级**：指标/研究口径 **P0**；当日交易影响 **P1**（当日买入预算为 `¥0`，未改变实盘下单）。
* **核实事实**：
  * `defensive_supply.json -> macro` 中 `ice_point` 规则为 `above_ma20_ratio <= 0.30 AND amount_pct60 <= 0.30`（`src/got/node2/defensive_supply.py:1531-1536`）。12-17 实测 `above_ma20_ratio=0.2623`、`amount_pct60=0.0508`（`yesterday_limit_up_premium=+0.014526`，非触发项）。
  * **已确认的工程缺陷**：`defensive_supply.py:1508-1518` 将 13:30 采集的 `total_morning_amount`（`1.0137` 万亿）直接与**历史完整收盘日成交额**混算 60 日分位。
  * **暂不做反事实定论**：12-17 当日市场本身存在“A股成交额不足 1.4 万亿元”的低量背景，12-17 的 `ice_point` 在修正口径后是否翻转，须以离线回放结果为准。
  * **影响边界**：当前直接挡掉 `19` 个 `probing` 板块；若 `ice_point=false`，受 `step5_probing_cap=12` 限制，最多新增 `12` 个送审（其余 `7` 个被 cap 截断）。
* **数据前置与回退契约**：
  1. **历史同时点序列前置**：本地 `data/intraday_1330/` 仅有 `12-10 / 12-16 / 12-17` 三个快照，`bootstrap_v7_panel` 为完整日数据。若构建 60 日 13:30 同时点成交额基准，须将 **从 `data/_intraday_30m/` 重建历史 13:30 序列** 列为硬前置。
  2. **显式滞后回退口径**：若在无历史同时点序列时改用“前 59 个完整收盘日”计算，须在元数据中显式标注 `amount_pct60_basis="completed_days_lagged"`（明确告知当日未计入、指标退化为 T-1 滞后口径），并同步核查 `above_ma20_ratio` 使用盘中收盘价的潜在偏差。**不靠“普涨/高温互斥”补丁掩盖口径缺陷。**
* **验收标准**：离线回放必须输出对比表——记录 12-17 原始 `amount_pct60`（`0.0508`）、修正后数值、`above_ma20_ratio`，以及 `ice_point` 是否翻转。

### P0-2 · Node 4 → Node 6 负面告警三段联修（消除语义冲突）

* **核实根因**：`neg:20261217:8f47cc58e6` 为 `003008 开普检测` 的公告（精确原标题：`开普检测:关于公司部分大股东、董事减持计划期限届满未减持公司股份的公告`），字段为 `alert_scope=leader_spillover`、`impact_scope=company`、`spillover_reason=cluster_3plus`，却携带该股 **7 个 314 板块**（`880446/880520/880583/880730/880759/880904/880964`）进入 Node 6 硬删并穿透命中持仓 `002009`。
* **统一且无冲突的三段联修方案**：
  1. **入口层剥离否定短语（`src/got/node4/announcements.py:106-115` `_match_negative_type`）**：
     * 在标题解析入口处从源头阻断事件构造（避免假事件落入台账）：先匹配并**剥离**固定否定短语（如 `(?:股份)?(?:减持计划)?(?:实施)?(?:期限|时间)?届满(?:暨)?未减持(?:公司)?(?:股份)?`、`提前终止(?:股份)?减持(?:计划)?`、`取消(?:股份)?减持(?:计划)?`）；
     * 仅对**剥离后的残余文本**检查主动减持词（`拟减持`、`继续减持`、`减持计划`、`减持股份`）：残余命中则保留为 `major_reduction`，残余未命中则豁免。
  2. **集群外溢单板收敛（`src/got/node4/negative.py:435-436, 453-459`）**：
     * 当某板块（如 `880446`）因同板块 3 条公司级负面触发 `cluster_3plus` 时，**仅写入触发集群的该 1 个板块代码**，严禁把个股其余 6 个关联板块一并广播。
  3. **硬排除与软提示分流（`src/got/node6/v5_defensive.py:523-544`）**：
     * **板块硬排除（`excluded`）**：严格限定为 **`impact_scope == "sector"` 且 `alert_scope == "sector_wide"`**（对齐 `:514-520` AI 行分支）。
     * **公司级集群外溢（`impact_scope == "company"` + `alert_scope == "leader_spillover"`）**：不再触发板块硬排除，降级为触发板块的 **软 `caution` / 证据行提示**；对个股本身仍走 `holding_direct`。
     * **旧 fixture 兼容**：缺失 `impact_scope` 字段时，仅 `alert_scope == "sector_wide"` 推断为 `"sector"`，其余一律按 `"company"` 处理。
* **必备回归单测**：
  * 公告正反例 4 条：精确原标题（豁免）、`期限届满未减持及后续拟减持`（保留）、`取消减持计划`（豁免）、`大股东减持计划预披露`（保留）；
  * 作用域与兼容 4 条：更新 `tests/test_node4_v2_wiring.py::test_sector_wide_and_leader_spillover_consumed` fixture；验证 `company + leader_spillover` 不硬删、`sector + sector_wide` 照常硬删、`holding_direct` 仅限本股、`003008` 不扩散至 7 板且不穿透 `002009`。

---

## 三、P1 治理与数据质量改造（需回放/契约校验）

### P1-A · 持仓主驱动板（`primary_board_code`）与 `Phase2Inputs` 隔离扩展

* **事实校准**：`002009 天奇股份` 按 12-17 PIT 反查出 **16 个板块**，**已包含 `880703 人形机器人`**（进入主 95 孔，被判 `caution / score=85 / logic_divergence_downgrade`）；`holdings_intel` 的 10 个只是主池未收录的“持仓专属板”。真实痛点是：① 对全部 16 个 `board_codes` 平权 `OR` 联动；② `node7/holdings_review.py:935-949` 的 `_build_shadow_prompt` 仅喂入 `decision.reason` 与第一个告警板名（当日取到 `工程机械`），缺少主板热度与资金卡。
* **落地规范与契约边界**：
  1. **Schema 基数定死与迁移**：`holding_thesis_snapshots` 新增单主键 **`primary_board_code`** + 可选 JSON 列 **`secondary_driver_codes`**（同步改造 `portfolio_decision.py:574-590` 写入）；补齐旧行按别名归一化回填与回滚读开关。
  2. **缺省安全态**：无 `open thesis` 且无人工覆写时，**严禁**抓取第一个告警板块；统一置为 `primary_board_code = None`（标记 `unknown_primary`），仅作展示提示，**不触发 L2 板块级硬告警**。
  3. **多窗口归因 + PIT 回放**：存量持仓自动归因采用 **20 日 / 60 日双窗口联合** + 漂移检测 + 人工覆写，须先经 PIT 历史回放验证命中率。
  4. **三级告警软升级**：L1 个股直连（最高权重）；L2 主驱动板（退潮/拥挤背离/`sector` 级利空升级告警）；L3 辅板块（单辅板仅降权提示，**多辅板共振退潮或主驱动切换时允许升级**）。
  5. **严守 `Phase2Inputs` 隔离**：先修完 P0-2，再于 `node7/adapter.py:66-100` 显式扩展只读输入字段（如 `holding_board_cards`）以保持 `holdings_review.py` 纯函数可测试；影子 Prompt 严格维持 **`audit-only`**；新增开关须按 `docs/AGENTS.md` 登记至 `src/got/shadow_registry.py`。

### P1-B · Node 4 台账数据质量与买端公告纯函数注入

1. **Node 4 Ledger / Pull 读写双端软打标（原 P0-3 降级为 P1 数据质量）**：
   * 核实噪音（`投资避雷针 / 午评 / 收评 / 股市午报 / 14点快评` 及程序性问询回复）位于 `news.json` 的 `fermenting_clusters.titles`、`board_ledger_evidence` 与 Node 6 时间线（`theme_ledger.json` 的 `observations` 干净）。
   * 不粗暴删行，改在 `node4/ledger.py`（写入）与 `node4/pull.py`（读取）双端增加软标记 `macro_digest`：仅在 `fermenting_clusters` 唤醒与板块正向催化抽取中降权排除，保留归档事实；读取端即时过滤可立即屏蔽过去 30 天已入库的旧噪音。
2. **买端公告硬否决保持 `selector.py` 纯函数契约**：
   * `src/got/node7/selector.py:1-8, 97-113` 严格定义为无 IO 纯函数，**严禁直接调用 `announcements.py`**。
   * 改为由 `node7/adapter.py` 或上游复用 P0-2 净化后的公告证据预计算 `blocked_symbols`，作为显式只读字段并入 `Phase2Inputs` 传入 `selector.py`。

---

## 四、P2 纯展示与文档治理修复

1. **Node 3 影子 `0/0` 分键判空与 `intel[:8]` 标注**：
   * 根因：`002009` 无 `open thesis` → `sector_wishes=[]` → `_build_holdings_flow_index` 返回 `None`（`capital_analysis.py:746-752`）→ alerts 被写入同一键 `evidence.holdings_flow_index`（`:630-634`）→ `archive.py:878-883` 渲染 `0/0`。
   * 修法：将 `alerts` 与 `holdings_flow_index` 分键，无 `wishes` 时显式渲染 `无持仓诉求 / open thesis 缺失`；为 `archive.py:898-901` 的固定 `intel[:8]` 补充 `展示 8/10` 标注或放宽上限。
2. **Node 7 满仓只读观察池（Track 1 纯展示）**：
   * 修正 `buy_budget=¥0` 时误导性的 `无可买候选（可买板块 26 个）` 文案；新增独立只读输出字段 `frozen_buy_watchlist`（**严禁写入 `allocation`、`trade_plans` 或可执行通知**）。影子 LLM 继续严格维持 `audit-only`。
3. **字段与文本杂项**：
   * `880505 稀缺资源` 实际为 `sector.json.features` 的 `lane_hint='ambush'`；`24/26` 个 `actionable` 的 Node 2 `lane_hint=exhausted`；
   * `commodity=degraded` 归档可确认，暂记为待查事实（不作无日志支撑的原因推断）；
   * 去重 `002009` 在“持仓处置”与“风险提示”中重复打印的长告警文案；
   * 严禁在仓库根目录留存未跟踪审查稿（根目录仅保留 `README.md / CLAUDE.md / SKILL.md`），本稿归档至 `docs/got/plans/` 并同步索引。

---

## 五、预注册策略提案（冻结：严守 $\ge 60$ 日新鲜窗口红线，不直接上线）

### 1. Node 7 现状客观基线与兼容契约

* **客观基线**：`holdings_review.py:337-349` 已实现 `stop_loss`、`time_stop`、`drift_timeout`、`watch_reduce`、`sector_decay_reduce`、`catalyst_stale_reduce` 与 `alert → HOLD + 冻结加仓`；`risk.py:40-46, 369-404, 494-545` 已实现持续超配降仓（`OVERWEIGHT_STREAK_DAYS=3`，每日 `10%`，累计上限 `30%`；12-17 未降仓因 `risk_state.json` 显示 `streak=1` 未达阈值）。真正缺口收窄为：**浮盈回撤利润保护、单票极端超配第 1–2 日处置、以及多 `actionable` 收敛优先级**。
* **未来演进兼容契约**：
  * 保持 `HoldingDecision.action` 仅含 `HOLD / REDUCE / EXIT` 三态，不新增 `REDUCE_PROFIT / REDUCE_RISK`，通过 `reason_code`（如 `profit_trail`、`overweight_single_stock`）区分语义；
  * 继续复用 `decision_plan.py:188-189, 260` 既有的 `lane == holding_exit → execution_mode=immediate` 映射。
* **治理红线**：浮盈止盈阈值、单票早期超配降仓、多 `actionable` 分层排序（Tier A/B）均属新策略参数/自动行为变更，**禁止凭 12-17 单日样本直接上线**；须在 `2026-11-09` 后满 $\ge 60$ 个新鲜交易日窗口（严禁触碰已消耗的 `2026-01-01..2026-11-09` OOS）并经离线回放与影子登记后方可评估转正。

### 2. 「核心大概念 vs 细分延伸」正交归因对照组（预注册）

* **12-17 观察背景**：当日市场资金宽度 `20.91%`、两融净额 `-169.08亿`、北向 `-156.27亿`（深股通 `-48.33亿` + 沪股通 `-107.94亿`）、机构态度 `+0.0151`，Step 5 放行 `26` 个 `actionable`（其中 `15` 个无 `事件:`、`9` 个既无 `事件:` 也无 `Z=`）。
* **消除事后选择偏差**：12-17 的 `机器人概念`（`score=60` holdings bypass）、`减速器`（`climax`）、`人形机器人`（Step 5 降级 `caution`）与延伸组（`score=85`）不在同一入池标准下，**不可用事后结果直接反推分组**。
* **预注册归因口径**：
  * **事前固定分类**：在每日 `actionable` 生成前，按静态代码规则预先固定 `core_boards`（核心大概念/主行业）与 `extension_boards`（细分材料/部件子概念），**仅在同入池前提（如均进入 Step 5 送审池）下对比**；
  * **统一收益口径**：复用 `13:35–13:45` VWAP 成交价代理、扣除双边交易成本，统计 T+1 / T+3 / T+5 超额收益；严守 $\ge 60$ 日新鲜窗口红线，不以单日样本调参。

---

## 六、执行优先级总览

| 分级 | 任务项 | 性质与治理门槛 | 核心涉及文件 |
| :--- | :--- | :--- | :--- |
| **P0-1** | `ice_point` 成交额基准修复 + 12-17 反事实回放 | 工程口径 Bugfix（含 30m 重建 13:30 序列前置） | `src/got/node2/defensive_supply.py` |
| **P0-2** | 负面告警三段联修（剥离否定短语 + 集群单板收敛 + `impact_scope` 硬/软分流） | 确定性阻断 Bugfix（同步更新 `test_node4_v2_wiring.py` fixture） | `src/got/node4/announcements.py`、`negative.py`、`src/got/node6/v5_defensive.py` |
| **P1-A** | 持仓 `primary_board_code` Schema / 回填 / `Phase2Inputs` 扩展 / 影子三栏 Prompt | 行为变更（需 PIT 离线回放 + `shadow_registry.py` 登记） | `holding_thesis_snapshots`、`node7/adapter.py`、`holdings_review.py` |
| **P1-B** | Node 4 Ledger/Pull 读写双端 `macro_digest` 软过滤 + `blocked_symbols` 经 `adapter` 注入 `selector` | 数据质量与纯函数风控补盲（不破 `selector.py` 无 IO 契约） | `src/got/node4/ledger.py`、`pull.py`、`src/got/node7/adapter.py`、`selector.py` |
| **P2** | Node 3 影子 `0/0` 分键展示、`intel[:8]` 标注、满仓只读 `frozen_buy_watchlist` 与文档归位 | 纯展示与文档治理 | `src/got/nodes/capital_analysis.py`、`src/got/archive.py`、`src/got/node7/` |
| **预注册** | 浮盈移动止盈 / 单票早期超配 / 多 `actionable` 排序 / 「核心 vs 延伸」正交归因 | 新策略参数（冻结，严守 11-09 后 $\ge 60$ 日新鲜窗口红线） | `docs/got/plans/` 独立预注册文档 |

---

## 七、2026-12-17 实施与验证记录（合规事实校准）

本节回写落地后事实与验证读数；一至六节保留原复盘与派工基线。验证汇总见 [`../verification.md`](../verification.md)。

- **P0-1**：`src/got/node2/defensive_supply.py` 宏观现输出 `amount_pct60_basis`（`intraday_1330_same_time` / `completed_days_lagged` / `missing`）、`amount_pct60_days`、窗口起止说明与 `above_ma20_ratio_basis`；collector/build 脚本传入同时点历史 `amount_1330_history`；新增 `src/got/node2/amount_history.py` 从 `data/_intraday_30m/YYYY-MM.parquet` 中 ≤13:30 bars、`data/intraday_1330/*.parquet` 快照与 `data/_replay/v7_panel.parquet` bootstrap 重建 13:30 成交额总额（优先级 快照 > 30m > bootstrap；v7_panel 同为 13:30 同时点口径，供 ECS 无 `_intraday_30m` 时补足历史；fail-open 并记录 `sources` / `overlap_latest` / `coverage_note`，12-10 30m 1.2671T vs 快照 1.2948T ratio=1.0219 属覆盖差异非市场放量）。ECS 实测 v7_panel 仅含 `morning_amount`（无 `n_bars`/`amount`，390,305 行），与 4 张快照（12-11/15/16/17）合并为 **60 个可用同日点、非连续 60 交易日**（11-10..12-10 缺档）。`scripts/replay_ice_point_basis.py --as-of 2026-12-17`：原始 `amount_pct60=0.0508` → 修正 `0.1356`（basis=`intraday_1330_same_time`，60 日；30m 库止于 2026-12-10，快照 12-10/12-16/12-17，缺失归档日 12-11/12-15）；`completed_days_lagged` 回退为 0.0508；`above_ma20_ratio` 原始 0.2623 → 重算 0.2582（可用面板/快照日期）；`ice_point` true → true（`flipped=false`）。**前提校准**：`v7_panel.parquet` 的 `morning_amount` 为 13:30 同时点口径（`n_bars=5`，11-09 求和等于 30m ≤13:30 求和），非全日成交额；原 0.0508 源于陈旧/缺档的 60 日窗口组成，不将“全日与 13:30 混算”作为根因，也不声称 `ice_point` 翻转。
- **P0-2**：`announcements.py` 先剥离否定短语再匹配主动减持词（`拟减持` / `继续减持` / `减持计划` / `减持股份`），精确原标题开普检测豁免；`negative.py` 的 `cluster_3plus` 仅写入触发板块；`v5_defensive.py` 板块硬排除严格限定 `impact_scope=sector` 且 `alert_scope=sector_wide`（缺失 `impact_scope` 仅 `sector_wide` 推断为 sector，其余 company；非法值按 company），`company + leader_spillover` 降级软 caution，`holding_direct` 仅限本股。
- **P1-A**：`holding_thesis_snapshots` 新增 `primary_board_code` 与 `secondary_driver_codes`（JSON 文本），幂等 SQLite 迁移 + 别名归一化回填（未解析保持 NULL，人工非空保留）；只读回滚 `GOT_HOLDING_PRIMARY_BOARD_READ` 缺省 1（`=0` 返回 `unknown_primary`，无 L2 硬告警）。`node7/primary_board.py` 实现 20 日/60 日分位归因、漂移阈值 0.15 与人工覆写；`Phase2Inputs` 新增 `holding_board_cards` / `blocked_symbols`；`holdings_review.py` 按 L1 本股直连 > L2 主驱动板（fading/crowded/sector_negative）> L3 辅板（单辅板仅提示，≥2 共振或主驱动切换升级）判定，`unknown_primary` 不由告警板块推断；`HoldingDecision` 携带主/辅板字段，买入条目写入主驱动板代码；影子 Prompt 增加仅审计三列（主驱动板/热度/资金证据）；既有 `GOT_HOLDINGS_LLM_REVIEW_SHADOW` 登记说明更新，无新影子键。板块缓存止于 2026-11-09，4 个 PIT 日期（12-07/09/10/17）滞后 28–38 天 > 10 天策略上限 → `unknown_primary`/`method=stale_metrics`（coverage 0.0，`attribution_basis=stale_cache`）；`preview_primary_board_code=880703` 仅诊断、不自动落库（ECS 实测 `board_ohlcv_cache.json` 同为 2026-11-09，线上自动归因降级，不应用陈旧双窗口结果）；`legacy_alias_hit_rate=0.0`；人工覆写须 ∈ 个股 PIT `board_codes`；本地库副本迁移已验（20 行/18 回填），真实库未改。
- **P1-B**：Node 4 ledger/pull 对 `投资避雷针` / `午评` / `收评` / `股市午报` / `14点快评` 及程序性问询回复持久化 `content_tag=macro_digest`（归档行保留），读端即时过滤旧未打标标题；`fermenting_clusters` / `pull` 过滤，pull 摘要输出 `macro_digest_filtered`；`NewsContext.blocked_symbols` 仅由公告流窗口 `[as_of-1, as_of]` 的净化后负面公告事件计算（不含 30 天台账旧公告），经 adapter 注入 `Phase2Inputs`，`selector.py` 保持纯函数仅按 `blocked_symbols` 过滤。
- **P2**：Node 3 alerts 不再写入 `evidence.holdings_flow_index`（保留 `holdings_capital_alerts`）；`archive.py` 无持仓诉求渲染 `无持仓诉求 / open thesis 缺失`，独立 `flow_alerts` 行，情报超 8 条显示 `展示 8/N`。Node 7 在 `buy_budget<=0` 输出只读 `frozen_buy_watchlist`（不入 `allocation` / `trade_plans` / 可执行通知），预算不足文案修正，风险提示长告警去重。归档事实：`880505 稀缺资源` `sector.json.features.lane_hint=ambush` 且 `confirmed_sectors` classification=caution/role=ambush（非 actionable）；24/26 actionable 为 `lane_hint=exhausted`（`880733 人脑工程`=None、`880688 新型工业化`=neutral）；`news.json.node4_v2_meta.feed_status.commodity=degraded` 已确认、原因未推断（待查）。
- **验证**：Node 2/3/4/6/7 + shadow + thesis 定向 pytest 合计 481 项通过；`py_compile` 通过；`scripts/check_shadow_registry.py --fail-on-expired` OK（entries=11 discovered=11）；文档死链自检通过。未执行全量测试套件。ECS 实盘前核对：pyarrow 26.0.1 可用、`_intraday_30m` 缺失但 `v7_panel` 同时点可用作 bootstrap 兜底、缓存止于 11-09 触发过期降级、`.env` 未设主驱动读取/影子键走缺省 1、DB 已备份 `/opt/dsa/data/stock_analysis.db.bak_20261217_190013`（md5 一致）、本地 shell 无 `DSA_DISABLE_ECS_SYNC=1`。