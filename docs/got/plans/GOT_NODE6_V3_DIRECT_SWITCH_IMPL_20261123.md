# GOT Node 6 v3 直接切换实施计划（2026-11-23）

> 性质：**实施计划**，不是预注册结果文件。正式判定前另冻结
> `GOT_NODE6_V3_DIRECT_SWITCH_PREREGISTRATION_20261123.md`。
> 上游裁决：2026-11-23 用户裁决——**v2 不作基准、删除影子模式、v3 回测稳定胜率与收益即直接切换**。
> 上游计划：`GOT_NODE6_V3_PLAN_20261118.md`；旧预注册：`GOT_NODE6_V3_PREREGISTRATION_20261118.md`。
> 锚点：`f784707`（Node 2 `ma60_bias` 短名单主键转正）+ 当前工作区 Node 6 v3 Phase 0–3 代码与报告。
> 结论先行：**当前 v3 未达直接切换线**；本计划把“修复契约 → 对齐回测口径 → 补足证据 → 预注册判定 → 直接切/不切”拆成可执行批次，全程离线，不新增影子。

---

## 0. 目标、非目标、完成定义

### 0.1 目标

1. 把 Node 6 v3 的**生产路径与回测路径**对齐：同一孔径、同一身份准入、同一评分、同一否决策略、同一仓位/现金口径。
2. 在 **K=30 短名单孔径**上回答：v3 评分是否有稳定、可测的胜率与收益优势；不再用 v2/v1 桶或 v2 候选集作参照。
3. 以预注册阈值做**一次性判定**：通过则 `GOT_NODE6_CORE=v3` 默认直接切换；不通过则保持 v2，记录原因，不做影子、不事后挑参数。
4. 修复当前代码中会污染回测/生产一致性的契约问题（role、veto、身份准入、仓位零值、评分重复、v2 提升旁路）。

### 0.2 非目标

- 不以 v2 作基准、不做 v3−v2 配对、不引用 v1/v2 闸门消融读数作为 v3 证据。
- 不新增 `*_SHADOW`、不跑 v2/v3 双跑、不等“≥10 个影子交易日”。
- 不在 Node 6 搜索新因子、不扩 K、不调 `_pre_rank_features`、不建补偿筛选层。
- 不用 `strength` 做选择/排序/门槛（screener `sector_score` 事实字段除外）。
- 不用点估计退役/保留闸门；不用事后挑 N、挑 horizon、挑臂、挑日期。
- 不把“回测未过”解释成“需要影子”；回测未过就明确不切，并给出 v3 内部或 Node 2 召回的下一条路径。
- 不把 Node 2 召回问题塞进 Node 6；K=30 的召回上限单独报告，不是 v3 闸门的替代。

### 0.3 完成定义（DoD）

- 所有 P0 契约修复合入，v2 路径有零变化测试；v3 路径有 golden/冒烟测试。
- 新增回测阶段均有产物、测试、协议哈希；`n_days/n_blocks/effective_days/coverage/tie_rate` 全量落盘。
- A6 孔径回放与（可选的）Node 4 归属回采有明确结果；未跑就是 `not_evaluated`，不伪造。
- 预注册冻结后只跑一次正式判定；产出 `switch` 或 `hold` 决策 JSON + 报告。
- 若 `switch`：`GOT_NODE6_CORE` 缺省 v3，`v2` 一键回滚；归档含 `policy_snapshot` 与 `node6_v3_meta`；文档/测试/CHANGELOG 同步。
- 若 `hold`：缺省仍 v2；报告列出失败指标与下一轮允许的迭代范围；不出现影子产物。
- 全程不新增影子开关/产物；现有 v2 影子线不动。

---

## 1. 当前状态（2026-11-23 事实锚点）

### 1.1 代码与工作区

| 项 | 现状 |
|---|---|
| Node 6 v3 核心 | `src/got/node6/{aperture,identity,evidence,risk,score,select,output,engine}.py` 已在工作区，未提交 |
| 生产接线 | `aggregator._build_sector_intel_v3`、`_collect_v3_candidates`、`node6_policy_version`、`node6_v3_meta` 已接线；缺省仍 v2 |
| 回测脚本 | `scripts/audit_node6_v3_design.py` 已有 `n/veto/a6/n_evidence/compare`；**无 veto_aperture、无 A6 现场回放、无归属注入、无组合级现金/仓位回测** |
| 归属回采 | `scripts/replay_node4_attribution.py` + `src/got/news_attribution.py` 已落；5 日 pilot 已跑；生产开关缺省仍 0 |
| 测试 | `test_node6_v3_core.py`、`test_node6_v3_backtest.py`、`test_node6_v3_phase0.py`、`test_news_attribution.py` 等已存在；本计划 Batch 0 先跑基线并记录，不预称全绿 |
| 工作区 | 计划创建前（2026-11-23）：16 个 modified、22 个 untracked；本计划/索引另计；`.qoder/`、`read/` 不应入库 |

### 1.2 当前回测读数（旧口径，需在本计划中重跑）

| 项 | 读数 | 含义 |
|---|---|---|
| 价格层 N | 358 板 × 581 日；N∈{3..30} 的 h5/h10 超额 CI95 全部跨 0；N=30 h5 +0.02%、h10 −0.08% | 短名单顺序本身无可测宽度收益 |
| 证据层 N（R，归档近似） | 32 日；h5 最高 N=20 +0.20% [−0.50,+0.96]，h10 全负；逐票胜率 39.6%–48.4% | 完整 v3 R 评分也没有可测优势 |
| 评分信息量 | 960 个板块-日，65.1% 分数恰为 0.5；Pearson 0.0056；日均 rank IC −0.0006 | 当前评分是“证据质量分”，不是收益预测 |
| A6 覆盖 | 归档 `agent_glue` 35 日，均值 42.1%；28/35 日 <60%；主比较只剩 7 日 | G 臂欠功效，不是“G 被证伪” |
| 否决集 | 7 项全部 `insufficient_power`；且阶段用 `confirmed_sectors`（v2 候选集），不是 K=30 | 对 v3 口径无效，需重跑 |
| 总闸 | v3−B0 h5 −0.16pp [−0.69,+0.37] `null`；h10 `insufficient_power` | 未过闸 |

