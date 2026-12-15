# Node 2 板块分级瘦身与集合重叠诊断计划（v2 · 解除 Blocked 版）

> **文档状态**：已实施（2026-12-08；`src/got/node2/sector_tiers.py` + `SectorAnalysisNode` 本地接入）；运行期验收中。下文保留原有编码口径与修正说明。
>
> **更新日期**：2026-12-07
>
> **父计划**：`docs/got/plans/GOT_NODE2_NODE6_V5_DEFENSIVE_20261206.md`
>
> **红线依据**：`docs/got/RESEARCH_REDLINES_AND_ASSETS.md`（§3.1 2026 OOS 禁调参、§3.2 禁读静态概念表做历史回测）
>
> **范围约束**：**纯只读、零收益标签诊断**。本轮不修改 `src/got/node2/defensive_supply.py` 与 `src/got/node6/v5_defensive.py` 生产/影子逻辑，仅扩展 `scripts/census_node2_sector_tiers.py` 的 `--debias-audit` 模式并补齐单测。
>
> **2026-12-08 负责人裁决（覆盖本文“禁止直接合入生产”条款）**：Node2 本地定稿采用 `Ind-1+Con-A2`，已落 `src/got/node2/sector_tiers.py` 并接 `SectorAnalysisNode`；11-09 读数 `203 = 59 行业 + 144 概念`，超 120–200 门禁 3 个，按裁决登记放行。Node 6 已于 2026-12-09 以 `v5_defensive` 唯一核心接入新分级（见 `GOT_NODE6_V2_0_20261208.md`）。

---

## §0 · 原阻断项（B1 / B2 / B3 与 Arm 失效）冻结处置总览

| 原阻断项 | 实测暴露的问题 | 本版冻结处置方案 |
| :--- | :--- | :--- |
| **B1 · 行业轨非互斥** | `industry_t`（129 板）含 73 对层级父子集，5,067 只行业股中 2,588 只双归属（如 `880344 建材` $\supset$ `880345 陶瓷`），原 $k_i^{\text{ind}} \equiv 1$ 不成立 | 行业轨按 `tdxhy.cfg` 强制折叠至 **108 个可映射叶级行业板**（有效叶码 111，`T00`/`T0703`/`T0805` 无板；满足 $k_i^{\text{leaf}} \equiv 1$）；未折叠的 **21 个**父级/汇总板标 `raw_hierarchy` 仅作汇总、不参与选臂；同步引入 **Overlap / Jaccard / AmtOverlap** 区分“树状父子”与“真跨界”（如陶瓷 $\cap$ 电子元件） |
| **B2 · 概念表非 PIT** | `tdx_board_constituents.json`（`built_at=2026-12-02`）为静态表，回灌 `2026-05-15 ~ 2026-11-09` 违反红线 §3.2 | **严格双轨解耦**：① 历史 120 日仅跑**叶级行业轨**普查；② 概念轨锁定为 **`2026-12-02` 当前静态截面只读诊断**（与历史日期/收益解绑，不得直接据此改生产规则） |
| **B3 · 分母缺失** | `build_sector_supply_table()` 仅有 `n_members / valid_close_count / healthy_tradeable_count`，无排除 ST 的可交易分母 | 冻结 `tradable_constituent_count =` $\sum \mathbb{I}(\neg \text{is\_st} \land \neg \text{is\_suspended})$，同步输出 `valid_close_count` 与 `n_members` 对照；`median_morning_amt_20d` 明确为 `13:30` 早盘成交额 |
| **预检 Arm 数学失效** | `11-03` 预检揭示真病灶：行业已过滤 **62.8%**（48/129 active），而概念高达 **83.0%** 留存（171/206 active）；原 Arm A 仅砍 1 个，Arm C 放宽反增至 ~300 | 废弃混池切 30% 与失效的 Arm A/C；统一目标容量为 **`120 ~ 200`**（对齐父计划）；锁死**分轨独立分级 + 严格追加降级语义（零放回 dormant）**，精准压缩概念 `active_core / dormant` 分界 |

### 0.2 2026-12-07 复核修正（v2.1）

