# Node 2 / Node 6 重构：去技术面入口的召回驱动架构 v4（修订版）

## Context

技术面做"选 K"入口已被证伪（ma60 Top30 对 Y_high top30 的 K30 召回约 14%，72 因子 1023 子集 OOS Δ 全负，A6 strength 在 K30 孔径内无 alpha，R 评分 K30 `tie_rate=98.12%`）。用户裁决：Node 2 只做技术面无损供数；Node 6 初筛不再以技术面为核心；base77/ma60 不再截断；固定槽位与"选板"阈值删除；第一轮离线（零生产改动）；T3 微观异动另立一轮。

本版在原 `召回驱动架构_PLAN.md` 基础上落地 10 项 review 修正（C1 只增不删 / catalyst_pct 量纲 / fold 单测算术 / B2 排序区分度 / T2 绝对额基线 / 先否决后折叠 / A4 证据闭包 / 标签映射 / 日集数量 / 折叠并列键）。

三段门禁，前一段不过后一段停：
- **A. 召回层**（离线）：三路并集（LLM 全量事件归属 ∪ T2 资金 ∪ 埋伏池）上测 Recall@Cap60，日均 ≥ 50% 才进 B。
- **B. 否决与折叠**（离线）：删 `composite<40` 硬否决，测 R 评分在 folded 池内的排序区分度，决定精评是否需要 LLM。
- **C. 生产接线**（`GOT_NODE6_CORE=v4`，影子）：A/B 均过后才做；默认仍 v2，旧 v2 符号一个不删。

已核实的代码事实（本会话读）：
- `PRE_RANK_K=30`（`aggregator.py:146`）、`_ma60_bias_of`（:3164）、`SectorIntel.ma60_bias`（`schemas.py:943`）、`shortlist_rank` 6 处消费（`node2/output.py:91`、`node6/evidence.py:39`、`select.py:53`、`fusion_features.py:616`、`aggregator.py:1677/1778/3239`）——全部属于 v2 默认路径，C 段不动。
- `_build_glue_prompt`（`aggregator.py:1921`）已喂 `sector_flow_all_3d` 全量；`_parse_glue_response`（:2132）fence/截断抢救；relation 校验 :2232-2264（`board_code ∉ code_to_name` 丢弃；evidence 不在闭包 → 整次 raise）。
- `_register_glue_evidence`（:2391-2487）：event/major_events/`sector_flow_all_3d`/sentiment 四类在 `candidates` 循环之前注册，与 candidates 无关；`board:{code}` 只对 `detail.code` 非空的 candidate 注册，传 `[]` 不注册任何 board 证据。
- `_pct_rank`（`aggregator.py:1257`）截面百分位 ∈ [0,1]。
- `IdentityIndex.match`（`identity.py:86`）：exact 0.95 / alias 0.85 / resolver 0.75 / substring 0.4；`SCORE_ADMISSION=0.75`。
- `sector_flow_all` 是绝对净流入亿元（`capital_flow_metrics.py:250` `round(row["net"],2)`，`persistence.py:352` 注释"净流入单位为亿元"）。归档 `sector_flow_metrics` 为空（11-18：n=0）→ `per_stock`/`flow_ratio` 历史不可回读。
- 归档 `sector_flow_all`/`_3d` 含通道/聚合键（11-18：沪股通/深股通/融资融券/同花顺漂亮100/证金持股），且**均不在 358 白名单**。`load_capital_flow_series` 透传不重放过滤是生产 bug，本轮不修（违反零生产改动）。
- 08-12：`capital.json` 283 个 flow 键，仅 70 个在白名单内；`_3d` 为空；白名单-only 绝对额 Top-40 不含化肥/铁路/煤炭（种业 880710 当日无 flow 键）。案例日 T2 路预期召回 0/4。
- `_load_data()`（`audit_node2_full_sample_factor_panel.py:212`）返回 `dates, codes, ret, b, U, x, regime, days`；`_build_days`（:185）的 `day["y_set"]` 是**全局行号**（`by_date[d] = flatnonzero(dates==d)`），`codes[i] for i in y_set` 直接成立，无需二次映射。
- `board_ohlcv_cache.json` 358 板块，payload `{name, dates[], close[], ...}`。
- `capital.json` 归档 69 日，`_3d` 非空 43 日；标签覆盖到 2026-11-09。