结论：当前不是“v3 输给 v2”，而是 **v3 评分在 K=30 孔径上没有可测的排序信息，且回测口径未对齐生产**。直接切换不成立。

### 1.3 关键口径缺陷（本计划必须修）

| # | 位置 | 问题 | 影响 |
|---|---|---|---|
| C1 | `node6/output.py::_role_of`、`aggregator._collect_v3_candidates` | 除 ambush/cooling/holdings 外一律 `mainline`；launch/exhausted/defensive/neutral 被误标 | Phase 2 资格/归档语义污染；v3 角色与 v2 下游契约不一致 |
| C2 | `node6/risk.py::apply_vetoes` + `policy.veto_set` | `veto_set=()` 等于静默 no-veto，不是“未冻结/保留” | 生产/回测可能无风险闸门；报告无法区分策略臂 |
| C3 | `node6/evidence.py::board_events` | `identity.match()` 返回 substring 0.4 也接受，未用 `admitted` | 名称子串可把无关事件计入催化项 |
| C4 | `node6/evidence.py::_sentiment_term` | 主题与板块名/家族用裸子串匹配，无身份置信度 | 情绪项可被短词污染 |
| C5 | `node6/evidence.py::build_evidence_package` | `evidence_coverage_floor` / `evidence_min_match_confidence` / `strength_in_scoring` 未真正接线；`score.py` 另有一套等权实现 | 政策字段是死字段；评分实现双源 |
| C6 | `node6/select.py::v3_position` | `float(getattr(...) or 0.0)` 后 `<=0` 回退，显式 `position_limit=0` 被当成缺失 | 崩盘/风控零仓位会被抬到 0.5 |
| C7 | `aggregator.run()` v3 分支 | `_deterministic_catalyst_promotion` 在 v3 仍执行，可把 caution 提升为 actionable | 绕过 v3 的 N/家族上限，回测不含该旁路 |
| C8 | `aggregator.run()` v3 分支 | `ambush_pool` 仍由 v2 埋伏通道产生并被 Phase 2/screener 消费 | v3 选股不消费，但下游退出/候选仍可能被 v2 池影响；需明确兼容层 |
| C9 | `audit_node6_v3_design.py::stage_veto` | 用归档 `confirmed_sectors` + 日志反推否决键 | 不是 K=30 孔径，不能回答 v3 否决集 |
| C10 | `audit_node6_v3_design.py::stage_a6` | 只读归档 glue，不是现场 A6 | G 的 42.1% 覆盖是旧生产候选的读数，不是 v3 孔径 |
| C11 | 回测缺 `portfolio` | 只算板块等权超额，没有 `position_limit`/现金/组合回撤 | 不能回答“稳定收益” |
| C12 | 回测缺稳定性切块 | 只报全样本均值/CI；无时间块一致性 | “稳定”无法判定 |

---

## 2. 对旧计划条款的处置

| 旧计划/预注册条款 | 处置 |
|---|---|
| §3 证据层 OOS 由“生产影子”承担 | **作废**。改为离线 direct-switch gate；证据层无时间 OOS，只报描述性 block CI + 稳定性切块；不做影子。 |
| §6.2(4) v3 必须在真实配对中不劣于 v2 | **删除**。v2 不是基准；基准 = B0（K=30 等权）/全宇宙等权；不做 v3−v2。 |
| §6.3 / §7 Phase 4 生产影子（≥10 v2 交易日） | **删除**。不再双跑；通过预注册 gate 即直接切换。 |
| §5.2 固定 N=10 主读 | **保留**：N=10 为主读；最终 N 仍按 §5.3 规则冻结；N 网格只做敏感性与截断检验。 |
| §5.1 否决集“未签字默认保留” | **保留政策原则，但代码必须显式**：不得用 `veto_set=()` 冒充“保留”；生产/回测必须写 `veto_pack`。 |
| §9 签字 #1–#3 | **继续有效**：G1 否决权、null/inert 处置、埋伏漏斗删除仍需签字；本计划新增 veto_pack 与 ambush 兼容层签字。 |
| §10 运行后追记 | 旧追记保留为历史；本计划执行后追加新追记，不覆盖旧结果。 |
| 旧预注册 `protocol_sha256` | **不修改旧文件正文**，避免旧结果哈希失效；新判定使用新预注册文件的新哈希。 |

---

## 3. 工作流总览

```mermaid
flowchart LR
  P0[Batch 0<br/>锚点与协议] --> A[WS-A<br/>契约修复]
  P0 --> B[WS-B<br/>回测口径]
  A --> B
  B --> C1[A6 孔径回放<br/>约 36 calls]
  B --> C2[归属回采<br/>20 日闸门]
  C1 --> D[WS-D<br/>预注册判定]
  C2 --> D
  D -->|pass| E[WS-E<br/>默认 v3 直接切]
  D -->|hold| F[不切<br/>v2 保持]
  A --> F1[WS-F<br/>测试/文档]
  B --> F1
  E --> F1
```

并行原则：
- WS-A 与 WS-B 的“脚本骨架”可并行；WS-B 的正式结果必须等 WS-A 合入。
- WS-C1（A6）先跑；WS-C2（归属）只有 A6 不过或需要 R+AI 时才跑，且先过 20 日闸门。
- WS-D 预注册必须在 WS-C 正式结果之前冻结；代码/冒烟可先做。
- WS-F 随每个批次增量更新，最后统一验收。

---

## 4. WS-A：契约与生产一致性（P0，约 2.5 天）

