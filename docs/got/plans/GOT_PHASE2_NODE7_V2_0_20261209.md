# GOT Phase 2（Node 7）精简重构实施计划（v2.0 · 审计修订版）

- **状态**：已实施（2026-12-09）；已对齐 `main HEAD a20ef1e` 只读审计
- **基准日期**：2026-12-09
- **适用范围**：
  - 核心重写：`src/got/nodes/portfolio_decision.py`（现 6,174 行）、新建子模块 `src/got/node7/{adapter,risk,holdings_review,selector,allocator}.py`
  - 跨文件联动清理：`src/got/decision_plan.py`、`src/got/holdings_context.py`、`src/got/shadow_registry.py`、`.env.example`
  - 验收脚本修复：`scripts/run_local_daily_got.py`、`scripts/run_phase2.py`
  - 测试迁移：受影响的 26 个测试文件（约 290 个旧机制测试清理与新核心全套单测补齐）
- **上游基准**：Phase 1（`84b5287` 及后续提交，Node 2 卫生排雷底座 + Node 3 v2.0 + Node 4 v2.0 + Node 6 `v5_defensive` 唯一核心）
- **明确不涉及（Out of Scope）**：
  - 不修改 Phase 1 内部算法逻辑；
  - 不删除独立的 `stock_screener.py` 文件（仅解除 Node 7 对它的调用依赖，保留其作为独立工具）。

---

## 一、重构定位与隔离带契约（修复 B1–B5）

### 1.1 核心定位
Phase 1 仍处于新鲜交易日蓄水期，后续 Node 3/4/6 仍可能迭代。本轮 Phase 2 定位为**高隔离、低耦合、透明可控的风控执行壳（控制变量实验台）**：通过薄适配层 `src/got/node7/adapter.py` 隔绝上游内部实现，板块内仅粗选无雷、未透支的容量中军，确保前瞻追踪的盈亏直接归因于 Phase 1 的板块选择与持仓预警。

### 1.2 Phase 1 $\rightarrow$ Phase 2 五项最小隔离输入（严格对齐代码现实）

`Phase2InputAdapter` 统一从上游只读提取以下 5 项输入，Node 7 内部严禁绕过适配层直连 Node 1–5 原始字段：

| 输入项 | 真实代码来源与锚点 | 精确数据结构与消费口径 |
| :--- | :--- | :--- |
| **1. 账户总控** | `UnifiedContext`（`src/got/schemas.py:1378`） | `market_regime`（`bull / transition / bear`）、`unified.final_position_limit`（取值 `0–1`，已含消息面覆盖；**严禁**读 `node6_v5_meta["position_limit"]`） |
| **2. 持仓红灯清单** | `unified.node6_v5_meta.get("watch_alerts", [])`（`aggregator.py:198`、`v5_defensive.py:1002-1012`） | 列表结构，每只持仓一条，键名为 `code`、级别为 `alert / reduce / hold`（无告警时为 `hold` + `no_alert`）；适配层严格过滤 **`level != "hold"`** 并保留真实原因码 |
| **3. 可买板块名单** | `unified.confirmed_sectors`（`aggregator.py:157`、`v5_defensive.py:1809-1823`） | 按 `classification == "actionable"` 过滤提取 `board_code` 列表；列表为空即当日 0 新开仓。*（注：带 `soft_downgrade` 标的板块在 `v5_defensive.py:1174-1176` 已直接判为 `caution`，本轮删除 Phase 2 的 `×0.5` 不可达死分支）* |
| **4. PIT 板块成分股** | `load_tier_metadata(as_of).members`（`src/got/node2/sector_tiers.py:201-260`） | 按当日 `as_of` 加载 `board_code -> list[stock_code]` 映射 |
| **5. 个股卫生底表** | `sector_context.defensive_supply["stocks"]`（`src/got/schemas.py:563`、`defensive_supply.py:51,478`） | 每股 `is_healthy_tradeable`（非 ST/停牌、上市 $\ge 60$ 日、20 日均成交额 $\ge 1$ 亿、13:30 涨幅 $< 0.7 \times \text{limit\_pct}$、且未触发 `veto_red`）及容量排序键 **`avg_amt_20d`**。*（注：`veto_red` 判定口径为 `veto_score >= 0.80` 的极端高危尾部，2026-11-09 实测 223/5216，约占 4.3%）* |