## Approach

### 第一段 A：召回层（离线，门禁 1）

#### A1. 预注册

创建 `docs/got/plans/GOT_NODE6_V4_RECALL_PREREGISTRATION_20261201.md`，写死：
- H1：三路并集先否决后折叠到 60 后，对 Y_high top30 的日均 Recall@Cap60 ≥ 50%。
- H2（无历史依据，预注册设定）：日均 Recall@Raw − Recall@Cap60 ≤ 8pp。
- 对照：同日 ma60 Top30 召回（`AggregatorNode._pre_rank_features` 口径）；等权 77 因子 Top-60 召回（同 K）。
- R 评分 A 段定义：`0.5*capital_pct + 0.5*catalyst_pct`；`capital_pct` = `_pct_rank(flow)`，缺失 0.5；`catalyst_pct` = 有归属板块 `strength/100 × confidence` 的 `_pct_rank`，无归属 **0.0**。
- 折叠并列键 `(-r_score, -len(sources), code)`。
- T2 口径：绝对额基线。`sector_flow_all_3d` 缺失 → 当日 `sector_flow_all`（`capital_fallback=True`）。预注册明示偏置：大市值板块结构性霸榜；08-12 案例日 T2 预期召回 0/4，不计为 T2 失效证据。
- 执行顺序固定：Layer 1 并集 → `apply_vetoes`（A 段仅 `invalid_data`，其余三个键 B 段启用）→ `fold_to_cap(60)`。
- 案例日 2026-08-12：不计 H1 主统计；要求种业/化肥/煤炭/铁路至少 2 个进 folded；`capital_fallback=True` 留痕。
- 主指标 Recall@Cap60；次指标 Recall@Raw、并集 p10/p50/p90、`per_source_recall{llm,t2,ambush}`、`board_hallucination_rate = board_dropped / board_total`、`evidence_dropped`、`n_unmatched_flow_keys`。
- 门禁：H1 且 H2 → 进 B；否则停，写报告归因，不进 B。

#### A2. 白名单

新脚本 `scripts/audit_node6_v4_recall.py`，纯函数放 `src/got/node6/recall.py`（脚本 import；C 段生产复用同一份实现，不另写）：

```python
def build_universe(ohlcv_cache: dict) -> dict[str, dict]:
    """{code: {"code","name"}}；code = cache 键，name = payload["name"]。不读 sector.features。"""

def family_of(code: str, features: list[dict]) -> str:
    """sector.features[*].frame_group 有则用，否则 "其他"。"""
```

A 段 family 折叠只对非"其他"生效；70/72 日无 features → 基本不触发，预期行为。

#### A3. T2 资金提名

```python
def t2_capital_nominees(capital_evidence_sector_flow: dict, universe: dict,
                        *, top_k: int = 40) -> tuple[dict[str, float], dict]:
    """flow_map = sector_flow_all_3d 非空用之，否则 sector_flow_all（counters["capital_fallback"]=True）。
    前置过滤：name 命中 is_capital_channel(name) 或 is_noise_pattern(name) → 丢弃（counters["n_channel_dropped"]）。
    对剩余每个 key 经 IdentityIndex(universe.values()).match(key)，confidence < 0.75 → 丢弃（n_unmatched）。
    同一 code 多个 key 命中 → 取 flow 最大的 key。
    按 flow 降序取 Top-K；返回 ({code: flow}, counters{n_flow_keys, n_channel_dropped, n_unmatched, capital_fallback})。"""
```

`is_capital_channel` 来自 `src/got/capital_flow_metrics.py:87`，`is_noise_pattern` 来自 `src/got/board_filter.py:95`。