| ID | 任务 | 文件/入口 | 具体改动 | 验收 | 依赖 | 估时 |
|---|---|---|---|---|---|---|
| A0 | 工作区锚点 | git | 显式 `git add` 已跟踪修改 + `src/got/node6/`、`scripts/audit_node6_v3_design.py`、`scripts/replay_node4_attribution.py`、`src/got/news_attribution.py`、相关 tests、plans；**不入** `.qoder/`、`read/`、`data/_replay/` | `git status` 只剩预期；记录 commit | — | 0.5d |
| A1 | 否决策略显式化 | `node6/policy.py`、`node6/engine.py`、`aggregator.py` | 新增 `VETO_PACKS = {"no_veto": (), "risk_only": (...), "full": VETO_CANDIDATES}`；`Node6V3Policy.veto_pack`；`resolve_veto_set()`；v3 请求但 `veto_pack="pending"` 且 `veto_set` 空 → 启动报错（回测可显式 `no_veto`）；`meta` 落 `veto_pack` | 单测：pending 报错、no_veto 空、risk_only 集合、full 7 项；v2 不受影响 | — | 0.5d |
| A2 | 身份准入与证据供数 | `node6/evidence.py`、`node6/identity.py`、`node6/policy.py` | `board_events` 只用 `match.admitted`；新增 `board_ai_evidence`（读 `news.board_news_evidence`，按 board_code）；催化项优先级 AI 证据 > 日历；`_sentiment_term` 改为归一化精确/家族匹配；`coverage_floor` 按日按项计算，低于阈值该项置 0.5 并标 `disabled_insufficient_coverage`；`strength_in_scoring` 必须为 false | 单测：substring 不进事件；AI 证据优先；0.5 下限；覆盖状态落盘`match_meta` | A1 | 1.0d |
| A3 | 角色映射单一源 | `node6/output.py`、`node6/policy.py`、`aggregator._collect_v3_candidates` | 新增 `role_for_lane(lane, source)`：holdings→holding；ambush→ambush；cooling→cooling；mainline→mainline；其余（launch/exhausted/defensive/neutral/None）→watch。`_role_of` 与 `_collect_v3_candidates` 都调用同一函数 | 单测覆盖 7 个 lane + holdings；`test_node6_v3_core` 加断言；Phase 2 不因 role 误标改分级 | — | 0.5d |
| A4 | 仓位零值修复 | `node6/select.py` | 区分“缺失”和“显式 0”：`position_limit is None`/NaN → fallback；`0.0` → 返回 0；`risk_budget` 缺失同理；补测试 | 单测：0→0、None→0.5、负数/超 1 clip；v3 integration 断言 `unified.final_position_limit` | — | 0.25d |
| A5 | 单一评分实现 | `node6/evidence.py`、`node6/score.py` | `build_evidence_package` 调 `score_evidence`；删除重复求和；`score_board` 保留为纯 wrapper 或删除未用分支；`mypy`/lint 无未用导入 | 960 板块-日评分与旧实现逐值一致（golden）；`score_evidence` 单测 | — | 0.25d |
| A6 | v3 隔离 | `aggregator.run()`、`_deterministic_catalyst_promotion`、`_enrich_ambush_sector_intel` | v3 分支跳过确定性提升；`ambush_pool` 只作 Phase 2 退出/催化账本，不进入 v3 `select_boards`；`node6_v3_meta.ambush_pool_mode="exit_only"`；`_enrich` 只写观测字段、不改 classification | 单测：v3 下 promotion 不执行；v2 下行为不变；`ambush_pool` 不改变 v3 actionable 数量 | A1/A3 | 0.5d |
| A7 | screener/Phase 2 对齐审计 | `src/services/stock_screener.py`、`src/got/nodes/portfolio_decision.py` | 只读审计：v3 `confirmed_sectors`/`selection_rank`/`selection_source` 是否被正确消费；`sector_score` 仍为 `strength_score` 事实字段（不改）；`ambush_pool` 仅退出层；发现硬错则修，纯口径差异登记 | `test_screener_v2_contract`、`test_phase2_feature_consumption` 通过；差异清单落报告 | A6 | 0.5d |
| A8 | 归档与快照 | `aggregator.py`、`schemas.py`、`archive.py` | `node6_v3_meta` 增 `policy_snapshot`（`asdict`）、`veto_pack`、`coverage_by_term`、`tie_rate`、`aperture_codes`；确保 `unified.json` 落盘；不加影子文件 | 单测/集成：v3 冒烟后 `unified.json` 字段齐全；v2 归档字段不变 | A1–A6 | 0.5d |

### WS-A 关键验收命令

```bash
PY="/d/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe"
"$PY" -m pytest tests/test_node6_v3_core.py tests/test_node6_v3_phase0.py tests/test_node6_v3_backtest.py -q
"$PY" -m pytest tests/test_node6_feature_consumption.py tests/test_phase2_feature_consumption.py tests/test_screener_v2_contract.py -q
```

必须额外跑一条 v2 决策投影：`test_node6_v3_phase0.py::test_v2_decision_projection_frozen`，确保 WS-A 不改 v2 选择/评分/仓位。

---

## 5. WS-B：回测口径（P0，约 2.5 天）

所有 stage 只读归档/缓存；不写生产 DB/归档。每个 stage 的 JSON 必须含：
`stage`、`protocol_sha256`、`data.days`、`n_days`、`n_blocks`、`effective_days`、`coverage`、`tie_rate`、`policy_snapshot`。

