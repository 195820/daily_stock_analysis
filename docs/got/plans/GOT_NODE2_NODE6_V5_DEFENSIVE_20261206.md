# GOT 下一阶段工程计划：Node 2 只读供数反指化 + Node 6 防御/唤醒中枢（v5-defensive）

> **文档状态**：Draft Plan (`v5-defensive`)；2026-12-06 代码落地（Stage 0–2），Stage 3 前瞻待执行
>
> **实施状态（2026-12-06）**：`src/got/node2/defensive_supply.py`、`src/got/node6/v5_defensive.py`、`scripts/{census_node2_sector_tiers,build_defensive_supply}.py` 已落；`GOT_NODE6_CORE=v5_defensive` + `GOT_NODE6_SHADOW=1`（缺省）只写 `shadow_node6_v5_defensive.json`，默认 v2 零侵入；`GOT_NODE6_SHADOW=0` 才生效。Stage 0 零标签普查结果见脚本输出 `data/_replay/node2_sector_tier_census_120d.json`（data 产物，不入库；120 日含 2026 Locked OOS，仅工程容量计数，不作收益验证/调参）；Stage 3 需 fresh ≥15–20 个真实交易日，不在 2026 OOS 上调参；当前缺口：`data/_replay/v7_panel.parquet` 与 `data/_intraday_30m/` 均截止 **2026-11-09**，且无每日 PIT `block_gn.dat` 归档/13:30 全市场采集器，因此不能直接把 stale 面板当前瞻样本。
>
> **创建日期**：2026-12-06
>
> **前置约束**：`docs/got/RESEARCH_REDLINES_AND_ASSETS.md`
>
> **运行边界**：全程影子旁路（`GOT_NODE6_CORE=v5_defensive` + `GOT_NODE6_SHADOW=1`），默认生产 `v2` 严格零侵入

---

## 0. 立项背景与核心定位

本计划严格承接 `docs/got/RESEARCH_REDLINES_AND_ASSETS.md` 的封存红线：**彻底停止纯量价进攻选股与窄孔径召回研发，严禁在已耗尽的 2026 OOS（`2026-01-01 ~ 2026-11-09`）上调参或重跑收益寻优**。

在等待新的硬资金数据源（60 日同花顺个股净额 / 两融日度明细 / 龙虎榜机构净买）到位期间，先将 **Node 2 的“全量清洗 + 成分股反推板块去雷 + 冷门默认休眠”** 与 **Node 6 的“持仓防雷旁路 + Node 4 强催化唤醒 + 资金状态消费 + 去配额收口”** 落地为影子旁路，优先把已验证的防御与防雷价值转化为实盘可用能力。

---

## 1. 架构总览与硬红线

```text
[Node 2 全量清洗与反推供数（零选股、零 K30 截断）]
  ├── 个股层：流动性硬门 + 追高封板剔除 + 三维尾部排雷分（vol_20d / abn_turn / 30m派发）
  ├── 板块三分类：veto_shell（硬删空壳） | dormant（默认休眠冷门） | active_core（常规活跃池）
  ├── 板块软反指：底层派发密度（PIT市值加权） + 离散盘面语义状态卡（1行/板）
  └── 环境宽度：13:30 全市场只读温度（仅作上下文，禁止直连自动仓位开关）
                              │
                              ▼
[Node 6 防御/唤醒与证据收口中枢（GOT_NODE6_CORE=v5_defensive，影子运行）]
  ├── 旁路 A（最高优先级）：持仓/自选监控 watch ──► 穿透休眠规则，直连个股三维红灯 + 板块派发 + Node 4 利空
  ├── 旁路 B（冷门唤醒）：Node 4 全量白名单 relations-only ──► 仅高置信实质正向催化唤醒非空壳 dormant 板块
  ├── 主池筛选（active_core ∪ 唤醒板块）：
  │     1. 硬删除：仅 veto_shell + Node 4 实质 negative_catalyst（废除 composite<40 / ma60高位硬杀）
  │     2. 资金消费：Node 3 升级为「流向(flow_ratio/per_stock) + 水位(20d Z) + 状态(连流/背离)」
  │     3. 软降权：底层派发高危 / 极高成交占比+资金Z转负 ──► 打标下沉 Node 7 降仓，不硬删
  │     4. 小池 LLM 核验：仅对入围候选，喂「1行盘面语义卡 + 事件/资金」查高位兑现与逻辑背离
  └── 去配额收口：保留 family_cap=2；废除 top_n=12 凑数与 coverage_floor=0.60；冰点允许 0 actionable
```

