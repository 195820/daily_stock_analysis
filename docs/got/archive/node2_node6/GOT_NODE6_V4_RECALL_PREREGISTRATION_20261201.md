# GOT Node 6 v4 召回层预注册（2026-12-01）

> 状态：冻结（A 段门禁执行前写定）。执行脚本：`scripts/audit_node6_v4_recall.py`；
> 纯函数实现：`src/got/node6/recall.py`。本文件冻结后，任何参数/口径改动必须在
> `GOT_NODE6_V4_RECALL_REPORT_20261201.md` 里逐条注明偏离与原因。

## 0. 背景与判定边界

技术面做「选 K」入口已被证伪（ma60 Top30 对 `Y_high` top30 的 K30 召回约 14%，
72 因子 1023 子集 OOS Δ 全负，A6 strength 在 K30 孔径内无 alpha，R 评分 K30
`tie_rate=98.12%`）。本轮裁决：Node 2 只做技术面无损供数；Node 6 初筛不以技术面为核心。

本预注册只检验 **A 段：召回层**。A 段在线下回放，零生产改动。A 段不过，B/C 段不做。

## 1. 日集

- 证据日：`data/got_daily/YYYYMMDD/` 下 `sector.json`、`capital.json`、`news.json`、
  `sentiment.json`、`unified.json` 五件齐全的归档日。
- 标签日：`data/_replay/node2_single_ranking_dataset.npz` 的 `dates` 去重集合
  （`_load_data()` 的 `day["y_set"]` 为全局行号，`codes[i]` 直接取板块代码）。
- 主统计日集 = 证据日 ∩ 标签日，**不要求** `agent_glue.json`，**不设日数上限**。
- 案例日 `2026-08-12`：计入 `days[]` 留痕，但**不计入 H1/H2 主统计**（见 §6）。
- 当前实测：证据日 67，其中标签日 64，另 08-12 在交集内。

## 2. 假设（冻结）

- **H1**：三路并集 → 先否决 → 折叠到 60 后的池，对 `Y_high` top30 的日均
  `Recall@Cap60 ≥ 50%`。
- **H2**（无历史依据，预注册设定）：日均 `Recall@Raw − Recall@Cap60 ≤ 8pp`，
  即折叠损失可控。

两条同时成立才进 B 段；否则停止并逐日归因，不进 B、不进 C。

## 3. 三路提名

1. **LLM 全量事件归属**（relations-only）
   - 输入：催化剂事件（≤60）、重大事件（≤30）、`sector_flow_all_3d` 全量、情绪全局；
     候选白名单 = `board_ohlcv_cache.json` 全部 358 个板块（`code | name`，不带 strength_raw）。
   - 输出 schema 只允许 `relations`，每条含
     `event_id / board_code / strength / direction / confidence / propagation_path / evidence_ids`。
   - `board_code ∉ 白名单` → 丢弃并计 `board_dropped`；
     `evidence_ids` 任一不在本次注册闭包 → 丢弃并计 `evidence_dropped`（不 raise）；
     缺 `propagation_path` 或 `evidence_ids` → `confidence = min(confidence, 0.5)`。
   - LLM 提名 = `confidence ≥ 0.5` 且 `direction != "negative"` 的 `board_code`。
   - 调用参数：`temperature=0.2`、`max_tokens=8000`、`call_type="node6.v4_relations"`，
     `evidence_refs` 必传（闭包由运行时注册表派生）。
   - 空响应 → `llm_status="S1_empty"`；解析异常 → `"S2_parse_failed"`；两种情况
     本日 LLM 路按 0 计，不额外重试。
2. **T2 资金提名（绝对额基线）**
   - `sector_flow_all_3d` 非空用之；否则用当日 `sector_flow_all`，`capital_fallback=True`。
   - 前置过滤：`is_capital_channel(name)` 或 `is_noise_pattern(name)` → 丢弃。
   - 剩余键经 `IdentityIndex.match`，置信度 `< 0.75` → 丢弃。
   - 同一 code 多个键命中 → 取 flow 最大的键。
   - 按 flow 降序取 Top-40。
   - **预注册偏置声明**：绝对额基线会结构性偏向大市值板块；08-12 案例日 T2 预期召回 0/4，
     不计为 T2 失效证据。`sector_flow_metrics` 归档为空，`per_stock`/`flow_ratio`/Z-score
     本轮不可用。
