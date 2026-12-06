# GOT Node 6 融合评分实施计划（2026-11-24）

> 性质：**实施计划**，不是预注册结果文件。正式判定前另冻结
> `GOT_NODE6_FUSION_PREREGISTRATION_20261124.md`。
> 上游裁决：2026-11-23 直接切换判定 `hold`（`GOT_NODE6_CORE` 保持 v2）；
> 2026-11-24 用户方向：**LLM 不做同批因子二次汇聚，改为跨 node 比对/语义提取；
> 下游用显式融合模型汇聚**。
> 锚点：`b08b060`（直接切换 hold 报告）+ 当前工作区 Node 6 v3 / A6 回放 / 归档。
> 结论先行：**当前数据量只能做“零训练固定权重 rank 复合”的 pilot，不能训练 GBDT；
> 先建面板、做增量 ablation，再决定是否值得进入 F1 线性模型；本轮不切生产。**
>
> **实施状态（2026-11-25）**：Batch 1/2 已落地——`fusion_features.py` / `fusion.py` /
> `fusion_labels.py` + 面板/评估脚本；面板 66 日 / 1,816 行 / A6 36 日，h5 标签覆盖
> 90.9%。F0 pilot **未过闸**：RankIC −0.111（CI 跨 0）、top5 超额 −0.41%、
> A6 增量 top5 −0.13pp；维持 v2、不启动 F1、不切生产。详见
> [`GOT_NODE6_FUSION_REPORT_20261125.md`](GOT_NODE6_FUSION_REPORT_20261125.md)。
> Node 3 新版 `flow_ratio/divergence/market_flow/position` 已接线；当前归档为更新前
> 产物，这些字段覆盖为 0。**2026-11-25 用户已停止 LLM 供给，v3 前不再跑 v2 GOT**：
> 不靠重跑 GOT 回填历史；历史实时资金字段无法无前视反演。真实新快照对 K30 的
> 名称映射冒烟仅 flow 7/30、position 3/30，覆盖率需另立数据源/映射工作。

---

## 0. 目标、非目标、完成定义

### 0.1 目标

1. 把“融合模型”定义成**确定性评分层**：多源特征 → 横截面分数/排名；
   不让 LLM 再输出最终综合分。
2. 建可复用的“板块-日”面板，统一特征、标签、缺失、时间口径，供离线训练/
   回测/生产推理共用。
3. 先实现 **F0 固定权重 rank 复合**（零训练），回答“融合是否比单一 A6/R 有增量”；
   只有样本足够才进入 F1 Ridge / F2 GBDT。
4. 明确 A6 的角色：**relations/families/confidence 等比对特征进入融合；
   `a6_strength` 只作残差/诊断，不直接入主模型。**
5. 建立防止二次汇聚、数据泄漏、LLM lookahead、多重检验的硬约束。

### 0.2 非目标

- 不做 v2 基准、不做 v3−v2 配对、不新增 `*_SHADOW`、不做双跑。
- 不在本轮改变 `GOT_NODE6_CORE` 缺省（仍 v2）。
- 不训练 GBDT/神经网络（当前样本不足，必然过拟合）。
- 不搜索新因子、不扩 K、不改 v3 threshold/N/veto。
- 不把 `strength_score`/`a6_strength` 直接当融合分（除非显式残差化并签字）。
- 不把 LLM 的 `strength` 和同一批原始因子同时喂进融合模型。

### 0.3 完成定义（DoD）

- 面板构建脚本产出可复现 JSONL/Parquet，含 `date/code/feature*/target*`；
  `n_rows/n_days/n_blocks/coverage/missing_rate` 全量落盘。
- F0 模型卡（feature list + group weights + missing policy + version + hash）冻结；
  F0 回测/ablation 报告产出。
- A6 对比特征提取有单测；`a6_strength` 只出现在诊断/残差敏感臂。
- 融合开关关闭时 v2/R/G 行为零变化；打开时 `select_boards` 只读 `selection_score`。
- 预注册冻结后才允许正式判定；本轮只做 pilot，不切生产。
- 测试、文档、CHANGELOG、README/INDEX 链接同步；无新增影子产物。

