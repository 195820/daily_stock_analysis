# GOT Node6 v3 整体变革计划（短名单孔径 + AI 证据供数 + 回测定参）

> 日期：2026-11-18（审核后修订 v2）
> 锚点：`f784707`（Node 2 `ma60_bias` 短名单主键转正）+ 工作区 Phase 3 闸门消融清理
> 性质：**Node 6 选择核心整体替换 + Node 4 AI 新闻归属供数**；三参数（硬否决集 / A6 形态 / N）由预注册回测决定，不预设。
> 关联计划：[`.qoder/plans/Node2因子校准与Node6闸门清理_c80d9a3c.md`](../../../../.qoder/plans/Node2因子校准与Node6闸门清理_c80d9a3c.md)
> 关联报告：`GOT_NODE6_GATE_ABLATION_REPORT_20261118.md`、`GOT_NODE2_MA60_RANKING_PROMOTION_20261118.md`
>
> **2026-11-23 裁决（覆盖下游条款）**：v2 不作基准；Phase 4 生产影子作废；v3 回测达稳定胜率/收益即直接切换。
> 执行入口改走 [`GOT_NODE6_V3_DIRECT_SWITCH_IMPL_20261123.md`](GOT_NODE6_V3_DIRECT_SWITCH_IMPL_20261123.md)；
> 旧预注册正文不再修改（保留其 `protocol_sha256`），新判定另用 direct-switch 预注册。

## 修订记录（2026-11-18 审核后）

| 项 | 修订 |
|---|---|
| H1 OOS 切分 | 改为**逐层切分**：价格层沿用 Phase 6c 的逆时间切分；证据层 32 日无时间 OOS，只作描述性 block CI，OOS 由生产影子承担；写明功效下限 |
| H2 埋伏漏斗删除 | 与“否决集回测”解耦，登记为**结构性政策决策**（签字项），不引用 post-hoc 池准入读数；否决集数据规则与“不可测→移出决策路径”的政策反转分开写 |
| H3 仓位替代 | 写明当前公式全貌（含 `0.1*avg_confidence`、dwell、transition、risk_budget、clip 0.8）；给出 v3 替代公式与 Node 1 `position_limit` 接线交付物/测试 |
| 中 1 | Phase 0 只落不依赖 Phase 2 的观测字段；`evidence_score`/`score_contributions` 标为 Phase 2 字段或影子评分器 |
| 中 2 | Phase 1 回测数据写明：`node4_raw_news` 42 日、A6 35 日、交集 32 日；需重跑 LLM 归属，预注册抽样与成本 |
| 中 3 | B1（v2 重建）降为诊断臂；离线总闸门改为 v3 vs B0；真实 v2 对比由 Phase 4 双跑承担；加保真度预检 |
| 中 4 | “不可测→移出决策路径”与消融预注册“insufficient_power→保留”冲突；改为**全部列签字**的政策反转，默认保留 |
| 中 5 | N 回测显式检验截断是否仍 protective，不默认继承 v1 结论 |
| 中 6 | screener `sector_score=strength` 消费点写明：本计划保留为事实字段，替换另立 |
| 低 | `_is_hard_exclude` 全函数删除；G1 口径改为 69 归档日/51 可分析日；N 边际定义改为“第 N 名自身”+相邻网格差；H 残差加 embargo；selected→unknown 附预算占比量化 |

---

## 0. 结论与目标

**Node 2 = 抓得到（K=30 短名单是唯一召回交付）；Node 4 = 证据供数（AI 把新闻归属到短名单板块）；Node 6 = 判得准 + 管得住（只在短名单内评分/否决/选 N，不建补偿筛选层）。**

本计划做三件事：

1. **Node 6 换核心**：删除“主线组全量扫描 + 埋伏独立漏斗 + strength 重排/门槛”，改为“短名单孔径 + 单一证据评分 + 回测定否决集 + 回测定 N + 组合层风控”。
2. **Node 4 加 AI 归属**：保留全局 12+8 条叙事通道；新增“LLM 读新闻簇 → 归属 K=30 白名单”的板块证据通道；不做关键词/embedding 预筛作为主路径。
3. **三参数由数据决定**：硬否决集、A6 形态（R/G/H）、N 全部由预注册回测给出；代码只实现机制，不写死答案。

**Node 6 的 KPI 不是召回**：选中集前向超额（T+5/10，vs 全宇宙与 vs 短名单）、胜率、边际第 N 名贡献。Node 2 召回单独报告，不混算。