3. **埋伏池**：当日归档 `unified.json` 的 `ambush_pool[*].sector_code`。

## 4. 执行顺序（冻结）

`Layer 1 并集` → `apply_vetoes(active={"invalid_data"})` → `fold_to_cap(60, family_cap=2)`。

- A 段只启用 `invalid_data`；`stale / extreme_overheat / negative_catalyst` 留到 B 段。
- 折叠排序键：`(-r_score, -len(sources), code)`。
- family 折叠只对非「其他」生效；无 `sector.features` 的日 `family="其他"`，基本不触发
  （预期行为，不视为缺陷）。

## 5. R 评分（A 段定义，冻结）

```
r_score = 0.5 * capital_pct + 0.5 * catalyst_pct
```

- `capital_pct`：universe 内有 flow 的板块做 `AggregatorNode._pct_rank(flow)`；
  无 flow 记 `0.5`。
- `catalyst_pct`：有 ≥1 条 `direction != "negative"` 归属的板块取
  `max(strength/100 × confidence)`，对这些值做 `_pct_rank`；无归属记 `0.0`。
- `_pct_rank` 采用中点口径 `(k + 0.5) / n`（与 `aggregator.py` 生产实现一致）。
  > 修订说明（执行前发现）：PLAN 的验证单测示例写作 `0.5 / 1.0 / 0.333`，与
  > `_pct_rank` 中点口径不一致（三点样本应为 `0.5 / 0.8333 / 0.1667`）。本预注册
  > 以 `_pct_rank` 为准，单测断言中点值与单调性；不视为参数偏离。

## 6. 指标与门禁

主指标：`Recall@Cap60 = |folded ∩ Y_high| / |Y_high|`。
次指标：`Recall@Raw`、并集规模 p10/p50/p90、`per_source_recall{llm,t2,ambush}`、
`board_hallucination_rate = Σboard_dropped / Σboard_total`、`evidence_dropped_total`、
`n_unmatched_flow_keys`、折叠 `family_trimmed` / `cap_trimmed`。

对照臂（同日、同标签）：
- `ma60_top30`：`AggregatorNode._pre_rank_features` 口径（`GOT_NODE2_MA60_RANKING` 默认）。
- `eq77_top60`：dedup77 单元等权平均分的 Top-60（`_build_new_factors` +
  `_build_group_scores`，`REMOVE=("c_reversal_5","vwap_dev20","breadth_price_divergence_5")`），
  仅作对照，不参与门禁。

案例日 `2026-08-12`：
- 不计入 H1/H2 主统计。
- 要求种业 / 化肥 / 煤炭 / 铁路至少 2 个进入 folded；`capital_fallback=True` 必须留痕。

门禁输出：终端打印 `H1 PASS/FAIL`、`H2 PASS/FAIL`。FAIL 时不得生成
`data/_replay/node6_v4_veto.json`，不得进入 B 段。

## 7. 归档产物

- `data/_replay/node6_v4_recall.json`：`meta / summary / days[] / case_0812`。
- `data/_replay/node6_v4_recall/{date}_relations.json`：每日原始 relations + counters。
- 不写生产 `agent_glue.json`，不改任何生产表。

## 8. 偏离登记（执行期追加）

- （执行前）`catalyst_pct` 单测示例数值按 `_pct_rank` 中点口径修正，见 §5 修订说明。
- （执行前）A4 的 `build_relations_prompt` / `register_evidence` / `parse_relations` 放在
  `src/got/node6/recall.py` 而非脚本内：C 段生产 `_run_v4` 必须复用同一份实现，
  放在 `scripts/` 会造成生产 import 脚本。行为与规格一致。
