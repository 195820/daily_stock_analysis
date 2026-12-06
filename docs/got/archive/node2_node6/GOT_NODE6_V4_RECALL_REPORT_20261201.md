# GOT Node 6 v4 A 段报告：召回层门禁 1（2026-12-01）

> 预注册：[`GOT_NODE6_V4_RECALL_PREREGISTRATION_20261201.md`](GOT_NODE6_V4_RECALL_PREREGISTRATION_20261201.md)
> 执行脚本：`scripts/audit_node6_v4_recall.py`；纯函数：`src/got/node6/recall.py`
> 产物：`data/_replay/node6_v4_recall.json`、`data/_replay/node6_v4_recall/{date}_relations.json`

## 0. 结论

| 门禁 | 判据 | 实测 | 判定 |
| --- | --- | --- | --- |
| **H1** | 日均 `Recall@Cap60 ≥ 50%` | **9.52%** | **FAIL** |
| **H2** | 日均 `Recall@Raw − Recall@Cap60 ≤ 8pp` | **0.65pp** | **PASS** |

**H1 FAIL → 按预注册停止：不执行 B 段（否决/折叠），不执行 C 段（生产接线）。**
`data/_replay/node6_v4_veto.json` 未生成；`GOT_NODE6_CORE=v4` 未接线，生产默认仍 v2。

## 1. 日集与口径

- 证据日 ∩ 标签日：**63 日**（2026-07-24 ~ 2026-10-30）。其中 `2026-08-12` 为案例日，不计入主统计；主统计 **62 日**。
- 标签：`data/_replay/node2_single_ranking_dataset.npz` 的 `Y_high` = 当日 `U5` top30（`U=(ret5−bench)/(vol20·√5)`）。
- `sector.json`：证据日全部是 **v1 结构**（无 `features` 键），按 `src.got.node2.legacy_v1.sector_context_from_v1` 只读投影为 v2 `SectorContext`（与 `archive.load_daily_contexts` 同口径）。投影只覆盖 v1 桶内板块（`features` 中位 53、最大 114），不是全量 358。
- 三路并集：LLM relations ∪ T2 资金 Top-40 ∪ `unified.ambush_pool`。
- 执行顺序：并集 → `apply_vetoes(active={"invalid_data"})` → `fold_to_cap(60, family_cap=2)`。
- R 评分：`0.5·capital_pct + 0.5·catalyst_pct`；`_pct_rank` 中点口径。

## 2. 主结果

| 指标 | 值 |
| --- | --- |
| `Recall@Cap60` 日均 | **9.52%** |
| `Recall@Raw` 日均 | 10.16% |
| 折叠损失（Raw − Cap60） | **0.65pp**（最大单日 16.67pp） |
| 并集规模 p10 / p50 / p90 | 19 / 43 / 60 |
| 并集 > 60 的日数 | 6 / 62 |
| `cap_trimmed` / `family_trimmed` | 11 / **141**（41 日触发家族折叠） |
| 否决数（仅 `invalid_data`） | 0 |
| `board_hallucination_rate` | **0.00%**（1,249 条 relation，0 board 丢弃） |
| `evidence_dropped` | 0 |
| 资金流键未匹配均值 | **273.5 键/日**（如 10-30：477 键，125 匹配、349 未匹配） |
| `capital_fallback` 日数 | 23 / 62（全 63 日 24；有 flow 39 日） |
| 有特征投影的日数 | 61 / 62（07-28 无任何 v1 桶，`features=0`） |

分路日均召回（主统计 62 日）：

| 路 | 日均 Recall@Raw |
| --- | --- |
| LLM relations | **3.06%** |
| T2 资金 Top-40 | **7.42%** |
| 埋伏池 | **0.27%** |
| 并集（Cap60） | **9.52%** |

对照臂：

| 对照 | 日均 Recall |
| --- | --- |
| `ma60` Top-30（`_pre_rank_features`） | **11.31%**（61/62 日可算；v1 `indicators` 无 `ma60_bias`，实际走旧融合回退臂） |
| 等权 dedup77 单元 Top-60（离线因子矩阵） | **22.20%** |

## 3. H1 的稳健性（不是被 12 日 LLM 失败拖垮）