1. **叶级行业不是 112 板**：`tdxhy.cfg` 唯一第 3 列值 112（含 1 个空值）；非空码 111 = **108 个可映射叶级行业板 + `T0703/T0805` 无对应板块 + `T00` 占位键**。`industry_t` 另有 **21 个父级/汇总板**（`T0101/T0102/.../T1102`），不是 17 个。正确分区：**108 + 21 + 206 + 4 = 339**；空值、`T00`、`T0703`、`T0805` 全部列 `unmapped`，不得静默归入叶级。
2. **11-03 精确预检**（静态截面，仅诊断）：`Ind-1=61 active`、`Ind-2=57`（追加砍 4）；`Con-A40=123`（**`restored_dormant_count=0`**；此前手工读数 1 已用保存快照与新引擎双重复算否证）、`Con-B=166`（只砍 5）、`Con-C35=134`（追加质量 0 刀）。组合：`Ind-1+Con-A=184`、`Ind-2+Con-A=180`、`Ind-1+Con-B=227`（不过）、`Ind-1+Con-C=195`（总数过，但概念 134 超出 §3 的 65–125）。
3. **门禁必须二选一**：§4 只审“合计 active 120–200”；概念 65–125 仅作描述性参考，不单独否决；若坚持概念上限，则改为“合计 + 概念”双重门禁，`Con-C` 直接失败，候选只剩 `Con-A`。本版选择**只审合计**，避免事后加概念上限造成假否决。
4. **11-09 漂移**：`concept_market_date` 执行时用最新面板 **2026-11-09**；该日 tier 分布为 **active 221 / dormant 95 / shell 23**（11-03 为 222/96/21）。§0.2/§3 的 123/134 等数字仅来自 **11-03 预检**；Step 3 用 11-09 必须重算，小幅漂移不是 bug，禁止把 11-03 静态读数当 11-09 精确门禁。

### 0.3 执行结果（2026-12-07，只读诊断）

- **11-03 smoke**：`leaf=108 raw=21 concept=206 excluded=4`；`Ind-1=61`、`Ind-2=57`；`Con-A=123`、`Con-B=166`、`Con-C=134`；`restored=0`。
- **120 日正式审计**（`2026-05-15 ~ 2026-11-09`，concept market 11-09）：
  * `Ind-1` active P50=63 / mean=63.06；`Ind-2` P50=58 / mean=58.14；
  * `Con-0=171 active / 35 dormant`；`Con-A=123 / 83`；`Con-B=164 / 42`；`Con-C=133 / 73`；`Con-C restored_dormant_count=1`；
  * 组合（按均值）：`Ind-1+Con-A≈186`、`Ind-2+Con-A≈181`、`Ind-1+Con-B≈227`（不过）、`Ind-1+Con-C≈196`（总数过，概念 133 仍超 65–125 参考线）。
- 输出：`data/_replay/node2_sector_debias_census_v2.json`。11-09 与 11-03 的小幅差异属于预期的静态截面漂移，不作为生产合入证据。

### 0.4 Con-A2 人工审验修正（2026-12-07，仍只读）

人工审验发现 `Con-A` 的 48 个降级里混有 5 类核心概念误杀：`MLCC概念`（43 成员、76% 健康、中位早盘额 2.76 亿、effH 3.64）、`军工信息化`（114/52%、1.26 亿、6.51）、`生物疫苗`（68/44%、0.93 亿、6.31）、`仿制药`（73/46%、0.89 亿、6.54）、`医美概念`（107/33%、0.66 亿、6.23）。根因不是“低容量”，而是 `eff_morning_amt_20d` 相对分位把 **高重叠细分精品**、**阶段性冷门大产业** 与 **三低僵尸板** 混在一起切掉。

本版新增 `Con-A2`，保留 `Con-A` 原始口径作对照：

1. **零放回**：`Con-0` 已休眠的概念在 `Con-A2` 永不复活（`restored_dormant_count=0`）。
2. **只对后 40% 且无保护底线的概念降级**；保护为 OR：
   * **A 高纯度 / 单股流动性**：`healthy_ratio_tradable >= 0.45` 且 `median_morning_amt_20d >= 1.0e8` 且 `eff_healthy_count >= 3.5`；
   * **B 独立宽度**：`eff_healthy_count >= 5.0` 且 `healthy_ratio_tradable >= 0.30`。
