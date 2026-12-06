# Node 2 / Node 6 整体重构：去技术面入口的召回驱动架构（v4）

## Context

技术面做"选 K"入口已被证伪：ma60 Top30 对 Y_high top30 的 K30 召回约 14%，72 因子 1023 子集 OOS Δ 全负（BH q=1），A6 strength 在 K30 孔径内排序无 alpha（h5 −0.16pp），R 评分在 K30 上 `tie_rate=98.12%`。用户裁决：Node 2 只做技术面无损供数；Node 6 推翻重来，初筛不再以技术面为核心；base77/ma60 不再截断；固定槽位与"选板"阈值删除；第一轮离线（零生产改动）；T3 微观异动另立一轮。

本轮交付一条完整链路，分三段门禁，前一段不过后一段停：
- **A. 召回层**：新离线脚本，用归档日在"LLM 全量事件归属 ∪ T2 资金 ∪ 埋伏池"三路并集上重跑 A6 第一段（relations-only prompt），输出 Recall@Raw（折叠前）/ Recall@Cap60（折叠后）；日均 Recall@Cap60 ≥ 50% 才进 B。
- **B. 否决与折叠**：在 A 的并集上删除 `composite<40` 硬否决，只留 stale / 数据不可用 / 极端过热 / negative_catalyst；测 R 评分在新池上的 `tie_rate`，决定精评是否需要 LLM。
- **C. 生产接线（`GOT_NODE6_CORE=v4`）**：A/B 均过后才做。Node 2 删 K30 截断只供数；Node 6 新增两段式 v4 路径，默认仍 v2，跑影子 ≥10 日再提切换。

关键代码事实（已读）：
- A6 prompt 候选白名单来自 `_collect_sector_candidates` / `_collect_v3_candidates`，`PRE_RANK_K=30`、`MAX_GLUE_CANDIDATES=40`（`src/got/nodes/aggregator.py:146-147`）；`_build_glue_prompt`（:1921）已把 `sector_flow_all_3d` 全量喂进 prompt，只有候选白名单被截。
- `_parse_agent_glue` relation 校验（:2232-2264）：`board_code ∉ code_to_name` 丢弃并记 warning；无 propagation_path 或无 evidence_ids → confidence 封顶 0.5；evidence_ids 不在闭包内 → 整次 raise（`S2_validate_failed`）。
- 归档白名单：`sector.features` **只有 2026-11-16/11-18 两日非 0**（161/168），其余 70 日为 0；`board_ohlcv_cache.json` 有全量 358 板块 `name/dates/OHLCV`，是跨日稳定白名单。
- 标签：`audit_node2_full_sample_factor_panel._load_data()` → `days[*]`：`date`（`YYYY-MM-DD`）、`y_set`（行索引，需经 `codes[i]` 映射）、`rows`；覆盖 561 日 2024-07-16 ~ 2026-11-09，含 2026-08-12。
- 36 日 A6 回放：relations 日 4–57 条，strengths 30 条/日；2026-11-18 为 `S1_empty`（余额耗尽）。
- 2026-08-12：`unified.json` 43 confirmed、`capital.sector_flow_all` 283 板块（无 `_3d`）、`news.major_events` 15、`catalyst_calendar.events` 0、无 `agent_glue.json`。
- `_call_llm_async(prompt, *, temperature, max_tokens, max_retries=3, call_type, timeout=60.0, evidence_refs=None) -> str`；空串 = 失败。
- `IdentityIndex(boards)` / `find_flow_key(index, flows, code, min_confidence=0.75)`（`src/got/node6/identity.py:67/126`）；`build_identity` 读 `code/name/aliases/family|frame_group`。

## Approach

### 第一段 A：召回层（离线，门禁 1）

#### A1. 预注册