LLM 路实际产出分布：

- `llm_status=ok`：50 日（主统计），其中 7 日模型返回空 relations；relations 数中位 **29**、均值 25、最大 49。
- `S2_parse_failed`：12 日；`truncated`（8000 token 撞顶、靠截断抢救）**32 日**。
- 非生产日（失败或空 relations）合计 **19 / 62**。

**对 19 个非生产日的上界**：把 19 日全部按 `Recall@Cap60=100%` 计入，其余 43 个生产日保留实测值，
主统计均值 = `(Σ_生产日实测 3.933 + 19) / 62 = 36.99% < 50%`。因此 H1 的失败**不能**归因于
12 个 `S2_parse_failed` 日 + 7 个空 relations 日；即使这些日子完美，也不达标。

**但这个上界不覆盖截断，也不覆盖输入侧上限**：43 个生产日中 **31 日**也撞了 `max_tokens=8000`
（截断抢救后仍有输出）；A4 的 prompt/证据只喂 `catalyst_calendar.events[:60]` + `major_events[:30]`
（与 `_register_glue_evidence` 一致），major 从未超 30，但 **12 日催化事件 >60**（最大 242，
累计丢 657 条）。因此 LLM 路看到的是「A6 可注册事件集」的前 60 条，不是 Node 4 全量事件，
也不是 `node4_raw_news`。本门禁判定的是「冻结事件上限 + 8k 输出 + 当前 provider 约束」下的配置，
**不是**三路并集召回能力的理论上限。放宽任一上限/换 provider 重跑生产日，属于另立预注册的新一轮。

## 4. 归因

### 4.1 提名层本身没有覆盖 Y_high

- 三路并集 p50=43、p90=60，而 `Recall@Cap60` 仅 9.52%：并集里大部分板块不是未来 5 日 `U5` top30。
- 折叠损失仅 0.65pp（家族折叠 141、cap 折叠 11）：**瓶颈在提名，不在 fold60**。
- 三条纯排序对照都高于并集：dedup77 等权 **22.20%**、v1 投影 ma60/旧融合 **11.31%**、并集 **9.52%**。
  「技术面不能做唯一入口」成立，但**完全去技术化的三路并集更弱**。

### 4.2 T2 资金路：绝对额基线 + 白名单口径错配

- 归档 `sector_flow_all/_3d` 的键是东财概念名，358 白名单是通达信板块；匹配率约 25%（10-30：125/477；08-12：70/283）。
- 绝对净流入 Top-40 结构性偏向大市值/权重板块；有 flow 日的 T2 召回 9.49%（39 日），fallback 日 3.91%（23 日）。
- 24/63 日（主统计 23/62）`_3d` 为空、回退当日绝对额；08-12 案例日 `capital_fallback=True`，种业/化肥/煤炭/铁路 **0/4** 命中，与预注册预期一致（不计为 T2 失效证据）。

### 4.3 LLM 路：事件→板块归属与 Y_high 不同源

- 有 relations 的 43 日，LLM 路召回仅 **4.42%**；并集在这些日也只有 9.53%。
- 典型日（10-30）：23 条 LLM 提名 + 40 条 T2，并集 60，`Recall@Cap60=6.67%`（2/30）。
- 32 日 8000 token 撞顶，截断抢救后中位仍有 29 条 relation；限制不是「完全没输出」，而是**输出与未来强势板块的重合极低**。
- 12 日 S2 失败集中在事件量大的日期（如 09-01：83 条催化事件，仅前 60 条入 prompt/证据，23 条被截），提示事件上限 + 输出上限是硬约束，但不是 H1 失败的主因（见 §3）。

### 4.4 埋伏池

- 63 日中 44 日 `ambush_pool` 为空；有池日通常 1–5 个。全窗口贡献 0.27% 召回。

### 4.5 案例日 2026-08-12

| 项 | 值 |
| --- | --- |
| `capital_fallback` | True |
| folded 数 | 57 |
| 种业 / 化肥 / 煤炭 / 铁路 命中 | 0 / 0 / 0 / 0 |
| `Recall@Cap60` | 13.33% |

## 5. 与预注册的偏离（逐条）