**两类结论必须分开写**：
- **数据结论**：protective / harmful / null / insufficient_power；
- **政策决策**：null/inert/insufficient_power 的闸门是否移出决策路径——这是架构政策，不是数据结论，需逐项签字（§9）。

---

## 1. 当前状态与证据边界（先读）

| 项 | 现状 | 证据 |
|---|---|---|
| Node 2 短名单 | `ma60_bias` 主键，K=30；`GOT_NODE2_MA60_RANKING=0` 回退旧四因子 | `f784707`、`node2/constants.py:235-245` |
| Node 2 召回 | quiet8 15.8%（OOS 16.6%），距 80% 缺口 64pp；52 因子 0 过闸；`c_ma60_bias` 仅抬召回、top5 超额 −0.37%~−0.74% | `GOT_NODE2_PHASE6C_PREREGISTRATION`、`GOT_NODE2_FACTOR_HORIZON_REPORT_20261117` |
| Node 6 闸门消融 | 51 个可分析日 = v1 桶时代 50 + v2 lane 1；**0 个闸门达退役线**；TOP-N 截断 protective −1.12pp；G1 在 69 个归档日 0 次激活；G4 null；池准入反向（post-hoc，报告明示“不据此改代码”） | `GOT_NODE6_GATE_ABLATION_REPORT_20261118` |
| 归档可用性 | `board_ohlcv_cache` 358 板 × 581 日（含 up/down_count）；`agent_glue` 35 日；`node4_raw_news` 42 日（2026-08-24~11-16）；两者交集 **32 日**；**20261116 归档由 `348d51e` 产出，早于 v2 候选接线 `92d77d3`，不能代表当前 Node 6** | `data/_replay/`、`meta.json`、SQLite `node4_raw_news` |
| Node 4 | 全局 12 条标题短名单 + 8 条产业召回；`GOT_NEWS_READING_ARCH=flat` 缺省；cluster 路径已存在但未默认；12 条不是覆盖目标 | `catalyst_config.py:286/328/380`、`news_retrieval.py` |
| A6 | 已转正；用户确认此前测试通过；本计划**不改 A6 评分机制**，只补输入覆盖 | `verification.md` 2026-09-17 条 |

**结论边界**：v2 生产候选路径尚无可用归档日；本计划所有“当前行为”判断来自代码 + 离线重建，不来自 v2 生产读数。首次真实 v2 日由 Phase 0 产出。

---

## 2. 目标契约

### 2.1 Node 6 v3 契约

**孔径**：
- 候选 = `_pre_rank_features(features, candidate_universe)` 的 K=30 ∪ 持仓（持仓只做 hold/reduce 风险标注，不参与新买）。
- **禁止**任何 `features` 全量扫描按 `lane_hint` 选板块；`lane_hint` 只作角色/风险标签。
- `MAX_GLUE_CANDIDATES` → K + 持仓数，硬裁剪；mandatory 优先级：持仓 > 短名单顺序。

**评分（互斥模式，禁止双重计分）**：

| 模式 | 评分输入 | A6 角色 |
|---|---|---|
| **R（raw-only）** | Node 3 资金项 + Node 4 催化项 + Node 5 情绪项（家族级） | 只做 board_code 映射/relations/family |
| **G（glue-only）** | A6 每板块 `strength` | 映射 + 融合评分 |
| **H（hybrid 残差）** | R 分数 + A6 对 R 的 train 窗残差 | 映射 + 残差项；可选，默认不启动 |

- 评分 = 可用证据项等权平均；**缺失 = 0.5 中性、固定分母**；`strength` 不进评分；`ma60_bias` 只作孔径排序，不二次计分；tie-break 用短名单顺序。
- 每板块归档 `evidence_score`、逐项贡献、`match_method`/`confidence`。

**否决**：回测决定（数据结论），但“null/inert 是否移出决策路径”是政策决策（§6.2、§9）。候选集见 §6.2；判定式见 §6.2。

**选择**：
- 按 `evidence_score` 排名，取前 N（N 回测决定）。
- 组合约束：家族集中度上限（默认每家族 ≤2，可配置）、仓位见下。
- 分类：`actionable`（前 N 且过否决）/ `caution`（其余）/ `exclude`（被否决）。

**仓位（H3 修订，必须写死）**：

