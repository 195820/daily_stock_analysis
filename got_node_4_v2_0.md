# GOT Node 4 重构修正稿：事实催化与潜伏事件供数引擎（v2.0）

- **文档状态**：修正稿 v1.1（已补齐 Push/Pull 双轨接线与利空影响面门禁）
- **基准日期**：2026-12-08
- **适用范围**：`src/got/nodes/news_analysis.py`、`src/got/news_feeds.py`、`src/got/catalyst_calendar.py` 及新建子模块 `src/got/node4/`
- **上游依赖**：
  - Node 2 定稿词表 `Ind-1+Con-A2`（314 有效板块 `board_code`、当日 PIT 成分股表及板块内权重/成交排序）；
  - `src/got/holdings_context.py`（只读全账户持仓与自选 `stock_code` 列表，仅用于利空精准路由，不参与正向选板）
- **下游消费方**：Node 6（所有跨节点交互——资金反查消息、解冻 `dormant`、利空否决与持仓预警——均由 Node 6 统一执行）

---

## 一、定位与职责边界（严格与 Node 6 解耦）

### 1.1 现行 Node 4 的三大结构病灶
1. **全局 Top-12 挤出效应**：全市场数百条快讯由 LLM 压进约 12 条短名单，宏观大热点与泛热榜极易挤死早期、低热度的产业/供给侧信号（典型如 8 月厄尔尼诺气象预警被采到但未进入视野）。
2. **偏爱“已明牌喧嚣”的排序偏置**：`low` 事件不进评分、`source_count >= 3` 给 `×1.5` 加成，叠加 7 日机械归档，导致慢发酵主线在资金点火前就被遗忘。
3. **词表脱节与 LLM 截断高发**：概念归属后置给 Node 6 A6 glue，输出未锚定 314 词表；单次大 Prompt 抽取易撞 `max_tokens` 截断，成为全链路主要故障点。

### 1.2 新版职责边界（做什么 / 不做什么）
* **Node 4 只做四件事**：
  1. **高信噪比事实采集**：保留电报/资讯事实源，剥离散户情绪热榜，中期补齐结构化公告与大宗价格异动；
  2. **30 天板块潜伏账本（零 LLM）**：对全量原始新闻与普通个股公告做轻量确定性挂载并保留 30 天，为 Node 6 提供按 `board_code` 反查的底层索引；
  3. **四桶独立配额抽取**：废除全局 Top-12，按事件性质分桶保护供给冲击、业绩突破与重大利空；
  4. **314 词表受限归属与双轨供数**：前置接管原 A6 glue 的 `relations` 任务，强制输出 `board_code ∈ 314` 与 `evidence_ids` 闭包，并按 **Push（高信号主动推送）+ Pull（30 天账本被动反查）** 向 Node 6 供数。
* **Node 4 明确不做**：
  * **不做** `dormant` 板块解冻决策（只输出高置信正向催化事件，由 Node 6 决定是否唤醒）；
  * **不做** 跨节点资金印证（只维护可反查账本，由 Node 6 拿 Node 3 异动板块来查）；
  * **不做** 板块强弱排序与硬否决执行（只输出带置信度、影响面与方向的事件结构，由 Node 6 裁决）。

---

## 二、数据源重构：剥离情绪噪音，补齐硬事实源

| 数据源类别 | 具体来源 | 新版处置 | 改造原因 |
| :--- | :--- | :--- | :--- |
| **事实电报主干（保留）** | 财联社电报、华尔街见闻、东财快讯、新浪文章流、Intelligence | **保留为 Phase 1 主干** | 覆盖盘中/盘后非结构化事实催化 |
| **散户情绪源（剥离）** | NGA 论坛、NewsNow 泛热榜、同花顺热榜话题 | **移出 Node 4 粗筛池**，归口 Node 5 | 本质是人群拥挤度与情绪温度，留在 Node 4 只会把已高潮的老热点顶上短名单，挤掉早期潜伏消息 |
| **结构化公告流（新增 A）** | 交易所大股东减持、业绩预增/预亏、监管问询、立案、大额解禁 | **Phase 2 接入（零 LLM 通道）** | 自带精确 `stock_code`，经当日 PIT 成分股表零损耗直聚 314 `board_code`，经影响面门禁过滤后支撑利空与业绩硬催化 |
| **价格与供给异动（新增 B）** | 大宗商品/农产品/化工期货与现货周涨跌幅异动 | **Phase 2 接入（规则触发）** | 补齐农业、化肥、煤炭、石油等“泛新闻滞后、期现货先动”的盲区，超阈值自动生成标准事实事件 |