| ID | 任务 | 文件/入口 | 具体改动 | 验收 | 依赖 | 估时 |
|---|---|---|---|---|---|---|
| B1 | 否决集在 K30 上重跑 | `scripts/audit_node6_v3_design.py` 新增 `--stage veto_aperture` | 每个证据日：构建 K30∪持仓 → `BoardEvidence` → `board_events`；逐键 `apply_vetoes`；比较“被该项否决 vs 保留”的前向超额（日配对）；再做 pack 级：`select_boards` with pack vs without，比较 top-N 选中集；旧 `stage_veto` 改名/标注 `legacy_v2_candidates`，不进入 v3 判定 | JSON 每键 `n_days/n_blocks/verdict`；pack 级 `v3_minus_no_veto`；测试 `test_veto_aperture_*` | A1/A2 | 0.75d |
| B2 | A6 孔径现场回放 | 新 `scripts/replay_node6_v3_a6.py`；`audit...` 新增 `--stage a6_live` | 36 个证据日：`AggregatorNode(use_mock=True)`、`_replay_mode=True`、`_run_date=day`；`_collect_v3_candidates` 构建 K30∪持仓；调 `_agent_semantic_glue`；落 `data/_replay/node6_v3_a6/YYYYMMDD.json`（glue + coverage + aperture codes）；`a6_live` 读这些文件重算 G | 36 日覆盖/状态；无生产归档写入；`test_a6_live_*` 用 fake glue 测掩码/配对 | A3 | 1.0d |
| B3 | 归属注入与 R+AI | `node6/evidence.py`、`scripts/audit...` 新增 `--stage attr` | 读 `data/_replay/node4_attribution_price_prefilter/YYYYMMDD.json`；注入 `news.board_news_evidence`；R 的 `catalyst` 项按“AI 证据优先、日历兜底”重算；不新增第 4 项；未过闸则 `not_evaluated` | 单测 AI>日历、缺证据回退、子串拒绝；JSON 含 `attr_coverage/precision` 输入摘要 | A2 + C2 | 0.5d |
| B4 | 组合级现金/仓位回测 | `scripts/audit...` 新增 `--stage portfolio` | 每证据日选 top-N；`pos_t = v3_position(market_t, regime_t)`；`r_v3 = pos_t × mean(selected) + (1−pos_t)×0`；`r_b0 = pos_t × mean(K30)`；同口径；成本敏感性 0/0.1%/0.2%；h5 主、h10 稳健；非重叠块算回撤 | JSON 含 `v3_abs/b0_abs/v3_minus_b0`、win rate、max_dd、cost 行；测试 cash-scaling/成本 | B1/B2 | 0.75d |
| B5 | 稳定性与功效 | `scripts/audit...` 公共 helper | 时间三等分（或 5 日块），每块 `mean/win_rate/n`；`MDE≈0.5σ_d`；`effective_days<6` 强制 `insufficient_power`；`tie_rate`；`n_days` 报告 | 测试块切分边界、空块、MDE、tie；JSON 每 arm 有 `blocks` | B4 | 0.5d |
| B6 | 直接切换判定器 | 新 `scripts/evaluate_node6_v3_direct_switch.py` | 读 `veto_aperture/a6_live/attr/portfolio` JSON + 新预注册阈值；校验 `protocol_sha256`；输出 `decision`（switch/hold）、`reasons[]`、`arm`、`n`、`veto_pack`、全部 metrics；任何缺失→`insufficient_power`，不得手工补 | 单测：全过→switch、任一失败→hold、哈希不符→invalid、无 N→hold、无事后 N | B1–B5 + D1 | 0.5d |
| B7 | 回测测试补齐 | `tests/test_node6_v3_backtest.py` | 无前视、T+1 open、block bootstrap、coverage mask、veto_aperture 配对、portfolio cash、stability blocks、决策器 | `pytest` 全绿 | B1–B6 | 0.5d |

### WS-B 口径纪律

- 证据层样本：36 个 glue 日；h5 32 日、h10 28 日。**不得**把价格层 581 日与证据层混算。
- 基准：B0 = K30 等权（组合级再加同一 `pos_t` 现金缩放）；全宇宙等权只作第二基准。
- 主 horizon：h5；h10 只作稳健性。h20 仅描述，不作判定。
- 成本：主判定 0 成本；0.1%/0.2% 单边/往返成本作稳健性；成本后点估计必须 >0。
- 缺失/跳过：任何 stage 的 `days` 必须与 `_evidence_days()` 对账；缺数据记 `missing`，不插值、不补零、不换日期。
- 否决：per-gate 表只作描述；pack 级选择差才是策略判定；不得用单 gate 点估计退役。
- A6：覆盖率 <60% 的日按预注册剔除；剔除后 <10 日 → `insufficient_power`，不写方向结论。
- 归属：只用 `price_prefilter` 作为主变体（独立证据）；`current/strict` 只作敏感性；归属未过 20 日闸门，R+AI 臂标 `not_evaluated`。

---

## 6. WS-C：证据供数实验（P1，按成本排序）

| ID | 实验 | 命令/入口 | 成本 | 闸门 | 失败处置 |
|---|---|---|---:|---|---|
| C1 | A6 孔径回放 36 日 | `replay_node6_v3_a6.py --days 36` | ≈36 次 LLM | 覆盖率 ≥60% 的纳入日 ≥10；否则 `insufficient_power` | 不跑 G 判定；记录 A6 覆盖率；转 C2 或 hold |
| C2 | 归属 20 日闸门 | `replay_node4_attribution.py --days 20 --variant price_prefilter --max-calls 13` | ≈200–260 次 | `board_attribution_coverage@30 ≥60%`；50 对抽样 precision ≥80%；`invalid <5%`；`day_void <10%` | 不过则 R+AI `not_evaluated`；**不扩 42 日**，不拿 current 替换 |
| C3 | 归属 42 日扩展 | 同上 `--days 42` | ≈420–550 次 | C2 已过；否则不跑 | 预算不足则只保留 20 日结果 |
| C4 | H 残差（可选） | `H` 臂 | 0 LLM | train 窗残差符号稳定、CI 不含 0 | 不稳定即停止，不纳入判定 |

补充：
- A6 回放必须使用 **K=30 ∪ 持仓** 的同一孔径；不得用 v2 全量候选的归档 glue 冒充。
- A6 回放执行前设 `AGENT_SEMANTIC_GLUE_IN_REPLAY=true`，`AggregatorNode._replay_mode=True`；结果落 `data/_replay/node6_v3_a6/`，不写 `data/got_daily/{date}/agent_glue.json` 生产文件；若框架必须写，只写 `_replay` 子目录。
- 归属回采只读 `node4_raw_news`；不重新爬历史推送流；不写生产 DB/归档。
- 任何 LLM 失败/预算截断记 `not_evaluated` 或 `budget_exhausted`，不得用规则 `_match_sector` 冒充 AI 归属。

---

## 7. WS-D：预注册与判定（P1，约 1 天）

### 7.1 新预注册文件

`docs/got/plans/GOT_NODE6_V3_DIRECT_SWITCH_PREREGISTRATION_20261123.md`

必须在跑 C1/C2 正式结果**之前**冻结，内容至少包含：

1. **基准**：B0=K30 等权；全宇宙等权第二基准；**无 v2 臂**。
2. **臂**：
   - R（日历催化）
   - R+AI（归属优先，条件：C2 过闸）
   - G（A6 孔径现场）
   - H（可选，默认不启动）
   - 孔径敏感性：K30 vs 全 `features`（只诊断，不作生产候选）