当前实现（删除对象，全貌）：
```python
position = 0.4 + 0.08 * actionable_count + 0.1 * avg_confidence
position *= dwell_coeff          # REGIME_DWELL_SCALE
if regime.transition_count >= 5: position *= 0.8
position = min(position, regime.risk_budget)
return clip(position, 0.0, 0.8)
```
且 Node 1 `market.position_limit`（schema 范围 0.2–1.5）**当前未接入** `final_position_limit`（`aggregator.py:416-419`、`4965`；schema 注释亦为“参考值，当前不参与”）。

v3 替代公式（Phase 2 交付物，不得留空）：
```python
# market.position_limit 已含 vol_adjusted × regime_scale（0.2–1.5）
# v3 只保留振荡惩罚，避免与 Node1 regime_scale 重复计权
pos = float(getattr(market, "position_limit", None) or 0.0)
if pos <= 0.0:
    pos = min(0.5, float(regime.risk_budget))      # 缺失降级，记 warning
if regime.transition_count >= 5:
    pos *= 0.8
pos = min(pos, regime.risk_budget, 0.8)            # 上限 0.8 先沿用旧行为
return clip(pos, 0.0, 1.0)
```
- **删除** `actionable_count` 与 `avg_confidence` 两项：仓位不再随 actionable 数量上升。
- **不乘** Node 6 dwell 表：Node 1 `position_limit` 已含 `regime_scale`，再乘会双计。dwell 读数保留为观测字段。
- 接线交付物：`aggregator.py` 的 `final_position = position_limit` 改为 v3 公式；同步修正 schema 中“当前不参与”的注释；新增 `node6_v3_policy.position_formula` 版本号。
- 测试：actionable 数量 1 vs 12 仓位相同；`position_limit=0.2/0.8/1.2` 的裁剪；缺失降级；过渡惩罚；clip。

**输出**：`SectorIntel` 兼容字段 + 新增 `selection_rank`、`evidence_score`、`score_contributions`、`selection_source`、`veto_reason`、`policy_version`；`composite_score` 在 v3 等于 `evidence_score`。

### 2.2 Node 4 v2.5 契约（AI 归属供数）

- **Pass 1 全局通道**（与 Node 2 并行）：7 源采集、跨日补读、12 条标题短名单 + 8 条产业召回、全局事件抽取 —— 保持不变。
- **Pass 2 板块通道**（Node 2 后、Node 6 前）：
  1. 聚簇：`news_retrieval.index_news_clusters()`（机械去重，判定不看关键词）。
  2. 分片：按簇数/token 预算切分，保证每簇恰好被一片读到（**不按关键词/实体/日龄切**）。
  3. 粗归属（AI）：每片把“簇 × K=30 白名单”交给 LLM，输出簇影响的 `board_code` + relevance/direction/impact/confidence。
  4. 合并（机械）：`(board_code, cluster_id)` 去重；单簇归属上限（默认 6）；冲突标记。
  5. 细审（AI）：按板块批（默认 10 板块/次），keep/drop + 最终方向/影响/置信度；每板块保留 top 1–2。
  6. 输出 `NewsContext.board_news_evidence` + `board_attribution_coverage`；A6 以新增输入区块消费，机制不变。
- **护栏**：板块白名单、cluster_id 白名单、证据闭包、负面新闻全量判定、temperature 0、prompt hash、响应归档、分片失败重试/`unread_clusters`、日级 `day_void` 回退。
- **预算**：粗归属用便宜模型，50 簇/片约 6–10 次；细审 3 次；总调用约 10–13 次/日；超预算即降级，不无限重试。

### 2.3 身份层（所有证据共用的唯一映射）

- canonical ID = Node 2 `SectorDetail.code`。
- 匹配级联与置信度：
  1. A6 `relations.board_code` — **1.0**
  2. `normalize_sector_name` 精确 — **0.95**
  3. `sector_name_variants` 别名 — **0.85**
  4. `BoardNameResolver.resolve_with_kind` — **0.75**
  5. `_match_sector` 受控子串 — **0.4，仅诊断，不进评分**
  6. 未命中 → `unmatched_evidence`
- 评分项准入：`match_confidence ≥ 0.75`；每项按日统计覆盖率；低于阈值该项整体置 0.5 并标记 `term_disabled_insufficient_coverage`。
- 归档 `board_identity.json`（code/name/aliases/family/match_sources）+ `unmatched_evidence`；不允许仅凭名称新建板块，不混用行业/概念 taxonomy。

---

## 3. Phase 0：契约冻结与观测（0.5–1 天）

**目标**：让后续回测与切换建立在冻结契约和可复算归档上；本阶段**零决策改动**。