---

## 三、双轨处理流水线（治本“漏慢发酵”与“LLM 截断”）

### 轨 1：底层 30 天板块潜伏账本（`node4_board_ledger`，零 LLM，全量无损）
所有落入 `node4_raw_news` 的原始事实电报及未达主动推送门槛的普通个股公告，均在入库时执行一遍**零 LLM 确定性轻量挂载**：
* **挂载方式**：基于 314 板块标准名/别名 + 供给侧/产业链触发词表（如 `厄尔尼诺 / 拉尼娜 / 干旱 / 停产 / 涨价 / 出口管制 / 反倾销 / 集采 / 中标 / 减持 / 问询`），给每条条目标注 `candidate_board_codes` 与 `signal_bucket`。
* **保留窗口**：滚动保留 **30 个自然日**（彻底替换 7 日机械归档导致的慢发酵失忆）。
* **慢发酵簇自动聚合（`fermenting_cluster`）**：当同一 `board_code` 在近 14 日内跨日累计出现 $\ge 3$ 条同向供给/涨价/产业弱信号时，自动在账本中标记为 `fermenting_cluster = True` 并记录 `ferment_days`（跨日提及天数），供 Node 6 随时按 `board_code` 反查或扫描。

### 轨 2：上层“四桶独立配额”抽取（废除全局 Top-12 大锅饭）
取消全市场混在一起抢 12 个名额的做法，改为按事件性质独立分桶粗筛与分批抽取，互不挤占：

| 桶编号 | 桶名称 | 独立配额 | 核心覆盖内容 | 解决的问题 |
| :--- | :--- | :--- | :--- | :--- |
| **Bucket 1** | 宏观与重磅政策 | 3–4 条 | 改变市场风险偏好或顶层产业方向的实质政策 | 限制宏观噪音泛滥，不挤占产业名额 |
| **Bucket 2** | 供给冲击 / 涨价 / 极端事件 | **4–6 条（保护配额）** | 天气灾害、停产事故、出口管制、原材料涨价、地缘中断 | **直接解决 8 月厄尔尼诺类早期潜伏消息被挤出的问题** |
| **Bucket 3** | 业绩 / 订单 / 技术突破 | 3–4 条 | 实质基本面边际改善、大额中标、商业化落地 | 捕捉基本面驱动主线 |
| **Bucket 4** | 重大利空与监管风险 | 独立通道（**受影响面门禁约束**） | 仅放行命中持仓、板块级系统性利空或权重龙头外溢利空 | 既保证真雷 100% 透出，又防止非持仓小票公告刷屏 |

* **修正排序与多源偏置**：
  * 取消 `source_count >= 3` 给 `×1.5` 的强加成，避免惩罚早期单源信号；
  * 为每条事件新增 **`novelty`**（`first_seen` / `recurring`）与 **`ferment_days`** 字段，让下游清晰区分“低拥挤首次催化”与“全网刷屏老热点”。

---

## 四、前置 314 词表受限归属与防截断协议

将原 Node 6 A6 glue 中唯一不可替代的“非结构化新闻 → 板块归属（`relations-only`）”彻底前移并收口在 Node 4：
1. **锁死白名单输入**：Prompt 仅喂入 Node 2 当日冻结的 **314 有效板块**（`board_code | canonical_name | board_type`），严禁喂入 21 个父级 `raw_hierarchy` 与 4 个风格 `meta`。
2. **按桶分批 + 极简 Schema 防截断**：
   * 四个桶独立小批量调用 LLM（不再单次全量灌入），强制 `propagation_path <= 30 字`，禁止自由发散长文本与绝对数值打分；
   * 仅输出高置信（`confidence >= 0.70`）实质催化或利空；
   * 目标：将 LLM `max_tokens` 截断率压至 **`< 5%`**。