---

## 1. 当前事实锚点

### 1.1 数据覆盖（2026-11-24 实测）

| 数据 | 数量 | 用途 |
|---|---:|---|
| `board_ohlcv_cache` | 358 板 × 581 日（2024-06-18 → 2026-11-09） | 标签/价格因子 |
| `data/got_daily/{date}/{market,sector,capital,news,sentiment}.json` | **69 日** | node 特征 |
| `unified.json` | 70 日 | regime / 仓位 / 归档 |
| `agent_glue.json` | **36 日** | A6 生产产物 |
| `data/_replay/node6_v3_a6/*.json` | **36 日**（35 ok + 1 `S1_empty`） | A6 孔径回放 |
| 有价格标签的证据日 | h5 32 日、h10 28 日 | 回测样本 |

结论：**node 特征只有 69 日，A6 特征只有 36 日；有效 h5 时间块约 6–7 个。**
这只能支撑 F0 pilot 和少量参数的 F1，不足以训练非线性模型。

### 1.2 代码锚点

| 模块 | 现状 |
|---|---|
| `src/got/node6/{aperture,identity,evidence,risk,score,select,output,engine}.py` | v3 选择核心；`select_boards` 按 `evidence_score` 排序 |
| `src/got/node6/policy.py` | `scoring_mode` R/G/H；`veto_pack`；`select_n` |
| `aggregator.py` | A6 `_agent_semantic_glue`、`_collect_v3_candidates`、`node6_v3_meta` |
| `schemas.py` | `SectorIntel` 已含 `evidence_score/selection_rank/veto_reason`；`UnifiedContext.node6_v3_meta` |
| `scripts/audit_node6_v3_design.py` | K30 否决/A6/归属/组合/N 网格；可复用 bootstrap/稳定性 helper |

### 1.3 纪律约束

- v3 直接切换已 `hold`；不得用本轮结果回调 2026-11-23 的阈值/N/臂。
- 不新增影子；离线 gate 通过才允许直接切换（沿用 2026-11-23 裁决）。
- 所有正式读数必须带 `protocol_sha256`；预注册在正式运行前冻结。
- `strength` 在 v3 中禁止进入选择/排序/门槛；若融合要用，必须作为独立签字项。

---

## 2. 核心设计

### 2.1 融合层定义

融合层是**纯确定性函数**：

$$
\text{fusion\_score}_{i,t}=F_\theta\left(\text{rank}(x_{i,t})\right)
$$

- $x_{i,t}$：板块 $i$ 在 $t$ 日的特征向量；
- $\text{rank}$：当日横截面百分位（K30 ∪ 持仓）；
- $F_\theta$：F0 固定权重 / F1 线性系数 / F2 树模型；
- 输出只用于**排序**，不直接当期望收益；仓位/风控仍走现有层。

### 2.2 “两次汇聚”禁令

| 设计 | 判定 |
|---|---|
| LLM 输出 `strength`，再与同一批原始因子一起入融合模型 | ❌ 重复计权，禁止 |
| LLM 输出 `relations/families/confidence` 等新特征，入融合模型 | ✅ 允许 |
| LLM 输出 `strength`，但先对原始因子回归取残差，只加残差 | ⚠️ 仅敏感臂/签字后允许 |
| 确定性对照特征（资金-价格背离等）在代码里算 | ✅ 允许，优先于 LLM 重算 |

**硬规则：同一信息只进一层。** 原始 factor 已在融合模型里，A6 只能补充原始
factor 没有的语义关系/不确定性，不能补充同一批 factor 的再压缩。

### 2.3 三阶段模型

| 阶段 | 模型 | 参数 | 启动条件 | 用途 |
|---|---|---|---:|---|
| **F0** | 固定权重 rank 复合 | 0 训练参数 | 现在 | pilot/增量检验 |
| **F1** | 约束 Ridge / ElasticNet | 5–12 个系数 | ≥120 node 日、≥60 A6 日、h5 有效日≥24 | 学组权重 |
| **F2** | 浅层 GBDT / regime mixture | 受控 | ≥250 node 日、≥120 A6 日 | 非线性/门控 |

