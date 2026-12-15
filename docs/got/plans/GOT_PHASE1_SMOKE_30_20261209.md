# GOT Phase 1（Node 2/3/4/6）Smoke 缺陷联合修复与 30 日账本回填实施计划

- **状态**：已实施（2026-12-09）；基于 `2026-12-09 14:48` 隔离 smoke 缺陷分析与 HEAD `1bd768d`
- **基准日期**：2026-12-09
- **适用范围**：
  - Node 2：`src/got/node2/defensive_supply.py`、`scripts/collect_intraday_1330_snapshot.py`
  - Node 3：`src/got/node3/flow_base.py`、`src/got/node3/state_machine.py`
  - Node 4：`src/got/node4/negative.py`、`src/got/node4/buckets.py`、`src/got/node4/pipeline.py`、`src/got/node4/pull.py`
  - Node 6：`src/got/node6/v5_defensive.py`、`src/got/node6/semantic_verify.py`
  - 新增离线回填工具：`scripts/backfill_node4_ledger.py`
- **明确不涉及（Out of Scope）**：
  - 本轮**不修改** Phase 2 / Node 7（`src/got/node7/`、`portfolio_decision.py`），待 Phase 1 稳定后再对齐；
  - 本轮**不调整** Level 0 新闻情感公式（观察项 4.1 仅 2 样本，继续记录）；
  - 严守“服务器端不动”，对 ECS 仅做只读拉取。

---

## 一、核心目标与执行顺序红线

本次 `2026-12-09` smoke 暴露出两个叠加问题：一是 D1–D7 契约与口径硬伤；二是“几乎全靠资金、消息面参与极低”的结构失衡（由 D4 偷用旧 v3 名称匹配资金分、D6 证据索引变瞎且死锁、`active_core` 正向消息被相位提前踢出、以及账本首日空仓四重因素叠加导致）。

**不可颠倒的执行红线**：
1. **必须先修代码（特别是 D1 港股过滤与 D6 账本去重），再跑 ECS 30 日历史新闻回填**，严禁把港股例行披露噪音和重复簇灌入本地 `node4_board_ledger`。
2. **新引入的工程阈值（如 `up_breadth > 0.25`、`climax` 方向地板等）必须在 `docs/got/verification.md` 登记**，并在首个真实 `13:30` 快照上复核读数。

---

## 二、Batch 1（P0 硬伤止血：D2 $\rightarrow$ D1 $\rightarrow$ D6）

### 2.1 D2 · 派发风险显式 NA、XDXR 股本兜底与 `vol_surge_ret_15d` 补齐
- **涉及文件**：`src/got/node2/defensive_supply.py`、`scripts/collect_intraday_1330_snapshot.py`、`src/got/node6/v5_defensive.py`
- **具体改造**：
  1. **显式 NA 语义**：`build_sector_supply_table` 中当分母流通市值 $\le 0$ 或分子关键输入（`pct_abn_turn` / `pct_neg_surge`）缺失时，`distribution_risk` 返回 `None`（严禁置 `0.0`），并新增 `distribution_risk_basis`（`observed / partial / missing`）；卡片渲染为 `派发占比:NA(缺失)`，严禁伪装成 `0%(安全)`。
  2. **本地 XDXR PIT 股本兜底**：在 `build_stock_hygiene` 中，当快照 `float_shares` 缺失（如 Sina 回退）时，读取本地 `data/_replay/v6_xdxr_events.json` 按当日 PIT 补齐流通股本，现算 `float_mv = float_shares * close` 与 `turnover = morning_volume / float_shares`；未覆盖标的（如北交所 920）显式保持 `None`。
  3. **补齐分子列**：将 `vol_surge_ret_15d` 加入 `collect_intraday_1330_snapshot.py` 的 `BOOTSTRAP_COLUMNS`，并在 `prepare_panel` 派生 `neg_vol_surge_ret_15d`；当日行缺失时按 NA 处理，不静默前向填充冒充当日值。

### 2.2 D1 · 封堵港股单票减持误升格板块利空与 Node 6 二道防线
- **涉及文件**：`src/got/node4/negative.py`、`src/got/node4/buckets.py`、`src/got/node4/pipeline.py`、`src/got/node6/v5_defensive.py`
- **具体改造**：
  1. **删除空码误升格分支**：在 `classify_negative_alerts` 中删除 `not stock_code` 直接判 `sector_wide` 的 `or` 条件——缺个股码是数据缺失，不是板块级利空证据。
  2. **显式 `impact_scope` 与默认轻路径**：要求负面桶 LLM 显式输出 `impact_scope` $\in \{\text{sector}, \text{company}\}$，缺失或非法值默认按 `company` 处理；个股事件通过本地供数表按 `stock_name` 反查 `stock_code` 后，统一走 `holding_direct` / `leader_spillover`（Top3 或权重 $\ge 10\%$ 或同板 $\ge 3$ 只）/ 账本。
  3. **拆解 `"industry"` 兜底漏洞**：将泛化的 `"industry"` 移出 `_SECTOR_WIDE_EVENT_TYPES`（或与 `pipeline.py:240` 的默认类型标注彻底解耦）。
  4. **港股例行权益披露入口过滤**：在负面桶候选入口过滤 URL 含 `/stock/hkstock/` 且标题命中“减持…万股 / 每股作价”等例行权益披露的条目，直接落账本不进板块级硬删候选。
  5. **Node 6 纵深防御**：`v5_defensive.py` 的 `_negative_reasons` 显式校验 `alert_scope`，仅对 `sector_wide` 及 `leader_spillover`（且 `confidence >= 0.70`）执行硬删除。