3. **A 的 `effH >= 3.5` 是实测补充**：若只看 ratio/中位额，11-09 截面会保活电子纸、云游戏、血氧仪等低 `effH` 窄众，导致 48 个降级只剩 7 个、`Con-A2` active 175；加入独立宽度底线后才收敛到 27 个降级。该底线在看 120 日正式结果前由 11-09 静态截面确定，不按 120 日收益调参。
4. **概念哨兵扩至 9 个（Round 2）**：原 `Con-A` 运行只有 2 个概念哨兵（消费电子、人工智能）；人工审验 48 个降级名单后，在 **`Con-A2` 的 11-09/120 运行之前** 扩为 2 + `MLCC概念`、`存储芯片`、`光通信`、`军工信息化`、`生物疫苗`、`仿制药`、`医美概念`，共 9 个并冻结。该扩围是独立的 Round 2 预注册，不回溯声称在原始 `Con-A` 运行前就已存在。9/9 在 `Con-A2` 为 `active_core`。

**11-09 静态截面读数**：`Con-A2=144 active / 62 dormant / 0 restored`（降级 27；`Con-A` 原 123/83/0）。降级名单收敛到电子纸、云游戏、外骨骼、知识产权、知识付费、血氧仪、混合现实、国资云、Web3、数据确权、财税数字化、新型烟草、热泵、工业软件、AI营销、家庭医生、工业气体、工业大麻、铜缆高速、华为海思、超导、智谱AI、军贸、换电、地下管网、海南自贸、页岩气；MLCC、军工信息化、生物疫苗、仿制药、医美已全部保活。组合：`Ind-1+Con-A2=59+144=203`、`Ind-2+Con-A2=54+144=198`（11-09 静态）；按 120 日均值 `Ind-1+144≈207`、`Ind-2+144≈202`。严格按本计划 §4 的 120–200 硬门禁，只有 `Ind-2+Con-A2` 的静态 198 落入区间；按本轮人工审验提出的 198–208 目标，两者均达标。该冲突已由负责人于 2026-12-07 裁决：**冻结 `Ind-1 + Con-A2`**，203 / ~207 作为工程容量偏离登记放行；`effH>=3.5` 与零放回不动；不切 `Ind-2`，不再拧参数、不加人工白名单。120–200 保持参考带，不在 2026 历史上继续调阈值。

**正式 120 日审计**（`2026-05-15 ~ 2026-11-09`；概念仍为 11-09 静态截面）：`Con-A2=144 / 62 / 0`，`downgraded=27`，9 个概念哨兵全 `active_core`；`Ind-1` P50=63/mean=63.06，`Ind-2` P50=58/mean=58.14。输出：`data/_replay/node2_sector_debias_census_v2_a2.json`。概念表仍非 PIT，本轮只证明结构口径，不构成生产合入证据。

---

## §1 · 板块宇宙划分、集合重叠判定与 PIT 解耦（解决 B1 / B2）

### 1.1 339 板块四类宇宙严格切分

执行任何分级或 $k_i$ 计数前，必须将 339 个通达信板块切为四个互不串味的集合：

| 集合标识 | 数量 | 定义与处理纪律 | 是否计入概念 $k_i$ 全集 |
| :--- | :---: | :--- | :---: |
| **`leaf_industry`** | 108 板 | 按 `data/_replay/_v5_tdx_parts/tdxhy.cfg` 折叠后的**可映射**叶级行业板；唯一值 112（含 1 个空值），非空码 111 = **108 可映射 + `T0703/T0805` 无板块 + `T00` 占位**；空值、`T00`、`T0703`、`T0805` 均列 `unmapped`；每股严格归属 1 个叶码（$k_i^{\text{leaf}} \equiv 1$） | 否 |
| **`raw_hierarchy`** | 21 板 | `industry_t` 中未映射到叶码的父级/汇总板（`T0101/T0102/.../T1102`）；仅输出汇总读数，**不参与 Arm 分级与选臂** | 否 |
| **`concept_universe`** | 206 | 纯概念板块全集；所有概念交叉重叠度 $k_i$ 与稀释守恒均严格在此 206 板全集上定义 | **是（唯一全集）** |
| **`excluded_meta`** | 4 | 3 个风格板（壳资源、专精特新、海外业务）+ 1 个 `industry_x`（食品饮料）；**严禁混入概念 $k_i$ 计算**，避免高重叠风格板污染稀释权重 | 否 |

分区自检：**108 + 21 + 206 + 4 = 339**；空值、`T00`、`T0703`、`T0805` 均列 `unmapped`，不得静默归入 `leaf_industry`。