### 全程不可突破的四条红线
1. **禁止收益回测调参**：本计划中“成交额 $\ge 1$ 亿、健康成分股 $\ge 3$ 只、底部 $30\%$ 冷门休眠”均为工程流动性与容量常识，**只做无标签的分布盘点**（统计每日各分层板块数量），严禁拿 2026 OOS 收益率网格搜索阈值。
2. **严防反指方向做反**：禁止拿 `ma60_bias` 高位或板块成分股 `vol_20d` 均值硬杀板块（会误杀主升浪龙头）；板块硬删仅限空壳/数据异常与实质利空，派发与拥挤仅作软降权。
3. **只增不删，生产 `v2` 零侵入**：不删除 `PRE_RANK_K`、`shortlist_rank` 等任何 `v2` 默认路径符号；新流程全程通过开关 `GOT_NODE6_CORE=v5_defensive` 与 `GOT_NODE6_SHADOW=1` 写旁路产物。
4. **战略放弃无消息冷门起爆**：明确接受“Node 4 抓不到的突发冷门拉升直接放过”，不回退到 `T3` 单日脉冲补捞。

---

## 2. Node 2 $\to$ Node 6 四通道数据契约

### 2.1 个股清洗与三维排雷输出（`stock_hygiene_snapshot`）
每只个股在当日 `13:30` / `15:05` 输出确定性状态（复用 `src/got/v6/xdxr.py` 与 `src/got/v7_5/veto.py`）：
* **硬过滤标记**：`is_st`、`is_suspended`、`listed_days < 60`、`avg_amt_20d < 1e8`、`intraday_chasing`（`13:30` 涨幅 $\ge 0.7 \times \text{limit\_pct}$）。
* **三维排雷分（`veto_score`）**：冻结公式
  $$\text{veto\_score} = 0.50 \times \text{midrank}(\text{vol\_20d}) + 0.25 \times \text{midrank}(\text{abn\_turn\_5\_60}) + 0.25 \times \text{midrank}(\text{neg\_vol\_surge\_ret\_15d})$$
  判定 `veto_red = (pct >= 0.80)`，同时落盘三项子分位以便展示触发原因。
* **健康可交易定义**：`is_healthy_tradeable = (通过全部硬过滤) AND (NOT veto_red)`。

### 2.2 成分股反推板块三分类与软反指（`sector_supply_table`）
利用本地 PIT 成分股映射（历史用 `tdxhy.cfg`，前瞻每日归档 `block_gn.dat`）与 PIT 流通市值，自下而上对全量 358 板块输出：

| 字段 / 类别 | 精确判定口径 | 下游动作 |
| :--- | :--- | :--- |
| **`tier = "veto_shell"`** | `invalid_data`（缺收盘/异常）**或** 板块内 `healthy_tradeable_count < 3` | Node 6 **硬删除**，连带禁止被 Node 4 唤醒 |
| **`tier = "dormant"`** | 非 `veto_shell`，且近 20 日板块日均成交额占比落入全市场后 $30\%$（长期无资金容量） | 默认屏蔽；**仅**允许 Node 4 高置信实质正向催化唤醒，持仓旁路不受限 |
| **`tier = "active_core"`** | 其余流动性与健康容量充足的常规板块 | 无损进入 Node 6 主池 |
| **`distribution_risk`** | 板块内同时触发 `abn_turn_5_60 >= P75` 与 `neg_vol_surge_ret_15d >= P75` 的成分股的 **PIT 流通市值加权占比** | 超过工程警戒线（如 $\ge 35\%$）打 `soft_downgrade` 标，透传 Node 7 降仓，**不硬删** |
| **`crowded_divergence`** | 板块成交额占比处于自身 60 日极高分位（$\ge P90$）**且** Node 3 资金 Z-Score $< 0$ | 触发“高位放量派发背离”软降权标 |
| **`semantic_card`** | 确定性生成的 1 行文本，例：`状态:常规活跃 \| 位置:MA60中位(P52) \| 健康股:18/26 \| 派发占比:12%(安全) \| 资金:3日连流(Z=+1.8)` | 仅供小池 LLM 核验逻辑背离，绝不喂原始浮点矩阵 |

### 2.3 全市场只读环境上下文（`macro_context_readonly`）
复用 `v7_5` 的 `13:30` 宽度读数（涨跌停比、昨日涨停溢价、成交额 60 日分位、站上 MA20 占比），打标 `readonly_context_only=True`，在冰点环境提示 Node 6 抬高新开仓证据门槛、允许输出 `0` 个 `actionable`。

---

## 3. 分阶段实施路线图（约 4–5 个工作日 + 前瞻影子期）

