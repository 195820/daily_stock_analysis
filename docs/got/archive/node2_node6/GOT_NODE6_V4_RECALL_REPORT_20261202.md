# GOT Node 6 v4 A 段报告（第二轮）：召回层门禁 1（2026-12-02）

> 预注册：[`GOT_NODE6_V4_RECALL_PREREGISTRATION_20261202.md`](GOT_NODE6_V4_RECALL_PREREGISTRATION_20261202.md)
> 第一轮：[`GOT_NODE6_V4_RECALL_REPORT_20261201.md`](GOT_NODE6_V4_RECALL_REPORT_20261201.md)（H1 FAIL 9.52%）
> 执行脚本：`scripts/audit_node6_v4_recall.py`；纯函数：`src/got/node6/recall.py`
> 产物：`data/_replay/node6_v4_recall_r2.json`、`data/_replay/node6_v4_recall_r2/{date}_relations.json`、
> `data/_replay/node6_v4_recall_r2/miss_report.json`

## 0. 结论

| 门禁 | 判据 | 实测 | 判定 |
| --- | --- | --- | --- |
| **H1** | 日均 `Recall@Cap60 ≥ 50%` | **9.19%** | **FAIL** |
| **H2** | 日均 `Recall@Raw − Recall@Cap60 ≤ 8pp` | **0.43pp** | **PASS** |

**H1 FAIL → 按预注册停止：不执行 B 段（否决/折叠阈值扫描），不执行 C 段（生产接线）。**
`data/_replay/node6_v4_veto.json` 未生成；`GOT_NODE6_CORE=v4` / `GOT_NODE6_V4_SHADOW`
未接线，生产默认仍 v2。第一轮产物（`node6_v4_recall.json`、`node6_v4_recall/`）未覆盖。

本轮三项改动（删埋伏路、T2 改自身时序 Z-Score、`BoardNameResolver` 接入匹配级联）
合计使 H1 从 9.52% 变为 9.19%（**−0.33pp**，两轮日内波动量级），未改变结论：
二路并集作为 Node 6 v4 召回层仍不成立。

## 1. 日集与口径

- 证据日 ∩ 标签日：**63 日**（2026-07-24 ~ 2026-10-30）；主统计 **62 日**（`2026-08-12` 为案例日）。
- 二路并集：LLM relations ∪ T2 资金 Z-Score Top-40；埋伏路已删。
- LLM 路 relations 全部**复用第一轮缓存**（63/63 日）：`build_relations_prompt` /
  `register_evidence` / `parse_relations` 本轮零改动，输入块与 12-01 完全一致，本轮零 LLM 调用。
- T2 Z-Score：窗口 = 当日 `sector_flow_all` + 前 20 个有 flow 的归档日（严格早于当日）；
  `z=(flow_t−mean_w)/std_w`（ddof=1）；`len(history)<15` → 当日回退绝对额 Top-40；
  `std<1e-9` 或观测 <2 → 该板块不提名。
- 执行顺序：并集 → `apply_vetoes(active={"invalid_data"})` → `fold_to_cap(60, family_cap=2)`。
- R 评分：`0.5·capital_pct(T2 score) + 0.5·catalyst_pct`；`_pct_rank` 中点口径。

## 2. 主结果

| 指标 | 值 |
| --- | --- |
| `Recall@Cap60` 日均 | **9.19%** |
| `Recall@Raw` 日均 | 9.62% |
| 折叠损失（Raw − Cap60） | **0.43pp** |
| 并集规模 p10 / p50 / p90 | 19 / 41 / 60 |
| 并集最大规模 | 69（`cap_trimmed` 合计仅 5） |
| `family_trimmed` / `cap_trimmed` | 115 / 5 |
| 否决数（仅 `invalid_data`） | **0** |
| `board_hallucination_rate` | 0.00% |
| `evidence_dropped` | 0 |
| 有特征投影的日数 | 61 / 62 |
| `t2_mode` 计数（主统计） | zscore **35** / abs **27** |

对照臂（同日、同标签，不参与门禁）：

| 对照 | 日均 Recall |
| --- | --- |
| `ma60` Top-30（`_pre_rank_features`） | 11.31%（61/62 日可算） |
| 等权 dedup77 单元 Top-60 | **22.20%** |

## 3. 分路与分层归因

| 路 | 日均 Recall@Raw |
| --- | --- |
| LLM relations | **3.06%**（`ok` 日 3.80%） |
| T2 资金 Z-Score Top-40 | **6.83%** |
| 并集（Cap60） | 9.19% |

T2 按当日口径分层（两组日集不同，**不可**直接读作 Z-Score 的因果增益）：

| `t2_mode` | 日数 | T2 日均 Recall |
| --- | --- | --- |
| `zscore`（2026-09-02 ~ 10-30） | 35 | 8.48% |
| `abs`（2026-07-24 ~ 09-01，案例日在内） | 27 | 4.69% |

匹配层读数：

| 指标 | 本轮 | 第一轮（`_3d` 口径） |
| --- | --- | --- |
| `n_flow_matched_mean` | 92.6 键/日 | 约 125 键/日（10-30 单日） |
| `n_resolver_matched_mean` | **2.24 键/日** | 0（resolver 未接线） |
| `n_history_days_mean` | 12.84 | — |