### 1.2 集合并交集定量判定公式（区分“树状父子”、“同义马甲”与“真跨界”）

针对任意两个板块 $A, B$（使用统一的 `tradable` 成分股集合 $S_A, S_B$：$\neg\text{is\_st} \land \neg\text{is\_suspended}$；单股近 20 日 `13:30` 早盘日均成交额为 $\text{amt}_i=\text{avg\_morning\_amt\_20d}_i$；任一集合为空时不计算，输出 `null`），计算三项确定性指标：

1. **包含系数（Overlap Coefficient，专抓层级父子包含）**：
   $$\text{Overlap}(A, B) = \frac{|S_A \cap S_B|}{\min(|S_A|, |S_B|)}$$
2. **并交比（Jaccard Index，专抓同义/马甲重复板）**：
   $$\text{Jaccard}(A, B) = \frac{|S_A \cap S_B|}{|S_A \cup S_B|}$$
3. **成交额定向重叠度（AmtOverlap，专抓少数大票跨界牵引）**：
   $$\text{AmtOverlap}(A \to B) = \frac{\sum_{i \in S_A \cap S_B} \text{amt}_i}{\sum_{i \in S_A} \text{amt}_i}$$

集合指标只在同一轨道内比较（`leaf_industry` 对 `leaf_industry`、`concept_universe` 对 `concept_universe`、`raw_hierarchy` 仅作父子诊断）；`excluded_meta` 的 3 个 style + 1 个 industry_x 不参与该分类。按上述指标将板块对自动归入四类关系：

| 集合关系 | 判定口径 | 典型示例 | 工程处置 |
| :--- | :--- | :--- | :--- |
| **1. 严格/近似父子包含** | $\text{Overlap} \ge 0.95$ 且 $\text{Jaccard} < 0.70$ | `880345 陶瓷` $\subset$ `880344 建材` | 确认属树状层级冗余；行业轨按叶级折叠消除双计 |
| **2. 同义/马甲重复** | $\text{Jaccard} \ge 0.70$ | 高度重叠的近义概念板 | 纳入同义簇诊断，作为下游 `family_cap=2` 合并参考，防止重复占槽 |
| **3. 真跨界部分交集** | $0 < \text{Overlap} < 0.95$ 且 $\text{Jaccard} < 0.70$ | 陶瓷 $\cap$ 电子元件（如国瓷材料跨界） | **保留双边独立性**；通过 $\text{AmtOverlap}$ 量化核心权重跨界牵引力，绝不按父子合并 |
| **4. 严格互斥** | $|S_A \cap S_B| = 0$ | 折叠后的 **108** 个 `leaf_industry` 之间 | 彼此独立，验证 $k_i^{\text{leaf}} \equiv 1$ |

### 1.3 严格 PIT 解耦执行口径（遵守红线 §3.2）

* **轨道 I（历史 120 日纵向普查：`2026-05-15 ~ 2026-11-09`）**：**只跑 `leaf_industry`（108 板）**。`tdxhy.cfg` 属稳定行业分类，允许做 120 日周期弹性与容量分布分析，并显式标注 `pit_scope="stable_tdxhy_leaf_only"`。
* **轨道 II（静态结构横截面诊断：`2026-12-02` 概念表）**：**只跑 `concept_universe`（206 板）及跨板集合重叠矩阵**。必须同时记录并输出两个日期：`concept_membership_date=2026-12-02`（静态成员表）与 `concept_market_date=2026-11-09`（最新可用 13:30 面板；当前无 12-02 行情截面）。§0.2/§3 的 123/134 等数字仅来自 **11-03 预检**；Step 3 用 11-09 必须重算，允许小幅漂移。二者**不是 PIT 对齐**，只做一次性只读“水分体检”；JSON 顶部强制写入 `pit_warning="STATIC_CONCEPT_SNAPSHOT_NON_PIT_NO_PROMOTION"`，彻底切断与 2026-05~11 日期序列及收益标签的关联。

---

## §2 · 冻结指标与分母口径（解决 B3 与量纲对齐）

所有指标严格使用当日 `13:30:00` 物理截断前可获取的数据（无全天收盘价泄漏）：