3. **N**：N=10 主读；N∈{3,5,8,12,15,20,30} 敏感性；最终 N 按“CI 下界 >0、胜率不低于前一网格、marginal_pick 不为负、相邻 N 不为负”的规则冻结；无 N 过线→不切。
4. **否决 pack**：签字确定 `no_veto`/`risk_only`/`full` 主臂；其余敏感性；per-gate 只描述。
5. **指标/阈值**：见 §7.2；先冻结，后运行。
6. **统计**：block bootstrap 2000、seed=42、block_len=h、BH 家族（N 网格、arms）；报告 `n_days/n_blocks/effective_days/MDE`。
7. **停止规则**：见 §7.4。
8. **直接切换协议**：见 §8。
9. **协议哈希**：`sha256` 落所有 JSON；哈希不符运行作废。
10. **旧预注册关系**：明确旧 §3/§6/§7 的 shadow/v2 条款被本文件覆盖；不修改旧文件正文。

### 7.2 建议判定阈值（需签字）

| 指标 | 建议阈值 | 当前读数（旧口径） |
|---|---|---|
| 逐票胜率 h5/h10 | ≥55% | 39.6–48.4% |
| 日组合胜率 h5/h10 | ≥55% | 43.8–50.0% |
| 选中集超额 vs B0（h5） | 均值 >0 且 block CI95 下界 >0 | 全 N 跨 0 |
| 选中集超额 vs B0（h10） | 均值 ≥0；CI 不作硬门槛（样本不足） | 全负 |
| 分块一致性 | 3 个时间块中 ≥2 块超额 >0；最差块 ≥ −1.0pp | 未算 |
| 组合级超额（pos 缩放 vs B0 同口径） | 均值 >0 且 CI95 下界 >0 | 未算 |
| 组合最大回撤 | 不劣于 B0 超过 2pp | 未算 |
| 成本后（0.1% 往返） | 点估计 >0 | 未算 |
| 评分 tie rate | <50% 恰为 0.5 | 65.1% |
| 证据覆盖（A6/归属） | 纳入日 ≥60%；纳入日 ≥10 | A6 42.1% / 7 日 |
| N 敏感性 | 最终 N 的相邻 N 不为负 | 未算 |
| 功效 | `effective_days ≥6`；否则 `insufficient_power` | h5 6.4 / h10 2.8 |

说明：
- 55% 是“稳定胜率”的建议线，不是统计定理；若负责人要 52% 或 60%，在预注册里签字，不能看完结果再改。
- h10 仅要求均值 ≥0，是因为 28 日、3 个独立块，CI 下界 >0 基本不可达；强行要求会把“样本不足”误写成“策略失败”。
- 组合级回撤用非重叠 h5 块计算；不把重叠日累计当回撤。
- 成本只做稳健性，不用成本后 CI 作为唯一门槛；但成本后点估计必须为正。

### 7.3 判定顺序（一次性，不反复挑）

1. **数据有效性**：`protocol_sha256` 匹配；`n_days/effective_days/coverage` 达标；否则 `invalid/insufficient_power`。
2. **主臂**：签字的主臂（G 或 R+AI；R 为兜底）先看 h5 胜率/超额/稳定性。
3. **N**：按预注册规则冻结；若主臂无 N 过线 → `hold`。
4. **组合级**：主臂 + 冻结 N + 签字 veto pack；看组合超额/回撤/成本。
5. **稳健性**：h10、N 相邻、成本、时间块；任一硬失败 → `hold`。
6. **结论**：全过 → `switch`；否则 `hold`。报告必须列出每个失败指标，不得只写“未过”。

### 7.4 停止规则

- 协议哈希不符、样本日不足、覆盖率不足 → 直接 `invalid/insufficient_power`，不解释为策略失败。
- A6 覆盖率连续 <60%，或纳入日 <10 → 不跑 G 判定。
- C2 归属闸门不过 → R+AI `not_evaluated`；不扩 42 日。
- 主臂 `v3−B0` CI 上界 <0（显著更差）→ 立即停止该臂，不再调 N/veto 救。
- 任何“看结果后改阈值/改 N/改臂/改样本” → 结果作废，重新预注册。
- 未签字项不得靠数据结论替代；默认按旧政策保留，但代码必须显式。

---

## 8. WS-E：直接切换与回滚（P2，约 1 天）

### 8.1 切换前冻结

| 项 | 动作 |
|---|---|
| `scoring_mode` | 写死为判定胜出的 arm（R/R+AI/G/H） |
| `select_n` | 写死为预注册规则冻结的 N |
| `veto_pack` / `veto_set` | 写死签字 pack；`pending` 删除 |
| `family_cap` | 保持 2（或预注册值） |
| `policy_version` | 升 `v3`；`policy_snapshot` 落归档 |
| `V3_IMPLEMENTED` | 删除或永久 true；不得再出现“请求 v3 却降级 v2”的 Phase 0 路径 |
| 缺省 core | `GOT_NODE6_CORE` 未设置 → v3；`=v2` 仅回滚 |

### 8.2 切换动作

1. 修改 `node6/policy.py` 默认值 + `load_node6_policy` 缺省；更新 `V3_IMPLEMENTED`/告警逻辑。
2. 更新 `aggregator` 日志/`node6_v3_meta`；确保 `policy_snapshot`、`veto_pack`、`selection_rank`、`coverage`、`tie_rate` 入 `unified.json`。
3. 更新 screener/Phase 2 只读断言：v3 `confirmed_sectors` 被消费；`sector_score` 仍为 strength；`ambush_pool` 仅退出层。
4. 更新 `docs/got/plans/GOT_NODE6_V3_PLAN_20261118.md` 的 Phase 4/5 状态；旧预注册不正文修改，新预注册/报告链接。
5. 更新 `docs/got/README.md`、`docs/INDEX.md`、`docs/CHANGELOG.md`、`CLAUDE.md`（Node 6 行/决策速览）。
6. 跑全量相关测试 + `python main.py --got` 冒烟（`timeout: 0`），确认 `GOT_NODE6_CORE` 缺省 v3 且归档 `node6_policy_version="v3"`。

### 8.3 切换后监控（不是影子）