F0/F1/F2 都输出同一 `fusion_score` 接口，生产只换模型卡，不改下游。

---

## 3. 特征体系

### 3.1 面板 schema（一行 = 板块-日）

```text
date, board_code, board_name, sector_type(lane_hint), phase, family
# T 技术/趋势（Node 2）
ma60_bias, relative_strength, momentum_5d, momentum_20d,
breadth_health, volatility_20d, drawdown_20d, overheat_severity
# C 资金（Node 3）
flow_3d_rank, flow_5d_rank, dde_rank, mainline_consistency,
capital_price_divergence
# N 消息/催化（Node 4）
catalyst_count, catalyst_max, catalyst_direction, catalyst_freshness,
ai_attribution_count, ai_attribution_conf, negative_flag
# S 情绪（Node 5）
sentiment_score, hot_topic_match, sentiment_dispersion,
sentiment_momentum, fear_greed
# A A6 语义（relations/families/confidence）
a6_rel_count, a6_rel_max_strength, a6_rel_mean_strength,
a6_rel_conf_mean, a6_rel_dir_consistency, a6_rel_depth_max,
a6_family_crowd, a6_family_present, a6_confidence_mean, a6_coverage,
a6_degraded
# X 确定性对照（代码计算）
news_sentiment_gap, sector_market_rel, overheat_capital_gap
# M 市场状态（控制变量/交互）
regime, risk_budget, market_breadth, realized_vol
# 缺失
missing_capital, missing_catalyst, missing_sentiment, missing_a6
# 标签
fwd_excess_h5, fwd_excess_h10, fwd_rank_h5
```

### 3.2 特征组与默认权重（F0）

F0 采用**组内等权、组间等权**，避免拍权重：

| 组 | 特征 | 组权重 |
|---|---|---:|
| T 技术/趋势 | ma60_bias, relative_strength, momentum, breadth, volatility(反向), drawdown | 0.20 |
| C 资金 | flow_3d/5d, DDE, mainline_consistency, capital_price_divergence | 0.20 |
| N 消息 | catalyst_count/max/direction/freshness, AI 归属计数/置信, negative | 0.20 |
| S 情绪 | sentiment, hot_topic, dispersion, momentum | 0.20 |
| A A6 语义 | relations/family/confidence/coverage（不含 strength） | 0.20 |

`X` 对照特征按语义归入 T/C/N（不单列权重）；`M` 只作 regime 条件/回测分层，
不直接进 per-board 分数。签字时可调整组权重，但必须在运行前冻结。

### 3.3 A6 特征提取（来自 `SemanticGlueResult`）

按 `board_code` 提取，不走名称模糊匹配：

| 特征 | 定义 |
|---|---|
| `a6_rel_count` | 该板块的 relations 数量 |
| `a6_rel_max_strength` | max relation.strength |
| `a6_rel_mean_strength` | mean relation.strength |
| `a6_rel_conf_mean` | mean relation.confidence |
| `a6_rel_dir_consistency` | `(positive−negative)/count` ∈ [−1,1] |
| `a6_rel_depth_max` | max `len(propagation_path)` |
| `a6_family_crowd` | 同 family 在孔径内的板块数 |
| `a6_family_present` | family 非空/非“无归属” |
| `a6_confidence_mean` | strengths 的 confidence 均值 |
| `a6_coverage` | 有 strength 或 relation 的板块数 / 孔径 |
| `a6_degraded` | `glue.degraded` 或 status != ok |

**不进主模型**：`a6_strength`。只在 sensitive 臂做：
`a6_strength_residual = a6_strength − E[a6_strength | T,C,N,S]`，且必须签字。

### 3.4 确定性对照特征（代码算，不让 LLM 重算）

- `capital_price_divergence = rank(capital) − rank(technical_trend)`；
- `news_sentiment_gap = rank(catalyst) − rank(sentiment)`；
- `sector_market_rel = rank(relative_strength)`；
- `overheat_capital_gap = rank(overheat) − rank(capital)`；
- `catalyst_freshness = 1 − days_to_event/14`（无事件=0）。