#### A4. LLM 全量事件归属（relations-only）

不调 `_agent_semantic_glue`。脚本内：

```python
def build_relations_prompt(universe, news, capital, sentiment) -> str:
    """输入块照抄 _build_glue_prompt（aggregator.py:1921）的 event/major_events/flow_3d/情绪四段；
    候选白名单 358 行 `code | name`（不带 strength_raw）；不喂热榜。
    输出 schema 只允许 {"relations":[{event_id,board_code,strength,direction,confidence,propagation_path,evidence_ids}]}。
    prompt 明示：board_code 只能从白名单选；evidence_ids 只能从注册集合选（含 board:<code>）；没把握不输出。"""

def register_evidence(node, universe, news, capital, sentiment) -> list:
    """不调 _register_glue_evidence（它对 candidates=[] 不注册 board 证据）。
    runtime = node._ensure_runtime()；四类（event ≤60 / major_events ≤30 / capital.sector_flow_all_3d / sentiment.global）
    照抄 :2402-2448；再对 universe 每个 code 注册 kind="market", locator=f"board:{code}", content={"name"}, quote=name。"""

def parse_relations(raw: str, universe: dict, closure: set[str]) -> tuple[list[dict], dict]:
    """抄 _parse_glue_response(:2132) fence/截断抢救，再抄 :2232-2264 relation 循环但不 raise：
    board_code ∉ universe → 丢弃 board_dropped；evidence_ids 任一不在 closure → 丢弃 evidence_dropped；
    无 propagation_path 或无 evidence_ids → confidence 封顶 0.5。返回 (relations, {board_total, board_dropped, evidence_dropped, n_out})。"""
```

调用：`refs = register_evidence(node, universe, news, capital, sentiment)`；`closure = {ref.evidence_id for ref in refs}`；
`raw = await node._call_llm_async(prompt, temperature=0.2, max_tokens=8000, call_type="node6.v4_relations", evidence_refs=refs)`（`evidence_refs` 必传：闭包校验 `allowed_evidence_ids` 在 :2633 由它派生，不传则 evidence_id 不生成）；
`relations, counters = parse_relations(raw, universe, closure)`；空串 → `llm_status="S1_empty"`；解析异常 → `"S2_parse_failed"`；两种情况 LLM 路按 0 计，不重试。

LLM 提名：`{r["board_code"] for r in relations if r["confidence"] >= 0.5 and r["direction"] != "negative"}`。

#### A5. 并集、否决、折叠、打标、汇总

```python
@dataclass
class Row:
    code: str; name: str; sources: list[str]; family: str; capital_pct: float; catalyst_pct: float
    @property
    def r_score(self) -> float: return 0.5 * self.capital_pct + 0.5 * self.catalyst_pct

def apply_vetoes(rows, universe, ohlcv_cache, date, relations, *, active: set[str],
                 overheat_limit: float = 0.3, features_by_code: dict = None) -> tuple[list[Row], dict]:
    """active ⊆ {stale, invalid_data, extreme_overheat, negative_catalyst}；A 段只传 {"invalid_data"}。
    invalid_data：cache[code] 当日 dates 索引处 close 缺失/NaN → 否决。
    stale：features_by_code[code]["lifecycle"]["days_since_launch"] > 20 → 否决；无 features 不否决。
    extreme_overheat：features_by_code[code]["overheat_severity"] > overheat_limit。
    negative_catalyst：relations 中该 code 有 direction=="negative" 且 confidence>=0.5。
    返回 (kept, veto_by_key{key: n})。"""

def fold_to_cap(rows, *, cap=60, family_cap=2) -> tuple[list[Row], dict]:
    """sort key (-r_score, -len(sources), code)；family 非"其他"且已入 2 个 → family_trimmed；
    到 cap 停 cap_trimmed。返回 (folded, {family_trimmed, cap_trimmed})。"""

def compute_recalls(folded, raw, labels: set[str]) -> dict:
    """Recall@Cap60 = |folded ∩ labels| / |labels|；Recall@Raw = |raw ∩ labels| / |labels|；labels 空 → 两者 None。"""
```