| 指标字段 | 冻结公式 / 口径 | 备注与约束 |
| :--- | :--- | :--- |
| **`avg_morning_amt_20d(i)`** | 个股 $i$ 过去 20 个交易日（含当日 `13:30`）早盘成交额 `morning_amount` 的均值 | 严禁混用全天成交额或收盘后字段；个股健康门槛继续沿用现有 `defensive_supply.py` 一致口径 |
| **`tradable_constituent_count(b)`** | $\sum_{i \in b} \mathbb{I}(\neg \text{is\_st}_i \land \neg \text{is\_suspended}_i)$ | **唯一冻结分母**；报表同步并列输出 `valid_close_count` 与 `n_members` 供核对 |
| **`healthy_ratio_tradable(b)`** | $\frac{\text{healthy\_tradeable\_count}(b)}{\max(\text{tradable\_constituent\_count}(b),\, 1)}$ | **ST/停牌口径**；输出别名 `healthy_ratio` 保留兼容；禁止以 `n_members` 或 `healthy_count` 作分母；不等于“全成分不可买率” |
| **`healthy_ratio_all(b)`** | $\frac{\text{healthy\_tradeable\_count}(b)}{\max(n\_members(b),\, 1)}$ | 全成分对照口径；含 ST/停牌；与 `healthy_ratio_tradable` 并列输出，不得混用阈值 |
| **`eff_healthy_count(b)`** | 行业叶级：$\sum_{i \in b} \mathbb{I}(\text{healthy}_i)$；<br>概念全集：$\sum_{i \in b} \frac{\mathbb{I}(\text{healthy}_i)}{k_i}$ | $k_i$ 仅在未过滤的 206 个 `concept_universe` 上统计（$k_i \ge 1$） |
| **`eff_morning_amt_20d(b)`** | 行业叶级：$\sum_{i \in b} \text{avg\_morning\_amt\_20d}_i$；<br>概念全集：$\sum_{i \in b} \frac{\text{avg\_morning\_amt\_20d}_i}{k_i}$ | **守恒定律适用条件**：$\sum_{b \in \text{concept\_universe}} \text{eff\_morning\_amt\_20d}(b) = \sum_{i \in \bigcup \text{concept\_universe}} \text{avg\_morning\_amt\_20d}_i$ 仅在未剔除任何子集的全集上成立 |
| **`median_morning_amt_20d(b)`** | 板块内满足 `not is_st and not is_suspended` 的成分股 `avg_morning_amt_20d` 中位数 | 度量底层多数票的真实 `13:30` 早盘流动性 |
| **`top3_amt_share(b)`** | 板块内 `avg_morning_amt_20d` 排名前 3 的可交易成分股之和 $\div$ 板块可交易成分股 `avg_morning_amt_20d` 总和 | 识别“少数大票撑场、底层僵尸”的头重脚轻概念 |
| **`ex_top3_healthy_count(b)`** | 将板块内可交易成分股按 `(-avg_morning_amt_20d, symbol_code)` 排序后，剔除前 3 只大票，剩余成分股中满足 `is_healthy_tradeable` 的数量 | 精确定义“去头后健康股数”；总可交易股 $\le 3$ 时为 `0` |

---

## §3 · 分轨独立清洗对照臂设计（直击“概念 83% 留存”真病灶）

**前置规则（锁定语义与目标）：**
1. **统一全局目标参考区间**：合计 `active_core` 对齐父计划 **`120 ~ 200`**（其中叶级行业预检 61/57 个，概念池 `Con-A` 123、`Con-C` 134；概念 65–125 仅作参考，不单独作为门禁；既把综合过滤率从 34% 抬升至 ~40%–60%，又避免落入已被证伪的 K30 窄针孔）。
2. **禁止跨轨混池比总成交额**：彻底取消 Arm 0 中把行业与概念混在一起切后 30% 的做法（该做法导致中小行业替概念扛走了 60 个 `dormant` 名额）。
3. **语义严格写死**：明确区分“**分轨独立重切**”与“**严格追加降级（只删不放回）**”。`Con-A`/`Con-C` 是独立重切，**允许把 Con-0 的 dormant 重新放回 active**，必须单独报告 `restored_dormant_count`；`Con-A2` 是概念轨独立重切 **+ 严格零放回**（保护底线只在后 40% 内生效，不复活旧休眠）；`Ind-2`/`Con-B` 是严格追加、零放回。禁止把独立重切的回弹算成“追加降级”。

### 3.1 轨道 I：108 个叶级行业对照臂（120 日历史纵向普查）