3. **代码层强校验兜底**：
   * 校验 `board_code ∈ 314`：凡编造白名单外代码或名称的条目直接丢弃，计入 `board_hallucination_rate`；
   * 校验 `evidence_ids` 闭包：所有归属必须附带当日已注册原始新闻 ID，缺失或越界直接丢弃，计入 `evidence_dropped`。

---

## 五、Node 4 → Node 6 双轨接线与输出契约（`NewsContext` v2）

Node 4 与 Node 6 之间采用 **“主动推送高信号（Push）+ 被动反查潜伏账本（Pull）”** 双轨接线，全部以 **314 `board_code`** 为主键；同时彻底砍掉旧版的情绪热榜混推、无词表自由文本与 `impact_score` 排位。

### 5.1 双轨接线总览

| 通道 | 载荷字段 | 触发/消费方式 | Node 6 对应消费端（仅示意，裁决权归 Node 6） |
| :--- | :--- | :--- | :--- |
| **Push 1 · 实质利空与公告雷** | `negative_alerts` | **严控准入（见 §5.2 影响面门禁）**，满足条件才主动推送 | `holding_direct` 直通 `watch` 持仓旁路；`sector_wide` / `leader_spillover` 进入板块级硬否决评估 |
| **Push 2 · 高置信硬催化** | `board_events` | 四桶抽取产出，`confidence >= 0.70` 且绑定 314 `board_code` | `dormant` 板块进入 `wakeup_watch` 解冻评估；`active_core` 与 Node 3 资金态做共振/兑现核验 |
| **Push 3 · 慢发酵聚合簇** | `fermenting_clusters` | 30 天账本中近 14 日跨日累计 $\ge 3$ 次同向弱信号自动合成 | 纳入低位雷达观察池，降低后续 Node 3 资金试探时的确认门槛 |
| **Push 4 · 宏观与未来日历** | `macro_events` + `catalyst_calendar` | 宏观重磅事件 + 既有 `CatalystCalendar`（D1–D4/T5/T2） | Level 0 修正 `market_regime`；识别提前埋伏窗口与落地兑现节点 |
| **Pull · 30 天潜伏账本反查** | `query_board_ledger(board_code, lookback_days=14)` | **Node 6 主动拉取**：当 Node 3 发现某板块资金异动时按主键反查 | 将该板块过去 14–30 天未进 Push 的底层弱/中消息打包送入小池 LLM 做逻辑证伪或佐证 |

### 5.2 实质利空与公告雷（`negative_alerts`）分级准入门禁
严禁把全市场所有小票的减持、问询、业绩下滑公告一股脑推送给 Node 6。所有负面事件与结构化公告必须经过**“持仓命中 + 影响面”**三档准入判定，未命中者静默降级进账本：

| 准入档位 (`alert_scope`) | 判定条件（满足其一即放行 Push） | 推送载荷要求 | 下游路由目标 |
| :--- | :--- | :--- | :--- |
| **A 档 · 持仓/自选直连** (`holding_direct`) | 公告或新闻精确命中 `holdings_context` 中的持仓股或自选股 `stock_code`（减持、业绩预亏/下修、立案、问询、大额解禁、停牌风险） | 无论市值大小**无条件推送**；同时带 `stock_code` 与所属 `board_code` | Node 6 `watch` 持仓旁路（不误伤整个行业新开仓） |
| **B 档 · 板块级系统性利空** (`sector_wide`) | 行业政策打压、关税/出口管制、集采大幅降价、全行业产能过剩/价格战等直接作用于整个 314 `board_code` 的事件，且 `confidence >= 0.70` | 强制绑定 `board_code ∈ 314` 与 `evidence_ids` 闭包 | Node 6 板块级硬否决（拦新买）+ 关联持仓预警 |
| **C 档 · 权重龙头外溢利空** (`leader_spillover`) | 非持仓个股的重大利空，且满足以下任一影响面条件：<br>① 该股为所属 `board_code` 流通市值或近 20 日成交额 **Top-3 核心权重/中军**（或单股占板块权重 $\ge 10\%$ ）；<br>② 同一 `board_code` 当日出现 **$\ge 3$ 只成分股**集中暴雷（如密集业绩预亏/减持） | 显式标注 `spillover_reason`（`top3_leader` 或 `cluster_3plus`） | Node 6 板块级谨慎/降权或否决评估 |
| **拦截 · 边缘个股噪音** (`suppressed_to_ledger`) | 非持仓、非板块级、非权重龙头的普通小票单点利空公告 | **禁止进入 Push `negative_alerts`**；静默写入 `node4_board_ledger`（供 Node 6 反查或 Node 7 个股落子排雷时按 `stock_code` 校验） | 不打扰 Node 6 主链路 |