- `capital_pct`：universe 内有 flow 的板块 `_pct_rank(flow)`；无 flow 0.5。
- `catalyst_pct`：有 ≥1 条非 negative relation 的板块取 `max(strength/100 × confidence)`，对这些值做 `_pct_rank`；无归属 0.0。
- 埋伏池：`json.load(unified.json)["ambush_pool"]` 的 `sector_code`。
- 标签：`label_by_date = {day["date"]: {str(codes[i]) for i in day["y_set"]} for day in days}`（`y_set` 是全局行号，直接索引 `codes`）。
- 日集：`evidence_days()` = 归档日 ∩ 标签日（四 context + unified 齐全），**不要求 `agent_glue.json`，不设上限**；预期 ≈ 43 − 11-10 之后无标签日 ≈ 40 日 + 08-12。
- 输出 `data/_replay/node6_v4_recall.json`：`meta / summary{recall_cap60_mean, recall_raw_mean, ma60_top30_mean, fold_loss_mean, union_p10/p50/p90, per_source_recall{llm,t2,ambush}, board_hallucination_rate, evidence_dropped_total, h1_pass, h2_pass, n_labeled} / days[...] / case_0812`。
- 每日落盘 `data/_replay/node6_v4_recall/{date}_relations.json`（原始 relations + counters），不写生产 `agent_glue.json`。

### 第二段 B：否决与折叠（门禁 2，只在 A 过后做）

#### B1. 否决集重标

新脚本 `scripts/audit_node6_v4_veto.py`，复用 `recall.py`：
- `stale`：`sector.features[*].lifecycle.days_since_launch > 20` → 否决；无 features 不否决。
- `extreme_overheat`：`overheat_severity > limit`；`limit` 扫 0.2/0.3/0.4，取"否决后 Recall@Cap60 下降 ≤ 1pp 的最大值"。
- `negative_catalyst`：relations 中 `direction=="negative"` 且 `confidence ≥ 0.5`。
- **不实现** `composite<40` 与 `strength_score<50`。
- 顺序固定：并集 → `apply_vetoes(active=全部四键)` → `fold_to_cap(60)`。

#### B2. R 评分排序区分度与精评去留

folded 池内（U 列 = `(ret5 − bench) / (vol20·√N)`，来自 `_load_data`）：
- `tie_rate`：同日 r_score 最大并列组 / 池大小，取日均；前置条件 `< 30%`。
- `top15_excess`：日均 `[mean(U[folded ∩ top15_by_r]) − mean(U[folded])]`。
- `rank_ic`：日均 Spearman(r_score, U) 于 folded 池内（池内有效 U 数 ≥ 10 才计，否则该日跳过）。
- 决策规则（写死）：`tie_rate < 30%` **且** `top15_excess > 0` **且** `rank_ic > 0` → `refine_mode="rules"`（精评不再调 LLM strengths）；否则 `"llm"`（≤60 候选输出 strengths，`GLUE_MAX_TOKENS=24000`）。写入 `node6_v4_veto.json.refine_mode`。

### 第三段 C：生产接线（门禁 3，A/B 均过后）

#### C1. Node 2 供数层（`src/got/node2/output.py`）——只增不删

- `SectorContext`（`schemas.py:430`）新增 `tech_quintile: dict[str, float] = Field(default_factory=dict)`，code → 77 因子等权截面分位 0–1，由 `build_universe_features`（`scripts/backtest_node2_v2_universe.py:126`）的生产版在 Node 2 输出阶段计算；无 `board_ohlcv_cache` 时 `{}`。
- `SectorContext` 新增 `veto_flags: dict[str, list[str]] = Field(default_factory=dict)`，由现有 `lifecycle` 推导（`stale` / `invalid_data`）。
- **不删** `PRE_RANK_K` / `shortlist_rank` / `ma60_bias` / `_ma60_bias_of`；v4 路径不消费它们。删除归"下线 v2"轮。