LLM 只在需要“事件→实体→板块”语义映射时使用；算术对照一律确定性计算。

### 3.5 变换、缺失、覆盖率

1. **横截面 rank**：每日在 K30 ∪ 持仓内做 `rank_pct − 0.5`；
2. **方向统一**：波动率/过热/换手等反向特征取负；
3. **缺失 = 0（中性）**，不重归一化；同时保留 `missing_*` 标记；
4. **覆盖率**：
   $$
   \text{score}'=(1-\lambda)\text{score},\quad
   \lambda=\max\left(0,1-\frac{\text{coverage}}{\text{floor}}\right)
   $$
   `floor=0.60`；覆盖率 <0.40 的板块直接 score=0（不选）；
5. 极端值 winsorize 1%/99%；
6. 所有特征只用 t 日及之前数据。

### 3.6 禁止项

- 不用未来收益/未来事件做特征；
- 不用 `a6_strength` + 同一批原始因子同时入主模型；
- 不用 `strength_score` 做主模型（v3 规则）；敏感臂需单独签字并残差化；
- 不用不同 prompt/model 版本的 A6 产物混池；
- 不用随机切分/KFold。

---

## 4. 数据面板构建

### 4.1 脚本

`scripts/build_node6_fusion_dataset.py`

输入：

- `data/got_daily/{YYYYMMDD}/{market,sector,capital,news,sentiment}.json`
- `data/got_daily/{YYYYMMDD}/agent_glue.json`（优先）或
  `data/_replay/node6_v3_a6/{YYYY-MM-DD}.json`
- `data/_replay/board_ohlcv_cache.json`
- 可选 `data/_replay/node4_attribution_price_prefilter/*.json`

输出：

- `data/_replay/node6_fusion/panel.jsonl`（或 parquet）
- `data/_replay/node6_fusion/panel_meta.json`：
  `n_rows/n_days/n_blocks/feature_coverage/missing_rate/label_coverage/date_range`

### 4.2 Universe 与标签

- Universe：`_pre_rank_features` 的 K30 ∪ `holdings_sectors`；与生产孔径一致。
- 标签：
  $$
  y_{i,t}=\text{ret}_{i,t+1\to t+h}-\text{mean}_{j\in K30}\text{ret}_{j,t+1\to t+h}
  $$
  h=5 主、h=10 稳健；winsorize 1%/99%；另存 `fwd_rank_h5`。
- T+1 open 入场、T+h close 出场；与 `audit_node6_v3_design.PriceBook` 一致。

### 4.3 时间与版本

- 只用 t 日收盘前可得数据；A6 必须 `as_of=t`；
- 记录 `a6_model_version/a6_prompt_variant/a6_as_of`；
- 记录 `node2_schema_version`；v1/v2 不混池；
- 所有缺失记 `missing`，不插值、不补零、不换日期。

### 4.4 验收

- 面板行数与 `n_days × 平均孔径` 对账；
- 每个特征有 `coverage` 与 `missing_rate`；
- 抽样 5 日手工核对 `ma60_bias`、资金 rank、A6 relation 计数；
- 标签与价格缓存逐日核对，禁止未来函数。

---

## 5. 模型实现

### 5.1 F0 固定权重 rank 复合（本轮主交付）

```python
# 伪代码
z = {f: cross_section_rank(feature[f]) for f in FEATURES}
group_score[g] = mean(z[f] for f in group[g])
score = sum(GROUP_WEIGHT[g] * group_score[g] for g in GROUPS)
score = shrink(score, coverage)
```

- 组内等权、组间等权（0.20 × 5）；
- 无训练参数，不存在过拟合；
- 输出 `FusionScore(score, rank, coverage, contributions)`；
- 模型卡 `fusion_v0.json` 固定 features/groups/weights/floor/version/hash。

### 5.2 F1 约束 Ridge（数据达标后）