---

## 二、全量清理清单、波及面与下游兼容投影（修复 B9）

### 2.1 下游读者最小兼容投影（防归档/推送/计划装配静默崩溃）
本轮**彻底重写内部决策逻辑，但在出口模型 `PortfolioDecision` 上保留最小兼容投影**，确保下游消费者零报错：

| 下游消费者与锚点 | 依赖字段 / 方法 | 本轮兼容保障方案 |
| :--- | :--- | :--- |
| **`archive_phase2`**（`src/got/archive.py:2133-2188`） | 访问 `unified_scoring` 与 `risk_assessment` 各字段 | 出口继续写入精简版 `risk_assessment` 与 `unified_scoring`（仅覆盖在持仓位与入选容量标，统一置 `is_ambush_entry = False`） |
| **`decision_plan.assemble`**（`src/got/decision_plan.py:160-235`） | 逐条 `try/except` 读 `unified_scoring` 与 `is_ambush_entry` | 同上，保证正常装配 `trade_plans`，不静默写出 0 条 |
| **`main.py` 推送**（`main.py:1657-1726`） | 直接读 `rotation_signals`、`crowding_warnings` | 出口固定返回空列表 `[]`，不删 Schema 属性 |
| **`intraday_confirm.py`**（`:116-125`） | 从 `unified_scoring` 取盘中候选 | 通过精简版 `unified_scoring` 无缝兼容 |
| **`narrative_agents.py`**（`:108-156`） | 导入 `PortfolioDecisionNode._all_positions` | **显式保留** `PortfolioDecisionNode._all_positions`（`portfolio_decision.py:5949`） |

### 2.2 一次性退役与跨文件同步清理清单

| 清理类别 | 具体清理项 | 同步改动点 |
| :--- | :--- | :--- |
| **埋伏链路全线清理** | `ambush_pool` 入口、P4 埋伏退出、`ambush_position_snapshots` 读写、主线/埋伏分档与分道预算（`GOT_LANE_BUDGET_ENABLED`） | 同步清理 `holdings_context.py:94-102` 的埋伏表读操作，以及 `decision_plan.py:261-278` 取消计划时写埋伏表的逻辑 |
| **旧上游残余读取** | 删除对 `mainline_endurance`、`crowded_families`、`family_suppression` 的读取与 `3b veto` 空操作残留（`:5524-5548`） | `portfolio_decision.py` |
| **外部选股解耦** | 解除 Node 7 对 `StockScreenerPipeline` 的调用与旧车道门 | `portfolio_decision.py`（保留独立 `stock_screener.py` 文件） |
| **无效胜率补丁** | 个股五维固定权重打分、五因子连乘 `sector_exposure_limits`、`_detect_rotation_opportunity`（高切低换仓）、`_check_family_crowding`、Node 7 内部板块身份 LLM 仲裁、休眠的高点回撤移动止盈（`:2918-3005`） | `portfolio_decision.py` |
| **过期/退役开关三处同删** | `GOT_SELL_SOURCE_SHADOW`、`GOT_EXPOSURE_ENFORCE`、`GOT_SIGNAL_SIZE`、以及被替代的 `GOT_HOLDINGS_VERDICT_V2`（`decision_plan.py:563` `assess_holding`） | **代码读取点 + `.env.example` + `src/got/shadow_registry.py` 三处同删**，确保 `tests/test_shadow_registry.py` 全绿 |
| **旧影子字段清理** | 清除不再被下游读取的遗留 `*_shadow` 计算分支（保留空默认占位以免破坏序列化反序列化） | `portfolio_decision.py` |

---

## 三、精简版 Phase 2（Node 7）五步流水线与既有行为处置（修复 B8）

将核心逻辑拆入 `src/got/node7/` 五个轻量模块，`portfolio_decision.py` 收敛为薄壳入口（保留 `_all_positions` 供外部导入）：

### Step 0 · 前置对账（`reconcile`，保留精简）
- 读取上一交易日 `trade_plans` 执行状态回填（非阻断）。