1. 写预注册：`GOT_NODE6_V3_PREREGISTRATION_20261118.md`
   - 逐层 OOS 切分、候选否决清单、A6 R/G/H 三臂、N 网格与边际定义、判定式/符号、block 长度、BH 家族、数据边界、功效下限、停止规则。
   - 先冻结再跑；运行后不得改口径（可追加更正追记）。
2. 观测字段（**只落不依赖 Phase 2 的字段**）：
   - Phase 0 可落：`selection_source`（group/holdings/pool/shortlist）、`shortlist_rank`、`ma60_bias`、`policy_version`（v2）、`screener_drop_by_lane`、`board_identity`、`unmatched_evidence`。
   - Phase 2 才存在：`evidence_score`、`score_contributions`、`veto_reason`（v3 否决）。
   - 若要在 Phase 0 就落 `evidence_score`，必须实现**影子 R 评分器**（只计算/归档，不参与决策），并单测证明 v2 决策逐字节不变；否则 Phase 0 该字段允许为空，验收按“可空字段”处理。
3. `node6_v3_policy` 骨架：字段齐全，默认仍走 v2；`GOT_NODE6_CORE=v2`。
4. 测试：字段落盘、policy 读取、v2 路径逐字节不变（golden diff）。
5. 跑一次 `python main.py --got`（timeout 0），产出**首个真实 v2 候选日**，确认观测字段可用。

**验收**：预注册冻结；Phase 0 字段齐全（`evidence_score` 可空或影子）；v2 决策零变化；首个 v2 日归档可读。

---

## 4. Phase 1：Node 4 AI 归属（2–3 天）

**目标**：为 K=30 提供逐板块新闻证据；不改变全局 12+8 通道。

**交付**：

1. 新模块 `src/got/news_attribution.py`：
   - `build_board_context(shortlist)`：code/name/aliases/family/一句话描述（只作标签空间，不作查询过滤）。
   - `make_attribution_shards(clusters)`：机械分片，覆盖不重不漏。
   - `attribute_shard(shard, boards)`：LLM 粗归属，JSON + evidence closure。
   - `merge_attributions(results)`：去重/上限/冲突标记。
   - `review_board_attributions(merged, boards)`：LLM 细审，按板块批。
   - `run_attribution(raw_news, shortlist, as_of)`：async 入口，写 trace + 归档。
2. orchestrator：Node 2 完成后、A6/Node 6 之前调用；回放模式读归档，不联网。
3. `NewsContext` 增 `board_news_evidence`、`board_attribution_coverage`、`attribution_trace`。
4. A6 prompt 增 `board_news_evidence` 区块（开关 `GOT_A6_BOARD_NEWS=1`，默认 0；先作为回测臂）。
5. 护栏：白名单、证据闭包、负面新闻、单簇上限、`day_void`、`unread_clusters`、temperature 0、prompt hash、响应归档。

**回测数据（中 2 修订，必须写明）**：

| 数据 | 覆盖 | 用途 |
|---|---|---|
| `node4_raw_news` | 42 日（2026-08-24~11-16，16,607 行） | AI 归属重跑的唯一原料 |
| `agent_glue` | 35 日 | A6/G 模式对照 |
| 两者交集 | **32 日** | 有 A6 的 A6 vs R 对比上限 |
| 现有 `board_news_evidence` 归档 | **0 日** | 必须重跑 LLM，不能假装已有 |

- 预注册抽样：从 42 日中按市场 regime/情绪分层抽 **20 日**（不足 20 用全部）作 Phase 1 闸门样本；32 日交集用于 A6 对照。禁止看完结果再换样本。
- 成本：20 日 × 10–13 次 ≈ **200–260 次调用**；全 42 日 ≈ 420–550 次；超预算则只跑预注册样本。
- 可复现：temperature 0、prompt 版本 + hash、模型版本、响应全量归档；raw news 已归档，可重放。
- 若 LLM 不可用/预算不足：Phase 1 闸门判“未评估”，不得用 `_match_sector` 结果冒充 AI 归属。

**指标与闸门**：

- `board_attribution_coverage@30`、`attribution_precision`（抽样 50 对）、`negative_coverage@30`、`unread_clusters`、`llm_calls`/`latency`/`tokens`。
- 臂：现有全局 12+8（A0）/ 仅聚簇+AI 粗归属（A1）/ 粗归属+细审（A2）。
- **闸门**：覆盖率 ≥60%、抽样精度 ≥80%（预注册；未达则迭代 prompt/分片，不进入 Node 6 催化剂项）。