| 阶段 | 核心目标与交付物 | 预计耗时 | 验收门禁（零 OOS 调参） |
| :--- | :--- | :---: | :--- |
| **Stage 0 · 池子体量与卫生普查** | 编写零标签统计脚本 `scripts/census_node2_sector_tiers.py`，统计过去 60–120 个归档日中 `veto_shell / dormant / active_core` 每日家数分布（P10/P50/P90）、`distribution_risk` 触发频次与 Node 3 `sector_flow_metrics` 现网空落盘根因定位 | 0.5 天 | 确认 `active_core` 日均落在合理容量区间（参考 120–200 板块，不塌成针孔、也不等于全量）；确认 `veto_shell` 未误杀大型核心行业 |
| **Stage 1 · 供数与持仓防雷闭环** | ① 修复 Node 3 生产侧 `sector_flow_metrics` 空落盘，补齐 `flow_ratio / per_stock / zscore_20d / streak_days`；<br>② 新增 Node 2 供数扩展模块 `src/got/node2/defensive_supply.py`（只增不删，落地四通道契约）；<br>③ 在 Node 6 新增 `src/got/node6/v5_defensive.py`，率先落地**独立持仓/自选防雷旁路（`watch` $\to$ `hold/reduce/alert`）**与去配额收口骨架（删除 `top_n=12`、`composite<40`、`coverage_floor=0.60`，保留 `family_cap=2`） | 2 天 | ① 新增单测覆盖：三分类边界、空壳不唤醒、持仓穿透 `dormant`、`v2` 原有 `test_node6_*.py` 全绿；<br>② 13:30 截断篡改单测 $\max|\Delta|=0$；<br>③ 影子单日跑通，输出清晰持仓红灯明细与 `watch/actionable/caution` 分区 |
| **Stage 2 · Node 4 唤醒加固与小池语义核验** | ① 收紧 `relations-only` 提示词与分段配额，解决此前 `max_tokens=8000` 高频截断（强制只输出 `confidence >= 0.70` 的高置信实质事件与利空，精简 `propagation_path` 至 30 字内）；<br>② 对 `active_core` $\cup$ 唤醒板块中进入精评的小池（经 Node 3 资金异动 + Node 4 事件过滤后的 Top 25–40），启用**「1 行盘面语义卡 + 事件/资金」**LLM 逻辑背离核验（专查“高位放量派发 + 利好兑现”与纯玄学题材） | 1.5 天 | ① 连续 10 个归档日干跑 `relations-only`，`S2_parse_failed / max_tokens` 截断率 $< 5\%$，`evidence_ids` 闭包校验 $100\%$ 通过；<br>② 小池语义核验单次输出稳定可控，明确不输出绝对排序分，只输出 `共振确认 / 逻辑背离降权 / 玄学剔除 / 证据不足观望` 四档标签 |
| **Stage 3 · 前瞻影子盘与硬资金蓄水** | ① 本地开启 `GOT_NODE6_CORE=v5_defensive GOT_NODE6_SHADOW=1` 连续前瞻运行 $\ge 15\text{--}20$ 个真实交易日（全新未污染样本，服务器 ECS 暂不动）；<br>② 每日监控同花顺 `13:25 / 15:35` 真实个股资金流定时采集完整率（攒满 60 日后接入，替换东财名称映射，自下而上聚合 $100\%$ 覆盖的板块资金 Z-Score）；<br>③ 同期开展轻量数据探针：核查两融日度明细与龙虎榜机构净买接口的免费/稳定获取方式 | 持续前瞻 | 影子盘重点审计 4 项前瞻指标（不看 2026 历史）：① 持仓红灯预警的后续 5 日回撤规避率；② `veto_shell` 与 `negative_catalyst` 剔除标的的负尾规避率；③ `dormant` 唤醒板块的事件匹配准确度；④ 弱市日 `actionable=0` 的纪律执行率 |

---

## 4. 关键工程细节与防踩坑清单

* **Node 3 映射过渡策略**：在 60 日同花顺真实个股资金流攒满前，Node 3 板块资金仍受限于东财 $\leftrightarrow$ 通达信映射（约 92.6 键/日）。因此 Stage 1–2 期间，Node 3 无数据的板块在 `active_core` 里标记 `capital_missing=True`（**不因缺失而硬否决**），仅对有映射数据的板块生效 `flow_ratio / zscore_20d / crowded_divergence`。
* **`watch` 持仓旁路数据结构**：持仓标的一律同时挂两级警告——`stock_veto_alert`（来自个股三维排雷红区）与 `sector_dist_alert`（来自所属板块底层派发占比超线或 Node 4 利空），只要任一触发即在日报置顶标 `reduce / alert`，彻底与新开仓推荐解耦。
* **玄学剔除作用域隔离**：Stage 2 里 LLM 识别出的纯玄学/无产业逻辑题材，否决仅作用于本次事件归因与板块提名，**不拉黑底层合规成分股**，防止误伤同时属于硬产业主线的跨题材个股。
* **保留 18 秒只读雷达协同**：现有 `scripts/run_1330_risk_radar.py` 维持原样不删，待 Stage 1 的 `defensive_supply.py` 稳定后，可在雷达末端增加一栏 `Node 2 三分类摘要（空壳数 / 休眠数 / 活跃数 / 高派发预警板）`，盘中 13:30 即可人工直观校验。

---

## 5. 下一步直接起手点（Stage 0）

按最小验证成本原则，第一步先动手跑 **Stage 0（半天，零外部依赖、零 LLM 费用、零生产改动）**：
1. 跑 `scripts/census_node2_sector_tiers.py`，拿到 `veto_shell`（对比健康股 $< 3$ 与 $< 5$）和 `dormant`（底部 $30\%$ 成交占比）在 358 个板块上的每日真实家数分布，以及被删空壳的具体板块名单，人工核验确认没有误杀核心主线；
2. 顺手排查并定位生产侧 `sector_flow_metrics` 归档为空的代码根因，为 Stage 1 扫清障碍。