创建 `docs/got/plans/GOT_NODE6_V4_RECALL_PREREGISTRATION_20261201.md`，写死：
- H1：三路并集折叠到 60 后，对 Y_high top30 的日均 Recall@Cap60 ≥ 50%。
- H2（预注册设定，无历史依据）：折叠不误杀，日均 Recall@Raw − Recall@Cap60 ≤ 8pp。
- 对照：同日 ma60 Top30 召回（`AggregatorNode._pre_rank_features` 口径）与等权 77 因子召回（同 K）。
- 案例日：2026-08-12（无 `agent_glue.json`，不计入 H1 主统计），要求种业/化肥/煤炭/铁路至少 2 个进 folded；`capital_fallback=True` 留痕。
- 主指标 Recall@Cap60；次指标 Recall@Raw、并集大小 p10/p50/p90、各路单独召回、relation 幻觉率（`board_dropped / board_total`）。
- 门禁：H1 且 H2 → 进 B；否则停，写报告归因，不进 B。

#### A2. 白名单（跨日稳定，不依赖 `sector.features`）

新脚本 `scripts/audit_node6_v4_recall.py`，脚本内：

```python
def build_universe(ohlcv_cache: dict) -> dict[str, dict]:
    """白名单 = board_ohlcv_cache.json 全量 358 板块。
    返回 {code: {"code","name"}}；code 取 cache 键，name 取 payload["name"]。
    不读 sector.features（70/72 日为空）。"""
```

family 来源：`sector.features[*].frame_group` 有则用（仅 2 日），否则 `"其他"`（折叠时不限额）。在 A 段折叠只用 `family_cap` 对非"其他"生效，等价于 A 段基本不触发 family 折叠——这是预期，A 段主要测 cap 截断。

#### A3. T2 资金提名

```python
def t2_capital_nominees(capital, universe, *, top_k: int = 40) -> tuple[dict[str, float], bool]:
    """flow = sector_flow_all_3d（缺失 → sector_flow_all，fallback=True）。
    对每个 flow 键经 IdentityIndex(universe.values()).match(key) 映射到 code；
    未匹配丢弃并计数。按 flow 值降序取 Top-K；返回 ({code: flow}, fallback)。"""
```

注意 `find_flow_key` 是按 code 反查，这里需要按 flow 名称正查，所以用 `IdentityIndex.match(raw_name)`（同一匹配器，min_confidence 0.75）。

#### A4. LLM 全量事件归属（relations-only）

不调用 `_agent_semantic_glue`（三任务 prompt 输出 strengths 会顶 token 上限）。脚本内组装：

```python
def build_relations_prompt(universe, news, capital, sentiment, *, evidence: list) -> str:
    """输入块照抄 _build_glue_prompt：候选白名单（358 行 `code | name`，不带 strength_raw）、
    catalyst_calendar.events（_glue_strip_event）、major_events（_major_event_id + affected_sectors）、
    sector_flow_all_3d 全量、情绪全局基调。不喂热榜。
    输出 schema 只有 {"relations":[{event_id,board_code,strength,direction,confidence,propagation_path,evidence_ids}]}。
    board_code 只能从白名单选；没把握不输出。"""
```

证据索引：`node._register_glue_evidence([], news, capital, sentiment)`（传空 candidates，只注册 event/news/capital 证据）。

解析：新函数 `parse_relations(raw: str, universe: dict) -> tuple[list[dict], dict]`，抄 `_parse_glue_response`（:2132）的 fence/截断抢救；再抄 :2232-2264 的 relation 循环但**不 raise**：`board_code ∉ universe` → `board_dropped += 1` 丢弃；evidence_ids 不在闭包 → 该条丢弃计入 `evidence_dropped`（不整次失败）；无 path 或无 evidence → confidence 封顶 0.5。返回 `(relations, {"board_total","board_dropped","evidence_dropped","n_out"})`。

调用：`node._call_llm_async(prompt, temperature=0.2, max_tokens=8000, call_type="node6.v4_relations")`；空串或解析异常 → 该日 `llm_status="S1_empty"`/`"S2_parse_failed"`，LLM 路按 0 计，不重试。

LLM 提名：`{r["board_code"] for r in relations if r["confidence"] >= 0.5 and r["direction"] != "negative"}`。

#### A5. 并集、折叠、打标、汇总