### 5.3 核心 JSON Schema 示例

#### 当日结构化板块事件（`board_events`）
```json
{
  "880710": [
    {
      "event_id": "ev_20260805_elnino_01",
      "board_code": "880710",
      "board_name": "种业",
      "event_bucket": "supply_shock",
      "direction": "positive",
      "confidence": 0.78,
      "novelty": "first_seen",
      "lifecycle_state": "emerging",
      "ferment_days": 3,
      "propagation_path": "厄尔尼诺概率升至80%→南美产区干旱减产预期→种业/粮价催化",
      "evidence_ids": ["news:cls_99182", "news:sina_44102"],
      "source_channel": "llm_extracted"
    }
  ]
}
```

#### 分级利空警报（`negative_alerts`）
```json
[
  {
    "alert_id": "neg_20261208_001",
    "alert_scope": "holding_direct",
    "board_code": "880491",
    "stock_code": "688981",
    "event_type": "earnings_downgrade",
    "confidence": 1.0,
    "spillover_reason": null,
    "summary": "持仓股发布年度业绩预减公告，预计净利润同比下滑45%",
    "evidence_ids": ["ann:sse_20261208_688981"],
    "source_channel": "structured_announcement"
  },
  {
    "alert_id": "neg_20261208_002",
    "alert_scope": "leader_spillover",
    "board_code": "880367",
    "stock_code": "300750",
    "event_type": "major_reduction",
    "confidence": 1.0,
    "spillover_reason": "top3_leader",
    "summary": "板块权重龙头大股东拟减持不超3%股份",
    "evidence_ids": ["ann:szse_20261208_300750"],
    "source_channel": "structured_announcement"
  }
]
```

### 5.4 数据质量与可观测元数据（`data_quality`）
* `llm_truncation_rate`（目标 `< 5%`）、`board_hallucination_rate`、`evidence_dropped`、`bucket_counts`（四桶各自产出条数）、`negative_alerts_by_scope`（`holding_direct / sector_wide / leader_spillover / suppressed_to_ledger` 各自计数）、`ledger_total_items_30d`、`feed_status`。

---

## 六、分阶段实施与验收标准

| 阶段 | 核心交付物 | 硬验收标准 |
| :--- | :--- | :--- |
| **Phase 0 · 去噪与词表对齐** | ① 剥离 NGA / NewsNow / 同花顺热榜出 Node 4；② 接入共享 314 词表与白名单校验；③ 上线四桶独立配额与分桶调用防截断 | 连续 10 个归档日干跑：LLM 截断率 `< 5%`，`evidence_ids` 闭包通过率 `100%`，零父级/风格板泄露 |
| **Phase 1 · 30 天潜伏账本与双轨接线** | 落地 `node4_board_ledger`（零 LLM 轻量挂载 + 30 日保留）、`fermenting_cluster` 聚合、§5.2 利空影响面门禁及 `query_board_ledger()` 反查接口 | 历史回放（含 8 月厄尔尼诺窗口）验证：原始消息 100% 挂载进账本，反查延迟 `< 10ms`；非持仓小票单点利空 100% 拦截进 `suppressed_to_ledger` |
| **Phase 2 · 硬事实源补齐** | 接入交易所结构化公告流（零 LLM 直聚 314 板 + 影响面过滤）与大宗期现货周涨跌异动触发器 | 结构化公告 `stock_code → board_code` 映射覆盖率 `100%`，连续 5 个交易日稳定落盘无报错 |