### Step 1 · 账户风控与真硬上限（`src/got/node7/risk.py`）
- **总仓位上限与回撤分级缩放（保留并加固）**：
  - 基础总仓位上限取 `unified.final_position_limit`；
  - **保留**既有回撤分级缩放（`portfolio_decision.py:684-724`，仅平滑缩放仓位上限，不新造“回撤熔断清零”），并**新增负权益防护**：当账户权益 $\le 0$ 或净值快照异常时，回退为无缩放并记录警告；
  - **退役组合超限强制减仓**（`:5373-5430`）：当当前总仓位高于新上限时，仅将新开仓买入预算归零（冻结新买），不强平无告警持仓。
- **体制硬止损线**：保留极简三档（`bear -5%` / `transition -7%` / `bull -10%`）。
- **真硬上限**：设定单只个股硬仓位上限（`max_single_stock_pct`）与单个板块硬仓位上限（`max_single_board_pct`）。

### Step 2 · 持仓防御：100% 确定性处置 + 局部 LLM 复核影子（`src/got/node7/holdings_review.py`）
彻底退役旧 `assess_holding`（`decision_plan.py:563`），改为**确定性规则主控 + 局部 LLM 复核纯影子**，严格遵守 `docs/AGENTS.md:42-55` 治理规范：

1. **确定性主控动作表（无模糊二选一，直接生效）**：
   - 持仓浮亏触及 Step 1 体制硬止损线 $\rightarrow$ 强制 **`EXIT`**；
   - 命中 `watch_alerts` 且 `level == "reduce"` $\rightarrow$ 强制 **`REDUCE`**（固定减半仓，按 100 股向下取整；若剩余不足 100 股则直接 `EXIT`）；
   - 命中 `watch_alerts` 且 `level == "alert"` $\rightarrow$ 保持 **`HOLD`**，记警告并冻结同股加仓；
   - 未命中红灯（`level == "hold"`） $\rightarrow$ 默认 **`HOLD`**。
2. **`holding_thesis_snapshots` 四态确定性写入**：
   - `hold` $\rightarrow$ `intact`；`alert` $\rightarrow$ `drift_watch`；`reduce / exit` 触发 $\rightarrow$ `thesis_broken`；已卖出 $\rightarrow$ `closed`。
3. **局部 LLM 复核（纯影子模式，不改实际 `allocation`）**：
   - 通过开关 `GOT_HOLDINGS_LLM_REVIEW_SHADOW=1` 控制，仅对 `level != "hold"` 且未触发硬止损的持仓调用局部 LLM 复核，落盘 `HOLD / REDUCE / EXIT` 影子建议与理由供后续前瞻审计；
   - **治理登记（四问自检写入 `src/got/shadow_registry.py`，到期日 `2027-01-31`）**：
     1. *解决什么问题*：验证 LLM 结合持仓成本与红灯证据，能否比纯规则更准确区分“假警报”与“真逻辑破坏”；
     2. *为什么现有机制不够*：确定性 `reduce` 对所有高危告警一刀切减半，缺乏对持仓浮盈安全垫与事件实质性的语义甄别；
     3. *如何验证有效*：影子期满 15–20 个新鲜交易日，对比影子建议与确定性规则在触发后 5 日的回撤规避率与误杀率；
     4. *如何回退*：置 `GOT_HOLDINGS_LLM_REVIEW_SHADOW=0` 即零侵入关闭，实际决策始终由确定性动作表兜底。

### Step 3 · 板块内纯本地粗选容量中军（`src/got/node7/selector.py`）
- 若 `actionable` 板块列表为空，或当日买入预算 $\le 0$，直接返回空列表（当日 0 新开仓）。
- 否则执行 4 步纯本地无参漏斗：
  1. 按 `board_code` 从 `load_tier_metadata(as_of).members` 取当日 PIT 成分股，剔除已持仓股票；
  2. 查 `sector_context.defensive_supply["stocks"]`，仅保留 `is_healthy_tradeable == True` 的标的（剔除 ST/停牌/次新/流动性不足/追高透支/`veto_score >= 0.80` 极端高危股）；
  3. 按 **`(-avg_amt_20d, code)`** 降序，每板块取前 **1–2 只**（板块无合格标的则跳过，绝不硬凑）；
  4. 全账户单日新开仓硬顶 `max_new_positions = 3`（多板块入选时优先每板各取第 1 只，再按顺序补位）。