#### C2. Node 6 v4 路径（`GOT_NODE6_CORE=v4`）

`src/got/node6/policy.py`：
- 新增常量 `POLICY_VERSION_V4 = "v4"`；`VALID_CORES = (POLICY_VERSION_V2, POLICY_VERSION_V3, POLICY_VERSION_V4)`。
- `load_node6_policy`（:159）：`effective == POLICY_VERSION_V4` 时**不**调用 `resolve_veto_set`（那是 v3 的 fail-fast；v4 否决集由 `Node6V4Policy.active_vetoes` 固定给出），其余逻辑不动。
- 新增 `@dataclass(frozen=True) class Node6V4Policy`：`policy_version="v4"`、`cap=60`、`family_cap=2`、`t2_top_k=40`、`relation_min_conf=0.5`、`refine_mode: str = "rules"`（B 段冻结后改默认值）、`veto_overheat_limit: float = 0.3`（B 段冻结后改默认值）、`active_vetoes: tuple[str, ...] = ("stale","invalid_data","extreme_overheat","negative_catalyst")`；新增 `load_v4_policy(env=None) -> Node6V4Policy` 读 `GOT_NODE6_V4_<FIELD大写>` 覆盖（缺省即 dataclass 默认）。

`aggregator.py`：
- :216 `self._node6_policy_version = resolve_policy_version()` 不动；新增 `self._v4_policy = load_v4_policy() if self._node6_policy_version == "v4" else None`。
- :287 `v3_mode` 不动；新增 `v4_mode = self._node6_policy_version == "v4"`；`if v3_mode: … elif v4_mode: candidates_for_glue, member_to_group_glue = [], {}`；后续 v2 胶水链路在 `v4_mode` 下整体跳过（`glue_status="skipped_v4"`），`sector_intels` 由 `_run_v4` 接管。
- 新增 `_run_v4(self, sector, capital, news, sentiment, regime, as_of) -> list[SectorIntel]`，顺序写死：`build_universe` → 三路提名（`t2_capital_nominees` ∪ LLM（`build_relations_prompt` → `register_evidence` → `_call_llm_async(evidence_refs=refs)` → `parse_relations`）∪ 埋伏池 `sector.features[*].lane_hint=="ambush"` 的 code）→ `apply_vetoes(active=self._v4_policy.active_vetoes, overheat_limit=self._v4_policy.veto_overheat_limit)` → `fold_to_cap(self._v4_policy.cap, family_cap=self._v4_policy.family_cap)`。
- `SectorIntel` 构造：folded 内全部 `classification="actionable"`；持仓板块 `"watch"`；否决板块 `"caution"`；`selection_source` 单路 `{llm,t2,ambush}`、多路 `"union"`；`strength_score` 填 `r_score*100`，`composite_score` 填 `r_score*100`，`sector_role="v4_recall"`；其余字段沿用 v2 构造处（:3230-3245）的默认值，`ma60_bias=None`、`shortlist_rank=None`。
- 旧 v2 `_collect_sector_candidates` / `_collect_v3_candidates` / `_classify_all_sectors` / `_pre_rank_features` 原样保留。

#### C3. 归档与影子

- `UnifiedContext` 新增 `node6_v4_meta: dict = Field(default_factory=dict)`（`schemas.py`），落 `unified.json`；内容 `{cap, family_cap, n_universe, n_raw, n_vetoed, veto_by_key, llm_status, refine_mode}`。
- `src/got/shadow_registry.py` 登记影子项 `node6_v4_core`（到期 2027-01-15，四问自检写进登记备注）。
- 影子模式：`GOT_NODE6_CORE=v4` **且** `GOT_NODE6_V4_SHADOW=1` → :216 后 `self._node6_policy_version` 强制回 `"v2"`（v2 仍跑并写 `unified.json`），v4 在 `run()` 末尾独立执行 `_run_v4` 并只写 `data/got_daily/YYYYMMDD/_replay/node6_v4/{date}.json`（含 `sector_intels` 序列化 + `node6_v4_meta`）；异常 `try/except` 只 warn 不阻断。非影子（`GOT_NODE6_CORE=v4` 无 SHADOW）才走 :287 的 `v4_mode` 分支接管 `unified.json`。两者缺省 v2。