- 每日归档：`node6_v3_meta`（aperture/coverage/tie/N/veto/policy snapshot）、selected vs B0 事后收益（T+5）。
- 监控频率：每日；滚动 5 日。
- 回滚触发（任一）：
  - 5 日滚动 `v3−B0` 超额 < −2.0pp；
  - 5 日滚动日胜率 <40%；
  - 证据覆盖 <40% 连续 3 日；
  - Node 6 v3 运行异常/归档缺字段。
- 回滚动作：`GOT_NODE6_CORE=v2` 一个环境变量；不删 v3 代码；记录触发指标与日期；诊断后再决定是否恢复。
- 不新增 `*_SHADOW`；监控是生产观测，不是双决策。

### 8.4 失败路径（`hold`）

- 保持 `GOT_NODE6_CORE=v2` 缺省；不切、不影子、不删 v2。
- 报告必须回答：
  - 是评分无信息（tie/IC）、证据覆盖不足、N 无宽度、组合回撤、还是孔径召回上限？
  - 下一轮只允许在预注册范围内改哪一项（评分供数/评分聚合/Node 2 召回）；不得事后改阈值。
- 下一轮选项：
  1. G 不过、归属闸门过 → 试 R+AI；
  2. 两者都不过、tie 高 → 评分聚合方式另立预注册（例如 rank 复合），不是继续加证据；
  3. 评分稳定但绝对胜率低 → Node 2 召回/K30 孔径问题，另立 Node 2 WI；
  4. 不回到 v1/v2。

---

## 9. WS-F：测试、文档与交付（P2，约 1 天）

### 9.1 测试矩阵

| 层 | 测试 | 断言 |
|---|---|---|
| 单元 | `test_node6_v3_core.py` | aperture/identity/role/score/veto pack/position 0/selection/family cap |
| 单元 | `test_node6_v3_backtest.py` | forward 无前视、ma60 无未来、verdict、coverage mask、veto_aperture、portfolio cash、stability blocks |
| 单元 | 新 `test_node6_v3_direct_switch.py` | 决策器：全过/单失败/哈希不符/无 N/不足功效；不得事后挑 N |
| 单元 | `test_news_attribution.py` | 归属证据闭包、price_prefilter、not_evaluated、预算 |
| 集成 | `test_node6_feature_consumption.py`、`test_phase2_feature_consumption.py`、`test_screener_v2_contract.py` | v3 字段消费；v2 路径不变 |
| 集成 | `test_aggregator_run_smoke.py`/v3 冒烟 | 缺省 v2 时无行为变化；切换后缺省 v3；`=v2` 回滚 |
| 回归 | `test_node2_golden_diff.py`、`test_node6_glue.py` | Node 2/A6 不被本计划改坏 |

### 9.2 必跑命令

```bash
PY="/d/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe"

# 单元/契约
"$PY" -m pytest tests/test_node6_v3_core.py tests/test_node6_v3_phase0.py \
  tests/test_node6_v3_backtest.py tests/test_node6_v3_direct_switch.py -q

# 归属
"$PY" -m pytest tests/test_news_attribution.py -q

# 集成
"$PY" -m pytest tests/test_node6_feature_consumption.py \
  tests/test_phase2_feature_consumption.py tests/test_screener_v2_contract.py -q

# Node 2 回归
"$PY" -m pytest tests/test_node2_golden_diff.py -q

# v3 冒烟（切换前，显式）
GOT_NODE6_CORE=v3 "$PY" main.py --got   # bash 工具需 timeout: 0
```

### 9.3 文档清单

| 文档 | 动作 |
|---|---|
| 本计划 | 新建；执行中更新状态表 |
| `GOT_NODE6_V3_DIRECT_SWITCH_PREREGISTRATION_20261123.md` | D1 新建并冻结哈希 |
| `GOT_NODE6_V3_PLAN_20261118.md` | 追加 2026-11-23 裁决/新计划入口；不改历史正文 |
| `GOT_NODE6_V3_PREREGISTRATION_20261118.md` | **不改正文**（保旧哈希）；在新预注册中写覆盖关系 |
| `GOT_NODE6_V3_BACKTEST_REPORT_20261118.md` | 不改历史；新报告单独写 |
| `GOT_NODE6_V3_DIRECT_SWITCH_REPORT_20261123.md` | 执行后新建：数据、读数、判定、失败指标 |
| `docs/got/verification.md` | 执行后追加“直接切换判定”条目；未执行前不写达标 |
| `docs/got/README.md` / `docs/INDEX.md` | 加入本计划/新预注册/报告链接 |
| `docs/CHANGELOG.md` | 代码/默认切换时追加 |
| `CLAUDE.md` | 切换后同步 Node 6 默认/决策速览；不提前改 |

---

## 10. 批次、依赖与时间线

| 批次 | 内容 | 预计 | 可并行 | 出口条件 |
|---|---|---:|---|---|
| Batch 0 | 工作区锚点、基线测试、旧计划处置、D1 预注册骨架 | 0.5d | — | commit + 基线记录 + 预注册草稿 |
| Batch 1 | WS-A 全部；WS-B 的 B1/B2 骨架 | 2.5d | A1/A3/A4/A5 可并行；A2/A6/A8 串行 | 契约测试绿；v2 golden 不变 |
| Batch 2 | B1–B7 完成并重跑旧读数 | 2.5d | B1/B2 可并行；B4 依赖 B1/B2 | veto_aperture/A6_live/portfolio JSON 产出 |
| Batch 3 | C1 A6 36 日；判定器接新预注册 | 2–3d（含调用等待） | C2 仅在需要时并行 | A6 覆盖率与 G 读数；协议冻结 |
| Batch 4 | C2/C3 归属（条件）；正式判定 | 1–2d + 200–550 calls | — | `switch`/`hold` 决策 JSON |
| Batch 5 | 切换或 hold 收口；文档/测试/CHANGELOG | 1d | — | DoD 清单全勾 |

关键路径：Batch 1 → Batch 2 → Batch 3 → Batch 4 → Batch 5。  
A6 先跑；归属不是前置，除非负责人明确要求 R+AI。  
预注册必须在 Batch 3 正式读数前冻结；Batch 0 只写骨架。

---

## 11. 风险与缓解