### 2.3 D6 · 重做 Step 5 证据闭包（资金 ID 护栏 + 富索引 + 空索引 Fail-Closed）
- **涉及文件**：`src/got/node6/v5_defensive.py`、`src/got/node6/semantic_verify.py`、`src/got/node4/pull.py`
- **具体改造**：
  1. **签发资金证据 ID 并设防放水护栏**：为入池板块签发 `cap:{board_code}`（内容取资金相位、宽度、份额迁徙摘要）并注册进证据索引。代码校验与 Prompt 同时锁死：
     - **`confirming` 板块**：允许纯凭本板块 `cap:{code}` 达成 `resonance_confirm`（解开无新闻强资金板死锁）；
     - **`probing` 与 `dormant(已唤醒)` 板块**：**必须同时引用本板块的合法新闻/账本 ID** 才可 `resonance_confirm`，仅引 `cap:{code}` 最高落 `insufficient_evidence_watch`。
  2. **富对象证据索引与去重**：传给 `build_verify_prompt` 的证据索引改为 `{id: {board_code, title, source, date, summary}}` 映射，彻底消灭 `（无标题）/（未知来源）`；同一事件的 `news:/push:/ledger:` 多前缀去重后再签发；`pull.py` 账本行按 `(board_code, cluster_id, title)` 去重。
  3. **按板块分组闭环校验**：`parse_verify_response` 与 `apply_verify_labels` 校验每个板块引用的 `evidence_ids` 必须至少有一条归属该板块，跨板块引用直接拒绝降级。
  4. **堵死空索引 Fail-Open**：当 `allowed_evidence` 为空集（如新闻源全挂）且无合法 `confirming` 资金 ID 时，强制全部降级为 `insufficient_evidence_watch`（`actionable = []`），严禁因索引为空而跳过校验。

---

## 三、Batch 2（P1 漏斗重构与口径对齐：D4 $\rightarrow$ D3 $\rightarrow$ D5 $\rightarrow$ D7）

### 3.1 D4 · 拆除 v3 `evidence_score` 评分层，拉平 `active_core` 正向消息准入
- **涉及文件**：`src/got/node6/v5_defensive.py`
- **具体改造**：
  1. **删除 v3 评分闸门**：从 `_build_core` 彻底移除 `build_evidence_package(mode="R")` 与 `evidence_score >= 0.55` 门槛（消除缺失补 `0.5` 导致的 27 板平局与同花顺名称匹配绑架 Step 5 问题）。
  2. **纯确定性分层准入（并拉平消息权）**：
     - **第一梯队（必进 Step 5）**：`confirming` 板块 $\cup$ 命中 Node 4 高置信正向 Push 或慢发酵簇的**任意非空壳板块（无论 `active_core` 还是 `dormant`，无论 Node 3 当日处于 `silent` 还是 `fading`）** $\cup$ 持仓板块；
     - **第二梯队（按上限补位）**：通过 D3 宽度/方向地板的 `active_core` `probing` 板块，按确定性排序键（`up_breadth` / `amt_share_delta_3d`）截断至可配置上限（防 Prompt 过长）。
  3. **重定义冰点规则**：冰点日不再靠抬高分数门槛，改为**仅放行 `confirming` + 高置信正向 Push/唤醒板块**进入 Step 5。
  4. **下游兼容字段**：`confirmed_sectors[]` 上的 `composite_score` / `confidence` 改由确定性规则填充（不再用缺失 `0.5` 伪造），保持 Schema 兼容。

### 3.2 D3 · 补齐 314 `board_ret` 与相位方向门禁
- **涉及文件**：`src/got/node3/flow_base.py`、`src/got/node3/state_machine.py`
- **具体改造**：
  1. **自下而上补全 314 `board_ret`**：在 `flow_base.py` 中，当 Node 2 特征缺某板块当日涨跌幅（原缺 138/314）时，直接基于 314 PIT 成分股与全市场当日行情现算健康成分股等权/中位涨跌幅兜底。
  2. **`probing` 方向地板**：在 `amt_share_delta_3d > 0 and amt_share_pct_60d < 0.70` 基础上，增加 `up_breadth > 0.25` 或板块收益不弱于大盘（剔除 0% 上涨板块）。
  3. **`climax` 方向条件**：增加 `board_ret > 0` 或 `up_breadth >= 0.50` 才判 `climax`；份额高企但价格/宽度走弱的放量杀跌板归入 `fading` 并附派发语义标签。
  4. **价格缺失禁标 `aligned`**：`board_ret` 缺失时 `pv_confirm_tag` 输出 `missing_price`，禁止在无价格项时成立 `confirming`。