### Step 4 · 极简等权配仓与计划落盘（`src/got/node7/allocator.py`）
- **买入预算**：$\max(0,\, \min(\text{目标仓位缺口},\, \text{可用现金}))$（总仓超限时自然归零）。
- **等权分配与整手裁剪**：对 Step 3 入选标的等权分配，严格受 Step 1 单股与单板块硬上限裁剪，按 A 股 **100 股整手**向下取整。
- **出口装配与归档**：生成精简版 `risk_assessment`、`unified_scoring`（`is_ambush_entry=False`）、`rotation_signals=[]`、`crowding_warnings=[]` 与规则 `summary / warnings / reasoning` $\rightarrow$ 调用 `decision_plan.assemble()` 装配 `trade_plans` $\rightarrow$ 由 `archive_phase2()` 落盘。

---

## 四、分步实施顺序与运维安全红线

| 阶段 | 核心交付物 | 预计耗时 |
| :--- | :--- | :--- |
| **Step 1 · 适配层与风控骨架** | 新建 `src/got/node7/{adapter,risk,holdings_review,selector,allocator}.py`；落实 5 项真实代码契约、回撤负权益防护与确定性持仓动作表；在 `shadow_registry.py` 登记 `GOT_HOLDINGS_LLM_REVIEW_SHADOW` | 0.5–1 天 |
| **Step 2 · 入口瘦身与跨文件清理** | 将 `portfolio_decision.py`（6,174 行）瘦身为薄壳入口（保留 `_all_positions` 与最小下游兼容投影）；同步清理 `holdings_context.py`、`decision_plan.py` 埋伏读写与 `assess_holding`；三处同删 4 个退役开关 | 1 天 |
| **Step 3 · 验收脚本修复与测试迁移** | 修复 `scripts/run_local_daily_got.py`（增 `--include-phase2`）与 `scripts/run_phase2.py`（挂 `defensive_supply` 与 `as_of`）；清理/迁移 26 个受影响测试文件（约 290 个旧测试），补齐新核心全套单测 | 1 天 |

> **高危运维红线（ECS 零误传）**：`scripts/sync_server.py:153` **不读取 `.env`**，且当前同步基准 `348d51e` 落后于 `HEAD a20ef1e`。在本地执行任何 `git commit` 之前，**必须在当前提交 Shell 中显式导出环境变量**：
> - Bash / Git Bash：`export DSA_DISABLE_ECS_SYNC=1`
> - PowerShell：`$env:DSA_DISABLE_ECS_SYNC="1"`

---

## 五、可执行验收门禁（修复 B6–B7）

1. **契约与影子登记单测**：
   - `tests/test_shadow_registry.py` 全绿（验证 4 个退役开关三处同删且 `GOT_HOLDINGS_LLM_REVIEW_SHADOW` 登记合规）；
   - 验证 `Phase2InputAdapter` 严格对齐 `confirmed_sectors`、`load_tier_metadata(as_of).members`、`node6_v5_meta["watch_alerts"]`（`level != "hold"`）、`defensive_supply["stocks"]`（`avg_amt_20d`）与 `unified.final_position_limit`。
2. **持仓防御与下游兼容单测**：
   - 验证硬止损 $\rightarrow$ `EXIT`、`reduce` $\rightarrow$ 减半取整（不足 1 手清仓）、`alert` $\rightarrow$ `HOLD + drift_watch`、`thesis` 四态准确写入；
   - 验证 `GOT_HOLDINGS_LLM_REVIEW_SHADOW=1` 仅落盘影子记录、超时/异常不改变实际 `allocation`；
   - 验证 `archive_phase2`、`decision_plan.assemble`、`main.py` 推送字段、`intraday_confirm` 与 `narrative_agents._all_positions` 全部零报错。
3. **隔离测试库端到端验收（绕开本地负权益污染）**：
   - 构造隔离的临时 SQLite 测试库（预置含 `reduce / alert / hold` 持仓 + `100,000` 可用现金），基于 `2026-11-09` 真实 `defensive_supply`（`veto_red` 约 4.3%）通过修复后的 `scripts/run_phase2.py` 跑通完整选股、等权整手配仓、`trade_plans` 非空装配与 `archive_phase2()` 落盘；
   - 在新鲜交易日通过 `scripts/run_local_daily_got.py --include-phase2` 验证 Phase 1 + Phase 2 全链路无报错。