- 输入：rank 特征 + 缺失标记；
- 目标：`fwd_rank_h5` 或 winsorized excess；
- 时间序列 walk-forward；`lambda` 内层 CV；
- 符号约束：资金/趋势/催化正向，过热/波动反向；
- 系数冻结，生产只做点积；
- 最小样本：≥120 node 日、≥60 A6 日、h5 有效日≥24；
- 未达标不启动 F1。

### 5.3 F2 GBDT / mixture（更后）

- 浅树 `max_depth≤3`、强 `min_child_samples`、单调约束；
- 或 regime 门控 mixture：`score = g(regime)·factor + (1−g)·a6_semantic`；
- 只有 F1 过闸且 ≥250 node 日才评估；
- 仍用同一 `FusionScore` 接口。

### 5.4 模型卡 schema

```json
{
  "model_version": "fusion_v0",
  "feature_version": "fusion_features_v1",
  "features": ["T.ma60_bias", "C.flow_3d_rank", "..."],
  "groups": {"T": {"weight": 0.2, "features": ["..."]}},
  "transform": {"type": "cross_section_rank", "missing": 0.0},
  "coverage_floor": 0.6,
  "shrink": true,
  "training": null,
  "sha256": "..."
}
```

---

## 6. 训练、验证、判定

### 6.1 切分

- 按日期排序，禁止随机切分；
- 主协议：训练 60% / 验证 20% / 测试 20%；
- walk-forward：扩展训练窗，逐块预测；
- **embargo = h 天**，防止 h5 标签重叠泄漏。

### 6.2 指标

| 层 | 指标 |
|---|---|
| 预测 | RankIC 均值/标准差/ICIR、命中率、decile 单调性 |
| 组合 | top-N 超额 vs B0、long-short、换手、成本后收益、MDD |
| 稳定性 | 3 时间块一致性、regime 条件、跨 universe |
| 过拟合 | DSR、PBO、block bootstrap、嵌套 CV |
| 增量 | base → +capital → +news → +A6 语义；A6 strength/residual 敏感臂 |

### 6.3 闸门（建议值，需签字）

| 指标 | Pilot（本轮） | Switch（未来） |
|---|---|---|
| n_days | ≥20 | ≥120 |
| 有效 h5 日 | ≥4 | ≥24 |
| h5 RankIC | >0（描述） | 均值>0 且 CI 下界>0 |
| top-N 超额 vs B0 | >0（描述） | 均值>0 且 CI 下界>0 |
| A6 语义增量 | 报告 | 相对无 A6 组的 CI 下界>0 |
| 成本 0.1% | 报告 | 点估计>0 |
| 时间块 | 2/3 同向 | 2/3 同向，最差 ≥−1pp |
| DSR/PBO | 报告 | DSR>0、PBO<0.5 |

本轮 Pilot **不触发切换**；只回答“是否值得继续”。

### 6.4 多重检验

- 预注册特征组、F0 权重、F1 模型/超参、N/veto；
- 所有试验计入 DSR/PBO；报告试验次数；
- prompt/model 版本选择也计入自由度为；
- 不得看结果后改特征/权重/窗口。

### 6.5 LLM lookahead

- 确认 A6 模型 cutoff 早于样本期；否则只用 post-cutoff 样本；
- 能拿 log-prob 时做 LAP/一致性检查；
- 日期只给 recall query 的污染测试作为可选诊断；
- 任何可疑样本记 `lookahead_risk`，不进入训练/判定。

### 6.6 样本功效

- 69 node 日、36 A6 日、h5 有效 32 日 → `effective_days≈6.4`；
- 只能检测大效应；报告 MDE≈0.5σ_d；
- 不把“pilot 不显著”写成“融合无效”；也不把“pilot 显著”写成“可切换”。

---

## 7. 生产接线

### 7.1 新模块

`src/got/node6/fusion.py`

```python
@dataclass(frozen=True)
class FusionScore:
    code: str
    score: float
    rank: int | None
    coverage: float
    contributions: dict[str, float]

class FusionModel:
    @classmethod
    def load(cls, path: Path) -> "FusionModel": ...
    def score(self, rows: dict[str, dict[str, float]]) -> dict[str, FusionScore]: ...

def build_fusion_features(
    aperture, sector, capital, news, sentiment, glue, market, regime, as_of
) -> dict[str, dict[str, float]]: ...
```