**不做**：不做关键词/embedding 预筛主路径；不做 30 次 per-board 调用；不复用 `glue_pipeline` 的 L1 embedding top-K 作为候选筛（失败点）；只复用其证据闭包/单事件上限/day-void 护栏。

---

## 5. Phase 2：Node 6 v3 核心（3–5 天）

### 5.1 模块

```
src/got/node6/
├── aperture.py    # 短名单装配 + 持仓 carve-out + 硬上限
├── identity.py    # canonical code + 匹配级联 + 覆盖率
├── evidence.py    # Node1/3/4/5 + A6 证据包；R/G/H 互斥
├── risk.py        # 回测否决集 + 风险特征（默认权重 0）+ 家族上限
├── score.py       # 单一评分 + 逐项贡献
├── select.py      # 排名 / 分类 / 仓位约束
└── output.py      # Node6Decision / 归档结构
```

- `aggregator.py`：保留宏观 regime、矛盾、跨节点共振、分歧摘要；选择部分委托新模块；仓位公式按 §2.1 替换并接线 Node 1 `position_limit`。
- `SectorIntel`：新增字段；`composite_score` 在 v3 = `evidence_score`；保留旧字段供 Phase 2 兼容。
- policy：`node6_v3_policy.yaml`（或 constants）；`GOT_NODE6_CORE=v2|v3`；`policy_version` 落归档。

### 5.2 配套下游（防止召回在 screener 被二次丢弃）

- screener `_extract_got_universe`：资格只认 `actionable_names` + `selection_role`；`lane_hint` 只决定 DDE 策略，不再做 `mainline/launch/ambush` 资格门。
- **`sector_score` 契约（中 6 修订）**：`stock_screener.py:1151/1169` 当前把 `strength_score` 写入 `sector_score`，并在 `:681` 参与个股评分。本计划**保留 `sector_score = strength_score` 作为“技术事实”字段**，不把它当作板块选择/排序/门槛；若后续要改为 `evidence_score`，属 Phase 2 个股评分口径变更，必须另立预注册，不在本计划内偷换。
- Phase 2 `_stype_to_role`：`selection_role` → 现有预算角色；默认 `selected` → `unknown`（0.55 保守档），**不默认给主线 1.0**；D3 分道预算的正式替换另立（Phase 3 原计划消融项）。
- `ambush_pool` 兼容：v3 设为“选中且催化待兑现”的板块列表（或空）；Phase 2 的 `actionable_names` 逻辑不变。

### 5.3 测试

- 孔径：短名单为唯一超集；无全量 lane 扫描；mandatory 优先级；硬上限。
- 身份：A6 优先、exact/alias/resolver、substring 不进分、未命中留痕。
- 评分：R/G/H 互斥；缺失=0.5；strength 不参与；tie-break 短名单顺序。
- 否决/N/仓位：可注入 policy；计数公式删除；家族上限；**仓位与 actionable 数量解耦**；`position_limit` 接线/缺失降级/裁剪。
- golden diff：v2 路径默认逐字节不变；v3 路径可回放。
- 冒烟：`tests/test_aggregator_run_smoke.py`。

**验收**：单测全绿 + golden diff + 冒烟；生产默认仍 v2，不切。

---

## 6. Phase 3：预注册回测（2–3 天）

### 6.1 逐层数据与 OOS 切分（H1 修订）

| 层 | 数据 | train | OOS | 说明 |
|---|---|---|---|---|
| **价格层** | 581 日缓存 | `2026-08-01~11-14` ∩ 缓存（约 58 日） | `2024-06-18~2026-07-31`（约 516 日，时间更早，按先例视作 OOS） | 沿用 Phase 6c 逆时间切分；用于 N/否决中不依赖 A6 的臂 |
| **证据层（A6）** | 32 日交集 | 32 日全部作 train/描述 | **无时间 OOS** | 32 日无法切出 58 日 train；只做描述性 block CI；OOS 由 Phase 4 生产影子承担 |
| **证据层（Node3/4/5 无 A6）** | 51 日归档 | 51 日全部作 train/描述 | 无时间 OOS | 同上；与 Phase 3 消融同口径 |
| **生产影子** | ≥10 个 v2 交易日 | — | 新交易日 | 证据层唯一真正的 OOS；v3 vs v2 的真实配对 |

