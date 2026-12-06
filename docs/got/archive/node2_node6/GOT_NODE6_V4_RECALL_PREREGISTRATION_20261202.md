# GOT Node 6 v4 召回层预注册（第二轮，2026-12-02）

> 状态：冻结（A 段门禁执行前写定）。执行脚本：`scripts/audit_node6_v4_recall.py`；
> 纯函数实现：`src/got/node6/recall.py`。本文件冻结后，任何参数/口径改动必须在
> `GOT_NODE6_V4_RECALL_REPORT_20261202.md` 里逐条注明偏离与原因。
>
> 第一轮：[`GOT_NODE6_V4_RECALL_PREREGISTRATION_20261201.md`](GOT_NODE6_V4_RECALL_PREREGISTRATION_20261201.md) /
> [`GOT_NODE6_V4_RECALL_REPORT_20261201.md`](GOT_NODE6_V4_RECALL_REPORT_20261201.md)

## 0. 背景与判定边界

第一轮 A 段（三路并集：LLM relations ∪ T2 资金绝对额 ∪ 埋伏池）实测
`Recall@Cap60` 日均 **9.52%**，H1 **FAIL**（门槛 50%），H2 PASS（0.65pp）。
归因（报告 §4）：瓶颈在提名层，不在 fold60；T2 白名单/资金流键口径错配
（匹配率约 25%）与 LLM 事件上限是主因。

本轮为**第二轮预注册重跑 A 段**（不覆盖 12-01 产物），改动三件事：

1. 删埋伏路（二路并集）——第一轮全窗口贡献 0.27% 召回；
2. T2 资金路由绝对额改**自身时序 Z-Score**，历史不足日按预注册回退绝对额 Top-40；
3. 过热否决改用 `board_ohlcv_cache.json` 现算 `ma60_bias` 分位（归档
   `sector.features` 70/72 日为空，`overheat_severity` 不可用）。

另修三个阻断级 bug（不放宽口径）：`IdentityIndex` 四调用点均未传 `resolver`，
匹配级联第 3 步从未生效；`apply_vetoes` 无法返回逐行否决键（C 段需要一个板块的
否决原因）；`_3d` 与当日 flow 的口径在离线 Z-Score 窗口中需显式拼接。

产物目录：`data/_replay/node6_v4_recall_r2/`；汇总 `data/_replay/node6_v4_recall_r2.json`。
B 段产物：`data/_replay/node6_v4_veto.json`。第一轮产物保持原样，不覆盖、不删除。

## 1. 日集

- 证据日：`data/got_daily/YYYYMMDD/` 下 `sector.json`、`capital.json`、`news.json`、
  `sentiment.json`、`unified.json` 五件齐全的归档日。
- 标签日：`data/_replay/node2_single_ranking_dataset.npz` 的 `dates` 去重集合
  （`_load_data()` 的 `day["y_set"]` 为全局行号，`codes[i]` 直接取板块代码）。
- 主统计日集 = 证据日 ∩ 标签日 = **63 日**（2026-07-24 ~ 2026-10-30），与第一轮一致。
- 案例日 `2026-08-12`：计入 `days[]` 留痕，但**不计入 H1/H2 主统计**（见 §6）。

## 2. 假设（冻结，判据与第一轮完全相同）

- **H1**：二路并集 → 先否决 → 折叠到 60 后的池，对 `Y_high` top30 的日均
  `Recall@Cap60 ≥ 50%`。
- **H2**：日均 `Recall@Raw − Recall@Cap60 ≤ 8pp`，即折叠损失可控。

两条同时成立才进 B 段；否则停止并逐日归因，不进 B、不进 C。

## 3. 二路提名

1. **LLM 全量事件归属**（relations-only）——与第一轮口径**完全相同**，因此第一轮
   已落盘的 63 日 relations 缓存（`data/_replay/node6_v4_recall/{date}_relations.json`）
   直接复用（`llm_status` / `relations` / `counters` 原样），不重复调用 LLM。
   - 输入：催化剂事件（≤60）、重大事件（≤30）、`sector_flow_all_3d` 全量、情绪全局；
     候选白名单 = `board_ohlcv_cache.json` 全部板块（`code | name`）。
   - 调用参数：`temperature=0.2`、`max_tokens=8000`、`task_id="node6.v4_relations"`，
     `evidence_refs` 必传。空响应 → `S1_empty`；解析异常 → `S2_parse_failed`；本日 LLM 路按 0 计。
   - LLM 提名 = `confidence ≥ 0.5` 且 `direction != "negative"` 的 `board_code`。
   - 复用前提：`build_relations_prompt` / `register_evidence` / `parse_relations`
     三个函数本轮**零改动**。若改动，必须 `--force` 重跑 63 日。