**resolver 实际增益只有 +2.24 键/日**：`BoardNameResolver` 解出的是「TDX/THS 名称 → 东财概念名」
的窄化别名，而资金流键是东财概念名、白名单是通达信板块名，方向相反；第 3 步级联因此
几乎不命中。第一轮报告 §7 的修法「统一资金流键与板块白名单口径」并未被本轮的 resolver
接线解决——这是本轮最重要的负面读数。

LLM 路继承第一轮的输入侧硬约束，未变：`S2_parse_failed` 12 日、`truncated` 32 日、
`n_relations` 中位 18。

## 4. 案例日 2026-08-12

| 项 | 值 |
| --- | --- |
| `t2_mode` / `capital_fallback` | `abs` / True（`n_history_days=0`） |
| folded 数 | 57 |
| 种业 / 化肥 / 煤炭 / 铁路 命中 | 0 / 0 / 0 / 0 |
| `Recall@Cap60` | 13.33% |

`abs` 回退与 0/4 命中均与预注册预期一致，不计为 T2 失效证据。

## 5. 与预注册的偏离（逐条）

预写的三条设计决策（删埋伏路 / Z-Score + abs 回退 / resolver 接线）已按预注册执行，不算偏离。
执行期实际偏差：

1. **abs 回退日集比预期更窄**：实际 28 日（主统计 27 日）全部落在 2026-07-24 ~ 09-01，
   09-02 起全部 `zscore`；预注册估计「07-24~09-04 约 29 日」，方向一致，差 1 日。
2. **`n_flow_matched` 与第一轮不同口径**：本轮 T2 只读 `sector_flow_all`（当日 + 前序归档），
   第一轮 `resolve_flows` 在有 `_3d` 时读 `sector_flow_all_3d`。两轮 matched 数不可直接相减。
3. **07-27 并集为空**：`llm_status=ok` 但 relations 为空、当日无 `sector_flow_all`、
   `n_history_days=0` → `n_raw=0`、`Recall@Cap60=0`。预注册未单列此日，行为符合公式。
4. **S2 失败日 `n_board_refs=0`**：继承第一轮缓存口径（`_empty_relations_payload` 分支不写
   `n_board_refs`；51 日 358 / 12 日 0），仅诊断字段，不影响召回计算。
5. **LLM 路零调用**：63/63 日复用第一轮 relations 缓存（`relations_reused_from_r1=63`），
   本轮未消耗任何 LLM 配额，故第一轮的 provider/余额问题不构成本轮偏差。

## 6. 验证记录

- `pytest tests/test_node6_v4_recall.py tests/test_node6_v4_veto.py -q` → **15 passed**
  （新增 6 个用例：zscore 排序 / abs 回退 / 零方差剔除 / resolver 命中 / ma60 分位 / 否决三元组）。
- `scripts/audit_node6_v4_recall.py --days 2 --dry-run --skip-eq77` → `llm_status=dry_run`、
  `t2_mode=zscore`、`n_flow_matched=112`、`n_resolver_matched=2`。
- 全量：`scripts/audit_node6_v4_recall.py --miss-report`（不加 `--allow-llm`）→ 63 日全部复用
  r1 缓存；`t2_mode_counts.abs + zscore = 27 + 35 = 62`；08-12 `t2_mode=abs`、
  `case_0812.capital_fallback=true`；终端打印 `H1 FAIL` / `H2 PASS`。
- `miss_report.json`：63 日、`total_missed=1709`（主统计 1681）、日均漏单 **27.1**，
  每项含 `code`/`name`。
- 产物核对：`days[*]` 无 `n_ambush` 键、有 `t2_mode` 键；`data/_replay/node6_v4_veto.json` **不存在**。

## 7. 处置

1. **A 段 stop**：H1 距门槛约 41pp，且本轮三项修法净变化 −0.33pp。不进 B（不扫否决阈值）、
   不进 C（不做 `GOT_NODE6_V4_SHADOW` 接线、不改 `policy.py`/`aggregator.py`）。
2. **T2 路的上限不在 Z-Score，而在身份匹配**：resolver 仅 +2.24 键/日。若未来重开，
   必须先做「东财概念名 ↔ 通达信板块」的受控映射表（或改用同口径 flow 源），
   否则 T2 天花板被匹配率锁死；Z-Score 只是在已匹配子集内重新排序。
3. **「去技术面」再次被证伪**：dedup77 等权 22.20% / ma60 11.31% 均高于二路并集 9.19%，
   与第一轮同向。下一轮若再谈召回层，应把纯排序臂（技术面/因子）纳入候选，
   而不是继续只在新闻 + 资金并集内调参。
4. **T3 立项样本已就绪**：`miss_report.json`（日均 27.1 个 `Y_high` 板块落在并集之外）
   作为 T3（涨停密度 Z-Score / 龙头溢价 / 封单比）预注册的取样依据；门禁仍为
   净增量 `Recall@Cap60 ≥ 5pp`，T3 本轮不实现。