```python
@dataclass
class Row:
    code: str; name: str; sources: list[str]; r_score: float; family: str

def r_score_of(row_sources, capital_pct: float, catalyst_pct: float) -> float:
    """A 段两项等权：0.5*capital_pct + 0.5*catalyst_pct（无 T3）。"""

def fold_to_cap(rows, *, cap=60, family_cap=2) -> tuple[list[Row], dict]:
    """按 r_score 降序（并列按 code）；family 非"其他"且已入 2 个 → 跳过(family_trimmed)；
    到 cap 停(cap_trimmed)。返回 (folded, counters)。"""
```

- `capital_pct`：universe 内全部板块按 flow 截面百分位（`AggregatorNode._pct_rank`），缺失 0.5。
- `catalyst_pct`：该板块 relations 的 `max(strength × confidence)`，无归属 0.5。relation 覆盖率低时多数为 0.5，折叠实际以 capital 为主——预期行为，报告里标注。
- 埋伏池：`json.load(unified.json)["ambush_pool"]` 的 `sector_code`。
- 标签：`_load_data()` 后 `label_by_date = {d: {str(codes[i]) for i in day["y_set"]} for d, day in zip(dates_by_day, days)}`——`_load_data` 返回 `dates/codes/U/.../days`，`days[k]["date"]` 是日期字符串；`y_set` 是行索引，用 `codes[rows[idx]]` 取 code（实现时按 `_build_days` 的 `y_rows` 推：`y_codes = {str(codes[i]) for i in np.concatenate([day["y_rows"]])}` 按 day 分组）。
- 日集：`evidence_days()` 改为"四 context + unified 齐全"（不再要求 `agent_glue.json`），预期 08-27 起约 45 日 + 08-12 案例日。
- 输出 `data/_replay/node6_v4_recall.json`：`meta / summary{recall_cap60_mean, recall_raw_mean, ma60_top30_mean, fold_loss_mean, union_p10/p50/p90, per_source_recall{llm,t2,ambush}, board_hallucination_rate, h1_pass, h2_pass} / days[...]`；终端打印门禁判定。
- 落盘 `data/_replay/node6_v4_recall/{date}_relations.json`（原始 relations + counters），不写生产 `agent_glue.json`。

### 第二段 B：否决与折叠（门禁 2，只在 A 过后做）

#### B1. 否决集重标（在新池上）

在脚本内实现 `apply_vetoes(rows, sector_detail_by_code, news, unified) -> (kept, vetoed)`，只保留四个键，**删除 `composite<40` 与 `strength_score<50`**：
- `stale`：`sector_detail.lifecycle` 缺失或 `days_since_launch > 20`（仅 2 日有 detail；无 detail 不否决）。
- `invalid_data`：universe code 不在 `board_ohlcv_cache` 当日有 close（缺失即否决）。
- `extreme_overheat`：`overheat_severity > 0.3`（沿用 `OVERHEAT_ADMISSION_LIMIT`，阈值在 B 段用新池重标：扫 0.2/0.3/0.4，取"否决后 Recall@Cap60 下降 ≤1pp 的最大值"）。
- `negative_catalyst`：relations 中 `direction=="negative"` 且 `confidence ≥ 0.5` 的板块。

#### B2. R 评分 tie_rate 与去留

- `r_score` 改三项等权（capital / catalyst / sentiment——sentiment 暂用 `sentiment.overall_sentiment` 映射到 0/0.5/1 的全局值，对所有板块相同，等价于无区分；A 段不测）。**B 段主指标是 capital+catalyst 两项的 `tie_rate`**（同日 r_score 并列最大组占比）。
- 决策规则（写死）：`tie_rate < 30%` 且 `h5 超额 > 0`（用 `_load_data` 的 `U` 列算 folded 池等权均值） → 精评用规则 R 评分，**不再调 LLM strengths**；否则 → 精评保留 LLM（对 ≤60 候选输出 strengths，`GLUE_MAX_TOKENS=24000`）。
- 同时输出"纯 R vs R+LLM"不可在本轮比较（LLM strengths 已证伪），不做。

### 第三段 C：生产接线（门禁 3，A/B 均过后）

#### C1. Node 2 供数层（`src/got/node2/output.py`，re-export 在 `src/got/nodes/sector_analysis.py`）