- **功效下限**：32 日、块长 5 → 约 6 个独立块；预注册最小可检测效应（MDE），并在报告中明示“不足则结论=证据不足”。
- **embargo（H 臂）**：train 最后一日 + T+5 标签退出日必须严格早于 OOS 首日；参照模型探针预注册 L72。
- 标签：T+5/10/20 收盘收益；block bootstrap 块长 = horizon；seed 42。
- 基准：**B0 = 短名单等权（无 Node6 精度）**；B1 = 当前 v2 重建（仅诊断）；v3 = 新核心。
- **总闸门顺序**：先 v3 vs B0（Node6 是否加值）；真实 v2 对比在 Phase 4 双跑（唯一可信的 v2 分母）；B1 不作为离线闸门。

### 6.2 三参数回测

**（1）硬否决集（数据结论）**

候选：G1 ★★★利空、数据无效/停牌、过热准入、拥挤黑名单、防买顶、`_is_hard_exclude`（**全函数**：`composite<40` + `late_stage/mature_exhausted` 且 capital/news divergent/negative；注：A6 后 capital/news 恒 neutral，第二支路多数 inert）、贴高入口约束。

$$\Delta = E[r \mid \text{被否决}] - E[r \mid \text{保留}]$$

- protective：$\Delta<0$ 且 CI 上界 $<0$；
- harmful：$\Delta>0$ 且 CI 下界 $>0$；
- null / inert / insufficient_power：**数据不作处置结论**。

**数据结论 vs 政策决策（H2/中 4 修订）**：

- 消融预注册的政策是“insufficient_power → 保留”（无证据 ≠ 证明无害）。
- v3 的结构政策是“null/inert/insufficient_power → 移出决策路径，降为特征/告警”。
- 这是**政策反转**，不是数据结论。必须逐项签字（§9 表），不能只对 G1 例外；未签字时默认沿用“保留”。

**（2）A6 形态**

- 臂：R（raw-only）/ G（A6 strength）/ H（raw + A6 残差，可选）。
- 固定 N=10 主读（隔离 N 交互）；N∈{5,12} 敏感性。
- 覆盖率门槛：A6 对短名单覆盖 <60% 的交易日不计入主比较；不足则结论为“证据不足”。
- 判定：T+5/T+10 选中集超额 CI 下界最高；若接近，按“更少机制”优先（R > G > H）。
- H 残差：只在 train 拟合；embargo 同 §6.1；不稳定的残差臂直接停止。

**（3）N**