| 对照臂 | `veto_shell`（硬删） | `dormant`（休眠） | 检验目标 |
| :--- | :--- | :--- | :--- |
| **`Ind-0`（旧混池参考）** | `invalid_data` 或 `healthy_count < 3` | 复现 Arm 0 混池切 30% 后落入叶级行业的分布 | 核实混池机制下中小叶级行业被概念板挤出的真实数量 |
| **`Ind-1`（叶级独立切后 30%）** | `invalid_data` 或 `healthy_count < 3` | 仅在非空壳 `leaf_industry` 内部，按总 `avg_morning_amt_20d` 切后 `30%` | 建立不受概念板挤压的纯净行业基线；11-03 静态预检 **61 active / 26 dormant / 21 shell** |
| **`Ind-2`（叶级独立 + 内部纯度追加降级）** | 同 `Ind-1` | 在 `Ind-1` 的 `dormant` 基础上，**仅对 `Ind-1` 的 `active_core` 追加降级**：`healthy_ratio_tradable < 0.25` 或 `ex_top3_healthy_count < 2` | 验证叶级行业内是否存在“全靠 1–2 只权重支撑、ST/停牌口径健康占比低”的伪活跃行业；11-03 预检 **57 active（追加砍 4）** |

### 3.2 轨道 II：206 个概念板块对照臂（`2026-12-02` 静态截面只读体检）

| 对照臂 | 分类语义 | `veto_shell`（硬删） | `dormant`（默认休眠，仅 Node 4 唤醒） | 检验目标 |
| :--- | :--- | :--- | :--- | :--- |
| **`Con-0`（现状基线）** | 混池基线 | `invalid_data` 或 `healthy_count < 3` | 沿用 Arm 0 混池结果（预检约 35 休眠 / **171 活跃**） | 作为对照锚点 |
| **`Con-A`（概念独立 `eff_amt` 分位切分）** | **概念轨内独立重切** | 同 `Con-0`（不强造概念空壳） | 仅在 206 个 `concept_universe` 内部，按**交叉稀释早盘成交额 `eff_morning_amt_20d`** 切后 **`40%`**（并列报告后 `50%` 敏感度） | 11-03 预检 **123 active / 83 dormant / restored=0**（206 全集口径；若只对当前 171 active 追加则约 103，二者不可混写）；验证能否从 171 压到目标附近 |
| **`Con-A2`（Con-A + k-free 保护底线）** | **独立重切 + 严格零放回** | 同 `Con-0` | 先按 `eff_morning_amt_20d` 切后 `40%`；`Con-0` 已 `dormant` 的概念保持 `dormant`；仅当后 40% **且** 不满足任一保护时降级：<br>**A 高纯度/单股流动性**：`healthy_ratio_tradable >= 0.45` 且 `median_morning_amt_20d >= 1.0e8` 且 `eff_healthy_count >= 3.5`；<br>**B 独立宽度**：`eff_healthy_count >= 5.0` 且 `healthy_ratio_tradable >= 0.30` | 11-09 静态 **144 active / 62 dormant / restored=0**；降级 27，核心 5 概念与 9 个概念哨兵全保活；`Ind-1+Con-A2=203`、`Ind-2+Con-A2=198`（静态），120 日均值约 207/202 |
| **`Con-B`（严格追加纯度/集中度降级）** | **严格追加（零放回）** | 同 `Con-0` | 保留 `Con-0` 全部 `dormant` 不变；**仅对 `Con-0` 的 171 个 `active_core` 追加降级**，满足任一即降为 `dormant`：<br>① `healthy_ratio_tradable < 0.25`（ST/停牌口径；并列 `healthy_ratio_all` 诊断）；<br>② `top3_amt_share > 0.60` 且 `ex_top3_healthy_count < 3`；<br>③ `eff_healthy_count < 2.0` | 纯内部质量/集中度诊断；11-03 预检只砍 **5 个**（166 active），与 Ind-1 组合 **227**，**不满足 120–200**，不能当候选臂 |
| **`Con-C`（独立稀释切分 + 质量追加 + 同义簇诊断）** | **分轨重切 + 追加降级** | 同 `Con-0` | 先执行 `Con-A`（概念内 `eff_morning_amt_20d` 切后 `35%`），再对其剩余 `active_core` 追加 `Con-B` 的质量降级；并单独统计剩余活跃池按 **`Jaccard >= 0.70`** 折叠同义马甲后的“去重有效概念数” | 11-03 预检 **134 active**，质量追加 0 刀；与 Ind-1 组合 **195**（总数过，但概念 134 超出 65–125 参考线）；只作诊断，不作概念上限门禁 |