- 删除 `_pre_rank_features` 对 Node 2 的任何截断依赖：`SectorContext.candidate_universe` 保持全量（已是），新增字段 `tech_quintile: dict[str, float]`（code → 77 因子等权截面分位，0–1，全量 358），由 `build_universe_features`（`scripts/backtest_node2_v2_universe.py:126`）的生产版在 Node 2 输出阶段计算；无 `board_ohlcv_cache` 时为 `{}`。
- 新增 `veto_flags: dict[str, list[str]]`（code → `[stale|invalid_data]`），由现有 `lifecycle` 推导。
- 删除：`PRE_RANK_K` 消费方、`shortlist_rank`、`ma60_bias` 字段（`SectorIntel.ma60_bias` / `_ma60_bias_of`）在 C 段全部删除。

#### C2. Node 6 v4 路径（`GOT_NODE6_CORE=v4`）

`src/got/node6/policy.py`：`VALID_CORES = ("v2","v3","v4")`；`Node6V3Policy` 不动，新增 `@dataclass Node6V4Policy`：`cap=60, family_cap=2, t2_top_k=40, relation_min_conf=0.5, refine_mode="rules"|"llm"（B 段冻结）, veto_overheat_limit（B 段冻结）`。`resolve_veto_set` 不用于 v4。

`aggregator.py`：
- `run()` 分支 `elif self._node6_policy_version == "v4": sector_intels = self._run_v4(sector, capital, news, sentiment, regime, as_of)`。
- 新增 `_run_v4`：调 A 段同款纯函数（把脚本里的 `build_universe / t2_capital_nominees / build_relations_prompt / parse_relations / fold_to_cap / apply_vetoes` 上移到新模块 `src/got/node6/recall.py`，脚本改为 import 它——**脚本与生产共用同一份实现**）。
- `_run_v4` 产出 `list[SectorIntel]`：`classification="actionable"` 给 folded 内全部，`"watch"` 给持仓，`"caution"` 给否决；`selection_source` ∈ `{llm, t2, ambush, union}`。
- 旧 v2 路径 `_collect_sector_candidates` / `_collect_v3_candidates` / `_classify_all_sectors` 保持（默认仍 v2），不删；切换 v4 默认是后续独立裁决。

#### C3. 归档与影子

- `unified.json` 新增 `node6_v4_meta`：`{cap, family_cap, n_universe, n_raw, n_folded, n_vetoed, veto_by_key, llm_status, refine_mode}`。
- `src/got/shadow_registry.py` 登记影子项 `node6_v4_core`（到期 2027-01-15，四问自检写进登记备注）。
- 影子模式：`GOT_NODE6_CORE=v4` 时生产 v2 仍跑并写 `unified.json`，v4 只写 `data/got_daily/YYYYMMDD/_replay/node6_v4/{date}.json`——通过 `GOT_NODE6_V4_SHADOW=1` 控制；两者缺省都是 v2。

### 依赖顺序

A1 → A2–A5（A2/A3 无 LLM，先跑 `--dry-run` 验证并集）→ A 报告 → 门禁 1 → B1/B2 → B 报告 → 门禁 2 → C1 → C2 → C3。A 段与 C 段无代码共享前置（C 复用 A 的函数），所以 A 必须先落。

## Critical files & anchors

- `src/got/nodes/aggregator.py` — `_build_glue_prompt`(:1921) 输入块照抄源；`_parse_glue_response`(:2132) 解析抄源；relation 校验(:2232-2264) 抄源；`_register_glue_evidence`(:2391)；`_call_llm_async`(:7037)；`_collect_sector_candidates`(:1726) / `_classify_all_sectors`(:3244) 仅 C 段保留不动。
- `scripts/replay_node6_v3_a6.py` — 回放骨架（`evidence_days` / `load_daily_contexts` / `node._replay_mode=True`），新脚本按此结构。
- `scripts/audit_node2_full_sample_factor_panel.py` — `_load_data()` / `_build_days`(:184) 是 Y 标签唯一来源；`y_set` 是行索引需经 `codes` 映射。
- `src/got/node6/identity.py` — `IdentityIndex.match`(:86) / `find_flow_key`(:126)，T2 名称匹配复用。
- `data/_replay/board_ohlcv_cache.json` — 358 板块跨日白名单 + 当日 close 校验（`invalid_data` 否决）；非代码文件，但是 A/B/C 三段的 `universe` 真源。