### 3.3 D5 & D7 · 卡片单一事实源与历史基座透明化
- **D5（`v5_defensive.py`）**：`_semantic_card` 强制用 314 定稿 tier 覆写供数卡片首段 `状态:<tier>`；对定稿 `dormant` 且被 Node 4 唤醒的板块标注 `状态:dormant(已唤醒)`，消除 13 张假 `dormant` 卡误导 LLM。
- **D7（`node3/flow_base.py`、`state_machine.py`）**：`load_board_state_history` 返回实际历史行数与最近基期；历史 $< 3$ 行时语义卡改写 `较 {date}`（不写“3 日”），单行历史标记 `basis = "single_point"`；检测到跨月窗口空洞时在归档 meta 显式打标。

---

## 四、Step 2 · ECS 30 日原始新闻只读拉取与账本离线回填

**执行前提**：Batch 1（D1/D6）已合并通过单测，确保港股过滤与账本去重已生效。

1. **只读拉取 ECS 原始新闻（不碰生产、不覆盖本地库）**：
   - 从 ECS 只读备份近 30 个自然日的原始新闻表到本地临时文件 `data/_staging/ecs_raw_news.db`（严禁覆盖本地 `data/stock_analysis.db`）；
   - 顺手核查 ECS 上 `13:15` PIT 归档与 `13:30` 盘中快照（`dsa-pit-tdx.timer` / `dsa-intraday-1330.timer`），若存在 `12-08` / `12-09` 正式快照则一并只读拷回本地，顺带缓解 D7 基座空洞。
2. **新建离线转化脚本 `scripts/backfill_node4_ledger.py`**：
   - 支持 `--source-db data/_staging/ecs_raw_news.db --days 30 --dry-run`；
   - 按原始采集/发布日期（`biz_date`）**逐日分组**送入修好 D1/D6 的 Node 4 v2.0 抽取管线（去重 + 港股过滤 $\rightarrow$ 314 词表四桶抽取 $\rightarrow$ 负面门禁 $\rightarrow$ 写入本地 `node4_board_ledger`）；
   - **保留真实历史日期**落库，跳过日历刷新与生产归档副作用，并在元数据显式标注 `origin="ecs_raw_backfill"`（服务前瞻潜伏记忆，严禁用于无前视偏差的历史回测）。

---

## 五、Step 3 · 验收门禁与运维安全红线

### 5.1 定向单测与 12-09 Smoke 重放对照
1. **D1/D2/D6 回归**：
   - 12-09 中原证券港股事件回归 $\rightarrow$ `suppressed_to_ledger`，880472 不再硬删；3 条港股披露全过滤；
   - Sina-only / 缺 `vol_surge_ret_15d` 输入 $\rightarrow$ `distribution_risk=None`，卡片为 `NA(缺失)`；
   - 无新闻 `confirming` 板引 `cap:{code}` 可过审；`probing` 仅引 `cap:{code}` 落观察；空索引强制 `actionable=0`；跨板块引用被拒；Prompt 证据索引出现真实标题/来源。
2. **D3/D4/D5/D7 回归**：
   - 12-09 重放：10 个 0% 宽度 `probing` 出池、16 个负收益 `climax` 改判；保险/家居不再进 Step 5；假 `dormant` 卡从 14 张降为 1 张（种植业 `dormant(已唤醒)`）；单行历史卡片写 `较 2026-11-09`。
3. **满账本对照验收**：
   - 跑完 `backfill_node4_ledger.py --days 30` 后，隔离重放一次 `2026-12-09`，对比“空账本 vs 30 天满账本”下的 Pull 命中板块数、Step 5 消息覆盖率与 LLM 发酵推演质量。

### 5.2 真实 `13:30` 快照复核与运维红线
- **真实 `13:30` 复核**：在首个真实 `13:30` 盘中快照上复核 D3 的 `climax / probing` 数量与 D6 带 `cap:` ID 的 Step 5 行为，并将本次工程阈值及首个读数登记至 `docs/got/verification.md`。
- **ECS 零误传红线**：`scripts/sync_server.py:153` **不读 `.env`**，每次本地 `git commit` 前必须在当前 Shell 显式导出：
  - Bash / Git Bash：`export DSA_DISABLE_ECS_SYNC=1`
  - PowerShell：`$env:DSA_DISABLE_ECS_SYNC="1"`