---

## §4 · 五张诊断报表与零标签常识门禁

执行脚本后落盘 `data/_replay/node2_sector_debias_census_v2.json`（不入库）并在终端输出五张报表：

1. **分轨全景分布表**：分别列出 `Ind-0/1/2`（120 日 P10/P50/P90/均值）与 `Con-0/A/A2/B/C`（静态截面计数与过滤率、`restored_dormant_count`），以及二者组合后的总 `active_core` 规模是否落入 **`120 ~ 200`**。
2. **集合重叠与真跨界体检表（B1 专项）**：
   * 统计 `industry_t` 中 $\text{Overlap} \ge 0.95$ 的父子对数量（验证折叠后 `leaf_industry` 两两交集严格为 `0`）；
   * 列出 `concept_universe` 中 $\text{Jaccard} \ge 0.70$ 的全部同义/马甲概念对；
   * 抽样列出叶级行业与热门概念之间 $\text{AmtOverlap} \ge 0.30$ 但 $\text{Overlap} < 0.95$ 的**真跨界 Top-20 对**（核验类似“陶瓷 $\cap$ 电子元件/半导体材料”这类跨界牵引被客观捕捉，未遭错误折叠）。
3. **概念水分拆解与新增降级 Top-25 名单**：对比 `Con-0` 的 171 个活跃概念，列出在 `Con-A / A2 / B / C` 中被降级为 `dormant` 的代表性前 25 个概念（附 `n_members`、`tradable_constituent_count`、`valid_close_count`、`healthy_ratio_tradable`（别名 `healthy_ratio`）、`healthy_ratio_all`、`eff_healthy_count`、`median_morning_amt_20d`、`top3_amt_share`、`ex_top3_healthy_count`），供人工直接审验是否确属蹭概念或低容量杂糅板。
4. **核心主线零误杀哨兵表**：预置 **22 个**高容量核心主线板块（13 个叶级行业哨兵 + 9 个核心产业概念哨兵：消费电子、人工智能、MLCC、存储芯片、光通信、军工信息化、生物疫苗、仿制药、医美），核查 `Ind-1/2`（120 日留存率）与 `Con-A/A2/B/C`（截面留存状态）。
5. **叶级行业 120 日量能周期弹性表**：仅在合规的 `leaf_industry` 120 日序列上，对比全市场放量 20% 日与缩量 20% 日的 `veto_shell` / `active_core` 分布变化。

### 零标签结构常识门禁与红线声明

* **结构合理性门禁**（仅用于判断新口径是否值得进入下一步 fresh PIT 验证）：
  1. **只审合计**：叶级行业（`Ind-*`）与概念（`Con-*`）最优臂组合后，合计 `active_core` 落在 **`120 ~ 200`**（本版选择；概念 65–125 仅作描述性参考，不单独否决；若改为双重门禁，则 `Con-C` 134 直接失败，候选只剩 `Con-A`）。**合计口径默认只算 Ind+Con**；`excluded_meta` 不参与。若按全 339 口径，11-03 需再加 3 个 active（2 style + 1 industry_x），`Con-C` 组合为 198，仍在区间；`Con-B` 为 230，仍失败；
  2. 核心主线哨兵在 `veto_shell` 误杀率为 **`0%`**，叶级行业哨兵 120 日 `active_core` 留存率 **$\ge 95\%$**，核心概念哨兵在静态截面上零误降级；**22 个**哨兵代码（13 叶级行业 + 9 概念）必须在跑 Step 3 前冻结，禁止看到结果后调整；
  3. 人工抽检新增降级 Top-25 概念，主体确为重叠蹭概念、头重脚轻或低纯度冷门板。
* **严格禁止直接合入生产（OOS 与 PIT 铁律）**：
  * 即使某组对照臂在本次诊断中完美通过上述结构门禁，**也仅证明口径数学自洽、结构合理，绝不构成直接改写 `defensive_supply.py` 或合并生产的依据**；
  * 概念轨规则合入生产的唯一前置条件：先落地**每日 PIT `block_gn.dat` 快照归档 + 每日 `13:30` 全市场增量采集**，并在全新的 **fresh window（按红线 §3.1，$\ge 60$ 个真实交易日；若用 15–20 日只能作影子观察，不能作合入证据）** 上完成独立前瞻登记与验收。