### 依赖顺序

A1 → `recall.py` 纯函数 + 单测 → A 脚本 `--dry-run` → A 全量 → 门禁 1 → B1/B2 → 门禁 2 → C1 → C2 → C3。A 段脚本与 C 段生产共用 `recall.py`。

## Critical files & anchors

- `src/got/nodes/aggregator.py` — `_pct_rank`(:1257) 复用；`_build_glue_prompt`(:1921) 输入块照抄；`_parse_glue_response`(:2132) 抄源；relation 校验 :2232-2264 抄源；`_register_glue_evidence`(:2391) **不复用**（candidates=[] 不注册 board 证据），A4 自注册；`_call_llm_async`(:7037)；`_collect_sector_candidates`(:1726)/`_classify_all_sectors`(:3244)/`_pre_rank_features`(:1272)/`_ma60_bias_of`(:3164) C 段不动。
- `src/got/node6/identity.py` — `IdentityIndex.match`(:86)，置信 exact 0.95 / alias 0.85 / resolver 0.75 / substring 0.4；T2 用 0.75 门槛。
- `src/got/capital_flow_metrics.py` — `is_capital_channel`(:87) + `src/got/board_filter.py` `is_noise_pattern`(:95)，T2 前置过滤。
- `scripts/audit_node2_full_sample_factor_panel.py` — `_load_data`(:212) / `_build_days`(:185)，Y 标签唯一来源；`day["y_set"]` 是全局行号。
- `data/_replay/board_ohlcv_cache.json` — 358 板块白名单 + 当日 close 校验。

## Verification

前提：`cd E:/daily_stock_analysis`；`PY=D:/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe`；`.env` LLM key 可用；`GLUE_MAX_TOKENS` 不设（A 段显式 `max_tokens=8000`）。

**A 段**
1. 单测 `tests/test_node6_v4_recall.py`（新建）：
   - `fold_to_cap`：135 行 = 3 个非"其他" family 各 25 + 60 行 "其他"，r_score 递减、同分按 sources 数 → 输出 60 行、每非"其他" family ≤ 2、`family_trimmed == 69`、`cap_trimmed == 6`。
   - `parse_relations`：raw 含 1 条合法 + 1 条 `board_code="000000"` + 1 条 `evidence_ids=["ev_x"]` 不在闭包 → 1 条合法、`board_dropped == 1`、`evidence_dropped == 1`、不 raise。
   - `t2_capital_nominees`：flow 键含 `"半导体"`/`"半导体概念"` + `"融资融券": 999.0` → 只映射 880491 一次取最大 flow、`n_channel_dropped == 1`、`"融资融券" ∉ nominees`。
   - `catalyst_pct`：3 板块 A(strength=60,conf=0.6) B(90,0.9) C(20,0.5) + 板块 D 无归属 → A/B/C 分位 0.5/1.0/0.333，D == 0.0；任一有归属板块 r_score > D。
   - `compute_recalls`：labels 30，folded 60 含 18 → `recall_cap60 == 0.6`。
2. 冒烟（无 LLM）：`$PY scripts/audit_node6_v4_recall.py --days 2 --dry-run` → 2 日 `llm_status == "dry_run"`、`n_raw ≥ 40`、每日 `n_evidence_registered == 4 + n_universe`（358 → 362）、`recall_raw` 为数。
3. 全量：`$PY scripts/audit_node6_v4_recall.py`（跑全部交集日）→ `node6_v4_recall.json` 存在、`summary.n_labeled ≥ 35`、`per_source_recall.t2` 为数；2026-08-12 `capital_fallback == True`、`case_0812.folded_hits` 列出种业/化肥/煤炭/铁路命中情况（照实记录，T2 路预期 0）；任选一个标签日 `llm_status == "ok"` 且 `n_out ≥ 5`。
4. 门禁 1：终端打印 `H1 PASS/FAIL`、`H2 PASS/FAIL`；FAIL 时 `data/_replay/node6_v4_veto.json` 不存在。