2. **T2 资金提名（自身时序 Z-Score）**
   - 窗口 = 当日 `sector_flow_all` + 前 20 个有 flow 的归档日（`capital.json` 的
     `evidence.sector_flow.sector_flow_all`，严格早于当日，升序取末尾 20 个）。
     `_3d` 由前序归档算出、不含当日，故窗口 = 前序归档 ∪ 当日，无信息泄漏。
   - 每个 flow map 先经同一 `map_flows_to_codes`（通道/噪声过滤 + `IdentityIndex`
     匹配，`min_confidence=0.75`，本轮**接入 `BoardNameResolver`**）。
   - `z = (flow_t − mean_w) / std_w`，`std` 用 ddof=1；对每个板块只取其出现过的
     窗口日观测（缺失日不插值）。
   - 前序观测日数（`len(history)`）< **15** → 当日整体回退绝对额 Top-40，
     `t2_mode="abs"`；`std < 1e-9` → 该板块当日不提名；按 z 降序 Top-40。
   - 有 z 的板块 < 2 个观测（std 不可算）→ 该板块不提名。
   - **不回填历史**（同花顺「即时」快照无历史 API；东财 `fflow/daykline` 口径不同，
     用户裁决不回填）。回退日是预注册行为，不计为 T2 失效。
3. **埋伏池**：删除（第一轮 §3.3 不再保留）。

## 4. 执行顺序（冻结）

`Layer 1 二路并集` → `apply_vetoes(active={"invalid_data"})` → `fold_to_cap(60, family_cap=2)`。

- A 段只启用 `invalid_data`；`stale / extreme_overheat / negative_catalyst` 留到 B 段。
- 折叠排序键：`(-r_score, -len(sources), code)`。

## 5. R 评分（A 段定义，冻结）

```
r_score = 0.5 * capital_pct + 0.5 * catalyst_pct
```

- `capital_pct`：universe 内有 T2 score 的板块做 `AggregatorNode._pct_rank(score)`，
  **score = z（zscore 日）或绝对额（abs 回退日）**；无 score 记 `0.5`。
- `catalyst_pct`：有 ≥1 条 `direction != "negative"` 归属的板块取
  `max(strength/100 × confidence)`，对这些值做 `_pct_rank`；无归属记 `0.0`。
- `_pct_rank` 中点口径 `(k + 0.5) / n`（与 `aggregator.py` 生产实现一致），
  值域 (0,1)，**永不为 0**；最低位有归属板块为 `0.5/n`，与无归属 `0.0` 不撞车。

## 6. 指标与门禁

主指标：`Recall@Cap60 = |folded ∩ Y_high| / |Y_high|`。
次指标：`Recall@Raw`、并集规模 p10/p50/p90、
`per_source_recall{llm,t2}`、`board_hallucination_rate = Σboard_dropped / Σboard_total`、
`evidence_dropped_total`、`n_unmatched_flow_keys`、`n_flow_matched`、`n_resolver_matched`、
`n_history_days`、`t2_mode`、`n_zscore_ok`、`n_zero_var`、
折叠 `family_trimmed` / `cap_trimmed`。

分层归因：`t2_mode_counts{zscore,abs}`、`t2_recall_by_mode{zscore,abs}`、
`n_flow_matched_mean`、`n_resolver_matched_mean`。

对照臂（同日、同标签，与第一轮同口径，不参与门禁）：
`ma60_top30`（`_pre_rank_features`）、`eq77_top60`（dedup77 单元等权 Top-60）。

案例日 `2026-08-12`：
- 不计入 H1/H2 主统计。
- 要求种业 / 化肥 / 煤炭 / 铁路至少 2 个进入 folded；`t2_mode="abs"` 必须留痕。

门禁输出：终端打印 `H1 PASS/FAIL`、`H2 PASS/FAIL`。FAIL 时不得生成
`data/_replay/node6_v4_veto.json`，不得进入 B 段。

## 7. 归档产物

- `data/_replay/node6_v4_recall_r2.json`：`meta / summary / days[] / case_0812`。
- `data/_replay/node6_v4_recall_r2/{date}_relations.json`：每日原始 relations + counters
  （命中第一轮缓存时原样复制，`meta.relations_reused_from_r1` 记录复用日数）。
- `data/_replay/node6_v4_recall_r2/miss_report.json`（A 段全量后立即生成）：
  每日 `labels − raw` 的漏单板块（code + name），仅供 T3 预注册取样，不影响本轮判定。
- 不写生产 `agent_glue.json`，不改任何生产表。

## 8. 偏离登记（执行期追加）

预写三条（均为本计划设计决策，非执行期偏离）：

1. **删埋伏路**：由三路并集改为二路并集。理由：第一轮埋伏池 63 日 44 日为空、
   全窗口贡献 0.27% 召回，且其来源 `unified.ambush_pool` 是 Node 6 自身产物，
   作为召回层输入构成自指。
2. **T2 改 Z-Score + abs 回退**：09-07 之前（主统计约 29 日）前序观测 < 15，
   按预注册回退绝对额 Top-40，`t2_mode_counts` 分层留痕；不回填历史资金流。
3. **`BoardNameResolver` 接入 `map_flows_to_codes`**：匹配级联第 3 步
   （置信 0.75）此前因 4 处 `IdentityIndex(...)` 均未传 `resolver` 而从未生效，
   是本轮修的阻断级 bug；全日段生效（含 abs 回退日）。