| 风险 | 概率/影响 | 缓解 |
|---|---|---|
| A6 覆盖率仍 <60%，G 不可判 | 中/高 | 先跑 36 日；纳入日 <10 即 `insufficient_power`；不把欠功效写成失败；转归属或 hold |
| 归属 precision 不过（5 日 pilot 高置信仅 16%） | 高/高 | 先 20 日闸门；不过不扩 42 日；不拿 current 替换；R+AI 标 `not_evaluated` |
| 样本 32–36 日、h10 仅 3 块，功效不足 | 高/高 | 明确 `effective_days/MDE`；h10 只作稳健性；不宣称“稳定” |
| 40+ 日仍无 N/胜率过线 | 中/高 | `hold`；不影子；下一轮只允许改评分聚合或 Node 2 召回 |
| 修复契约改变 v2 行为 | 中/高 | v2 决策投影 golden；A0 锚点；逐项测试；v2 只做回滚 |
| v3 仍被 v2 提升/埋伏池污染 | 中/高 | A6 关闭 promotion；`ambush_pool_mode=exit_only`；测试 v3 actionable 不受池影响 |
| `position_limit=0` 被误回退 | 中/高 | A4 显式零测试；v3 冒烟断言 |
| 事后挑 N/阈值/臂 | 中/高 | D1 预注册 + 哈希；B6 判定器只读冻结值；报告列出全部失败指标 |
| 下游 Phase 2/screener 不认 v3 字段 | 中/中 | A7 审计；`test_phase2_feature_consumption`/`test_screener_v2_contract`；发现硬错再修 |
| LLM 预算超支 | 中/中 | C1 36 calls 先跑；C2 20 日闸门；C3 只在 C2 过后；预算不足标 `not_evaluated` |
| 文档/测试漂移 | 中/低 | F 清单；CHANGELOG；链接检查；最终 DoD |

---

## 12. 需签字/拍板（D3）

| # | 事项 | 选项 | 建议 | 影响 |
|---:|---|---|---|---|
| S1 | v3 否决 pack | `no_veto` / `risk_only` / `full` | **risk_only**（G1+数据无效+过热+防买顶+贴高；crowded/hard_exclude 敏感性） | 决定主臂与生产风险边界；`no_veto` 适合“v3 推翻旧桶”，但尾部风险裸奔 |
| S2 | 埋伏池兼容层 | `exit_only` / `v3_projection` / `remove` | **exit_only**（v3 选股不消费；Phase 2 P4 退出继续） | 首切风险最低；`v3_projection`/`remove` 另立 WI，不阻塞首切 |
| S3 | 归属预算 | A6 only / 20 日闸门 / 42 日直跑 | **A6 only + 20 日闸门（按需）** | 先花 36 calls；归属不过不扩 550 calls |
| S4 | 稳定性阈值 | §7.2 建议值 / 调整 | 先按建议值冻结 | 阈值决定切/不切；不得看结果后改 |
| S5 | N 冻结规则 | §5.3 规则 / 固定 N=10 | 先按 §5.3（N=10 主读） | 避免事后挑 N；无 N 过线则不切 |
| S6 | 直接切换失败后的下一步 | 评分聚合 / Node 2 召回 / 停止 | 报告数据决定，另立预注册 | 不回 v1/v2、不做影子 |

未签字时：按旧预注册“默认保留”执行，但代码必须显式 `full`/`pending` 报错，**不得**用空 `veto_set` 冒充保留。  
签字后才允许跑正式判定。

---

## 13. 命令与产物索引

### 13.1 回测命令

```bash
PY="/d/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe"

# 价格层/N（旧命令保留）
"$PY" scripts/audit_node6_v3_design.py --stage n

# v3 口径：K30 否决
"$PY" scripts/audit_node6_v3_design.py --stage veto_aperture

# A6 现场回放（36 日；LLM）
AGENT_SEMANTIC_GLUE_IN_REPLAY=true "$PY" scripts/replay_node6_v3_a6.py --days 36

# A6 读数
"$PY" scripts/audit_node6_v3_design.py --stage a6_live

# 归属（先 20 日闸门；条件跑 42 日）
"$PY" scripts/replay_node4_attribution.py --days 20 --variant price_prefilter --max-calls 13
"$PY" scripts/replay_node4_attribution.py --days 42 --variant price_prefilter --max-calls 13

# 归属注入/R+AI
"$PY" scripts/audit_node6_v3_design.py --stage attr

# 组合级现金/仓位
"$PY" scripts/audit_node6_v3_design.py --stage portfolio

# 一次性判定
"$PY" scripts/evaluate_node6_v3_direct_switch.py
```

Windows Git Bash 下长任务按仓库规则加 `timeout: 0`（本文档命令在执行工具中设置）。

### 13.2 产物

| 产物 | 路径 |
|---|---|
| 本计划 | `docs/got/plans/GOT_NODE6_V3_DIRECT_SWITCH_IMPL_20261123.md` |
| 新预注册 | `docs/got/plans/GOT_NODE6_V3_DIRECT_SWITCH_PREREGISTRATION_20261123.md` |
| 执行报告 | `docs/got/plans/GOT_NODE6_V3_DIRECT_SWITCH_REPORT_20261123.md` |
| A6 回放 | `data/_replay/node6_v3_a6/YYYYMMDD.json` |
| 否决 K30 | `data/_replay/node6_v3_veto_aperture.json` |
| A6 读数 | `data/_replay/node6_v3_a6_live.json` |
| 归属 | `data/_replay/node4_attribution_price_prefilter/YYYYMMDD.json`、`data/_replay/node6_v3_attr.json` |
| 组合 | `data/_replay/node6_v3_portfolio.json` |
| 判定 | `data/_replay/node6_v3_direct_switch.json` |
| 归档快照 | `data/got_daily/YYYYMMDD/unified.json` → `node6_v3_meta` / `node6_policy_version` |

---

## 14. 验收清单（执行时逐项勾）