---

## §5 · 实施步骤与动态验收清单

| 步骤 | 操作内容 | 涉及文件 | 验收标准 |
| :--- | :--- | :--- | :--- |
| **Step 1 · 扩展只读诊断脚本** | 在 `scripts/census_node2_sector_tiers.py` 增加 `--debias-audit`、`--concept-membership-date`、`--concept-market-date`；保持默认无参数行为不变；实现四类宇宙切分、`Overlap/Jaccard/AmtOverlap` 计算、轨道 I（120 日叶级行业）与轨道 II（静态概念截面）完全分离输出；`T00/T0703/T0805` 落 `unmapped` | `scripts/census_node2_sector_tiers.py` | 用**固定参数**（`--start 2026-05-15 --end 2026-11-09 --panel data/_replay/v7_panel.parquet --constituents data/_replay/tdx_board_constituents.json`）与 Stage 0 JSON 比较；不得用默认 `--days 120` 代替固定窗口；`--debias-audit` 输出含 `pit_scope`、`pit_warning`、两个 concept 日期与 `unmapped` |
| **Step 2 · 编写确定性不变量单测** | 新建 `tests/test_census_sector_debias.py`，强制覆盖六项断言：<br>① **折叠叶级互斥**：`leaf_industry` 上每股 $k_i^{\text{leaf}} \equiv 1$，任意两叶级行业交集为空；断言分区为 **108 + 21 + 206 + 4 = 339**，且 `T00/T0703/T0805` 在 `unmapped`；<br>② **概念全集守恒**：仅在未过滤的 206 `concept_universe`（排除 3 `style` + 1 `industry_x`）上，校验 $\sum_b \text{eff\_morning\_amt\_20d}(b) \approx \sum_i \text{avg\_morning\_amt\_20d}_i$（误差 $< 10^{-6}$）；<br>③ **分母口径锁定**：合成含 ST/停牌/低流动性/缺收盘股的板块，验证 `tradable_constituent_count` 严格排除 ST 与停牌且 `healthy_ratio_tradable` 分母正确；并断言 `healthy_ratio_all = healthy/n_members` 与 `healthy_ratio_tradable` 可区分，输出别名 `healthy_ratio` 与主键一致；<br>④ **集合关系精确度**：合成严格父子、同义马甲、少数大票真跨界三组板块，验证 `Overlap / Jaccard / AmtOverlap` 分类全中；<br>⑤ **追加降级零放回**：验证 `Con-B` 的 `active_core` 严格是 `Con-0` `active_core` 的子集，绝不放回任何 `dormant`；<br>⑥ **13:30 防泄漏**：篡改当日 `13:35–15:00` 行情，$\max|\Delta| = 0$ | `tests/test_census_sector_debias.py` | 新增单测全部通过；全仓既有回归套件运行 `$PY -m pytest -q`（**动态全绿断言，不写死历史测试总数**） |
| **Step 3 · 运行只读诊断与人工审验** | 执行 `$PY scripts/census_node2_sector_tiers.py --debias-audit --start 2026-05-15 --end 2026-11-09 --concept-membership-date 2026-12-02 --concept-market-date 2026-11-09`，审阅五张报表、真跨界清单与概念新增降级 Top-25 | `data/_replay/node2_sector_debias_census_v2.json`（不入库） | 形成书面结论：确认分轨去偏方向有效，并锁定待进入 Stage 3 fresh 检验的候选口径；概念轨只读，不参与合入 |
| **Step 4 · 挂接 Stage 3 Fresh PIT 前置任务（条件推进）** | 仅当 Step 3 结构合理时，另立独立工单：① 上线每日 PIT `block_gn.dat` 归档与 `13:30` 增量采集；② 在 `defensive_supply.py` 新增显式字段 `tradable_constituent_count`（并单测）；③ 在 fresh window 上做影子前瞻对比 | 独立后续工单，本轮不改 `src/got/` | 生产 `v2` 与 `v5_defensive` 现有影子路径本轮零侵入；合入证据窗口按红线 ≥60 日，15–20 日仅作影子观察 |