## Verification

前提：`cd E:/daily_stock_analysis`；`PY=D:/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe`；`.env` LLM key 可用；无 `GLUE_MAX_TOKENS` 环境变量依赖（A 段用 `max_tokens=8000` 显式传）。

**A 段**
1. 纯函数单测 `tests/test_node6_v4_recall.py`：
   - `fold_to_cap`：70 行 3 family 各 25 → 60 行，每 family ≤2，`family_trimmed=69`（"其他" 不计）。
   - `parse_relations`：构造 raw 含 1 条合法 + 1 条 `board_code="000000"` + 1 条 `evidence_ids=["ev_x"]` 不在闭包 → 1 条合法，`board_dropped=1`，`evidence_dropped=1`，不 raise。
   - `t2_capital_nominees`：flow 键含"半导体"/"半导体概念"两个变体 → 只映射到 880491 一次，取 flow 最大。
2. 冒烟（无 LLM）：`$PY scripts/audit_node6_v4_recall.py --days 2 --dry-run` → 2 日 `llm_status=dry_run`，`n_raw ≥ 40`（T2 Top40），`recall_raw` 为数。
3. 全量回放：`$PY scripts/audit_node6_v4_recall.py --days 45` → `data/_replay/node6_v4_recall.json` 存在，`n_labeled ≥ 40`；2026-08-12 `capital_fallback=True` 且 folded 含种业/煤炭/铁路 ≥2 个（案例断言写进 JSON `case_0812`）；任选一个 label 日 `llm_status="ok"` 且 `n_out ≥ 5`。
4. 门禁 1：终端打印 `H1 PASS/FAIL` 与 `H2 PASS/FAIL`；FAIL 时 `data/_replay/node6_v4_veto.json` **不存在**（B 段未启动）。

**B 段（仅 A 过后）**
5. `$PY scripts/audit_node6_v4_veto.py --days 45` → 输出 `node6_v4_veto.json`：`overheat_limit_sweep` 三档 Recall@Cap60、`tie_rate_capital_catalyst`、`h5_excess_folded`；`refine_mode` 按 B2 规则打印并写入 JSON。
6. 否决单测 `tests/test_node6_v4_veto.py`：构造 row `composite=35, overheat=0.1, stale=False, invalid=False, negative=False` → **不被否决**（验证 `composite<40` 已删）；`overheat=0.5` → 否决键 `extreme_overheat`。

**C 段（仅 A/B 均过后）**
7. `GOT_NODE6_CORE=v4 GOT_NODE6_V4_SHADOW=1 $PY main.py --got`（一个交易日） → `data/got_daily/<date>/unified.json` 仍是 v2 产物（`node6_policy_version=="v2"`），同目录 `_replay/node6_v4/<date>.json` 存在且 `n_folded ≤ 60`。
8. `tests/` 现有 v2 测试全过（`$PY -m pytest tests/test_node6_*.py -q`），证明默认路径零改动。

## Assumptions & contingencies

- A 段 relations 在 358 全量白名单上日均 < 5 条 → 报告记"全量白名单归属不可用"，**不换名单重跑**；H1 仍按并集算（T2+埋伏兜底），若 H1 过则 B 段 `refine_mode` 强制 `"rules"`。
- 08-12 无 `agent_glue.json`：不计 H1 主统计；若 08-12 LLM 归属失败，案例断言只看 T2+埋伏能否捞到种业/煤炭/铁路，结果照实写。
- LLM 截断（`S2_parse_failed` ≥ 10 日）→ A 段按失败态计，报告记"输出上限是硬约束"；若 H1 仍过，B 段 `refine_mode` 加分支 `llm_batched`（≤60 精评分 2 批），不在本轮实现。
- `sector.features` 为空的 70 日，`family="其他"`，A 段 family 折叠不触发；B 段否决的 `stale` 只能对 2 日生效——报告里按"有 detail 日"与"无 detail日"分开统计。
- 用户可覆盖 CLI：`--cap 60 --family-cap 2 --t2-top-k 40 --min-conf 0.5 --days 45`；预注册冻结后改参数需在报告里注明偏离。