**B 段（仅 A 过后）**
5. `$PY scripts/audit_node6_v4_veto.py` → `node6_v4_veto.json` 含 `overheat_limit_sweep`（三档 Recall@Cap60）、`tie_rate_mean`、`top15_excess_mean`、`rank_ic_mean`、`refine_mode`；终端按 B2 规则打印判定。
6. 单测 `tests/test_node6_v4_veto.py`（新建，调 `apply_vetoes(rows, universe, cache, date, relations, active=全部四键, overheat_limit=0.3, features_by_code=…)`）：
   - `features_by_code={"X": {"lifecycle": {"days_since_launch": 25}, "overheat_severity": 0.1}}`、cache 当日有 close、relations 空 → `veto_by_key == {"stale": 1}`（函数签名无 `composite` 参数，证明 `composite<40` 已删）。
   - `overheat_severity=0.5` 且 `days_since_launch=5` → `veto_by_key == {"extreme_overheat": 1}`。
   - `relations=[{"board_code": "X", "direction": "negative", "confidence": 0.6}]`，features 干净 → `veto_by_key == {"negative_catalyst": 1}`。
   - cache 当日无 `X` 的 close → `veto_by_key` 含 `"invalid_data": 1`（优先级：同一行多键全记，不去重）。
   - `active={"stale"}` 且同时满足 overheat → 仅 `{"stale": 1}`（`active` 门控生效）。

**C 段（仅 A/B 均过后）**
7. `GOT_NODE6_CORE=v4 GOT_NODE6_V4_SHADOW=1 $PY main.py --got`（一个交易日，`timeout: 0`）→ `data/got_daily/<date>/unified.json` 仍为 v2 产物（`node6_policy_version == "v2"`、`confirmed_sectors` 非空且与无 v4 环境变量时一致）；同目录 `_replay/node6_v4/<date>.json` 存在、`n_folded ≤ 60`、`node6_v4_meta.n_vetoed ≥ 0`。
8. `$PY -m pytest tests/test_node6_*.py tests/test_node2_*.py -q` 全过（默认路径零改动）。
9. `$PY -m pytest tests/test_got_sector_context_schema.py -q`（若不存在则跑 `tests/` 中 grep `SectorContext` 的测试文件）全过（新增字段有默认值，旧归档反序列化不崩）。

## Assumptions & contingencies

- A 段 relations 日均 < 5 条 → 报告记"全量白名单归属不可用"，不换名单重跑；H1 仍按并集算；若 H1 过，B 段 `refine_mode` 强制 `"rules"`。
- 08-12 无 `agent_glue.json`、`_3d` 为空：不计 H1 主统计；LLM 归属失败则案例只看 T2+埋伏，照实写。
- `S2_parse_failed` ≥ 10 日 → A 段按失败态计，报告记"输出上限是硬约束"；若 H1 仍过，B 段 `refine_mode` 加分支 `llm_batched`（本轮不实现）。
- `sector.features` 为空日 `family="其他"`，`stale` 不生效；B 报告按"有 detail 日 / 无 detail 日"分开统计。
- T2 口径为绝对额，`sector_flow_metrics` 归档为空，`per_stock`/`flow_ratio`/Z-score 本轮均不可用；若 `per_source_recall.t2` 日均 < 20% 且 H1 过，下一轮补生产侧 `per_stock` 落盘后再修 T2。
- 用户可覆盖 CLI：`--cap 60 --family-cap 2 --t2-top-k 40 --min-conf 0.5 --days N`；预注册冻结后改参数需在报告里注明偏离。