- [ ] Batch 0：commit 锚点；基线测试记录；`.qoder/`/`read/` 未入库。
- [ ] A1：`veto_pack` 显式；pending 报错；no_veto/risk_only/full 测试。
- [ ] A2：substring 不进事件；AI 证据优先；覆盖下限/置信度接线。
- [ ] A3：7 lane + holdings 角色测试；v2 下游语义不变。
- [ ] A4：`position_limit=0` 返回 0；None 才 fallback。
- [ ] A5：单一评分实现；960 行 golden 一致。
- [ ] A6：v3 无 promotion；ambush_pool 不改变 v3 actionable。
- [ ] A7：screener/Phase 2 消费审计通过。
- [ ] A8：`node6_v3_meta` 快照字段齐全。
- [ ] B1：veto_aperture JSON；per-gate + pack。
- [ ] B2：A6 36 日回放；覆盖率/状态；无生产写入。
- [ ] B3：归属注入；R+AI 条件臂；未过闸 `not_evaluated`。
- [ ] B4：组合现金/仓位/回撤；成本敏感性。
- [ ] B5：时间块/功效/tie；`effective_days` 报告。
- [ ] B6：判定器测试；哈希校验；无事后 N。
- [ ] D1：新预注册冻结；哈希落 JSON。
- [ ] C1：A6 读数；G 是否可判。
- [ ] C2：归属 20 日闸门；不过不扩。
- [ ] C3：42 日（仅 C2 过）。
- [ ] D4：`switch`/`hold` 决策 + 报告。
- [ ] E：若 switch，缺省 v3、v2 回滚、归档、监控、文档；若 hold，v2 保持、报告、下一轮范围。
- [ ] F：测试/文档/CHANGELOG/链接检查；无新增影子。

---

## 15. 附：当前读数与文件地图

### 15.1 当前读数摘要

| 层 | 样本 | 关键读数 |
|---|---|---|
| 价格层 N | 358 板 × 581 日 | N∈{3..30} h5/h10 CI 全跨 0；N=30 h5 +0.02% |
| 证据层 N（R） | 32 日（h5）/28 日（h10） | h5 最高 N=20 +0.20% [−0.50,+0.96]；逐票胜率 39.6–48.4% |
| 评分 | 960 板块-日 | 65.1% 恰 0.5；Pearson 0.0056；rank IC −0.0006 |
| A6 | 35 日归档 | 覆盖 42.1%；28/35 <60%；主比较 7 日 |
| 否决 | 36 日（旧口径） | 7 项全部 `insufficient_power`；阶段用 v2 候选集 |
| 总闸 | 32 日 | v3−B0 h5 −0.16pp [−0.69,+0.37] `null` |

### 15.2 文件地图

| 类别 | 文件 |
|---|---|
| 核心 | `src/got/node6/{aperture,identity,evidence,risk,score,select,output,engine,policy}.py` |
| 接线 | `src/got/nodes/aggregator.py`、`src/got/orchestrator.py`、`src/got/archive.py`、`src/got/schemas.py` |
| 归属 | `src/got/news_attribution.py`、`scripts/replay_node4_attribution.py` |
| 回测 | `scripts/audit_node6_v3_design.py`、新 `scripts/replay_node6_v3_a6.py`、新 `scripts/evaluate_node6_v3_direct_switch.py` |
| 配置 | `src/got/catalyst_config.py`（归属/A6 开关） |
| 测试 | `tests/test_node6_v3_core.py`、`test_node6_v3_backtest.py`、`test_node6_v3_phase0.py`、`test_news_attribution.py`、新增 direct-switch 测试 |
| 数据 | `data/_replay/board_ohlcv_cache.json`、`data/_replay/node4_attribution_price_prefilter/`、`data/got_daily/` |
| 文档 | 本计划、新预注册、新报告、旧计划/预注册/报告、README/INDEX/CHANGELOG/verification |

---

## 16. 一句话执行口径

**先把回测改成和生产同一条路径（K30、身份准入、显式 veto、A6/归属供数、仓位/现金），再用预注册阈值一次性判定；通过即 `GOT_NODE6_CORE=v3` 直接切，失败即保持 v2 并记录原因；全程无影子、无 v2 基准、无事后挑参数。**

---

## 17. 执行状态（2026-11-23）

| 批次 | 状态 | 证据 |
|---|---|---|
| Batch 0 锚点/基线 | ✅ | commit `5b2775d`；基线 42 passed；`.qoder/`、`read/`、`data/_replay/` 未入库 |
| WS-A A1–A8 | ✅ | 契约测试 61 passed；v2 决策投影 golden 未变 |
| WS-B B1 veto_aperture | ✅ | `data/_replay/node6_v3_veto_aperture.json`（h5 32 日 / h10 28 日） |
| WS-B B2 A6 36 日 + a6_live | ✅ | 36/36 回放；35 ok + 1 `S1_empty`；G h5 31 日、h10 27 日 |
| WS-B B3 attr 注入 | ✅ 实现 / 闸门未过 | 5 日、覆盖 58.0% <60%、<20 日 → R+AI `not_evaluated`，不扩 42 日 |
| WS-B B4 portfolio | ✅ | R 与 G 两份；现金缩放、成本、非重叠回撤 |
| WS-B B5 stability/功效 | ✅ | 每臂 `blocks/mde_0.5sigma/n_days/n_blocks/effective_days` |
| WS-B B6 判定器 | ✅ | `decision=hold`、`arm=G`、`n=10`、`no_n_passes` |
| WS-B B7 测试 | ✅ | `test_node6_v3_direct_switch.py` 10 passed |
| D1 预注册 | ✅ | `protocol_sha256=b22f4ab…`；阈值 JSON 哈希 `659016b…` |
| C1 A6 读数 | ✅ | G 未过胜率/CI/h10；见报告 §3 |
| C2/C3 归属 | ⛔ 未启动 | 5 日 pilot 覆盖 58.0% <60%，未过 20 日闸门；R+AI `not_evaluated` |
| C4 H 残差 | ⛔ 未启动 | 可选臂，默认不启动 |
| WS-E 切换 | ⛔ 未触发 | `hold`：`GOT_NODE6_CORE` 保持 v2，`veto_pack=pending` |
| WS-F 文档 | ✅ | 报告/verification/README/INDEX/CHANGELOG 同步 |

**结论**：直接切换未通过。v3 代码保留、默认关闭；下一轮只允许在预注册范围内改评分聚合或
Node 2 召回，不新增影子、不回 v1/v2 配对、不得事后改阈值/N/臂。