1. **v1 归档投影**：预注册按 v2 `SectorContext` 直读，但 63 个证据日全部是 v1 结构；执行改走 `legacy_v1.sector_context_from_v1`。投影后 61/62 日有 `features`（中位 53），家族折叠实际触发 141 次——与预注册「70/72 日无 features，family 折叠基本不触发」的假设相反。H1 结论不受影响（并集集合未变，折叠只会更低）。
2. **LLM provider**：DeepSeek 官方 `insufficient_balance`；改用 DashScope OpenAI 兼容端点 `qwen4-max`（`LITELLM_MODEL=openai/qwen4-max` + `OPENAI_BASE_URL`）。运行中后段 DashScope 出现 `overdue payment`，导致 12 日 `S2_parse_failed` 与 7 日空 relations。温度 0.2、`max_tokens=8000` 未变。
3. **截断抢救路径**：A4 冻结调用为 `_call_llm_async`，但该包装在 `finish_reason=length` 时直接返回空串，会丢弃 `parse_relations` 明确要求的截断抢救。执行改为直接读 runtime step 的 `raw_response` 并交给 `parse_relations`，仅在 raw 为空/不可解析时记失败；32 日 `truncated=True`。这是计划内部矛盾（A4 解析契约 vs 调用契约）的落地选择，已在本报告留痕。
4. **超时**：runtime 默认 `LLM_CALL_TIMEOUT_S=60`；A 段 25k 输入 + 8k 输出实测约 80–90s，脚本 `--llm-timeout-s` 默认 300s。
5. **冒烟恒等式**：计划写 `n_evidence_registered == 4 + n_universe`；实际为 `n_cal_events + n_major_events + 2(capital+sentiment) + 358(board refs)`，事件数逐日可变。产物新增 `n_board_refs=358` 逐日核对。
6. **ma60 对照口径**：v1 投影的 `indicators` 无 `ma60_bias`，`_pre_rank_features` 走旧融合回退（`strength_score + PRE_RANK_FACTORS`），不是 `_pre_rank_by_primary`。对照均值 11.31%，仅 07-28 无特征不可算。
7. **`catalyst_pct` 单测**：计划示例 `0.5/1.0/0.333` 与 `_pct_rank` 中点口径不相容；按 A1 的 `_pct_rank` 实现并断言 `0.5 / 0.8333 / 0.1667 / 0.0`。
8. **eq77 对照臂**：命名为「dedup77 单元等权 Top-60」（47 个 `WEIGHTED_KEYS` + 42 个新增因子 → dedup77 单元），不是 47 个原始因子直接等权。
9. **A4 事件上限**：`build_relations_prompt` 与 `register_evidence` 同用 `events[:60]` / `major_events[:30]`；major 非约束（最大 23），12 日催化事件 >60（最大 242，累计丢 657 条）。计划标题写「全量事件归属」，落地是「A6 可注册事件集前 60 条」；与输出 8k 一样属于冻结配置，放宽需另立预注册。

## 6. 验证记录

- `pytest tests/test_node6_v4_recall.py -q` → **5 passed**
- `pytest tests/test_node6_v4_veto.py -q` → **5 passed**（B 段代码已备但**审计未执行**，门禁未过）
- `scripts/audit_node6_v4_recall.py --days 2 --dry-run --skip-eq77` → `llm_status=dry_run`、`n_raw=41/42`、`n_board_refs=358`
- 全量：63 日、`n_labeled=62`；`data/_replay/node6_v4_recall.json` 存在
- `data/_replay/node6_v4_veto.json` **不存在**（门禁 1 FAIL）

## 7. 处置建议（不由本报告执行）

- **A 段判定为 stop**：三路并集不能作为 Node 6 v4 的召回层，H1 距离门槛约 40pp，且在最宽松补全下仍不过。
- 若未来重开召回线，先解决两件事再谈 B/C：
  1. 资金流键与板块白名单的口径统一（东财概念 ↔ 通达信板块），否则 T2 天花板被 25% 匹配率锁死；
  2. dedup77 等权（22.2%）与 v1 ma60/旧融合（11.3%）都高于新闻+资金并集（9.5%），下一轮不应再假设「去技术面」必然提升召回。
- T3 微观异动按原计划另立一轮，不在本报告范围。