### 7.2 选择层

- `BoardEvidence` 新增 `selection_score: Optional[float]`；
- `select_boards` 排序键改为：
  `score = row.selection_score if not None else row.evidence_score`；
- `SectorIntel` 新增：
  `fusion_score: Optional[float]`、`fusion_rank: Optional[int]`、
  `fusion_coverage: Optional[float]`、`fusion_model_version: Optional[str]`；
- v2/R/G 路径不设置 `selection_score`，行为零变化。

### 7.3 开关与回滚

- `GOT_NODE6_SCORING_MODE`：`R`（缺省）/`G`/`H`/`F`；
- `GOT_NODE6_FUSION_MODEL`：模型卡路径；
- `GOT_NODE6_FUSION=0` 或 `SCORING_MODE=R` 一键回滚；
- 缺模型/哈希不符 → 启动报错，不静默回退。

### 7.4 归档

`UnifiedContext.node6_fusion_meta`：

```json
{
  "model_version": "fusion_v0",
  "feature_version": "fusion_features_v1",
  "coverage": 0.83,
  "group_scores": {"T": 0.1, "C": 0.2, "...": 0},
  "missing": ["a6_rel_count"],
  "score_hash": "..."
}
```

`SectorIntel` 行保留 `fusion_score/rank/coverage`；不新增影子文件。

### 7.5 推理约束

- 生产推理**不调用 LLM**；A6 特征由当日 A6 产物提供；
- 纯点积 + rank，单次 O(30×features)；
- 模型卡只读，进程内缓存。

---

## 8. 数据扩展

| 批次 | 内容 | 成本 | 出口 |
|---|---|---|---:|---|
| W0 | 面板构建（69 node 日 / 36 A6 日） | 0 | 覆盖率对账 |
| W1 | A6 回放补齐剩余 33 日（同 prompt/model） | ≈33 calls | A6 69 日 |
| W2 | 价格层技术/资金代理面板（581 日） | 0 | 技术-only 基线 |
| W3 | 若需 ≥120 node 日：历史 node 回放/补档 | 高 | 另立数据 WI |

W1 只补 A6，不改 prompt；所有回放落 `_replay`，不写生产归档。
W2 只能覆盖可从 OHLCV 重建的因子，不含 Node 3/4/5，不能冒充完整融合面板。

---

## 9. 批次与时间线

| 批次 | 内容 | 预计 | 出口 |
|---|---|---:|---|
| Batch 0 | 面板 schema、模型卡 schema、预注册骨架 | 0.5d | schema 冻结（本轮代码内 schema 已落；独立预注册未冻结） |
| Batch 1 | `build_node6_fusion_dataset.py` + 测试 | 1.5d | **已完成**：66 有效日 / 1,816 行面板 |
| Batch 2 | F0 固定权重 + 回测/ablation | 1d | **已完成 → pilot 未过闸**（RankIC −0.111） |
| Batch 3 | W1 A6 补齐 + 面板刷新 | 0.5d + calls | 未启动（F0 未过闸，先等 Node 3 新数据） |
| Batch 4 | F1 可行性评估；未达标则 stop | 0.5d | **stop**（66 node 日 / 36 A6 日，未达 120/60） |
| Batch 5 | 预注册冻结 + 正式判定（仅数据达标） | 1d | 未启动 |
| Batch 6 | 接线/文档/测试（仅 switch） | 1d | 未启动（本轮只做离线模型） |

关键路径：Batch 1 → 2 → 3。F1/F2 不阻塞 F0 pilot。

---

## 10. 测试矩阵

| 层 | 测试 | 断言 |
|---|---|---|
| 单元 | `test_node6_fusion.py` | rank 变换、方向、缺失=0、覆盖率收缩、模型卡 hash、F0 golden |
| 单元 | `test_node6_fusion_features.py` | A6 relations/family/confidence 提取；strength 不入主模型 |
| 单元 | `test_node6_fusion_backtest.py` | 无前视、T+1 open、embargo、标签对齐、DSR/PBO |
| 集成 | `test_node6_fusion_integration.py` | 开关关闭 v2/R/G 零变化；打开时 `select_boards` 用 fusion_score |
| 集成 | `test_node6_feature_consumption.py` | v3 字段不回归 |
| 回归 | `test_node2_golden_diff.py` | Node 2 不被改坏 |