- 网格：{3,5,8,10,12,15,20,30}；N=30 = 全短名单参照。
- 两层：价格层（581 日，短名单顺序）与证据层（32 日，v3 评分）。
- 指标：top-N 等权前向超额（vs 宇宙、vs 短名单）、胜率。
- **边际定义（低修）**：
  - `marginal_pick_N` = 第 N 名板块自身的前向超额（逐票口径）；
  - `marginal_grid_N` = r(top N) − r(前一个网格 N')（相邻网格差）；
  - 两者都报告；决策以 `marginal_pick` 为主，避免“N−1 不在网格”的歧义。
- 规则：
  1. 候选 N = top-N 超额 CI 下界 >0 且胜率不低于前一个网格 N'；
  2. 多个候选取 CI 下界最高；接近取较小 N；
  3. `marginal_pick_N` 转负且 CI 不含 0 → 截断在该名次之前；
  4. 全网格无 CI>0 → 结论“该评分在短名单内无可测宽度收益”，不强行选 N。
- **截断外效度（中 5）**：显式比较“v3 top-N” vs “N=30 全短名单”；若截断不再 protective，不继承 v1 的 TOP-N 保护性结论，按 N 规则重新定。
- BH 家族按 N 校正；N=10 主读，其余敏感性；禁止看完结果再挑 N。

**（4）总闸门**

- 离线：v3 vs B0，T+5/T+10 选中集超额（vs 宇宙）配对差 CI 下界 >0（chosen N）；胜率不降。
- B1 诊断：重建 v2 在 20261116 归档上跑一遍，与归档 unified 对账；因归档是 cutover 前产物，**预期不一致**，只用于量化重建误差，不作为闸门。
- 真实 v2 对比：Phase 4 双跑；v3 必须在真实配对中不劣于 v2（CI 下界 >0 为强闸；若仅点估计不劣，登记并延长影子）。
- 未过闸：不切生产；只在 train 窗按预注册迭代评分规格，或保留 v2。
- Node 2 召回（quiet8/abs8）单独报告，**不是 v3 闸门**。

### 6.3 产物

```
scripts/audit_node6_v3_design.py --stage veto|a6|n|compare
data/_replay/node6_v3_veto.json
data/_replay/node6_v3_a6.json
data/_replay/node6_v3_n.json
data/_replay/node6_v3_compare.json
docs/got/plans/GOT_NODE6_V3_BACKTEST_REPORT_20261118.md
tests/test_node6_v3_backtest.py（符号/配对 CI/边际 N/覆盖率掩码/无前视/embargo）
```

---

## 7. Phase 4：生产影子（≥10 个 v2 交易日）

- `GOT_NODE6_CORE=v3` + v2 双跑；两套 selected/veto/归因归档。**这是证据层唯一的真实 OOS，也是 v3 vs v2 的唯一可信配对。**
- Node 4 AI 归属按 Phase 1 闸门决定是否开启；A6 输入区块按 Phase 3 结果决定。
- 影子期不改决策；只比较 v3/v2/B0 的 selected、N、veto 计数、证据覆盖率。
- **闸门**：≥10 日；无阻塞性偏差（v3 候选为空、证据全缺失、screener 丢弃 actionable、成本超预算）；影子读数与离线同向；v3 不劣于 v2。
- 若 v3 在影子期连续跑输 B0/B1，停止切换，回到 Phase 3 迭代。

---

## 8. Phase 5：切换与删除（含政策签字）

1. 默认 `GOT_NODE6_CORE=v3`；保留 `=v2` 一个 release 作回滚，随后删除。
2. 删除旧路径（一次性 commit，**以 §9 签字为前提**）：
   - `_build_groups_from_features`（选择职能）、`_LANE_GROUPED`、`_lane_details`；
   - **埋伏独立漏斗 G2/G3/G4 + 蓄水池准入**：登记为**结构性政策决策**（单一孔径、无补偿筛选层），**不引用 post-hoc 池准入读数**；若签字不通过，保留独立漏斗，不删；
   - `score>=50`、`_is_hard_exclude`（全函数）、`_rank_score_of`、`attack_power` 5 档组裁剪；
   - `MAX_GLUE_CANDIDATES=40` 软上限；
   - strength 作为选择/排序/门槛的所有消费点（**不含** screener `sector_score` 事实字段，见 §5.2）。
3. 保留：
   - G1（若签字保留；否则降为告警）；
   - 持仓 hold/reduce/exit（T1-H/thesis）；
   - 家族集中度上限；
   - Node 1 `position_limit`（v3 新接线）+ crash override；
   - A6 融合机制；
   - `candidate_universe` 数据有效性；
   - `diagnostics` 观察（不消费）。
4. 更新 `docs/got/architecture.md`、`verification.md`、CHANGELOG、测试；golden diff 重冻结。
5. 回滚标签：`pre-node6-v3`。

---

## 9. 待签字项（H2/中 4/低修订后全表）

| # | 事项 | 默认（未签字） | v3 提议 | 需要的证据/说明 |
|---|---|---|---|---|
| 1 | G1 ★★★利空否决权 | 保留 | 移出否决权、保留告警 | 69 归档日 0 激活；数据判不了；尾部风险例外需明示 |
| 2 | null/inert 闸门处置政策 | **保留**（消融预注册） | 移出决策路径、降为特征/告警 | **政策反转**；适用：G2、G3、硬拒绝、低分<50、过热准入、cooling 等全部同类项，不只 G1 |
| 3 | 埋伏独立漏斗删除 | 保留 | 删除选择职能，保留观察 | **结构性政策决策**；不引用 post-hoc 池准入读数；若不同意，保留独立漏斗 |
| 4 | A6 形态（证据不足时） | R（raw-only） | R；若 G 覆盖率 ≥60% 且不劣于 R，用 G | H 默认不启动 |
| 5 | N（证据不足时） | 取 CI 下界>0 的最小 N | 同左；无可行 N 不强选 | N=10 主读；禁止事后挑 N |
| 6 | Node 4 模型/预算 | 粗归属便宜模型、细审主模型 | ≤13 次/日；超预算降级 | 20 日样本 ≈200–260 次 |
| 7 | `selected` 预算映射 | `unknown` 0.55 | 同左；不默认主线 1.0 | **签字前量化**：最新 10 日 `lane_budget_split_shadow` 的主线道预算占比；若无产物，用 D3 权重近似并注明 |
| 8 | screener `sector_score` | 保留 `strength_score` 事实字段 | 本计划不改；替换另立预注册 | 避免在 v3 计划里偷换个股评分口径 |

**签字时点**：H2/中 4 的第 2、3 项必须在 Phase 0 预注册冻结前签；其余在 Phase 3 结果出来后签。未签字按“默认”列执行，计划不得默认按 v3 提议删除。

---

## 10. 风险与缓解

| 风险 | 影响 | 缓解 |
|---|---|---|
| 证据层欠功效（32 日、无时间 OOS） | A6 R/G/H 结论不稳 | 预注册 MDE + 描述性 CI + 生产影子作为唯一 OOS；不拿点估计决策 |
| 政策反转被质疑 post-hoc | 预注册公信力 | §9 全表签字；数据结论与政策决策分开写；未签字默认保留 |
| 仓位替代未接线/公式漏项 | 删计数后仓位失控 | §2.1 写死公式 + Node1 接线交付物 + 解耦测试 |
| screener 仍按 lane 丢弃 actionable | 召回泄漏 | 资格门改为 actionable + selection_role；lane 偏斜日回归测试 |
| `sector_score` 暗换口径 | 个股评分漂移 | 本计划保留 strength 事实字段；替换另立预注册 |
| B1 重建不保真 | 总闸门量到重建误差 | B1 降为诊断；离线用 B0；真实 v2 对比放 Phase 4 双跑 |
| Phase 1 无历史归属数据 | 闸门无法评估 | 42 日 raw_news 重跑 + 20 日预注册样本；LLM 不可用则判“未评估” |
| 截断保护性外效度 | 误继承 v1 top-N | N 回测显式比较 top-N vs N=30 |
| 20261116 归档误导 | 错误基线 | 标注 cutover 前 n=1，仅作保真度对账，不作分布结论 |

---

## 11. 时间线与交付

| Phase | 内容 | 预估 | 出口 |
|---|---|---|---|
| 0 | 契约冻结 + 观测 + 预注册 + 签字 1–3 | 0.5–1 天 | 预注册冻结；首个 v2 日 |
| 1 | Node 4 AI 归属 | 2–3 天 | 覆盖率/精度过闸（20 日样本） |
| 2 | Node 6 v3 核心 + 仓位接线 | 3–5 天 | 单测 + golden diff + 冒烟 |
| 3 | 回测定参（逐层切分） | 2–3 天 | veto/A6/N 数据结论；v3 vs B0 过闸 |
| 4 | 生产影子 | ≥10 交易日 | v3 vs v2 真实配对不劣；影子同向 |
| 5 | 切换 + 删除（签字后） | 1 天 | 旧路径删除、文档/测试全绿 |
| 6 | 监控 | 持续 | 周度 selected 超额/胜率/回撤；连续为负回滚 |

**定义完成（DoD）**：短名单为唯一孔径；无全量 lane 扫描；R/G/H 由回测冻结；否决集数据结论 + 政策签字齐全；N 由回测冻结且截断外效度已检验；仓位公式接线且与计数解耦；screener/Phase 2 对齐；旧路径删除；观测/身份归档齐全；测试/文档更新。

---

## 12. 不做什么

- 不在 Node 6 搜索新因子、不扩孔径、不调 K；
- 不把召回责任搬进 Node 6，不建补偿筛选层；
- 不用 strength 做选择/排序/门槛（screener `sector_score` 事实字段除外，见 §5.2）；
- 不用 lane_hint 做资格门；
- 不用关键词/embedding 预筛作为 Node 4 主路径；不做 30 次 per-board LLM；
- 不改 A6 评分机制；不把 A6 与原始证据直接相加（除预注册残差 H）；
- 不用点估计退役/降级闸门；不事后挑臂/挑 N/挑 horizon；
- 不拿 20261116 单日归档当分布证据；
- 不在未签字时按 v3 政策删除埋伏漏斗或反转“不可测→保留”。

---

## 13. 2026-11-23 裁决：直接切换路线

- 用户裁决：**v2 不作基准、删除生产影子、v3 回测稳定胜率与收益即直接切换**。
- 实施计划：[`GOT_NODE6_V3_DIRECT_SWITCH_IMPL_20261123.md`](GOT_NODE6_V3_DIRECT_SWITCH_IMPL_20261123.md)。
- 新预注册：[`GOT_NODE6_V3_DIRECT_SWITCH_PREREGISTRATION_20261123.md`](GOT_NODE6_V3_DIRECT_SWITCH_PREREGISTRATION_20261123.md)
  （旧预注册正文不改，保旧哈希）。
- 本文件 §11 的 Phase 4「生产影子 ≥10 交易日」与 §6.2(4) v2 配对条款**由新预注册覆盖**，不再执行。
- 执行读数与判定：`GOT_NODE6_V3_DIRECT_SWITCH_REPORT_20261123.md`。