---

## 11. 风险与缓解

| 风险 | 概率/影响 | 缓解 |
|---|---|---|
| 69/36 日样本不足 | 高/高 | 只做 F0 pilot；不训练 GBDT；报告 MDE |
| 二次汇聚/共线 | 高/高 | A6 strength 不入主模型；残差化；VIF/相关检查 |
| 特征泄漏 | 中/高 | point-in-time、embargo、lookahead 测试 |
| 多重检验 | 高/高 | 预注册、DSR/PBO、BH、报告试验数 |
| A6 prompt 版本漂移 | 中/高 | 冻结 prompt/model；版本入面板 |
| 缺失/覆盖率 | 高/中 | 缺失=0、覆盖率收缩、敏感性分析 |
| 下游不认 fusion 字段 | 中/中 | `selection_score` 兼容；集成测试 |
| 过拟合权重 | 中/高 | F0 等权；F1 强正则+符号约束；不看结果调权重 |
| 生产延迟 | 低/低 | 纯点积；模型卡缓存 |

---

## 12. 需签字/拍板

| # | 事项 | 选项 | 建议 |
|---:|---|---|---|
| S1 | F0 组权重 | 等权 / 自定义 | **等权（0.20×5）** |
| S2 | `strength_score` 是否入模 | 不入 / 敏感臂 / 主模型 | **不入主模型**；敏感臂残差化 |
| S3 | A6 `strength` | 不入 / 残差敏感臂 | **不入主模型**；残差仅诊断 |
| S4 | 融合定位 | 新 core / v3 的 F 模式 | **v3 的 `SCORING_MODE=F`**，默认关 |
| S5 | 数据扩展预算 | 33 calls / 更多 | **先 33 calls 补齐 69 日** |
| S6 | 正式 gate 最小样本 | 69 / 120 / 250 日 | **120 node 日 + 60 A6 日** |

未签字时按建议值执行；签字后才允许正式判定/切换。

---

## 13. 命令与产物

```bash
PY="/d/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe"

# 面板
"$PY" scripts/build_node6_fusion_dataset.py --out data/_replay/node6_fusion/panel.jsonl

# F0 模型卡
"$PY" scripts/train_node6_fusion.py --model F0 --out data/_replay/node6_fusion/fusion_v0.json

# F0 回测/ablation
"$PY" scripts/evaluate_node6_fusion.py --panel data/_replay/node6_fusion/panel.jsonl \
  --model data/_replay/node6_fusion/fusion_v0.json

# 可选：A6 补齐（现有回放脚本）
"$PY" scripts/replay_node6_v3_a6.py --days 69 --only-missing
```

产物：

| 产物 | 路径 |
|---|---|
| 面板 | `data/_replay/node6_fusion/panel.jsonl` |
| 面板元信息 | `data/_replay/node6_fusion/panel_meta.json` |
| F0 模型卡 | `data/_replay/node6_fusion/fusion_v0.json` |
| 回测/ablation | `data/_replay/node6_fusion/f0_audit.json` |
| F1 模型卡（若启动） | `data/_replay/node6_fusion/fusion_v1.json` |
| 预注册 | `docs/got/plans/GOT_NODE6_FUSION_PREREGISTRATION_20261124.md` |
| 报告 | `docs/got/plans/GOT_NODE6_FUSION_REPORT_20261125.md` |

---

## 14. 一句话执行口径

**先把 69 个 node 日 / 36 个 A6 日做成板块-日面板，用零训练等权 rank 复合验证
“融合是否比单一 A6/R 有增量”；A6 只提供 relations/family/confidence 等比对特征，
`a6_strength` 不进主模型；只有样本达到 120 node 日 + 60 A6 日后，才允许冻结预注册、
训练 F1 线性模型并做正式切换判定。**
